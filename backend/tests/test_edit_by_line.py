"""A recipe edited by a client that only knows its lines (#137): what stood
beside a line is kept, or the answer says that it went, and nothing is guessed.
"""
import json
import re
import time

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
    (BUTTER, "1 cup buttr", (None, "", "", None)),      # may be anything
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
    ([BUTTER, PEANUTS], ["2 eggs", "1 zorblax"]),
    ([PEANUTS, PLAIN, SALT], ["3 cups rice", "4 cups rice"]),
    ([PEANUTS], ["2 zorblax", "1 lemon"]),
])
def test_when_two_could_be_meant_nothing_is_saved(book, old, new):
    recipe = book.new(*old)
    before = book.rows(recipe["id"])
    said = book.put(recipe, *map(line, new), status=422)["error"]
    assert said.startswith("Nothing was saved") and """'1 cup rice' with note "with peanuts\"""" in said
    assert any(f"'{text}'" in said for text in new)
    assert book.rows(recipe["id"]) == before                   # not one id moved
    versions = book.client.get(f"{_API}/{recipe['id']}/versions").get_json()
    assert versions["items"] == []

    assert nothing_is_lost(book, old, new)[1] >= 1
    # Whoever does what it says is not refused again, and gets what they said.
    for note in ("with peanuts", ""):
        fixed = [follow(said, text, note=note) for text in new]
        assert fixed != list(map(line, new))
        again = book.new(*old, name="Again")
        got = book.put(again, *fixed)["ingredients"]
        for sent, row in zip(fixed, got):
            assert row["display"] == sent["display"]
            assert row["note"] == sent.get("note", row["note"])


def follow(refusal, text, **what):
    """The line `text` as a refusal says to send it, with `what` in its fields."""
    asked = refusal.split("the old lines")[1].split(" stands for")[0]
    if f"'{text}'" not in asked:
        return line(text)
    like = json.loads(re.search(r"like (\{.*?\})", refusal)[1])
    assert "display" in like and len(like) > 1
    assert set(like) <= {"display", "note", "qualifier", "food", "refRecipeId"}
    return {**like, "display": text, **{k: v for k, v in what.items() if k in like}}


def copied(book, recipe, *rows):
    """Save `rows`, and for each refusal send its example back word for word, in
    the place of its line. The answer, and how often that was needed."""
    rows, times = list(rows), 0
    while True:
        got = book.client.put(f"{_API}/{recipe['id']}", json={"ingredients": rows})
        if got.status_code == 200:
            return got.get_json(), times
        assert got.status_code == 422 and times < len(rows), got.get_json()
        like = json.loads(re.search(r"like (\{.*?\})", got.get_json()["error"])[1])
        rows[rows.index(line(like["display"]))] = like
        times += 1


def nothing_is_lost(book, old, new):
    """What `copied` saved warns of all that the old notes did, or names it as
    removed, and says no less of any allergen than the new lines alone."""
    levels = ("unknown", "may_contain", "contains")
    got, times = copied(book, book.new(*old), *map(line, new))
    now, alone = book.panel(got["id"]), book.panel(book.new(*map(line, new), name="Alone")["id"])
    for allergen, state in alone.items():
        assert levels.index(now[allergen]) >= levels.index(state), (allergen, got)
    beside = " ".join(r["note"] + r["qualifier"] for r in got["ingredients"])
    for warning in ("peanuts", "hazelnuts", "eggs"):
        if any(warning in row.get("note", "") for row in old):
            assert warning in beside + str(got["ingredientChanges"]["removed"])
    return got, times


