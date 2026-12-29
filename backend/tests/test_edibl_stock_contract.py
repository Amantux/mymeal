"""myMeal's half of the pantry-match contract with Edibl — in BOTH version orders.

Edibl's `GET /api/v1/stock` gained two additive fields (its
docs/integration.md §1a): `product.foodIdentity` and `baseQuantity`. The apps
are released independently, so this file feeds the client and the endpoint two
real payloads:

* **a NEW Edibl** — `fixtures/edibl_stock.json`, captured from Edibl's own test
  client at the commit that added the fields, every other field included. Not a
  hand-written imitation: if myMeal misreads what Edibl actually sends, this is
  where it shows.
* **an OLD Edibl** — the same rows with exactly those two fields removed, which
  is what Edibl's `test_stock_contract.py` proves is the whole difference.

Against the old one myMeal must be exactly what it was: name matching, presence
counting, and no amount ever reported as enough by a conversion it cannot make.
"""
import copy
import logging
import json
import os

import httpx
import pytest

from app.services import units
from app.services.edibl import EdiblClient

HONEY = "usda:169640"
SHIPPED = "SR Legacy 2018-04"

with open(os.path.join(os.path.dirname(__file__), "fixtures",
                       "edibl_stock.json")) as _fh:
    NEW_EDIBL = json.load(_fh)


def _without_the_new_fields(payload):
    old = copy.deepcopy(payload)
    for row in old["items"]:
        row.pop("baseQuantity")
        row["product"].pop("foodIdentity")
    return old


OLD_EDIBL = _without_the_new_fields(NEW_EDIBL)


@pytest.fixture()
def edibl(monkeypatch):
    """Serve `payload` (or a status) as Edibl, through the REAL client."""
    def serve(payload=None, status=200, error=None, raw=None):
        def handler(request):
            if error:
                raise error
            if raw is not None:
                return httpx.Response(status, content=raw, headers={
                    "content-type": "application/json"})
            return httpx.Response(status, json=payload)

        transport = httpx.MockTransport(handler)

        def _get(url, params=None, headers=None, timeout=None):
            with httpx.Client(transport=transport) as c:
                return c.get(url, params=params, headers=headers)

        monkeypatch.setattr(httpx, "get", _get)
        monkeypatch.setattr(EdiblClient, "from_settings", classmethod(
            lambda cls, settings=None: cls("http://edibl:8080", "t")))
    return serve


def _stock(edibl, payload):
    edibl(payload)
    return EdiblClient("http://edibl:8080", "t").get_stock()["items"]


# ================================================================ the client

def test_a_new_edibl_row_carries_identity_and_base_amount(edibl):
    items = {(i["name"], i["quantity"]): i for i in _stock(edibl, NEW_EDIBL)}

    honey = items[("Tesco Finest Clear Blossom", 500.0)]
    assert honey["foodIdentity"] == {"foodKey": HONEY, "datasetVersion": SHIPPED}
    assert honey["baseQuantity"] == {"value": 500.0, "unit": "g"}
    assert items[("Whole milk", 1.0)]["baseQuantity"] == {"value": 1000.0,
                                                          "unit": "ml"}
    assert items[("Eggs", 6.0)]["baseQuantity"] == {"value": 6.0, "unit": "count"}


def test_absent_means_absent_not_none_and_not_zero(edibl):
    """No identity, 'some flour' and '2 can' each send null. The item simply
    does not carry the key, so nothing downstream can read a default into it."""
    items = {i["name"]: i for i in _stock(edibl, NEW_EDIBL)}

    assert "foodIdentity" not in items["Eggs"]
    assert "baseQuantity" not in items["Plain flour"]       # presence lot
    assert items["Plain flour"]["quantity"] is None
    assert "baseQuantity" not in items["Chickpeas"]         # 2 can
    assert (items["Chickpeas"]["quantity"], items["Chickpeas"]["unit"]) == (2.0, "can")


_LEGACY = ("name", "quantity", "unit", "expiresAt")


def test_an_old_edibl_yields_exactly_the_items_it_always_did(edibl):
    """Four keys, the same four values. Every consumer written against that
    shape — the stock endpoint, the assistant's tools, the matcher's name
    fallback — sees no difference at all. An Edibl that predates the two new
    fields does already send `quantityKind`, which rides along beside them."""
    four = [{"name": row["product"]["name"], "quantity": row["quantity"],
             "unit": row["unit"], "expiresAt": row["expiryDate"]}
            for row in OLD_EDIBL["items"]]

    old = _stock(edibl, OLD_EDIBL)
    assert [{k: i[k] for k in _LEGACY} for i in old] == four
    assert [set(i) - set(_LEGACY) for i in old] == [{"quantityKind"}] * len(old)

    # An Edibl that sends none of the three yields the four keys and no more.
    ancient = copy.deepcopy(OLD_EDIBL)
    for row in ancient["items"]:
        row.pop("quantityKind")
    assert _stock(edibl, ancient) == four

    # ...and the new Edibl changes nothing about those four.
    assert [{k: i[k] for k in _LEGACY} for i in _stock(edibl, NEW_EDIBL)] == four


def test_the_quantity_kind_is_kept_when_it_is_one_edibl_defines(edibl):
    kinds = [i.get("quantityKind") for i in _stock(edibl, NEW_EDIBL)]

    assert kinds == ["exact", "exact", "exact", "exact", "presence", "exact",
                     "exact"]


@pytest.mark.parametrize("kind", ["roughly", "", "UNKNOWN", None, 7, ["unknown"],
                                  {"kind": "unknown"}])
def test_a_quantity_kind_edibl_does_not_define_is_dropped(edibl, kind):
    row = {"product": {"name": "Flour"}, "quantity": 1, "unit": "kg",
           "quantityKind": kind}

    (item,) = _stock(edibl, {"items": [row]})

    assert "quantityKind" not in item


