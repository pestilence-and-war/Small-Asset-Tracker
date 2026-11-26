"""One-time migration and cleanup script for Pantry Manager 2.0.

1. Backs up `pantry.db` to `pantry_pre_move_backup.db` (if not already backed up).
2. Rebuilds the database cleanly from the backup using the new Pantry Manager 2.0 schema
   (with proper ON DELETE CASCADE / SET NULL foreign keys).
3. Extracts all branded/child items and OpenFoodFacts barcodes into the `products` table,
   linking them cleanly to their canonical generic ingredients.
4. Re-points any `meal_ingredients` or `ingredient_conversions` that referenced a child/duplicate
   ingredient to its canonical generic parent ingredient, then removes the redundant child rows
   from `ingredients`.
5. Populates default `unit`, `density_g_ml`, and `unit_weight_g` values on all canonical ingredients.
6. Resets all ingredient stock `quantity` values to 0 for the fresh move.
"""
import json
import os
import re
import shutil
import sqlite3
from app.database import init_db, get_db_connection
from app.units import get_culinary_defaults, normalize_unit, get_base_unit_type


def extract_upc_from_off_url(url):
    """Extracts a 12- or 13-digit barcode from an OpenFoodFacts image URL."""
    if not url:
        return None
    m = re.search(r"/products/(\d{3})/(\d{3})/(\d{3})/(\d+)/", str(url))
    if not m:
        return None
    raw_13 = "".join(m.groups())
    if len(raw_13) == 13 and raw_13.startswith("0"):
        return raw_13[1:]
    return raw_13


def infer_brand_and_clean_name(raw_name):
    """Extracts common brand prefixes from a product name."""
    brands = [
        "Great Value", "Kraft", "Campbell's", "Totino's", "Marketside",
        "Miracle Whip", "Wild Gulf Shrimp", "Country Crock", "V8",
        "Taco Bell", "Bar S", "Prego", "Litehouse", "Nature Sweet",
        "Johnsonville", "Barilla", "Hidden Valley", "Rao's", "Jell-O",
        "Pepperidge Farm", "Kikkoman", "Kellogg's", "General Mills"
    ]
    title_name = raw_name.strip()
    for b in brands:
        if title_name.lower().startswith(b.lower()):
            return b, title_name.title()
    return None, title_name.title()