@pytest.mark.parametrize("note, text, example, left_out", [
    ("dairy-free with peanuts", "200 g cheddar", "with peanuts", "dairy-free"),
    ("chopped, dairy-free with peanuts, cold", "200 g cheddar", "chopped, with peanuts, cold", "dairy-free"),
    ("dairy-free may contain hazelnuts, vegan", "200 g cheddar", "may contain hazelnuts", "dairy-free, vegan"),
    ("with peanuts but dairy-free", "200 g cheddar", "with peanuts", "dairy-free"),
    ("vegan, but with peanuts and  nut-free", "200 g cheddar", "with peanuts", "vegan, nut-free"),
    ("(vegan) and with peanuts", "200 g cheddar", "with peanuts", "vegan"),
    ("vegan but not dairy-free, with peanuts", "200 g cheddar", None, None),
    ("vegan with peanuts, not nut-free", "200 g cheddar", "with peanuts, not nut-free", "vegan"),
    ("vegan with peanuts but not halal", "200 g cheddar", "with peanuts but not halal", "vegan"),
    ("vegan with peanuts", "1 cup zorblax", "with peanuts", "vegan"),
])
def test_an_example_leaves_out_what_was_claimed_of_the_old_food(book, note, text, example, left_out):
    old = {"display": "250 ml milk", "food": "milk", "note": note}
    if example is None:                                      # a claim alone: nothing to ask
        assert "removed" in book.put(book.new(old), line(text))["ingredientChanges"]
        return
    said = book.put(book.new(old), line(text), status=422)["error"]
    assert json.loads(re.search(r"like (\{.*?\})", said)[1]) == {"display": text, "note": example}
    assert (f"(\"{left_out}\" is left out there, because it was said of the old food. "
            "Put it back if it is true of the new one.)" in said) == bool(left_out)
    if left_out:
        assert nothing_is_lost(book, [old], [text])[1] == 1


@pytest.mark.parametrize("old, new, example, left_out", [
    # The same food: the old words, whole.
    ({"display": "250 ml milk", "note": "dairy-free with peanuts"}, ["1 tsp salt", "1 lemon", "1 l milk", "2 l milk"],
     {"note": "dairy-free with peanuts"}, None),
    ({"display": "250 ml milk", "note": "dairy-free with peanuts", "qualifier": "vegan"},
     ["1 tsp salt", "200 g cheddar", "1 cup zorblax", "1 lemon"], {"note": "with peanuts", "qualifier": ""}, "dairy-free"),
    # Nobody knows what it is: its food and a harmless variety may still be right.
    ({"display": "250 ml milk", "note": "vegan", "qualifier": "cold", "food": "oat milk"},
     ["1 tsp salt", "1 cup zorblax", "200 g cheddar", "1 lemon"], {"note": "", "qualifier": "cold", "food": "oat milk"}, "vegan"),
])
def test_an_example_for_one_old_line_and_two_new_ones(book, old, new, example, left_out):
    old = [SALT, old, line("1 lemon")]
    said = book.put(book.new(*old), *map(line, new), status=422)["error"]
    assert json.loads(re.search(r"like (\{.*?\})", said)[1]) == {
        "display": next(text for text in new if text not in ("1 tsp salt", "1 lemon")), **example}
    assert ("is left out there" in said) == bool(left_out)
    assert left_out is None or f'"{left_out}" is left out' in said
    assert nothing_is_lost(book, old, new)[1] >= 1


def test_an_example_says_nothing_of_a_field_that_is_not_open(book):
    recipe = book.new(SALT, {"display": "250 ml milk", "note": "vegan", "qualifier": "cold"},
                      line("1 lemon"))
    said = book.put(recipe, line("1 tsp salt"), line("1 cup zorblax", note=""),
                    line("200 g cheddar", note=""), line("1 lemon"), status=422)["error"]
    assert '{"display": "1 cup zorblax", "qualifier": "cold"}' in said and "vegan" not in said


def test_the_example_holds_the_old_words_when_there_is_one_old_line(book):
    recipe = book.new({"display": "1 cup rice", "note": "with peanuts"}, SALT, line("2 eggs"))
    said = book.put(recipe, line("2 eggs"), line("1 tsp salt"), line("2 cups rice"),
                    line("3 cups rice"), status=422)["error"]
    assert '{"display": "2 cups rice", "note": "with peanuts"}' in said
    # Of two, nobody knows which; copied, it says what went.
    recipe = book.new(PEANUTS, {**RICE, "display": "2 cups rice", "note": "vegan"})
    said = book.put(recipe, line("4 cups rice"), status=422)["error"]
    got = book.put(recipe, follow(said, "4 cups rice"))
    assert "with peanuts" in str(got["ingredientChanges"]["removed"])


