"""Plain tap water is there, in any amount. No other water is, and no other
food that shares its line."""
from types import SimpleNamespace

import pytest
from test_pantry_match import _Recipe, count, grams, lot, ml

from app.extensions import db
from app.models import Recipe
from app.services import inventory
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
    "water crackers or stock", "watermelon", "ice", "ice cubes", "ice water",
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


@pytest.mark.parametrize("beside", [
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
    """A recipe's lines go on the list as they always have, water with them."""
    recipe = auth_client.post("/api/v1/recipes", json={
        "name": "Rice", "ingredients": [
            {"display": "500 ml water"}, {"display": "200 g rice"}]}).get_json()
    made = auth_client.post("/api/v1/shopping-lists",
                            json={"name": "Shop"}).get_json()
    auth_client.post(f"/api/v1/shopping-lists/{made['id']}/from-recipes",
                     json={"recipeIds": [recipe["id"]]})

    got = auth_client.get(f"/api/v1/shopping-lists/{made['id']}")

    assert "assumed" not in got.get_data(as_text=True)
    assert len(got.get_json()["items"]) == 2
