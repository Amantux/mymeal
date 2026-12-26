"""A recipe edited by a client that only knows its lines (#137): what stood
beside a line is kept, or the answer says that it went, and nothing is guessed.
"""
import httpx
import mcp_server
import pytest

from app.services import ingredient_rows
from test_editor_round_trip import editor
from test_mcp_recipe_tools import _fn

_API = "/api/v1/recipes"
RICE = {"display": "1 cup rice", "quantity": 1, "unit": "cup", "food": "rice"}
PEANUTS = {**RICE, "note": "with peanuts"}
BUTTER = {"display": "1 cup butter", "food": "butter", "qualifier": "vegan"}
OAT = {"display": "2 cups milk", "food": "oat milk"}
SALT = {"display": "1 tsp salt", "food": "salt"}
PLAIN = {"display": "2 cups rice", "food": "rice"}


def line(text, **more):
    return {"display": text, **more}


@pytest.fixture()
def book(auth_client):
    return Book(auth_client)


class Book:
    def __init__(self, client):
        self.client = client

    def new(self, *rows, name="Dish"):
        made = self.client.post(_API, json={"name": name, "ingredients": list(rows)})
        assert made.status_code == 201
        return made.get_json()

    def rows(self, rid):
        return self.client.get(f"{_API}/{rid}").get_json()["ingredients"]

    def put(self, recipe, *rows, status=200):
        got = self.client.put(f"{_API}/{recipe['id']}", json={"ingredients": list(rows)})
        assert got.status_code == status, got.get_json()
        return got.get_json()

    def panel(self, rid):
        found = self.client.get(f"{_API}/{rid}/safety").get_json()["allergens"]
        return {a["key"]: a["state"] for a in found
                if a["state"] != "no_known_ingredient_identified"}


def held(row):
    """What a stored row says, whatever ids it has now."""
    return (row["stored"]["display"], row["stored"]["quantity"], (row["unit"] or {}).get("name"),
            (row["food"] or {}).get("name"), row["qualifier"], row["note"],
            row["section"], row["freeText"], (row["refRecipe"] or {}).get("name"))


def beside(row):
    return ((row["food"] or {}).get("name"), row["qualifier"], row["note"],
            (row["refRecipe"] or {}).get("name"))


# --- the same lines sent back ------------------------------------------------

def test_lines_sent_back_unchanged_change_nothing(book):
    sauce = book.new(line("100 g peanuts"), name="Peanut sauce")
    recipe = book.new(
        PEANUTS, BUTTER, OAT, {**SALT, "section": "Top"},
        line("a good knob of butter, for finishing", freeText=True),
        line("1 batch sauce", quantity=1, unit="batch", refRecipeId=sauce["id"]))
    before, panel = book.rows(recipe["id"]), book.panel(recipe["id"])
    assert panel["peanuts"] == "contains"

    got = book.put(recipe, *(line(r["stored"]["display"]) for r in before))
    after = book.rows(recipe["id"])
    assert [held(r) for r in after] == [held(r) for r in before]
    assert book.panel(recipe["id"]) == panel
    assert got["ingredientChanges"] == {"removed": [], "kept": [
        "note 'with peanuts' on '1 cup rice'", "variety 'vegan' on '1 cup butter'",
        "food 'oat milk' on '2 cups milk'",
        "link to the recipe 'Peanut sauce' on '1 batch sauce'"]}


# --- one line edited ---------------------------------------------------------

