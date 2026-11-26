from app.database import get_db_connection
import re

# Comprehensive dictionary mapping aliases and plurals to canonical units
UNIT_ALIASES = {
    # Mass
    'g': 'g', 'gram': 'g', 'grams': 'g',
    'kg': 'kg', 'kgs': 'kg', 'kilogram': 'kg', 'kilograms': 'kg',
    'lb': 'lb', 'lbs': 'lb', 'pound': 'lb', 'pounds': 'lb',
    'oz': 'oz', 'ozs': 'oz', 'ounce': 'oz', 'ounces': 'oz',
    'mg': 'mg', 'milligram': 'mg', 'milligrams': 'mg',
    # Volume
    'ml': 'ml', 'milliliter': 'ml', 'milliliters': 'ml',
    'l': 'l', 'liter': 'l', 'liters': 'l',
    'cup': 'cup', 'cups': 'cup', 'c': 'cup',
    'tbsp': 'tbsp', 'tbs': 'tbsp', 'tablespoon': 'tbsp', 'tablespoons': 'tbsp',
    'tsp': 'tsp', 'teaspoon': 'tsp', 'teaspoons': 'tsp',
    'fl oz': 'fl oz', 'fl. oz': 'fl oz', 'floz': 'fl oz', 'fluid ounce': 'fl oz', 'fluid ounces': 'fl oz',
    'gallon': 'gallon', 'gallons': 'gallon', 'gal': 'gallon', 'gals': 'gallon',
    'quart': 'quart', 'quarts': 'quart', 'qt': 'quart', 'qts': 'quart',
    'pint': 'pint', 'pints': 'pint', 'pt': 'pint', 'pts': 'pint',
    'cc': 'cc',
    # Count & Containers
    'unit': 'unit', 'units': 'unit', 'ea': 'unit', 'each': 'unit', 'piece': 'unit', 'pieces': 'unit', 'item': 'unit', 'items': 'unit',
    'can': 'can', 'cans': 'can',
    'box': 'box', 'boxes': 'box',
    'bottle': 'bottle', 'bottles': 'bottle',
    'pkg': 'pkg', 'package': 'pkg', 'packages': 'pkg', 'pack': 'pkg', 'packs': 'pkg', 'packet': 'packet', 'packets': 'packet',
    'bag': 'bag', 'bags': 'bag',
    'jar': 'jar', 'jars': 'jar',
    'container': 'container', 'containers': 'container',
    'stick': 'stick', 'sticks': 'stick',
    'slice': 'slice', 'slices': 'slice',
    'clove': 'clove', 'cloves': 'clove',
    'head': 'head', 'heads': 'head',
    'bunch': 'bunch', 'bunches': 'bunch',
    'pinch': 'pinch', 'pinches': 'pinch',
    'dash': 'dash', 'dashes': 'dash',
}

# Category default densities (g/ml) for smart fallback conversions
CATEGORY_DEFAULT_DENSITIES = {
    'beverages': 1.0,
    'dairy & eggs': 1.03,
    'canned goods': 1.0,
    'condiments': 1.05,
    'oils & vinegars': 0.92,
    'oil & vinegar': 0.92,
    'baking': 0.65,
    'fresh produce': 0.8,
    'produce': 0.8,
    'spices': 0.55,
    'pantry': 0.9,
    'dry goods': 0.75,
    'snacks': 0.6,
    'meat & seafood': 1.0,
    'frozen foods': 0.85,
    'bakery & bread': 0.45,
    'deli': 1.0,
    'other': 1.0,
}