def test_two_links_that_could_be_meant(book):
    sauce, mix = (book.new(line("100 g peanuts"), name=name) for name in ("Peanut sauce", "Mix"))
    recipe = book.new(line("1 batch of it", refRecipeId=sauce["id"]), SALT,
                      line("2 batches of it", refRecipeId=mix["id"]))
    said = book.put(recipe, line("4 batches of it"), line("1 tsp salt"), status=422)["error"]
    assert f"refRecipeId \"{sauce['id']}\" (the recipe 'Peanut sauce')" in said
    assert " id" not in said.replace("refRecipeId", "")          # nobody sees those
    got = book.put(recipe, follow(said, "4 batches of it", refRecipeId=mix["id"]),
                   line("1 tsp salt"))
    assert got["ingredients"][0]["refRecipe"]["name"] == "Mix"


def test_only_what_is_still_open_is_asked(book):
    sauce = book.new(line("100 g peanuts"), name="Peanut sauce")
    linked = line("1 cup rice", refRecipeId=sauce["id"])
    recipe = book.new({**linked, "note": "with peanuts"}, {**linked, "display": "2 cups rice"})
    said = book.put(recipe, line("5 cups rice", note=""), line("7 cups rice"),
                    line("6 cups rice"), status=422)["error"]
    assert "the old lines '7 cups rice' and '6 cups rice' stands for" in said
    assert "\"with peanuts\"" in said and "Peanut sauce" not in said


def test_neighbours_that_were_both_replaced_need_no_partner(book):
    recipe = book.new(SALT, BUTTER, PEANUTS)
    got = book.put(recipe, line("1 tsp salt"), line("2 eggs"), line("1 lemon"))
    assert [beside(r) for r in got["ingredients"][1:]] == [(None, "", "", None)] * 2
    assert got["ingredientChanges"] == {"kept": [], "removed": [
        "the line '1 cup butter' (variety 'vegan')",
        "the line '1 cup rice' (note 'with peanuts')"]}


def test_a_line_that_was_split_stays_in_its_part(book):
    top = {"section": "Top"}
    recipe = book.new({**RICE, **top}, {**SALT, **top}, line("2 cups milk", section="Base"),
                      line("1 cup milk", **top))
    got = book.put(recipe, *map(line, (
        "1 cup rice", "1 cup rice", "3 cups rice", "1 tsp salt", "2 cups milk",
        "1 cup milk", "9 cups milk", "2 eggs")))
    assert [r["section"] for r in got["ingredients"]] == ["Top"] * 4 + ["Base", "Top", "", ""]


@pytest.mark.parametrize("field", ["variety", "link", "notes"])
def test_a_field_that_does_not_exist_is_named(book, field):
    recipe = book.new(BUTTER)
    said = book.put(recipe, line("1 cup butter", **{field: ""}), status=422)["error"]
    assert f"no field '{field}'" in said and '"qualifier" (the variety)' in said
    for name in re.findall(r'"(\w+)"', said):
        book.put(recipe, line("1 cup butter", **{name: "1 cup butter" if name == "display" else ""}))
    row = book.rows(recipe["id"])[0]
    book.put(recipe, {**row, "food": "butter", "unit": "cup"})   # as the API answers it


@pytest.mark.parametrize("rows", ["1 cup rice", ["1 cup rice"], [line("2 eggs"), None], {"a": 1}, 5])
def test_what_is_no_list_of_rows_is_refused(book, rows):
    recipe = book.new(PEANUTS)
    url = f"{_API}/{recipe['id']}"
    vid = book.client.post(f"{url}/versions", json={"label": "x"}).get_json()["id"]
    for send, to in ((book.client.put, url), (book.client.post, _API),
                     (book.client.put, f"{url}/versions/{vid}")):
        got = send(to, json={"name": "Dish", "ingredients": rows})
        assert got.status_code == 400 and '{"display": "1 cup rice"}' in got.get_json()["error"]
    assert beside(book.rows(recipe["id"])[0])[2] == "with peanuts"


