"""Plain tap water is there, in any amount. No other water is, and no other
food that shares its line."""
from datetime import date
from types import SimpleNamespace

import mcp_server
import pytest
from test_mcp_recipe_tools import _fn, mcp_api  # noqa: F401
from test_pantry_match import _Recipe, count, grams, lot, ml

from app.extensions import db
from app.models import Recipe, ShoppingListItem
from app.services import inventory, safety_words
from app.services.ai import agent


def _suggest(*lines, stock=(), **row):
    recipe = _Recipe("R", [])
    for line in lines:
        recipe.add(line, **row)
    (got,) = inventory.rank_recipes([recipe], list(stock))
    return got


@pytest.mark.parametrize("text", [
    "water", "Water", "500ml water", "tap water", "500 ml cold water",
    "1 cup warm water", "1 1/2 cups lukewarm water (about 40°C)",
    "2 cups hot water", "1 cup boiling water", "½ cup iced water",
    "200ml freshly boiled water", "a splash of water", "2-3 tbsp water",
    "1/4 to 1/2 cup water, divided", "1 cup (250 ml) water",
    "1 cup water, or 250 ml", "1 cup plus 2 tablespoons water",
    "5000 litres water", "water, as needed", "water for boiling",
    "water for the pasta", "water, to cover", "water to thin the sauce",
    "2 litres water, plus more for cooking",
    "3 tbsp ice water", "3 tbsp ice-cold water", "ice cold water",
])
def test_plain_water_is_assumed_in_any_amount(text):
    got = _suggest(text)

    assert got["canMake"] is True
    assert got["ingredients"] == [{
        "ingredient": text, "onHand": False, "matchedOn": None,
        "quantity": "enough", "basis": "assumed", "shortBy": None,
        "reason": "tap_water_assumed", "reasonText": "Tap water is assumed."}]


@pytest.mark.parametrize("text", [
    "1 cup water or stock", "1 cup water or chicken stock",
    "1 cup vegetable stock or water", "water or milk, as needed",
])
def test_a_choice_is_met_by_the_water(text):
    assert _suggest(text)["ingredients"][0]["basis"] == "assumed"


@pytest.mark.parametrize("text, stock, reason, said", [
    ("1 l stock or water", [], "made_with_water",
     "myMeal found no stock, so this would be made with water."),
    ("1 l stock or water", [count("Chicken stock", 2)], "made_with_water",
     "myMeal found no stock, so this would be made with water."),
    ("water or milk, as needed", [], "made_with_water",
     "myMeal found no milk, so this would be made with water."),
    # "found no milk" is not said to somebody who has some
    ("1 l milk or water", [ml("Milk", 200)], "tap_water_assumed",
     "Tap water is assumed."),
])
def test_a_choice_that_only_the_tap_meets_says_so(text, stock, reason, said):
    got = _suggest(text, stock=stock)

    assert got["canMake"] is True
    assert (got["ingredients"][0]["reason"],
            got["ingredients"][0]["reasonText"]) == (reason, said)


def test_the_assistant_is_not_told_that_water_is_missing(
        auth_client, app, monkeypatch):
    auth_client.post("/api/v1/recipes", json={"name": "Rice", "ingredients": [
        {"display": "500 ml water"}, {"display": "200 g rice"},
        {"display": "1 tsp salt"}]})
    monkeypatch.setattr(agent.EdiblClient, "from_settings", classmethod(
        lambda cls: SimpleNamespace(on_hand=lambda: {
            "available": True, "items": [grams("Rice", 500)]})))
    with app.app_context():
        gid = db.session.query(Recipe).one().group_id
        (got,) = agent.execute_tool(gid, "what_can_i_cook", {})["suggestions"]

    assert (got["missing"], got["missingCount"], got["haveCount"],
            got["totalCount"]) == (["1 tsp salt"], 1, 2, 3)


