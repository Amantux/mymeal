"""Every way a recipe line states an amount, and what may be said about it.

`enough` is the one verdict that tells someone to start cooking, so it is the
one that has to be PROVED: every word of the line accounted for, one amount,
the same amount the row stores. This file is where that is held down — not by
listing the phrasings that are wrong, which was tried twice and missed the
next one each time, but from both ends:

* a table of lines as people write them (``fixtures/pantry_lines.py``), each
  with the only verdict that is right for it; and
* a generated sweep — every food x every way of wording an amount x every
  place a line can put it x every shape the row can be stored in — against a
  pantry that holds almost nothing, asserting the one thing that must never
  happen: `canMake`.
"""
from types import SimpleNamespace

import pytest
from fixtures import pantry_lines as corpus
from test_pantry_match import (  # noqa: F401 - `dataset` is this file's too
    _Recipe,
    _Unit,
    count,
    dataset,
    grams,
    lot,
    ml,
)

from app.services import inventory, units


def _stock(rows):
    made = []
    for name, amount, unit in rows:
        if unit == "g":
            made.append(grams(name, amount))
        elif unit == "ml":
            made.append(ml(name, amount))
        elif unit == "count":
            made.append(count(name, amount))
        elif unit == "presence":
            made.append(lot(name, None, "count", kind="presence"))
        else:
            made.append(lot(name, amount, unit))
    return made


def _row(display, **stored):
    """A recipe of one row. With nothing in `stored` it is what the API saves
    for a pasted line: the amount parsed off the front of it."""
    recipe = _Recipe("R", []).add(display)
    row = recipe.ingredients[0]
    for name, value in stored.items():
        if name == "unit":
            value = _Unit(value) if value else None
        elif name == "food":
            value = SimpleNamespace(name=value, aliases="")
        elif name == "quantity":
            value = value or 0.0
        setattr(row, name, value)
    return recipe


def _verdict(recipe, stock):
    (got,) = inventory.rank_recipes([recipe], _stock(stock))
    (line,) = got["ingredients"]
    # The two can never disagree: a recipe is makeable exactly when its one
    # line is `enough`.
    assert got["canMake"] is (line["quantity"] == "enough")
    return line["onHand"], line["quantity"], line["basis"]


_LINES = (corpus.AMOUNT_NOT_AT_THE_FRONT + corpus.SECOND_AMOUNT
          + corpus.FRACTIONS_AND_RANGES + corpus.PLAIN_AMOUNTS
          + corpus.PACK_SIZES + corpus.TWO_MEASURES + corpus.FAT + corpus.PREPARED
          + corpus.SOME_OF_IT + corpus.PIECES
          + corpus.PAIRS + corpus.SPOONFULS + corpus.VARIETIES)


@pytest.mark.parametrize("written, stock, verdict", _LINES)
def test_a_line_as_written(written, stock, verdict):
    assert _verdict(_row(written), stock) == verdict


@pytest.mark.parametrize("written, stock, verdict", _LINES)
def test_the_same_line_declared_prose_is_never_better_off(
        written, stock, verdict):
    """A free-text row stores no amount at all. Whatever the line says, that
    must not turn it into one that asks for nothing: a line with an amount in
    it is never `enough` as prose, and one the API reads no amount off ("a
    pinch of salt", "juice of 1 lemon") is stored alike and judged alike."""
    got = _verdict(_row(written, quantity=0, unit=None, free_text=True), stock)
    saved = _row(written).ingredients[0]

    if got[2] == "assumed":
        assert "water" in written
    elif not saved.quantity and saved.unit is None:
        assert got == verdict
    else:
        assert got[1] != "enough"


@pytest.mark.parametrize("stored, stock, verdict", corpus.ROWS)
def test_a_row_whose_fields_and_text_were_stored_apart(stored, stock, verdict):
    stored = dict(stored)

    assert _verdict(_row(stored.pop("display"), **stored), stock) == verdict