# Culinary dictionary for automatic densities (g/ml) and piece weights (grams per 1 'unit')
CULINARY_KNOWLEDGE = {
    'flour': {'density': 0.53, 'unit_weight_g': 120.0},
    'all-purpose flour': {'density': 0.53, 'unit_weight_g': 120.0},
    'bread flour': {'density': 0.54, 'unit_weight_g': 125.0},
    'sugar': {'density': 0.85, 'unit_weight_g': 200.0},
    'brown sugar': {'density': 0.82, 'unit_weight_g': 200.0},
    'powdered sugar': {'density': 0.51, 'unit_weight_g': 120.0},
    'butter': {'density': 0.911, 'unit_weight_g': 113.4},
    'unsalted butter sticks': {'density': 0.911, 'unit_weight_g': 113.4},
    'salted butter': {'density': 0.911, 'unit_weight_g': 113.4},
    'milk': {'density': 1.03, 'unit_weight_g': 240.0},
    'water': {'density': 1.0, 'unit_weight_g': 240.0},
    'chicken broth': {'density': 1.02, 'unit_weight_g': 411.0},
    'beef broth': {'density': 1.02, 'unit_weight_g': 411.0},
    'olive oil': {'density': 0.92, 'unit_weight_g': 500.0},
    'extra virgin olive oil': {'density': 0.92, 'unit_weight_g': 500.0},
    'vegetable oil': {'density': 0.92, 'unit_weight_g': 500.0},
    'canola oil': {'density': 0.92, 'unit_weight_g': 500.0},
    'onion': {'density': 0.55, 'unit_weight_g': 150.0},
    'red onion': {'density': 0.55, 'unit_weight_g': 150.0},
    'yellow onion': {'density': 0.55, 'unit_weight_g': 150.0},
    'green onion': {'density': 0.42, 'unit_weight_g': 15.0},
    'bell pepper': {'density': 0.60, 'unit_weight_g': 150.0},
    'garlic': {'density': 0.65, 'unit_weight_g': 45.0},
    'garlic clove': {'density': 0.65, 'unit_weight_g': 5.0},
    'minced garlic': {'density': 0.85, 'unit_weight_g': 5.0},
    'potato': {'density': 0.75, 'unit_weight_g': 170.0},
    'potatoes': {'density': 0.75, 'unit_weight_g': 170.0},
    'tomato': {'density': 0.95, 'unit_weight_g': 150.0},
    'tomatoes': {'density': 0.95, 'unit_weight_g': 150.0},
    'canned diced tomatoes': {'density': 1.02, 'unit_weight_g': 411.0},
    'tomato paste': {'density': 1.12, 'unit_weight_g': 170.0},
    'tomato sauce': {'density': 1.03, 'unit_weight_g': 425.0},
    'rotel': {'density': 1.02, 'unit_weight_g': 283.5},
    'condensed cream of mushroom soup': {'density': 1.05, 'unit_weight_g': 305.0},
    'egg': {'density': 1.03, 'unit_weight_g': 50.0},
    'eggs': {'density': 1.03, 'unit_weight_g': 50.0},
    'lime': {'density': 1.0, 'unit_weight_g': 65.0},
    'lemon': {'density': 1.0, 'unit_weight_g': 85.0},
    'carrot': {'density': 0.54, 'unit_weight_g': 65.0},
    'carrots': {'density': 0.54, 'unit_weight_g': 65.0},
    'celery': {'density': 0.50, 'unit_weight_g': 40.0},
    'shredded cheese': {'density': 0.48, 'unit_weight_g': 226.8},
    'colby jack shredded cheese': {'density': 0.48, 'unit_weight_g': 226.8},
    'colby and monterey jack block': {'density': 0.48, 'unit_weight_g': 226.8},
    'italian shredded cheese': {'density': 0.48, 'unit_weight_g': 226.8},
    'mild cheddar block': {'density': 0.48, 'unit_weight_g': 226.8},
    'parmesan cheese': {'density': 0.42, 'unit_weight_g': 226.8},
    'american cheese slices': {'density': 1.0, 'unit_weight_g': 21.0},
    'hot dogs': {'density': 1.0, 'unit_weight_g': 45.0},
    'taco seasoning': {'density': 0.6, 'unit_weight_g': 28.35},
    'ranch seasoning': {'density': 0.55, 'unit_weight_g': 28.35},
    'ground beef': {'density': 0.95, 'unit_weight_g': 453.6},
    'chicken breasts': {'density': 0.95, 'unit_weight_g': 200.0},
    'chicken thighs': {'density': 0.95, 'unit_weight_g': 125.0},
    'pork shoulder roast': {'density': 1.0, 'unit_weight_g': 1360.0},
    'rice': {'density': 0.78, 'unit_weight_g': 185.0},
    'oats': {'density': 0.40, 'unit_weight_g': 90.0},
}

