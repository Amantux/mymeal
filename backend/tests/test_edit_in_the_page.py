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
    # Not refused, as an edit by line is: the person sees it.
    ("dairy-free with peanuts", "dairy-free with peanuts"),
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
    assert parse(lines=["", "2 tbsp olive oil"], was=[None, was]) == [["butter"]]
    for odd in ("butter", ["butter"], [None], [{"display": 5, "food": ["x"]}], {"a": 1}):
        assert len(parse(lines=["2 tbsp olive oil"], was=odd)) == 1


def test_a_food_is_known_from_the_own_household_only(app, book):
    was = {"display": "1 cup butter", "food": "butter"}
    ask = {"lines": ["2 cups zorblax"], "was": [was]}
    def other(c):
        return c.post("/api/v1/recipes/parse", json=ask).get_json()["ingredients"][0]["gone"]
    assert other(book.client) == []
    book.new({"display": "1 cup zorblax", "food": "zorblax"})
    assert other(book.client) == ["butter"]
    assert other(_other_client(app)) == []