@pytest.mark.parametrize("written, plain, exact", corpus.NO_AMOUNT)
def test_a_line_that_asks_for_no_amount(written, plain, exact):
    """Against a pantry of the plain foods, and against one lot named exactly
    what the line names. Both hold the food without saying how much."""
    assert _verdict(_row(written), [
        (name, None, "presence") for name in corpus.PLAIN_PANTRY]) == plain
    named = written.split(",")[0]
    for aside in (" for ", " to taste", " to serve"):
        named = named.split(aside)[0]
    assert _verdict(_row(written), [
        (named[:1].upper() + named[1:], None, "presence")]) == exact


def test_how_many_no_amount_lines_are_still_held_back():
    """The number to watch. It was 31 and 28 of 62 before a line could be read
    as naming a lot or a grade of a food; a rule that is safe and useless
    would send it back up. (Four of the ten ask for a fresh herb, of a pantry
    with a jar of "Parsley" that may be dried.)"""
    plain = sum(verdict is not corpus.HELD for _, verdict, _ in corpus.NO_AMOUNT)
    exact = sum(verdict is not corpus.HELD for _, _, verdict in corpus.NO_AMOUNT)

    assert (len(corpus.NO_AMOUNT), plain, exact) == (62, 10, 0)


def test_the_table_is_big_enough_to_mean_something():
    lines = {written for written, _, _ in _LINES + corpus.NO_AMOUNT}
    lines |= {row["display"] for row, _, _ in corpus.ROWS}

    assert len(lines) >= 150


# ------------------------------------------------------------- the sweep

#: food -> (the unit its almost-empty lot is in, amounts by how they are
#: written). Every amount is far more than ONE of that unit.
_FOODS = {
    "eggs": ("count", {
        "digit": ["3", "12", "2 dozen", "1 dozen"],
        "word": ["three", "a dozen", "two dozen", "a couple of",
                 "half a dozen", "several"],
        "fraction": ["2 1/2", "2½", "2-1/2", "1 1/2 dozen", "1½ dozen"]}),
    "onions": ("count", {
        "digit": ["2", "4", "10"],
        "word": ["two", "four", "a few", "a couple", "a dozen"],
        "fraction": ["1 1/2", "1½", "1-1/2", "2 ½"]}),
    "flour": ("g", {
        "digit": ["500 g", "500g", "2 kg", "1 lb", "2 cups", "8 oz"],
        "word": ["a pound", "half a kilo", "five hundred grams", "two cups",
                 "a cup", "a kilo"],
        "fraction": ["1 1/2 cups", "1-1/2 cups", "1½ lb", "2 1/2 kg",
                     "3/4 lb", "2-½ cups"]}),
    "butter": ("g", {
        "digit": ["250 g", "2 sticks", "1 lb", "8 oz", "1 cup"],
        "word": ["a stick", "two sticks", "half a pound", "a knob",
                 "one cup"],
        "fraction": ["1 1/2 sticks", "1-1/2 cups", "½ lb", "1/2 cup"]}),
    "milk": ("ml", {
        "digit": ["500 ml", "2 cups", "1 pint", "1 l", "500ml"],
        "word": ["a pint", "two cups", "half a litre", "a cup", "a splash"],
        "fraction": ["1 1/2 cups", "1-1/2 cups", "2½ cups", "3/4 pint",
                     "1-½ pints"]}),
    "sugar": ("g", {
        "digit": ["200 g", "1 cup", "6 oz", "3 tbsp"],
        "word": ["a cup", "one cup", "two tablespoons", "a pound"],
        "fraction": ["1 1/2 cups", "1-1/2 cups", "¾ cup", "2/3 cup"]}),
}