@pytest.mark.parametrize("identity", [
    "usda:169640", 7, [], {}, {"foodKey": ""}, {"foodKey": "   "},
    {"foodKey": None, "datasetVersion": SHIPPED},
    {"foodKey": 169640, "datasetVersion": SHIPPED},
    {"foodKey": "usda:" + "9" * 200, "datasetVersion": SHIPPED},
])
def test_a_malformed_identity_is_dropped_not_trusted(edibl, identity):
    row = {"product": {"name": "Honey", "foodIdentity": identity},
           "quantity": 1, "unit": "g"}

    (item,) = _stock(edibl, {"items": [row]})

    assert "foodIdentity" not in item
    assert item["name"] == "Honey"


def test_an_identity_is_compared_as_written_minus_its_padding(edibl):
    """A key is matched by equality, so stray whitespace would silently turn
    an identity match into a name match."""
    row = {"product": {"name": "Honey", "foodIdentity": {
        "foodKey": f"  {HONEY}\n", "datasetVersion": f" {SHIPPED} "}},
        "quantity": 1, "unit": "g"}

    (item,) = _stock(edibl, {"items": [row]})

    assert item["foodIdentity"] == {"foodKey": HONEY, "datasetVersion": SHIPPED}


def test_an_identity_with_no_snapshot_is_kept_and_says_so(edibl):
    """Edibl stores "" for an identity that predates versioning. The client
    reports what was sent; whether it is usable is the matcher's rule (it is
    not — see test_pantry_match)."""
    row = {"product": {"name": "Honey", "foodIdentity": {"foodKey": HONEY}},
           "quantity": 1, "unit": "g"}

    (item,) = _stock(edibl, {"items": [row]})

    assert item["foodIdentity"] == {"foodKey": HONEY, "datasetVersion": ""}


@pytest.mark.parametrize("base", [
    "500 g", 500, [], {}, {"value": 500}, {"unit": "g"},
    {"value": "500", "unit": "g"}, {"value": True, "unit": "g"},
    {"value": -1, "unit": "g"}, {"value": 500, "unit": "kg"},
    {"value": 500, "unit": "stone"}, {"value": 500, "unit": None},
    # Unhashable where a string belongs: a membership test would raise.
    {"value": 500, "unit": ["g"]}, {"value": 500, "unit": {"g": 1}},
    # json parses an integer of any length; float() of it overflows.
    {"value": 10 ** 400, "unit": "g"},
])
def test_a_malformed_base_amount_is_dropped_not_trusted(edibl, base):
    row = {"product": {"name": "Flour"}, "quantity": 1, "unit": "kg",
           "baseQuantity": base}

    (item,) = _stock(edibl, {"items": [row]})

    assert "baseQuantity" not in item


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_a_non_finite_base_amount_is_dropped(monkeypatch, literal):
    """Python's json parses these, so they can arrive. They are not amounts."""
    body = ('{"items": [{"product": {"name": "Flour"}, "quantity": 1, '
            '"unit": "kg", "baseQuantity": {"value": %s, "unit": "g"}}]}' % literal)
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, content=body, headers={"content-type": "application/json"}))

    def _get(url, params=None, headers=None, timeout=None):
        with httpx.Client(transport=transport) as c:
            return c.get(url, params=params, headers=headers)

    monkeypatch.setattr(httpx, "get", _get)

    (item,) = EdiblClient("http://edibl:8080", "t").get_stock()["items"]

    assert "baseQuantity" not in item


# ============================================================== end to end

def _recipe(client, name, lines):
    return client.post("/api/v1/recipes", json={
        "name": name, "ingredients": [{"display": line} for line in lines],
    }).get_json()


def _suggest(client):
    body = client.post("/api/v1/ai/suggest", json={}).get_json()
    return body, {s["name"]: s for s in body["suggestions"]}


def _lines(suggestion):
    return {i["ingredient"]: i for i in suggestion["ingredients"]}


def test_new_edibl_end_to_end_identity_and_amounts(auth_client, edibl):
    """The feature, whole: a recipe saved through the API, stock as Edibl
    really serves it, the real client, the real matcher, the shipped dataset."""
    _recipe(auth_client, "Honey Milk", ["2 tbsp honey", "2 cups milk"])
    _recipe(auth_client, "Big Batch", ["3 cups honey", "8 eggs", "100 g butter"])
    _recipe(auth_client, "Flatbread", ["500 g flour", "1 can chickpeas"])
    edibl(NEW_EDIBL)

    body, by_name = _suggest(auth_client)

    assert body["ediblAvailable"] is True
    assert [s["name"] for s in body["suggestions"]][0] == "Honey Milk"

    honey_milk = by_name["Honey Milk"]
    assert honey_milk["canMake"] is True
    lines = _lines(honey_milk)
    # The jar is called "Tesco Finest Clear Blossom". Only its key says honey.
    assert lines["2 tbsp honey"]["matchedOn"] == "identity"
    assert lines["2 tbsp honey"]["quantity"] == "enough"
    # Two lots of milk — 1 l and 500 ml — are one supply.
    assert lines["2 cups milk"] == {
        "ingredient": "2 cups milk", "onHand": True, "matchedOn": "name",
        "quantity": "enough", "basis": "compared", "shortBy": None,
        "reason": None, "reasonText": None}

    big = _lines(by_name["Big Batch"])
    # 3 cups of honey is 1017 g; the jar holds 500 g.
    assert big["3 cups honey"]["quantity"] == "short"
    assert big["3 cups honey"]["shortBy"]["unit"] == "cup"
    assert big["3 cups honey"]["shortBy"]["quantity"] == pytest.approx(
        3 - 500 / 339, abs=1e-3)
    assert big["8 eggs"]["shortBy"] == {"quantity": 2.0, "unit": ""}
    assert big["100 g butter"]["quantity"] == "enough"
    assert by_name["Big Batch"]["canMake"] is False

    flat = _lines(by_name["Flatbread"])
    # "Some flour" and "2 can": on hand, and nothing claimed about the amount...
    assert flat["500 g flour"]["quantity"] == "unknown"
    # ...except a can against a can.
    assert flat["1 can chickpeas"]["quantity"] == "enough"
    assert by_name["Flatbread"]["canMake"] is False
    assert by_name["Flatbread"]["coverage"] == 1.0


