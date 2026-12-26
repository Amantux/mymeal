"""How often "what can I cook" says yes — and that it never does when it must not.

Whole recipes against a kitchen that holds everything for all of them: the
twelve the rules were written beside (``fixtures/pantry_recipes.py``) and
twenty-four that were written down before the next round's rules were
(``fixtures/pantry_recipes_24.py``), and twelve in which fresh or dried matters
(``fixtures/pantry_recipes_fresh.py``), written before that did; kept apart. One line nobody can read
withholds ``canMake`` from its recipe, so the per-line figures elsewhere say
little about whether the feature is of any use; this is the number that does. It is pinned
in both directions: a rule that is safe and useless would lower it, and the
second half of this file is what stops it being raised by guessing.
"""
import httpx
import pytest
from fixtures import (pantry_recipes, pantry_recipes_24, pantry_recipes_fresh,
                      pantry_recipes_measures)
from test_pantry_match import _Recipe

from app.extensions import db
from app.models import Recipe
from app.services import food_reference, inventory
from app.services.edibl import EdiblClient

_BASE = {"g", "ml", "count"}


#: plain name -> (amount, unit, brand, label)
_TWELVE = {
    name: (amount, unit, *(
        ("", None) if name not in pantry_recipes.BRANDED else
        (pantry_recipes.BRANDED[name].lower().replace(name.lower(), "")
         .replace("organic", "").strip(), pantry_recipes.BRANDED[name])))
    for name, (amount, unit) in pantry_recipes.PANTRY.items()}
SETS = {"12": (pantry_recipes.RECIPES, _TWELVE),
        "24": (pantry_recipes_24.RECIPES, pantry_recipes_24.KITCHEN),
        "fresh": (pantry_recipes_fresh.RECIPES, pantry_recipes_fresh.KITCHEN),
        "measures": (pantry_recipes_measures.RECIPES,
                     pantry_recipes_measures.KITCHEN)}


def _stock(which="12", cut=None, *, keyed=False, branded=False, brands=True):
    """The kitchen as ``EdiblClient.get_stock`` returns it. ``cut`` replaces
    the amount of some lots; ``keyed`` gives each the FoodCore food its plain
    name means, as a person choosing one in Edibl would; ``branded`` names each
    by its label, with the product's brand filled in unless ``brands`` is
    False."""
    items = []
    for name, (amount, unit, brand, label) in SETS[which][1].items():
        amount = (cut or {}).get(name, amount)
        item = {"name": (label or name) if branded else name,
                "quantity": amount, "unit": unit, "expiresAt": None,
                "quantityKind": "exact"}
        if branded and brands and brand:
            item["brand"] = brand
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
    """set -> its recipes, saved as a client that sends lines saves them."""
    ids = {}
    for which, (recipes, _) in SETS.items():
        for name, lines in recipes.items():
            made = auth_client.post("/api/v1/recipes", json={
                "name": name,
                "ingredients": [{"display": t} for t, _, _ in lines]})
            assert made.status_code == 201
            ids[made.get_json()["id"]] = which
    with app.app_context():
        rows = db.session.query(Recipe).all()
        yield {which: [r for r in rows if ids[r.id] == which]
               for which in SETS}


def _makeable(recipes, stock):
    return {s["name"] for s in inventory.rank_recipes(recipes, stock)
            if s["canMake"]}


def _blocking(recipes, stock):
    return {s["name"]: [(i["ingredient"], i["onHand"], i["quantity"])
                        for i in s["ingredients"] if i["quantity"] != "enough"]
            for s in inventory.rank_recipes(recipes, stock) if not s["canMake"]}


_SUGARS = ("Granulated sugar", "Caster sugar")
PLAIN, KEYED = {}, {"keyed": True}
BRANDED = {"branded": True}
BRANDED_KEYED = {"branded": True, "keyed": True}
UNFILLED = {"branded": True, "brands": False}


