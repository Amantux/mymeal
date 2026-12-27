"""What a line does not say, through the recipe page's own helpers and the API
(#137): it stays, somebody takes it out, or the line names another food.
"""
import pytest

from test_edit_by_line import Book, beside, held
from test_editor_round_trip import editor
from test_recipe_versions import _other_client

OAT = {"display": "250 ml whole milk", "quantity": 250, "unit": "ml", "food": "oat milk"}
PASTA = {"display": "200 g dried pasta", "quantity": 200, "unit": "g", "food": "gluten free pasta"}
FAT = {"display": "250 ml milk (3.5% fat)", "quantity": 250, "unit": "ml", "food": "milk",
       "qualifier": "lactose free"}
RICE = {"display": "rice, 1 cup", "quantity": 1, "unit": "cup", "food": "rice",
        "note": "with peanuts"}
BUTTER = {"display": "butter, 1 cup", "quantity": 1, "unit": "cup", "food": "butter",
          "qualifier": "vegan"}


@pytest.fixture()
def book(auth_client):
    return Book(auth_client)


def save(book, recipe, source="loaded", **given):
    """Open the recipe, do what `given` says, save it, and give its rows."""
    sent = editor(book.client, source, recipe["ingredients"], **given)["payload"]
    book.put(recipe, *sent)
    return book.rows(recipe["id"])


def test_a_save_without_an_edit_changes_nothing(book):
    recipe = book.new(OAT, PASTA, FAT, RICE, BUTTER)
    before, panel = book.rows(recipe["id"]), book.panel(recipe["id"])
    for _ in range(2):
        assert [held(r) for r in save(book, recipe)] == [held(r) for r in before]
    assert book.panel(recipe["id"]) == panel


@pytest.mark.parametrize("row, text, kept", [
    (OAT, "300 ml whole milk", ("oat milk", "", "", None)),
    (OAT, "1 cup skimmed milk", ("oat milk", "", "", None)),
    (PASTA, "250 g dried pasta", ("gluten free pasta", "", "", None)),
    (FAT, "300 ml milk (3.5% fat)", ("milk", "lactose free", "", None)),
    # (The parser finds no food in front of an amount; the panel reads the line.)
    (RICE, "rice, 2 cups", (None, "", "with peanuts", None)),
    (BUTTER, "butter, 2 cups", (None, "vegan", "", None)),
])
def test_an_edited_line_keeps_what_it_does_not_say(book, row, text, kept):
    recipe = book.new(row)
    panel = book.panel(recipe["id"])
    (after,) = save(book, recipe, edit={"text": text})
    assert after["stored"]["display"] == text
    assert beside(after) == kept
    assert book.panel(recipe["id"]) == panel


@pytest.mark.parametrize("row, text, food, note", [
    (BUTTER, "2 tbsp olive oil", "olive oil", ""),
    (OAT, "2 eggs, beaten or whisked", None, ""),
    (RICE, "2 dozen eggs", None, "with peanuts"),
])
def test_another_food_takes_the_old_one_with_it(book, row, text, food, note):
    (after,) = save(book, book.new(row), edit={"text": text})
    now = beside(after)
    assert now[0] not in ("oat milk", "butter", "rice") and now[1] == ""
    assert food is None or now[0] == food
    assert now[2].endswith(note) and "vegan" not in str(now)


@pytest.mark.parametrize("note, stays", [
    ("dairy-free", ""), ("dairy-free, with peanuts", "with peanuts"),
    # Not refused, as an edit by line is: the page says what went.
    ("dairy-free with peanuts", "with peanuts"),
])
def test_a_claim_about_the_old_food_goes_here_too(book, note, stays):
    recipe = book.new({"display": "milk, 250 ml", "quantity": 250, "unit": "ml",
                       "food": "milk", "note": note, "qualifier": "vegan"})
    (after,) = save(book, recipe, edit={"text": "cheddar, 200 g"})
    assert (after["note"], after["qualifier"]) == (stays, "")
    assert book.panel(recipe["id"])["milk"] == "contains"

    (after,) = save(book, book.new({**RICE, "note": note}), edit={"text": "rice, 2 cups"})
    assert after["note"] == note
    # The line says now what the food was all along.
    (after,) = save(book, book.new({**OAT, "note": note}), edit={"text": "300 ml oat milk"})
    assert after["note"] == note


