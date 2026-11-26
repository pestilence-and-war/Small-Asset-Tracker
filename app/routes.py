import os
from flask import render_template, request, make_response, jsonify
from app import app
from app.database import get_db_connection
from thefuzz import process, fuzz
from app.units import (
    convert_to_base, needs_conversion_prompt, get_conversion_prompt_html,
    get_base_unit_type, get_base_unit, get_new_ingredient_conversion_prompt_html,
    convert_units, format_fraction, convert_from_base, parse_quantity,
    parse_quantity_and_unit, parse_quick_entry, get_category_density,
    get_culinary_defaults, normalize_unit
)
from werkzeug.utils import secure_filename
from app.importer_service import import_recipe_from_text, import_recipe_from_image
from app.api_clients.off_client import OpenFoodFactsClient

off_client = OpenFoodFactsClient()


def get_all_units():
    """Returns lists of mass, volume, and count/container units."""
    mass_units = ['g', 'kg', 'lb', 'oz']
    volume_units = ['ml', 'l', 'fl oz', 'cup', 'tbsp', 'tsp', 'gallon', 'quart', 'pint']
    return mass_units, volume_units


def get_all_categories():
    """Returns a list of all available ingredient categories."""
    return [
        'Alcohol', 'Bakery & Bread', 'Baking', 'Beverages', 'Breakfast & Cereal',
        'Candy', 'Canned Goods', 'Condiments', 'Dairy & Eggs', 'Deli',
        'Dips & Cheeseballs', 'Dry Goods', 'Fresh Produce', 'Frozen Foods',
        'Meat & Seafood', 'Oil & Vinegar', 'Other', 'Pantry', 'Snacks',
        'Soups and Chili mixes', 'Spices'
    ]


def _get_compatible_units_list():
    mass_units, volume_units = get_all_units()
    count_units = ['unit', 'can', 'pkg', 'box', 'bottle', 'jar', 'stick', 'clove', 'slice']
    return count_units + mass_units + volume_units


def get_all_ingredients(view_name='pantry', search_query=None, stock_filter='all', category_filter=None):
    """Fetches ingredients grouped by category, with preferred display unit and linked products count."""
    conn = get_db_connection()
    sql = """
        SELECT
            i.id, i.name, i.category, i.quantity, i.unit, i.base_unit, i.base_unit_type,
            i.density_g_ml, i.unit_weight_g, i.image_url,
            ivu.unit as view_unit,
            (SELECT COUNT(*) FROM products p WHERE p.ingredient_id = i.id) as product_count
        FROM ingredients i
        LEFT JOIN ingredient_view_units ivu ON i.id = ivu.ingredient_id AND ivu.view_name = ?
        WHERE 1=1
    """
    params = [view_name]

    if search_query:
        sql += " AND (i.name LIKE ? OR EXISTS (SELECT 1 FROM products p WHERE p.ingredient_id = i.id AND (p.name LIKE ? OR p.brand LIKE ? OR p.upc LIKE ?)))"
        q_like = f"%{search_query.strip()}%"
        params.extend([q_like, q_like, q_like, q_like])

    if stock_filter == 'in_stock':
        sql += " AND i.quantity > 0.001"
    elif stock_filter == 'out_of_stock':
        sql += " AND i.quantity <= 0.001"

    if category_filter and category_filter != 'all':
        sql += " AND LOWER(i.category) = LOWER(?)"
        params.append(category_filter)

    sql += " ORDER BY i.category, i.name"

    ingredients_raw = conn.execute(sql, tuple(params)).fetchall()
    ingredients_by_category = {}
    all_units = _get_compatible_units_list()

    for item in ingredients_raw:
        item_dict = dict(item)
        base_unit = normalize_unit(item_dict['base_unit'] or item_dict['unit'] or 'unit')
        display_unit = normalize_unit(item_dict['view_unit'] or item_dict['unit'] or base_unit)
        item_dict['base_unit'] = base_unit
        item_dict['display_unit'] = display_unit
        item_dict['compatible_units'] = all_units if display_unit in all_units else [display_unit] + all_units

        base_quantity = float(item_dict['quantity'] or 0)
        if base_unit == display_unit or base_quantity == 0:
            item_dict['display_quantity'] = base_quantity
        else:
            item_dict['display_quantity'] = convert_units(base_quantity, base_unit, display_unit, item_dict['id'], conn=conn)

        category = item_dict['category'] or 'Other'
        if category not in ingredients_by_category:
            ingredients_by_category[category] = []
        ingredients_by_category[category].append(item_dict)

    conn.close()
    return ingredients_by_category


def get_ingredient_by_id(ingredient_id, view_name='pantry', for_editing=False):
    """Fetches a single ingredient by its ID, with display unit, conversions, and linked products."""
    conn = get_db_connection()
    query = """
        SELECT
            i.id, i.name, i.category, i.quantity, i.unit, i.base_unit, i.base_unit_type,
            i.density_g_ml, i.unit_weight_g, i.parent_id, i.image_url,
            ivu.unit as view_unit,
            (SELECT COUNT(*) FROM products p WHERE p.ingredient_id = i.id) as product_count
        FROM ingredients i
        LEFT JOIN ingredient_view_units ivu ON i.id = ivu.ingredient_id AND ivu.view_name = ?
        WHERE i.id = ?
    """
    item = conn.execute(query, (view_name, ingredient_id)).fetchone()
    if not item:
        conn.close()
        return None

    item_dict = dict(item)
    base_unit = normalize_unit(item_dict['base_unit'] or item_dict['unit'] or 'unit')
    display_unit = normalize_unit(item_dict['view_unit'] or item_dict['unit'] or base_unit)
    item_dict['base_unit'] = base_unit
    item_dict['display_unit'] = display_unit

    all_units = _get_compatible_units_list()
    item_dict['compatible_units'] = all_units if display_unit in all_units else [display_unit] + all_units

    if for_editing:
        item_dict['conversions'] = [
            dict(r) for r in conn.execute("SELECT * FROM ingredient_conversions WHERE ingredient_id = ?", (ingredient_id,)).fetchall()
        ]
        item_dict['products'] = [
            dict(r) for r in conn.execute("SELECT * FROM products WHERE ingredient_id = ? ORDER BY name", (ingredient_id,)).fetchall()
        ]

    base_quantity = float(item_dict['quantity'] or 0)
    if base_unit == display_unit or base_quantity == 0:
        item_dict['display_quantity'] = base_quantity
    else:
        item_dict['display_quantity'] = convert_units(base_quantity, base_unit, display_unit, item_dict['id'], conn=conn)

    conn.close()
    return item_dict


def _get_ingredient_total_available_in_base(ingredient, conn):
    """Calculates total stock of an ingredient in its base unit, including any legacy child rows if present."""
    total_base = float(ingredient['quantity'] or 0)
    children = conn.execute("SELECT id, quantity, base_unit FROM ingredients WHERE parent_id = ?", (ingredient['id'],)).fetchall()
    for child in children:
        if child['quantity'] and child['quantity'] > 0:
            try:
                total_base += convert_units(child['quantity'], child['base_unit'], ingredient['base_unit'], child['id'], conn=conn)
            except Exception:
                pass
    return total_base


def get_all_meals_with_readiness(search_query=None, readiness_filter='all'):
    """Fetches all meals and calculates real-time pantry readiness (how many ingredients are in stock)."""
    conn = get_db_connection()
    sql = "SELECT * FROM meals"
    params = []
    if search_query:
        sql += " WHERE name LIKE ? OR category LIKE ?"
        params.extend([f"%{search_query.strip()}%", f"%{search_query.strip()}%"])
    sql += " ORDER BY name"

    meals_raw = conn.execute(sql, tuple(params)).fetchall()
    meals = []

    for m in meals_raw:
        meal = dict(m)
        mi_rows = conn.execute("""
            SELECT mi.quantity as req_qty, mi.unit as req_unit,
                   i.id as ing_id, i.name as ing_name, i.quantity as stock_qty, i.base_unit
            FROM meal_ingredients mi
            JOIN ingredients i ON mi.ingredient_id = i.id
            WHERE mi.meal_id = ?
        """, (meal['id'],)).fetchall()

        total_ings = len(mi_rows)
        in_stock_count = 0
        missing_names = []

        for r in mi_rows:
            req_in_base, _, _ = convert_to_base(r['req_qty'], r['req_unit'], r['ing_id'], conn=conn)
            avail_in_base = _get_ingredient_total_available_in_base(
                {'id': r['ing_id'], 'quantity': r['stock_qty'], 'base_unit': r['base_unit']},
                conn
            )
            if avail_in_base + 1e-4 >= req_in_base:
                in_stock_count += 1
            else:
                missing_names.append(r['ing_name'])

        meal['total_ingredients'] = total_ings
        meal['in_stock_count'] = in_stock_count
        meal['missing_ingredients'] = missing_names
        if total_ings == 0:
            meal['readiness'] = 'empty'
        elif in_stock_count == total_ings:
            meal['readiness'] = 'ready'
        elif in_stock_count >= max(1, total_ings - 2) and in_stock_count / total_ings >= 0.5:
            meal['readiness'] = 'almost'
        else:
            meal['readiness'] = 'missing'

        if readiness_filter == 'ready' and meal['readiness'] != 'ready':
            continue
        if readiness_filter == 'almost' and meal['readiness'] not in ('ready', 'almost'):
            continue

        meals.append(meal)

    conn.close()
    return meals


def get_all_meals():
    """Returns all meals with readiness enrichment."""
    return get_all_meals_with_readiness()


def get_dashboard_stats():
    """Returns quick summary metrics for the header / dashboard."""
    conn = get_db_connection()
    total_ings = conn.execute("SELECT COUNT(*) FROM ingredients").fetchone()[0]
    in_stock_ings = conn.execute("SELECT COUNT(*) FROM ingredients WHERE quantity > 0.001").fetchone()[0]
    total_meals = conn.execute("SELECT COUNT(*) FROM meals").fetchone()[0]
    total_products = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    plan_count = conn.execute("SELECT COUNT(*) FROM meal_plan_items").fetchone()[0]
    conn.close()
    return {
        'total_ingredients': total_ings,
        'in_stock_ingredients': in_stock_ings,
        'total_meals': total_meals,
        'total_products': total_products,
        'planned_meals': plan_count,
    }