@pytest.mark.parametrize("old, new, expected", [
    (PEANUTS, "3 cups rice", ("rice", "", "with peanuts", None)),
    (PEANUTS, "1 cup basmati rice", ("rice", "", "with peanuts", None)),
    (PEANUTS, "1 cup rice with almonds", (None, "", "with peanuts", None)),
    (OAT, "250 ml whole milk", ("oat milk", "", "", None)),
    (OAT, "3 cups oat milk", ("oat milk", "", "", None)),
    (OAT, "3 cups soy milk", (None, "", "", None)),
    (OAT, "100 g milk chocolate", (None, "", "", None)),
    (OAT, "3 cups skimmed milk", ("oat milk", "", "", None)),
    (BUTTER, "2 cups butter, softened", ("butter", "vegan", "", None)),
    (BUTTER, "1 cup buttr", (None, "vegan", "", None)),
    ({**BUTTER, "note": "from the farm shop"}, "2 tbsp olive oil",
     (None, "", "from the farm shop", None)),
    (BUTTER, "2 tbsp peanut butter", (None, "", "", None)),
    # What the line itself said, the new line says or does not.
    (line("1 onion, chopped", food="onion", note="chopped"), "2 onions, diced",
     ("onion", "", "", None)),
    (line("1 onion, chopped", food="onion", note="chopped"), "2 onions, chopped",
     ("onion", "", "chopped", None)),
    (line("1 tsp Vietnamese cinnamon", food="cinnamon", qualifier="Vietnamese"),
     "2 tsp cinnamon", ("cinnamon", "", "", None)),
    (line("1 tsp Vietnamese cinnamon", food="cinnamon", qualifier="Vietnamese"),
     "2 tsp Vietnamese cinnamon", ("cinnamon", "Vietnamese", "", None)),
    # Prose is a line somebody declared; another line is not.
    (line("a knob of butter", freeText=True), "50 g butter", (None, "", "", None)),
])
def test_an_edited_line_keeps_what_stood_beside_it(book, old, new, expected):
    recipe = book.new(SALT, old, line("2 eggs"))
    book.put(recipe, line("1 tsp salt"), line(new), line("2 eggs"))
    salt, row, eggs = book.rows(recipe["id"])
    assert beside(row) == expected
    assert (row["stored"]["display"], row["freeText"]) == (new, False)
    assert beside(salt)[0] == "salt" and eggs["stored"]["display"] == "2 eggs"


def test_the_answer_says_what_went_with_another_food(book):
    recipe = book.new({**BUTTER, "note": "from the farm shop"})
    got = book.put(recipe, line("2 tbsp olive oil"))
    assert got["ingredientChanges"] == {
        "kept": ["note 'from the farm shop' on '2 tbsp olive oil'"],
        "removed": ["variety 'vegan' of '1 cup butter', because the line names "
                    "another food now"]}


def test_a_food_of_the_household_is_another_food_too(book):
    book.new(line("1 cup frobnitz", food="frobnitz"), name="Other")
    for named, food in ("frobnitz", None), ("zibbel", "oat milk"):
        recipe = book.new(OAT)
        book.put(recipe, line(f"2 cups {named}"))
        assert beside(book.rows(recipe["id"])[0])[0] == food


def test_the_foods_of_another_household_say_nothing(app, book):
    from app.api.recipes import is_household_food
    from app.models import Food

    book.new(line("1 cup frobnitz", food="frobnitz"))
    with app.app_context():
        food = Food.query.filter_by(name="frobnitz").one()
        assert is_household_food(food.group_id)("Frobnitz")
        assert not is_household_food("somebody-else")("Frobnitz")


@pytest.mark.parametrize("text, amount", [
    ("3 batches sauce", (3, "batch")), ("3 batch sauce", (3, "batch")),
    ("sauce", (2, "batch")), ("4 portions of sauce", (4, "portion")),
    ("5 sauce", (5, None))])
def test_the_amount_of_a_linked_recipe_follows_its_line(book, text, amount):
    sauce = book.new(line("100 g peanuts"), name="Peanut sauce")
    recipe = book.new(line("2 batches sauce", quantity=2, unit="batch",
                           refRecipeId=sauce["id"]))
    book.put(recipe, line(text))
    (row,) = book.rows(recipe["id"])
    assert beside(row)[3] == "Peanut sauce"
    assert (row["stored"]["quantity"], (row["unit"] or {}).get("name")) == amount
    assert book.panel(recipe["id"])["peanuts"] == "contains"


def test_the_amount_that_was_stored_stays_unless_one_is_sent(book):
    recipe = book.new(line("a couple of eggs", quantity=2, food="egg"), RICE)
    book.put(recipe, line("a couple of eggs"), line("1 cup rice", quantity=3))
    assert [r["stored"]["quantity"] for r in book.rows(recipe["id"])] == [2, 3]