def test_old_edibl_end_to_end_is_name_and_presence_as_before(auth_client, edibl):
    _recipe(auth_client, "Honey Milk", ["2 tbsp honey", "2 cups milk"])
    _recipe(auth_client, "Big Batch", ["3 cups honey", "8 eggs", "100 g butter"])
    _recipe(auth_client, "Flatbread", ["500 g flour", "1 can chickpeas"])
    edibl(OLD_EDIBL)

    body, by_name = _suggest(auth_client)

    assert body["ediblAvailable"] is True
    # The presence fields are exactly what the previous matcher returned for
    # this stock: honey is not on hand by name, everything else is.
    assert {k: (v["haveCount"], v["totalCount"], v["missingCount"],
                v["coverage"], v["missing"]) for k, v in by_name.items()} == {
        "Honey Milk": (1, 2, 1, 0.5, ["2 tbsp honey"]),
        "Big Batch": (2, 3, 1, 0.667, ["3 cups honey"]),
        "Flatbread": (2, 2, 0, 1.0, []),
    }
    every = [i for s in by_name.values() for i in s["ingredients"]]
    assert {i["matchedOn"] for i in every} == {"name", None}
    # Nothing is called enough on the strength of a conversion: the only
    # `enough` are lots in the recipe's very own unit.
    assert {i["ingredient"] for i in every if i["quantity"] == "enough"} == {
        "100 g butter", "1 can chickpeas"}
    assert not any(s["canMake"] for s in by_name.values())


@pytest.mark.parametrize("row", [
    {"display": "eggs", "quantity": "2 dozen"},
    {"display": "eggs", "quantity": "two dozen"},
    {"display": "eggs", "quantity": "500 g"},
    {"display": "eggs", "quantity": "(plus 12) 2"},
    {"display": "eggs", "quantity": "heaping 2"},
    {"display": "eggs", "quantity": "12 to 2"},
    {"display": "eggs", "quantity": "1.000"},
    {"display": "eggs", "note": "a dozen"},
    {"display": "eggs", "quantity": 1, "note": "plus 11 more"},
    {"display": "eggs", "quantity": "2 dozen", "freeText": True},
    {"display": "", "quantity": "2 dozen", "food": "eggs"},
    {"display": "eggs", "food": "twelve eggs"},
    {"display": "", "food": "eggs (a dozen)"},
    {"display": "", "quantity": 1, "food": "eggs (dozen)"},
    {"display": "", "quantity": 1, "unit": "dozen", "food": "eggs"},
    {"display": "a dozen eggs", "freeText": True},
])
def test_an_amount_sent_beside_the_line_is_not_lost_on_the_way_in(
        auth_client, edibl, row):
    """Six eggs on the shelf, and a row — as a client other than the editor
    can send one — that asks for a dozen or more somewhere other than at the
    front of its line. Saved, and asked what can be cooked."""
    auth_client.post("/api/v1/recipes", json={
        "name": "Omelette", "ingredients": [row]})
    edibl(NEW_EDIBL)

    _, by_name = _suggest(auth_client)

    (egg,) = by_name["Omelette"]["ingredients"]
    assert (egg["onHand"], egg["quantity"], egg["basis"]) == (
        True, "unknown", None)
    assert by_name["Omelette"]["canMake"] is False


def _saved_row(client, method, url, row):
    made = getattr(client, method)(url, json={
        "name": "Omelette", "ingredients": [row]}).get_json()
    return made["id"], made["ingredients"][0]


@pytest.mark.parametrize("quantity, number, unit, display", [
    ("2 dozen", 2, None, "2 dozen eggs"),
    ("two dozen", 0, None, "two dozen eggs"),
    ("2 (or 3)", 2, None, "2 (or 3) eggs"),
    ("(plus 12) 2", 2, None, "(plus 12) 2 eggs"),
    ("heaping 2", 2, None, "heaping 2 eggs"),
    ("12 to 2", 12, None, "12 to 2 eggs"),
    ("2-3", 2, None, "2-3 eggs"),
    ("1.000", 1, None, "1.000 eggs"),
    ("1. 5", 5, None, "1. 5 eggs"),
    ("three", 0, None, "three eggs"),
    ("2,5", 2, None, "2,5 eggs"),
    # A unit in the amount box is the unit.
    ("500 g", 500, "g", "500 g eggs"),
    ("500g", 500, "g", "500g eggs"),
    # Words about the use stand behind the food.
    ("to taste", 0, None, "eggs, to taste"),
    ("optional", 0, None, "eggs, optional"),
    # A number, however it is written, is the number: nothing to keep.
    ("1 1/2", 1.5, None, "eggs"), ("3", 3, None, "eggs"),
    (" 3 ", 3, None, "eggs"), ("½", 0.5, None, "eggs"),
    ("1.25", 1.25, None, "eggs"), ("0.125", 0.125, None, "eggs"),
    (3, 3, None, "eggs"), ("", 0, None, "eggs"),
])
def test_a_quantity_that_is_more_than_a_number_is_kept_in_the_line(
        auth_client, quantity, number, unit, display):
    """The column holds a number. The rest was dropped, and the row read as
    two eggs, or as eggs with no amount at all."""
    _, row = _saved_row(auth_client, "post", "/api/v1/recipes",
                        {"display": "eggs", "quantity": quantity})

    assert (row["display"], row["quantity"] or 0,
            (row["unit"] or {}).get("name"), row["note"]) == (
        display, number, unit, "")


