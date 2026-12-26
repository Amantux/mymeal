"""A word that decides whether a food is safe stays on what is to be bought."""
import random
import re
from datetime import date
from types import SimpleNamespace

import mcp_server
import pytest
from fixtures import pantry_recipes, pantry_recipes_24
from test_mcp_recipe_tools import _fn, mcp_api  # noqa: F401

from app.extensions import db
from app.models import Recipe, ShoppingListItem
from app.services.ai import agent
from app.services.plan_ingredients import _ingredient_name
from app.services.shopping import build_from_recipes


def _save(client, *rows, **more):
    res = client.post("/api/v1/recipes", json={"name": "R", "ingredients": [
        {"display": row} if isinstance(row, str) else row for row in rows],
        **more})
    assert res.status_code == 201, res.get_json()
    return res.get_json()["id"]


def _from_recipes(client, *ids):
    made = client.post("/api/v1/shopping-lists", json={"name": "L"}).get_json()
    return client.post(f"/api/v1/shopping-lists/{made['id']}/from-recipes",
                       json={"recipeIds": list(ids)}).get_json()["items"]


def _from_plan(client, recipe_id):
    """The list built from a plan, and the names Edibl is told."""
    today = date.today().isoformat()
    client.post("/api/v1/mealplans", json={
        "date": today, "recipeId": recipe_id, "meal": "dinner"})
    made = client.post("/api/v1/shopping-lists", json={"name": "P"}).get_json()
    items = client.post(f"/api/v1/shopping-lists/{made['id']}/from-mealplan",
                        json={"start": today, "end": today}).get_json()["items"]
    told = client.get("/api/v1/plan/ingredients").get_json()["items"]
    return items, [i["name"] for i in told]


def _bought(items):
    return sorted((i["quantity"], i["unit"], i["display"]) for i in items)


def _editor(quantity, unit, food, note="", qualifier=""):
    """What the recipe editor sends for a row typed into its boxes."""
    named = " ".join(filter(None, [quantity, unit, qualifier, food]))
    return {"quantity": quantity, "unit": unit, "food": food, "note": note,
            "qualifier": qualifier,
            "display": f"{named}, {note}" if note else named}


def _set(text):
    return set(text.replace("-", " ").replace("soya", "soy")
               .replace("'s", "").split())


def _plain_row(line, **more):
    return SimpleNamespace(**{
        "display": line, "food": None, "food_id": None, "unit": None,
        "qualifier": "", "note": "", "quantity": 1, "free_text": False,
        "ref_recipe": None, "ref_recipe_id": None, **more})


def _listed(*rows):
    return [i["display"] for i in build_from_recipes(
        [SimpleNamespace(id="r", ingredients=list(rows))])]


def _ways(words, food):
    butter = SimpleNamespace(name=food, aliases=[], aisle="")
    row, tied = _plain_row, {"food": butter, "food_id": "f"}
    return [
        row(f"50 g {words} {food}"), row(f"50 g {food} ({words})"),
        row(f"50 g ({words}) {food}"), row(f"50 g {food}, {words}"),
        row(f"50 g large {words} {food}, chopped"),
        row(f"50 g {food}", note=words), row(f"50 g {food}", qualifier=words),
        row(f"50 g {words} {food}", **tied),
        row(f"50 g {food}, {words}", note=words, **tied),
        row(f"50 g {food}", note=words, **tied),
        row(f"50 g {food}", qualifier=words, **tied),
        row("", qualifier=words, **tied)]


#: Words nobody listed, made up anew from a fixed seed, and some that were
#: forgotten once.
_DICE = random.Random(121)
MADE_UP = ["".join(_DICE.choice(c) for c in ("bdfgklmnprtvz", "aeiou") * 4)
           for _ in range(25)]
FORGOTTEN = [
    "tapioca", "cassava", "millet", "sorghum", "teff", "maize", "soja",
    "soybean", "tigernut", "dairyfree", "lactofree", "nondairy", "plantbased",
    "glutenfree", "free-from", "coeliac", "sunflower", "turkey", "veg",
    "imitation", "non-alcoholic", "unpasteurised", "raw milk", "вегетарианский"]


@pytest.mark.parametrize("words", MADE_UP + FORGOTTEN)
def test_a_word_nobody_listed_is_kept(words):
    said = set(words.replace("-", " ").split())
    for food in ("butter", "milk", "flour", "cheese", "sausages", "bacon",
                 "crab", "beer", "pasta", "eggs", "cheddar"):
        ways = _ways(words, food)
        for row in ways:
            plain, other = _listed(_plain_row(f"50 g {food}"), row)
            assert plain in (food, food.rstrip("s"))
            assert said <= set(re.findall(r"[^\W\d_]+", other)), row
            assert food in other
            told = _ingredient_name(row)
            assert said <= set(re.findall(r"[^\W\d_]+", told)), row
        assert len(_listed(*ways)) == 1, food


