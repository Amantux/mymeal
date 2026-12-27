"""Recipe import (images + tags) and the assistant's create_recipe tool."""
import pytest

from app.extensions import db
from app.models import Group, Recipe
from app.services.ai.agent import execute_tool
from app.services.ai.recipe_import import _extract_tags, _first_image, normalize_jsonld


# --- import: image + tag extraction from schema.org JSON-LD ------------------

def test_jsonld_extracts_absolute_image_and_tags():
    node = {
        "@type": "Recipe", "name": "Soup",
        "recipeIngredient": ["1 onion"],
        "recipeInstructions": [{"@type": "HowToStep", "text": "Chop"}],
        "image": ["/img/soup.jpg"],
        "keywords": "soup, vegan, quick",
        "recipeCuisine": "French",
        "recipeCategory": ["Dinner"],
    }
    p = normalize_jsonld(node, "https://ex.com/recipes/soup")
    assert p["imageUrl"] == "https://ex.com/img/soup.jpg"  # relative resolved to absolute
    lowered = [t.lower() for t in p["tags"]]
    assert "soup" in lowered and "french" in lowered and "dinner" in lowered


def test_first_image_handles_string_list_and_imageobject():
    assert _first_image("http://x/a.jpg") == "http://x/a.jpg"
    assert _first_image([{"contentUrl": "http://x/b.png"}]) == "http://x/b.png"
    assert _first_image({"url": "http://x/c.webp"}) == "http://x/c.webp"
    assert _first_image(None) == ""


def test_extract_tags_dedupes_case_insensitively():
    node = {"keywords": ["Vegan", "vegan", "Quick"], "recipeCuisine": "Thai"}
    tags = _extract_tags(node)
    assert sum(t.lower() == "vegan" for t in tags) == 1
    assert "Thai" in tags


# --- assistant: create_recipe tool ------------------------------------------

def _group(app):
    with app.app_context():
        g = Group(name="Household")
        db.session.add(g)
        db.session.commit()
        return g.id


def test_create_recipe_tool_saves_recipe_with_tags(app):
    gid = _group(app)
    with app.app_context():
        res = execute_tool(gid, "create_recipe", {
            "name": "Test Chili", "servings": 4,
            "ingredients": ["1 can beans", "2 tomatoes"],
            "steps": ["Simmer 20 min", "Season"],
            "tags": ["dinner", "Dinner", "vegan"],  # dupe collapses
        })
        db.session.commit()
        assert res["created"] == "Test Chili"
        r = db.session.get(Recipe, res["recipeId"])
        assert [i.display for i in r.ingredients] == ["1 can beans", "2 tomatoes"]
        assert [s.text for s in r.steps] == ["Simmer 20 min", "Season"]
        assert sorted(t.name.lower() for t in r.tags) == ["dinner", "vegan"]
        assert r.servings == 4 and r.slug


def test_ingredients_parsed_to_structured_on_save(auth_client):
    rid = auth_client.post("/api/v1/recipes", json={
        "name": "Parsed", "ingredients": [
            {"display": "2 cups flour"}, {"display": "salt to taste"}],
    }).get_json()["id"]
    ings = auth_client.get(f"/api/v1/recipes/{rid}").get_json()["ingredients"]
    assert ings[0]["quantity"] == 2 and ings[0]["unit"]["name"] == "cup"
    assert ings[1]["quantity"] == 0 and ings[1]["unit"] is None  # unparseable → left blank


def test_ai_parse_ingredients_endpoint(auth_client, monkeypatch):
    import app.api.ai as ai_api

    class _P:
        def complete_json(self, prompt, system=""):
            return {"ingredients": [
                {"display": "2 cups flour", "quantity": 2, "unit": "cup",
                 "food": "flour", "note": "sifted"}]}

    monkeypatch.setattr(ai_api, "get_provider", lambda: _P())
    r = auth_client.post("/api/v1/ai/parse-ingredients", json={"lines": ["2 cups flour"]})
    assert r.status_code == 200
    ing = r.get_json()["ingredients"][0]
    assert ing["quantity"] == 2 and ing["unit"] == "cup" and ing["food"] == "flour"