# Standard container / count weights in grams when converting between count/container and mass/volume
DEFAULT_CONTAINER_WEIGHTS_G = {
    'stick': 113.398,
    'can': 425.0,
    'jar': 450.0,
    'box': 400.0,
    'bottle': 500.0,
    'pkg': 400.0,
    'bag': 400.0,
    'container': 400.0,
    'packet': 28.35,
    'clove': 5.0,
    'slice': 28.35,
    'head': 500.0,
    'bunch': 150.0,
    'pinch': 0.5,
    'dash': 0.6,
    'unit': 120.0,
}

# Direct standard factors to grams (mass) or milliliters (volume)
STANDARD_MASS_TO_G = {
    'g': 1.0,
    'kg': 1000.0,
    'lb': 453.592,
    'oz': 28.3495,
    'mg': 0.001,
}

STANDARD_VOLUME_TO_ML = {
    'ml': 1.0,
    'cc': 1.0,
    'l': 1000.0,
    'gallon': 3785.41,
    'quart': 946.353,
    'pint': 473.176,
    'cup': 236.588,
    'fl oz': 29.5735,
    'tbsp': 14.7868,
    'tsp': 4.92892,
}


def get_culinary_defaults(ingredient_name, category='Other'):
    """Returns (density_g_ml, unit_weight_g) for an ingredient name using culinary knowledge + category."""
    clean_name = (ingredient_name or '').strip().lower()
    if clean_name in CULINARY_KNOWLEDGE:
        info = CULINARY_KNOWLEDGE[clean_name]
        return info['density'], info['unit_weight_g']

    # Partial match on known keywords
    for key, info in CULINARY_KNOWLEDGE.items():
        if key in clean_name:
            return info['density'], info['unit_weight_g']

    cat_density = get_category_density(category)
    # Default unit weight based on category
    cat_lower = (category or 'other').strip().lower()
    if 'canned' in cat_lower:
        unit_w = 425.0
    elif 'spice' in cat_lower or 'mix' in cat_lower:
        unit_w = 28.35
    elif 'produce' in cat_lower:
        unit_w = 150.0
    else:
        unit_w = 120.0
    return cat_density, unit_w


def normalize_unit(unit_str):
    """Normalizes unit strings into standard canonical units."""
    if not unit_str:
        return 'unit'

    clean_str = str(unit_str).strip().lower()
    if clean_str in UNIT_ALIASES:
        return UNIT_ALIASES[clean_str]

    # Check multi-word aliases first (like 'fl oz', 'fl. oz', 'fluid ounce')
    for alias, canonical in UNIT_ALIASES.items():
        if ' ' in alias and (clean_str == alias or clean_str.startswith(alias + ' ')):
            return canonical

    # Handle prefixed descriptors, e.g. "cup diced" -> "cup"
    words = clean_str.split()
    if words and words[0] in UNIT_ALIASES:
        return UNIT_ALIASES[words[0]]

    return clean_str


def parse_quantity(quantity_str):
    """Parses a quantity string into a float (supports decimals, fractions, mixed numbers)."""
    if quantity_str is None:
        raise ValueError("Quantity string cannot be None.")

    if isinstance(quantity_str, (int, float)):
        return float(quantity_str)

    quantity_str = str(quantity_str).strip()
    if not quantity_str:
        raise ValueError("Empty quantity string.")

    # Mixed number, e.g., "1 1/2"
    if ' ' in quantity_str:
        parts = quantity_str.split()
        if len(parts) == 2 and '/' in parts[1]:
            try:
                whole_num = float(parts[0])
                num, den = parts[1].split('/', 1)
                den_f = float(den)
                if den_f == 0:
                    raise ValueError("Denominator cannot be zero.")
                return whole_num + (float(num) / den_f)
            except (ValueError, IndexError):
                pass

    # Simple fraction, e.g., "1/2"
    if '/' in quantity_str:
        fraction_parts = quantity_str.split('/')
        if len(fraction_parts) == 2:
            try:
                numerator = float(fraction_parts[0])
                denominator = float(fraction_parts[1])
                if denominator == 0:
                    raise ValueError("Denominator cannot be zero.")
                return numerator / denominator
            except ValueError:
                pass

    # Clean non-numeric trailing text if present (e.g. "15.5g" -> "15.5")
    match = re.search(r"^([\d.]+)", quantity_str)
    if match:
        try:
            return float(match.group(1))
        except ValueError:
            pass

    try:
        return float(quantity_str)
    except ValueError:
        raise ValueError(f"Could not parse quantity: '{quantity_str}'")