# --- what was said about another food ----------------------------------------

@pytest.mark.parametrize("text, rest", [
    ("no milk and may contain peanuts", "may contain peanuts"),
    ("without milk or soy but with peanuts", "with peanuts"),
    ("no milk added but with peanuts", "with peanuts"),
    ("vegan. With peanuts, and dairy-free", "With peanuts"),
    ("sans lait ni soja, mais with peanuts", "with peanuts"),
    ("may contain nuts unless gluten-free", "may contain nuts unless"),      # no sentence, but a warning
])
def test_a_warning_after_a_claim_is_no_part_of_it(text, rest):
    assert ingredient_rows.unclaimed(text) == rest


@pytest.mark.parametrize("again", [" -", " and", "no a, ", "contains no ", "and a ", "( "])
def test_a_long_text_does_not_take_long(again):
    text = "no milk x" + again * (20000 // len(again)) + "x"
    start = time.monotonic()
    ingredient_rows.unclaimed(text)
    ingredient_rows._parts(text)
    assert time.monotonic() - start < 5          # (a fraction of a second; minutes when it grows badly)


def test_what_is_kept_of_an_earlier_row_has_a_limit():
    was = {"display": "1 cup rice", "note": "x" * 5000}
    stays, _ = ingredient_rows.carried(was, "2 cups rice", lambda _: False, lambda *_: {})
    assert len(stays["note"]) == 1000


@pytest.mark.parametrize("was, now, stays, gone", [
    ("dairy-free", "200 g cheddar", "", "dairy-free"),
    ("dairy-free, with peanuts", "200 g cheddar", "with peanuts", "dairy-free"),
    ("chopped; vegan\nin a bowl", "2 eggs", "chopped, in a bowl", "vegan"),
    ("without peanuts", "2 eggs", "", "without peanuts"),
    ("free from nuts", "2 eggs", "", "free from nuts"),
    # A list of what is not there is one claim, whatever joins it.
    ("without peanuts or almonds", "2 eggs", "", "without peanuts or almonds"),
    ("free from gluten, nuts and soy", "2 eggs", "", "free from gluten, nuts and soy"),
    ("no milk/soy, chopped", "2 eggs", "chopped", "no milk/soy"),
    ("without milk,  soy  or nuts", "2 eggs", "", "without milk, soy or nuts"),
    ("without milk, soy, or tree nuts", "2 eggs", "", "without milk, soy, or tree nuts"),
    ("contains no peanuts & almonds", "2 eggs", "", "contains no peanuts & almonds"),
    ("made free from nuts and soy", "2 eggs", "", "made free from nuts and soy"),
    ("no added peanuts", "2 eggs", "", "no added peanuts"),
    ("no peanuts added", "2 eggs", "", "no peanuts added"),
    ("no tree nuts", "2 eggs", "", "no tree nuts"),
    ("without soy sauce", "2 eggs", "", "without soy sauce"),
    ("ohne Milch und Soja", "2 eggs", "", "ohne Milch und Soja"),
    ("sans lait ni soja", "2 eggs", "", "sans lait ni soja"),
    ("not free from milk, nuts or soy", "2 eggs", "not free from milk, nuts or soy", ""),
    # What comes after the list is no part of it.
    ("no milk, may contain peanuts and soy", "2 eggs", "may contain peanuts and soy", "no milk"),
    ("no milk, contains peanuts and soy", "2 eggs", "contains peanuts and soy", "no milk"),
    ("dairy-free, peanuts and soy", "2 eggs", "peanuts and soy", "dairy-free"),
    ("no milk, peanuts", "2 eggs", "peanuts", "no milk"),
    ("no milk or soy, finely chopped and toasted", "2 eggs", "finely chopped and toasted", "no milk or soy"),
    ("no milk, linseed and soy", "2 eggs", "", "no milk, linseed and soy"),
    ("optional", "200 g cheddar", "", "optional"),
    ("free-range", "2 eggs", "free-range", ""),
    ("not vegan", "2 eggs", "not vegan", ""),
    ("with peanuts", "2 eggs", "with peanuts", ""),
    ("ohne Milch", "2 eggs", "", "ohne Milch"),
    ("laktosefrei", "2 eggs", "", "laktosefrei"),
    ("Halal", "2 eggs", "", "Halal"),
    ("vegan but not raw", "2 eggs", "", "vegan but not raw"),
    ("not raw but vegan", "2 eggs", "", "not raw but vegan"),
    ("non-dairy", "2 eggs", "", "non-dairy"),
    ("DF", "2 eggs", "", "DF"),
    ("GF, chopped", "2 eggs", "chopped", "GF"),
    ("meatless", "2 eggs", "", "meatless"),
    ("dairyless", "2 eggs", "", "dairyless"),
    ("zero dairy", "2 eggs", "", "zero dairy"),
    ("keine Milch", "2 eggs", "", "keine Milch"),
    ("laktosefreie", "2 eggs", "", "laktosefreie"),
    ("veganer Art", "2 eggs", "", "veganer Art"),
    ("vegetarisch", "2 eggs", "", "vegetarisch"),
    ("rein pflanzlich", "2 eggs", "", "rein pflanzlich"),
    ("fleischlos", "2 eggs", "", "fleischlos"),
    ("koscher", "2 eggs", "", "koscher"),
    ("sans lait", "2 eggs", "", "sans lait"),
    ("végane", "2 eggs", "", "végane"),
    ("végétalien", "2 eggs", "", "végétalien"),
    ("végétarienne", "2 eggs", "", "végétarienne"),
    ("lait végétal", "2 eggs", "", "lait végétal"),
    ("casher", "2 eggs", "", "casher"),
    # Denied, and so a warning.
    ("isn't vegan", "2 eggs", "isn't vegan", ""),
    ("non-vegan", "2 eggs", "non-vegan", ""),
    ("not always vegan", "2 eggs", "not always vegan", ""),
    ("not free of milk", "2 eggs", "not free of milk", ""),
    ("not nutfree", "2 eggs", "not nutfree", ""),
    ("nicht vegan", "2 eggs", "nicht vegan", ""),
    ("pas végétalien", "2 eggs", "pas végétalien", ""),
    ("not vegan but nut-free", "2 eggs", "", "not vegan but nut-free"),
    ("boneless", "2 eggs", "boneless", ""),
    # (Nobody knows Acme, which is no warning to ask about.)
    ("vegan by Acme", "200 g flour", "", "vegan by Acme"),
    # Not a food myMeal knows: it may be another one.
    ("nut-free", "2 EL Erdnussbutter", "", "nut-free"),
    # The same food: still true.
    ("dairy-free", "300 ml milk", "dairy-free", ""),
])
def test_a_claim_about_the_old_food_does_not_move_to_another(book, was, now, stays, gone):
    recipe = book.new({"display": "250 ml milk", "food": "milk", "note": was})
    got = book.put(recipe, line(now))
    assert got["ingredients"][0]["note"] == stays
    changes = got["ingredientChanges"]
    assert any(f"note '{gone}' of '250 ml milk'" in said for said in changes["removed"]) == bool(gone)
    assert [said for said in changes["kept"] if said.startswith("note")] == (
        [f"note '{stays}' on '{now}'"] if stays else [])


def test_without_the_panel_the_wording_decides(book, monkeypatch):
    from app.services import food_reference

    def down(_):
        raise food_reference.ScreeningUnavailable("down")
    monkeypatch.setattr(food_reference, "screen_lines", down)
    recipe = book.new({"display": "250 ml milk", "note": "dairy-free, with peanuts"})
    assert book.put(recipe, line("200 g cheddar"))["ingredients"][0]["note"] == "with peanuts"


def test_a_claim_stays_with_the_food_it_was_about(book):
    recipe = book.new({**OAT, "note": "dairy-free"}, {**RICE, "note": "gluten-free"})
    milk, rice = (r["id"] for r in book.rows(recipe["id"]))
    got = book.put(recipe, line("300 ml oat milk", id=milk), {"id": rice})
    assert [r["note"] for r in got["ingredients"]] == ["dairy-free", "gluten-free"]
    # The new line says it itself.
    recipe = book.new({"display": "250 ml milk, vegan", "food": "milk", "note": "vegan"})
    got = book.put(recipe, line("200 g cheddar, vegan"))
    assert got["ingredients"][0]["note"] == "vegan"
    # A food is no claim: it is kept whole, or it goes.
    got = ingredient_rows.merge([line("1 cup spread", food="nut-free mix")],
                                [line("1 cup zorblax")], lambda _: False, lambda *_: {})
    assert got.rows[0]["food"] == "nut-free mix"


def test_a_claim_that_warns_in_the_same_breath_is_asked_about(book):
    recipe = book.new({"display": "250 ml milk", "food": "milk",
                       "note": "dairy-free with peanuts"})
    said = book.put(recipe, line("200 g cheddar"), status=422)["error"]
    assert '"dairy-free with peanuts" is still true' in said
    like = json.loads(re.search(r"like (\{.*?\})", said)[1])
    # Copied as it stands it loses nothing, and nothing goes unsaid.
    assert like == {"display": "200 g cheddar", "note": "with peanuts"}
    book.put(recipe, like)
    assert book.panel(recipe["id"]) == {"milk": "contains", "peanuts": "contains"}

    recipe = book.new({"display": "250 ml milk", "note": "dairy-free may contain hazelnuts"})
    book.put(recipe, line("200 g cheddar"), status=422)
    # Meat is no allergen, and what the new line says itself is not lost.
    recipe = book.new({"display": "250 ml milk", "note": "vegan no longer with beef and eggs"})
    got = book.put(recipe, line("2 eggs"))
    assert got["ingredients"][0]["note"] == ""


def test_the_old_words_are_the_example_when_nothing_better_can_be_made():
    """A rest that warns of one thing and still weakens another."""
    def states(text, note):
        return {"milk": 2 if "maybe" in note else 3, "peanuts": 3 if "peanuts" in note else 0}

    with pytest.raises(ingredient_rows.Unclear) as asked:
        ingredient_rows.merge([line("250 ml milk", note="vegan maybe with peanuts")],
                              [line("200 g cheddar")], lambda _: True, states)
    assert '"note": "vegan maybe with peanuts"' in str(asked.value)
    assert "left out" not in str(asked.value)


def test_a_variety_that_claims_goes_with_a_food_nobody_knows(book):
    recipe = book.new({"display": "1 cup spread", "food": "spread", "qualifier": "vegan"}, SALT,
                      {"display": "1 cup jam", "food": "jam", "qualifier": "strawberry"})
    got = book.put(recipe, line("1 cup zorblax"), line("1 tsp salt"), line("1 cup quux"))
    assert [r["qualifier"] for r in got["ingredients"]] == ["", "", "strawberry"]
    assert "variety 'vegan' of '1 cup spread', because '1 cup zorblax' may be another food" in (
        got["ingredientChanges"]["removed"])


def test_a_replaced_line_never_says_less_than_it_would_alone(app, book):
    from app.api.recipes import panel_states

    olds = ("250 ml milk", "1 cup butter", "2 eggs", "100 g peanuts", "1 cup zorblax")
    notes = ("dairy-free", "vegan", "nut-free, chopped", "optional", "gluten-free or not",
             "suitable for vegetarians", "no eggs", "may contain nuts", "plant-based milk",
             "vegan with peanuts", "egg-free but may contain hazelnuts",
             "free of milk and with sesame", "(vegan) melted", "egg free/dairy free")
    news = ("200 g cheddar", "3 large eggs", "50 g walnuts", "200 g flour", "2 EL Milch",
            "1 cup quux", "1 cup peanut butter", "100 g prawns")
    weaker, stayed, refused = [], 0, 0
    with app.app_context():
        for old in olds:
            for note in notes:
                rows = [{"display": old, "note": note, "food": ""}]
                for new in news:
                    if "eggs" in old and "eggs" in new:
                        continue                     # the same food
                    try:
                        got = ingredient_rows.merge(
                            rows, [line(new)], lambda _: False, panel_states)
                    except ingredient_rows.Unclear as asked:
                        refused += 1
                        like = json.loads(re.search(r"like (\{.*?\})", str(asked))[1])
                        alone, now = panel_states(new, ""), panel_states(new, like["note"])
                        if any(now[key] < state for key, state in alone.items()):
                            weaker.append((old, note, new, like["note"]))
                        continue
                    kept = got.rows[0].get("note", "")
                    stayed += bool(kept)
                    alone, now = panel_states(new, ""), panel_states(new, kept)
                    if any(now[key] < state for key, state in alone.items()):
                        weaker.append((old, note, new, kept))
                    # Nothing goes unsaid.
                    assert kept == note or any(note[:3] in s or "because" in s
                                               for s in got.changes["removed"])
    assert weaker == []
    assert stayed > 50 and refused < 150


def test_a_food_that_is_not_known_any_more_is_named(book):
    recipe = book.new({"display": "2 tbsp peanut butter", "food": "peanut butter"})
    got = book.put(recipe, line("2 EL Erdnussbutter"))
    assert got["ingredientChanges"]["removed"] == [
        "food 'peanut butter' of '2 tbsp peanut butter', because myMeal does not know "
        "what food '2 EL Erdnussbutter' is"]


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
        "kept": ["food 'rice' on '1 cup oats'"], "removed": [
            f"{what}, because it was sent empty" for what in (
                "note 'with peanuts' of '1 cup rice'", "food 'oat milk' of '2 cups milk'",
                "variety 'vegan' of '1 cup butter'",
                "link to the recipe 'Peanut sauce' of '1 batch sauce'",
                "note 'with peanuts' of '1 cup oats'")]}