def test_the_claim_comes_first_in_what_edibl_is_told():
    for row in _ways("vegan", "butter")[1:4] + _ways("vegan", "butter")[5:7]:
        assert _ingredient_name(row) == "vegan butter"


@pytest.mark.parametrize("texts", [
    ("50 g shrimp", "50 g prawns, peeled and deveined", "50 g king prawns"),
    ("50 g goat's cheese", "50 g goats cheese", "50 g goats' cheese",
     "50 g goat cheese"),
    ("50 g vegan sausage", "50 g vegan sausages", "50 g sausages (vegan)"),
    ("50 g gluten-free flour", "50 g gluten free flour", "50 g flour, gluten-free"),
    ("50 g soya milk", "50 g soy milk", "50 g soja milk", "50 g milk (soya)"),
])
def test_two_spellings_of_one_thing_are_one_row(texts):
    assert len(_listed(*map(_plain_row, texts))) == 1


def test_a_choice_is_not_added_to_what_it_offers():
    assert len(_listed(_plain_row("1 l milk, whole or oat"),
                       _plain_row("1 l oat milk"), _plain_row("1 l milk"))) == 3


def test_ordinary_recipes_make_hardly_more_rows():
    """367 lines of real recipes were 132 rows by plain name alone. The rest
    are basmati and arborio rice, dried thyme, pork sausages and the like."""
    def texts(value):
        if isinstance(value, dict):
            value = list(value.values())
        return [value] if isinstance(value, str) else [
            text for one in value for text in texts(one)] if isinstance(
                value, (list, tuple)) else []
    lines = dict.fromkeys(text for text in (
        *texts(pantry_recipes.RECIPES), *texts(pantry_recipes_24.RECIPES))
        if re.match(r"[\d½¼¾a-zA-Z]", text))

    assert len(lines) == 367
    assert len(_listed(*map(_plain_row, lines))) <= 139


@pytest.mark.parametrize("words, food", [
    ("vegan", "butter"), ("vegan", "cheese"), ("gluten-free", "flour"),
    ("gluten free", "pasta"), ("dairy-free", "yoghurt"),
    ("lactose-free", "milk"), ("nut-free", "chocolate"),
    ("egg-free", "mayonnaise"), ("plant-based", "mince"), ("soya", "milk"),
    ("soy", "yoghurt"), ("oat", "milk"), ("oat", "flour"),
    ("almond", "milk"), ("coconut", "yoghurt"), ("sugar-free", "jam"),
    ("no added sugar", "jam"), ("non-dairy", "cream"),
    ("low-salt", "stock"), ("goat's", "milk"), ("halal", "mince"),
    ("unsweetened", "yoghurt"), ("fat-free", "yoghurt"),
])
@pytest.mark.parametrize("way", ["line", "boxes", "qualifier", "no line"])
def test_the_word_is_kept_and_nothing_merges(auth_client, words, food, way):
    row = {"line": {"display": f"50 g {words} {food}"},
           "boxes": _editor("50", "g", f"{words} {food}"),
           "qualifier": _editor("50", "g", food, qualifier=words),
           "no line": {"quantity": 50, "unit": "g", "food": f"{words} {food}"},
           }[way]
    recipe = _save(auth_client, f"100 g {food}", row)

    items, told = _from_plan(auth_client, recipe)

    for got in (items, _from_recipes(auth_client, recipe)):
        plain, other = sorted(got, key=lambda i: -i["quantity"])
        assert (plain["quantity"], other["quantity"]) == (100, 50)
        assert _set(words) <= _set(other["display"])
        assert not _set(words) & _set(plain["display"])
    assert len(told) == 2
    assert _set(words) <= _set(told[1])


def test_it_is_not_tied_to_the_plain_food(auth_client, app):
    """The food row is butter; the thing to buy is not."""
    recipe = _save(auth_client, _editor("50", "g", "vegan butter"),
                   _editor("100", "g", "butter"))
    _from_recipes(auth_client, recipe)

    with app.app_context():
        assert {i.display: bool(i.food_id) for i in db.session.query(
            ShoppingListItem)} == {"butter": True, "vegan butter": False}


def test_two_of_the_same_are_one_purchase(auth_client):
    ids = [_save(auth_client, text) for text in (
        "50 g vegan butter", "75 g vegan butter, softened", "100 g butter",
        "30 g dairy-free butter", "20 g dairy free butter")]

    assert _bought(_from_recipes(auth_client, *ids)) == [
        (50, "g", "dairy-free butter"), (100, "g", "butter"),
        (125, "g", "vegan butter")]


