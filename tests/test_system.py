from tests.base import BaseTestCase
import json

class TestSystem(BaseTestCase):
    def test_pantry_flow(self):
        # 1. Add ingredient via manual entry
        response = self.client.post('/add_ingredient', data={
            'q': 'Flour',
            'quantity': '500',
            'unit': 'g'
        })
        self.assertEqual(response.status_code, 200)
        
        # 2. Verify it's in the pantry
        response = self.client.get('/pantry')
        self.assertIn(b'flour', response.data)
        
        # 3. Update quantity
        # First get the ID
        conn = self.get_test_db_connection()
        ing_id = conn.execute("SELECT id FROM ingredients WHERE name = 'flour'").fetchone()['id']
        conn.close()
        
        response = self.client.post('/update_quantity', data={
            'id': ing_id,
            'change': '250',
            'unit': 'g'
        })
        self.assertEqual(response.status_code, 200)
        
        # 4. Verify total is 750
        response = self.client.get('/pantry')
        self.assertIn(b'750.00', response.data)

    def test_recipe_flow(self):
        # 1. Create ingredient
        self.client.post('/add_ingredient', data={'q': 'Pasta', 'quantity': '1', 'unit': 'kg'})
        
        # 2. Create meal
        response = self.client.post('/add_meal', data={'meal_name': 'Spaghetti'})
        self.assertEqual(response.status_code, 200)
        
        # 3. Add ingredient to meal
        conn = self.get_test_db_connection()
        meal_id = conn.execute("SELECT id FROM meals WHERE name = 'spaghetti'").fetchone()['id']
        conn.close()
        
        response = self.client.post(f'/add_ingredient_to_meal/{meal_id}', data={
            'q': 'pasta',
            'quantity': '200',
            'unit': 'g'
        })
        self.assertEqual(response.status_code, 200)
        
        # 4. Verify recipe details
        response = self.client.get(f'/recipe/{meal_id}')
        self.assertIn(b'pasta', response.data)
        self.assertIn(b'200', response.data)

    def test_cooking_session_deduction(self):
        # 1. Setup pantry
        self.client.post('/add_ingredient', data={'q': 'Pasta', 'quantity': '1', 'unit': 'kg'})
        conn = self.get_test_db_connection()
        ing_id = conn.execute("SELECT id FROM ingredients WHERE name = 'pasta'").fetchone()['id']
        conn.close()
        
        # 2. Setup recipe
        self.client.post('/add_meal', data={'meal_name': 'Spaghetti'})
        conn = self.get_test_db_connection()
        meal_id = conn.execute("SELECT id FROM meals WHERE name = 'spaghetti'").fetchone()['id']
        conn.close()
        self.client.post(f'/add_ingredient_to_meal/{meal_id}', data={'q': 'pasta', 'quantity': '200', 'unit': 'g'})
        
        # 3. Start cooking session and update pantry
        response = self.client.post('/update_pantry', data={
            'recipe_items_used': [str(ing_id)],
            f'ingredient_id_to_deduct_for_{ing_id}': str(ing_id),
            f'ingredient_qty_for_{ing_id}': '200',
            f'ingredient_unit_for_{ing_id}': 'g'
        })
        self.assertEqual(response.status_code, 200)
        
        # 4. Verify deduction (1000 - 200 = 800)
        conn = self.get_test_db_connection()
        qty = conn.execute("SELECT quantity FROM ingredients WHERE id = ?", (ing_id,)).fetchone()['quantity']
        self.assertEqual(qty, 800)
        conn.close()

    def test_data_view(self):
        # 1. Setup some data
        self.client.post('/add_ingredient', data={'q': 'Carrot', 'quantity': '5', 'unit': 'unit'})
        
        # 2. Access data view
        response = self.client.get('/data')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'carrot', response.data)
        self.assertIn(b'System Data Explorer', response.data)


    def test_quick_natural_entry_and_deduct(self):
        # Quick entry: "2 lb ground beef"
        res = self.client.post('/add_ingredient', data={'q': '2 lb ground beef'})
        self.assertEqual(res.status_code, 200)

        conn = self.get_test_db_connection()
        ing = conn.execute("SELECT * FROM ingredients WHERE name = 'ground beef'").fetchone()
        self.assertIsNotNone(ing)
        self.assertEqual(ing['unit'], 'lb')
        self.assertAlmostEqual(ing['quantity'], 2 * 453.592, places=1)
        conn.close()

        # Quick deduct: 0.5 lb ground beef
        res = self.client.post('/add_ingredient', data={'q': '0.5 lb ground beef', 'mode': 'deduct'})
        self.assertEqual(res.status_code, 200)

        conn = self.get_test_db_connection()
        ing = conn.execute("SELECT * FROM ingredients WHERE name = 'ground beef'").fetchone()
        self.assertAlmostEqual(ing['quantity'], 1.5 * 453.592, places=1)
        conn.close()

    def test_product_barcode_mapping_and_scan_modes(self):
        # 1. Link a branded product barcode to generic ingredient 'chicken broth'
        res = self.client.post('/api/link_upc', json={
            'upc': '007874200001',
            'name': 'chicken broth',
            'product_name': 'Great Value Chicken Broth',
            'brand': 'Great Value',
            'quantity': 32,
            'unit': 'oz',
            'category': 'Canned Goods'
        })
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data['status'], 'success')

        # 2. Scan the same barcode in 'add' mode -> should add another 32 oz to 'chicken broth'
        res_scan = self.client.post('/api/add_item_by_upc', json={
            'upc': '007874200001',
            'mode': 'add',
            'multiplier': 1
        })
        scan_data = res_scan.get_json()
        self.assertEqual(scan_data['status'], 'success')
        self.assertEqual(scan_data['generic_name'], 'Chicken Broth')

        conn = self.get_test_db_connection()
        ing = conn.execute("SELECT * FROM ingredients WHERE name = 'chicken broth'").fetchone()
        self.assertAlmostEqual(ing['quantity'], 64 * 28.3495, places=1)
        conn.close()

        # 3. Scan in 'deduct' mode -> should deduct 32 oz
        res_deduct = self.client.post('/api/add_item_by_upc', json={
            'upc': '007874200001',
            'mode': 'deduct',
            'multiplier': 1
        })
        self.assertEqual(res_deduct.get_json()['status'], 'success')
        conn = self.get_test_db_connection()
        ing = conn.execute("SELECT * FROM ingredients WHERE name = 'chicken broth'").fetchone()
        self.assertAlmostEqual(ing['quantity'], 32 * 28.3495, places=1)
        conn.close()

    def test_culinary_count_to_mass_conversion_and_shopping_restock(self):
        # 1. Pantry has 300g of onion
        self.client.post('/add_ingredient', data={'q': 'onion', 'quantity': '300', 'unit': 'g'})
        # 2. Recipe calls for '3 unit' of onion (~450g total, so ~150g / 1 onion short)
        self.client.post('/add_meal', data={'meal_name': 'French Onion Soup'})
        conn = self.get_test_db_connection()
        meal_id = conn.execute("SELECT id FROM meals WHERE name = 'french onion soup'").fetchone()['id']
        conn.close()

        self.client.post(f'/add_ingredient_to_meal/{meal_id}', data={'q': 'onion', 'quantity': '3', 'unit': 'unit'})
        self.client.post('/meal-plan', data={'meal_id': meal_id, 'multiplier': '1'})

        # 3. Restock all from shopping list -> should bring onion stock up to 450g
        res = self.client.post('/meal-plan/restock_all')
        self.assertEqual(res.status_code, 200)

        conn = self.get_test_db_connection()
        ing = conn.execute("SELECT * FROM ingredients WHERE name = 'onion'").fetchone()
        self.assertAlmostEqual(ing['quantity'], 450.0, places=1)
        conn.close()