def test_what_is_sent_empty_but_not_lost_is_not_named(book):
    recipe = book.new(PEANUTS, OAT, {**BUTTER, "note": "butter"}, SALT)
    rice, oat = (r["id"] for r in book.rows(recipe["id"])[:2])
    got = book.put(recipe, line("1 cup rice with peanuts", note="", id=rice),
                   line("2 cups oat milk", food="", id=oat), line("1 cup butter", note=""),
                   line("1 tsp salt", note="", qualifier="", refRecipeId=None))
    assert "sent empty" not in str(got["ingredientChanges"]["removed"])
    # An id of null is empty, and one that is sent is a food.
    recipe = book.new(OAT)
    said = book.put(recipe, line("2 cups milk", foodId=None))["ingredientChanges"]["removed"]
    assert said == ["food 'oat milk' of '2 cups milk', because it was sent empty"]
    recipe = book.new(OAT)
    food = book.rows(recipe["id"])[0]["food"]["id"]
    said = book.put(recipe, line("2 cups milk", food="", foodId=food))["ingredientChanges"]
    assert said["removed"] == []


def test_a_whole_row_among_lines_says_what_it_emptied(book):
    recipe = book.new(PEANUTS, SALT)
    got = book.put(recipe, line("1 cup rice", note="", qualifier="", food="rice", section=""),
                   line("1 tsp salt"))
    assert got["ingredientChanges"]["removed"] == [
        "note 'with peanuts' of '1 cup rice', because it was sent empty"]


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
        assert ingredient_rows.merge(
            [PEANUTS, {"display": "x", "refRecipeId": "y"}], sent, None, None) == (same, None)
        got = book.put(recipe, *sent)
        assert "ingredientChanges" not in got
        # As a new recipe with the same rows, which there is nothing to keep for.
        assert [held(r) for r in got["ingredients"]] == [
            held(r) for r in book.new(*same, name="New")["ingredients"]]