def test_a_line_too_long_to_store_is_still_the_same_line(book):
    text = "a couple of eggs, " + "beaten " * 200
    recipe = book.new(line(text, quantity=2, food="egg"))
    book.put(recipe, line(text))
    assert book.rows(recipe["id"])[0]["stored"]["quantity"] == 2


# --- which old row -----------------------------------------------------------

@pytest.mark.parametrize("old, new, notes", [
    # Moved, and a line put in or left out.
    ([PEANUTS, SALT], ["1 tsp salt", "1 cup rice"], ["", "with peanuts"]),
    ([PEANUTS, SALT], ["2 eggs", "1 cup rice", "1 tsp salt"], ["", "with peanuts", ""]),
    ([SALT, PEANUTS], ["2 cups rice", "1 tsp salt"], ["with peanuts", ""]),
    # The same text wins over the place.
    ([PEANUTS, PLAIN], ["2 cups rice", "1 cup rice"], ["", "with peanuts"]),
    ([PEANUTS, PLAIN], ["2 cups rice"], [""]),
    ([PEANUTS, PLAIN, {**PEANUTS, "display": "3 cups rice"}], ["2 cups rice", "9 cups rice"],
     ["", "with peanuts"]),
    ([PEANUTS, {**PEANUTS, "display": "2 cups rice"}], ["2 cups rice", "4 cups rice"],
     ["with peanuts", "with peanuts"]),
    ([PEANUTS, PLAIN], ["1 cup rice", "5 cups rice"], ["with peanuts", ""]),
    # Similar text, and each in its place.
    ([PEANUTS, PLAIN], ["3 cups rice", "4 cups rice"], ["with peanuts", ""]),
    ([PEANUTS], ["3 cups rice", "4 cups rice"], ["with peanuts", ""]),
    ([SALT, PEANUTS], ["3 cups rice", "4 cups rice", "1 tsp salt"], ["", "with peanuts", ""]),
    # Elsewhere, and about something else: one went and one is new.
    ([PEANUTS, SALT], ["1 tsp salt", "2 eggs"], ["", ""]),
    ([{"display": "1 tsp salt and pepper", "note": "with peanuts"}, SALT],
     ["1 tsp salt", "1 tsp pepper"], ["", ""]),
    ([{"display": "1 batch of sauce", "note": "with peanuts"}, SALT],
     ["1 tsp salt", "2 portions of sauce"], ["", "with peanuts"]),
    ([{"display": "fresh", "note": "with peanuts"}, SALT], ["1 tsp salt", "large"], ["", ""]),
    # The same text twice: in their order.
    ([RICE, PEANUTS], ["1 cup rice", "1 cup rice"], ["", "with peanuts"]),
    ([PEANUTS, PEANUTS], ["1 cup rice"], ["with peanuts"]),
    ([SALT, PEANUTS], ["1 cup rice", "1 cup rice"], ["", "with peanuts"]),
    ([PEANUTS, PEANUTS], ["5 cups rice"], ["with peanuts"]),
    # Nothing beside any of them: nothing to get wrong.
    ([RICE, PLAIN], ["5 cups rice"], [""]),
    ([RICE], ["1 tsp salt", "3 cups rice", "4 cups rice"], ["", "", ""]),
    ([SALT, RICE], ["2 eggs", "1 lemon", "3 limes"], ["", "", ""]),
])
def test_which_old_row_a_line_stands_for(book, old, new, notes):
    recipe = book.new(*old)
    book.put(recipe, *map(line, new))
    assert [(r["stored"]["display"], r["note"]) for r in book.rows(recipe["id"])] == list(
        zip(new, notes))


@pytest.mark.parametrize("old, new", [
    ([PEANUTS, PLAIN], ["5 cups rice"]),
    ([PEANUTS, PLAIN], ["2 cups rice", "4 cups rice"]),        # doubled?
    ([PEANUTS, RICE], ["1 cup rice"]),
    ([PEANUTS, RICE], ["1 cup rice"] * 3),
    ([PEANUTS, PLAIN, SALT], ["5 cups rice", "1 tsp salt", "6 cups rice"]),
    ([SALT, PEANUTS], ["2 cups rice", "1 tsp salt", "1 lemon", "3 cups rice"]),
    ([BUTTER, PEANUTS], ["2 eggs", "1 lemon"]),
    ([PEANUTS, PLAIN, SALT], ["3 cups rice", "4 cups rice"]),
    ([PEANUTS], ["2 eggs", "1 lemon"]),
])
def test_when_two_could_be_meant_nothing_is_saved(book, old, new):
    recipe = book.new(*old)
    before = book.rows(recipe["id"])
    said = book.put(recipe, *map(line, new), status=422)["error"]
    assert said.startswith("Nothing was saved") and "'1 cup rice' (note 'with peanuts')" in said
    assert any(f"'{text}'" in said for text in new)
    assert book.rows(recipe["id"]) == before                   # not one id moved
    versions = book.client.get(f"{_API}/{recipe['id']}/versions").get_json()
    assert versions["items"] == []


