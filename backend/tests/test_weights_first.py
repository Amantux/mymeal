"""Weights on: every line that can have a weight has one, it comes first, and the
ones nobody knows are looked up."""
import httpx
import pytest

from app.extensions import db
from app.models import User
from app.models.unit_conversion import UnitConversion
from app.services import conversions, units
from app.services.edibl import EdiblClient

# As a person pasted it, 2026-12-30: salt, cinnamon and dark molasses had no weight.
RECIPE = {
    "150 g (3/4 cup firmly packed) sugar": None,        # written by weight already
    "1 tsp baking soda": ("4.6 g", "baking soda"),
    "1/2 tsp salt": ("3 g", "salt"),
    "1 tbsp ground ginger": ("5.2 g", "ground ginger"),
    "1 tbsp ground Ceylon cinnamon": ("7.8 g", "ground Ceylon cinnamon"),
    "1/2 cup dark molasses (not light or backstrap)":
        ("168 g", "dark molasses (not light or backstrap)"),
    "1 large egg": None,
}


@pytest.fixture()
def ctx(app):
    with app.app_context():
        yield


@pytest.mark.parametrize("line", RECIPE)
def test_the_recipe_that_was_reported(ctx, line):
    shown = units.weight_first(line)
    assert (shown and shown[:2]) == RECIPE[line]


@pytest.mark.parametrize("line,shown", [
    ("1 tsp cinnamon", ("2.6 g", "cinnamon")),          # by the spoon it is ground
    ("1/4 tsp salt", ("1.5 g", "salt")),                # not "2 g"
    ("1-2 tsp salt", ("6\u201312 g", "salt")),
    # The author's own figure beats ours, and is said once.
    ("3/4 cup (150 g) sugar", ("150 g", "sugar")),
    ("1 cup / 120 g flour", ("120 g", "flour")),
    ("1 cup flour (130 g)", ("130 g", "flour")),
    ("1 cup flour or 130 g", ("130 g", "flour")),
    ("1 cup flour (130 g), sifted", ("130 g", "flour, sifted")),
    # A weight that is another food's, a range's, or not plainly one: no figure of ours.
    ("1 cup sugar or 100 g honey", None),
    ("1-2 cups (120-240 g) flour", None),
    ("1-2 cups (150 g) sugar", None),
    ("1 cup (8 ounces/225 g) butter", None),
    ("8 oz butter", None),
    ("About 1 tsp salt", None),
])
def test_the_weight_and_the_food(ctx, line, shown):
    got = units.weight_first(line)
    assert (got and got[:2]) == shown


@pytest.mark.parametrize("line", [
    "1 cup cinnamon sugar", "1 cup cinnamon rolls", "1 cup molasses cookies",
    "1 cup pomegranate molasses"])
def test_only_a_variety_borrows_a_weight(ctx, line):
    assert units._weighs_as(units.parse_line(line)["rest"]) is None


@pytest.mark.parametrize("line", ["1 tsp kosher salt", "1 tsp coarse sea salt",
                                  "1 tsp flaky salt", "1 tsp salt (kosher)",
                                  "1 tsp salt, preferably kosher",
                                  "1 tbsp Diamond Crystal salt"])
def test_a_salt_that_depends_on_the_brand_shows_no_weight(ctx, line):
    assert units.weight_first(line) is None
    assert units.weight_to_find(line) is None
    assert units.annotate_weight(line) == line


def test_a_written_weight_is_scaled_too(ctx):
    assert units.weight_first("3/4 cup (150 g) sugar", 2) == \
        ("300 g", "sugar", "1 1/2 cups")


@pytest.mark.parametrize("line,factor,shown", [
    ("1/8 tsp salt", .5, ("0.4 g", "salt", "")),     # the line says "About 1/8 tsp"
    ("2-3 tsp salt", 1, ("12\u201318 g", "salt", "2\u20133 tsp")),
    ("1 cup flour", 2, ("250 g", "flour", "2 cups"))])
def test_the_measure_agrees_with_the_weight(ctx, line, factor, shown):
    assert units.weight_first(line, factor) == shown


@pytest.mark.parametrize("line,pair", [
    ("1 cup zorblax", ("cup", "zorblax")), ("2 cloves garlic", None),
    ("1 cup (8 oz) zorblax", None),
    ("1 cup flour", None), ("1 pinch zorblax", None), ("1 can (400 g) zorblax", None),
    ("zorblax", None), ("3 zorblax", None), ("100 g zorblax", None)])
def test_what_is_worth_looking_up(ctx, line, pair):
    assert units.weight_to_find(line) == pair