@app.route('/')
def index():
    """Renders the unified Pantry & Kitchen Hub."""
    stock_filter = request.args.get('stock', 'all')
    query = request.args.get('q', '')
    ingredients = get_all_ingredients(search_query=query, stock_filter=stock_filter)
    meals = get_all_meals_with_readiness()
    stats = get_dashboard_stats()
    categories = get_all_categories()
    if 'HX-Request' in request.headers:
        return render_template('_home_content.html', ingredients=ingredients, meals=meals, stats=stats, categories=categories, stock_filter=stock_filter, query=query)
    return render_template('index.html', ingredients=ingredients, meals=meals, stats=stats, categories=categories, stock_filter=stock_filter, query=query)


@app.route('/pantry')
def pantry():
    """Renders the Pantry workspace or filtered ingredients list partial."""
    query = request.args.get('q')
    stock_filter = request.args.get('stock', 'all')
    category_filter = request.args.get('category', 'all')
    ingredients = get_all_ingredients(search_query=query, stock_filter=stock_filter, category_filter=category_filter)
    stats = get_dashboard_stats()
    categories = get_all_categories()

    if 'HX-Request' in request.headers and request.headers.get('HX-Target') == 'ingredient-list-container':
        return render_template('_ingredients_list.html', ingredients=ingredients, show_edit_buttons=True)

    if 'HX-Request' in request.headers:
        return render_template('pantry.html', ingredients=ingredients, stats=stats, categories=categories, stock_filter=stock_filter, query=query or '')
    return render_template('index.html', page_content=render_template('pantry.html', ingredients=ingredients, stats=stats, categories=categories, stock_filter=stock_filter, query=query or ''))


@app.route('/scanner')
def scanner():
    """Renders the Smart Barcode Scanner & Product Mapping hub."""
    conn = get_db_connection()
    products = [dict(r) for r in conn.execute("""
        SELECT p.*, i.name as ingredient_name, i.category as ingredient_category
        FROM products p
        LEFT JOIN ingredients i ON p.ingredient_id = i.id
        ORDER BY p.created_at DESC, p.name ASC
    """).fetchall()]
    all_ingredients = [dict(r) for r in conn.execute("SELECT id, name, category FROM ingredients ORDER BY name").fetchall()]
    conn.close()

    if 'HX-Request' in request.headers:
        return render_template('scanner.html', products=products, all_ingredients=all_ingredients)
    return render_template('index.html', page_content=render_template('scanner.html', products=products, all_ingredients=all_ingredients))