MILK = {"display": "250 ml milk", "quantity": 250, "unit": "ml", "food": "milk"}
FLOUR = {"display": "200 g flour", "quantity": 200, "unit": "g", "food": "flour"}


@pytest.mark.parametrize("row, edit, line, note, variety, allergen", [
    (MILK, {"food": "cheddar"}, "250 ml cheddar", "", "", "milk"),
    (FLOUR, {"food": "pasta"}, "200 g pasta", "", "", "wheat"),
    ({"display": "1 cup butter", "quantity": 1, "unit": "cup", "food": "butter"},
     {"food": "eggs"}, "1 cup eggs", "", "", "egg"),
    # A food nobody knows, and an amount edited with it.
    (MILK, {"food": "zorblax", "quantity": "3"}, "3 ml zorblax", "", "", None),
])
@pytest.mark.parametrize("in_line", [False, True])
def test_another_food_in_the_box_takes_a_claim_with_it(
        book, row, edit, line, note, variety, allergen, in_line):
    claim = {"milk": "dairy-free", "wheat": "gluten-free", "egg": "vegan"}.get(allergen, "vegan")
    row = {**row, "note": claim, "display": row["display"] + (f", {claim}" if in_line else "")}
    recipe = book.new(row)
    (after,) = save(book, recipe, edit=edit)
    assert (after["stored"]["display"], after["note"], after["qualifier"]) == (line, note, variety)
    assert allergen is None or book.panel(recipe["id"])[allergen] == "contains"


@pytest.mark.parametrize("note, edit, left", [
    ("dairy-free, with peanuts", {"food": "cheddar"}, "with peanuts"),
    ("chopped", {"food": "cheddar"}, "chopped"),
    ("chopped; cold", {"food": "cheddar"}, "chopped; cold"),
    ("chopped, dairy-free with peanuts", {"food": "cheddar"}, "chopped, with peanuts"),
    ("dairy-free", {"food": "Milk"}, "dairy-free"),                 # the same food
    ("dairy-free", {"quantity": "300"}, "dairy-free"),              # nor is this another one
    ("vegan", {"food": "cheddar", "note": "dairy-free"}, "dairy-free"),  # typed for the new food
])
def test_what_stays_when_the_box_is_edited(book, note, edit, left):
    (after,) = save(book, book.new({**MILK, "note": note}), edit=edit)
    assert after["note"] == left


def test_a_line_that_is_linked_to_a_recipe_keeps_its_note(book):
    sauce = book.new({"display": "1 cup oats"}, name="Vegan cream")
    (after,) = save(book, book.new({**MILK, "note": "dairy-free"}),
                    edit={"food": "Vegan cream", "refRecipeId": sauce["id"], "unit": "batch"})
    assert after["refRecipe"]["name"] == "Vegan cream" and after["note"] == "dairy-free"


@pytest.mark.parametrize("variety, line, stays", [
    ("vegan", "1 cup cheddar", ""), ("optional", "1 cup cheddar", ""), ("salted", "1 cup salted cheddar", "salted")])
def test_a_variety_that_stands_in_the_line_goes_if_it_is_a_claim(book, variety, line, stays):
    row = {**BUTTER, "display": f"1 cup {variety} butter", "qualifier": variety}
    (after,) = save(book, book.new(row), edit={"food": "cheddar"})
    assert (after["stored"]["display"], after["qualifier"]) == (line, stays)
    # What was typed for the new food is not what goes with the old one.
    (after,) = save(book, book.new(row), edit={"food": "cheddar", "note": "dairy-free"})
    assert (after["note"], after["qualifier"]) == ("dairy-free", stays)


def test_a_note_that_weakens_goes_from_the_line_too(book):
    row = {**BUTTER, "display": "1 cup vegan butter", "note": "optional"}
    (after,) = save(book, book.new(row), edit={"food": "cheddar"})
    assert beside(after) == ("cheddar", "", "", None)

    row = {**MILK, "display": "250 ml milk, optional", "note": "optional"}
    (after,) = save(book, book.new(row), edit={"food": "cheddar"})
    assert (after["stored"]["display"], after["note"]) == ("250 ml cheddar", "")


@pytest.mark.parametrize("variety, text, stays", [
    ("salted", "zorblax, 1 cup", "salted"), ("vegan", "zorblax, 1 cup", ""),
    ("salted", "peanut butter, 1 cup", ""), ("salted", "butter, 2 cups", "salted")])
