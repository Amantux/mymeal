"""Text with long runs of spaces, digits or brackets is read in linear time, and the
patterns still read a line as they did."""
import time

import pytest

from app.api.shopping_lists import _parse_bulk_item_line
from app.services import cooking, recipe_parse, units

N = 20_000          # the patterns before took from 1 second to many minutes for these
GAP = " " * N


@pytest.mark.parametrize("read,text", [
    (cooking.parse_temperature, f"200{GAP}x"),
    (cooking.parse_temperature, f"200 degrees{GAP}x"),
    (units.parse_line, f"1 cup a{GAP}x"),
    (units.parse_line, f"a{GAP}x"),
    (units._WRITTEN_AFTER.search, f"a{GAP}x"),
    (recipe_parse._SUB_HEAD.match, f"a{GAP}x"),
    (recipe_parse._SUB_HEAD.match, f"for the {GAP}a{GAP}\n"),
    (recipe_parse._ING_HEAD.match, f"ingredients{GAP}x"),
    (recipe_parse._serves, f"serves{GAP}x"),
    (recipe_parse._serves, "0" * N + "x"),
    (recipe_parse._has_food_words, "(" * N),
    (recipe_parse._looks_like_html, f"<{GAP}!"),
    (_parse_bulk_item_line, f"0{GAP}\nx"),
    (_parse_bulk_item_line, "0" * 4000 + "\nx"),
])
def test_a_long_run_is_read_quickly(read, text):
    start = time.process_time()
    read(text)
    assert time.process_time() - start < .5


@pytest.mark.parametrize("line,food,optional", [
    ("1 cup nuts (optional)", "nuts", True), ("1 cup nuts  ( optional ) (optional)", "nuts", True),
    ("1 cup nuts , optional", "nuts", True), ("1 cup nuts", "nuts", False)])
def test_optional_is_still_read(line, food, optional):
    got = units.parse_line(line)
    assert (got["rest"], got["optional"]) == (food, optional)


@pytest.mark.parametrize("text,celsius", [
    ("Bake at 200°C", 200), ("Bake at 200 ° C", 200), ("Bake at 200 degrees  celsius", 200),
    ("Bake at 392F", 200), ("Bake at 200 minutes", None)])
def test_a_temperature_is_still_read(text, celsius):
    assert cooking.parse_temperature(text) == (celsius and pytest.approx(celsius))


@pytest.mark.parametrize("line,heading", [
    ("For the sauce", True), ("Topping :", True), ("A: B:", True), (":", False),
    ("For the", False), ("For the sauce\nmore", False), ("Topping", False)])
def test_a_sub_heading_is_still_read(line, heading):
    assert bool(recipe_parse._SUB_HEAD.match(line)) is heading


def test_an_unclosed_bracket_is_left_alone():
    assert recipe_parse._has_food_words("1 cup (flour")
    assert not recipe_parse._has_food_words("1 cup (flour)")