@pytest.mark.parametrize("text", [
    # other waters
    "200 ml coconut water", "tonic water", "soda water", "sparkling water",
    "500 ml mineral water", "water, sparkling", "1 tsp rose water",
    "1 tbsp orange blossom water", "rose or orange blossom water",
    "coconut or tonic water", "sea water", "barley water", "salted water",
    "1 bottle water",
    # kept from cooking
    "1/2 cup pasta cooking water", "1 cup reserved cooking water",
    "pasta water", "1 cup water reserved from the pasta",
    "water from the chickpea can",
    # not water
    "1 can tuna in water", "1 can water chestnuts", "water chestnuts, sliced",
    "water crackers or stock", "watermelon", "ice", "ice cubes",
    "ice and water", "ice, water", "crushed ice water",
    # and something else besides
    "salt and water", "water & 2 eggs", "2 eggs, water", "water, pasta",
    "water with lemon", "water and rice for cooking",
    "water for pasta and eggs", "water 5% salt",
    "1 tbsp cornflour mixed with 2 tbsp water",
    "flour and salt or water", "butter and stock or water",
    "rice and stock or water", "1 cup water, salt or stock",
    "1 cup water or stock, plus 200 g flour", "1 cup water or stock and 2 eggs",
    "water or stock or cream", "water or gizmo", "water, water chestnuts",
    "(2 eggs) 1 cup stock or water", "water for rice & pasta", "water 卵",
])
def test_nothing_else_is(text):
    got = _suggest(text)

    assert got["canMake"] is False
    assert got["ingredients"][0]["basis"] is None


#: Water, and behind it something to buy.
_WATER_FOR_A_FOOD = [
    "500 ml water to boil 200 g pasta", "water to cook 4 eggs",
    "water to cook lentils", "water for boiling, 200 g pasta",
    "boiling water to cover, noodles", "water for cooking, rice",
    "water to cover, potatoes",
]


@pytest.mark.parametrize("text", [
    *_WATER_FOR_A_FOOD, "water to steam vegetables", "water to cook the pasta",
    "water for the pasta, 2 eggs", "water for the pasta sauce",
    "water for two eggs", "water for ½ onion", "water to cover - rice",
    "water for cooking (rice)", "water for boiling for rice",
    "water for the pasta\nrice", "water for gravy", "water to make gravy",
    "water for boiling, 200", "water, for\nrice",
])
def test_water_for_a_food_that_is_to_be_bought_is_not_only_water(text):
    got = _suggest(text, stock=[grams("Rice", 500)])

    assert got["canMake"] is False
    assert got["ingredients"][0]["basis"] is None


@pytest.mark.parametrize("text", [
    "water (for the pasta)", "water for pasta", "water, for the potatoes",
    "water to boil", "water for the pan, as needed", "water to top up",
    "water to loosen the paste", "500 ml boiling water, to cover",
])
def test_water_that_is_for_something_is_still_water(text):
    assert _suggest(text)["canMake"] is True


@pytest.mark.parametrize("beside", [
    {"note": "for cooking, rice"}, {"note": "to boil 200 g pasta"},
    {"note": "for cooking\nrice"}, {"qualifier": "to cook lentils"},
    {"note": "coconut"}, {"note": "reserved from the pasta"},
    {"qualifier": "sparkling"}, {"note": "2 eggs"}])
def test_what_the_row_says_beside_the_line_counts(beside):
    assert _suggest("1 cup water", **beside)["canMake"] is False
    assert _suggest("1 cup water", note="cold")["canMake"] is True


def test_a_row_linked_to_another_water_is_that_water():
    from types import SimpleNamespace

    for name, made in (("Tonic water", False), ("Water", True)):
        food = SimpleNamespace(name=name, aliases="")
        assert _suggest("1 cup water", food=food)["canMake"] is made


def test_the_presence_fields_are_about_the_pantry_as_before():
    """Water nobody stocked is missing from the pantry, as on `main`; only the
    verdict about cooking changed."""
    got = _suggest("500 ml water", "200 g rice", stock=[grams("Rice", 500)])

    assert (got["haveCount"], got["totalCount"], got["missingCount"],
            got["coverage"], got["missing"]) == (1, 2, 1, .5, ["500 ml water"])
    assert (got["canMake"], got["shortCount"], got["unknownCount"]) == (
        True, 0, 0)