def test_an_id_settles_it(book):
    recipe = book.new(PEANUTS, PLAIN)
    first, second = (r["id"] for r in book.rows(recipe["id"]))
    book.put(recipe, line("5 cups rice", id=second), line("6 cups rice", id=first))
    rows = book.rows(recipe["id"])
    assert [r["note"] for r in rows] == ["", "with peanuts"]
    # One old row is never used twice, and an id alone keeps its line.
    first, second = (r["id"] for r in rows)
    got = book.put(recipe, {"id": second}, line("7 cups rice", id=second))
    assert [r["note"] for r in got["ingredients"]] == ["with peanuts", ""]
    assert got["ingredients"][0]["display"] == "6 cups rice"
    assert beside(got["ingredients"][0])[0] == "rice"


def test_an_id_of_another_recipe_brings_nothing(book):
    other = book.new({"display": "1 cup oats", "note": "with peanuts"}, name="Other")
    recipe = book.new(SALT)
    book.put(recipe, line("2 eggs", id=book.rows(other["id"])[0]["id"]))
    assert beside(book.rows(recipe["id"])[0]) == (None, "", "", None)


# --- removing ----------------------------------------------------------------

def test_an_explicit_empty_field_removes_it(book):
    sauce = book.new(line("100 g peanuts"), name="Peanut sauce")
    linked = line("1 batch sauce", quantity=1, unit="batch", refRecipeId=sauce["id"])
    recipe = book.new(PEANUTS, OAT, BUTTER, linked, {**PEANUTS, "display": "1 cup oats"})
    got = book.put(recipe, line("1 cup rice", note=""), line("2 cups milk", food=""),
                   line("1 cup butter", qualifier=""), line("1 batch sauce", refRecipeId=""),
                   line("1 cup oats", note=None))
    assert [beside(r) for r in book.rows(recipe["id"])] == [
        ("rice", "", "", None), (None, "", "", None), ("butter", "", "", None),
        (None, "", "", None), ("rice", "", "", None)]
    assert got["ingredientChanges"] == {
        "kept": ["food 'rice' on '1 cup oats'"], "removed": []}


def test_a_line_left_out_is_removed_and_named_with_what_it_held(book):
    recipe = book.new(PEANUTS, SALT)
    got = book.put(recipe, line("1 tsp salt"))
    assert len(got["ingredients"]) == 1
    assert got["ingredientChanges"]["removed"] == [
        "the line '1 cup rice' (note 'with peanuts')"]
    assert "peanuts" not in book.panel(recipe["id"])


def test_a_food_that_is_sent_brings_its_own_variety(book):
    recipe = book.new(BUTTER, OAT)
    book.put(recipe, line("1 cup butter", food="lard"), line("2 cups milk", food="oat milk"))
    assert [beside(r)[:2] for r in book.rows(recipe["id"])] == [("lard", ""), ("oat milk", "")]


def test_a_food_that_is_the_same_keeps_the_variety(book):
    recipe = book.new(BUTTER, BUTTER, BUTTER, line("1 cup lard", food="lard"))
    butter, lard = (book.rows(recipe["id"])[n]["food"]["id"] for n in (0, 3))
    book.put(recipe, line("1 cup butter", food="butter"), line("1 cup butter", foodId=butter),
             line("1 cup butter", foodId=lard), line("1 cup lard", foodId=None))
    assert [beside(r)[:2] for r in book.rows(recipe["id"])] == [
        ("butter", "vegan"), ("butter", "vegan"), ("lard", ""), (None, "")]


