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
    ("1 cup flour plus 2 tbsp", None),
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
    assert units.annotate_weight(line) == line


def test_a_written_weight_is_scaled_too(ctx):
    assert units.weight_first("3/4 cup (150 g) sugar", 2) == \
        ("300 g", "sugar", "1 1/2 cups")


@pytest.mark.parametrize("line,factor,shown", [
    ("1/8 tsp salt", .5, ("0.4 g", "salt", "about 1/8 tsp")),
    ("2-3 tsp salt", 1, ("12\u201318 g", "salt", "2\u20133 tsp")),
    ("1 cup flour", 2, ("250 g", "flour", "2 cups"))])
def test_the_measure_agrees_with_the_weight(ctx, line, factor, shown):
    assert units.weight_first(line, factor) == shown


@pytest.mark.parametrize("line,pair", [
    ("1 cup zorblax", ("cup", "zorblax")), ("2 cloves garlic", ("clove", "garlic")),
    ("2 large eggs", ("item", "large eggs")), ("1 tsp kosher salt", ("tsp", "kosher salt")),
    ("2 dl cream", None),
    ("2 large eggs plus 1 large egg yolk", None), ("2 eggs and a yolk", None),
    ("1 inch ginger", None), ("1 bag spinach", None),
    ("1 cup (8 oz) zorblax", None),
    ("1 cup flour", None), ("1 pinch zorblax", None), ("1 can (400 g) zorblax", None),
    ("zorblax", None), ("3 zorblax", None), ("100 g zorblax", None)])
def test_what_is_worth_looking_up(ctx, line, pair):
    assert units.weight_to_find(line) == pair


@pytest.mark.parametrize("factor", [.1, .5, 1, 1.5, 3])
@pytest.mark.parametrize("line", [
    "1/8 tsp salt", "2 tbsp honey", "1-2 cups flour", "3/4 cup (150 g) sugar",
    "1 cup flour or 130 g", "250 ml milk", "2 large eggs", "3 cloves garlic", "1 stick butter",
    "1 tsp kosher salt"])
def test_a_converted_line_keeps_what_the_recipe_said(ctx, line, factor):
    _, food, measure = units.weight_first(line, factor, learned=lambda unit, food: 7.0)
    assert food and any(c.isdigit() for c in measure)
    unit = units.parse_line(line)["unit"]
    assert (unit in measure) if unit else measure.startswith("\u00d7")


@pytest.mark.parametrize("rest", ["onions & shallots", "eggs + yolk", "eggs/yolks",
                                  "eggs 1 yolk", "bags spinach"])
def test_a_count_of_more_than_one_food_has_no_weight(ctx, rest):
    assert units._shown_grams(f"2 {rest}", lambda unit, food: 50.0) is None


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
    monkeypatch.setattr(conversions, "_searcher", lambda: None)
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
    assert not ask(auth_client, url, row)["found"]
    pages += [{"title": "Zorblax", "content": "1 cup is 90 g", "url": f"https://{h}.example/z"}
              for h in "abc"]
    assert not ask(auth_client, url, row)["found"]          # remembered
    assert ask(auth_client, url, row, again=True)["found"]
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


# --- the household's own AI provider ------------------------------------------

class Searcher:
    """An AI provider that can search: answers ``text`` and cites ``cited``."""

    def __init__(self, text="One cup is 80 g.\nFOUND: 1 cup = 80 g",
                 cited=(("https://example.com/z", "1 cup (80 g)"),)):
        self.text, self.cited, self.asked = text, list(cited), []

    def search_web(self, system, prompt):
        self.asked.append(prompt)
        if isinstance(self.text, Exception):
            raise self.text
        return self.text, self.cited


@pytest.fixture()
def ai(edibl, monkeypatch):
    fake = Searcher()
    monkeypatch.setattr(conversions, "_searcher", lambda: fake)
    return fake


def ask(client, url, row, **more):
    return client.post(f"{url}/weights", json={"ingredientId": row, **more}).get_json()


def decide(client, url, status):
    found = view(client, url)["weightFound"]["id"]
    assert client.put(f"/api/v1/conversions/{found}", json={"status": status}).status_code == 200