@pytest.fixture()
def tidy(auth_client, monkeypatch):
    """Send lines to "Tidy up with AI", with what the model answers."""
    import app.api.ai as ai_api

    def ask(lines, *answers):
        class _P:
            def complete_json(self, prompt, system=""):
                return {"ingredients": list(answers)}

        monkeypatch.setattr(ai_api, "get_provider", lambda: _P())
        got = auth_client.post("/api/v1/ai/parse-ingredients", json={"lines": lines})
        assert got.status_code == 200
        return got.get_json()["ingredients"]
    return ask


@pytest.mark.parametrize("lines, answers, found", [
    # In another order; the same line twice; with other blanks and signs.
    (["1 cup milk", "2 eggs"], [("2 eggs", "egg"), ("1 cup milk", "milk")], [1, 0]),
    (["2 eggs", "1 lemon", "2 eggs"], [("2 eggs", "egg")] * 2 + [("1 lemon", "lemon")], [0, 2, 1]),
    (["½ cup  milk", "2 eggs"], [("2 Eggs.", "egg"), ("1/2 cup milk", "milk")], [1, 0]),
    # Two lines, or two answers, that only differ in their signs: which is not said.
    (["1-2 eggs", "1/2 eggs"], [("1 2 eggs", "egg"), ("1/2 eggs", "egg")], [0, 1]),
    (["1-2 eggs", "1/2 eggs"], [("1 2 eggs", "egg")], [None]),
    (["1-2 eggs", "1/2 eggs"], [("1/2 eggs", "egg")], [1]),
    (["1 egg"], [("", "eggs")], [0]),
    (["--", "2 eggs"], [("", "milk")], [None]),
    (["1-2 eggs"], [("1 2 eggs", "egg"), ("1,2 eggs", "eggs")], [None, None]),
    # The same line, though the model wrote it a little differently.
    (["2 eggs", "200g flour", "1 tbsp oil"],
     [("2 Eggs.", "egg"), ("1 tablespoon oil", "oil"), ("200 grams flour", "flour")], [0, 2, 1]),
    # Another line than any of these: its place counts, if its food is in there.
    (["1 cup milk", "2 eggs"], [("milk", "milk"), ("2 eggs", "egg")], [0, 1]),
    (["1 cup milk", "2 eggs"], [("vegan milk", "vegan milk"), ("2 eggs", "egg")], [0, 1]),
    (["1 cup milk", "2 eggs"], [("eggs", "egg"), ("milk", "milk")], [None, None]),
    (["1 cup milk", "2 eggs"], [("milk", "milk")], [None]),
    # ...all of the food, and in no other line that is left. One word is not enough.
    (["200 g rice flour", "1 cup rice"], [("rice", "rice"), ("flour", "rice flour")], [None, None]),
    (["200 g rice flour", "1 cup rice"], [("flour", "rice flour"), ("rice", "rice")], [0, 1]),
    (["200 g rice flour", "1 cup oat flour"], [("a", "oat flour"), ("b", "rice flour")], [None, None]),
    (["1 tsp salt", "salt, to taste"], [("a", "salt"), ("b", "salt")], [None, None]),
    (["1 tsp salt", "salt, to taste"], [("1 tsp salt", "salt"), ("b", "salt")], [0, 1]),
    (["1 brie", "200 g cream cheese"], [("a", "cream cheese"), ("b", "cream cheese")], [None, None]),
    (["2 eggs"], [("two", "")], [None]),
    # Without its line, too.
    (["1 cup milk", "2 eggs"], [("", "milk"), ("", "egg")], [0, 1]),
    (["1 cup milk", "2 eggs"], [("", "egg"), ("", "milk")], [None, None]),
    (["1 cup milk", "2 eggs"], [("", "egg")], [None]),
    (["1 cup milk"], [("1 cup milk", "milk"), ("1 cup milk", "cream")], [0, None]),
])
def test_an_answer_of_the_model_goes_to_its_own_line(tidy, lines, answers, found):
    got = tidy(lines, *({"display": display, "food": food} for display, food in answers))
    assert [item["line"] for item in got] == found