def test_what_can_be_made_leads_though_its_water_is_not_on_hand():
    """Coverage alone would put the one that is short first."""
    rice = _Recipe("Rice", ["500 ml water", "200 g rice"])
    omelette = _Recipe("Omelette", ["3 eggs"])

    got = inventory.rank_recipes(
        [omelette, rice], [grams("Rice", 500), count("Eggs", 1)])

    assert [(s["name"], s["canMake"], s["coverage"]) for s in got] == [
        ("Rice", True, .5), ("Omelette", False, 1.0)]


def test_a_lot_of_water_is_still_compared_first():
    (line,) = _suggest("500 ml water", stock=[
        lot("Water", 1, "l", base=(1000, "ml"))])["ingredients"]
    assert (line["onHand"], line["basis"], line["reason"]) == (
        True, "compared", None)

    # ...and one that does not settle it does not take the tap away.
    for other in (lot("Water", 1, "l", base=(100, "ml")),
                  lot("Tonic water", 1, "l", base=(1000, "ml"))):
        (line,) = _suggest("500 ml water", stock=[other])["ingredients"]
        assert (line["onHand"], line["quantity"], line["basis"],
                line["shortBy"]) == (True, "enough", "assumed", None)


def test_the_assumption_stays_out_of_shopping_lists(auth_client):
    recipe = auth_client.post("/api/v1/recipes", json={
        "name": "Rice", "ingredients": [
            {"display": "500 ml water"}, {"display": "200 g rice"}]}).get_json()
    made = auth_client.post("/api/v1/shopping-lists",
                            json={"name": "Shop"}).get_json()
    auth_client.post(f"/api/v1/shopping-lists/{made['id']}/from-recipes",
                     json={"recipeIds": [recipe["id"]]})

    got = auth_client.get(f"/api/v1/shopping-lists/{made['id']}")

    assert "assumed" not in got.get_data(as_text=True)
    assert [i["display"] for i in got.get_json()["items"]] == ["rice"]


# --- shopping lists ---------------------------------------------------------

_WATERS = ["500 ml water", "2 tbsp cold water", "boiling water",
           "1 l water, plus extra", "3 tbsp ice-cold water"]
_KEPT = ["200 ml sparkling water", "100 ml coconut water", "1 tsp rose water",
         "1 tbsp orange blossom water", "200 g ice", "1 l stock or water"]


def _recipe(client, *lines, name="Bread", **more):
    return client.post("/api/v1/recipes", json={
        "name": name, "ingredients": [{"display": t} for t in lines],
        **more}).get_json()


def _new_list(client):
    return client.post(
        "/api/v1/shopping-lists", json={"name": "L"}).get_json()["id"]


def _names(items):
    return sorted(i["display"] for i in items)


def test_a_recipe_puts_every_line_but_tap_water_on_the_list(auth_client):
    recipe = _recipe(auth_client, "200 g flour", *_WATERS, *_KEPT)

    got = auth_client.post(
        f"/api/v1/shopping-lists/{_new_list(auth_client)}/from-recipes",
        json={"recipeIds": [recipe["id"]]}).get_json()

    assert got["added"] == len(got["items"]) == 1 + len(_KEPT)
    assert _names(got["items"]) == [
        "coconut water", "flour", "ice", "orange blossom water", "rose water",
        "sparkling water", "stock or water"]
    # ...and the recipe still shows it.
    shown = auth_client.get(f"/api/v1/recipes/{recipe['id']}").get_json()
    assert all(i["display"].startswith(text) for i, text in zip(
        shown["ingredients"][1:], _WATERS, strict=False))


@pytest.mark.parametrize("row, bought", [
    ({"display": "250 ml water", "food": "Water"}, []),
    ({"food": "Water", "quantity": 250, "unit": "ml"}, []),
    ({"display": "water, for the pan", "freeText": True}, []),
    ({"display": "250 ml water", "note": "coconut"}, ["water, coconut"]),
    ({"display": "250 ml water", "note": "2 eggs"}, ["water, 2 eggs"]),
    ({"display": "250 ml water", "food": "Water", "note": "for cooking, rice"},
     ["water, for cooking, rice"]),
    ({"display": "water, for cooking, rice", "note": "for cooking, rice"},
     ["water, for cooking, rice"]),
    ({"display": "250 ml water", "note": "cold", "qualifier": "sparkling"},
     ["water, sparkling"]),
    ({"food": "Rose water", "quantity": 5, "unit": "ml", "note": "or lemon"},
     ["rose water, or lemon"]),
    ({"food": "Rose water", "quantity": 5, "unit": "ml"}, ["rose water"]),
    ({"display": "sparkling water", "food": "Water"}, ["sparkling water"]),
])
def test_water_however_its_row_was_saved(auth_client, row, bought):
    recipe = auth_client.post("/api/v1/recipes", json={
        "name": "R", "ingredients": [row]}).get_json()

    got = auth_client.post(
        f"/api/v1/shopping-lists/{_new_list(auth_client)}/from-recipes",
        json={"recipeIds": [recipe["id"]]}).get_json()

    assert _names(got["items"]) == bought