def parse_quantity_and_unit(quantity_str):
    """Parses a quantity string into a (quantity, unit) tuple.

    Handles single and dual/parenthetical formats, e.g.:
    - "500 g" -> (500.0, "g")
    - "15 oz (425 g)" -> (15.0, "oz")
    - "1.5 cup diced" -> (1.5, "cup diced")
    """
    if not quantity_str:
        return None, None

    cleaned_str = str(quantity_str).strip()

    # Look for parenthetical weight/volume if outer part isn't already mass/volume
    paren_match = re.search(r"\(([\d\s./]+)\s*([a-zA-Z\s.]+)\)", cleaned_str)
    outer_without_paren = re.sub(r"\(.*?\)", "", cleaned_str).strip()
    outer_match = re.search(r"^([\d\s./]+)\s*(.*)$", outer_without_paren)

    if outer_match:
        qty_part = outer_match.group(1).strip()
        unit_part = outer_match.group(2).strip().lower()
        try:
            qty = parse_quantity(qty_part)
            if unit_part and get_base_unit_type(normalize_unit(unit_part)) in ('mass', 'volume'):
                return qty, unit_part
        except ValueError:
            pass

    if paren_match:
        try:
            p_qty = parse_quantity(paren_match.group(1).strip())
            p_unit = paren_match.group(2).strip().lower()
            norm = normalize_unit(p_unit)
            if get_base_unit_type(norm) in ('mass', 'volume'):
                return p_qty, p_unit
        except ValueError:
            pass

    match = re.search(r"^([\d\s./]+)\s*(.*)$", cleaned_str)
    if match:
        qty_part = match.group(1).strip()
        unit_part = match.group(2).strip().lower()
        try:
            qty = parse_quantity(qty_part)
            unit = unit_part if unit_part else 'unit'
            return qty, unit
        except ValueError:
            pass

    return None, None


def parse_quick_entry(text):
    """Parses natural language quick entry strings like:
    - '2 lb ground beef' -> (2.0, 'lb', 'ground beef')
    - '3 cans black beans' -> (3.0, 'can', 'black beans')
    - 'milk 1 gallon' -> (1.0, 'gallon', 'milk')
    - 'eggs 12' -> (12.0, 'unit', 'eggs')
    - 'avocado' -> (1.0, 'unit', 'avocado')
    """
    if not text or not str(text).strip():
        return 1.0, 'unit', ''

    raw = str(text).strip()

    # Pattern 1: Leading quantity + optional unit + ingredient name (e.g. "1 1/2 cup flour", "2 lbs ground beef", "3 onions")
    m = re.match(r"^(\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)\s*(.*)$", raw)
    if m:
        qty = parse_quantity(m.group(1))
        rest = m.group(2).strip()
        if not rest:
            return qty, 'unit', ''
        words = rest.split()
        # Check two-word unit like "fl oz"
        if len(words) >= 3 and f"{words[0].lower()} {words[1].lower()}" in UNIT_ALIASES:
            unit = UNIT_ALIASES[f"{words[0].lower()} {words[1].lower()}"]
            name = " ".join(words[2:]).strip().lower()
            return qty, unit, name
        # Check single-word unit
        if len(words) >= 2 and words[0].lower().rstrip('.') in UNIT_ALIASES:
            unit = UNIT_ALIASES[words[0].lower().rstrip('.')]
            # Strip optional "of " (e.g. "2 cups of milk")
            remaining_words = words[1:]
            if len(remaining_words) > 1 and remaining_words[0].lower() == 'of':
                remaining_words = remaining_words[1:]
            name = " ".join(remaining_words).strip().lower()
            return qty, unit, name
        # Otherwise it's a count of the item (e.g. "3 avocados")
        return qty, 'unit', rest.lower()

    # Pattern 2: Ingredient name followed by quantity + unit at the end (e.g. "milk 64 fl oz", "eggs 12")
    m_end = re.match(r"^(.*?)\s+(\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)\s*([a-zA-Z.]*(?:\s+oz)?)$", raw)
    if m_end and m_end.group(1).strip():
        name = m_end.group(1).strip().lower()
        qty = parse_quantity(m_end.group(2))
        unit_raw = m_end.group(3).strip().lower()
        unit = normalize_unit(unit_raw) if unit_raw else 'unit'
        return qty, unit, name

    return 1.0, 'unit', raw.lower()