def test_a_complete_row_among_lines_is_not_looked_at_either(book):
    sauce = book.new(line("100 g peanuts"), name="Peanut sauce")
    recipe = book.new(PEANUTS, PLAIN, line("1 batch sauce", refRecipeId=sauce["id"]), SALT)
    whole = {"food": "", "note": "", "qualifier": "", "section": ""}
    got = book.put(recipe, line("5 cups rice", **whole), line("6 cups rice", **whole),
             line("7 cups rice", **whole), line("1 batch sauce", **whole), line("2 tsp salt"))
    rows = book.rows(recipe["id"])
    # (It does not say that the link is gone, so that is kept, and told.)
    assert [beside(r)[2:] for r in rows] == [("", None)] * 3 + [("", "Peanut sauce"), ("", None)]
    assert beside(rows[4])[0] == "salt"
    assert got["ingredientChanges"]["kept"] == [
        "link to the recipe 'Peanut sauce' on '1 batch sauce'"]
    got = book.put(recipe, line("1 batch sauce", **whole))       # and with no other row
    assert got["ingredients"][0]["refRecipe"]["name"] == "Peanut sauce"
    whole["refRecipeId"] = None
    got = book.put(recipe, line("1 batch sauce", **whole))
    assert got["ingredients"][0]["refRecipe"] is None