# --- looking one up -----------------------------------------------------------

def answer(grams=80, unit="cup", web="ok", url="https://example.com/z", caution=()):
    measures = [] if grams is None else [{
        "amount": 1, "unit": unit, "grams": grams, "caution": list(caution),
        "sources": ["s1"]}]
    return {"measures": measures, "weights": [], "status": {"web": {"status": web}},
            "sources": [{"id": "s1", "kind": "web", "url": url}]}


@pytest.fixture()
def edibl(monkeypatch):
    """A companion Edibl. ``edibl.say`` is its next answer, ``asked`` what it was sent."""
    class Fake:
        say, code, asked, url = answer(), 200, [], "http://edibl.test"

    fake = Fake()
    fake.asked = []

    def post(url, json=None, **_):
        fake.asked.append((url, json))
        return httpx.Response(fake.code, json=fake.say, request=httpx.Request("POST", url))
    monkeypatch.setattr("app.services.edibl.httpx.post", post)
    monkeypatch.setattr("app.services.ai.url_guard.llm_url_ok", lambda url: (True, None))
    monkeypatch.setattr(EdiblClient, "from_settings",
                        classmethod(lambda cls, settings=None: cls(fake.url, "")))
    monkeypatch.setattr(conversions.websearch, "enabled", lambda settings=None: False)
    return fake


@pytest.fixture()
def recipe(auth_client):
    def make(line="1 cup zorblax"):
        got = auth_client.post("/api/v1/recipes", json={
            "name": "R", "servings": 2, "ingredients": [{"display": line}]}).get_json()
        return f"/api/v1/recipes/{got['id']}", got["ingredients"][0]["id"]
    return make


def view(client, url):
    return client.get(f"{url}?units=weight").get_json()["ingredients"][0]


def test_a_missing_weight_is_found_and_waits_to_be_accepted(auth_client, recipe, edibl):
    url, row = recipe("2 cups zorblax")
    assert view(auth_client, url)["weightMissing"] is True

    got = auth_client.post(f"{url}/weights", json={"ingredientId": row}).get_json()

    assert got == {"found": True, "reason": ""}
    assert edibl.asked == [("http://edibl.test/api/v1/products/lookup",
                            {"name": "zorblax", "web": True})]
    line = view(auth_client, url)
    assert "weightText" not in line             # not used until somebody says so
    found = line["weightFound"]
    assert (found["grams"], found["sourceUrl"]) == (80, "https://example.com/z")

    auth_client.put(f"/api/v1/conversions/{found['id']}", json={"status": "confirmed"})
    line = view(auth_client, url)
    assert (line["weightText"], line["weightFood"]) == ("160 g", "zorblax")
    assert "weightMissing" not in line


def test_a_spoon_from_the_page_answers_for_a_cup(auth_client, recipe, edibl):
    url, row = recipe()
    edibl.say = answer(5, "tbsp")
    auth_client.post(f"{url}/weights", json={"ingredientId": row})
    assert view(auth_client, url)["weightFound"]["grams"] == pytest.approx(80, rel=.01)


def test_a_figure_edibl_doubts_is_not_offered(auth_client, recipe, edibl):
    url, row = recipe()
    edibl.say = answer(200, caution=["sources disagree"])
    got = auth_client.post(f"{url}/weights", json={"ingredientId": row}).get_json()
    assert got == {"found": False, "reason": "not_found"}


def test_dried_and_fresh_do_not_share_a_weight(auth_client, recipe, edibl):
    dried, row = recipe("1 tbsp dried zorblax")
    fresh, _ = recipe("1 tbsp fresh zorblax")
    cup, _ = recipe("1 cup zorblax, dried")
    edibl.say = answer(5, "tbsp")
    auth_client.post(f"{dried}/weights", json={"ingredientId": row})
    assert edibl.asked[0][1]["name"] == "dried zorblax"
    found = view(auth_client, dried)["weightFound"]["id"]
    auth_client.put(f"/api/v1/conversions/{found}", json={"status": "confirmed"})
    assert view(auth_client, dried)["weightText"] == "5 g"
    assert view(auth_client, fresh)["weightMissing"] is True
    assert "weightFound" not in view(auth_client, fresh)
    assert view(auth_client, cup)["weightText"] == "80 g"       # the same food by the cup


def test_a_find_that_was_thrown_away_does_not_come_back(auth_client, recipe, edibl):
    url, row = recipe()
    auth_client.post(f"{url}/weights", json={"ingredientId": row})
    auth_client.delete(f"/api/v1/conversions/{view(auth_client, url)['weightFound']['id']}")
    got = auth_client.post(f"{url}/weights", json={"ingredientId": row}).get_json()
    assert got == {"found": False, "reason": "not_found"}
    assert len(edibl.asked) == 1