def get_base_unit_type(unit):
    """Determines if a unit is for mass, volume, or count/container."""
    if not unit:
        return 'count'

    norm = normalize_unit(unit)
    if norm in STANDARD_MASS_TO_G:
        return 'mass'
    if norm in STANDARD_VOLUME_TO_ML:
        return 'volume'
    return 'count'


def get_base_unit(unit_type):
    """Returns the canonical base unit ('g', 'ml', 'unit') for a given unit type."""
    if unit_type == 'mass':
        return 'g'
    if unit_type == 'volume':
        return 'ml'
    return 'unit'


def get_category_density(category_name):
    """Gets default density for an ingredient category."""
    if not category_name:
        return 1.0
    cat_lower = str(category_name).strip().lower()
    return CATEGORY_DEFAULT_DENSITIES.get(cat_lower, 1.0)


def _unit_to_grams(unit, density, unit_weight_g, ingredient_id=None, conn=None):
    """Returns how many grams 1 `unit` of an ingredient weighs, using custom rules, standard factors, density, and piece weights."""
    norm = normalize_unit(unit)

    # 1. Check custom ingredient conversion rules if ingredient_id is provided
    if ingredient_id and conn:
        rows = conn.execute(
            "SELECT from_unit, to_unit, factor FROM ingredient_conversions WHERE ingredient_id = ?",
            (ingredient_id,)
        ).fetchall()
        for r in rows:
            fu = normalize_unit(r['from_unit'])
            tu = normalize_unit(r['to_unit'])
            factor = r['factor']
            if fu == norm and factor > 0:
                if tu in STANDARD_MASS_TO_G:
                    return factor * STANDARD_MASS_TO_G[tu]
                if tu in STANDARD_VOLUME_TO_ML:
                    return factor * STANDARD_VOLUME_TO_ML[tu] * density
                if tu == 'unit':
                    return factor * unit_weight_g
            elif tu == norm and factor > 0:
                if fu in STANDARD_MASS_TO_G:
                    return STANDARD_MASS_TO_G[fu] / factor
                if fu in STANDARD_VOLUME_TO_ML:
                    return (STANDARD_VOLUME_TO_ML[fu] * density) / factor
                if fu == 'unit':
                    return unit_weight_g / factor

    # 2. Standard mass units
    if norm in STANDARD_MASS_TO_G:
        return STANDARD_MASS_TO_G[norm]

    # 3. Standard volume units (1 ml = density g)
    if norm in STANDARD_VOLUME_TO_ML:
        return STANDARD_VOLUME_TO_ML[norm] * density

    # 4. Count or container units
    if norm == 'unit':
        return unit_weight_g if unit_weight_g and unit_weight_g > 0 else 120.0

    return DEFAULT_CONTAINER_WEIGHTS_G.get(norm, unit_weight_g or 120.0)