def test_a_unit_that_was_given_is_not_replaced(auth_client):
    _, row = _saved_row(auth_client, "post", "/api/v1/recipes", {
        "display": "", "quantity": "500 g", "unit": "tin", "food": "tomatoes"})

    assert (row["display"], row["quantity"], row["unit"]["name"]) == (
        "500 g tin tomatoes", 500, "tin")


def test_a_free_text_line_is_given_no_unit(auth_client):
    """It is prose: only its text is kept, whatever is sent beside it."""
    _, row = _saved_row(auth_client, "post", "/api/v1/recipes", {
        "display": "eggs", "quantity": "500 g", "freeText": True})

    assert (row["display"], row["unit"]) == ("500 g eggs", None)


def test_saving_the_same_quantity_again_does_not_write_it_twice(auth_client):
    sent = {"display": "eggs", "quantity": "2 Dozen", "note": "beaten"}
    rid, first = _saved_row(auth_client, "post", "/api/v1/recipes", sent)
    url = f"/api/v1/recipes/{rid}"
    assert first["display"] == "2 Dozen eggs"

    for quantity in ("2 Dozen", "2 dozen", 2, "2"):
        _, row = _saved_row(auth_client, "put", url, {
            **sent, "display": first["display"], "quantity": quantity})
        assert (row["display"], row["note"]) == ("2 Dozen eggs", "beaten")
    _, row = _saved_row(auth_client, "put", url, sent)
    assert row["display"] == "2 Dozen eggs"


def test_a_line_with_another_amount_keeps_both(auth_client):
    """They disagree, and it is not for the API to say which one is meant."""
    _, row = _saved_row(auth_client, "post", "/api/v1/recipes",
                        {"display": "3 eggs", "quantity": "2 dozen"})
    # Letters inside a word of the line are not the line saying it.
    _, inside = _saved_row(auth_client, "post", "/api/v1/recipes",
                           {"display": "tenderstem broccoli", "quantity": "ten"})

    assert row["display"] == "3 eggs, 2 dozen"
    _, worded = _saved_row(auth_client, "post", "/api/v1/recipes",
                           {"display": "a dozen eggs", "quantity": "three"})
    assert worded["display"] == "a dozen eggs, three"
    assert inside["display"] == "ten tenderstem broccoli"


@pytest.mark.parametrize("note", [
    "free range [quantity: 2 dozen], keep cold [Tesco]", "2 dozen, large",
    "[quantity: 2]", "n" * 512])
@pytest.mark.parametrize("quantity", ["2 dozen", "3", 3, "", "500 g"])
def test_no_quantity_touches_the_authors_note(auth_client, note, quantity):
    rid, first = _saved_row(auth_client, "post", "/api/v1/recipes", {
        "display": "eggs", "quantity": "2 dozen", "note": note})
    _, row = _saved_row(auth_client, "put", f"/api/v1/recipes/{rid}", {
        "display": first["display"], "quantity": quantity, "note": note})

    assert first["note"] == row["note"] == note


def test_salt_to_taste_in_the_amount_box_is_still_salt_to_taste(
        auth_client, edibl):
    _saved_row(auth_client, "post", "/api/v1/recipes", {
        "display": "", "quantity": "to taste", "food": "salt"})
    edibl({"items": [{"name": "Salt", "quantity": 1, "unit": "presence"}]})

    _, by_name = _suggest(auth_client)

    (salt,) = by_name["Omelette"]["ingredients"]
    assert (salt["quantity"], salt["basis"]) == ("enough", "no_amount_required")


def test_an_over_long_quantity_is_refused_before_it_is_parsed(
        auth_client, monkeypatch):
    """The parser's time grows faster than its input's length."""
    read = []
    for name in ("parse_line", "is_plain_number"):
        real = getattr(units, name)
        monkeypatch.setattr(units, name, lambda text, real=real, **kw: (
            read.append(len(text)), real(text, **kw))[1])

    assert auth_client.post("/api/v1/recipes", json={
        "name": "New", "ingredients": [
            {"display": "eggs", "quantity": "2" + " " * 200_000 + "x"},
        ]}).status_code == 422
    assert max(read, default=0) <= 512


def test_a_quantity_with_no_room_for_it_refuses_the_save(auth_client):
    """Cut off, the row would ask for eggs and no amount."""
    room = 1000 - len("2 dozen ")
    rid, _ = _saved_row(auth_client, "post", "/api/v1/recipes",
                        {"display": "1 egg"})
    url = f"/api/v1/recipes/{rid}"
    _, fits = _saved_row(auth_client, "put", url, {
        "display": "n" * room, "quantity": "2 dozen"})
    assert fits["display"] == "2 dozen " + "n" * room

    for row in ({"display": "m" * (room + 1), "quantity": "2 dozen"},
                {"display": "eggs", "quantity": "x" * 600}):
        refused = auth_client.put(url, json={
            "name": "Changed", "ingredients": [{"display": "1 egg"}, row]})
        assert refused.status_code == 422
        assert "Ingredient 2" in refused.get_json()["error"]
        assert auth_client.post("/api/v1/recipes", json={
            "name": "New", "ingredients": [row]}).status_code == 422

    # Nothing of a refused save is kept.
    after = auth_client.get(url).get_json()
    assert (after["name"], [i["display"] for i in after["ingredients"]]) == (
        "Omelette", [fits["display"]])
    assert auth_client.get("/api/v1/recipes").get_json()["total"] == 1