def test_an_approved_find_is_the_standard_in_every_recipe(auth_client, recipe, ai, edibl):
    url, row = recipe("1 cup zorblax")
    other, _ = recipe("2 cups zorblax")
    assert ask(auth_client, url, row)["found"] and edibl.asked == []
    line = view(auth_client, url)
    assert line["weightFound"]["sourceUrl"] == "https://example.com/z"
    assert "weightText" not in line

    decide(auth_client, url, "confirmed")

    line = view(auth_client, other)
    assert (line["weightText"], line["weightSource"]) == ("160 g", "https://example.com/z")


def test_a_rejected_find_is_not_used_or_suggested_again(auth_client, recipe, ai):
    url, row = recipe()
    ask(auth_client, url, row)
    decide(auth_client, url, "rejected")
    line = view(auth_client, url)
    assert line["weightMissing"] and "weightFound" not in line and "weightText" not in line
    assert ask(auth_client, url, row) == {"found": False, "reason": "not_found"}
    assert len(ai.asked) == 1

    ai.text = "NOT FOUND"           # asked for again, nothing better: still rejected
    assert not ask(auth_client, url, row, again=True)["found"]
    ai.text = "FOUND: 1 cup = 90 g"
    ai.cited = [("https://example.org/z", "1 cup is 90 g")]
    assert not ask(auth_client, url, row)["found"]
    assert ask(auth_client, url, row, again=True)["found"]
    assert view(auth_client, url)["weightFound"]["grams"] == 90


@pytest.mark.parametrize("line,sent,text,cited,shown", [
    ("2 large eggs", "large eggs", "FOUND: 1 large egg = 50 g", "large egg: 50 g", ("100 g", "large eggs")),
    ("4 cloves garlic", "garlic", "FOUND: 3 cloves = 9 g", "3 cloves (9 g)", ("12 g", "garlic")),
    ("1 tsp Diamond Crystal kosher salt", "Diamond Crystal kosher salt",
     "FOUND: 1 tbsp = 8 g", "1 tablespoon = 8 g", ("2.7 g", "Diamond Crystal kosher salt"))])
def test_what_had_no_weight_can_get_one(auth_client, recipe, ai, line, sent, text, cited, shown):
    url, row = recipe(line)
    ai.text, ai.cited = text, [("https://example.com/z", cited)]
    assert ask(auth_client, url, row)["found"]
    assert f'"food": "{sent}"' in ai.asked[0]
    decide(auth_client, url, "confirmed")
    got = view(auth_client, url)
    assert (got["weightText"], got["weightFood"]) == shown


def test_an_egg_of_another_size_or_salt_of_another_brand_is_not_covered(auth_client, recipe, ai):
    url, row = recipe("2 large eggs")
    ai.text, ai.cited = "FOUND: 1 large egg = 50 g", [("https://example.com/z", "50 g")]
    ask(auth_client, url, row)
    decide(auth_client, url, "confirmed")
    small, _ = recipe("2 small eggs")
    assert "weightText" not in view(auth_client, small)


@pytest.mark.parametrize("text,cited", [
    ("NOT FOUND", []),
    ("FOUND: 1 cup = 80 g", []),                                        # no page
    ("FOUND: 1 cup = 80 g", [("https://example.com/z", "1 cup (180 g)")]),  # not its words
    ("FOUND: 1 cup = 80 g", [("javascript:alert(1)", "80 g")]),
    ("FOUND: 1 clove = 80 g", [("https://example.com/z", "80 g")]),     # another measure
    ("FOUND: 0 cup = 80 g", [("https://example.com/z", "80 g")]),
    ("About 80 g, I think.", [("https://example.com/z", "80 g")])])
def test_a_figure_without_a_page_that_says_it_is_dropped(auth_client, recipe, ai, text, cited):
    url, row = recipe()
    ai.text, ai.cited = text, cited
    assert ask(auth_client, url, row) == {"found": False, "reason": "not_found"}


def test_a_search_that_failed_is_tried_again_next_time(auth_client, recipe, ai, edibl):
    from app.services.ai.base import ProviderError
    url, row = recipe()
    ai.text, edibl.url = ProviderError("secret detail"), ""
    assert ask(auth_client, url, row) == {"found": False, "reason": "failed"}
    edibl.url = "http://edibl.test"         # connected, it is asked instead
    assert ask(auth_client, url, row)["found"] and len(edibl.asked) == 1


@pytest.mark.parametrize("approved,other", [
    ("2 fresh figs", "6 dried figs"), ("2 figs", "6 figs, dried"),
    ("1 carrot", "10 baby carrots"), ("4 mushrooms", "4 portobello mushrooms"),
    ("2 slices bacon", "2 slices cooked bacon"), ("1 sprig thyme", "1 sprig dried thyme"),
    ("1 large egg yolk", "2 large eggs plus 1 large egg yolk")])