#: Where a line can put its amount. `{ok}` is an amount the pantry DOES hold,
#: for the lines that state one amount properly and then another.
_POSITIONS = {
    "before": "{amount} {food}",
    "before, with of": "{amount} of {food}",
    "after a comma": "{food}, {amount}",
    "in brackets": "{food} ({amount})",
    "trailing": "{food} {amount}",
    "after a colon": "{food}: {amount}",
    "after a dash": "{food} - {amount}",
    "a second amount": "{ok} {food}, plus {amount}",
    "a second amount in brackets": "{ok} {food} ({amount} more)",
    "a second amount, unseparated": "{ok} {amount} {food}",
    "in the middle": "fresh {amount} {food}, chopped",
    "with an aside": "{food}, {amount}, to taste",
}

#: How the row can be stored. `as saved` is the API's own parse of the line;
#: `prose` is a declared free-text row; `stale` is a row whose stored amount
#: the pantry covers — a number edited, or parsed, apart from its text.
_SHAPES = ("as saved", "prose", "stale")


def _shaped(written, shape, unit):
    if shape == "as saved":
        return _row(written)
    if shape == "prose":
        return _row(written, quantity=0, unit=None, free_text=True)
    return _row(written, quantity=1, unit=None if unit == "count" else unit)


@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("food", sorted(_FOODS))
def test_no_wording_of_an_amount_makes_an_almost_empty_pantry_enough(
        food, shape):
    """One of the food on the shelf — one egg, one gram, one millilitre — and
    a line that asks for far more, however it says so."""
    unit, amounts = _FOODS[food]
    stock = [(food.capitalize(), 1, unit)]
    ok = "1" if unit == "count" else f"1 {unit}"
    wrong, tried = [], 0
    for written_as, forms in sorted(amounts.items()):
        for amount in forms:
            for where, template in _POSITIONS.items():
                written = template.format(amount=amount, food=food, ok=ok)
                (got,) = inventory.rank_recipes(
                    [_shaped(written, shape, unit)], _stock(stock))
                (line,) = got["ingredients"]
                tried += 1
                if got["canMake"] or line["quantity"] == "enough":
                    wrong.append((written, written_as, where, line["basis"]))

    assert tried >= 100
    assert wrong == []


#: How a line gives the size of a pack. `{size}` is more than the shelf holds.
_PACKS = (
    "1 ({size}) {pack} {food}", "1 {pack} ({size}) {food}",
    "1 {pack} {food} ({size})", "1 {pack} {food}, or {size}",
    "1 {pack} {food} or {size}", "2 ({size}) {pack}s {food}",
    "1 x {size} {pack} {food}", "2 x {size} {pack}s {food}",
    "2 x {size} {food}", "1/2 {pack} ({size}) {food}",
    "1 ({size}) {pack} {food} ({size})", "(1 {pack}) {size} {food}",
    "1 {pack} {food} (about {size})", "1 {pack} {food}, {size}",
)


@pytest.mark.parametrize("shape", _SHAPES)
def test_no_wording_of_a_pack_size_is_met_by_a_smaller_pack(shape):
    """One can on the shelf, of a size nobody recorded, and 100 g beside it."""
    wrong, tried = [], 0
    for food in ("tomatoes", "flour", "butter", "milk"):
        for pack in ("can", "tin", "jar", "packet", "stick", "bunch"):
            stock = [(food.capitalize(), 1, pack), (food.capitalize(), 100, "g")]
            for size in ("800 g", "800g", "28 oz", "2 kg", "1-1/2 lb", "4 lb"):
                for template in _PACKS:
                    written = template.format(size=size, pack=pack, food=food)
                    row = (_row(written, quantity=1, unit=pack)
                           if shape == "stale" else _shaped(written, shape, "g"))
                    (got,) = inventory.rank_recipes([row], _stock(stock))
                    tried += 1
                    if got["canMake"]:
                        wrong.append(written)

    assert tried == 4 * 6 * 6 * len(_PACKS)
    assert wrong == []


@pytest.mark.parametrize("written, unit", [
    ("", None), ("", "batch"), ("1 ", "batch"), ("1 batch ", "batch")])
