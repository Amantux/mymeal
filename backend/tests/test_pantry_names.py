"""Plain names, brands, and why a line was not checked."""
import pytest
from test_pantry_match import _Recipe, count, grams, lot

from app.services import food_resolve, inventory, pantry_names


def _line(text, stock, **row):
    (got,) = inventory.rank_recipes([_Recipe("R", []).add(text, **row)], stock)
    return got["ingredients"][0]


def _lot(name, amount=5000, unit="g", brand=None):
    made = lot(name, amount, unit, base=(amount, unit) if unit in (
        "g", "ml", "count") else None)
    return {**made, "brand": brand} if brand else made


# --- plain names ---------------------------------------------------------

@pytest.mark.parametrize("text, name, unit", [
    ("2 tbsp extra virgin olive oil", "Olive oil", "ml"),
    ("400g can chickpeas", "Chickpeas", "g"),
    ("330g can sweetcorn", "Sweetcorn", "g"),
    ("2 x 400g cans chickpeas", "Chickpeas", "g"),
    ("2 400g cans chickpeas", "Chickpeas", "g"),
    ("85g feta cheese", "Feta", "g"),
    ("85g feta", "Feta cheese", "g"),
    ("250g strong cheddar", "Cheddar", "g"),
    ("250g cheddar", "Extra Mature Cheddar", "g"),
    ("1 cup white sugar", "Sugar", "g"),
    ("1 cup white sugar", "Granulated sugar", "g"),
    ("200g red split lentils", "Red lentils", "g"),
    ("50g unsweetened cocoa powder", "Cocoa powder", "g"),
    ("500g ground beef", "Beef mince", "g"),
    ("500g minced lamb", "Lamb mince", "g"),
    ("200 ml vegetable broth", "Vegetable stock", "ml"),
    ("4 brown onions", "Onions", "count"),
    ("2 bay leaves", "Bay leaf", "count"),
    ("100g gruyère", "Gruyere cheese", "g"),
    ("1 head cauliflower", "Cauliflower", "count"),
])
def test_a_grade_of_a_food_is_that_food(text, name, unit):
    got = _line(text, [_lot(name, unit=unit)])

    assert (got["quantity"], got["reason"], got["reasonText"]) == (
        "enough", None, None)


@pytest.mark.parametrize("text, name", [
    # real varieties
    ("50g cocoa powder", "Sweetened cocoa powder"),
    ("50g unsweetened cocoa powder", "Drinking chocolate"),
    ("250g cheddar", "Smoked cheddar"),
    ("250g cheddar", "Vegan cheddar"),
    ("250g strong cheddar", "Reduced fat cheddar"),
    ("250g smoked cheddar", "Cheddar"),
    ("200 ml whole milk", "Skimmed milk"),
    ("200 ml skimmed milk", "Whole milk"),
    ("200 ml milk", "Oat milk"),
    ("200g white chocolate", "Chocolate"),
    ("200g white rice", "Brown rice"),
    ("200g white sugar", "Icing sugar"),
    ("200g white sugar", "Brown sugar"),
    ("4 brown onions", "Red onions"),
    ("200g natural yoghurt", "Strawberry yoghurt"),
    ("200ml dry white wine", "White wine vinegar"),
    # the joint, the root and the nut are not what was ground from them
    ("500g ground beef", "Beef"),
    ("500g beef", "Beef mince"),
    ("500g potatoes", "Mashed potato"),
    ("1 tsp ground ginger", "Ginger"),
    ("1 tsp ginger", "Ground ginger"),
    ("1 tsp ground coriander", "Coriander"),
    ("30g coriander", "Ground coriander"),
    ("100g almonds", "Ground almonds"),
    ("100g ground almonds", "Almonds"),
    # as bought, or as cooked
    ("200g spaghetti", "Fresh spaghetti"),
    ("200g dried spaghetti", "Fresh spaghetti"),
    ("200g rice", "Cooked rice"),
    ("400g can chickpeas", "Dried chickpeas"),
    # a head of these is not one of what a pantry counts
    ("1 head garlic", "Garlic"),
    ("1 head celery", "Celery"),
])
def test_another_food_or_another_form_of_it_is_not(text, name):
    for unit in ("g", "ml", "count"):
        got = _line(text, [_lot(name, unit=unit)])
        assert got["quantity"] != "enough", unit