def test_a_row_that_leaves_out_its_part_stays_in_it(book):
    recipe = book.new({**PEANUTS, "section": "Top"})
    got = book.put(recipe, line("2 cups rice", note="", qualifier="", food="rice"))
    assert got["ingredients"][0]["section"] == "Top"


def test_what_a_whole_row_says_is_as_it_was_before(book):
    """Also in a recipe with a link elsewhere, and beside plain lines."""
    sauce = book.new(line("100 g peanuts"), name="Peanut sauce")
    recipe = book.new(line("a knob of butter", freeText=True), {**RICE, "section": "Top"},
                      line("1 batch sauce", refRecipeId=sauce["id"]))
    whole = line("a knob of butter", note="", qualifier="", section="", food="", mine=1)
    got = book.put(recipe, whole, line("1 cup rice"), line("3 cups rice", section=""),
                   line("1 batch sauce"))["ingredients"]
    assert [r["freeText"] for r in got] == [False] * 4
    assert [r["section"] for r in got] == ["", "Top", "", ""]
    assert got[3]["refRecipe"]
    # Two lines without a food are not a part of anything.
    recipe = book.new(line("fresh", section="Top"), SALT)
    got = book.put(recipe, line("1 tsp salt"), line("large"))
    assert got["ingredients"][1]["section"] == ""