def test_no_wording_of_a_component_amount_is_met_by_one_batch(written, unit):
    """The shelf holds one batch of the sub-recipe exactly. A row that asks for
    more — in its line, on either side of the name, or in its note — whatever
    its number column says, cannot be made."""
    from test_pantry_match import _linked
    wrong, tried = [], 0
    for amount in ("2", "two", "2 batches", "two batches of", "double", "3 cups",
                   "2x", "x2", "x 2", "twice", "a couple of", "500 g", "1.5",
                   "a dozen", "plus another", "2-3", "½ more", "several"):
        for line, note in (
                (f"{amount} Dough", ""), (f"Dough {amount}", ""),
                (f"Dough ({amount})", ""), (f"Dough, {amount}", ""),
                (f"{written}Dough", amount),
                (f"{written}Dough, {amount}", ""),
                (f"{written}Dough", f"rested, {amount}")):
            tried += 1
            if _linked(line, 1 if unit else 0, unit, note)[1]:
                wrong.append((line, note))

    assert tried == 18 * 7
    assert wrong == []


@pytest.mark.parametrize("line, stock", [
    ("1 egg", [("Eggs", 1, "count")]),
    ("1 egg, beaten", [("Eggs", 1, "count")]),
    ("about 1 egg", [("Eggs", 1, "count")]),
    ("1 g flour", [("Flour", 1, "g")]),
    ("1 g (1 g) flour, sifted", [("Flour", 1, "g")]),
])
def test_a_second_amount_put_anywhere_in_a_line_is_seen(line, stock):
    """A line the pantry covers exactly, and then the same line with another
    amount dropped into every gap between its words. The parser lifts text off
    a line in several places; an amount must not leave with it."""
    assert _verdict(_row(line), stock) == corpus.ENOUGH
    words, wrong = line.split(), []
    for amount in ("three", "12", "a pound", "500 g", "two dozen", "2 1/2"):
        for frame in ("{}", "({})", "(plus {})", "plus {}", "({} more)"):
            for gap in range(len(words) + 1):
                written = " ".join(
                    words[:gap] + [frame.format(amount)] + words[gap:])
                if _verdict(_row(written), stock)[1] == "enough":
                    wrong.append(written)

    assert wrong == []


#: How recipes and packs print an amount twice.
_PRINTED = """
    1 oz/30 g, 2 oz/55 g, 2 oz/60 g, 3 oz/85 g, 4 oz/110 g, 4 oz/115 g, 4 oz/113 g,
    5 oz/140 g, 5 oz/150 g, 6 oz/170 g, 6 oz/175 g, 7 oz/200 g, 8 oz/225 g, 8 oz/227 g,
    8 oz/230 g, 9 oz/250 g, 9 oz/255 g, 10 oz/280 g, 10 oz/285 g, 12 oz/340 g,
    12 oz/350 g, 14 oz/400 g, 14.5 oz/411 g, 15 oz/425 g, 16 oz/450 g, 18 oz/500 g,
    28 oz/794 g, 28 oz/800 g, 1 lb/450 g, 1 lb/454 g, 2 lb/900 g, 2 lb/907 g,
    2.2 lb/1 kg, 3 lb/1.4 kg, 1 tsp/5 ml, 1 tbsp/15 ml, 1/4 cup/60 ml, 1/2 cup/120 ml,
    1/2 cup/125 ml, 1 cup/240 ml, 1 cup/250 ml, 2 cups/475 ml, 2 cups/500 ml,
    4 cups/1 l, 1 quart/950 ml, 1 pint/475 ml
""".replace("\n", " ").split(",")