def run_migration():
    db_file = "pantry.db"
    backup_file = "pantry_pre_move_backup.db"

    if os.path.exists(db_file) and not os.path.exists(backup_file):
        shutil.copy2(db_file, backup_file)
        print(f"Backed up {db_file} -> {backup_file}")

    # Read all data from backup_file
    src_path = backup_file if os.path.exists(backup_file) else db_file
    src = sqlite3.connect(src_path)
    src.row_factory = sqlite3.Row

    old_ingredients = [dict(r) for r in src.execute("SELECT * FROM ingredients").fetchall()]
    old_meals = [dict(r) for r in src.execute("SELECT * FROM meals").fetchall()]
    old_meal_ingredients = [dict(r) for r in src.execute("SELECT * FROM meal_ingredients").fetchall()]
    old_ing_conversions = [dict(r) for r in src.execute("SELECT * FROM ingredient_conversions").fetchall()]
    old_view_units = [dict(r) for r in src.execute("SELECT * FROM ingredient_view_units").fetchall()]
    old_upc_data = [dict(r) for r in src.execute("SELECT * FROM upc_data").fetchall()]
    src.close()

    # Recreate pantry.db from scratch with clean 2.0 DDL & Foreign Key Cascades
    if os.path.exists(db_file):
        os.remove(db_file)
    init_db()

    conn = get_db_connection()
    with conn:
        # 1. Insert all ingredients initially (with parent_id NULL first, then set parent_id)
        for ing in old_ingredients:
            base_u = normalize_unit(ing.get('base_unit') or 'unit')
            base_t = get_base_unit_type(base_u)
            conn.execute("""
                INSERT INTO ingredients (id, name, category, quantity, unit, base_unit, base_unit_type, density_g_ml, image_url)
                VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?)
            """, (
                ing['id'],
                ing['name'].strip().lower(),
                ing.get('category') or 'Other',
                base_u,
                base_u,
                base_t,
                ing.get('density_g_ml'),
                ing.get('image_url')
            ))

        for ing in old_ingredients:
            if ing.get('parent_id'):
                conn.execute("UPDATE ingredients SET parent_id = ? WHERE id = ?", (ing['parent_id'], ing['id']))

        # 2. Insert meals & meal_ingredients
        for m in old_meals:
            conn.execute("""
                INSERT INTO meals (id, name, instructions, category, prep_time, cook_time, image_url)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                m['id'],
                m['name'].strip(),
                m.get('instructions'),
                m.get('category') or 'Main',
                m.get('prep_time'),
                m.get('cook_time'),
                m.get('image_url')
            ))

        valid_ing_ids = {r['id'] for r in conn.execute("SELECT id FROM ingredients").fetchall()}
        valid_meal_ids = {r['id'] for r in conn.execute("SELECT id FROM meals").fetchall()}

        for mi in old_meal_ingredients:
            if mi['meal_id'] in valid_meal_ids and mi['ingredient_id'] in valid_ing_ids:
                conn.execute("""
                    INSERT INTO meal_ingredients (id, meal_id, ingredient_id, quantity, unit)
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    mi['id'],
                    mi['meal_id'],
                    mi['ingredient_id'],
                    mi['quantity'],
                    normalize_unit(mi['unit'])
                ))

        for ic in old_ing_conversions:
            if ic['ingredient_id'] in valid_ing_ids:
                conn.execute("""
                    INSERT OR IGNORE INTO ingredient_conversions (ingredient_id, from_unit, to_unit, factor)
                    VALUES (?, ?, ?, ?)
                """, (
                    ic['ingredient_id'],
                    normalize_unit(ic['from_unit']),
                    normalize_unit(ic['to_unit']),
                    ic['factor']
                ))

        for vu in old_view_units:
            if vu['ingredient_id'] in valid_ing_ids:
                conn.execute("""
                    INSERT OR IGNORE INTO ingredient_view_units (ingredient_id, view_name, unit)
                    VALUES (?, ?, ?)
                """, (vu['ingredient_id'], vu['view_name'], normalize_unit(vu['unit'])))

        # 3. Map unparented branded items (that have OFF image URLs) to existing canonical generic ingredients
        unparented_brand_mappings = {
            411: 294,  # great value honey wheat bread -> honey wheat bread
            426: 51,   # great value light red kidney beans -> light red kidney beans
            427: 55,   # great value tomato paste -> tomato paste
            438: 294,  # great value white round top bread -> bread
        }
        for child_id, target_parent_id in unparented_brand_mappings.items():
            if conn.execute("SELECT 1 FROM ingredients WHERE id = ?", (target_parent_id,)).fetchone():
                conn.execute("UPDATE ingredients SET parent_id = ? WHERE id = ?", (target_parent_id, child_id))

        # Rename #51 'light red kidney beans can' -> 'light red kidney beans'
        conn.execute("UPDATE ingredients SET name = 'light red kidney beans' WHERE id = 51 AND NOT EXISTS (SELECT 1 FROM ingredients WHERE name = 'light red kidney beans')")

        # Create clean generic 'dark red kidney beans' for #425
        row_425 = conn.execute("SELECT * FROM ingredients WHERE id = 425").fetchone()
        if row_425 and not row_425['parent_id']:
            cur = conn.execute(
                "INSERT INTO ingredients (name, category, quantity, unit, base_unit, base_unit_type) VALUES ('dark red kidney beans', 'Canned Goods', 0, 'can', 'g', 'mass')"
            )
            conn.execute("UPDATE ingredients SET parent_id = ? WHERE id = 425", (cur.lastrowid,))

        # 4. Harvest all child/branded ingredients into `products` and fold into canonical parent
        children = conn.execute("SELECT * FROM ingredients WHERE parent_id IS NOT NULL").fetchall()
        for child in children:
            parent_id = child['parent_id']
            upc = extract_upc_from_off_url(child['image_url'])
            if not upc:
                upc = f"BRAND-{child['id']:04d}"

            brand, clean_title = infer_brand_and_clean_name(child['name'])
            pkg_unit = normalize_unit(child['base_unit'] or 'unit')
            pkg_qty = 1.0

            conn.execute("""
                INSERT OR REPLACE INTO products (upc, name, brand, ingredient_id, package_quantity, package_unit, image_url)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (upc, clean_title, brand, parent_id, pkg_qty, pkg_unit, child['image_url']))

            if child['image_url']:
                conn.execute(
                    "UPDATE ingredients SET image_url = COALESCE(image_url, ?) WHERE id = ?",
                    (child['image_url'], parent_id)
                )

            conn.execute("UPDATE meal_ingredients SET ingredient_id = ? WHERE ingredient_id = ?", (parent_id, child['id']))

            child_convs = conn.execute("SELECT * FROM ingredient_conversions WHERE ingredient_id = ?", (child['id'],)).fetchall()
            for conv in child_convs:
                conn.execute("""
                    INSERT OR IGNORE INTO ingredient_conversions (ingredient_id, from_unit, to_unit, factor)
                    VALUES (?, ?, ?, ?)
                """, (parent_id, normalize_unit(conv['from_unit']), normalize_unit(conv['to_unit']), conv['factor']))

            # Now with ON DELETE CASCADE on ingredient_conversions & ingredient_view_units, deleting child is clean
            conn.execute("DELETE FROM ingredients WHERE id = ?", (child['id'],))

        # 5. Extract UPCs from remaining ingredients with OpenFoodFacts image_urls
        remaining_with_img = conn.execute("SELECT * FROM ingredients WHERE image_url IS NOT NULL").fetchall()
        for ing in remaining_with_img:
            upc = extract_upc_from_off_url(ing['image_url'])
            if upc:
                brand, clean_title = infer_brand_and_clean_name(ing['name'])
                if brand:
                    stripped = ing['name'].lower().replace(brand.lower(), "").strip(" ,-")
                    if stripped and not conn.execute("SELECT 1 FROM ingredients WHERE name = ? AND id != ?", (stripped, ing['id'])).fetchone():
                        conn.execute("UPDATE ingredients SET name = ? WHERE id = ?", (stripped, ing['id']))
                    conn.execute("""
                        INSERT OR IGNORE INTO products (upc, name, brand, ingredient_id, package_quantity, package_unit, image_url)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, (upc, clean_title, brand, ing['id'], 1.0, normalize_unit(ing['base_unit'] or 'unit'), ing['image_url']))

        # 6. Migrate old `upc_data` and `upc_database.jsonl`
        for u in old_upc_data:
            ing_id = u.get('ingredient_id')
            if ing_id and not conn.execute("SELECT 1 FROM ingredients WHERE id = ?", (ing_id,)).fetchone():
                ing_id = None
            if not ing_id:
                match = conn.execute("SELECT id FROM ingredients WHERE name = ?", (u['name'].strip().lower(),)).fetchone()
                if match:
                    ing_id = match['id']
            brand, clean_title = infer_brand_and_clean_name(u['name'])
            conn.execute("""
                INSERT OR REPLACE INTO products (upc, name, brand, ingredient_id, package_quantity, package_unit, image_url)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                u['upc'],
                clean_title,
                u.get('brand') or brand,
                ing_id,
                u.get('quantity') or 1.0,
                normalize_unit(u.get('unit') or 'unit'),
                u.get('image_url')
            ))

        if os.path.exists("upc_database.jsonl"):
            with open("upc_database.jsonl", "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    upc = data.get("upc")
                    name = data.get("name", "")
                    qty = data.get("quantity", 1.0)
                    unit = normalize_unit(data.get("unit", "unit"))
                    brand, clean_title = infer_brand_and_clean_name(name)
                    ing_id = None
                    for row in conn.execute("SELECT id, name FROM ingredients").fetchall():
                        if row['name'] in name.lower():
                            ing_id = row['id']
                            break
                    conn.execute("""
                        INSERT OR IGNORE INTO products (upc, name, brand, ingredient_id, package_quantity, package_unit)
                        VALUES (?, ?, ?, ?, ?, ?)
                    """, (upc, clean_title, brand, ing_id, qty, unit))

        # 7. Sync `products` -> `upc_data`
        for prod in conn.execute("SELECT * FROM products").fetchall():
            conn.execute("""
                INSERT OR REPLACE INTO upc_data (upc, name, brand, quantity, unit, ingredient_id, image_url)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (prod['upc'], prod['name'], prod['brand'], prod['package_quantity'], prod['package_unit'], prod['ingredient_id'], prod['image_url']))

        # 8. Populate culinary defaults & preferred units on all canonical ingredients, and ensure quantity = 0
        for ing in conn.execute("SELECT * FROM ingredients").fetchall():
            pref_row = conn.execute(
                "SELECT unit FROM ingredient_view_units WHERE ingredient_id = ? AND view_name = 'pantry'",
                (ing['id'],)
            ).fetchone()
            base_u = normalize_unit(ing['base_unit'] or 'unit')
            base_t = get_base_unit_type(base_u)
            pref_u = normalize_unit(pref_row['unit']) if pref_row else base_u

            conn.execute("""
                INSERT INTO ingredient_view_units (ingredient_id, view_name, unit)
                VALUES (?, 'pantry', ?)
                ON CONFLICT(ingredient_id, view_name) DO UPDATE SET unit = excluded.unit
            """, (ing['id'], pref_u))

            cul_density, cul_unit_weight = get_culinary_defaults(ing['name'], ing['category'])
            density = ing['density_g_ml'] if (ing['density_g_ml'] and ing['density_g_ml'] > 0) else cul_density
            unit_weight = ing['unit_weight_g'] if (ing['unit_weight_g'] and ing['unit_weight_g'] > 0) else cul_unit_weight

            cat = (ing['category'] or 'Other').strip()
            if cat.lower() == 'other':
                cat = 'Other'

            conn.execute("""
                UPDATE ingredients
                SET quantity = 0,
                    unit = ?,
                    base_unit = ?,
                    base_unit_type = ?,
                    density_g_ml = ?,
                    unit_weight_g = ?,
                    category = ?
                WHERE id = ?
            """, (pref_u, base_u, base_t, density, unit_weight, cat, ing['id']))

    ing_count = conn.execute("SELECT COUNT(*) FROM ingredients").fetchone()[0]
    prod_count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    meal_count = conn.execute("SELECT COUNT(*) FROM meals").fetchone()[0]
    nonzero_count = conn.execute("SELECT COUNT(*) FROM ingredients WHERE quantity != 0").fetchone()[0]
    conn.close()

    print(f"Migration complete! Canonical Ingredients: {ing_count}, Learned Products/Barcodes: {prod_count}, Meals: {meal_count}, Non-zero stock items: {nonzero_count}")


if __name__ == "__main__":
    run_migration()