def convert_to_base(quantity, unit, ingredient_id=None, density_g_ml=None, conn=None, skip_hierarchical=False, last_unit=None):
    """Converts a given quantity and unit to the ingredient's base unit quantity.

    Supports seamless conversions across mass, volume, and count/containers using:
    1. Explicit `ingredient_conversions` rules (including parent inheritance)
    2. Standard unit conversions (`unit_conversions` / `STANDARD_MASS_TO_G` / `STANDARD_VOLUME_TO_ML`)
    3. Ingredient/Parent/Culinary/Category `density_g_ml` and `unit_weight_g`
    """
    if density_g_ml is not None and not isinstance(density_g_ml, (int, float)):
        if conn is None:
            conn = density_g_ml
        density_g_ml = None

    close_conn = False
    if conn is None:
        conn = get_db_connection()
        close_conn = True

    try:
        norm_unit = normalize_unit(unit)
        ingredient = None
        parent = None
        category = 'Other'
        ing_name = ''

        if ingredient_id:
            ingredient = conn.execute("SELECT * FROM ingredients WHERE id = ?", (ingredient_id,)).fetchone()
            if ingredient:
                ing_name = ingredient['name']
                category = ingredient['category'] or 'Other'
                if ingredient['parent_id']:
                    parent = conn.execute("SELECT * FROM ingredients WHERE id = ?", (ingredient['parent_id'],)).fetchone()

        culinary_density, culinary_unit_weight = get_culinary_defaults(ing_name, category)

        # Resolve effective density
        actual_density = density_g_ml if isinstance(density_g_ml, (int, float)) and density_g_ml > 0 else None
        if not actual_density and ingredient and ingredient['density_g_ml'] and ingredient['density_g_ml'] > 0:
            actual_density = ingredient['density_g_ml']
        if not actual_density and parent and parent['density_g_ml'] and parent['density_g_ml'] > 0:
            actual_density = parent['density_g_ml']
        if not actual_density:
            actual_density = culinary_density or get_category_density(category)

        # Resolve effective unit weight (grams per 1 'unit')
        unit_weight_g = None
        if ingredient and 'unit_weight_g' in ingredient.keys() and ingredient['unit_weight_g'] and ingredient['unit_weight_g'] > 0:
            unit_weight_g = ingredient['unit_weight_g']
        elif parent and 'unit_weight_g' in parent.keys() and parent['unit_weight_g'] and parent['unit_weight_g'] > 0:
            unit_weight_g = parent['unit_weight_g']
        else:
            unit_weight_g = culinary_unit_weight

        source_unit_type = get_base_unit_type(norm_unit)
        target_base_unit = normalize_unit(ingredient['base_unit']) if (ingredient and ingredient['base_unit']) else get_base_unit(source_unit_type)
        target_base_unit_type = ingredient['base_unit_type'] if (ingredient and ingredient['base_unit_type']) else get_base_unit_type(target_base_unit)

        if norm_unit == target_base_unit:
            return (float(quantity), target_base_unit, target_base_unit_type)

        # Check direct custom conversion on ingredient or parent first
        for check_id in ([ingredient_id] if ingredient_id else []) + ([parent['id']] if (parent and not skip_hierarchical) else []):
            res = conn.execute(
                "SELECT factor, to_unit FROM ingredient_conversions WHERE ingredient_id = ? AND LOWER(from_unit) IN (?, ?)",
                (check_id, norm_unit, norm_unit + 's')
            ).fetchone()
            if res and res['to_unit'] != last_unit:
                tu = normalize_unit(res['to_unit'])
                if tu == target_base_unit:
                    return (quantity * res['factor'], target_base_unit, target_base_unit_type)
                qty_inter = quantity * res['factor']
                return convert_to_base(qty_inter, tu, ingredient_id=ingredient_id, density_g_ml=actual_density, conn=conn, skip_hierarchical=True, last_unit=norm_unit)

            res_rev = conn.execute(
                "SELECT factor, from_unit FROM ingredient_conversions WHERE ingredient_id = ? AND LOWER(to_unit) IN (?, ?)",
                (check_id, norm_unit, norm_unit + 's')
            ).fetchone()
            if res_rev and res_rev['factor'] != 0 and res_rev['from_unit'] != last_unit:
                fu = normalize_unit(res_rev['from_unit'])
                if fu == target_base_unit:
                    return (quantity / res_rev['factor'], target_base_unit, target_base_unit_type)
                qty_inter = quantity / res_rev['factor']
                return convert_to_base(qty_inter, fu, ingredient_id=ingredient_id, density_g_ml=actual_density, conn=conn, skip_hierarchical=True, last_unit=norm_unit)

        # Universal gram-bridge conversion (works cleanly across mass, volume, and count/containers)
        effective_id = ingredient_id or (parent['id'] if parent else None)
        from_g = _unit_to_grams(norm_unit, actual_density, unit_weight_g, effective_id, conn)
        to_g = _unit_to_grams(target_base_unit, actual_density, unit_weight_g, effective_id, conn)

        if to_g > 0:
            final_qty = (quantity * from_g) / to_g
            return (final_qty, target_base_unit, target_base_unit_type)

        return (float(quantity), target_base_unit, target_base_unit_type)
    finally:
        if close_conn and conn:
            conn.close()