@pytest.mark.parametrize("row, display", [
    ("50 g butter (vegan)", "vegan butter"),
    ("50 g (vegan) butter", "vegan butter"),
    ("50 g butter, vegan", "vegan butter"),
    ("50 g butter, not vegan", "butter (not vegan)"),
    ("50 g butter, whole or oat", "butter (whole or oat)"),
    ("50 g butter, for the almond cake", "butter (for the almond cake)"),
    ("50 g vegan butter (contains nuts)", "vegan butter (contains nuts)"),
    ("50 g butter, vegan, may contain nuts",
     "vegan butter (may contain nuts)"),
    ("50 g butter, Breton style farmhouse churned",
     "butter (Breton style farmhouse churned)"),
    ("50 g butter without milk", "butter without milk"),
    ("200 g pasta made from lentils", "pasta made from lentils"),
    ("200 g rice, water, salt", "rice (water, salt)"),
    ("Salt and pepper", "Salt and pepper"),
    ("1 bottle of lactose-free milk", "lactose-free milk"),
    ("50 g butter or vegan butter, melted", "butter or vegan butter"),
    ("200 g tin sardines in soya oil", "tin sardines in soya oil"),
    ("8 corn or flour tortillas", "corn or flour tortillas"),
    (_editor("50", "g", "butter", note="vegan"), "vegan butter"),
    ({"display": "50 g butter", "note": "dairy-free"}, "dairy-free butter"),
    ({"display": "200 ml milk", "note": "oat"}, "oat milk"),
    ({"display": "50 g margarine", "food": "butter"}, "margarine (butter)"),
    ({"display": "a knob of vegan butter, to finish", "freeText": True},
     "a knob of vegan butter, to finish"),
    ({"display": "2 handfuls of vegan butter", "freeText": True},
     "2 handfuls of vegan butter"),
    ({"display": "a knob of butter", "freeText": True, "note": "vegan"},
     "a knob of butter, vegan"),
])
def test_wherever_the_row_says_it(auth_client, row, display):
    items = _from_recipes(auth_client, _save(auth_client, row, "100 g butter"))

    assert sorted(i["display"] for i in items) == sorted(["butter", display])


@pytest.mark.parametrize("text, display", [
    ("50 g unsalted butter", "butter"), ("4 large free-range eggs", "egg"),
    ("100 g kosher salt", "salt"), ("2 tsp Vietnamese cinnamon", "cinnamon"),
    ("50 g butter, cut into 2 cm cubes, at room temperature", "butter"),
    ("2 onions, peeled and finely chopped", "onion"),
    ("3 tbsp olive oil, plus extra for drizzling", "olive oil"),
    ("2 x 400 g tins chopped tomatoes, drained", "tomato"),
    ("1 (400g) can kidney beans", "kidney beans"),
    ("1 tsp freshly ground black pepper", "black pepper"),
    ("200 g raw king prawns", "prawns"), ("200 g shrimp", "prawns"),
    ("50 g butter, for the sauce", "butter"),
    ({"display": "50 g butter", "note": "Use the best you can find"}, "butter"),
    ("200 g rice", "rice"), ("250 ml oat milk", "oat milk"),
])
def test_any_other_variety_is_dropped_as_before(auth_client, text, display):
    (item,) = _from_recipes(auth_client, _save(auth_client, text))

    assert item["display"] == display


def test_a_long_note_fits_the_column(auth_client):
    note = "or the vegan one " * 30
    (item,) = _from_recipes(auth_client, _save(
        auth_client, {"display": "50 g butter", "note": note.strip()}))

    assert item["display"].startswith("butter (or the vegan one")
    assert len(item["display"]) == ShoppingListItem.display.type.length


def test_a_linked_recipe_keeps_it_too(auth_client):
    sauce = _save(auth_client, "50 g vegan butter")
    pie = _save(auth_client, "100 g butter", {
        "display": "1 batch sauce", "refRecipeId": sauce})

    items, told = _from_plan(auth_client, pie)

    assert _bought(items) == [(50, "g", "vegan butter"), (100, "g", "butter")]
    assert "50 g vegan butter" in told or "vegan butter" in told


def test_what_is_added_by_itself_is_left_as_it_was(auth_client, app, mcp_api):  # noqa: F811
    recipe = _save(auth_client, "1 egg")
    with app.app_context():
        gid = db.session.get(Recipe, recipe).group_id
        assert agent.execute_tool(gid, "add_to_shopping_list", {
            "item": "vegan butter"})["added"] == "vegan butter"
    _fn(mcp_server.add_to_shopping_list)("soya milk")
    made = auth_client.post("/api/v1/shopping-lists", json={"name": "L"}).get_json()
    for route, body in (("items", {"display": "vegan cheese"}),
                        ("bulk-items", {"lines": ["vegan cheese"]})):
        auth_client.post(f"/api/v1/shopping-lists/{made['id']}/{route}", json=body)

    assert _fn(mcp_server.get_shopping_list)()["items"] is not None
    got = auth_client.get(f"/api/v1/shopping-lists/{made['id']}").get_json()
    assert [i["display"] for i in got["items"]] == ["vegan cheese"] * 2