@pytest.mark.parametrize("which, kitchen, count", [
    ("12", PLAIN, 8), ("12", KEYED, 8),
    ("12", BRANDED, 8), ("12", BRANDED_KEYED, 8),
    ("12", UNFILLED, 0),
    ("24", PLAIN, 12), ("24", KEYED, 12),
    ("24", BRANDED, 7), ("24", BRANDED_KEYED, 12),
    ("24", UNFILLED, 0),
    ("fresh", PLAIN, 12), ("fresh", KEYED, 12),
    ("fresh", BRANDED, 12), ("fresh", BRANDED_KEYED, 12),
    ("measures", PLAIN, 10), ("measures", KEYED, 10),
    ("measures", BRANDED, 10), ("measures", BRANDED_KEYED, 10),
])
def test_how_many_recipes_a_full_kitchen_can_make(saved, which, kitchen, count):
    stock = _stock(which, **kitchen)

    assert len(_makeable(saved[which], stock)) == count, _blocking(
        saved[which], stock)


@pytest.mark.parametrize("which, cuts", [
    ("12", 101), ("24", 186), ("fresh", 58), ("measures", 75)])
@pytest.mark.parametrize("kitchen", [PLAIN, KEYED, BRANDED, BRANDED_KEYED])
def test_cutting_any_one_ingredient_stops_its_recipe(
        saved, which, cuts, kitchen):
    """Every line of every recipe in turn: the same full kitchen with that
    line's lot cut below what the line needs — and the other white sugar gone,
    because "2 tsp sugar" is met by either."""
    wrong, tried = [], 0
    for recipe in saved[which]:
        for text, lots, cut in SETS[which][0][recipe.name]:
            for lot in (lots if isinstance(lots, tuple) else (lots,)):
                if lot is None:
                    continue    # nobody stocks water
                tried += 1
                less = {**dict.fromkeys(_SUGARS if lot in _SUGARS else (), 0),
                        lot: cut}
                if _makeable([recipe], _stock(which, less, **kitchen)):
                    wrong.append((recipe.name, text, lot))

    assert tried == cuts
    assert wrong == []


@pytest.mark.parametrize("keyed", [False, True])
def test_the_other_form_never_makes_a_recipe(saved, keyed):
    """One lot in the other form, or in a jar that does not say which it is."""
    wrong = []
    for name, lot, instead in pantry_recipes_fresh.OTHER_FORM:
        (recipe,) = [r for r in saved["fresh"] if r.name == name]
        stock = [i for i in _stock("fresh", keyed=keyed)
                 if i["name"] not in (lot, instead)]
        amount, unit, *_ = pantry_recipes_fresh.KITCHEN[lot]
        other = {"name": instead, "quantity": amount, "unit": unit,
                 "expiresAt": None, "quantityKind": "exact",
                 "baseQuantity": {"value": amount, "unit": unit}}
        identity = food_reference.food_identity(instead) if keyed else None
        if identity:
            other["foodIdentity"] = {"foodKey": identity[0],
                                     "datasetVersion": identity[1]}
        if _makeable([recipe], [*stock, other]):
            wrong.append((name, instead))

    # But for these, decided since: the plain name of a herb is its jar.
    assert wrong == [("Beef lasagne", "Oregano"), ("Beef and carrot stew", "Thyme")]


@pytest.mark.parametrize("kitchen", [PLAIN, KEYED])
@pytest.mark.parametrize(
    "name, line, instead, lot, amount", pantry_recipes_measures.NOT_ENOUGH)
def test_a_line_that_says_something_else_is_not_met(
        kitchen, name, line, instead, lot, amount):
    """The line on its own, so that no other line of the recipe can be what
    stops it."""
    assert line in [t for t, _, _ in pantry_recipes_measures.RECIPES[name]]
    recipe = _Recipe(name, []).add(instead)

    assert not _makeable([recipe], _stock("measures", {lot: amount}, **kitchen))


def test_what_holds_back_the_recipes_a_full_kitchen_cannot_make(saved):
    """Every line that is not `enough`, so that it is seen when one moves."""
    assert _blocking(saved["12"], _stock()) == {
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
            ("4 rashers bacon, chopped", True, "unknown")],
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

    got = auth_client.post("/api/v1/ai/suggest", json={"limit": 100}).get_json()

    assert got["ediblAvailable"] is True and len(got["suggestions"]) == 60
    assert {s["name"] for s in got["suggestions"] if s["canMake"]} \
        == _makeable([r for rows in saved.values() for r in rows], _stock())