def test_plain_rows_from_the_same_client_are_still_compared(auth_client, edibl):
    """The control for the test above: the same shelf, rows that state their
    amount where it is read."""
    auth_client.post("/api/v1/recipes", json={"name": "Omelette", "ingredients": [
        {"display": "eggs", "quantity": "1 1/2"},
        {"display": "eggs", "quantity": 2, "note": "beaten"},
        {"display": "2 eggs, beaten"},
    ]})
    edibl(NEW_EDIBL)

    _, by_name = _suggest(auth_client)

    assert [(i["quantity"], i["basis"])
            for i in by_name["Omelette"]["ingredients"]] == [
        ("enough", "compared")] * 3
    assert by_name["Omelette"]["canMake"] is True


def _mcp_tool(monkeypatch, client):
    """The MCP tool, with its HTTP call answered by the real endpoint."""
    import mcp_server
    monkeypatch.setattr(mcp_server, "_post", lambda path, body: client.post(
        "/api/v1" + path, json=body).get_json())
    tool = mcp_server.what_can_i_cook
    return getattr(tool, "fn", tool)()      # FastMCP wraps each tool


def test_all_of_it_on_hand_and_not_enough_of_one_is_not_makeable_over_mcp(
        auth_client, edibl, monkeypatch):
    """Every line on hand, one of them short: 2/2 is presence, and the tool
    must hand on the matcher's verdict rather than read one out of the count."""
    _recipe(auth_client, "Honey Milk", ["3 cups honey", "1 cup milk"])
    edibl(NEW_EDIBL)

    (out,) = _mcp_tool(monkeypatch, auth_client)

    assert (out["haveOnHand"], out["canMake"], out["missing"]) == (
        "2/2", False, [])
    assert out["notEnough"] == ["3 cups honey (short by 1.525 cup)"]
    assert out["amountNotChecked"] == []


def test_the_five_an_agent_is_handed_are_the_five_most_nearly_makeable(
        auth_client, edibl, monkeypatch):
    """MCP and Home Assistant both ask for `limit: 5` and voice reads out the
    first, so the order decides what a household ever hears about. A recipe
    with nothing on hand must not take a place from one that is nearly made
    just because it has fewer lines to be missing."""
    _recipe(auth_client, "Honey Milk", ["2 tbsp honey", "2 cups milk"])
    _recipe(auth_client, "Custard", ["2 cups milk", "4 eggs", "100 g butter",
                                     "1 vanilla pod"])
    _recipe(auth_client, "Flatbread", ["500 g flour", "100 g butter",
                                       "1 pinch saffron"])
    _recipe(auth_client, "Pancakes", ["2 eggs", "1 cup milk", "1 lobster",
                                      "1 truffle"])
    _recipe(auth_client, "Big Batch", ["3 cups honey", "1 lobster",
                                       "1 truffle", "1 pinch saffron"])
    _recipe(auth_client, "Toast", ["2 slices sourdough"])
    _recipe(auth_client, "Bisque", ["1 lobster"])
    edibl(NEW_EDIBL)

    out = _mcp_tool(monkeypatch, auth_client)

    assert [(s["name"], s["canMake"], s["haveOnHand"]) for s in out] == [
        ("Honey Milk", True, "2/2"), ("Custard", False, "3/4"),
        ("Flatbread", False, "2/3"), ("Pancakes", False, "2/4"),
        ("Big Batch", False, "1/4")]


@pytest.mark.parametrize("written, name, key, base", [
    ("200 g rice", "Rice", "usda:168878", (300, "g")),          # ...cooked
    ("150 g mushrooms", "Mushrooms", "usda:168436", (150, "g")),  # shiitake, dried
    ("1 cup milk", "Milk", "usda:171275", (300, "ml")),         # canned, condensed
])
def test_a_plainly_named_lot_keyed_to_another_state_is_not_enough(
        auth_client, edibl, written, name, key, base):
    """The three review found, against the shipped dataset: the lot's name
    says rice, its key says cooked rice, and 300 g of that made "200 g rice"."""
    _recipe(auth_client, "Dish", [written])
    edibl({"items": [{
        "product": {"name": name, "foodIdentity": {
            "foodKey": key, "datasetVersion": SHIPPED}},
        "quantity": base[0], "unit": base[1],
        "baseQuantity": {"value": base[0], "unit": base[1]}}]})

    _, by_name = _suggest(auth_client)
    (got,) = by_name["Dish"]["ingredients"]

    assert (got["onHand"], got["matchedOn"], got["quantity"]) == (
        True, "name", "unknown")
    assert by_name["Dish"]["canMake"] is False


def test_an_old_consumer_of_suggest_still_finds_every_field_it_read(
        auth_client, edibl):
    """The MCP tool and the HA service index these by name; a rename is a
    KeyError in someone's automation."""
    _recipe(auth_client, "Honey Milk", ["2 tbsp honey", "2 cups milk"])
    edibl(NEW_EDIBL)

    body, by_name = _suggest(auth_client)

    assert {"suggestions", "inventorySource", "ediblAvailable"} <= set(body)
    assert {"recipeId", "name", "slug", "haveCount", "totalCount",
            "missingCount", "coverage", "missing"} <= set(by_name["Honey Milk"])


@pytest.mark.parametrize("failure", [
    {"error": httpx.ConnectError("refused")},
    {"error": httpx.ReadTimeout("slow")},
    {"status": 401, "payload": {"error": "unauthorized"}},
    {"status": 500, "payload": {"error": "boom"}},
])
def test_an_unreachable_or_erroring_edibl_is_unavailable_not_a_500(
        auth_client, edibl, failure):
    _recipe(auth_client, "Honey Milk", ["2 tbsp honey"])
    edibl(**failure)

    res = auth_client.post("/api/v1/ai/suggest", json={})

    assert res.status_code == 200
    body = res.get_json()
    assert body["ediblAvailable"] is False
    assert body["suggestions"] == []
    assert body["message"]