_WAYS_TO_SAY_IT = [*({"display": text} for text in _WATER_FOR_A_FOOD),
                   {"display": "water", "note": "for cooking, rice"}]


@pytest.mark.parametrize("row", _WAYS_TO_SAY_IT, ids=str)
def test_water_for_a_food_is_listed_by_every_route(
        auth_client, app, monkeypatch, row):
    recipe = auth_client.post("/api/v1/recipes", json={
        "name": "R", "ingredients": [row]}).get_json()
    today = date.today().isoformat()
    auth_client.post("/api/v1/mealplans", json={
        "date": today, "recipeId": recipe["id"], "meal": "dinner"})

    def listed(route, body):
        made = _new_list(auth_client)
        return auth_client.post(
            f"/api/v1/shopping-lists/{made}/{route}", json=body).get_json()

    # In the words of the recipe: 500 ml of water is not 500 ml of pasta.
    for route, body in (("from-recipes", {"recipeIds": [recipe["id"]]}),
                        ("from-mealplan", {"start": today, "end": today})):
        (item,) = listed(route, body)["items"]
        assert item["display"] == ", ".join(filter(None, (
            row["display"].removeprefix("500 ml "), row.get("note"))))
    (told,) = auth_client.get("/api/v1/plan/ingredients").get_json()["items"]
    assert row.get("note", row["display"]) in told["name"]

    monkeypatch.setattr(agent.EdiblClient, "from_settings", classmethod(
        lambda cls: SimpleNamespace(on_hand=lambda: {
            "available": True, "items": [grams("Rice", 500)]})))
    with app.app_context():
        gid = db.session.get(Recipe, recipe["id"]).group_id
        (got,) = agent.execute_tool(gid, "what_can_i_cook", {})["suggestions"]
    assert got["canMake"] is False


@pytest.mark.parametrize("text", _WATER_FOR_A_FOOD)
def test_nor_is_it_left_out_when_added_by_itself(
        auth_client, app, mcp_api, monkeypatch, text):  # noqa: F811
    recipe = _recipe(auth_client, "1 egg")
    asked = []
    monkeypatch.setattr(agent.EdiblClient, "from_settings", classmethod(
        lambda cls: SimpleNamespace(
            configured=True, add_shopping=lambda name, **k: asked.append(name)
            or {"ok": True, "data": {"id": "1"}})))
    with app.app_context():
        gid = db.session.get(Recipe, recipe["id"]).group_id
        assert "added" in agent.execute_tool(
            gid, "add_to_shopping_list", {"item": text})
        agent.execute_tool(gid, "edibl_add_to_shopping", {"name": text})
    assert asked == [text]
    assert _fn(mcp_server.add_to_shopping_list)(text).startswith("Added")


@pytest.mark.parametrize("text, name, unit", [
    ("1 bottle of water", "water", "bottle"),
    ("2 l of sparkling water", "sparkling water", "l"),
    ("1 bunch of herbs of provence", "herbs of provence", "bunch")])
def test_what_is_bought_is_not_called_of(auth_client, text, name, unit):
    recipe = _recipe(auth_client, text)

    (item,) = auth_client.post(
        f"/api/v1/shopping-lists/{_new_list(auth_client)}/from-recipes",
        json={"recipeIds": [recipe["id"]]}).get_json()["items"]

    assert (item["display"], item["unit"]) == (name, unit)