@app.route('/api/add_item_by_upc', methods=['POST'])
def add_item_by_upc():
    """Handles adding or deducting an ingredient via a UPC barcode scan.

    Supports `mode`: 'add' (default, unpack groceries) or 'deduct' (use/toss item),
    and `multiplier` (default 1.0).
    Looks up local `products` (and `upc_data`) first, then Open Food Facts.
    """
    data = request.get_json() or {}
    if 'upc' not in data:
        return jsonify({'status': 'error', 'message': 'Invalid request. Missing UPC barcode.'}), 400

    upc = str(data['upc']).strip()
    mode = data.get('mode', 'add')  # 'add' or 'deduct'
    try:
        multiplier = float(data.get('multiplier', 1.0))
    except (ValueError, TypeError):
        multiplier = 1.0

    conn = get_db_connection()
    try:
        with conn:
            # 1. Check local `products` table (and fallback to `upc_data`)
            prod = conn.execute("SELECT * FROM products WHERE upc = ?", (upc,)).fetchone()
            if not prod:
                upc_legacy = conn.execute("SELECT * FROM upc_data WHERE upc = ?", (upc,)).fetchone()
                if upc_legacy:
                    prod = {
                        'upc': upc_legacy['upc'],
                        'name': upc_legacy['name'],
                        'brand': upc_legacy['brand'],
                        'ingredient_id': upc_legacy['ingredient_id'],
                        'package_quantity': upc_legacy['quantity'] or 1.0,
                        'package_unit': upc_legacy['unit'] or 'unit',
                        'image_url': upc_legacy['image_url'],
                    }

            brand = None
            image_url = None
            ingredient_id = None

            if prod:
                product_title = prod['name']
                brand = prod['brand']
                item_quantity = float(prod['package_quantity'] or 1.0)
                item_unit = normalize_unit(prod['package_unit'] or 'unit')
                ingredient_id = prod['ingredient_id']
                image_url = prod['image_url']
                local_category = 'Other'
                item_name = product_title.strip().lower()
            else:
                # Query Open Food Facts API
                off_data = off_client.get_product_by_barcode(upc)
                if not off_data:
                    return jsonify({
                        'status': 'not_found',
                        'upc': upc,
                        'message': f'Barcode {upc} not recognized. Map it once below and it will scan instantly next time!'
                    }), 200

                product_title = off_data['name'].strip()
                item_name = product_title.lower()
                category = off_data.get('category', 'Other')
                image_url = off_data.get('image_url')
                brand = off_data.get('brand')

                cat_map = {
                    "Beverages": "Beverages", "Sodas": "Beverages", "Waters": "Beverages", "Fruit Juices": "Beverages",
                    "Canned Foods": "Canned Goods", "Plant Based Foods": "Fresh Produce",
                    "Groceries": "Pantry", "Snacks": "Snacks", "Condiments": "Condiments", "Baking": "Baking",
                    "Dairies": "Dairy & Eggs", "Cheeses": "Dairy & Eggs", "Meats": "Meat & Seafood"
                }
                local_category = cat_map.get(category, "Other")

                item_quantity = 1.0
                item_unit = 'unit'
                if off_data.get('quantity_str'):
                    parsed_qty, parsed_unit = parse_quantity_and_unit(off_data['quantity_str'])
                    if parsed_qty is not None and parsed_unit:
                        item_quantity = parsed_qty
                        item_unit = normalize_unit(parsed_unit)

                if not item_name:
                    return jsonify({'status': 'not_found', 'upc': upc, 'message': f'Barcode {upc} found but missing item name.'}), 200

            # Resolve target generic ingredient
            ingredient = None
            if ingredient_id:
                ingredient = conn.execute("SELECT * FROM ingredients WHERE id = ?", (ingredient_id,)).fetchone()

            if not ingredient:
                # Exact match first
                ingredient = conn.execute("SELECT * FROM ingredients WHERE name = ?", (item_name,)).fetchone()

            if not ingredient:
                # Smart generic ingredient matching: check if any existing generic ingredient name is contained in the scanned name
                all_ings = conn.execute("SELECT * FROM ingredients").fetchall()
                best_cand = None
                best_len = 0
                for cand in all_ings:
                    c_name = cand['name'].lower()
                    if len(c_name) >= 3 and (c_name in item_name or item_name in c_name):
                        if len(c_name) > best_len:
                            best_cand = cand
                            best_len = len(c_name)
                if best_cand:
                    ingredient = best_cand

            effective_qty = item_quantity * multiplier

            if ingredient:
                ingredient_id = ingredient['id']
                generic_name = ingredient['name']
                qty_delta_base, _, _ = convert_to_base(effective_qty, item_unit, ingredient_id=ingredient_id, conn=conn)
                if mode == 'deduct':
                    new_qty = max(0.0, float(ingredient['quantity'] or 0) - qty_delta_base)
                    conn.execute("UPDATE ingredients SET quantity = ? WHERE id = ?", (new_qty, ingredient_id))
                    action_verb = "Deducted"
                    prep = "from"
                else:
                    conn.execute("UPDATE ingredients SET quantity = quantity + ? WHERE id = ?", (qty_delta_base, ingredient_id))
                    action_verb = "Added"
                    prep = "to"

                if image_url and not ingredient['image_url']:
                    conn.execute("UPDATE ingredients SET image_url = ? WHERE id = ?", (image_url, ingredient_id))

                message = f"{action_verb} {format_fraction(effective_qty)} {item_unit} {prep} {generic_name.title()}."
            else:
                # Create new generic ingredient
                base_unit_type = get_base_unit_type(item_unit)
                base_unit = get_base_unit(base_unit_type)
                density, unit_weight = get_culinary_defaults(item_name, local_category)
                converted_quantity, _, _ = convert_to_base(effective_qty, item_unit, density_g_ml=density, conn=conn)
                initial_qty = 0.0 if mode == 'deduct' else converted_quantity

                cursor = conn.execute("""
                    INSERT INTO ingredients (name, quantity, unit, base_unit, base_unit_type, category, density_g_ml, unit_weight_g, image_url)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (item_name, initial_qty, item_unit, base_unit, base_unit_type, local_category, density, unit_weight, image_url))
                ingredient_id = cursor.lastrowid
                generic_name = item_name
                conn.execute(
                    "INSERT OR REPLACE INTO ingredient_view_units (ingredient_id, view_name, unit) VALUES (?, 'pantry', ?)",
                    (ingredient_id, item_unit)
                )
                message = f"Created & added {generic_name.title()} ({format_fraction(effective_qty)} {item_unit})."

            # Save/update barcode mapping in both `products` and `upc_data`
            conn.execute("""
                INSERT OR REPLACE INTO products (upc, name, brand, ingredient_id, package_quantity, package_unit, image_url)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (upc, product_title.title(), brand, ingredient_id, item_quantity, item_unit, image_url))

            conn.execute("""
                INSERT OR REPLACE INTO upc_data (upc, name, brand, quantity, unit, ingredient_id, image_url)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (upc, generic_name, brand, item_quantity, item_unit, ingredient_id, image_url))

            updated_ing = get_ingredient_by_id(ingredient_id, 'pantry')

            return jsonify({
                'status': 'success',
                'message': message,
                'name': product_title.title(),
                'generic_name': generic_name.title(),
                'ingredient_id': ingredient_id,
                'brand': brand,
                'quantity': effective_qty,
                'unit': item_unit,
                'new_stock_display': f"{format_fraction(updated_ing['display_quantity'])} {updated_ing['display_unit']}" if updated_ing else "",
                'image_url': image_url,
                'upc': upc
            })

    except Exception as e:
        print(f"Error in add_item_by_upc: {e}")
        return jsonify({'status': 'error', 'message': f"Could not process barcode: {str(e)}"}), 200


@app.route('/api/link_upc', methods=['POST'])
def link_upc():
    """Manually maps a UPC barcode to a generic ingredient (existing or new) and updates stock."""
    data = request.get_json() or {}
    if 'upc' not in data or ('name' not in data and 'ingredient_id' not in data):
        return jsonify({'status': 'error', 'message': 'Missing UPC or ingredient name.'}), 400

    upc = str(data['upc']).strip()
    product_name = str(data.get('product_name') or data.get('name') or '').strip()
    generic_name = str(data.get('name') or product_name).strip().lower()
    brand = str(data.get('brand', '')).strip() or None
    quantity = float(data.get('quantity', 1.0))
    unit = normalize_unit(str(data.get('unit', 'unit')).strip().lower())
    category = str(data.get('category', 'Other')).strip()
    target_ing_id = data.get('ingredient_id')
    add_stock = data.get('add_stock', True)

    conn = get_db_connection()
    try:
        with conn:
            ingredient = None
            if target_ing_id:
                ingredient = conn.execute("SELECT * FROM ingredients WHERE id = ?", (int(target_ing_id),)).fetchone()
            if not ingredient and generic_name:
                ingredient = conn.execute("SELECT * FROM ingredients WHERE name = ?", (generic_name,)).fetchone()

            if ingredient:
                ingredient_id = ingredient['id']
                generic_name = ingredient['name']
                if add_stock:
                    qty_base, _, _ = convert_to_base(quantity, unit, ingredient_id=ingredient_id, conn=conn)
                    conn.execute("UPDATE ingredients SET quantity = quantity + ? WHERE id = ?", (qty_base, ingredient_id))
            else:
                base_unit_type = get_base_unit_type(unit)
                base_unit = get_base_unit(base_unit_type)
                density, unit_weight = get_culinary_defaults(generic_name, category)
                qty_base, _, _ = convert_to_base(quantity, unit, density_g_ml=density, conn=conn)
                initial_qty = qty_base if add_stock else 0.0

                cursor = conn.execute("""
                    INSERT INTO ingredients (name, quantity, unit, base_unit, base_unit_type, category, density_g_ml, unit_weight_g)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (generic_name, initial_qty, unit, base_unit, base_unit_type, category, density, unit_weight))
                ingredient_id = cursor.lastrowid
                conn.execute(
                    "INSERT OR REPLACE INTO ingredient_view_units (ingredient_id, view_name, unit) VALUES (?, 'pantry', ?)",
                    (ingredient_id, unit)
                )

            display_prod_name = (product_name or generic_name).title()
            conn.execute("""
                INSERT OR REPLACE INTO products (upc, name, brand, ingredient_id, package_quantity, package_unit)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (upc, display_prod_name, brand, ingredient_id, quantity, unit))

            conn.execute("""
                INSERT OR REPLACE INTO upc_data (upc, name, brand, quantity, unit, ingredient_id)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (upc, generic_name, brand, quantity, unit, ingredient_id))

        return jsonify({
            'status': 'success',
            'ingredient_id': ingredient_id,
            'generic_name': generic_name.title(),
            'message': f"Linked barcode {upc} -> {generic_name.title()} ({format_fraction(quantity)} {unit})!"
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@app.route('/delete_product/<upc>', methods=['DELETE'])
def delete_product(upc):
    """Deletes a learned product/barcode mapping."""
    conn = get_db_connection()
    with conn:
        conn.execute("DELETE FROM products WHERE upc = ?", (upc,))
        conn.execute("DELETE FROM upc_data WHERE upc = ?", (upc,))
    conn.close()
    return ""


@app.route('/add_ingredient', methods=['POST'])
def add_ingredient():
    """Adds a new ingredient or updates the quantity of an existing one.

    Supports both traditional separate fields (`q`, `quantity`, `unit`, `category`)
    AND natural language quick entry in `q` (e.g. `2 lb ground beef` or `3 cans black beans`)
    as well as `mode=deduct`.
    """
    raw_q = request.form.get('q', '').strip()
    qty_str = request.form.get('quantity', '').strip()
    unit_str = request.form.get('unit', '').strip()
    category = request.form.get('category', 'Other').strip() or 'Other'
    mode = request.form.get('mode', 'add')

    if not raw_q:
        return render_template('_ingredients_list.html', ingredients=get_all_ingredients(), show_edit_buttons=True)

    # If quantity or unit weren't explicitly provided, or if raw_q starts with a number like "2 lb ground beef", parse quick entry
    if not unit_str or (raw_q[0].isdigit() and (not qty_str or qty_str == '1')):
        parsed_qty, parsed_unit, parsed_name = parse_quick_entry(raw_q)
        if parsed_name:
            ingredient_name = parsed_name
            quantity = parsed_qty if (not qty_str or qty_str == '1') else parse_quantity(qty_str)
            unit = normalize_unit(unit_str) if unit_str else parsed_unit
        else:
            ingredient_name = raw_q.lower()
            try:
                quantity = parse_quantity(qty_str or '1')
            except (ValueError, TypeError):
                quantity = 1.0
            unit = normalize_unit(unit_str or 'unit')
    else:
        ingredient_name = raw_q.lower()
        try:
            quantity = parse_quantity(qty_str or '0')
        except (ValueError, TypeError):
            quantity = 0.0
        unit = normalize_unit(unit_str)

    conn = get_db_connection()
    try:
        with conn:
            ingredient = conn.execute("SELECT * FROM ingredients WHERE name = ?", (ingredient_name,)).fetchone()

            if ingredient:
                converted_quantity, _, _ = convert_to_base(quantity, unit, ingredient['id'], conn=conn)
                if mode == 'deduct':
                    new_qty = max(0.0, float(ingredient['quantity'] or 0) - converted_quantity)
                    conn.execute("UPDATE ingredients SET quantity = ? WHERE id = ?", (new_qty, ingredient['id']))
                else:
                    conn.execute("UPDATE ingredients SET quantity = quantity + ? WHERE id = ?", (converted_quantity, ingredient['id']))
                # Also update the preferred display unit to the unit the user just used
                conn.execute("UPDATE ingredients SET unit = ? WHERE id = ?", (unit, ingredient['id']))
                conn.execute("""
                    INSERT INTO ingredient_view_units (ingredient_id, view_name, unit)
                    VALUES (?, 'pantry', ?)
                    ON CONFLICT(ingredient_id, view_name) DO UPDATE SET unit = excluded.unit
                """, (ingredient['id'], unit))
            else:
                base_unit_type = get_base_unit_type(unit) or 'count'
                base_unit = get_base_unit(base_unit_type)
                density, unit_weight = get_culinary_defaults(ingredient_name, category)
                converted_quantity, _, _ = convert_to_base(quantity, unit, density_g_ml=density, conn=conn)
                initial_qty = 0.0 if mode == 'deduct' else converted_quantity

                cur = conn.execute("""
                    INSERT INTO ingredients (name, category, quantity, unit, base_unit, base_unit_type, density_g_ml, unit_weight_g)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (ingredient_name, category, initial_qty, unit, base_unit, base_unit_type, density, unit_weight))
                new_id = cur.lastrowid
                conn.execute("""
                    INSERT OR REPLACE INTO ingredient_view_units (ingredient_id, view_name, unit)
                    VALUES (?, 'pantry', ?)
                """, (new_id, unit))
    except Exception as e:
        print(f"Error in add_ingredient: {e}")
    finally:
        conn.close()

    ingredients = get_all_ingredients()
    return render_template('_ingredients_list.html', ingredients=ingredients, show_edit_buttons=True)


@app.route('/search')
def search():
    """Searches for ingredients based on a query string."""
    query = request.args.get('q', '').strip().lower()
    ingredients = []
    if query:
        conn = get_db_connection()
        all_ingredients_raw = conn.execute("SELECT id, name FROM ingredients").fetchall()
        all_ingredients_map = {ing['name']: ing['id'] for ing in all_ingredients_raw}
        matches = process.extract(query, all_ingredients_map.keys(), limit=6, scorer=fuzz.token_set_ratio)
        for name, score in matches:
            if score > 50:
                ingredient = conn.execute("SELECT * FROM ingredients WHERE id = ?", (all_ingredients_map[name],)).fetchone()
                ingredients.append(ingredient)
        conn.close()

    return render_template('_search_results.html', ingredients=ingredients)


@app.route('/search_pantry_ingredients')
def search_pantry_ingredients():
    """Autocomplete suggestions for the Pantry Quick-Add bar."""
    raw_query = request.args.get('q', '').strip()
    _, _, parsed_name = parse_quick_entry(raw_query)
    query = (parsed_name or raw_query).strip().lower()

    ingredients = []
    if query:
        conn = get_db_connection()
        all_ingredients_raw = conn.execute("SELECT id, name, unit, base_unit, category FROM ingredients").fetchall()
        all_ingredients_map = {ing['name']: dict(ing) for ing in all_ingredients_raw}
        matches = process.extract(query, all_ingredients_map.keys(), limit=6, scorer=fuzz.token_set_ratio)

        found_names = set()
        for name, score in matches:
            if score > 55 and name not in found_names:
                ingredients.append(all_ingredients_map[name])
                found_names.add(name)

        if query not in found_names:
            ingredients.append({'name': query, 'is_new': True})
        conn.close()

    return render_template('_ingredient_search_results.html', ingredients=ingredients, query=query)


@app.route('/update_quantity', methods=['POST'])
def update_quantity():
    """Updates the quantity of an ingredient by a given delta (`change`) in its current display unit."""
    ingredient_id = int(request.form['id'])
    view_name = request.form.get('view_name', 'pantry')

    conn = get_db_connection()
    try:
        with conn:
            change = float(request.form['change'])
            display_unit = normalize_unit(request.form.get('unit', 'unit'))
            change_in_base_unit, _, _ = convert_to_base(abs(change), display_unit, ingredient_id, conn=conn)
            if change < 0:
                change_in_base_unit = -change_in_base_unit

            conn.execute(
                "UPDATE ingredients SET quantity = MAX(0, quantity + ?) WHERE id = ?",
                (change_in_base_unit, ingredient_id)
            )
    except Exception as e:
        print(f"Error in update_quantity: {e}")
    finally:
        conn.close()

    ingredient = get_ingredient_by_id(ingredient_id, view_name)
    if not ingredient:
        return "Ingredient not found", 404

    return render_template('_ingredient_item.html', ingredient=ingredient, show_edit_buttons=True, view_name=view_name)


@app.route('/update_ingredient/<int:ing_id>', methods=['POST'])
def update_ingredient_legacy(ing_id):
    """Handles direct quantity set or +/- step from `_ingredient_item.html`."""
    view_name = request.form.get('view_name', 'pantry')
    conn = get_db_connection()
    try:
        with conn:
            ing = get_ingredient_by_id(ing_id, view_name)
            if not ing:
                return "Not found", 404
            display_unit = normalize_unit(request.form.get('unit') or ing['display_unit'])
            if 'change' in request.form:
                delta = float(request.form['change'])
                delta_base, _, _ = convert_to_base(abs(delta), display_unit, ing_id, conn=conn)
                if delta < 0:
                    delta_base = -delta_base
                conn.execute("UPDATE ingredients SET quantity = MAX(0, quantity + ?) WHERE id = ?", (delta_base, ing_id))
            elif 'quantity' in request.form:
                new_qty = max(0.0, parse_quantity(request.form['quantity']))
                qty_base, _, _ = convert_to_base(new_qty, display_unit, ing_id, conn=conn)
                conn.execute("UPDATE ingredients SET quantity = ? WHERE id = ?", (qty_base, ing_id))
    except Exception as e:
        print(f"Error in update_ingredient_legacy: {e}")
    finally:
        conn.close()

    ingredient = get_ingredient_by_id(ing_id, view_name)
    return render_template('_ingredient_item.html', ingredient=ingredient, show_edit_buttons=True, view_name=view_name)


@app.route('/zero_ingredient/<int:ing_id>', methods=['POST'])
def zero_ingredient(ing_id):
    """Quickly marks an ingredient as Out of Stock (quantity = 0)."""
    view_name = request.form.get('view_name', 'pantry')
    conn = get_db_connection()
    with conn:
        conn.execute("UPDATE ingredients SET quantity = 0 WHERE id = ?", (ing_id,))
    conn.close()
    ingredient = get_ingredient_by_id(ing_id, view_name)
    return render_template('_ingredient_item.html', ingredient=ingredient, show_edit_buttons=True, view_name=view_name)


@app.route('/add_conversion', methods=['POST'])
def add_conversion():
    """Adds a new ingredient-specific unit conversion."""
    ingredient_id = int(request.form['ingredient_id'])
    from_unit = normalize_unit(request.form['from_unit'])
    to_unit = normalize_unit(request.form['to_unit'])
    original_quantity = float(request.form.get('quantity_to_add', 0))
    original_unit = normalize_unit(request.form.get('unit_to_add', from_unit))

    if request.form.get('is_total_conversion') == 'true':
        total_target_quantity = float(request.form['total_target_quantity'])
        factor = total_target_quantity / original_quantity
    else:
        factor = float(request.form['factor'])

    conn = get_db_connection()
    try:
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO ingredient_conversions (ingredient_id, from_unit, to_unit, factor) VALUES (?, ?, ?, ?)",
                (ingredient_id, from_unit, to_unit, factor)
            )
            if original_quantity > 0:
                converted_quantity, _, _ = convert_to_base(original_quantity, original_unit, ingredient_id, conn=conn)
                conn.execute("UPDATE ingredients SET quantity = quantity + ? WHERE id = ?", (converted_quantity, ingredient_id))
    finally:
        conn.close()

    ingredients = get_all_ingredients()
    return render_template('_ingredients_list.html', ingredients=ingredients, show_edit_buttons=True)


@app.route('/delete_conversion/<int:conversion_id>', methods=['DELETE'])
def delete_conversion(conversion_id):
    """Deletes an ingredient-specific unit conversion."""
    ingredient_id = request.args.get('ingredient_id')
    conn = get_db_connection()
    with conn:
        conn.execute("DELETE FROM ingredient_conversions WHERE id = ?", (conversion_id,))
    conn.close()
    return edit_ingredient_form(int(ingredient_id))


@app.route('/add_conversion_manual', methods=['POST'])
def add_conversion_manual():
    """Adds a manual ingredient-specific unit conversion and returns the edit form."""
    ingredient_id = int(request.form['ingredient_id'])
    from_unit = normalize_unit(request.form['from_unit'])
    to_unit = normalize_unit(request.form['to_unit'])
    factor = float(request.form['factor'])

    conn = get_db_connection()
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO ingredient_conversions (ingredient_id, from_unit, to_unit, factor) VALUES (?, ?, ?, ?)",
            (ingredient_id, from_unit, to_unit, factor)
        )
    conn.close()
    return edit_ingredient_form(ingredient_id)


@app.route('/add_new_ingredient_with_density', methods=['POST'])
def add_new_ingredient_with_density():
    """Adds a new ingredient with a specified density."""
    ingredient_name = request.form['ingredient_name'].strip().lower()
    original_quantity = float(request.form['original_quantity'])
    original_unit = normalize_unit(request.form['original_unit'])
    density_g_ml = float(request.form['density_g_ml'])

    conn = get_db_connection()
    try:
        with conn:
            cursor = conn.cursor()
            cursor.execute(
                'INSERT INTO ingredients (name, quantity, unit, base_unit, base_unit_type, density_g_ml) VALUES (?, 0, ?, ?, ?, ?)',
                (ingredient_name, original_unit, 'g', 'mass', density_g_ml)
            )
            ingredient_id = cursor.lastrowid
            converted_quantity, _, _ = convert_to_base(original_quantity, original_unit, ingredient_id, conn=conn)
            conn.execute("UPDATE ingredients SET quantity = ? WHERE id = ?", (converted_quantity, ingredient_id))
    finally:
        conn.close()

    ingredients = get_all_ingredients()
    return render_template('_ingredients_list.html', ingredients=ingredients, show_edit_buttons=True)


@app.route('/start_cooking_session', methods=['POST'])
def start_cooking_session():
    """Starts a cooking session for a selected meal with scaled ingredient checklist."""
    meal_id = request.form.get('meal_id')
    try:
        portion = float(request.form.get('portion', 1.0))
    except (ValueError, TypeError):
        portion = 1.0

    if not meal_id:
        return "Error: No meal selected", 400

    conn = get_db_connection()
    meal = conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
    if not meal:
        conn.close()
        return "Error: Meal not found", 404

    meal_ingredients_raw = conn.execute("""
        SELECT
            i.id, i.name, i.quantity as pantry_quantity, i.unit as preferred_unit, i.base_unit, i.base_unit_type,
            mi.quantity as recipe_quantity, mi.unit as recipe_unit,
            ivu.unit as cooking_view_unit
        FROM ingredients i
        JOIN meal_ingredients mi ON i.id = mi.ingredient_id
        LEFT JOIN ingredient_view_units ivu ON i.id = ivu.ingredient_id AND ivu.view_name = 'cooking'
        WHERE mi.meal_id = ?
        ORDER BY i.category, i.name
    """, (meal_id,)).fetchall()

    recipe_items = []
    missing_conversions = []
    for item_raw in meal_ingredients_raw:
        item = dict(item_raw)
        required_quantity_recipe_unit = float(item['recipe_quantity']) * portion
        required_quantity_base, _, _ = convert_to_base(required_quantity_recipe_unit, item['recipe_unit'], item['id'], conn=conn)

        display_unit = normalize_unit(item['cooking_view_unit'] or item['recipe_unit'] or item['preferred_unit'] or item['base_unit'])
        display_quantity_required = convert_units(required_quantity_base, item['base_unit'], display_unit, item['id'], conn=conn)

        total_pantry_base = _get_ingredient_total_available_in_base(
            {'id': item['id'], 'quantity': item['pantry_quantity'], 'base_unit': item['base_unit']},
            conn
        )
        display_quantity_pantry = convert_units(total_pantry_base, item['base_unit'], display_unit, item['id'], conn=conn)

        # Available stock options (canonical ingredient + any legacy children if present)
        options_raw = conn.execute("""
            SELECT id, name, quantity, base_unit
            FROM ingredients
            WHERE id = ? OR parent_id = ?
        """, (item['id'], item['id'])).fetchall()

        available_options = []
        for opt in options_raw:
            stock_display = convert_units(opt['quantity'], opt['base_unit'], display_unit, opt['id'], conn=conn)
            stock_text = f"{format_fraction(stock_display)} {display_unit} in stock"
            available_options.append({
                "id": opt['id'],
                "name": opt['name'].title(),
                "stock_text": stock_text,
                "quantity_base": opt['quantity'],
                "selected": opt['id'] == item['id']
            })

        recipe_items.append({
            "ingredient": {
                "id": item['id'],
                "name": item['name'],
                "display_unit": display_unit
            },
            "display_quantity_required": display_quantity_required,
            "display_quantity_pantry": display_quantity_pantry,
            "required_quantity_base": required_quantity_base,
            "pantry_quantity_base": total_pantry_base,
            "in_stock": total_pantry_base + 1e-4 >= required_quantity_base,
            "available_options": available_options
        })

    conn.close()

    if 'HX-Request' in request.headers:
        return render_template('cooking_mode.html', meal=meal, portion=portion, recipe_items=recipe_items, missing_conversions=missing_conversions)
    return render_template('index.html', page_content=render_template('cooking_mode.html', meal=meal, portion=portion, recipe_items=recipe_items, missing_conversions=missing_conversions))


@app.route('/update_ingredient_display_unit/<int:ingredient_id>', methods=['POST'])
def update_ingredient_display_unit(ingredient_id):
    """Updates the preferred display unit for an ingredient and converts its display seamlessly."""
    new_unit = normalize_unit(request.form.get('unit'))
    view_name = request.form.get('view_name', 'pantry')

    if not new_unit:
        return "No unit provided", 400

    conn = get_db_connection()
    try:
        with conn:
            conn.execute("UPDATE ingredients SET unit = ? WHERE id = ?", (new_unit, ingredient_id))
            conn.execute("""
                INSERT INTO ingredient_view_units (ingredient_id, view_name, unit)
                VALUES (?, ?, ?)
                ON CONFLICT(ingredient_id, view_name) DO UPDATE SET unit = excluded.unit
            """, (ingredient_id, view_name, new_unit))
    finally:
        conn.close()

    ingredient = get_ingredient_by_id(ingredient_id, view_name)
    return render_template('_ingredient_item.html', ingredient=ingredient, show_edit_buttons=True, view_name=view_name)


@app.route('/ingredient/<int:ing_id>')
def get_ingredient(ing_id):
    """Fetches and renders a single ingredient item."""
    view_name = request.args.get('view_name', 'pantry')
    ingredient = get_ingredient_by_id(ing_id, view_name=view_name)
    return render_template('_ingredient_item.html', ingredient=ingredient, show_edit_buttons=True, view_name=view_name)


@app.route('/edit_ingredient_form/<int:ing_id>')
def edit_ingredient_form(ing_id):
    """Renders the inline/modal form for editing an ingredient."""
    view_name = request.args.get('view_name', 'pantry')
    ingredient = get_ingredient_by_id(ing_id, view_name, for_editing=True)
    categories = get_all_categories()
    return render_template('_edit_ingredient_form.html', ingredient=ingredient, view_name=view_name, categories=categories)


@app.route('/edit_ingredient/<int:ing_id>', methods=['POST'])
def edit_ingredient(ing_id):
    """Saves changes to an ingredient's name, stock, preferred unit, category, density, and piece weight."""
    view_name = request.form.get('view_name', 'pantry')
    new_name = request.form.get('name', '').strip().lower()
    new_quantity_str = request.form.get('quantity', '0')
    new_unit = normalize_unit(request.form.get('unit', 'unit'))
    new_category = request.form.get('category', 'Other')
    density_g_ml_str = request.form.get('density_g_ml', '').strip()
    unit_weight_g_str = request.form.get('unit_weight_g', '').strip()

    manual_from = request.form.get('manual_from_unit', '').strip().lower()
    manual_factor = request.form.get('manual_factor', '').strip()
    manual_to = request.form.get('manual_to_unit', '').strip().lower()

    if not new_name or not new_unit:
        ingredient = get_ingredient_by_id(ing_id, view_name)
        return render_template('_ingredient_item.html', ingredient=ingredient, show_edit_buttons=True, view_name=view_name)

    conn = get_db_connection()
    try:
        with conn:
            new_quantity = parse_quantity(new_quantity_str)
            cul_d, cul_w = get_culinary_defaults(new_name, new_category)
            density_g_ml = float(density_g_ml_str) if density_g_ml_str else cul_d
            unit_weight_g = float(unit_weight_g_str) if unit_weight_g_str else cul_w

            conn.execute("""
                UPDATE ingredients
                SET name = ?, category = ?, unit = ?, density_g_ml = ?, unit_weight_g = ?
                WHERE id = ?
            """, (new_name, new_category, new_unit, density_g_ml, unit_weight_g, ing_id))

            if manual_from and manual_factor and manual_to:
                conn.execute(
                    "INSERT OR REPLACE INTO ingredient_conversions (ingredient_id, from_unit, to_unit, factor) VALUES (?, ?, ?, ?)",
                    (ing_id, normalize_unit(manual_from), normalize_unit(manual_to), float(manual_factor))
                )

            quantity_in_base, final_base_unit, final_base_unit_type = convert_to_base(new_quantity, new_unit, ing_id, conn=conn)
            conn.execute(
                "UPDATE ingredients SET quantity = ?, base_unit = ?, base_unit_type = ? WHERE id = ?",
                (quantity_in_base, final_base_unit, final_base_unit_type, ing_id)
            )

            conn.execute("""
                INSERT INTO ingredient_view_units (ingredient_id, view_name, unit) VALUES (?, ?, ?)
                ON CONFLICT(ingredient_id, view_name) DO UPDATE SET unit = excluded.unit
            """, (ing_id, view_name, new_unit))

    except (ValueError, TypeError) as e:
        print(f"Error in edit_ingredient: {e}")
    finally:
        conn.close()

    ingredient = get_ingredient_by_id(ing_id, view_name)
    return render_template('_ingredient_item.html', ingredient=ingredient, show_edit_buttons=True, view_name=view_name)


@app.route('/update_ingredient_details/<int:ing_id>', methods=['POST'])
def update_ingredient_details(ing_id):
    """Legacy route for updating ingredient details including density."""
    view_name = request.form.get('view_name', 'pantry')
    new_name = request.form.get('new_name', '').strip().lower()
    new_quantity_str = request.form.get('new_quantity', '0')
    new_unit = normalize_unit(request.form.get('new_unit', 'unit'))
    density_g_ml_str = request.form.get('density_g_ml', '1.0')

    conn = get_db_connection()
    try:
        with conn:
            new_quantity = parse_quantity(new_quantity_str)
            density_g_ml = float(density_g_ml_str)
            new_unit_type = get_base_unit_type(new_unit)
            new_base_unit = get_base_unit(new_unit_type)

            conn.execute("UPDATE ingredients SET density_g_ml = ?, unit = ? WHERE id = ?", (density_g_ml, new_unit, ing_id))
            quantity_in_base, _, _ = convert_to_base(new_quantity, new_unit, ing_id, conn=conn)
            conn.execute(
                "UPDATE ingredients SET name = ?, quantity = ?, base_unit = ?, base_unit_type = ? WHERE id = ?",
                (new_name, quantity_in_base, new_base_unit, new_unit_type, ing_id)
            )
            conn.execute("""
                INSERT INTO ingredient_view_units (ingredient_id, view_name, unit) VALUES (?, ?, ?)
                ON CONFLICT(ingredient_id, view_name) DO UPDATE SET unit = excluded.unit
            """, (ing_id, view_name, new_unit))
    finally:
        conn.close()

    ingredient = get_ingredient_by_id(ing_id, view_name)
    return render_template('_ingredient_item.html', ingredient=ingredient, show_edit_buttons=True, view_name=view_name)


@app.route('/delete_ingredient/<int:ing_id>', methods=['DELETE'])
def delete_ingredient(ing_id):
    """Deletes an ingredient from the database."""
    conn = get_db_connection()
    try:
        with conn:
            conn.execute("DELETE FROM meal_ingredients WHERE ingredient_id = ?", (ing_id,))
            conn.execute("DELETE FROM ingredients WHERE id = ?", (ing_id,))
    finally:
        conn.close()
    return ""


def _ensure_default_meal_plan(conn):
    meal_plan = conn.execute("SELECT * FROM meal_plans WHERE name = 'default'").fetchone()
    if not meal_plan:
        cur = conn.execute("INSERT INTO meal_plans (name) VALUES ('default')")
        return cur.lastrowid
    return meal_plan['id']


@app.route('/meal-plan/export')
def meal_plan_export():
    """Exports the current shopping list to JSON."""
    conn = get_db_connection()
    meal_plan_id = _ensure_default_meal_plan(conn)
    conn.close()
    shopping_list = generate_shopping_list(meal_plan_id)
    return jsonify(shopping_list)


@app.route('/meal-plan/remove/<int:item_id>', methods=['DELETE'])
def remove_meal_plan_item(item_id):
    """Removes an item from the meal plan."""
    conn = get_db_connection()
    with conn:
        conn.execute("DELETE FROM meal_plan_items WHERE id = ?", (item_id,))
        meal_plan_id = _ensure_default_meal_plan(conn)

    meals = get_all_meals()
    meal_plan_items_raw = conn.execute("""
        SELECT mpi.id, mpi.multiplier, m.id as meal_id, m.name as meal_name
        FROM meal_plan_items mpi
        JOIN meals m ON mpi.meal_id = m.id
        WHERE mpi.meal_plan_id = ?
    """, (meal_plan_id,)).fetchall()
    meal_plan_items = [dict(row) for row in meal_plan_items_raw]
    conn.close()

    shopping_list = generate_shopping_list(meal_plan_id)
    return render_template('_meal_plan_content.html', meals=meals, meal_plan_items=meal_plan_items, shopping_list=shopping_list)


@app.route('/meal-plan/clear', methods=['POST'])
def clear_meal_plan():
    """Clears all items from the current meal plan."""
    conn = get_db_connection()
    with conn:
        meal_plan_id = _ensure_default_meal_plan(conn)
        conn.execute("DELETE FROM meal_plan_items WHERE meal_plan_id = ?", (meal_plan_id,))
    meals = get_all_meals()
    conn.close()
    shopping_list = generate_shopping_list(meal_plan_id)
    return render_template('_meal_plan_content.html', meals=meals, meal_plan_items=[], shopping_list=shopping_list)


@app.route('/meal-plan/restock_item', methods=['POST'])
def restock_shopping_item():
    """1-click check-off on the shopping list: adds the needed quantity straight into the pantry stock!"""
    ing_id = request.form.get('ingredient_id')
    name = request.form.get('name', '').strip().lower()
    qty = float(request.form.get('quantity', 0))
    unit = normalize_unit(request.form.get('unit', 'unit'))

    conn = get_db_connection()
    with conn:
        if ing_id:
            ing = conn.execute("SELECT * FROM ingredients WHERE id = ?", (int(ing_id),)).fetchone()
        else:
            ing = conn.execute("SELECT * FROM ingredients WHERE name = ?", (name,)).fetchone()

        if ing and qty > 0:
            qty_base, _, _ = convert_to_base(qty, unit, ing['id'], conn=conn)
            conn.execute("UPDATE ingredients SET quantity = quantity + ? WHERE id = ?", (qty_base, ing['id']))

        meal_plan_id = _ensure_default_meal_plan(conn)

    meals = get_all_meals()
    meal_plan_items = [dict(r) for r in conn.execute("""
        SELECT mpi.id, mpi.multiplier, m.id as meal_id, m.name as meal_name
        FROM meal_plan_items mpi
        JOIN meals m ON mpi.meal_id = m.id
        WHERE mpi.meal_plan_id = ?
    """, (meal_plan_id,)).fetchall()]
    conn.close()

    shopping_list = generate_shopping_list(meal_plan_id)
    return render_template('_meal_plan_content.html', meals=meals, meal_plan_items=meal_plan_items, shopping_list=shopping_list)


@app.route('/meal-plan/restock_all', methods=['POST'])
def restock_all_shopping_items():
    """Adds all missing shopping list items into the pantry at once (e.g. after a grocery trip)."""
    conn = get_db_connection()
    meal_plan_id = _ensure_default_meal_plan(conn)
    conn.close()

    shopping_list = generate_shopping_list(meal_plan_id)
    conn = get_db_connection()
    with conn:
        for cat, items in shopping_list.items():
            for item in items:
                ing_id = item.get('ingredient_id')
                if not ing_id:
                    row = conn.execute("SELECT id FROM ingredients WHERE name = ?", (item['name'].lower(),)).fetchone()
                    ing_id = row['id'] if row else None
                if ing_id and item['quantity'] > 0:
                    qty_base, _, _ = convert_to_base(item['quantity'], item['unit'], ing_id, conn=conn)
                    conn.execute("UPDATE ingredients SET quantity = quantity + ? WHERE id = ?", (qty_base, ing_id))

    meals = get_all_meals()
    meal_plan_items = [dict(r) for r in conn.execute("""
        SELECT mpi.id, mpi.multiplier, m.id as meal_id, m.name as meal_name
        FROM meal_plan_items mpi
        JOIN meals m ON mpi.meal_id = m.id
        WHERE mpi.meal_plan_id = ?
    """, (meal_plan_id,)).fetchall()]
    conn.close()

    updated_shopping_list = generate_shopping_list(meal_plan_id)
    return render_template('_meal_plan_content.html', meals=meals, meal_plan_items=meal_plan_items, shopping_list=updated_shopping_list)


@app.route('/meal-plan', methods=['GET', 'POST'])
def meal_plan():
    """Renders the meal planning page and handles adding meals to the plan."""
    conn = get_db_connection()
    with conn:
        meal_plan_id = _ensure_default_meal_plan(conn)

        if request.method == 'POST':
            meal_id = request.form.get('meal_id')
            try:
                multiplier = float(request.form.get('multiplier', 1.0))
            except (ValueError, TypeError):
                multiplier = 1.0

            if meal_id:
                conn.execute(
                    "INSERT INTO meal_plan_items (meal_plan_id, meal_id, multiplier) VALUES (?, ?, ?)",
                    (meal_plan_id, meal_id, multiplier)
                )

    meals = get_all_meals()
    meal_plan_items_raw = conn.execute("""
        SELECT mpi.id, mpi.multiplier, m.id as meal_id, m.name as meal_name
        FROM meal_plan_items mpi
        JOIN meals m ON mpi.meal_id = m.id
        WHERE mpi.meal_plan_id = ?
    """, (meal_plan_id,)).fetchall()
    meal_plan_items = [dict(row) for row in meal_plan_items_raw]
    conn.close()

    shopping_list = generate_shopping_list(meal_plan_id)

    if request.method == 'POST':
        return render_template('_meal_plan_content.html', meals=meals, meal_plan_items=meal_plan_items, shopping_list=shopping_list)

    if 'HX-Request' in request.headers:
        return render_template('meal_plan.html', meals=meals, meal_plan_items=meal_plan_items, shopping_list=shopping_list)
    return render_template('index.html', page_content=render_template('meal_plan.html', meals=meals, meal_plan_items=meal_plan_items, shopping_list=shopping_list))


def _process_recipe_ingredients_for_import(recipe_data, conn):
    """Matches imported recipe ingredients against canonical pantry ingredients."""
    all_ingredients_raw = conn.execute("SELECT id, name, base_unit_type, base_unit FROM ingredients").fetchall()
    all_ingredients_map = {ing['name']: ing for ing in all_ingredients_raw}
    all_ingredient_names = list(all_ingredients_map.keys())

    for ingredient in recipe_data.get('ingredients', []):
        if not ingredient:
            continue
        ingredient_name = (ingredient.get('name') or '').strip().lower()
        if ingredient_name and all_ingredient_names:
            best_match_tuple = process.extractOne(ingredient_name, all_ingredient_names)
            if best_match_tuple and best_match_tuple[1] > 80:
                best_match_record = all_ingredients_map[best_match_tuple[0]]
                ingredient['suggestion_id'] = best_match_record['id']
            else:
                ingredient['suggestion_id'] = None
        else:
            ingredient['suggestion_id'] = None

        ingredient['needs_unit_conversion_prompt'] = False
        ingredient['needs_density_prompt'] = False

    return recipe_data


@app.route('/import_recipe_from_image', methods=['POST'])
def import_recipe_from_image_route():
    """Handles the import of a recipe from an uploaded image."""
    if 'recipe_image' not in request.files:
        return "No image file provided.", 400

    file = request.files['recipe_image']
    if file.filename == '':
        return "No selected file.", 400

    filename = secure_filename(file.filename)
    upload_folder = os.path.join(app.root_path, 'static', 'uploads')
    os.makedirs(upload_folder, exist_ok=True)
    image_path = os.path.join(upload_folder, filename)
    file.save(image_path)

    recipe_data = import_recipe_from_image(image_path)
    if not recipe_data:
        return "Could not parse recipe from image.", 500

    conn = get_db_connection()
    try:
        recipe_data = _process_recipe_ingredients_for_import(recipe_data, conn)
        all_ingredients_for_dropdown = conn.execute("SELECT id, name FROM ingredients ORDER BY name").fetchall()
    finally:
        conn.close()

    return render_template(
        'recipe_import_review.html',
        recipe_data=recipe_data,
        all_ingredients=all_ingredients_for_dropdown
    )


@app.route('/filter_meals', methods=['POST', 'GET'])
def filter_meals():
    """Filters meals by search query, readiness status, or selected ingredients."""
    ingredient_ids = request.values.getlist('ingredient_ids')
    search_q = request.values.get('q', '').strip()
    readiness = request.values.get('readiness', 'all')

    all_meals = get_all_meals_with_readiness(search_query=search_q, readiness_filter=readiness)

    if not ingredient_ids or 'any' in ingredient_ids:
        return render_template('_meals_list.html', meals=all_meals)

    conn = get_db_connection()
    placeholders = ','.join('?' for _ in ingredient_ids)
    query = f"""
        SELECT m.id
        FROM meals m
        JOIN meal_ingredients mi ON m.id = mi.meal_id
        WHERE mi.ingredient_id IN ({placeholders})
        GROUP BY m.id
        HAVING COUNT(DISTINCT mi.ingredient_id) = ?
    """
    params = ingredient_ids + [len(ingredient_ids)]
    matching_ids = {r['id'] for r in conn.execute(query, params).fetchall()}
    conn.close()

    filtered = [m for m in all_meals if m['id'] in matching_ids]
    return render_template('_meals_list.html', meals=filtered)


@app.route('/batch_add_ingredients', methods=['POST'])
def batch_add_ingredients():
    """Adds multiple ingredients to the pantry from a comma- or newline-separated list.
    Supports both simple names ('carrots, onions') and quantities ('2 lb ground beef, 3 cans corn').
    """
    ingredients_list_str = request.form.get('ingredients_list', '')
    if not ingredients_list_str:
        return render_template('_ingredients_list.html', ingredients=get_all_ingredients(), show_edit_buttons=True)

    raw_entries = [
        part.strip()
        for line in ingredients_list_str.splitlines()
        for part in line.split(',')
        if part.strip()
    ]

    conn = get_db_connection()
    try:
        with conn:
            for entry in raw_entries:
                has_digit = any(ch.isdigit() for ch in entry)
                if has_digit:
                    qty, unit, name = parse_quick_entry(entry)
                else:
                    qty, unit, name = 0.0, 'unit', entry.lower()

                if not name:
                    continue

                existing = conn.execute("SELECT * FROM ingredients WHERE name = ?", (name,)).fetchone()
                if existing:
                    if qty > 0:
                        qty_base, _, _ = convert_to_base(qty, unit, existing['id'], conn=conn)
                        conn.execute("UPDATE ingredients SET quantity = quantity + ? WHERE id = ?", (qty_base, existing['id']))
                else:
                    base_type = get_base_unit_type(unit)
                    base_u = get_base_unit(base_type)
                    density, unit_w = get_culinary_defaults(name, 'Other')
                    qty_base, _, _ = convert_to_base(qty, unit, density_g_ml=density, conn=conn)
                    cur = conn.execute("""
                        INSERT INTO ingredients (name, category, quantity, unit, base_unit, base_unit_type, density_g_ml, unit_weight_g)
                        VALUES (?, 'Other', ?, ?, ?, ?, ?, ?)
                    """, (name, qty_base, unit, base_u, base_type, density, unit_w))
                    conn.execute(
                        "INSERT OR REPLACE INTO ingredient_view_units (ingredient_id, view_name, unit) VALUES (?, 'pantry', ?)",
                        (cur.lastrowid, unit)
                    )
    except Exception as e:
        print(f"Error in batch_add_ingredients: {e}")
    finally:
        conn.close()

    ingredients = get_all_ingredients()
    return render_template('_ingredients_list.html', ingredients=ingredients, show_edit_buttons=True)


@app.route('/search_for_converter', methods=['POST'])
def search_for_converter():
    """Searches for ingredients for the unit converter tool."""
    query = request.form.get('ingredient_name', '').strip().lower()
    ingredients = []
    if query:
        conn = get_db_connection()
        all_ingredients_raw = conn.execute("SELECT id, name FROM ingredients").fetchall()
        all_ingredients_map = {ing['name']: ing['id'] for ing in all_ingredients_raw}
        matches = process.extract(query, all_ingredients_map.keys(), limit=5, scorer=fuzz.token_set_ratio)
        for name, score in matches:
            if score > 50:
                ingredient = conn.execute("SELECT * FROM ingredients WHERE id = ?", (all_ingredients_map[name],)).fetchone()
                ingredients.append(ingredient)
        conn.close()

    return render_template('_search_results_for_converter.html', ingredients=ingredients)


@app.route('/calculate_conversion', methods=['POST'])
def calculate_conversion():
    """Calculates a unit conversion for a given ingredient (or standard conversion if no ingredient selected)."""
    try:
        from_quantity = float(request.form['from_quantity'])
        from_unit = request.form['from_unit']
        to_unit = request.form['to_unit']
        ingredient_id = request.form.get('ingredient_id')

        ing_id_int = int(ingredient_id) if (ingredient_id and str(ingredient_id).strip().isdigit()) else None
        result = convert_units(from_quantity, from_unit, to_unit, ing_id_int)
        formatted_result = format_fraction(result)
        return f"<div class='card' style='background: var(--primary-light); border-color: var(--primary); padding: 1rem; margin: 0;'>{from_quantity} {from_unit} = <strong style='color: var(--primary); font-size: 1.1rem;'>{formatted_result} {to_unit}</strong></div>"
    except Exception as e:
        return f"<p class='error'>Error: {e}</p>"


@app.route('/calculate_density', methods=['POST'])
def calculate_density():
    """Calculates the density of an ingredient in g/ml."""
    try:
        vol_qty = float(request.form['vol_qty'])
        vol_unit = normalize_unit(request.form['vol_unit'])
        mass_qty = float(request.form['mass_qty'])
        mass_unit = normalize_unit(request.form['mass_unit'])

        vol_in_ml = convert_units(vol_qty, vol_unit, 'ml')
        mass_in_g = convert_units(mass_qty, mass_unit, 'g')

        if vol_in_ml == 0:
            raise ValueError("Volume cannot be zero.")

        density = mass_in_g / vol_in_ml
        return f"""
            <div class="card" style="background: var(--success-light); border-color: var(--success); padding: 1rem; margin: 0;">
                <p style="margin: 0 0 0.5rem;">Calculated Density: <strong>{density:.4f} g/ml</strong></p>
                <button type="button" class="button-secondary" onclick="useDensity({density:.4f})">Use this density</button>
            </div>
        """
    except Exception as e:
        return f"<p class='error'>Error: {e}</p>"


def get_meal_ingredients(meal_id, view_name='recipe'):
    """Fetches all ingredients for a given meal, including live stock status."""
    conn = get_db_connection()
    meal_ingredients_raw = conn.execute("""
        SELECT
            i.id as ingredient_id,
            i.name,
            i.quantity as pantry_quantity,
            i.base_unit,
            i.base_unit_type,
            i.density_g_ml,
            mi.quantity,
            mi.unit,
            mi.id as meal_ingredient_id,
            ivu.unit as display_unit
        FROM meal_ingredients mi
        JOIN ingredients i ON mi.ingredient_id = i.id
        LEFT JOIN ingredient_view_units ivu ON i.id = ivu.ingredient_id AND ivu.view_name = ?
        WHERE mi.meal_id = ?
        ORDER BY i.name
    """, (view_name, meal_id)).fetchall()

    processed_ingredients = []
    all_units = _get_compatible_units_list()

    for item in meal_ingredients_raw:
        item_dict = dict(item)
        recipe_unit = normalize_unit(item_dict['unit'])
        display_unit = normalize_unit(item_dict['display_unit'] or recipe_unit)
        item_dict['unit'] = recipe_unit
        item_dict['display_unit'] = display_unit
        item_dict['compatible_units'] = all_units if display_unit in all_units else [display_unit] + all_units

        recipe_quantity = float(item_dict['quantity'])
        if recipe_unit == display_unit:
            item_dict['display_quantity'] = recipe_quantity
        else:
            item_dict['display_quantity'] = convert_units(recipe_quantity, recipe_unit, display_unit, item_dict['ingredient_id'], conn=conn)

        req_base, _, _ = convert_to_base(recipe_quantity, recipe_unit, item_dict['ingredient_id'], conn=conn)
        avail_base = _get_ingredient_total_available_in_base(
            {'id': item_dict['ingredient_id'], 'quantity': item_dict['pantry_quantity'], 'base_unit': item_dict['base_unit']},
            conn
        )
        item_dict['in_stock'] = avail_base + 1e-4 >= req_base

        processed_ingredients.append(item_dict)

    conn.close()
    return processed_ingredients


@app.route('/recipe/<int:meal_id>')
def recipe_editor(meal_id):
    """Renders the recipe editor page for a given meal."""
    conn = get_db_connection()
    meal = conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
    conn.close()
    meal_ingredients = get_meal_ingredients(meal_id)
    if 'HX-Request' in request.headers:
        return render_template('recipe_editor.html', meal=meal, meal_ingredients=meal_ingredients)
    return render_template('index.html', page_content=render_template('recipe_editor.html', meal=meal, meal_ingredients=meal_ingredients))


@app.route('/update_instructions/<int:meal_id>', methods=['POST'])
def update_instructions(meal_id):
    """Updates the instructions or metadata for a given meal."""
    instructions = request.form.get('instructions')
    conn = get_db_connection()
    try:
        with conn:
            conn.execute("UPDATE meals SET instructions = ? WHERE id = ?", (instructions, meal_id))
    finally:
        conn.close()
    return "", 204


@app.route('/add_ingredient_to_meal/<int:meal_id>', methods=['POST'])
def add_ingredient_to_meal(meal_id):
    """Adds an ingredient to a meal's recipe (auto-creating the generic ingredient in the pantry if new!)."""
    ingredient_name = request.form.get('q', '').strip().lower()
    quantity_str = request.form.get('quantity', '1')
    unit = normalize_unit(request.form.get('unit', 'unit'))

    if not ingredient_name:
        return "Ingredient name is required.", 400

    try:
        ingredient_quantity = parse_quantity(quantity_str)
    except ValueError:
        return "Invalid quantity.", 400

    conn = get_db_connection()
    try:
        with conn:
            ingredient = conn.execute("SELECT id FROM ingredients WHERE name = ?", (ingredient_name,)).fetchone()
            if not ingredient:
                # Seamlessly create the generic ingredient with 0 stock so the user never hits a dead end!
                base_type = get_base_unit_type(unit)
                base_u = get_base_unit(base_type)
                density, unit_w = get_culinary_defaults(ingredient_name, 'Other')
                cur = conn.execute("""
                    INSERT INTO ingredients (name, category, quantity, unit, base_unit, base_unit_type, density_g_ml, unit_weight_g)
                    VALUES (?, 'Other', 0, ?, ?, ?, ?, ?)
                """, (ingredient_name, unit, base_u, base_type, density, unit_w))
                ingredient_id = cur.lastrowid
            else:
                ingredient_id = ingredient['id']

            conn.execute(
                "INSERT INTO meal_ingredients (meal_id, ingredient_id, quantity, unit) VALUES (?, ?, ?, ?)",
                (meal_id, ingredient_id, ingredient_quantity, unit)
            )
    finally:
        conn.close()

    conn = get_db_connection()
    meal = conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
    conn.close()
    meal_ingredients = get_meal_ingredients(meal_id)
    return render_template('_meal_ingredients_list.html', meal=meal, meal_ingredients=meal_ingredients)


@app.route('/update_recipe_ingredient_unit/<int:meal_id>/<int:ingredient_id>', methods=['POST'])
def update_recipe_ingredient_unit(meal_id, ingredient_id):
    """Updates the display unit for an ingredient within a recipe view."""
    new_unit = normalize_unit(request.form.get('unit'))
    if not new_unit:
        return "No unit provided", 400

    conn = get_db_connection()
    try:
        with conn:
            conn.execute("""
                INSERT INTO ingredient_view_units (ingredient_id, view_name, unit)
                VALUES (?, 'recipe', ?)
                ON CONFLICT(ingredient_id, view_name) DO UPDATE SET unit = excluded.unit
            """, (ingredient_id, new_unit))
    finally:
        conn.close()

    conn = get_db_connection()
    meal = conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
    conn.close()
    meal_ingredients = get_meal_ingredients(meal_id)
    return render_template('_meal_ingredients_list.html', meal=meal, meal_ingredients=meal_ingredients)


@app.route('/remove_ingredient_from_meal/<int:meal_id>/<int:meal_ingredient_id>', methods=['DELETE'])
def remove_ingredient_from_meal(meal_id, meal_ingredient_id):
    """Removes an ingredient from a meal's recipe."""
    conn = get_db_connection()
    with conn:
        conn.execute("DELETE FROM meal_ingredients WHERE id = ?", (meal_ingredient_id,))
    conn.close()
    return ""


@app.route('/search_ingredients_for_recipe/<int:meal_id>', methods=['POST'])
def search_ingredients_for_recipe(meal_id):
    """Searches for ingredients to add to a recipe."""
    query = request.form.get('q', '').strip().lower()
    ingredients = []
    if query:
        conn = get_db_connection()
        all_ingredients_raw = conn.execute("SELECT id, name FROM ingredients").fetchall()
        all_ingredients_map = {ing['name']: ing['id'] for ing in all_ingredients_raw}
        matches = process.extract(query, all_ingredients_map.keys(), limit=5, scorer=fuzz.token_set_ratio)
        for name, score in matches:
            if score > 50:
                ingredient = conn.execute("SELECT * FROM ingredients WHERE id = ?", (all_ingredients_map[name],)).fetchone()
                ingredients.append(ingredient)
        conn.close()

    return render_template('_search_results_for_recipe.html', ingredients=ingredients, meal_id=meal_id)


@app.route('/select_ingredient', methods=['POST'])
def select_ingredient():
    """Handles selecting an ingredient from recipe search results."""
    ingredient_name = request.form['ingredient_name']
    meal_id = request.form['meal_id']
    return f'''<input id="ingredient-search-input" type="search" name="q" value="{ingredient_name}"
                   placeholder="Search or type a new ingredient..."
                   hx-post="/search_ingredients_for_recipe/{meal_id}"
                   hx-trigger="keyup changed delay:300ms, search"
                   hx-target="#search-results-for-recipe"
                   hx-swap="innerHTML"
                   style="margin-bottom: 0;">
               <div id="search-results-for-recipe" hx-swap-oob="true"></div>'''


@app.route('/meal/<int:meal_id>')
def meal_page(meal_id):
    """Renders the page for a single meal."""
    conn = get_db_connection()
    meal = conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
    conn.close()
    meal_ingredients = get_meal_ingredients(meal_id)
    if 'HX-Request' in request.headers:
        return render_template('meal.html', meal=meal, meal_ingredients=meal_ingredients)
    return render_template('index.html', page_content=render_template('meal.html', meal=meal, meal_ingredients=meal_ingredients))


@app.route('/search_ingredients_for_cooking', methods=['POST'])
def search_ingredients_for_cooking():
    """Searches for extra ingredients within the cooking session context."""
    query = request.form.get('q', '').strip().lower()
    ingredients = []
    if query:
        conn = get_db_connection()
        all_ingredients_raw = conn.execute("SELECT id, name FROM ingredients").fetchall()
        all_ingredients_map = {ing['name']: ing['id'] for ing in all_ingredients_raw}
        matches = process.extract(query, all_ingredients_map.keys(), limit=5, scorer=fuzz.token_set_ratio)
        for name, score in matches:
            if score > 50:
                ingredient = conn.execute("SELECT * FROM ingredients WHERE id = ?", (all_ingredients_map[name],)).fetchone()
                ingredients.append(ingredient)
        conn.close()

    return render_template('_search_results_for_cooking.html', ingredients=ingredients)


@app.route('/add_ingredient_to_cooking_session', methods=['POST'])
def add_ingredient_to_cooking_session():
    """Adds an on-the-fly ingredient to the cooking session checklist."""
    ingredient_id = request.form['ingredient_id']
    quantity = request.form['quantity']
    conn = get_db_connection()
    ingredient = conn.execute("SELECT * FROM ingredients WHERE id = ?", (ingredient_id,)).fetchone()
    conn.close()
    return render_template('_cooking_session_ingredient.html', ingredient=ingredient, quantity=quantity)


@app.route('/update_pantry', methods=['POST'])
def update_pantry():
    """Updates the pantry by deducting the quantities of ingredients used in a cooking session."""
    ingredients_used = request.form.getlist('ingredient_used')
    recipe_items_used = request.form.getlist('recipe_items_used')

    if not ingredients_used and not recipe_items_used:
        return "Nothing to update."

    conn = get_db_connection()
    try:
        with conn:
            for item in ingredients_used:
                ingredient_id, quantity_to_deduct = item.split('_')
                conn.execute(
                    "UPDATE ingredients SET quantity = MAX(0, quantity - ?) WHERE id = ?",
                    (float(quantity_to_deduct), int(ingredient_id))
                )

            for recipe_ing_id in recipe_items_used:
                deduct_ing_id = request.form.get(f'ingredient_id_to_deduct_for_{recipe_ing_id}')
                deduct_qty_str = request.form.get(f'ingredient_qty_for_{recipe_ing_id}')
                deduct_unit = request.form.get(f'ingredient_unit_for_{recipe_ing_id}')

                if deduct_ing_id and deduct_qty_str and deduct_unit:
                    try:
                        deduct_qty = float(deduct_qty_str)
                        if deduct_qty > 0:
                            qty_in_base, _, _ = convert_to_base(deduct_qty, deduct_unit, int(deduct_ing_id), conn=conn)
                            conn.execute(
                                "UPDATE ingredients SET quantity = MAX(0, quantity - ?) WHERE id = ?",
                                (qty_in_base, int(deduct_ing_id))
                            )
                    except ValueError as e:
                        print(f"Error converting dynamic recipe item {recipe_ing_id}: {e}")

        response = make_response()
        response.headers['HX-Redirect'] = '/'
        return response
    except Exception as e:
        print(f"Error updating pantry: {e}")
        return f"<h4>Error: {e}</h4><p>Could not update pantry.</p>"
    finally:
        conn.close()


@app.route('/import_recipe_process', methods=['POST'])
def import_recipe_process():
    """Processes a recipe from text input for import review."""
    recipe_text = request.form.get('recipe_text', '')
    if not recipe_text:
        return "No recipe text provided.", 400

    recipe_data = import_recipe_from_text(recipe_text)
    if not recipe_data:
        return "Could not parse recipe. Please check the format.", 500

    conn = get_db_connection()
    try:
        recipe_data = _process_recipe_ingredients_for_import(recipe_data, conn)
        all_ingredients_for_dropdown = conn.execute("SELECT id, name FROM ingredients ORDER BY name").fetchall()
    finally:
        conn.close()

    return render_template(
        'recipe_import_review.html',
        recipe_data=recipe_data,
        all_ingredients=all_ingredients_for_dropdown
    )


@app.route('/save_imported_recipe', methods=['POST'])
def save_imported_recipe():
    """Saves a new recipe from the import review page."""
    conn = get_db_connection()
    try:
        with conn:
            recipe_name = request.form.get('recipe_name', '').strip()
            instructions = request.form.get('instructions', '')
            if not recipe_name:
                return "Recipe name is required.", 400

            cursor = conn.cursor()
            cursor.execute("INSERT INTO meals (name, instructions) VALUES (?, ?)", (recipe_name, instructions))
            meal_id = cursor.lastrowid

            ingredient_ids = request.form.getlist('ingredient_id')
            quantities = request.form.getlist('ingredient_quantity')
            units = request.form.getlist('ingredient_unit')

            for i in range(len(ingredient_ids)):
                ing_id_val = ingredient_ids[i]
                quantity_str = quantities[i]
                unit = normalize_unit(units[i])

                try:
                    quantity = parse_quantity(quantity_str)
                except ValueError:
                    continue

                final_ingredient_id = None
                if ing_id_val.startswith('_new_'):
                    new_ing_name = ing_id_val[5:].strip().lower()
                    existing = conn.execute("SELECT id FROM ingredients WHERE name = ?", (new_ing_name,)).fetchone()
                    if existing:
                        final_ingredient_id = existing['id']
                    else:
                        base_unit_type = get_base_unit_type(unit) or 'count'
                        base_unit = get_base_unit(base_unit_type)
                        density, unit_w = get_culinary_defaults(new_ing_name, 'Other')
                        cursor.execute(
                            "INSERT INTO ingredients (name, quantity, unit, base_unit, base_unit_type, density_g_ml, unit_weight_g) VALUES (?, 0, ?, ?, ?, ?, ?)",
                            (new_ing_name, unit, base_unit, base_unit_type, density, unit_w)
                        )
                        final_ingredient_id = cursor.lastrowid
                else:
                    final_ingredient_id = int(ing_id_val)

                if final_ingredient_id:
                    conn.execute(
                        "INSERT INTO meal_ingredients (meal_id, ingredient_id, quantity, unit) VALUES (?, ?, ?, ?)",
                        (meal_id, final_ingredient_id, quantity, unit)
                    )

        response = make_response()
        response.headers['HX-Redirect'] = f'/recipe/{meal_id}'
        return response
    except Exception as e:
        print(f"Error saving imported recipe: {e}")
        return "Error saving recipe.", 500
    finally:
        conn.close()


@app.route('/recipes')
def recipes():
    """Renders the Recipe Manager & Cooking Readiness hub."""
    readiness = request.args.get('readiness', 'all')
    search_q = request.args.get('q', '')
    meals = get_all_meals_with_readiness(search_query=search_q, readiness_filter=readiness)
    ingredients_by_category = get_all_ingredients()
    if 'HX-Request' in request.headers:
        return render_template('recipe_manager.html', meals=meals, ingredients_by_category=ingredients_by_category, readiness=readiness, search_q=search_q)
    return render_template('index.html', page_content=render_template('recipe_manager.html', meals=meals, ingredients_by_category=ingredients_by_category, readiness=readiness, search_q=search_q))


@app.route('/add_meal', methods=['POST'])
def add_meal():
    """Adds a new meal."""
    meal_name = request.form['meal_name'].strip().lower()
    if meal_name:
        conn = get_db_connection()
        try:
            with conn:
                conn.execute("INSERT OR IGNORE INTO meals (name) VALUES (?)", (meal_name,))
        finally:
            conn.close()

    meals = get_all_meals()
    return render_template('_meals_list.html', meals=meals)


def generate_shopping_list(meal_plan_id):
    """Generates a smart shopping list for a given meal plan, subtracting available stock."""
    conn = get_db_connection()

    meal_plan_items = conn.execute(
        "SELECT meal_id, multiplier FROM meal_plan_items WHERE meal_plan_id = ?",
        (meal_plan_id,)
    ).fetchall()

    required_ingredients = {}
    preferred_recipe_unit = {}
    for item in meal_plan_items:
        meal_id = item['meal_id']
        multiplier = item['multiplier']

        meal_ingredients = conn.execute(
            "SELECT ingredient_id, quantity, unit FROM meal_ingredients WHERE meal_id = ?",
            (meal_id,)
        ).fetchall()

        for mi in meal_ingredients:
            ingredient_id = mi['ingredient_id']
            try:
                base_quantity, _, _ = convert_to_base(mi['quantity'], mi['unit'], ingredient_id, conn=conn)
                required_quantity = base_quantity * multiplier
                required_ingredients[ingredient_id] = required_ingredients.get(ingredient_id, 0.0) + required_quantity
                if ingredient_id not in preferred_recipe_unit:
                    preferred_recipe_unit[ingredient_id] = normalize_unit(mi['unit'])
            except Exception as e:
                print(f"Skipping shopping list item for meal {meal_id}, ingredient {ingredient_id}: {e}")

    shopping_list = {}
    for ingredient_id, total_required in required_ingredients.items():
        ingredient = conn.execute("SELECT * FROM ingredients WHERE id = ?", (ingredient_id,)).fetchone()
        if not ingredient:
            continue

        total_available_in_base = _get_ingredient_total_available_in_base(ingredient, conn)
        needed = total_required - total_available_in_base

        if needed > 0.001:
            display_unit_row = conn.execute(
                "SELECT unit FROM ingredient_view_units WHERE ingredient_id = ? AND view_name = 'pantry'",
                (ingredient_id,)
            ).fetchone()
            display_unit = normalize_unit(
                (display_unit_row['unit'] if display_unit_row else None)
                or ingredient['unit']
                or ingredient['base_unit']
            )

            display_quantity = convert_units(needed, ingredient['base_unit'], display_unit, ingredient_id, conn=conn)

            category = ingredient['category'] or 'Other'
            if category not in shopping_list:
                shopping_list[category] = []

            shopping_list[category].append({
                'ingredient_id': ingredient['id'],
                'name': ingredient['name'],
                'quantity': display_quantity,
                'unit': display_unit
            })

    conn.close()
    return shopping_list


@app.route('/data')
def data_view():
    """Renders the System Data & Learned Barcodes Explorer."""
    conn = get_db_connection()

    ingredients_raw = conn.execute("""
        SELECT
            i.id, i.name, i.category, i.quantity, i.unit, i.base_unit, i.base_unit_type,
            i.density_g_ml, i.unit_weight_g, i.parent_id, i.image_url,
            p.name as parent_name,
            (SELECT COUNT(*) FROM products pr WHERE pr.ingredient_id = i.id) as product_count
        FROM ingredients i
        LEFT JOIN ingredients p ON i.parent_id = p.id
        ORDER BY i.name
    """).fetchall()

    ingredients = []
    for row in ingredients_raw:
        item = dict(row)
        conversions = conn.execute("SELECT from_unit, to_unit, factor FROM ingredient_conversions WHERE ingredient_id = ?", (item['id'],)).fetchall()
        item['conversions'] = [dict(c) for c in conversions]
        products = conn.execute("SELECT upc, name, brand, package_quantity, package_unit FROM products WHERE ingredient_id = ?", (item['id'],)).fetchall()
        item['products'] = [dict(pr) for pr in products]
        ingredients.append(item)

    meals_raw = conn.execute("SELECT id, name, instructions FROM meals ORDER BY name").fetchall()
    meals = []
    for row in meals_raw:
        meal = dict(row)
        meal_ing_raw = conn.execute("""
            SELECT mi.quantity, mi.unit, i.name
            FROM meal_ingredients mi
            JOIN ingredients i ON mi.ingredient_id = i.id
            WHERE mi.meal_id = ?
        """, (meal['id'],)).fetchall()
        meal['ingredients'] = [dict(mi) for mi in meal_ing_raw]
        meals.append(meal)

    products_raw = conn.execute("""
        SELECT p.*, i.name as ingredient_name
        FROM products p
        LEFT JOIN ingredients i ON p.ingredient_id = i.id
        ORDER BY p.name
    """).fetchall()
    products_list = [dict(r) for r in products_raw]

    conn.close()

    if 'HX-Request' in request.headers:
        return render_template('data_view.html', ingredients=ingredients, meals=meals, products=products_list)
    return render_template('index.html', page_content=render_template('data_view.html', ingredients=ingredients, meals=meals, products=products_list))


@app.route('/delete_meal/<int:meal_id>', methods=['DELETE'])
def delete_meal(meal_id):
    """Deletes a meal and all its associated recipe ingredients."""
    conn = get_db_connection()
    try:
        with conn:
            conn.execute("DELETE FROM meal_ingredients WHERE meal_id = ?", (meal_id,))
            conn.execute("DELETE FROM meals WHERE id = ?", (meal_id,))
    finally:
        conn.close()
    return ""


@app.route('/manifest.json')
def serve_manifest():
    from flask import send_from_directory
    return send_from_directory(os.path.join(app.root_path, 'static'), 'manifest.json', mimetype='application/manifest+json')


@app.after_request
def add_camera_permissions_headers(response):
    response.headers['Permissions-Policy'] = 'camera=(self)'
    response.headers['Feature-Policy'] = "camera 'self'"
    return response