@pytest.mark.parametrize("printed", _PRINTED)
def test_a_full_pack_is_enough_for_an_amount_printed_twice(printed):
    one, two = printed.strip().rsplit("/", 1)
    food = "milk" if two.split()[1] in ("ml", "l") else "beef"
    for first, second in (one, two), (two, one):
        for line in (f"{first} {food} ({second})", f"{first} ({second}) {food}",
                     f"{first} {food}, or {second}", f"{first}/{second} {food}"):
            if "/" in first + second and f"{first}/{second}" in line:
                continue                      # "1/2 cup/125 ml" has two slashes
            for pack in one, two:
                amount = units.parse_line(pack)
                kind, base = units.base_amount(amount["qty"], amount["unit"])
                (got,) = inventory.rank_recipes([_row(line)], _stock(
                    [(food.capitalize(), base, "g" if kind == "weight" else "ml")]))
                assert got["ingredients"][0]["quantity"] == "enough", (line, pack)


#: As British books print them: the pack is the grams, and one of 25 g is not an
#: ounce. And as American packs do: the pack is the ounces.
_METRIC = """25/1 50/2 75/3 85/3 100/4 100/3½ 115/4 125/4½ 140/5 150/5½ 175/6 200/7
    225/8 250/9 275/10 300/10½ 300/11 350/12 375/13 400/14 450/16 500/18 600/21 700/25
    750/26 900/32 1000/36""".split()
_POUNDS = {"16": "1lb", "18": "1lb 2oz", "21": "1lb 5oz", "25": "1lb 9oz", "26": "1lb 10oz",
           "32": "2lb", "36": "2lb 4oz"}
_AMERICAN = """4/113 4/115 5/142 6/170 8/225 8/226 8/227 10/283 10/285 12/340 16/450
    16/454 14/400 15/425 28/794 28/800""".split()


def _says_of(line, grams):
    (got,) = inventory.rank_recipes([_row(line)], _stock([("Butter", grams, "g")]))
    return got["ingredients"][0]["quantity"]


@pytest.mark.parametrize("printed", _METRIC)
def test_a_metric_pack_is_never_short(printed):
    grams, ounces = printed.split("/")
    ounces = _POUNDS.get(ounces, f"{ounces}oz")
    spaced = ounces.replace("oz", " oz").replace("lb", " lb")
    apart = printed in ("25/1", "50/2", "75/3", "100/4")         # 13% each
    for line in (f"{grams}g/{ounces} butter", f"{grams} g ({spaced}) butter"):
        assert _says_of(line, float(grams)) == ("unknown" if apart else "enough"), line
        assert _says_of(line, float(grams) * 1.14) == "enough", line
        assert _says_of(line, float(grams) * 0.9) == "short", line


@pytest.mark.parametrize("printed", _AMERICAN)
def test_an_american_pack_is_enough(printed):
    ounces, grams = printed.split("/")
    for line in (f"{ounces} oz ({grams} g) butter", f"{ounces} oz/{grams}g butter",
                 f"{ounces}-ounce ({grams}g) butter"):
        assert _says_of(line, float(ounces) * 28.3495) == "enough", line


def test_what_two_measures_took_is_not_short_for_the_next_line():
    """A line that may have taken more than it needs leaves the rest unsure."""
    def second(line, grams):
        (got,) = inventory.rank_recipes(
            [_row(line).add("20 g butter")], _stock([("Butter", grams, "g")]))
        return [i["quantity"] for i in got["ingredients"]]
    assert second("4 oz/125g butter", 140) == ["enough", "unknown"]
    assert second("4 oz/125g butter", 145) == ["enough", "enough"]
    assert second("4 oz/113g butter", 125) == ["enough", "short"]


def test_a_lot_that_gives_its_fat_counts_by_the_food_it_is_keyed_to():
    from app.services import food_reference

    def says(line, lot, food):
        key, version = food_reference.food_identity(food)
        (item,) = _stock([(lot, 600, "ml" if "ml" in line else "g")])
        item["foodIdentity"] = {"foodKey": key, "datasetVersion": version}
        (got,) = inventory.rank_recipes([_row(line)], [item])
        return got["ingredients"][0]["quantity"]

    butter = "Salted butter 80% fat", "salted butter"
    assert says("500 g salted butter", *butter) == "enough"
    assert says("500 g salted butter (60% fat)", *butter) == "unknown"
    # (foodcore has whole milk for any "milk", so that key says nothing.)
    assert says("250 ml whole milk", "2% milk", "milk") == "unknown"
    assert says("250 ml whole milk", "Milk 3.5%", "milk") == "enough"