# --- the history -------------------------------------------------------------

def test_the_state_before_is_in_the_history(book):
    recipe = book.new(PEANUTS)
    before = held(book.rows(recipe["id"])[0])
    book.put(recipe, line("1 cup rice", note=""))
    (version,) = book.client.get(f"{_API}/{recipe['id']}/versions").get_json()["items"]
    book.client.post(f"{_API}/{recipe['id']}/versions/{version['id']}/restore")
    assert held(book.rows(recipe["id"])[0]) == before


def test_a_restore_takes_nothing_from_the_recipe_it_replaces(app, book):
    """An old snapshot that lacks a field says that there was none."""
    import json

    from app.extensions import db
    from app.models import RecipeVersion

    recipe = book.new(PEANUTS)
    url = f"{_API}/{recipe['id']}/versions"
    vid = book.client.post(url, json={"label": "x"}).get_json()["id"]
    with app.app_context():
        db.session.get(RecipeVersion, vid).snapshot = json.dumps(
            {"name": "Dish", "ingredients": [line("1 cup rice")]})
        db.session.commit()
    book.client.post(f"{url}/{vid}/restore")
    assert beside(book.rows(recipe["id"])[0]) == (None, "", "", None)


# --- complete rows -----------------------------------------------------------

def test_what_the_editor_sends_is_not_looked_at(book, monkeypatch):
    """Its rows have every field, so what is missing in them is meant."""
    sauce = book.new(line("100 g peanuts"), name="Peanut sauce")
    recipe = book.new(PEANUTS, BUTTER, OAT, SALT, line("1 cup rice and rice"),
                      line("a good knob of butter", freeText=True),
                      line("1 batch sauce", quantity=1, unit="batch", refRecipeId=sauce["id"]))
    monkeypatch.setattr(ingredient_rows, "_pair", None)
    for edit in ({}, {"note": ""}, {"food": "tofu"}, {"line": " (local)"}, {"quantity": "7"}):
        sent = editor(book.client, "loaded", book.rows(recipe["id"]), edit=edit)["payload"]
        same = [dict(row) for row in sent]
        assert ingredient_rows.merge([PEANUTS], sent, None) == (same, None)
        got = book.put(recipe, *sent)
        assert "ingredientChanges" not in got
        # As a new recipe with the same rows, which there is nothing to keep for.
        assert [held(r) for r in got["ingredients"]] == [
            held(r) for r in book.new(*same, name="New")["ingredients"]]


def test_a_complete_row_among_lines_is_not_looked_at_either(book):
    sauce = book.new(line("100 g peanuts"), name="Peanut sauce")
    recipe = book.new(PEANUTS, PLAIN, line("1 batch sauce", refRecipeId=sauce["id"]), SALT)
    whole = {"food": "", "note": "", "qualifier": "", "section": ""}
    book.put(recipe, line("5 cups rice", **whole), line("6 cups rice", **whole),
             line("7 cups rice", **whole), line("1 batch sauce", **whole), line("2 tsp salt"))
    rows = book.rows(recipe["id"])
    assert [beside(r)[2:] for r in rows] == [("", None)] * 5
    assert beside(rows[4])[0] == "salt"


@pytest.mark.parametrize("old", [None, [], ["1 cup rice", None]])
def test_an_experiment_that_held_no_rows_has_nothing_to_keep(old):
    assert ingredient_rows.merge(old, [line("1 cup rice")], None) == (
        [line("1 cup rice")], None)


def test_a_row_without_a_line_stands_for_none(book):
    recipe = book.new(PEANUTS, SALT)
    got = book.put(recipe, {"food": "lemon", "quantity": 2}, line("1 tsp salt"))
    assert [beside(r)[::2] for r in got["ingredients"]] == [("lemon", ""), ("salt", "")]
    assert got["ingredients"][0]["display"] == ""
    assert got["ingredientChanges"]["removed"] == [
        "the line '1 cup rice' (note 'with peanuts')"]


def test_only_what_the_line_does_not_say_is_told(book):
    recipe = book.new(line("2 scallions", food="green onion"),
                      line("2 cups flour or cornmeal", food="flour"))
    got = book.put(recipe, line("2 scallions"), line("2 cups flour or cornmeal"))
    assert got["ingredientChanges"] == {"kept": [], "removed": []}
    assert [beside(r)[0] for r in got["ingredients"]] == ["green onion", "flour"]