def convert_units(quantity, from_unit, to_unit, ingredient_id=None, conn=None):
    """Converts `quantity` from `from_unit` to `to_unit` for any ingredient (or generic fallback)."""
    norm_from = normalize_unit(from_unit)
    norm_to = normalize_unit(to_unit)

    if norm_from == norm_to:
        return float(quantity)

    close_conn = False
    if conn is None:
        conn = get_db_connection()
        close_conn = True

    try:
        qty_in_base, base_unit, _ = convert_to_base(quantity, norm_from, ingredient_id, conn=conn)
        if norm_to == base_unit:
            return qty_in_base
        target_unit_in_base, _, _ = convert_to_base(1.0, norm_to, ingredient_id, conn=conn)
        if target_unit_in_base == 0:
            return qty_in_base
        return qty_in_base / target_unit_in_base
    except Exception as e:
        print(f"Warning in convert_units: {e}")
        return float(quantity)
    finally:
        if close_conn and conn:
            conn.close()


def needs_conversion_prompt(unit, ingredient_id, conn=None):
    """Always returns False so users are never interrupted by blocking conversion prompts."""
    return False


def get_conversion_prompt_html(ingredient_id, original_quantity, original_unit, pending_quantity):
    """Legacy stub retained for backward compatibility."""
    return ""


def get_new_ingredient_conversion_prompt_html(ingredient_name, original_quantity, original_unit):
    """Legacy stub retained for backward compatibility."""
    return ""


def format_fraction(num):
    """Converts a float to a clean string with common fractions or tidy decimals."""
    if num is None:
        return "0"
    try:
        num = float(num)
    except (ValueError, TypeError):
        return str(num)

    if abs(num) < 1e-6:
        return "0"

    integer_part = int(num)
    decimal_part = abs(num - integer_part)

    if decimal_part < 0.02:
        return str(integer_part)
    if decimal_part > 0.98:
        return str(integer_part + (1 if num >= 0 else -1))

    fractions = {
        1/8: "1/8",
        1/4: "1/4",
        1/3: "1/3",
        1/2: "1/2",
        2/3: "2/3",
        3/4: "3/4",
    }

    closest_fraction = ""
    min_diff = float('inf')
    for frac_val, frac_str in fractions.items():
        diff = abs(decimal_part - frac_val)
        if diff < 0.03 and diff < min_diff:
            min_diff = diff
            closest_fraction = frac_str

    integer_str = str(integer_part) if integer_part > 0 else ""
    if closest_fraction:
        return f"{integer_str} {closest_fraction}".strip()
    return f"{num:.2f}".rstrip('0').rstrip('.')


def convert_from_base(base_quantity, base_unit, density_g_ml=None, conn=None):
    """Converts a quantity from base unit to a human-readable volume/unit string."""
    if not base_unit or base_unit == 'unit':
        return f"{format_fraction(base_quantity)} unit"
    if base_quantity == 0:
        return f"0 {base_unit}"

    preferred_units = ['gallon', 'quart', 'pint', 'cup', 'tbsp', 'tsp']
    if base_unit == 'ml':
        quantity_in_ml = base_quantity
    elif base_unit == 'g':
        density = density_g_ml if density_g_ml and density_g_ml > 0 else 1.0
        quantity_in_ml = base_quantity / density
    else:
        return f"{format_fraction(base_quantity)} {base_unit}"

    cup_factor = STANDARD_VOLUME_TO_ML['cup']
    quantity_in_cups = quantity_in_ml / cup_factor

    if 0.25 <= quantity_in_cups < 4:
        return f"{format_fraction(quantity_in_cups)} cup"

    for u in preferred_units:
        factor = STANDARD_VOLUME_TO_ML[u]
        converted_quantity = quantity_in_ml / factor
        if converted_quantity >= 1:
            return f"{format_fraction(converted_quantity)} {u}"

    if quantity_in_cups > 0:
        return f"{format_fraction(quantity_in_cups)} cup"

    return f"{quantity_in_ml:.2f} ml".rstrip('0').rstrip('.')
