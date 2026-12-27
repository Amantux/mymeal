"""Type an amount in the recipe editor, save, reopen, save, save.

Through the editor's own helpers (``frontend/src/utils/ingredientEdit.js``, run
by node) and the real API, because the loss was in neither alone: the server
kept "2 dozen" where the editor then rebuilt the line without it, and the row
that asked for two dozen eggs was met by two.
"""
import json
import os
import pathlib
import shutil
import subprocess

import pytest

from app.extensions import db
from app.models import Recipe
from app.services import inventory, units

_EDITOR = pathlib.Path(__file__).parent / "fixtures" / "editor.mjs"
_NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(
    _NODE is None and not os.environ.get("CI"), reason="needs node")


def _run(given):
    done = subprocess.run([_NODE, str(_EDITOR)], input=json.dumps(given),
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def parse(client, lines, was=()):
    """What /recipes/parse makes of `lines`, line by line."""
    read = []
    for at in range(0, len(lines), 200):
        got = client.post("/api/v1/recipes/parse",
                          json={"lines": lines[at:at + 200], "was": was[at:at + 200]})
        read += got.get_json()["ingredients"]
    assert len(read) == len(lines)
    return read


def editor(client, source, rows, **given):
    """The rows a screen shows for `rows`, and what it sends for them."""
    given = {"from": source, "rows": rows, "reads": {}, **given}
    for _ in range(3):
        got = _run(given)
        if "unread" not in got:
            return got
        asked = got["unread"]
        given["reads"].update(zip(asked, parse(
            client, [a["line"] for a in asked.values()],
            [a.get("was") for a in asked.values()])))
    raise AssertionError("the editor keeps asking for lines")


#: (amount box, unit box, food box) -> (stored number, stored unit)
TYPED = [
    (("2", "", "eggs"), (2, None)),
    (("1 1/2", "cup", "flour"), (1.5, "cup")),
    (("1½", "cup", "flour"), (1.5, "cup")),
    (("1/3", "cup", "flour"), (1 / 3, "cup")),
    # a unit in the amount box
    (("500 g", "", "flour"), (500, "g")),
    (("500g", "", "flour"), (500, "g")),
    (("2 kg", "", "flour"), (2, "kg")),
    (("1 1/2 cups", "", "flour"), (1.5, "cup")),
    # more than a number
    (("2 dozen", "", "eggs"), (2, None)),
    (("two dozen", "", "eggs"), (0, None)),
    (("2 x 400g", "tin", "tomatoes"), (2, "tin")),
    (("2 x 400g", "", "tomatoes"), (2, None)),
    (("1 (28 oz)", "tin", "tomatoes"), (1, "tin")),
    (("three", "", "eggs"), (0, None)),
    (("a few", "", "eggs"), (0, None)),
    (("2,5", "g", "yeast"), (2, "g")),
    (("2-3", "", "eggs"), (2, None)),
    (("2 to 3", "cup", "flour"), (2, "cup")),
    (("12 to 2", "", "eggs"), (12, None)),
    (("1.000", "g", "flour"), (1, "g")),
    (("about 2", "", "eggs"), (2, None)),
    (("heaping 2", "cup", "flour"), (2, "cup")),
    (("2 (or 3)", "", "eggs"), (2, None)),
    (("(plus 12) 2", "", "eggs"), (2, None)),
    (("to taste", "", "salt"), (0, None)),
    (("", "", "salt"), (0, None)),
]
#: Lines from an import or another client, with more in them than their fields.
LOADED = [
    {"display": "2 dozen large eggs", "quantity": 2, "food": "eggs"},
    {"display": "1 (400 g) can chopped tomatoes, drained", "quantity": 1,
     "unit": "can", "food": "tomatoes"},
    {"display": "flour, a pound", "food": "flour"},
    {"display": "500 g strong flour (or 1 lb)", "quantity": 500, "unit": "g",
     "food": "flour", "note": "sifted"},
]


def _saved(client, url, payload):
    body = {"name": "All of them", "ingredients": payload}
    got = client.put(url, json=body) if url else client.post(
        "/api/v1/recipes", json=body)
    assert got.status_code in (200, 201), got.get_json()
    return got.get_json()


def _kept(recipe):
    return [(i["display"], i["quantity"] or 0, (i["unit"] or {}).get("name"),
             (i["food"] or {}).get("name"), i["note"], i["qualifier"])
            for i in recipe["ingredients"]]


@pytest.mark.parametrize("note", ["", "beaten"])
def test_nothing_changes_after_the_first_save(auth_client, note):
    typed = [{"quantity": q, "unit": u, "food": f, "note": note}
             for (q, u, f), _ in TYPED]
    first = _saved(auth_client, None, editor(auth_client, "typed", typed)["payload"])
    url = f"/api/v1/recipes/{first['id']}"

    assert [(round(q, 6), u) for _, q, u, *_ in _kept(first)] == [
        (round(q, 6), u) for _, (q, u) in TYPED]
    for row, (display, *_) in zip(typed, _kept(first)):
        assert display.startswith(row["quantity"])

    saved = first
    for _ in range(3):
        opened = editor(
            auth_client, "loaded", saved["ingredients"])
        saved = _saved(auth_client, url, opened["payload"])
        assert _kept(saved) == _kept(first)
    # What the author typed is what the author sees, not the number in it.
    for row, shown in zip(typed, opened["rows"]):
        if any(ch.isalpha() or ch in "(,-" for ch in row["quantity"]) \
                and not row["quantity"].startswith(("500", "2 kg", "1 1/2")):
            assert shown["quantity"] == row["quantity"]


def test_a_line_that_says_more_than_its_fields_survives_the_editor(auth_client):
    first = _saved(auth_client, None, LOADED)
    url = f"/api/v1/recipes/{first['id']}"
    assert [k[0] for k in _kept(first)] == [r["display"] for r in LOADED]

    saved = first
    for _ in range(3):
        saved = _saved(auth_client, url, editor(
            auth_client, "loaded", saved["ingredients"])["payload"])
        assert _kept(saved) == _kept(first)


#: Lines that GET /recipes/<id> shows with a weight added.
VOLUMES = ["2 cups flour", "2 cups flour, sifted", "1 cup flour or 125 g",
           "1 1/2 cups plain flour (sifted)", "1/2 cup sugar, plus extra",
           "2 tbsp honey", "flour, 2 cups", "2-3 cups flour"]


@pytest.mark.parametrize("view", [
    "", "?units=weight", "?units=as_written", "?servings=8",
    "?servings=8&units=weight"])
@pytest.mark.parametrize("fields", [True, False, "prose"])
def test_what_a_get_shows_is_never_what_is_saved(auth_client, view, fields):
    """The recipe page reads the recipe with a GET, which adds weights and
    scales. (Every other test here reads what a save answers, which does not.)"""
    rows = parse(auth_client, VOLUMES) if fields is True else [
        {"display": line, "freeText": fields == "prose"} for line in VOLUMES]
    url = "/api/v1/recipes"
    url += "/" + auth_client.post(url, json={
        "name": "R", "servings": 4, "ingredients": rows}).get_json()["id"]

    def lines(got):
        return [i["display"] for i in got["ingredients"]]

    amounts = [i["quantity"] for i in auth_client.get(url).get_json()["ingredients"]]
    shown = auth_client.get(url + view).get_json()
    assert (lines(shown) == VOLUMES) is (view == "?units=as_written")
    for _ in range(3):
        sent = editor(auth_client, "loaded", shown["ingredients"])["payload"]
        saved = _saved(auth_client, url, sent)
        assert lines(saved) == VOLUMES
        if fields is True:
            assert [i["quantity"] for i in saved["ingredients"]] == amounts
        shown = auth_client.get(url + view).get_json()

    edited = editor(auth_client, "loaded", shown["ingredients"],
                    edit={"quantity": "5"})["payload"]
    assert not any("(2" in row["display"] or "(1" in row["display"]
                   for row in edited)


def test_editing_the_note_does_not_turn_two_dozen_into_two(auth_client, app):
    """The row is rebuilt from its fields then, and the amount is one of them."""
    first = _saved(auth_client, None, editor(auth_client, "typed", [
        {"quantity": q, "unit": u, "food": f} for (q, u, f), _ in TYPED
    ])["payload"])

    saved = _saved(auth_client, f"/api/v1/recipes/{first['id']}", editor(
            auth_client, "loaded", first["ingredients"], edit={"note": "local"})["payload"])

    for ((quantity, *_), _), was, now in zip(TYPED, _kept(first), _kept(saved)):
        assert now[1:4] == was[1:4]
        if inventory._read(was[0])["qty"] is None or "dozen" in was[0]:
            assert now[0].startswith(quantity)
        assert now[0].endswith(", local")


def test_no_amount_typed_in_the_editor_is_met_by_less(auth_client, app):
    """The rows as they stand after two saves, each a recipe of its own,
    against a shelf that holds two of everything."""
    shelf = [{"name": name, "quantity": 2, "unit": unit, "expiresAt": None,
              "baseQuantity": {"value": 2, "unit": unit}}
             for name, unit in (("Eggs", "count"), ("Flour", "g"),
                                ("Yeast", "g"), ("Tomatoes", "g"),
                                ("Salt", "g"))]
    enough = []
    for (quantity, unit, food), _ in TYPED:
        first = _saved(auth_client, None, editor(auth_client, "typed", [
            {"quantity": quantity, "unit": unit, "food": food}])["payload"])
        again = _saved(auth_client, f"/api/v1/recipes/{first['id']}", editor(
            auth_client, "loaded", first["ingredients"])["payload"])
        with app.app_context():
            (got,) = inventory.rank_recipes(
                [db.session.get(Recipe, again["id"])], shelf)
        if got["canMake"]:
            enough.append(again["ingredients"][0]["display"])

    # (Two eggs are the least that "2-3 eggs" asks for.)
    assert enough == ["2 eggs", "2-3 eggs", "about 2 eggs", "to taste salt",
                      "salt"]


def test_the_editor_and_the_parser_spell_units_alike():
    assert {unit: tuple(others) for unit, others in _run(
        {"spellings": True}).items()} == units._SPELLINGS