@pytest.mark.parametrize("row", [
    {"quantity": 1, "unit": "kg", "baseQuantity": {"value": 10 ** 400, "unit": "g"}},
    {"quantity": 1, "unit": "kg", "baseQuantity": {"value": 500, "unit": ["g"]}},
    {"quantity": 1, "unit": "kg", "baseQuantity": {"value": 500, "unit": {"g": 1}}},
    {"quantity": 10 ** 400, "unit": "g"},
])
def test_a_reachable_edibl_sending_nonsense_is_not_a_500_either(
        auth_client, edibl, row):
    """A 200 with a body that is valid JSON and not a valid amount. Each of
    these raised inside the request before it was guarded — and the first three
    did it in `get_stock`, which `/ai/use-it-up` shares."""
    _recipe(auth_client, "Honey Milk", ["500 g honey"])
    edibl({"items": [{"product": {"name": "Honey"}, **row}]})

    suggest = auth_client.post("/api/v1/ai/suggest", json={})
    use_it_up = auth_client.post("/api/v1/ai/use-it-up", json={})

    assert (suggest.status_code, use_it_up.status_code) == (200, 200)
    (line,) = suggest.get_json()["suggestions"][0]["ingredients"]
    assert (line["onHand"], line["quantity"]) == (True, "unknown")


# ------------------------------- the name index, on the shipped dataset

def test_the_name_index_agrees_with_the_shipped_dataset_line_for_line(
        monkeypatch):
    """The index answers "could foodcore put any food forward for this text"
    without asking foodcore. Held against foodcore itself on the real 7,793
    foods: with the index and with none, every one of these lines names the
    same food. A foodcore that changes its matching rule, or its file layout,
    fails here instead of quietly changing what a household can cook."""
    import random

    from app.services import food_reference

    food_reference.reset_cache()
    index = food_reference._name_index(food_reference._dataset())
    assert index is not None and len(index.keys) == 7793

    rng = random.Random(3)
    foods = ["flour", "sugar", "butter", "milk", "eggs", "honey", "rice",
             "onion", "garlic", "tomatoes", "olive oil", "salt", "potatoes",
             "lemon juice", "cream", "oats", "maple syrup", "cooked rice",
             "dried onions", "condensed milk", "peanut butter", "vegan butter",
             "ketchup", "cornflour", "icing sugar", "double cream", "saffron",
             "all-purpose flour", "arrowroot flour", "baking powder"]
    adjs = ["", "fresh ", "organic ", "finely chopped ", "sifted ", "melted ",
            "ripe ", "Large ", "unsalted ", "whole ", "raw ", "canned "]
    tails = ["", ", divided", ", plus extra", " (see note)", ", to taste"]
    texts = {rng.choice(adjs) + rng.choice(foods) + rng.choice(tails)
             for _ in range(220)} | set(foods) | {
        "169640", "usda:169640", "USDA:169640", "Honey", "HONEY", "%", "",
        "honey " * 70}

    indexed = {text: food_reference.food_identity(text) for text in texts}

    def no_index(ds):
        return None

    no_index.cache_clear = lambda: None
    monkeypatch.setattr(food_reference, "_name_index", no_index)
    food_reference.reset_cache()
    plain = {text: food_reference.food_identity(text) for text in texts}

    assert indexed == plain
    assert sum(found is not None for found in indexed.values()) >= 60


# ------------------------------------- a body somebody else wrote: shapes

_GOOD = {"product": {"name": "Honey"}, "quantity": 600, "unit": "g",
         "baseQuantity": {"value": 600, "unit": "g"}}

#: A 200 whose body is JSON and is not a stock response at all.
_NOT_STOCK = {
    "a list": [1, 2],
    "a string": "hello <b>there</b>",
    "a number": 5,
    "true": True,
    "items null": {"items": None},
    "items a string": {"items": "abc"},
    "items an object": {"items": {"a": 1}},
    "items a number": {"items": 7},
}

#: A stock response with one row that is not a usable row, beside a good one.
_BAD_ROWS = {
    "a number": 1,
    "null": None,
    "a string": "honey",
    "a list": [1, 2],
    "name a number": {"name": 5},
    "name a list": {"name": ["honey"]},
    "name an object": {"name": {"a": 1}},
    "product a string": {"product": "honey"},
    "product a list": {"product": ["honey"]},
    "product name a number": {"product": {"name": 5}},
    "product name a list": {"product": {"name": ["x"]}},
}


def _three_endpoints(client):
    return (client.post("/api/v1/ai/suggest", json={}),
            client.post("/api/v1/ai/use-it-up", json={}),
            client.get("/api/v1/edibl/stock"))


@pytest.mark.parametrize("body", _NOT_STOCK.values(), ids=_NOT_STOCK.keys())
def test_a_body_that_is_not_a_stock_response_is_unavailable_not_a_500(
        auth_client, edibl, body):
    _recipe(auth_client, "Honey Milk", ["500 g honey"])
    edibl(body)

    suggest, use_it_up, stock = _three_endpoints(auth_client)

    assert (suggest.status_code, use_it_up.status_code, stock.status_code) == (
        200, 200, 502)
    answer = suggest.get_json()
    assert (answer["ediblAvailable"], answer["suggestions"]) == (False, [])
    # The reason is this side's wording; nothing of the body is repeated.
    assert answer["message"] == ("Edibl answered, but its stock response was "
                                 "not in the expected form.")
    assert stock.get_json()["items"] == []


