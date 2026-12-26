"""The MCP `what_can_i_cook` tool must not outrun what the matcher established.

The tool is a thin wrapper over `POST /ai/suggest`. It used to hand an agent
"haveOnHand: 3/3" and a `missing` list — and 3/3 on hand, with nothing missing,
reads as "you can cook this" even when there is a tenth of the honey the recipe
needs or the amounts could not be compared at all.
"""
import mcp_server


def _tool(monkeypatch, suggestions):
    monkeypatch.setattr(mcp_server, "_post", lambda path, body: {
        "suggestions": suggestions, "ediblAvailable": True})
    tool = mcp_server.what_can_i_cook
    return getattr(tool, "fn", tool)()      # FastMCP wraps each tool


def _line(ingredient, quantity, short_by=None, on_hand=True, why=None):
    return {"ingredient": ingredient, "onHand": on_hand,
            "matchedOn": "name" if on_hand else None, "quantity": quantity,
            "shortBy": short_by, "reasonText": why}


BIG_BATCH = {
    "name": "Big Batch", "haveCount": 3, "totalCount": 4, "missingCount": 1,
    "coverage": 0.75, "missing": ["1 tsp vanilla"], "canMake": False,
    "shortCount": 3, "unknownCount": 1,
    "ingredients": [
        _line("3 cups honey", "short", {"quantity": 1.525, "unit": "cup"}),
        _line("8 eggs", "short", {"quantity": 2.0, "unit": ""}),
        _line("500 g flour", "unknown"),
        _line("1 tsp vanilla", "short", {"quantity": 1.0, "unit": "tsp"},
              on_hand=False),
    ],
}


def test_short_and_unchecked_amounts_are_named_not_folded_into_on_hand(monkeypatch):
    (out,) = _tool(monkeypatch, [BIG_BATCH])

    assert out["haveOnHand"] == "3/4"
    assert out["canMake"] is False
    # Not on hand at all stays where it always was...
    assert out["missing"] == ["1 tsp vanilla"]
    # ...and is not repeated as "not enough".
    assert out["notEnough"] == ["3 cups honey (short by 1.525 cup)",
                                "8 eggs (short by 2)"]
    assert out["amountNotChecked"] == ["500 g flour"]


def test_a_line_that_was_not_checked_says_why(monkeypatch):
    (out,) = _tool(monkeypatch, [{
        "name": "Bread", "haveCount": 1, "totalCount": 2, "canMake": False,
        "ingredients": [
            _line("500 g flour", "unknown", why="You have Flour, but Edibl has "
                                                "no exact amount for it."),
            _line("1 batch Glaze", "unknown", on_hand=False,
                  why="This links to a recipe that has no ingredients yet.")]}])

    assert out["amountNotChecked"] == [
        "500 g flour: You have Flour, but Edibl has no exact amount for it.",
        "1 batch Glaze: This links to a recipe that has no ingredients yet."]


def test_tap_water_is_assumed_and_not_missing(monkeypatch):
    (out,) = _tool(monkeypatch, [{
        "name": "Rice", "haveCount": 1, "totalCount": 3, "canMake": False,
        "missing": ["500 ml water", "1 tsp salt"],
        "ingredients": [
            {**_line("500 ml water", "enough", on_hand=False),
             "basis": "assumed"},
            _line("1 tsp salt", "short", on_hand=False),
            _line("200 g rice", "enough")]}])

    assert (out["missing"], out["assumed"], out["amountNotChecked"]) == (
        ["1 tsp salt"], ["500 ml water"], [])
    assert out["haveOnHand"] == "2/3"


def test_water_in_place_of_something_says_so(monkeypatch):
    said = "myMeal found no stock, so this would be made with water."
    (out,) = _tool(monkeypatch, [{
        "name": "Soup", "haveCount": 1, "totalCount": 2, "canMake": True,
        "missing": ["1 l stock or water"],
        "ingredients": [
            {**_line("1 l stock or water", "enough", on_hand=False),
             "basis": "assumed", "reason": "made_with_water",
             "reasonText": said},
            # one that is on hand already is not counted twice
            {**_line("1 cup water", "enough"), "basis": "assumed",
             "reason": "tap_water_assumed",
             "reasonText": "Tap water is assumed."}]}])

    assert (out["canMake"], out["haveOnHand"], out["missing"],
            out["assumed"]) == (
        True, "2/2", [], [f"1 l stock or water: {said}", "1 cup water"])


def test_everything_on_hand_and_not_enough_of_one_is_not_makeable(monkeypatch):
    """The case this file opens with. 3/3 on hand and nothing missing is not
    "you can cook this": the tool repeats the matcher's `canMake`, and never
    works one out from the presence count."""
    (out,) = _tool(monkeypatch, [{
        "name": "Honey cake", "haveCount": 3, "totalCount": 3,
        "missingCount": 0, "coverage": 1.0, "missing": [], "canMake": False,
        "shortCount": 1, "unknownCount": 0,
        "ingredients": [
            _line("3 cups honey", "short", {"quantity": 2.7, "unit": "cup"}),
            _line("2 eggs", "enough"), _line("200 g flour", "enough")]}])

    assert out == {"name": "Honey cake", "canMake": False, "haveOnHand": "3/3",
                   "missing": [],
                   "notEnough": ["3 cups honey (short by 2.7 cup)"],
                   "amountNotChecked": []}


def test_a_makeable_recipe_says_so(monkeypatch):
    (out,) = _tool(monkeypatch, [{
        "name": "Toast", "haveCount": 1, "totalCount": 1, "missing": [],
        "canMake": True, "ingredients": [_line("2 slices bread", "enough")]}])

    assert out == {"name": "Toast", "canMake": True, "haveOnHand": "1/1",
                   "missing": [], "notEnough": [], "amountNotChecked": []}


def test_a_suggestion_without_the_new_fields_is_still_read(monkeypatch):
    """Never `canMake` by default: absent is not true."""
    (out,) = _tool(monkeypatch, [{
        "name": "Salad", "haveCount": 1, "totalCount": 2, "missing": ["tomato"]}])

    assert out == {"name": "Salad", "canMake": False, "haveOnHand": "1/2",
                   "missing": ["tomato"], "notEnough": [], "amountNotChecked": []}