#: Said of a food, each decides who may eat it. An ordinary lot is not it.
_FOR_SOME = ("vegan", "vegetarian", "dairy-free", "gluten-free", "nut-free",
             "lactose-free", "egg-free", "plant-based", "halal", "kosher",
             "soya", "sugar-free", "free from")
#: Lines that a full kitchen covers without the word.
_READ = (
    "200g/7oz {0} butter {1}, melted and slightly cooled {2}",
    "1 lb 2 oz {0} butter {1}, at room temperature {2}",
    "1 cup (227 g/8 oz) {0} butter {1}, warmed {2}",
    "2 {0} chicken breasts {1}, about 400g {2}",
    "2 x 400g/14oz tins {0} chickpeas {1}, drained and rinsed twice {2}",
    "500g {0} beef mince {1} (5% fat {2})",
    "600ml/1 pint {0} milk {1} (2% fat), plus more as needed {2}",
    "200 g {0} prawns {1}, washed and dried, tails left on {2}",
    "300 g {0} chicken breasts {1}, trimmed of excess fat {2} and cut in half",
    "200 g {0} flour {1}, sifted twice {2}",
)


@pytest.mark.parametrize("line", _READ)
def test_no_measure_or_preparation_hides_who_may_eat_it(line):
    """The word before the food, behind it, and in what is said of the measure
    or the preparation, bare and in every kind of clause."""
    stock = _stock([("Butter", 9000, "g"), ("Chicken breasts", 9000, "g"),
                    ("Chickpeas", 9000, "g"), ("Beef mince", 9000, "g"),
                    ("Milk", 9000, "ml"), ("Prawns", 9000, "g"),
                    ("Flour", 9000, "g")])

    def makes(written, note=""):
        (got,) = inventory.rank_recipes([_row(written, note=note)], stock)
        return got["canMake"]
    plain = " ".join(line.format("", "", "").split()).replace(" ,", ",")
    assert makes(plain)

    wrong, tried = [], 0
    for word in _FOR_SOME:
        for where in range(3):
            for form in ("{}", "({})", ", {}", "and {}", ", {},"):
                said = ["", "", ""]
                said[where] = form.format(word)
                written = " ".join(line.format(*said).split())
                tried += 1
                if makes(written):
                    wrong.append(written)
        if makes(plain, word):
            wrong.append((plain, word))

    assert tried == len(_FOR_SOME) * 15
    assert wrong == []


@pytest.mark.parametrize("food", sorted(_FOODS))
def test_the_sweep_is_not_passed_by_refusing_everything(food):
    """The same foods, a plain amount, a full shelf: `enough`. And the same
    line against the almost-empty one is `short`, by a comparison."""
    unit, _ = _FOODS[food]
    written = f"3 {food}" if unit == "count" else f"300 {unit} {food}"

    assert _verdict(_row(written), [(food.capitalize(), 500, unit)]) \
        == corpus.ENOUGH
    assert _verdict(_row(written), [(food.capitalize(), 1, unit)]) \
        == corpus.SHORT


def test_the_sweep_states_only_amounts_the_pantry_cannot_cover():
    """Guards the sweep itself: an amount of one or less in it would make
    `enough` the RIGHT answer and the sweep wrong to forbid it. Each is more
    than one, or is in a bigger measure than the shelf's single g, ml or
    item — a pound, a cup, a dozen."""
    for _unit, amounts in _FOODS.values():
        for amount in amounts["digit"] + amounts["fraction"]:
            parsed = units.parse_line(amount + " x")
            assert parsed["qty"] is not None, amount
            assert (parsed["qty"] > 1 or parsed["unit"] not in (None, "g", "ml")
                    or parsed["rest"] != "x"), amount