def test_a_variety_goes_with_its_food_and_a_claim_before_that(book, variety, text, stays):
    (after,) = save(book, book.new({**BUTTER, "qualifier": variety}), edit={"text": text})
    assert after["qualifier"] == stays


def test_what_is_taken_out_is_gone_and_the_panel_knows(book):
    recipe = book.new({"display": "1 cup smooth spread", "quantity": 1, "unit": "cup",
                       "food": "peanut butter"})
    (after,) = save(book, recipe, edit={"out": ["food"]})
    assert after["stored"]["display"] == "1 cup smooth spread"
    assert after["food"]["name"] == "smooth spread"

    recipe = book.new(RICE, BUTTER, name="Another")
    assert book.panel(recipe["id"])["peanuts"] == "contains"
    rice, butter = save(book, recipe, edit={"out": ["qualifier", "note"]})
    assert beside(rice) == ("rice", "", "", None)
    assert beside(butter) == ("butter", "", "", None)
    assert "peanuts" not in book.panel(recipe["id"])


@pytest.mark.parametrize("row, proposal, kept", [
    ({"display": "2 cups milk", "quantity": 2, "unit": "cup", "food": "oat milk"},
     {"quantity": 2, "unit": "cup", "food": "milk", "qualifier": "whole"}, ("oat milk", "", "", None)),
    ({"display": "1 cup butter", "quantity": 1, "unit": "cup", "food": "butter", "qualifier": "vegan"},
     {"quantity": 1, "unit": "cup", "food": "butter"}, ("butter", "vegan", "", None)),
    ({"display": "1 cup rice", "quantity": 1, "unit": "cup", "food": "rice", "note": "with peanuts"},
     {"quantity": 1, "unit": "cup", "food": "rice", "note": "rinsed"},
     ("rice", "", "rinsed, with peanuts", None)),
])
def test_tidy_keeps_what_it_was_not_shown(book, row, proposal, kept):
    recipe = book.new(row)
    panel = book.panel(recipe["id"])
    (after,) = save(book, recipe, "tidied", proposals=[proposal])
    assert beside(after) == kept
    assert book.panel(recipe["id"]) == panel


def test_the_parse_answers_only_what_it_is_asked(book):
    def parse(**body):
        got = book.client.post("/api/v1/recipes/parse", json=body).get_json()
        return [r.get("gone") for r in got["ingredients"]]

    was = {"display": "1 cup butter", "food": "butter"}
    assert parse(lines=["2 tbsp olive oil"]) == [None]
    assert parse(lines=["2 tbsp olive oil", "2 cups butter", "2 eggs"], was=[was, was]) == [
        ["butter"], [], None]
    assert parse(lines=["200 g cheddar"], was=[{"display": "250 ml milk", "note": "vegan"}]) == [
        ["vegan"]]
    assert parse(lines=["200 g cheddar"], was=[{"display": "250 ml milk", "note": "vegan with nuts\ndairy-free"}]) == [
        ["vegan", "dairy-free"]]
    assert parse(lines=["", "2 tbsp olive oil"], was=[None, was]) == [["butter"]]
    for odd in ("butter", ["butter"], [None], [{"display": 5, "food": ["x"]}], {"a": 1}):
        assert len(parse(lines=["2 tbsp olive oil"], was=odd)) == 1


@pytest.mark.parametrize("note, stays, gone", [
    ("chopped; cold", "chopped; cold", []), ("chopped\nvegan", "chopped", ["vegan"])])
def test_the_parse_reads_a_note_part_by_part(book, note, stays, gone):
    (row,) = book.client.post("/api/v1/recipes/parse", json={
        "lines": ["200 g cheddar"], "was": [{"display": "250 ml milk", "note": note}],
    }).get_json()["ingredients"]
    assert (row["stays"]["note"], row["gone"]) == (stays, gone)


def test_a_food_is_known_from_the_own_household_only(app, book):
    was = {"display": "1 cup butter", "food": "butter"}
    ask = {"lines": ["2 cups zorblax"], "was": [was]}
    def other(c):
        return c.post("/api/v1/recipes/parse", json=ask).get_json()["ingredients"][0]["gone"]
    assert other(book.client) == []
    book.new({"display": "1 cup zorblax", "food": "zorblax"})
    assert other(book.client) == ["butter"]
    assert other(_other_client(app)) == []