@pytest.mark.parametrize("sent", [[], None, "rice", ["1 cup rice"], [None]])
def test_what_is_no_list_of_rows_is_passed_on(sent):
    assert ingredient_rows.merge([PEANUTS], sent, None) == (sent, None)


def test_no_more_is_read_than_can_be_stored(book):
    from app.api import recipes

    assert (ingredient_rows._MOST, ingredient_rows._LONGEST) == (
        recipes.MAX_INGREDIENT_ROWS, recipes._DISPLAY_LEN)
    recipe = book.new(RICE)
    got = book.put(recipe, *[line(f"{n} eggs") for n in range(200)], line("1 cup rice"))
    assert len(got["ingredients"]) == 200
    assert got["ingredientChanges"]["removed"]


# --- MCP ---------------------------------------------------------------------

@pytest.fixture()
def mcp(app, book, monkeypatch):
    http = httpx.Client(transport=httpx.WSGITransport(app=app),
                        base_url="http://testserver/api/v1", timeout=15,
                        headers={"Authorization": book.client.environ_base["HTTP_AUTHORIZATION"]})
    monkeypatch.setattr(mcp_server, "_HTTP", http)
    yield lambda tool, *args, **kw: _fn(getattr(mcp_server, tool))(*args, **kw)
    http.close()


def test_an_assistant_that_changes_one_line_keeps_the_others(book, mcp):
    recipe = book.new(PEANUTS, SALT)
    lines = mcp("get_recipe", recipe["id"])["ingredients"]
    said = mcp("update_recipe", recipe["id"], ingredients=[lines[0], "2 tsp salt"])
    assert "Kept: note 'with peanuts' on '1 cup rice'." in said
    assert book.panel(recipe["id"]) == {"peanuts": "contains"}

    said = mcp("update_recipe", recipe["id"], ingredients=["2 tsp salt"])
    assert "Removed: the line '1 cup rice' (note 'with peanuts')." in said


def test_an_assistant_is_told_when_it_is_not_clear(book, mcp):
    recipe = book.new(PEANUTS, PLAIN)
    said = mcp("update_recipe", recipe["id"], ingredients=["5 cups rice"])
    assert "Nothing was saved" in said and "with peanuts" in said
    assert len(book.rows(recipe["id"])) == 2


def test_an_assistant_can_remove_a_note(book, mcp):
    recipe = book.new(PEANUTS)
    mcp("update_recipe", recipe["id"], ingredients=[line("1 cup rice", note="")])
    assert book.panel(recipe["id"]) == {}


def test_an_experiment_keeps_them_until_it_is_promoted(book, mcp):
    sauce = book.new(line("100 g peanuts"), name="Peanut sauce")
    recipe = book.new(PEANUTS, OAT, line(
        "1 batch sauce", quantity=1, unit="batch", refRecipeId=sauce["id"]))
    vid = book.client.post(f"{_API}/{recipe['id']}/versions", json={"label": "x"}).get_json()["id"]
    said = mcp("update_experiment", recipe["id"], vid,
               ingredients=["3 cups rice", "2 cups milk", "1 batch sauce"])
    assert "Kept: note 'with peanuts' on '3 cups rice'; food 'oat milk'" in said
    mcp("promote_experiment", recipe["id"], vid)
    assert [beside(r) for r in book.rows(recipe["id"])] == [
        ("rice", "", "with peanuts", None), ("oat milk", "", "", None),
        (None, "", "", "Peanut sauce")]
    assert book.panel(recipe["id"])["peanuts"] == "contains"


def test_an_experiment_is_not_guessed_at_either(book, mcp):
    recipe = book.new(PEANUTS, PLAIN)
    url = f"{_API}/{recipe['id']}/versions"
    vid = book.client.post(url, json={"label": "x"}).get_json()["id"]
    said = mcp("update_experiment", recipe["id"], vid, ingredients=["5 cups rice"])
    assert "Nothing was saved" in said
    assert len(book.client.get(f"{url}/{vid}").get_json()["snapshot"]["ingredients"]) == 2