def test_an_approved_weight_stays_with_its_own_food(ctx, approved, other):
    unit, food = units.weight_to_find(approved)
    kept = {(unit, conversions.weight_term(unit, food)): 50.0}

    def learned(unit, food):
        return kept.get((unit, conversions.weight_term(unit, food)))
    assert units.weight_first(approved, learned=learned)
    assert units.weight_first(other, learned=learned) is None


@pytest.mark.parametrize("a,b", [("2 large eggs", "1 large egg, beaten"),
                                 ("1 stick unsalted butter, softened", "2 sticks butter"),
                                 ("3 cloves garlic, minced", "1 clove garlic, minced")])
def test_the_same_thing_is_one_key(ctx, a, b):
    assert len({conversions.weight_term(*units.weight_to_find(x) or ("stick", units.parse_line(x)["rest"]))
                for x in (a, b)}) == 1


@pytest.mark.parametrize("unit,said,grams", [
    ("cup", "1 packed cup = 220 g", 220), ("tbsp", "1 level tablespoon = 8 grams", 8),
    ("cup", "1 1/2 cups = 180 g", 120), ("cup", "½ cup = 60 g", 120),
    ("clove", "1 medium garlic clove = 5 g", 5), ("item", "1 1/2 onions = 165 g", 110),
    ("item", "1 dozen eggs = 600 g", None), ("item", "1 cup egg = 240 g", None),
    ("clove", "1 cup garlic cloves = 136 g", None), ("clove", "2-3 cloves = 10 g", None)])
def test_what_the_page_measured(ctx, unit, said, grams):
    from app.services.ai.weight_search import search
    shown = said.rsplit("=", 1)[1]
    got = search(Searcher(f"FOUND: {said}", [("https://example.com/z", shown)]), unit, "food")
    assert got == (grams and (pytest.approx(grams), "https://example.com/z"))


def test_a_number_that_counts_something_else_is_no_proof(ctx):
    from app.services.ai.weight_search import search
    page = [("https://example.com/z", "1 cup has 80 calories")]
    assert search(Searcher(cited=page), "cup", "zorblax") is None


def test_an_import_does_not_bring_a_rejected_weight_back(app, auth_client, recipe, ai, monkeypatch):
    from app.models import Recipe
    url, row = recipe()
    ask(auth_client, url, row)
    decide(auth_client, url, "rejected")
    monkeypatch.setattr(conversions.websearch, "enabled", lambda settings=None: True)
    monkeypatch.setattr(conversions.websearch, "web_search", lambda *a, **k: [
        {"content": "it is 5 g", "url": f"https://{h}.example/z"} for h in "abc"])
    with app.app_context():
        gid = db.session.get(Recipe, url.rsplit("/", 1)[1]).group_id
        assert conversions.learn_for_lines(["2 tbsp zorblax"], gid) == 0
        assert conversions.learn("tbsp", "zorblax", gid).status == "rejected"
    assert "weightText" not in view(auth_client, url)


def test_a_decision_made_during_a_search_stands(app, auth_client, recipe, ai, monkeypatch):
    from app.models import Recipe
    url, row = recipe()
    with app.app_context():
        gid = db.session.get(Recipe, url.rsplit("/", 1)[1]).group_id

    class Slow(Searcher):
        def search_web(self, *a):       # another tab finds one and it is rejected
            db.session.add(UnitConversion(unit="cup", food_term="zorblax", grams_per_unit=70,
                                          status="rejected", group_id=gid))
            db.session.commit()
            return super().search_web(*a)
    slow = Slow()
    monkeypatch.setattr(conversions, "_searcher", lambda: slow)
    assert ask(auth_client, url, row) == {"found": False, "reason": "not_found"}
    assert "weightFound" not in view(auth_client, url)