def test_a_search_that_found_nothing_is_not_paid_for_twice(auth_client, recipe, edibl):
    url, row = recipe()
    edibl.say = answer(None, web="empty")
    for _ in range(2):
        got = auth_client.post(f"{url}/weights", json={"ingredientId": row}).get_json()
        assert got == {"found": False, "reason": "not_found"}
    assert len(edibl.asked) == 1
    auth_client.post(f"{url}/weights", json={"ingredientId": row, "again": True})
    assert len(edibl.asked) == 2


@pytest.mark.parametrize("code,say,reason", [
    (429, {}, "busy"), (404, {}, "failed"), (200, [], "failed"),
    (200, {"measures": "x", "status": 3}, "failed"),
    (200, answer(None, web="skipped"), "failed")])
def test_an_edibl_that_could_not_look_is_asked_again(auth_client, recipe, edibl, code, say, reason):
    url, row = recipe()
    edibl.code, edibl.say = code, say
    for _ in range(2):
        got = auth_client.post(f"{url}/weights", json={"ingredientId": row}).get_json()
        assert got == {"found": False, "reason": reason}
    assert len(edibl.asked) == 2


@pytest.mark.parametrize("grams", [0, -4, 9e9, True, "80", None])
def test_a_figure_that_cannot_be_a_weight_is_dropped(auth_client, recipe, edibl, grams):
    url, row = recipe()
    edibl.say = answer()
    edibl.say["measures"][0]["grams"] = grams
    got = auth_client.post(f"{url}/weights", json={"ingredientId": row}).get_json()
    assert got["found"] is False


def test_a_link_that_is_not_a_page_is_dropped(auth_client, recipe, edibl):
    url, row = recipe()
    edibl.say = answer(url="javascript:alert(1)")
    auth_client.post(f"{url}/weights", json={"ingredientId": row})
    assert view(auth_client, url)["weightFound"]["sourceUrl"] == ""


def test_an_amount_that_cannot_be_one_is_dropped(auth_client, recipe, edibl):
    url, row = recipe()
    edibl.say = answer()
    edibl.say["measures"][0]["amount"] = 10 ** 400
    got = auth_client.post(f"{url}/weights", json={"ingredientId": row}).get_json()
    assert got["found"] is False


def test_without_edibl_the_apps_own_search_is_used(auth_client, recipe, edibl, monkeypatch):
    """Three sites that agree are enough for an import; here a person still decides."""
    url, row = recipe()
    edibl.url = ""
    assert auth_client.post(f"{url}/weights", json={"ingredientId": row}).get_json() == {
        "found": False, "reason": "no_search"}
    pages = []
    monkeypatch.setattr(conversions.websearch, "enabled", lambda settings=None: True)
    monkeypatch.setattr(conversions.websearch, "web_search", lambda *a, **k: pages)
    # An empty answer may be a search that failed, so it is not remembered.
    assert not auth_client.post(f"{url}/weights", json={"ingredientId": row}).get_json()["found"]
    pages += [{"title": "Zorblax", "content": "1 cup is 90 g", "url": f"https://{h}.example/z"}
              for h in "abc"]
    assert auth_client.post(f"{url}/weights", json={"ingredientId": row}).get_json()["found"]
    line = view(auth_client, url)
    assert line["weightFound"]["grams"] == 90 and "weightText" not in line
    assert edibl.asked == []


def test_another_households_recipe_is_not_found(app, auth_client, recipe, edibl):
    from app.models import Group, Recipe
    url, row = recipe()
    with app.app_context():
        other = Group(name="Other")
        db.session.add(other)
        db.session.flush()
        db.session.get(Recipe, url.rsplit("/", 1)[1]).group_id = other.id
        db.session.commit()
    assert auth_client.post(f"{url}/weights", json={"ingredientId": row}).status_code == 404
    assert edibl.asked == []


def test_a_weight_found_by_another_household_is_not_shown(app, auth_client, recipe, edibl):
    from app.models import Group
    url, _ = recipe()
    with app.app_context():
        other = Group(name="Other")
        db.session.add(other)
        db.session.flush()
        assert db.session.query(User).first().group_id != other.id
        db.session.add(UnitConversion(unit="cup", food_term="zorblax", grams_per_unit=80,
                                      status="pending", group_id=other.id))
        db.session.commit()
    assert "weightFound" not in view(auth_client, url)
