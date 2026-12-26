"""How often "what can I cook" says yes — and that it never does when it must not.

Twelve whole recipes against a kitchen that holds everything for all of them
(``fixtures/pantry_recipes.py``). One line nobody can read withholds
``canMake`` from its recipe, so the per-line figures elsewhere say little about
whether the feature is of any use; this is the number that does. It is pinned
in both directions: a rule that is safe and useless would lower it, and the
second half of this file is what stops it being raised by guessing.
"""
import httpx
import pytest
from fixtures.pantry_recipes import BRANDED, PANTRY, RECIPES

from app.extensions import db
from app.models import Recipe
from app.services import food_reference, inventory
from app.services.edibl import EdiblClient

_BASE = {"g", "ml", "count"}


def _stock(cut=None, *, keyed=False, branded=False):
    """The kitchen as ``EdiblClient.get_stock`` returns it. ``cut`` replaces
    the amount of some lots; ``keyed`` gives each the FoodCore food its plain
    name means, as a person choosing one in Edibl would."""
    items = []
    for name, (amount, unit) in PANTRY.items():
        amount = (cut or {}).get(name, amount)
        item = {"name": BRANDED.get(name, name) if branded else name,
                "quantity": amount, "unit": unit, "expiresAt": None,
                "quantityKind": "exact"}
        if unit in _BASE:
            item["baseQuantity"] = {"value": amount, "unit": unit}
        identity = food_reference.food_identity(name) if keyed else None
        if identity:
            item["foodIdentity"] = {"foodKey": identity[0],
                                    "datasetVersion": identity[1]}
        items.append(item)
    return items


@pytest.fixture()
def saved(auth_client, app):
    """The twelve, saved through the API as a client that sends lines does."""
    for name, lines in RECIPES.items():
        made = auth_client.post("/api/v1/recipes", json={
            "name": name, "ingredients": [{"display": t} for t, _, _ in lines]})
        assert made.status_code == 201
    with app.app_context():
        yield db.session.query(Recipe).all()


def _makeable(recipes, stock):
    return {s["name"] for s in inventory.rank_recipes(recipes, stock)
            if s["canMake"]}


def _blocking(recipes, stock):
    return {s["name"]: [(i["ingredient"], i["onHand"], i["quantity"])
                        for i in s["ingredients"] if i["quantity"] != "enough"]
            for s in inventory.rank_recipes(recipes, stock) if not s["canMake"]}


@pytest.mark.parametrize("kitchen, count", [
    ({}, 8),
    ({"keyed": True}, 8),
    # A label's brand cannot be told from its variety ("Lurpak" butter, "vegan"
    # butter), so a lot named by one is matched and not measured — until it is
    # given its food in Edibl.
    ({"branded": True}, 0),
    ({"branded": True, "keyed": True}, 6),
])
def test_how_many_of_twelve_recipes_a_full_kitchen_can_make(
        saved, kitchen, count):
    stock = _stock(**kitchen)

    assert len(_makeable(saved, stock)) == count, _blocking(saved, stock)


@pytest.mark.parametrize("kitchen", [
    {}, {"keyed": True}, {"branded": True, "keyed": True}])
def test_cutting_any_one_ingredient_stops_its_recipe(saved, kitchen):
    """Every line of every recipe in turn: the same full kitchen with that
    line's lot cut below what the line needs."""
    wrong, tried = [], 0
    for name, lines in RECIPES.items():
        for text, lots, cut in lines:
            for lot in (lots if isinstance(lots, tuple) else (lots,)):
                tried += 1
                if name in _makeable(saved, _stock({lot: cut}, **kitchen)):
                    wrong.append((name, text, lot))

    assert tried == 101
    assert wrong == []


def test_what_holds_back_the_recipes_a_full_kitchen_cannot_make(saved):
    """Every line that is not `enough`, so that it is seen when one moves."""
    assert _blocking(saved, _stock()) == {
        # how much is a thumb?
        "Chicken curry": [("thumb-sized piece ginger, grated", True, "unknown")],
        # Edibl does not know what a can of beans weighs
        "Chilli con carne": [
            ("1 (400g) can kidney beans, drained and rinsed", True, "unknown")],
        # 250 g of cooked rice is not 250 g of rice
        "Egg fried rice": [
            ("250g basmati rice, cooked and cooled", True, "unknown")],
        "Chicken and mushroom stew": [
            ("8 chicken thighs (about 1kg)", True, "unknown"),
            ("4 rashers bacon, chopped", True, "unknown"),
            ("1 bay leaf", False, "short"),
            ("small bunch parsley, chopped", True, "unknown")],
    }


def test_the_same_answer_through_the_endpoint(auth_client, saved, monkeypatch):
    """What the matcher says of the saved rows is what a client is told."""
    rows = [{"product": {"name": i["name"]}, "quantity": i["quantity"],
             "unit": i["unit"], "expiryDate": None,
             "baseQuantity": i.get("baseQuantity"),
             "quantityKind": i["quantityKind"]} for i in _stock()]
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(
        200, json={"items": rows}, request=httpx.Request("GET", "http://e")))
    monkeypatch.setattr(EdiblClient, "from_settings", classmethod(
        lambda cls, settings=None: cls("http://edibl:8080", "t")))

    got = auth_client.post("/api/v1/ai/suggest", json={}).get_json()

    assert got["ediblAvailable"] is True and len(got["suggestions"]) == 12
    assert {s["name"] for s in got["suggestions"] if s["canMake"]} \
        == _makeable(saved, _stock())
