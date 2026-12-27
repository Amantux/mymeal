"""The recipe filter keeps what it found, and never an answer that is out of date."""
import threading

import foodcore
import pytest
from foodcore import rules

from app.api import recipes as api
from app.services import food_reference as fr

URL = "/api/v1/recipes/safety-tags"


@pytest.fixture(autouse=True)
def _nothing_known():
    api._known_tags.clear()
    yield
    api._known_tags.clear()


@pytest.fixture
def screened(monkeypatch):
    """The recipes that were screened, as the texts of their lines."""
    seen, real = [], api._safety_tags
    monkeypatch.setattr(api, "_safety_tags", lambda safety: (
        seen.append([line.text for line in safety.lines]), real(safety))[1])
    return seen


def _recipe(client, name, *rows):
    return client.post("/api/v1/recipes", json=_body(name, *rows)).get_json()["id"]


def _body(name, *rows):
    return {"name": name, "ingredients": [
        {"display": row} if isinstance(row, str) else row for row in rows]}


def _contains(client, recipe):
    return client.get(URL).get_json()["recipes"][recipe]["contains"]


def test_a_recipe_is_screened_once(auth_client, screened):
    _recipe(auth_client, "A", "50 g butter")
    _recipe(auth_client, "B", {"display": "1 cup rice", "note": "in milk"})

    first = auth_client.get(URL).get_json()
    assert len(screened) == 2
    assert auth_client.get(URL).get_json() == first
    assert len(screened) == 2


def test_only_what_changed_is_screened_again(auth_client, screened):
    recipe = _recipe(auth_client, "A", "200 g rice")
    _recipe(auth_client, "B", "50 g sugar")
    assert _contains(auth_client, recipe) == []
    screened.clear()

    auth_client.put(f"/api/v1/recipes/{recipe}", json=_body("A", "200 g butter"))

    assert _contains(auth_client, recipe) == ["Milk"]
    assert screened == [["200 g butter"]]


def test_an_edited_note_is_a_new_answer(auth_client):
    recipe = _recipe(auth_client, "A", {"display": "200 g rice", "note": "rinsed"})
    assert _contains(auth_client, recipe) == []

    auth_client.put(f"/api/v1/recipes/{recipe}", json=_body(
        "A", {"display": "200 g rice", "note": "cooked in milk"}))

    assert _contains(auth_client, recipe) == ["Milk"]


def test_optional_is_a_new_answer(auth_client):
    recipe = _recipe(auth_client, "A", "50 g peanuts")
    before = auth_client.get(URL).get_json()["recipes"][recipe]

    auth_client.put(f"/api/v1/recipes/{recipe}", json=_body(
        "A", {"display": "50 g peanuts", "note": "optional"}))
    after = auth_client.get(URL).get_json()["recipes"][recipe]

    assert before["contains"] and after != before


def test_an_edited_linked_recipe_is_a_new_answer_for_both(auth_client):
    base = _recipe(auth_client, "Base", "1 onion")
    sauce = _recipe(auth_client, "Sauce",
                    {"display": "1 batch base", "refRecipeId": base})
    pie = _recipe(auth_client, "Pie",
                  {"display": "1 batch sauce", "refRecipeId": sauce})
    assert _contains(auth_client, pie) == []

    auth_client.put(f"/api/v1/recipes/{base}", json=_body("Base", "50 g butter"))

    assert [_contains(auth_client, r) for r in (base, sauce, pie)] == [["Milk"]] * 3


def test_a_renamed_food_is_a_new_answer(auth_client):
    food = auth_client.post("/api/v1/foods", json={"name": "spread"}).get_json()
    recipe = _recipe(auth_client, "A", {"foodId": food["id"]})
    assert _contains(auth_client, recipe) == []

    auth_client.put(f"/api/v1/foods/{food['id']}", json={"name": "peanut butter"})

    assert _contains(auth_client, recipe) == ["Peanuts"]


@pytest.mark.parametrize("what", ["version", "allergens", "diets"])
def test_a_foodcore_update_is_a_new_answer(auth_client, screened, monkeypatch, what):
    recipe = _recipe(auth_client, "A", {"display": "1 cup rice", "note": "milk"})
    _contains(auth_client, recipe)
    kept = (fr._answers_under, fr._names_nothing_under)
    before = [cache.cache_info().misses for cache in kept]
    screened.clear()

    if what == "version":
        monkeypatch.setattr(foodcore, "__version__", "99.0")
    else:
        name = {"allergens": "allergen_ruleset", "diets": "dietary_ruleset"}[what]
        real = getattr(rules, name)

        class Newer:
            version = "newer"
        monkeypatch.setattr(rules, name, lambda *a: Newer if not a else real(*a))
    _contains(auth_client, recipe)

    assert len(screened) == 1
    # Nor is the answer for a line or a note an old one.
    assert all(cache.cache_info().misses > was
               for cache, was in zip(kept, before, strict=True))


