"""A line is screened as it was written, whichever way it came in.

FoodCore reads "rice, milk", "rice<tab>milk" and "rice  milk" as two foods and
"rice milk" as one, so a comma or a gap that is lost on the way clears the milk.
"""
import json

import pytest

from app.services import food_reference as fr

from test_recipe_safety import _by_key, _make_recipe, _safety

#: line -> (milk, wheat, egg, whether every word was read)
_NONE, _SOME = "no_known_ingredient_identified", "unknown"
AS_WRITTEN = {
    "200 grams flour": (_NONE, "contains", _NONE, True),    # was chickpea flour
    "gram flour": (_NONE, _NONE, _NONE, True),
    "rice, milk": (_SOME, _SOME, _SOME, False),             # was rice milk
    "rice\tmilk": (_SOME, _SOME, _SOME, False),
    "rice  milk": (_SOME, _SOME, _SOME, False),
    "rice milk": (_NONE, _NONE, _NONE, True),
    "butter, beans": (_SOME, _SOME, _SOME, False),          # was butter beans
    "2 eggs, at room temperature": (_NONE, _NONE, "contains", True),
    "dried apricots": (_NONE, _NONE, _NONE, True),
}
_METHOD = "Method\n1. Heat the oven to 180C.\n2. Bake for 45 minutes.\n"


def _by_api(client, lines):
    return client.post("/api/v1/recipes", json={
        "name": "R", "ingredients": [{"display": line} for line in lines]})


def _by_edit(client, lines):
    recipe = _make_recipe(client, "R", ["salt"])
    return client.put(f"/api/v1/recipes/{recipe['id']}", json={
        "ingredients": [{"display": line} for line in lines]})


def _by_restored_version(client, lines):
    """Saved, replaced, and brought back from the version kept of it."""
    rid = _by_api(client, lines).get_json()["id"]
    client.put(f"/api/v1/recipes/{rid}", json={"ingredients": [{"display": "salt"}]})
    version = client.get(f"/api/v1/recipes/{rid}/versions").get_json()["items"][0]["id"]
    return client.post(f"/api/v1/recipes/{rid}/versions/{version}/restore")


def _by_import(text):
    return lambda client, lines: client.post(
        "/api/v1/ai/import", json={"text": text(lines)})


ROUTES = {
    "api": _by_api, "edit": _by_edit,
    "restored version": _by_restored_version,
    "pasted text": _by_import(lambda lines: "\n".join(
        ["Cake", "", "Ingredients", *lines, "", _METHOD])),
    "pasted JSON-LD": _by_import(lambda lines: json.dumps({
        "@type": "Recipe", "name": "R", "recipeIngredient": lines,
        "recipeInstructions": ["Bake."]})),
    # How a browser hands over plain text that is copied: the spaces show.
    "pasted page, spaces shown": _by_import(lambda lines: "\n".join(
        ['<div style="white-space:pre-wrap">Cake', "", "Ingredients", *lines,
         "", _METHOD, "</div>"])),
}


@pytest.mark.parametrize("route", ROUTES)
def test_a_line_is_screened_as_it_was_written(auth_client, route):
    """No way in may turn a tab, a second space or a comma into one space:
    "rice  milk" would come out as rice milk, and clear of milk."""
    res = ROUTES[route](auth_client, list(AS_WRITTEN))
    assert res.status_code in (200, 201), res.get_json()
    recipe = auth_client.get(f"/api/v1/recipes/{res.get_json()['id']}").get_json()
    kept = [i["stored"]["display"] or i["food"]["name"] for i in recipe["ingredients"]]
    assert [" ".join(k.split()) for k in kept] == [" ".join(k.split()) for k in AS_WRITTEN]

    got = {}
    for line, as_sent in zip(kept, AS_WRITTEN):
        body = _safety(auth_client, _make_recipe(auth_client, "One", [line])["id"])
        got[as_sent] = (*(_by_key(body["allergens"], key)["state"]
                          for key in ("milk", "wheat", "egg")), body["fullyScreened"])
    assert got == AS_WRITTEN


def test_a_page_keeps_a_gap_made_of_hard_spaces_and_no_other(auth_client):
    """Spaces and new lines in the markup are not on the page. Hard ones are."""
    page = ("<h2>Cake</h2><h3>Ingredients</h3><ul><li>rice&nbsp;&nbsp;milk</li>"
            "<li><span>rice</span>\n   <span>milk</span></li><li>rice\tmilk</li>"
            "<li>2 eggs</li></ul><h3>Method</h3><ol><li>Heat the oven.</li>"
            "<li>Bake.</li></ol>")
    body = auth_client.post("/api/v1/ai/import", json={"text": page}).get_json()
    assert [i["stored"]["display"] for i in body["ingredients"]] == [
        "rice  milk", "rice milk", "rice milk", "2 eggs"]


def test_a_verdict_is_never_kept_so_an_update_screens_again(auth_client, monkeypatch):
    """The panel and the list filter both ask the rules that are installed now."""
    recipe = _make_recipe(auth_client, "R", ["200 grams flour"])

    def wheat():
        tags = auth_client.get("/api/v1/recipes/safety-tags").get_json()
        return (_by_key(_safety(auth_client, recipe["id"])["allergens"], "wheat")["state"],
                "Wheat" in tags["recipes"][recipe["id"]]["contains"])

    assert wheat() == ("contains", True)
    real = fr.screen_lines
    monkeypatch.setattr(fr, "screen_lines", lambda lines: real(["2 cups water"]))
    assert wheat() == (_NONE, False)


@pytest.mark.parametrize("sent, kept", [
    ({"food": "rice, milk"}, "rice, milk"), ({"food": "rice\tmilk"}, "rice\tmilk"),
    ({"food": "rice  milk"}, "rice  milk"),
    ({"quantity": 1.5, "unit": "cups", "food": "butter, beans"}, "1 1/2 cups butter, beans"),
])
def test_a_food_sent_without_a_line_loses_no_second_food(auth_client, sent, kept):
    """A food's name holds neither a comma nor a gap: "rice, milk" was saved as
    rice, and the milk was gone from the recipe and from the panel."""
    recipe = auth_client.post(
        "/api/v1/recipes", json={"name": "R", "ingredients": [sent]}).get_json()
    assert recipe["ingredients"][0]["stored"]["display"] == kept
    assert _by_key(_safety(auth_client, recipe["id"])["allergens"], "milk")["state"] == _SOME