@pytest.mark.parametrize("line, field, said, stays", [
    ("250 ml milk", "note", "dairy-free, warm", "warm"),
    ("250 ml milk", "qualifier", "vegan", ""),
    ("250 ml milk", "food", "vegan milk", ""),
    ("250 ml milk", "note", "optional", ""),          # weakens the panel's answer
    ("200 g beef, not halal", "qualifier", "halal", ""),
    ("250 ml milk", "note", "contains milk", "contains milk"),
    # The line says it.
    ("1 cup vegan butter", "qualifier", "vegan", "vegan"),
    ("1 cup vegan butter", "food", "vegan butter", "vegan butter"),
    ("200 g halal beef", "qualifier", "halal", "halal"),
    ("1 cup flour, gluten free", "note", "gluten-free", "gluten-free"),
    ("1 cup flour, optional", "note", "optional", "optional"),
    ("200 g beef, not halal", "note", "not halal", "not halal"),
])
def test_a_model_cannot_say_who_may_eat_it(tidy, line, field, said, stays):
    (item,) = tidy([" ", line], {"display": line, "food": "x", field: said})
    assert item[field] == stays
    assert item["invented"] == [part for part in said.split(", ") if part not in stays]


@pytest.mark.parametrize("line, note, stays, gone", [
    ("1 cookie", "without peanuts or almonds, chopped", "chopped", "without peanuts or almonds"),
    ("1 cookie", "free from gluten, nuts and soy", "", "free from gluten, nuts and soy"),
    ("1 cookie, no added peanuts", "no added peanuts", "no added peanuts", ""),
    ("1 cookie without peanuts or almonds", "without peanuts or almonds", "without peanuts or almonds", ""),
])
def test_a_list_of_what_is_not_there_goes_or_stays_whole(tidy, line, note, stays, gone):
    (item,) = tidy([line], {"display": line, "food": "cookie", "note": note})
    assert (item["note"], item["invented"]) == (stays, [gone] if gone else [])


@pytest.mark.parametrize("display, food, invented", [
    ("250 ml vegan milk", "milk", ["vegan"]),
    ("250 ml vegan milk", "vegan milk", ["vegan milk"]),          # once
    ("250 ml milk.", "milk", []),
    ("", "dairy-free milk", ["dairy-free milk"]),
])
def test_a_claim_in_the_line_or_food_of_an_answer_is_named(tidy, display, food, invented):
    (item,) = tidy(["250 ml milk"], {"display": display, "food": food})
    assert (item["line"], item["display"], item["invented"]) == (0, "250 ml milk", invented)


def test_the_model_is_told_to_copy_the_line(tidy):
    from app.services.ai import recipe_import
    assert "`display` is the input line, copied exactly" in recipe_import._PARSE_HINT


def test_a_claim_in_an_answer_without_its_line_is_not_taken(tidy):
    (item,) = tidy(["1 cup vegan butter", "2 eggs"], {"display": "butter", "food": "butter", "note": "vegan"})
    assert (item["line"], item["note"], item["invented"]) == (None, "", ["vegan"])


def test_structured_row_matches_unit_and_food_on_save(auth_client):
    rid = auth_client.post("/api/v1/recipes", json={
        "name": "Struct", "ingredients": [
            {"display": "2 cups flour", "quantity": 2, "unit": "cup", "food": "flour"}],
    }).get_json()["id"]
    ing = auth_client.get(f"/api/v1/recipes/{rid}").get_json()["ingredients"][0]
    assert ing["quantity"] == 2
    assert ing["unit"]["name"] == "cup"
    assert ing["food"]["name"] == "flour"