def test_a_failure_is_not_kept(auth_client, monkeypatch):
    recipe = _recipe(auth_client, "A", "50 g butter")
    real = api._safety_tags
    monkeypatch.setattr(api, "_safety_tags", lambda safety: 1 / 0)
    assert auth_client.get(URL).get_json()["failed"] == [recipe]

    monkeypatch.setattr(api, "_safety_tags", real)
    assert _contains(auth_client, recipe) == ["Milk"]


def test_what_is_kept_has_a_limit(auth_client, screened, monkeypatch):
    monkeypatch.setattr(api, "_MAX_KNOWN_TAGS", 2)
    for name in "ABC":
        _recipe(auth_client, name, f"50 g butter {name}")
    auth_client.get(URL)
    assert len(api._known_tags) == 2
    # The last used stay.
    assert [key[1][0][0] for key in api._known_tags] == [
        "50 g butter B", "50 g butter C"]


def test_what_is_kept_has_a_limit_on_its_size_too(monkeypatch):
    monkeypatch.setattr(api, "_MAX_KNOWN_TEXT", 700)
    for n in range(3):
        api._known_or_new_tags(((f"{n} eggs", "beaten " * 40, False, ()),))
    assert [key[1][0][0] for key in api._known_tags] == ["1 eggs", "2 eggs"]

    # One that is too long on its own is answered, and not kept.
    tags = api._known_or_new_tags((("50 g butter", "soft " * 200, False, ()),))
    assert tags["contains"] == ["Milk"] and not api._known_tags


def test_an_answer_says_when_its_recipe_last_changed(auth_client):
    def listed(recipe):
        return next(row["updatedAt"] for row in auth_client.get(
            "/api/v1/recipes").get_json()["items"] if row["id"] == recipe)
    recipe = _recipe(auth_client, "A", "200 g rice")
    before = auth_client.get(URL).get_json()["recipes"][recipe]
    cursor = auth_client.get("/api/v1/ha/version").get_json()
    assert before["updatedAt"] == listed(recipe)

    # Only the lines: nothing else about the recipe is new.
    auth_client.put(f"/api/v1/recipes/{recipe}", json=_body("A", "50 g butter"))

    assert listed(recipe) > before["updatedAt"]
    assert auth_client.get("/api/v1/ha/version").get_json() != cursor
    assert auth_client.get(URL).get_json()["recipes"][recipe]["updatedAt"] \
        == listed(recipe)


def test_an_answer_says_that_it_rests_on_something_else(auth_client):
    food = auth_client.post("/api/v1/foods", json={"name": "spread"}).get_json()
    plain = _recipe(auth_client, "Plain", "1 onion")
    linked = _recipe(auth_client, "Linked",
                     {"display": "1 batch plain", "refRecipeId": plain})
    named = _recipe(auth_client, "Named", {"foodId": food["id"]})

    tags = auth_client.get(URL).get_json()["recipes"]

    assert {r: tags[r]["restsOnOthers"] for r in (plain, linked, named)} == {
        plain: False, linked: True, named: True}


def test_one_screening_at_a_time_and_nobody_waits_on_a_thread(
        auth_client, app, screened, monkeypatch):
    _recipe(auth_client, "A", "50 g butter")
    begun, go, real = threading.Event(), threading.Event(), fr.screen_lines
    rules_now = fr.screening_rules()

    def slow(lines):
        begun.set()
        assert go.wait(20)
        return real(lines)
    monkeypatch.setattr(fr, "screen_lines", slow)
    monkeypatch.setattr(fr, "screening_rules", lambda: rules_now)
    asking = {key: value for key, value in auth_client.environ_base.items()}
    got = []

    def ask():
        client = app.test_client()
        client.environ_base.update(asking)
        got.append(client.get(URL))
    first = threading.Thread(target=ask)
    first.start()
    try:
        assert begun.wait(20)
        for _ in range(8):
            res = auth_client.get(URL)
            assert (res.status_code, res.get_json()) == (202, {"status": "checking"})
    finally:
        go.set()
        first.join()

    assert got[0].status_code == 200 and len(screened) == 1
    assert auth_client.get(URL).get_json() == got[0].get_json()
    assert len(screened) == 1


def test_a_request_that_breaks_gives_up_its_turn(auth_client, app, monkeypatch):
    app.config["PROPAGATE_EXCEPTIONS"] = False
    monkeypatch.setattr(api, "_all_safety_tags", lambda: 1 / 0)
    assert auth_client.get(URL).status_code == 500
    monkeypatch.undo()
    assert auth_client.get(URL).status_code == 200


def test_what_was_asked_for_last_is_kept_longest(monkeypatch):
    monkeypatch.setattr(api, "_MAX_KNOWN_TAGS", 2)
    for text in ("50 g butter", "1 egg", "50 g butter", "200 g rice"):
        api._known_or_new_tags(((text, "", False, ()),))

    assert [key[1][0][0] for key in api._known_tags] == [
        "50 g butter", "200 g rice"]