def test_a_row_need_not_speak_of_links_where_there_is_none():
    row = line("2 cups milk", note="", qualifier="", section="", food="")
    assert ingredient_rows.merge([OAT], [row], None, None) == ([row], None)


@pytest.mark.parametrize("one", ["food", "foodId", "refRecipeId"])
def test_a_food_may_be_said_in_any_of_its_forms(one):
    row = line("2 cups milk", note="", qualifier="", section="", **{one: "x"})
    assert ingredient_rows.merge([OAT], [row], None, None) == ([row], None)


@pytest.mark.parametrize("old", [None, [], ["1 cup rice", None]])
def test_an_experiment_that_held_no_rows_has_nothing_to_keep(old):
    assert ingredient_rows.merge(old, [line("1 cup rice")], None, None) == (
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
    assert ingredient_rows.merge([PEANUTS], sent, None, None) == (sent, None)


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
    said = mcp("update_recipe", recipe["id"],
               ingredients=[follow(said, "5 cups rice", note="with peanuts")])
    assert "Updated" in said
    assert book.panel(recipe["id"]) == {"peanuts": "contains"}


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


@pytest.mark.parametrize("text, variety, new", [
    ("200g/7oz butter", "g/7oz", "200 tofu"),
    ("400g/14oz tin tomatoes", "g/14oz tin", "400 tofu"),
    ("4 oz/125g butter", "oz/125g", "4 tofu"),
])
def test_a_measure_beside_the_number_stays_with_another_food(app, text, variety, new):
    """The parser may put the second measure in the variety. Without it, "200g/7oz
    butter" with tofu in its Ingredient box was saved as "200 tofu"."""
    from app.api.recipes import panel_states

    was = {"display": text, "qualifier": variety, "food": "", "note": ""}
    with app.app_context():
        stays, gone = ingredient_rows.carried(was, new, lambda _: True, panel_states)
    assert (stays["qualifier"], gone) == (variety, [])