def test_the_name_edibl_is_told_is_the_water_the_line_means(auth_client):
    recipe = auth_client.post("/api/v1/recipes", json={
        "name": "R", "ingredients": [
            {"display": "sparkling water", "food": "Water"}]}).get_json()
    auth_client.post("/api/v1/mealplans", json={
        "date": date.today().isoformat(), "recipeId": recipe["id"],
        "meal": "dinner"})

    (told,) = auth_client.get("/api/v1/plan/ingredients").get_json()["items"]

    assert told["name"] == "sparkling water"


def test_a_plan_buys_no_tap_water_nor_tells_edibl_to(auth_client):
    stock = _recipe(auth_client, "2 l cold water", "2 carrots", name="Stock")
    soup = auth_client.post("/api/v1/recipes", json={
        "name": "Soup", "ingredients": [
            {"display": "1 onion"}, {"display": "100 ml water"},
            {"display": "Stock", "refRecipeId": stock["id"]}]}).get_json()
    today = date.today().isoformat()
    auth_client.post("/api/v1/mealplans", json={
        "date": today, "recipeId": soup["id"], "meal": "dinner"})

    got = auth_client.post(
        f"/api/v1/shopping-lists/{_new_list(auth_client)}/from-mealplan",
        json={"start": today, "end": today}).get_json()
    told = auth_client.get("/api/v1/plan/ingredients").get_json()["items"]

    assert len(got["items"]) == len(told) == 2
    assert not [i for i in _names(got["items"]) if "water" in i]
    assert not [i for i in told if "water" in i["name"]]


def test_water_added_by_hand_stays(auth_client):
    sl = _new_list(auth_client)
    auth_client.post(f"/api/v1/shopping-lists/{sl}/items",
                     json={"display": "water"})
    auth_client.post(f"/api/v1/shopping-lists/{sl}/bulk-items",
                     json={"lines": ["2 l water"]})
    recipe = _recipe(auth_client, "1 l water")
    got = auth_client.post(f"/api/v1/shopping-lists/{sl}/from-recipes",
                           json={"recipeIds": [recipe["id"]]}).get_json()

    assert _names(got["items"]) == ["water", "water"]


@pytest.mark.parametrize("args, added", [
    ({"item": "500 ml cold water"}, False),
    ({"item": "water", "asked_for_by_name": "false"}, False),
    ({"item": "water", "asked_for_by_name": True}, True),
    ({"item": "sparkling water"}, True), ({"item": "ice"}, True),
])
def test_the_assistant_adds_water_only_for_somebody_who_asked(
        auth_client, app, args, added):
    recipe = _recipe(auth_client, "1 egg")
    with app.app_context():
        gid = db.session.get(Recipe, recipe["id"]).group_id
        got = agent.execute_tool(gid, "add_to_shopping_list", args)

        assert ("added" in got, got.get("leftOut")) == (
            added, None if added else "tap water")
        assert db.session.query(ShoppingListItem).count() == added


@pytest.mark.parametrize("args, added", [
    ({"name": "cold water"}, False),
    ({"name": "water", "asked_for_by_name": True}, True),
    ({"name": "rose water"}, True),
])
def test_nor_to_the_list_in_edibl(app, monkeypatch, args, added):
    asked = []
    monkeypatch.setattr(agent.EdiblClient, "from_settings", classmethod(
        lambda cls: SimpleNamespace(
            configured=True, add_shopping=lambda name, **k: asked.append(name)
            or {"ok": True, "data": {"id": "1"}})))
    with app.app_context():
        got = agent.execute_tool("g", "edibl_add_to_shopping", args)

    assert ("addedToShopping" in got) is added
    assert asked == ([args["name"]] if added else [])


@pytest.mark.parametrize("args, added", [
    (("1 cup boiling water",), []),
    (("water", True), ["water"]),
    (("tonic water",), ["tonic water"]),
])
def test_nor_over_mcp(mcp_api, args, added):  # noqa: F811
    said = _fn(mcp_server.add_to_shopping_list)(*args)

    assert _fn(mcp_server.get_shopping_list)()["items"] == added
    assert said.startswith("Added" if added else "Left out")