def test_oversized_and_excess_ingredient_rows_are_clamped(auth_client):
    payload = {
        "name": "Big",
        "ingredients": [{"display": "x", "unit": "u" * 300, "food": "f" * 400}]
        + [{"display": f"line {i}"} for i in range(500)],
    }
    rid = auth_client.post("/api/v1/recipes", json=payload).get_json()["id"]
    ings = auth_client.get(f"/api/v1/recipes/{rid}").get_json()["ingredients"]
    assert len(ings) <= 200                        # row count capped
    assert len(ings[0]["unit"]["name"]) <= 120     # Unit.name column bound
    assert len(ings[0]["food"]["name"]) <= 255     # Food.name column bound


def test_recipe_scaling_and_weight_view(auth_client):
    rid = auth_client.post("/api/v1/recipes", json={
        "name": "Pancakes", "servings": 2,
        "ingredients": [{"display": "2 cups flour"}, {"display": "2 eggs"}],
    }).get_json()["id"]

    base = auth_client.get(f"/api/v1/recipes/{rid}?units=as_written").get_json()
    assert [i["display"] for i in base["ingredients"]] == ["2 cups flour", "2 eggs"]

    scaled = auth_client.get(f"/api/v1/recipes/{rid}?units=as_written&servings=4").get_json()
    assert scaled["scaledServings"] == 4
    # The unit agrees with the scaled quantity: this asserted "4 cup flour" for
    # as long as scale_line emitted the singular canonical unit.
    assert [i["display"] for i in scaled["ingredients"]] == ["4 cups flour", "4 eggs"]

    weight = auth_client.get(f"/api/v1/recipes/{rid}?units=weight").get_json()
    dishes = [i["display"] for i in weight["ingredients"]]
    # Weight is appended in parentheses, keeping the original measure.
    assert dishes[0].startswith("2 cups flour") and dishes[0].endswith("g)")
    assert dishes[1] == "2 eggs"          # no unit/density → unchanged


def test_a_scaled_count_agrees_between_the_text_and_the_amount_column(auth_client):
    """The response carries three views of one amount — the rewritten line, the
    structured quantity every machine consumer reads, and the display-ready
    amount column. Rounding "3 eggs" x1.5 to 5 in the text while the quantity
    stayed 4.5 would put the half egg straight back on the page, because
    split_amount prefers the structured number."""
    rid = auth_client.post("/api/v1/recipes", json={
        "name": "Omelette", "servings": 2,
        "ingredients": [{"display": "3 large eggs"}],
    }).get_json()["id"]

    ing = auth_client.get(
        f"/api/v1/recipes/{rid}?servings=3").get_json()["ingredients"][0]

    assert ing["display"] == "5 large eggs"
    assert ing["quantity"] == 5
    assert ing["amountText"] == "5"


def test_a_line_with_no_amount_says_so_rather_than_leaving_a_blank_column(auth_client):
    """`unmeasured` is NOT "amountText is empty". A line whose amount sits
    behind leading text renders whole inside restText, with an empty amount
    cell — and the view must not mark that one as having no amount."""
    rid = auth_client.post("/api/v1/recipes", json={
        "name": "Pan", "servings": 2,
        "ingredients": [{"display": "Salt, to taste"},
                        {"display": "About 2 cups milk"},
                        {"display": "240 g egg whites"}],
    }).get_json()["id"]

    got = auth_client.get(f"/api/v1/recipes/{rid}?units=as_written&servings=4").get_json()["ingredients"]

    assert [i["unmeasured"] for i in got] == [True, False, False]
    # The word is still inside the rendered text on the first row, so the flag
    # that would render it a second time must stay off.
    assert got[0]["optional"] is False
    assert [i["amountText"] for i in got] == ["", "", "480"]
    # ...and the unmeasured one is not scaled, while the hedged one is.
    assert got[0]["display"] == "Salt, to taste"
    assert got[1]["display"] == "About 4 cups milk"


def test_create_recipe_tool_requires_ingredients_and_steps(app):
    gid = _group(app)
    with app.app_context():
        res = execute_tool(gid, "create_recipe", {"name": "Empty", "ingredients": [], "steps": []})
        assert "error" in res
        assert db.session.query(Recipe).filter_by(name="Empty").count() == 0