@pytest.mark.parametrize("row", _BAD_ROWS.values(), ids=_BAD_ROWS.keys())
def test_a_row_that_is_not_a_row_is_skipped_and_the_rest_is_used(
        auth_client, edibl, row):
    _recipe(auth_client, "Honey Milk", ["500 g honey"])
    edibl({"items": [row, _GOOD]})

    suggest, use_it_up, stock = _three_endpoints(auth_client)

    assert (suggest.status_code, use_it_up.status_code, stock.status_code) == (
        200, 200, 200)
    assert [i["name"] for i in stock.get_json()["items"]] == ["Honey"]
    (line,) = suggest.get_json()["suggestions"][0]["ingredients"]
    assert (line["onHand"], line["quantity"]) == (True, "enough")


def test_json_nested_too_deep_to_parse_is_not_an_edibl_endpoint(
        auth_client, edibl):
    """`json.loads` raises RecursionError, not ValueError, for this."""
    _recipe(auth_client, "Honey Milk", ["500 g honey"])
    edibl(raw=b'{"items":' + b"[" * 5000 + b"]" * 5000 + b"}")

    suggest, use_it_up, stock = _three_endpoints(auth_client)

    assert (suggest.status_code, use_it_up.status_code, stock.status_code) == (
        200, 200, 502)
    assert suggest.get_json()["ediblAvailable"] is False


def test_json_nested_past_the_client_bound_is_not_an_edibl_endpoint(edibl):
    """A body the decoder ACCEPTS but Edibl would never send is refused by the
    client's own bound; the verdict must not depend on the interpreter's
    recursion limit."""
    edibl(raw=b'{"items":' + b"[" * 500 + b"]" * 500 + b"}")

    got = EdiblClient("http://edibl:8080", "t").get_stock()

    assert (got["ok"], got["reachable"], got["items"]) == (False, False, [])


@pytest.mark.parametrize("body", [b"null", b"{}", b'{"total": 0}',
                                  b'{"items": []}', b"[]", b"0", b'""'])
def test_an_empty_body_is_an_empty_pantry_as_it_always_was(edibl, body):
    edibl(raw=body)

    assert EdiblClient("http://edibl:8080", "t").get_stock() == {
        "ok": True, "configured": True, "reachable": True, "items": []}


# -------------------------------------------- how much stock is too much

def _lots(n):
    return {"items": [{"product": {"name": f"Thing {i}"}, "quantity": 1,
                       "unit": "g"} for i in range(n)]}


def test_a_pantry_at_the_limit_is_read_and_one_past_it_is_refused(
        auth_client, edibl, caplog):
    """Refused whole, never truncated: whatever fell off the end would be
    reported as missing."""
    from app.services import edibl as client

    edibl(_lots(client._STOCK_MAX_ROWS))
    assert len(_stock(edibl, _lots(client._STOCK_MAX_ROWS))) == 5000

    edibl(_lots(client._STOCK_MAX_ROWS + 1))
    with caplog.at_level(logging.WARNING, logger=client.logger.name):
        suggest, use_it_up, stock = _three_endpoints(auth_client)

    assert (suggest.status_code, use_it_up.status_code, stock.status_code) == (
        200, 200, 502)
    assert suggest.get_json() == {
        "suggestions": [], "inventorySource": "edibl", "ediblAvailable": False,
        "message": "Edibl answered, but its stock is too large to use "
                   "(5001 lots; the limit is 5000)."}
    assert "stock is too large to use (5001 lots" in caplog.text


def test_a_response_past_the_byte_limit_is_refused_before_it_is_parsed(
        auth_client, edibl, monkeypatch):
    from app.services import edibl as client

    size = len(httpx.Response(200, json=NEW_EDIBL).content)   # as served
    edibl(NEW_EDIBL)

    monkeypatch.setattr(client, "_STOCK_MAX_BYTES", size)
    assert client.EdiblClient("http://edibl:8080", "t").get_stock()["ok"] is True

    monkeypatch.setattr(client, "_STOCK_MAX_BYTES", size - 1)
    got = client.EdiblClient("http://edibl:8080", "t").get_stock()
    assert (got["ok"], got["items"], got["unusable"]) == (False, [], True)
    assert got["error"] == (f"its response is too large to use ({size} bytes; "
                            f"the limit is {size - 1})")
    assert auth_client.post("/api/v1/ai/suggest", json={}).get_json()[
        "ediblAvailable"] is False


def test_the_limits_are_generous_for_a_household():
    """A lot is ~1.4 kB on the wire; 5,000 of them is a quarter of the byte
    limit, so the row limit is the one a real pantry would meet first."""
    from app.services import edibl as client

    per_lot = len(json.dumps(NEW_EDIBL).encode()) / len(NEW_EDIBL["items"])
    assert client._STOCK_MAX_ROWS >= 5000
    assert client._STOCK_MAX_ROWS * per_lot * 2 < client._STOCK_MAX_BYTES


def test_another_households_recipes_are_never_ranked(app, auth_client, edibl):
    _recipe(auth_client, "Mine", ["2 tbsp honey"])
    other = app.test_client()
    other.post("/api/v1/users/register",
               json={"email": "b@b.com", "password": "password", "name": "B"})
    token = other.post("/api/v1/users/login", json={
        "username": "b@b.com", "password": "password"}).get_json()["token"]
    other.environ_base["HTTP_AUTHORIZATION"] = token
    _recipe(other, "Theirs", ["2 tbsp honey"])
    edibl(NEW_EDIBL)

    _, mine = _suggest(auth_client)
    _, theirs = _suggest(other)

    assert set(mine) == {"Mine"}
    assert set(theirs) == {"Theirs"}



def _lot_row(name, quantity, unit, base=None):
    return {"product": {"name": name}, "quantity": quantity, "unit": unit,
            "quantityKind": "exact", "expiryDate": None, "baseQuantity": base}