@pytest.mark.parametrize("row", [
    {"display": "1 cup vegan coconut water"},
    {"display": "1 cup coconut water", "note": "vegan"},
    {"display": "1 cup coconut water", "qualifier": "vegan"},
    {"display": "2 cups water, for cooking, vegan pasta"},
    {"display": "500 ml water to boil 200 g vegan pasta"},
    {"display": "water for boiling", "note": "vegan pasta"},
])
def test_a_water_that_is_bought_keeps_who_may_have_it(app, row):
    from types import SimpleNamespace

    from app.services import plan_ingredients, shopping
    for food in ("water", None):
        ing = SimpleNamespace(**{
            "note": "", "qualifier": "", "quantity": 1, "unit": None,
            "free_text": False, "ref_recipe": None, "ref_recipe_id": None,
            "food_id": food, "food": food and SimpleNamespace(
                name=food, aliases="", aisle=""), **row})
        listed = shopping.build_from_recipes(
            [SimpleNamespace(id="r", ingredients=[ing])])

        assert "vegan" in listed[0]["display"] and listed[0]["foodId"] is None
        assert "vegan" in plan_ingredients._ingredient_name(ing)


_PASTA = "water to cook pasta"


@pytest.mark.parametrize("row, food, word, listed", [
    ({"display": _PASTA, "note": "gluten-free"}, None, "gluten-free",
     "water to cook pasta, gluten-free"),
    ({"display": "500 ml water to boil 200 g pasta", "note": "gluten-free"},
     None, "gluten-free", "water to boil 200 g pasta, gluten-free"),
    ({"display": "water to thin 50 g butter", "note": "vegan"}, None, "vegan",
     "water to thin 50 g butter, vegan"),
    ({"display": _PASTA, "qualifier": "gluten-free"}, "pasta", "gluten-free",
     "water to cook pasta, gluten-free"),
    # (A food's name is saved without its hyphen.)
    ({"display": _PASTA}, "gluten-free pasta", "gluten free",
     "water to cook pasta, gluten free pasta"),
    # ...and what else the same words were lost from
    ({"display": "2 cups water, for cooking, vegan pasta"}, "pasta", "vegan",
     "water, for cooking, vegan pasta"),
    ({"display": "water"}, "gluten-free pasta", "gluten free",
     "water, gluten free pasta"),
    ({"display": "1 cup butter"}, "vegan butter", "vegan", "vegan butter"),
    ({"display": "2 cups milk"}, "oat milk", "oat", "milk (oat milk)"),
    ({"display": "water, sugar"}, None, "sugar", "water, sugar"),
    ({"display": "1 cup water, vegan butter"}, None, "vegan",
     "water, vegan butter"),
])
def test_the_list_the_plan_and_the_pantry_all_say_who_may_have_it(
        auth_client, app, row, food, word, listed):
    recipe = auth_client.post("/api/v1/recipes", json={
        "name": "R", "ingredients": [
            {**row, **({"food": food} if food else {})}]}).get_json()
    today = date.today().isoformat()
    auth_client.post("/api/v1/mealplans", json={
        "date": today, "recipeId": recipe["id"], "meal": "dinner"})

    (item,) = auth_client.post(
        f"/api/v1/shopping-lists/{_new_list(auth_client)}/from-recipes",
        json={"recipeIds": [recipe["id"]]}).get_json()["items"]
    (told,) = auth_client.get("/api/v1/plan/ingredients").get_json()["items"]
    with app.app_context():
        (got,) = inventory.rank_recipes(
            [db.session.get(Recipe, recipe["id"])], [])

    assert item["display"] == listed
    assert word in told["name"]
    assert word in got["missing"][0] and word in got["ingredients"][0]["ingredient"]


def test_a_food_the_line_already_names_is_not_said_again():
    for line, food in (("3 eggs", "egg"), ("1 cup plain flour", "plain flour"),
                       ("1 cup vegan butter", "vegan butter"),
                       ("1 tsp bicarb", "baking soda"), (_PASTA, "pasta")):
        (got,) = _suggest(line, food=SimpleNamespace(
            name=food, aliases=""))["ingredients"]
        assert got["ingredient"] == line


def test_a_row_and_its_food_still_fit_on_a_list():
    row = SimpleNamespace(display="water to cook " + "very " * 45 + "nice pasta",
                          note="", qualifier="",
                          food=SimpleNamespace(name="gluten-free pasta", aliases=""))
    got = safety_words.line_in_full(row)
    assert len(got) <= 255 and "gluten-free" in got