@pytest.mark.parametrize("text, name", [
    ("500g mashed potato", "Mashed potato"),
    ("1 tsp ground ginger", "Ground ginger"),
    ("100g ground almonds", "Ground almonds"),
    ("200g fresh spaghetti", "Fresh spaghetti"),
])
def test_the_form_the_line_asks_for_is_that_form(text, name):
    assert _line(text, [_lot(name)])["quantity"] == "enough"


def test_a_spoonful_of_what_is_also_sold_fresh_is_weighed_only_when_ground():
    assert _line("1 tsp ground cardamom",
                 [_lot("Ground cardamom")])["quantity"] == "enough"
    assert _line("1 tsp cardamom", [_lot("Cardamom")])["quantity"] == "unknown"


# --- pepper --------------------------------------------------------------

_SALT = _lot("Salt")


@pytest.mark.parametrize("text, name, state", [
    ("salt and pepper", "Peppers", False),
    ("a pinch of pepper", "Peppers", False),
    ("1 tsp pepper", "Peppers", False),
    ("a pinch of pepper", "Red pepper", False),
    ("a pinch of pepper", "Sweet pepper", False),
    ("salt and black pepper", "Peppers", False),
    ("salt and black pepper", "White pepper", False),
    ("salt and white pepper", "Black pepper", False),
    ("black pepper, to taste", "White pepper", False),
    ("salt and pepper", "Pepper", True),
    ("salt and pepper", "Black pepper", True),
    ("salt and pepper", "White pepper", True),
    ("salt and pepper", "Ground pepper", True),
    ("salt and black pepper", "Black pepper", True),
    ("salt and freshly ground black pepper", "Black pepper", True),
    ("a pinch of pepper", "Black pepper", True),
    ("1 tsp pepper", "White pepper", True),
    ("peppers, to serve", "Peppers", True),
])
def test_the_pepper_that_seasons_is_not_the_vegetable(text, name, state):
    got = _line(text, [_SALT, _lot(name)])

    assert (got["quantity"] == "enough") is state


def test_three_peppers_season_nothing():
    for text in ("salt and pepper", "a pinch of pepper"):
        assert _line(text, [_SALT, count("Pepper", 3)])["quantity"] != "enough"


def test_a_recipe_that_counts_or_weighs_peppers_means_the_vegetable():
    for text in ("2 peppers", "200 g pepper"):
        for unit in ("g", "count"):
            got = _line(text, [_lot("Black pepper", unit=unit)])
            assert (got["onHand"], got["quantity"]) == (False, "short")
    assert _line("2 peppers", [count("Peppers", 2)])["quantity"] == "enough"


# --- two numbers ---------------------------------------------------------

@pytest.mark.parametrize("text, name", [
    ("2 500 g flour", "Flour"),
    ("2 100g eggs", "Eggs"),
    ("500g beef, cut into 3 cubes", "Beef"),
    ("500g beef, cut into 500 g pieces", "Beef"),
])
def test_two_numbers_are_one_amount_only_beside_a_container(text, name):
    for unit in ("g", "count"):
        assert _line(text, [_lot(name, unit=unit)])["quantity"] == "unknown"


def test_the_length_of_the_pieces_is_no_amount():
    assert _line("500g beef, cut into 3cm cubes",
                 [_lot("Beef")])["quantity"] == "enough"


# --- pinches, splashes, and an amount box that holds no amount ------------

def test_a_few_pinches_are_four():
    assert _line("4 pinches salt", [grams("Salt", 1)])["quantity"] == "enough"
    assert _line("5 pinches salt", [grams("Salt", 1)])["quantity"] == "unknown"


def test_a_splash_is_no_more_than_two_tablespoons():
    for text in ("a splash of milk", "drizzle of milk"):
        assert _line(text, [_lot("Milk", 30, "ml")])["quantity"] == "enough"
        assert _line(text, [_lot("Milk", 29, "ml")])["quantity"] == "unknown"


def test_a_handful_is_no_more_than_a_bunch():
    for text in ("a handful of parsley", "small bunch parsley, chopped"):
        assert _line(text, [_lot("Parsley", 1, "bunch")])["quantity"] == "enough"
        assert _line(text, [_lot("Parsley", .5, "bunch")])["quantity"] == "unknown"
    for text in ("2 handfuls of parsley", "large bunch parsley",
                 "a handful of spinach"):
        assert _line(text, [_lot("Parsley", 1, "bunch"),
                            _lot("Spinach", 1, "bunch")])["quantity"] != "enough"