def test_rejecting_a_cup_rejects_the_spoon_of_that_household_only(app, auth_client, recipe, ai):
    from app.models import Group, Recipe
    url, row = recipe()
    with app.app_context():
        gid = db.session.get(Recipe, url.rsplit("/", 1)[1]).group_id
        other = Group(name="Other")
        db.session.add(other)
        db.session.flush()
        for g, unit in ((gid, "cup"), (gid, "tbsp"), (other.id, "cup")):
            db.session.add(UnitConversion(unit=unit, food_term="zorblax", grams_per_unit=9,
                                          status="confirmed", group_id=g))
        db.session.commit()
    rows = auth_client.get("/api/v1/conversions").get_json()
    auth_client.put(f"/api/v1/conversions/{rows[0]['id']}", json={"status": "rejected"})
    assert "weightText" not in view(auth_client, url)
    with app.app_context():
        assert sorted(r.status for r in db.session.query(UnitConversion)) == [
            "confirmed", "rejected", "rejected"]


def test_what_waits_for_a_decision_is_listed_first(app, auth_client, recipe):
    from app.models import Recipe
    url, _ = recipe()
    with app.app_context():
        gid = db.session.get(Recipe, url.rsplit("/", 1)[1]).group_id
        for food, status in (("a", "rejected"), ("b", "confirmed"), ("c", "pending")):
            db.session.add(UnitConversion(unit="cup", food_term=food, grams_per_unit=9,
                                          status=status, group_id=gid))
        db.session.commit()
    assert [r["status"] for r in auth_client.get("/api/v1/conversions").get_json()] == [
        "pending", "confirmed", "rejected"]


def _claude(content, stop="end_turn"):
    from anthropic.types import Message
    return Message.model_validate({
        "id": "m", "type": "message", "role": "assistant", "model": "x", "content": content,
        "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})


class _Client:
    """The SDK's shape as far as search_web uses it."""

    def __init__(self, answer):
        self.sent, self.options = {}, {}

        def create(**kwargs):
            self.sent = kwargs
            return answer
        self.messages = self.responses = type("R", (), {"create": staticmethod(create)})

    def with_options(self, **kwargs):
        self.options = kwargs
        return self


def test_claude_searches_and_cites(ctx):
    from app.services.ai.base import ProviderError
    from app.services.ai.claude import ClaudeProvider
    from app.services.ai.weight_search import search
    page = {"type": "web_search_result_location", "url": "https://example.com/z", "title": "Z",
            "encrypted_index": "e", "cited_text": "1 cup (80 g)"}
    results = {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "content": []}
    provider = ClaudeProvider()
    provider._client = _Client(_claude([
        results, {"type": "text", "text": "One cup is 80 g.", "citations": [page]},
        {"type": "text", "text": "\nFOUND: 1 cup = 80 g"}]))
    assert search(provider, "cup", "zorblax") == (80, "https://example.com/z")
    assert provider._client.sent["tools"][0]["type"] == "web_search_20250305"
    assert provider._client.options["max_retries"] == 0

    results["content"] = {"type": "web_search_tool_result_error", "error_code": "unavailable"}
    for broken in (_claude([results]), _claude([], "pause_turn"),
                   _claude([], "max_tokens")):
        provider._client = _Client(broken)
        with pytest.raises(ProviderError):
            search(provider, "cup", "zorblax")


def test_openai_searches_and_cites(ctx):
    from openai.types.responses import Response

    from app.services.ai.base import ProviderError
    from app.services.ai.openai import OpenAIProvider
    from app.services.ai.weight_search import search
    text = "One cup is 80 g (example.com).\nFOUND: 1 cup = 80 g"

    def answer(status="completed"):
        return Response.model_validate({
            "id": "r", "object": "response", "created_at": 1, "model": "x", "status": status,
            "parallel_tool_calls": True, "tool_choice": "required", "tools": [], "output": [{
                "id": "m", "type": "message", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": [{
                    "type": "url_citation", "url": "https://example.com/z", "title": "Z",
                    "start_index": 17, "end_index": 30}]}]}]})
    provider = OpenAIProvider()
    provider._client = _Client(answer())
    assert search(provider, "cup", "zorblax") == (80, "https://example.com/z")
    sent = provider._client.sent
    assert sent["tools"][0]["type"] == "web_search"
    assert (sent["tool_choice"], sent["store"]) == ("required", False)
    assert provider._client.options["max_retries"] == 0
    provider._client = _Client(answer("incomplete"))
    with pytest.raises(ProviderError):
        search(provider, "cup", "zorblax")


def test_only_openai_itself_is_asked_to_search(ctx):
    from app.services.ai.openai import OpenAIProvider
    provider = OpenAIProvider()
    provider.api_key, provider.base_url = "k", None
    assert provider.can_search()
    provider.base_url = "http://gateway.lan/v1"
    assert not provider.can_search()