# --- import: image download (SSRF guard, type/size caps, best-effort) --------
import os  # noqa: E402
import threading  # noqa: E402
from contextlib import contextmanager  # noqa: E402
from http.server import BaseHTTPRequestHandler, HTTPServer  # noqa: E402

from app.api.recipes import download_image_to_recipe  # noqa: E402


@contextmanager
def _image_server(content_type, body):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/pic"
    finally:
        srv.shutdown()


def _recipe(app):
    g = Group(name="H")
    db.session.add(g)
    db.session.flush()
    r = Recipe(name="R", slug="r", group_id=g.id)
    db.session.add(r)
    db.session.flush()
    return r


def test_image_download_rejects_private_host_best_effort(app):
    # Real guard: a private host must be refused and NOT raise (best-effort).
    with app.app_context():
        r = _recipe(app)
        download_image_to_recipe(r, "http://127.0.0.1:1/x.jpg")
        assert r.image == ""


def test_image_download_swallows_invalid_url(app, monkeypatch):
    # Guard bypassed; an invalid port raises httpx.InvalidURL (not HTTPError) —
    # must be swallowed, never 500 the import.
    monkeypatch.setattr("app.services.ai.recipe_import.pinned_get_args", lambda u: (u, {}, {}))
    with app.app_context():
        r = _recipe(app)
        download_image_to_recipe(r, "http://127.0.0.1:notaport/x.jpg")
        assert r.image == ""


def test_image_download_success_saves_file(app, monkeypatch):
    monkeypatch.setattr("app.services.ai.recipe_import.pinned_get_args", lambda u: (u, {}, {}))
    with app.app_context():
        r = _recipe(app)
        with _image_server("image/png", b"\x89PNG\r\n\x1a\n" + b"x" * 100) as url:
            download_image_to_recipe(r, url)
        assert r.image == f"{r.id}.png"
        assert os.path.isfile(os.path.join(app.config["SETTINGS"].images_dir, r.image))


def test_image_download_rejects_non_image_content_type(app, monkeypatch):
    monkeypatch.setattr("app.services.ai.recipe_import.pinned_get_args", lambda u: (u, {}, {}))
    with app.app_context():
        r = _recipe(app)
        with _image_server("text/html", b"<html>not an image</html>") as url:
            download_image_to_recipe(r, url)
        assert r.image == ""


def test_image_download_respects_size_cap(app, monkeypatch):
    monkeypatch.setattr("app.services.ai.recipe_import.pinned_get_args", lambda u: (u, {}, {}))
    monkeypatch.setattr("app.api.recipes._MAX_IMAGE_BYTES", 50)
    with app.app_context():
        r = _recipe(app)
        with _image_server("image/png", b"x" * 500) as url:
            download_image_to_recipe(r, url)
        assert r.image == ""


def test_import_recipe_tool_fetches_and_saves(app, monkeypatch):
    """The assistant's import_recipe tool saves a recipe from a URL (importer
    mocked — no network) and returns an undoable action."""
    import app.services.ai.agent as agent
    gid = _group(app)
    # Mock the importer used inside the tool (no network).
    import app.services.ai.recipe_import as ri
    monkeypatch.setattr(ri, "import_recipe", lambda **k: {
        "name": "Scraped Soup", "ingredients": [{"display": "1 onion"}],
        "steps": [{"text": "Simmer"}]})
    with app.app_context():
        res = agent.execute_tool(gid, "import_recipe", {"url": "https://ex.com/soup"})
        assert res["imported"] == "Scraped Soup"
        from app.models import Recipe
        assert db.session.query(Recipe).filter_by(id=res["recipeId"]).count() == 1
    # Surfaces as an action chip with undo.
    chip = agent.actions_from_trace([{"tool": "import_recipe", "args": {},
                                      "result": res}])[0]
    assert chip["kind"] == "recipe" and chip["undo"]["kind"] == "recipe"


def test_import_recipe_tool_requires_input(app):
    import app.services.ai.agent as agent
    gid = _group(app)
    with app.app_context():
        assert "error" in agent.execute_tool(gid, "import_recipe", {})