# --- brands --------------------------------------------------------------

@pytest.mark.parametrize("name, brand, left", [
    ("Lurpak Butter", "Lurpak", "Butter"),
    ("LURPAK butter", "lurpak", "butter"),
    ("Butter by Lurpak", "Lurpak", "Butter by"),
    ("Uncle Ben’s Rice", "Uncle Ben's", "Rice"),
    ("Tate & Lyle Caster Sugar", "Tate & Lyle", "Caster Sugar"),
    ("Sainsbury's Butter", "Sainsbury", "Butter"),
    # only exactly that brand, as whole words, where it stands
    ("Butter", "Lurpak", "Butter"),
    ("Rowse Honey", "Row", "Rowse Honey"),
    ("Tate Caster Sugar", "Tate & Lyle", "Tate Caster Sugar"),
    ("Lurpak Butter", None, "Lurpak Butter"),
    ("Lurpak Butter", "  ", "Lurpak Butter"),
    ("Lurpak Butter", 7, "Lurpak Butter"),
    # nothing would be left
    ("Marmite", "Marmite", "Marmite"),
    ("Heinz 57", "Heinz", "Heinz 57"),
    # a "brand" that says what the food is, or is not
    ("Vegan Butter", "Vegan", "Vegan Butter"),
    ("Coconut Milk", "Coconut", "Coconut Milk"),
    ("Dairy Free Co Butter", "Dairy Free Co", "Dairy Free Co Butter"),
    ("Violife Mozzarella", "Violife", "Violife Mozzarella"),
    ("Good Hemp Milk", "Good Hemp", "Good Hemp Milk"),
    ("Splenda Sugar", "Splenda", "Splenda Sugar"),
    ("Naked Glory Mince", "Naked Glory", "Naked Glory Mince"),
    ("Becel Butter", "Becel", "Becel Butter"),
    ("Swerve Sugar", "Swerve", "Swerve Sugar"),
    ("Milkadamia Milk", "Milkadamia", "Milkadamia Milk"),
    ("LoSalt Salt", "LoSalt", "LoSalt Salt"),
    ("Lo Salt Salt", "Lo Salt", "Lo Salt Salt"),
    # that maker under a longer name
    ("Violife Foods Mozzarella", "Violife Foods", "Violife Foods Mozzarella"),
    ("Alpro Soya Milk", "Alpro Soya", "Alpro Soya Milk"),
    ("Provamel Bio Milk", "Provamel Bio", "Provamel Bio Milk"),
    ("The Meatless Farm Co Mince", "The Meatless Farm Co",
     "The Meatless Farm Co Mince"),
    # ...which it opens with, in whole words
    ("Silkie Butter", "Silkie", "Butter"),
    # ...unless that is an everyday word
    *((f"{word} Butter", word, f"{word} Butter") for word in (
        "Clover", "Pure", "Just", "This", "Silk", "Ripple", "Beyond")),
    *((f"{word} Farms Butter", f"{word} Farms", "Butter") for word in (
        "Clover", "Pure", "Just", "This", "Silk", "Ripple", "Beyond")),
    ("Beyond Meat Mince", "Beyond Meat", "Beyond Meat Mince"),
    ("Ripple Foods Milk", "Ripple Foods", "Ripple Foods Milk"),
    ("Old Silk Butter", "Old Silk", "Butter"),
    # a plant that the milk is made of
    ("Sproud Soya Milk", "Sproud Soya", "Sproud Soya Milk"),
    ("Bonsoy Soy Milk", "Bonsoy Soy", "Bonsoy Soy Milk"),
    ("Glebe Farm Oat Milk", "Glebe Farm Oat", "Glebe Farm Oat Milk"),
    # a pattern in a brand is text
    ("Smith (a+)+ Butter", "Smith (a+)+", "Butter"),
])
def test_exactly_the_brand_comes_off_the_name(name, brand, left):
    assert pantry_names.without_brand(name, brand) == left


@pytest.mark.parametrize("name, brand, state", [
    ("Lurpak Butter", "Lurpak", "enough"),
    ("Lurpak Butter", None, "unknown"),
    ("Vegan Butter", None, "unknown"),
    ("Vegan Butter", "Vegan", "unknown"),
    ("Naturli Vegan Butter", "Naturli", "unknown"),
    ("Lurpak Lighter Butter", "Lurpak", "unknown"),
    ("Lurpak Spreadable", "Lurpak", "short"),
])
def test_a_branded_lot_is_the_food_its_name_says_without_the_brand(
        name, brand, state):
    assert _line("200g butter", [_lot(name, brand=brand)])["quantity"] == state