@pytest.mark.parametrize("row", [
    # the size of the pack was thrown away
    "1 (28 oz) can tomatoes", "1 can (28 oz) crushed tomatoes",
    "1 can tomatoes (800 g)", "1 can tomatoes, or 2 kg",
    "1 can (4 cans) tomatoes",
    # the lot's own variety
    "200 g chocolate", "250 g milk", "200 g cheddar",
    # a size read into the number
    {"display": "4 - 1/2 inch thick pork chops", "food": "pork chops"},
    {"display": "2 - 1/2 lb steaks", "food": "steaks"},
])
def test_lines_that_were_once_wrongly_makeable(auth_client, edibl, row):
    """Each was `canMake` through these two endpoints."""
    auth_client.post("/api/v1/recipes", json={"name": "R", "ingredients": [
        {"display": row} if isinstance(row, str) else row]})
    kilo = {"value": 1000, "unit": "g"}
    edibl({"items": [
        _lot_row("Tomatoes", 1, "can"),
        *(_lot_row(n, 1000, "g", kilo) for n in (
            "Hot chocolate", "Malted milk", "Tonic water", "Vegan cheddar",
            "Steaks")),
        _lot_row("Pork chops", 9, "count", {"value": 9, "unit": "count"})]})

    _, by_name = _suggest(auth_client)

    assert by_name["R"]["canMake"] is False
    assert [i["quantity"] for i in by_name["R"]["ingredients"]] == ["unknown"]


def test_tonic_water_is_still_not_the_water_a_recipe_asks_for(
        auth_client, edibl):
    """That line was once makeable from the tonic. It is makeable again, and
    says that it is the tap's: the lot was not compared."""
    _recipe(auth_client, "R", ["200 g water"])
    edibl({"items": [_lot_row("Tonic water", 1000, "g",
                              {"value": 1000, "unit": "g"})]})

    _, by_name = _suggest(auth_client)

    (water,) = by_name["R"]["ingredients"]
    assert (water["quantity"], water["basis"], water["reason"]) == (
        "enough", "assumed", "tap_water_assumed")


@pytest.mark.parametrize("row, state", [
    ({"display": "2 batches Dough"}, "unknown"),
    ({"display": "Dough", "quantity": "two"}, "unknown"),
    ({"display": "2 batches Dough", "quantity": 1}, "unknown"),
    ({"display": "Dough x2"}, "unknown"),
    ({"display": "Dough", "note": "make double"}, "unknown"),
    ({"display": "3 cups Dough"}, "unknown"),
    ({"display": "Dough", "quantity": 1, "unit": "batch"}, "enough"),
    ({"display": "1 1/2 batch Dough", "quantity": "1 1/2", "unit": "batch"},
     "short"),
])
def test_a_linked_recipe_asks_for_what_its_whole_row_says(
        auth_client, edibl, row, state):
    dough = auth_client.post("/api/v1/recipes", json={
        "name": "Dough", "ingredients": [
            {"display": "500 g flour"}]}).get_json()
    auth_client.post("/api/v1/recipes", json={
        "name": "Pizza", "ingredients": [{**row, "refRecipeId": dough["id"]}]})
    edibl({"items": [_lot_row("Flour", 500, "g", {"value": 500, "unit": "g"})]})

    _, by_name = _suggest(auth_client)

    assert by_name["Dough"]["canMake"] is True
    assert by_name["Pizza"]["ingredients"][0]["quantity"] == state
    assert by_name["Pizza"]["canMake"] is (state == "enough")


def test_a_linked_recipe_with_nothing_in_it_holds_its_recipe_back(
        auth_client, edibl):
    sauce = auth_client.post("/api/v1/recipes", json={"name": "Sauce"}).get_json()
    auth_client.post("/api/v1/recipes", json={"name": "Pasta", "ingredients": [
        {"display": "2 eggs"},
        {"display": "1 batch Sauce", "quantity": 1, "unit": "batch",
         "refRecipeId": sauce["id"]}]})
    edibl(NEW_EDIBL)

    _, by_name = _suggest(auth_client)

    assert [(i["ingredient"], i["quantity"])
            for i in by_name["Pasta"]["ingredients"]] == [
        ("2 eggs", "enough"), ("1 batch Sauce", "unknown")]
    assert by_name["Pasta"]["canMake"] is False


@pytest.mark.parametrize("brand, kept", [
    ("Lurpak", "Lurpak"), ("  Lurpak ", "Lurpak"),
    ("", None), ("  ", None), (None, None), (7, None), (["Lurpak"], None),
    ("x" * 255, "x" * 255), ("x" * 256, None),
])
def test_the_brand_edibl_sends_is_read(edibl, brand, kept):
    edibl({"items": [{"name": "Lurpak Butter", "quantity": 250, "unit": "g",
                      "product": {"name": "Lurpak Butter", "brand": brand}}]})

    (item,) = EdiblClient.from_settings().get_stock()["items"]

    assert item.get("brand") == kept
    # No brand is no key: the shape every older reader knows.
    assert ("brand" in item) is (kept is not None)


def test_a_branded_lot_answers_for_its_food_end_to_end(auth_client, edibl):
    _recipe(auth_client, "Toast", ["100 g butter"])
    for brand, state in (("Lurpak", "enough"), (None, "unknown")):
        edibl({"items": [{
            "name": "Lurpak Butter", "quantity": 250, "unit": "g",
            "baseQuantity": {"value": 250, "unit": "g"},
            "product": {"name": "Lurpak Butter", "brand": brand}}]})
        _, by_name = _suggest(auth_client)
        (butter,) = by_name["Toast"]["ingredients"]
        assert butter["quantity"] == state
        assert (butter["reason"] == "which_food") is (brand is None)