@pytest.mark.parametrize("name, food", [
    ("Barilla Spaghetti No. 5", "Spaghetti"),
    ("Chickpeas in Water", "Chickpeas"), ("Tuna in Spring Water", "Tuna"),
    ("Tuna in Olive Oil", "Tuna in Olive Oil"),
    ("Tuna in Oil", "Tuna in Oil"),
    ("Beans in Tomato Sauce", "Beans in Tomato Sauce"),
])
def test_the_tail_of_a_label_comes_off(name, food):
    assert pantry_names.shelf_name(name, "Barilla") == food


# --- why -----------------------------------------------------------------

@pytest.mark.parametrize("text, stock, reason, said", [
    ("200g butter", [_lot("Lurpak Butter")], "which_food",
     "You have Lurpak Butter, but myMeal can't tell which food it is. "
     "Choose its food in Edibl."),
    # the name on the shelf, not the name with its brand off
    ("200g butter", [_lot("Arla Lactofree Butter", brand="Arla")], "which_food",
     "You have Arla Lactofree Butter, but myMeal can't tell which food it is. "
     "Choose its food in Edibl."),
    ("250g basmati rice, cooked", [_lot("Basmati rice")], None, None),
    ("200g rice", [_lot("Cooked rice")], "different_form", None),
    ("5 g salt", [lot("Salt", None, "presence")], "no_amount_in_edibl",
     "You have Salt, but Edibl has no exact amount for it."),
    ("2 eggs", [grams("Eggs", 500)], "cannot_compare",
     "You have Eggs, but myMeal can't compare its amount with this line's. "
     "To compare them, record it in Edibl in the same unit."),
    ("two dozen eggs", [count("Eggs", 6)], None, None),
    ("200g smoked salmon", [_lot("Salmon")], "may_not_match",
     "You have Salmon, but myMeal can't tell if it is what this line means."),
    ("a splash of milk", [_lot("Milk", 5, "ml")], "may_be_short",
     "You have Milk, but it may not be enough."),
])
def test_a_line_that_was_not_checked_says_why(text, stock, reason, said):
    got = _line(text, stock)

    assert got["quantity"] == "unknown"
    assert got["reason"] in inventory._REASONS
    if reason:
        assert got["reason"] == reason
    if said:
        assert got["reasonText"] == said


@pytest.mark.parametrize("text, name, there, same", [
    ("2 eggs", "Eggs", grams("Eggs", 500), count("Eggs", 6)),
    ("3 garlic cloves", "Garlic", grams("Garlic", 500), lot("Garlic", 6, "clove")),
    ("500 g kidney beans", "Kidney beans", lot("Kidney beans", 3, "can"),
     grams("Kidney beans", 900)),
])
def test_what_it_says_to_do_about_two_amounts_settles_it(text, name, there, same):
    assert _line(text, [there])["reason"] == "cannot_compare"
    assert _line(text, [same])["quantity"] == "enough"


def test_a_reason_repeats_only_so_much_of_a_name():
    got = _line("200g butter", [_lot("Vegan " * 40 + "Butter")])

    assert got["quantity"] == "unknown"
    assert len(got["reasonText"]) < 250


# --- speed ---------------------------------------------------------------

def test_remembering_a_name_changes_no_answer():
    from fixtures import pantry_lines, pantry_recipes, pantry_recipes_24

    names = {*food_resolve.SEED_FOODS, *pantry_lines.PLAIN_PANTRY,
             *pantry_recipes.PANTRY, *pantry_recipes_24.KITCHEN,
             "", " ", "Jalapeño", "Vietnamese Cinnamon", "2 dozen eggs"}
    for recipes in (pantry_recipes.RECIPES, pantry_recipes_24.RECIPES):
        names |= {text for lines in recipes.values() for text, _, _ in lines}
    functions = (food_resolve.normalize_text, food_resolve.normalize,
                 food_resolve.match_key, food_resolve.dropped_qualifier,
                 pantry_names.plain)

    assert len(names) > 500
    for function in functions:
        for _ in range(2):
            assert {n: function(n) for n in names} == {
                n: function.__wrapped__(n) for n in names}
        assert function.cache_info().maxsize    # a pantry is user input
