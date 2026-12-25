"""Match recipes against on-hand inventory — "what can I cook right now?".

Inventory is owned by the companion Edibl app, not by myMeal. myMeal keeps the
matching logic (which is about recipes, its own domain) but no longer stores a
pantry. ``on_hand`` here is a list of items exactly as
``EdiblClient.get_stock()`` returns them — ``{"name", "quantity", "unit",
"expiresAt"}`` plus, from an Edibl that sends them, ``foodIdentity``,
``baseQuantity`` and ``quantityKind`` — so the matcher is agnostic to where
the inventory came from.

Two questions are answered per ingredient, and they are kept apart on purpose:

**Is it on hand?** By FOOD IDENTITY first: when foodcore names the ingredient's
food and a stock lot carries the same key from the same dataset snapshot, they
are the same food whatever either is called ("Tesco Finest Clear Honey" is
honey). Otherwise by NAME, as canonical foods rather than substrings — the rule
this module has always had, except that an aside no longer needs its comma
("salt to taste" is salt). Each ingredient reports which it was
(``matchedOn``), because a key match and a name match are not the same strength
of evidence and a screen that shows one should be able to say so.

**Is there enough?** Three states, never optimistic:

* ``enough`` — the lots that could be compared add up to at least the amount.
* ``short``  — every lot could be compared and they fall short, by ``shortBy``
  (in the recipe's own unit); or the food is not on hand at all.
* ``unknown`` — the amounts could not be compared, and so nothing is claimed.

``unknown`` is not a politer ``enough``. A recipe is ``canMake`` only when every
ingredient is ``enough``; one ``unknown`` withholds it.

Each line also says WHY (``basis``), because one ``enough`` is not a comparison
at all: a line that states no amount ("salt, to taste", "olive oil, for
frying") asks only that the food be there, so having it — any lot that is not
empty, measured or not — satisfies it. That is ``enough`` with ``basis: "no_amount_required"``,
never dressed up as ``"compared"``. It applies only when NO amount was stated:
a line whose amount exists but cannot be compared is still ``unknown``. And
either ``enough`` needs every word of the line accounted for (see "is there
enough?" below): what cannot be read is not assumed to be harmless.

What makes two amounts comparable is deliberately narrow:

* the same unit, compared directly;
* Edibl's own ``baseQuantity`` (g / ml / count) in the same dimension — myMeal
  never converts an Edibl amount between units itself, so it holds no second
  copy of Edibl's unit table;
* mass against volume only through ``food_reference.grams_per_for_key``, i.e.
  only when foodcore has identified THIS INGREDIENT's food and publishes a
  weight for the measure. No density table, no learned conversion, no scorer.

Everything else is ``unknown``: a lot with no number ("some flour"), a can against grams, a count against a weight (foodcore calls
every per-item weight an estimate), a number that counts something other than
the food ("2 dozen eggs"), a lot known only by a name in a different state
("dried mushrooms" against "Mushrooms"), an ingredient scaled by a guessed
component multiplier, and any lot from an Edibl that predates ``baseQuantity``
unless its unit is literally the recipe's.
"""
from __future__ import annotations

import math
import re
import unicodedata
from datetime import date

from . import food_reference, food_resolve, units
from .components import (component_unit_is_multiple, iter_leaf_ingredients,
                         iter_recipe_tree)

#: Edibl's base unit -> the name ``units.dimension`` uses for that dimension.
_BASE_DIMENSION = {"g": "weight", "ml": "volume", "count": "count"}

#: How far a bracketed conversion may sit from the amount it converts and
#: still be that amount again: "1 cup (250 ml)", "1 lb (450 g)", "1 oz (30
#: g)" are all rounded, by up to about a tenth.
_SAME_MEASURE = 0.15

#: Grams per millilitre of the lightest and heaviest things a recipe measures
#: by the cup — popped corn and loose herbs at one end, salt at the other —
#: with room to spare. Not a conversion: only what a weight and a volume
#: written side by side must lie between to be one amount of ANY food.
_LIGHTEST_FOOD, _HEAVIEST_FOOD = 0.02, 3.0

#: Amounts within this RELATIVE distance are the same amount.
#:
#: Not slack for the cook — it is the size of the disagreement between two unit
#: tables. Edibl says a tablespoon is 14.78676 ml and myMeal 14.7868; a quart is
#: 946.352946 against 946.353. Without it "2 tbsp" on hand does not cover a
#: recipe's "2 tbsp" once either side has been normalised, and the user is told
#: they are short by five millionths of a tablespoon. The largest such gap is
#: under 3e-6, so 1e-4 covers every one of them and is still a tenth of a gram
#: in a kilogram — far below anything a kitchen scale resolves.
_SAME_AMOUNT = 1e-4

#: A number in a line's text and the one stored beside it are the same number
#: within this relative distance: "1/3" beside a stored 0.33 is, 2 beside 6 is
#: not. Loose on purpose — it tells rounding from a different amount.
_SAME_NUMBER = 1e-2


def _amount(value) -> float | None:
    """A finite, non-negative, non-boolean number as a float, or None.

    None is "no usable number", which every caller treats as NOT COMPARABLE —
    never as zero (that would be a confident shortfall) and never as enough.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:   # json parses an integer of any length
        return None
    return number if math.isfinite(number) and number >= 0 else None


# --- is it on hand? -----------------------------------------------------------

def days_left(expires_at, today: date) -> int | None:
    """Whole days from ``today`` until ``expires_at`` (ISO date/datetime); may be
    negative (already expired). None when there is no parseable date."""
    if not expires_at:
        return None
    try:
        d = date.fromisoformat(str(expires_at)[:10])
    except ValueError:
        return None
    return (d - today).days


def _name_index(on_hand: list[dict]) -> dict[str, list[int]]:
    """Canonical food key -> positions of the on-hand items known by it.

    The raw name is indexed too: Edibl stock is free text and may name something
    myMeal's lexicon has never heard of, where the canonical form IS the raw
    form and keeping both costs nothing.
    """
    index: dict[str, list[int]] = {}
    for pos, item in enumerate(on_hand):
        raw = (item.get("name") or "").strip().lower()
        # Drop very short tokens that would match almost any ingredient.
        if len(raw) < 3:
            continue
        for key in {raw, food_resolve.match_key(raw)}:
            if key:
                index.setdefault(key, []).append(pos)
    return index


def _identity_index(on_hand: list[dict]) -> dict[tuple[str, str], list[int]]:
    """``(foodcore key, snapshot version)`` -> positions of the lots carrying it.

    Keyed on the PAIR, so "the same key from the same snapshot" is one dict
    lookup rather than a rule someone has to remember to apply: a foodcore key
    is a provider id that a rebuilt dataset may re-point, so the same key chosen
    against a different file is evidence about that file and no other. A lot
    whose identity states no snapshot ("") can never be looked up either:
    ``food_reference.food_identity`` refuses to return a blank version, so no
    ingredient ever asks for that pair, and the lot is matched by name.
    """
    index: dict[tuple[str, str], list[int]] = {}
    for pos, item in enumerate(on_hand):
        identity = item.get("foodIdentity")
        if not isinstance(identity, dict):
            continue
        key, version = identity.get("foodKey"), identity.get("datasetVersion")
        if isinstance(key, str) and isinstance(version, str):
            index.setdefault((key, version), []).append(pos)
    return index


def _ingredient_keys(ing) -> set[str]:
    """Every canonical food key this ingredient could be known by.

    Canonical keys rather than a text haystack, because a haystack can only be
    searched by substring and substring is exactly what gets this wrong: "rice"
    appears in "rice vinegar" and "egg" in "eggplant", so having one reported
    the other as covered. Comparing whole canonical foods cannot do that, while
    still matching "2 large eggs" to on-hand "egg" and "Vietnamese cinnamon" to
    on-hand "cinnamon" — the cases a substring search was really there for.
    """
    texts = [ing.display or ""]
    if ing.food:
        texts.append(ing.food.name or "")
        # aliases_of, not a fourth hand-rolled CSV split — this was the last one.
        texts += food_resolve.aliases_of(ing.food)
    keys = set()
    for text in texts:
        key = food_resolve.match_key(text)
        if key:
            keys.add(key)
    return keys


def _name_matches(ing, names: dict[str, list[int]]) -> list[int]:
    """Positions of the on-hand items that are the same food as `ing` BY NAME.

    A name is canonicalised by dropping what follows a comma, so "salt, to
    taste" has always been salt and "Salt to taste" never was. The same aside
    without its comma is the same line, so it is tried with the aside gone.
    """
    keys = _ingredient_keys(ing)
    display = (getattr(ing, "display", "") or "").lower()
    bare = _ASIDE_RE.sub(" ", display)
    if bare != display:
        keys.add(food_resolve.match_key(bare))
    return sorted({pos for key in keys for pos in names.get(key, ())})


def _food_text(ing) -> str:
    """The text that names this ingredient's food, for foodcore.

    The line as written, minus its amount — the same text ``units.to_grams``
    weighs — so an ingredient is matched as the food it is weighed as. The
    structured ``food`` row is only the fallback for a line with no text: its
    name is canonical, and canonicalising drops the words ("dried", "cooked")
    that foodcore needs to tell two foods apart.
    """
    display = (getattr(ing, "display", "") or "").strip()
    if display:
        return (units.parse_line(display)["rest"] or display).strip()
    food = getattr(ing, "food", None)
    return (getattr(food, "name", "") or "").strip()


# --- is there enough? ---------------------------------------------------------

# ``enough`` is only ever reached by POSITIVE PROOF, and the proof is read off
# the line AS WRITTEN. Canonicalising a name throws text away — everything
# after a comma, everything in brackets — and an amount lives in exactly that
# text as readily as anywhere else: "flour, a pound", "eggs (three)", "200 g
# butter, plus 50 g for greasing". Recognising the phrasings that state an
# amount was tried twice and missed the next one each time, so the test is the
# other way round. Every word of the line has to be accounted for:
#
#   * the ONE amount at the front, which must be the amount the row stores;
#   * the food — a name the lexicon lists, the very name of a lot it matched,
#     or a name foodcore gives the food;
#   * words from the closed lists below, none of which can change how much is
#     asked for.
#
# Anything else — a digit, a number in words, a measure, "plus", a word nobody
# here has heard of — and the line's amount is ``unknown``. A word missing
# from these lists costs a line its verdict; it can never invent one.

#: Characters that do nothing but separate words.
_SEPARATORS = frozenset(",;:.()[]'’\"-–—/!")

#: How the food is cut, worked, kept or sized. None of these says how much.
#: ("Heaped", "packed", "scant" and "generous" are deliberately absent: they
#: change what a cup holds. So is "whole": see below.)
_PREPARATION = frozenset({
    "chopped", "diced", "sliced", "minced", "crushed", "grated", "shredded",
    "peeled", "trimmed", "halved", "quartered", "cubed", "torn", "beaten",
    "sifted", "mashed", "zested", "juiced", "pitted", "cored", "seeded",
    "deseeded", "rinsed", "drained", "washed", "divided", "squeezed",
    "picked", "sieved", "shelled",
    "finely", "roughly", "coarsely", "thinly", "thickly", "lightly",
    "freshly", "well", "very",
    "fresh", "ripe", "raw", "cooked", "dried", "ground", "melted", "softened",
    "chilled", "cold", "cooled", "warm", "lukewarm", "hot", "boiling",
    "toasted", "plain", "salted", "unsalted",
    "large", "medium", "small",
})

#: Words in front of an amount that leave it the amount it was. ("Scant",
#: "heaping" and "generous" do not, here as behind the number.)
_HEDGES = frozenset({"about", "around", "approximately", "approx", "roughly"})

#: Where an aside stood, once it is gone: "peeled and <cut into chunks>" has
#: to remember that the "and" joined two things said about the potatoes.
_ASIDE = "~"

#: Beside a stated amount "whole" is a grade: "1 cup whole milk", "200 g whole
#: almonds", "2 whole eggs". With no amount it IS one — "whole chicken" asks
#: for a chicken, and a few grams of chicken are not that.
_GRADE_BESIDE_AN_AMOUNT = frozenset({"whole"})

#: Grades a line that asks for NO amount may name while the pantry holds the
#: plain thing: having salt is having something to season with, whichever salt
#: the recipe would have liked. Never used to compare amounts — a teaspoon of
#: kosher salt is half the salt a teaspoon of table salt is.
_GRADE_RE = re.compile(
    r"\b(?:extra virgin|kosher|sea|table|coarse|flaky|cracked)\b")

#: What a line says ABOUT the food rather than of it: why it is there, that it
#: may be left out, how it is cut. Matched against the words of the line with
#: its punctuation gone, so "salt to taste" reads as "salt, to taste" does.
_ASIDE_RE = re.compile(
    r"\b(?:(?:or )?to taste|as needed|optional|(?:at )?room temperature"
    r"|to (?:serve|garnish|drizzle|fry|grease|dust|finish|season|decorate)"
    r"|for (?:the )?(?:serving|garnish|garnishing|frying|greasing|dusting"
    r"|drizzling|sprinkling|brushing|finishing|seasoning|decorating|cooking"
    r"|pan|tin)"
    r"|(?:cut|sliced|chopped|torn|broken) into (?:(?:small|large|medium|thin"
    r"|thick|rough|fine|bite|size|sized) )*(?:pieces|chunks|strips|cubes"
    r"|wedges|slices|rounds|florets|batons|halves|quarters|rings))\b")

#: A food the lexicon does not list can still be vouched for — by a lot of
#: exactly that name, or by foodcore. Not when its name holds one of these:
#: neither a lot called "Two dozen eggs" nor foodcore's "Butter, stick" makes
#: "two dozen eggs" or "butter stick" a line that states no amount. Belt and
#: braces only — the proof is the accounting above, not this list.
_AMOUNT_WORDS = frozenset({
    "a", "an", "the", "some", "any", "one", "two", "three", "four", "five",
    "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen",
    "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
    "twenty", "thirty", "forty", "fifty", "hundred", "thousand", "dozen",
    "half", "halves", "quarter", "quarters", "third", "thirds", "couple",
    "few", "several", "pair", "pairs", "whole", "single", "double", "triple",
    "plus", "more", "extra", "another", "and", "or", "per", "each", "of",
    "x", "times",
})

_BRACKET_RE = re.compile(r"\(([^()]*)\)")
#: "1.000 g" is one gram in London and a kilogram in Lisbon, and nothing on the
#: line says which. A number written that way is not an amount to rely on.
_ONE_OR_A_THOUSAND_RE = re.compile(r"(?<![\d.,])[1-9]\d{0,2}[.,]\d{3}(?![\d.,])")
_POSSESSIVE_RE = re.compile(r"['’]s\b")


def _words(text: str) -> tuple[str, ...] | None:
    """The words of `text`, lower-cased and unaccented — or None when it holds
    anything that is neither a letter nor the punctuation between words: a
    digit, a fraction, a percent, plus or multiplication sign."""
    low = unicodedata.normalize("NFKD", _POSSESSIVE_RE.sub("", text.lower()))
    words, word = [], []
    for ch in low + " ":
        if unicodedata.combining(ch):
            continue
        if ch.isalpha():
            word.append(ch)
        elif ch.isspace() or ch in _SEPARATORS:
            if word:
                words.append("".join(word))
                word = []
        else:
            return None
    return tuple(words)


def _says_it_again(text: str, qty: float, unit: str) -> bool:
    """Whether `text` — a bracket, or what follows "or" — is the line's own
    amount in another measure and nothing else: "(2 sticks)" beside 1 cup,
    "(400 g)" beside 2 cans, "or 450 g" beside 1 lb.

    A measure and not one word more. And where the two CAN be compared they
    must be the same amount, or the line says two things and nobody knows
    which it means:

    * two weights, or two volumes — equal, give or take the rounding a
      conversion is printed with ("1 cup (250 ml)");
    * a weight and a volume — a density some food could have. "2 cups flour
      (250 g)" is flour; "1 g rice (2 cups)" is not anything.

    A count of sticks, cans or cloves cannot be compared with anything, and is
    taken as the conversion it is always written as.
    """
    parsed = units.parse_line(text)
    if (parsed["qty"] is None or not parsed["unit"] or parsed["rest"]
            or parsed["range_hi"] is not None or parsed["alt"]):
        return False
    dim, amount = units.base_amount(parsed["qty"], parsed["unit"])
    own_dim, own = units.base_amount(qty, unit)
    if dim is None or own_dim is None:
        return True
    if dim == own_dim:
        return math.isclose(amount, own, rel_tol=_SAME_MEASURE)
    grams, millilitres = (amount, own) if dim == "weight" else (own, amount)
    return bool(millilitres) and (
        _LIGHTEST_FOOD <= grams / millilitres <= _HEAVIEST_FOOD)


def _unexplained(text: str, qty: float | None = None,
                 unit: str | None = None) -> tuple[str, ...] | None:
    """The words of a line still to be accounted for once its asides are gone
    — or None when it holds something that is not a word.

    `qty` and `unit` are the amount already read off the front of the line,
    when there was one. One thing in what follows may be a second amount and
    still say nothing new: a bracket that says the first again
    (``_says_it_again``), on a line whose own amount has a unit. "1 cup butter
    (2 sticks)" says the cup again, and "2 (400 g) cans tomatoes" says how big
    a can is. Behind a BARE number a bracket is not that — "1 (dozen) eggs" is
    twelve — so it is left in, where its digits make the line unreadable.
    """
    measured = qty is not None and bool(unit)
    if measured:
        text = _BRACKET_RE.sub(
            lambda m: (" " if _says_it_again(m.group(1), qty, unit)
                       else m.group(0)), text)
    words = _words(text)
    if words is None:
        return None
    words = tuple(_ASIDE_RE.sub(f" {_ASIDE} ", " ".join(words)).split())
    # "2 cups of milk": the "of" that hangs a food on its measure. Only there
    # — "a pinch of salt" and "juice of a lemon" keep theirs.
    return words[1:] if measured and words[:1] == ("of",) else words


def _beside_the_line(ing) -> list[str]:
    """What a row stores next to its text that is part of what the line says."""
    texts = (getattr(ing, "note", None), getattr(ing, "qualifier", None))
    return [text.strip() for text in texts if text and text.strip()]


def _need(ing, mult: float) -> tuple[bool, float | None, str | None,
                                     tuple[str, ...] | None]:
    """``(stated, amount, unit, words)`` — what the line asks for.

    ``stated`` is whether it states an amount AT ALL, kept apart from
    ``amount`` because the two ways of having no usable number mean opposite
    things. "Salt, to taste" states none: it asks for the food, not for a
    quantity of it. A line whose amount is there but unusable asked for a
    quantity nobody here can check, and that is ``unknown``. An amount is
    stated when the row stores a number, or a unit ("kg" beside no number is
    still a question about kilograms), or the text opens with one.

    ``amount`` is the stored number, scaled — and None unless it is usable AND
    is the amount the text itself opens with, when the text opens with one.
    The row and the text are stored side by side and nothing keeps them in
    step: "500 g flour" beside a stored 10 g, "2 dozen eggs" beside 1 dozen,
    "2 lb potatoes" beside a 2 with no unit, a number edited on one side only.
    Whichever is right, they are not one amount, so there is none to compare.
    A range's low end is the stored number and is what is compared; a range
    that runs downwards is not an amount. A row whose text opens with no
    amount (display "flour", 200, g) is taken at its word.

    ``unit`` is None for a bare count, a canonical unit where ``units`` knows
    the word, and otherwise the word as written, lower-cased: it can still be
    compared with a lot in the very same unit.

    ``words`` is every word of the text not yet accounted for — the amount at
    the front and the asides are gone — or None when the text holds something
    unreadable, or there is no text. Whether they name the food is the
    caller's question (``_named_food``), and until they do nothing is
    ``enough``.
    """
    raw = getattr(ing, "quantity", None)
    stored = _amount(raw)
    row = getattr(ing, "unit", None)
    name = ((getattr(row, "name", "") or getattr(row, "abbreviation", "") or "")
            if row is not None else "")
    unit = units.canonical_unit(name) or name.strip().lower() or None
    if unit == "count":
        # A unit row that says "count" is a bare count.
        unit = None
    text = (getattr(ing, "display", "") or "").strip()
    parsed = units.parse_line(text)
    written = _amount(parsed["qty"])
    written_unit, rest = parsed["unit"], parsed["rest"]
    if written is not None and not written_unit and unit \
            and units.canonical_unit(unit) is None:
        # The row's own unit is a word `units` does not know — a household's
        # "punnet", "dozen", "tub" — so the parser left it in the text. Right
        # behind the number it is the unit, and it is this row's.
        own = re.match(rf"{re.escape(unit)}(?:e?s)?\b\s*", rest, re.IGNORECASE)
        if own:
            written_unit, rest = unit, rest[own.end():]
    if _ONE_OR_A_THOUSAND_RE.search(text):
        words = None
    elif written is None:
        words = _unexplained(text)
    else:
        words = _unexplained(rest, written, written_unit)
        # What the parser stepped over to reach the number is part of the line
        # too: "about", and a bracket — "(plus 500 g for dusting) 1 g flour".
        front = _unexplained(parsed["prefix"])
        words = None if words is None or front is None else words + tuple(
            word for word in front if word not in _HEDGES)
    # The editor writes a row's note and its variety into the line; a row from
    # elsewhere may carry one the line does not, and "three" is as much an
    # amount there as anywhere.
    for beside in _beside_the_line(ing):
        if words is not None and not re.search(
                rf"(?<!\w){re.escape(beside)}(?!\w)", text, re.IGNORECASE):
            more = _unexplained(beside)
            words = None if more is None else words + more
    stated = bool(raw) or unit is not None or written is not None
    qty = stored or None
    if written is not None:
        high = parsed["range_hi"]
        if qty is None or written_unit != unit \
                or (high is not None and high < written) \
                or not math.isclose(written, qty, rel_tol=_SAME_NUMBER) \
                or (parsed["alt"] and not (written_unit and _says_it_again(
                    parsed["alt"], written, written_unit))):
            # ("1 lb beef, or 450 g" is one amount said twice. "1 lb beef, or
            # 900 g" is not, and "1 egg, or 500 g" cannot be shown to be.)
            qty = None
    # Checked again after scaling: a component multiplier can take a finite
    # amount to infinity, and nothing downstream may see that as a number.
    qty = _amount(qty * mult) if qty and isinstance(mult, (int, float)) else None
    return stated, (qty if qty and qty > 0 else None), unit, words


def _food_words(words: tuple[str, ...], stated: bool) -> tuple[str, ...]:
    """`words` without the ones that only say how the food is prepared."""
    harmless = _PREPARATION | {_ASIDE} | (
        _GRADE_BESIDE_AN_AMOUNT if stated else frozenset())
    kept = []
    for at, word in enumerate(words):
        if word in harmless:
            continue
        # "drained and rinsed", "peeled and finely chopped": an "and" that
        # joins two of them. "Salt and pepper" is two foods and stays.
        if word == "and" and 0 < at < len(words) - 1 \
                and words[at - 1] in harmless and words[at + 1] in harmless:
            continue
        kept.append(word)
    return tuple(kept)


def _named_food(words: tuple[str, ...] | None,
                stated: bool) -> tuple[bool, str] | None:
    """The food a line's remaining words name, or None when some word is left
    unexplained — which is what makes a line's amount ``unknown``.

    ``(True, name)``: the lexicon lists it, as a food or as another name for
    one, so every lot the line matched is a lot of it. ``(False, name)``: the
    lexicon does not, and the name still has to be vouched for by a lot called
    exactly that or by foodcore (``rank_recipes``) — "kosher salt" against a
    lot named "Kosher salt", a food this lexicon has never heard of against
    its own lot.

    A line that states no amount may also name a GRADE of a listed food
    (``_GRADE_RE``): "flaky sea salt, to taste" is satisfied by salt.
    """
    if words is None:
        return None
    # As written first: "plain flour", "ground beef" and "dried oregano" are
    # foods in their own right, not flour, beef and oregano prepared.
    written = " ".join(word for word in words if word != _ASIDE)
    if written and food_resolve.is_known(written):
        return True, written
    core = _food_words(words, stated)
    if not core:
        # No food named at all — which is every row with no line. Whatever was
        # typed into such a row's food box was canonicalised when it was
        # saved, "(three)" and all, so there is nothing left to read and
        # nothing proved.
        return None
    name = " ".join(core)
    if food_resolve.is_known(name):
        return True, name
    if not stated:
        plain = " ".join(_GRADE_RE.sub(" ", name).split())
        if plain and food_resolve.is_known(plain):
            return True, plain
    if any(word in _AMOUNT_WORDS or units.canonical_unit(word) for word in core):
        return None
    return False, name


def _lot_name(item: dict) -> str:
    """A lot's own name in the form ``_named_food`` reports one, or ""."""
    name = item.get("name")
    words = _words(name) if isinstance(name, str) else None
    return food_resolve.fold(" ".join(_food_words(words, True))) if words else ""


def _holds_some(item: dict) -> bool | None:
    """Whether this lot is the food BEING THERE: True, False, or None when
    Edibl itself does not know.

    For a line that asks for no amount, having the food is the whole
    requirement, so what counts as having it has to be said exactly:

    * False — a confident zero. A lot Edibl measured at nothing is a record of
      something that ran out, not a supply.
    * None — Edibl's quantity kind ``unknown``: "we don't even know if we have
      it". (``presence`` is the opposite claim — "there is some" — and is True.)
    * True — everything else, an unmeasured lot included.

    An Edibl too old to send ``quantityKind`` cannot say ``unknown``, so its
    lots are True unless they are a zero.
    """
    amounts = [_amount(item.get("quantity"))]
    base = item.get("baseQuantity")
    if isinstance(base, dict):
        amounts.append(_amount(base.get("value")))
    if 0.0 in amounts:
        return False
    return None if item.get("quantityKind") == "unknown" else True


def _scale_is_a_guess(recipe) -> bool:
    """True when some component row in `recipe`'s tree is in a unit that does
    not count whole batches ("3 cups stock").

    ``components`` reads such a row as 1x and says in so many words that 1x is
    a conservative guess, not the answer — the recipe's yield is not recorded.
    A guessed multiplier cannot support "there is enough".
    """
    for sub, _ in iter_recipe_tree(recipe):
        for ing in sub.ingredients:
            if getattr(ing, "ref_recipe_id", None) and not component_unit_is_multiple(
                    getattr(getattr(ing, "unit", None), "name", None)):
                return True
    return False


def _lot_in_need_unit(item: dict, need_unit: str | None,
                      grams_of) -> float | None:
    """One lot's amount expressed in the recipe's unit, or None when the two
    cannot be compared. None is never zero: the caller reports ``unknown``.
    """
    # The very same unit: no conversion, so no factor to disagree about. An
    # EXACT string match, not ``canonical_unit`` — that reads "c" as cup, and
    # in a pantry "c" is at least as likely to be a can.
    raw_unit = item.get("unit")
    if need_unit and isinstance(raw_unit, str) \
            and raw_unit.strip().lower() == need_unit:
        same = _amount(item.get("quantity"))
        if same is not None:
            return same
    base = item.get("baseQuantity")
    if not isinstance(base, dict):
        return None
    base_unit = base.get("unit")
    value = _amount(base.get("value"))
    lot_dim = _BASE_DIMENSION.get(base_unit) if isinstance(base_unit, str) else None
    if value is None or lot_dim is None:
        return None
    if need_unit is None:
        # A bare count against a count. That the number counts the FOOD — and
        # not rashers, dozens or cans of it — is settled before a line gets
        # here: a line with a word left unexplained is never assessed.
        return value if lot_dim == "count" else None
    need_dim, per_unit = units.base_amount(1.0, need_unit)
    if need_dim is None:
        return None   # a clove, a can, a "large": comparable unit-for-unit only
    if lot_dim == need_dim:
        return value / per_unit
    # Mass against volume. ONE factor per lot, read in the one direction the
    # comparison needs, because foodcore's two directions do not always invert
    # (Edibl's ADR-0006: USDA publishes per-food portions that contradict each
    # other, and round-tripping them loses stock).
    if lot_dim == "weight" and need_dim == "volume":
        grams = grams_of(need_unit)               # g per ONE recipe unit
        return value / grams if grams else None
    if lot_dim == "volume" and need_dim == "weight":
        grams = grams_of("ml")                    # g per ml of this food
        return value * grams / per_unit if grams else None
    return None


def _assess(need_qty: float | None, need_unit: str | None, lots: list[tuple],
            claimed: dict[int, float], grams_of,
            unsure: frozenset[int] = frozenset()):
    """``(state, short_by, missing_fraction)`` for one ingredient line.

    ``lots`` is ``[(position, item)]``; a position in ``unsure`` is on hand but
    its amount is not evidence about this line (see ``rank_recipes``), so it is
    never compared. ``claimed`` is this RECIPE's ledger —
    position -> the fraction of that lot earlier lines have already used — and
    is updated here, so a recipe that lists flour twice (200 g for the dough,
    50 g for dusting) is not told it has enough for each line separately out of
    the same 220 g bag. A fraction keeps the ledger free of units: two lines may
    ask for the same lot in cups and in grams.
    """
    if need_qty is None:
        # An amount was stated and is not one that can be used: no number,
        # not a usable one, or not the one the line's own text opens with. (A
        # line that states NO amount never reaches here: see ``rank_recipes``.)
        return "unknown", None, 0.0
    available, uncomparable = [], False
    for pos, item in lots:
        whole = (None if pos in unsure else
                 _lot_in_need_unit(item, need_unit, grams_of))
        if whole is None:
            uncomparable = True
        elif whole > 0:
            unclaimed = max(0.0, 1.0 - claimed.get(pos, 0.0))
            available.append((pos, whole, whole * unclaimed))
    have = sum(left for _, _, left in available)
    # Claim what this line uses, first lot first, whatever the verdict: a line
    # that is short still takes what there was.
    owed = need_qty
    for pos, whole, left in available:
        take = min(left, owed)
        if take > 0:
            claimed[pos] = claimed.get(pos, 0.0) + take / whole
            owed -= take
    if have >= need_qty * (1.0 - _SAME_AMOUNT):
        return "enough", None, 0.0
    if uncomparable:
        # Some of it could not be counted, so the total is a floor, not a fact.
        return "unknown", None, 0.0
    missing = need_qty - have
    return "short", max(round(missing, 3), 0.001), missing / need_qty


def rank_recipes(recipes: list, on_hand: list[dict],
                 today: date | None = None) -> list[dict]:
    """Rank recipes by whether — and how nearly — the inventory can make them.

    Each result keeps the presence fields it has always had (``haveCount``,
    ``totalCount``, ``missingCount``, ``coverage``, ``missing``) with their
    meaning unchanged — an ingredient is "had" when a lot of that food is on
    hand in any amount — and adds ``canMake``, ``shortCount``, ``unknownCount``
    and one ``ingredients`` entry per line saying how it matched, whether
    there is enough, and on what basis.

    Order: what can be made outright; then the most of the recipe on hand
    (``coverage``, the order this list always had); then the fewest lines
    short; then the fewest unverified amounts; then the smallest total
    shortfall. One that only MIGHT be makeable never outranks one that is.
    Name and id break every remaining tie, so the same inputs always rank the
    same.
    """
    names = _name_index(on_hand)
    identities = _identity_index(on_hand)
    stocked_keys = frozenset(key for key, _ in identities)
    # A lot past its date is still on the shelf — it counts as on hand, as it
    # always has — but it is not a supply anyone should be told to cook from.
    today = today or date.today()
    expired = frozenset(
        pos for pos, item in enumerate(on_hand)
        if (days_left(item.get("expiresAt"), today) or 0) < 0)
    key_states: dict[tuple[str, str], frozenset[str]] = {}

    def states_of_its_key(item: dict) -> frozenset[str]:
        identity = item.get("foodIdentity")
        if not isinstance(identity, dict):
            return frozenset()
        pair = (identity.get("foodKey"), identity.get("datasetVersion"))
        if not all(isinstance(part, str) for part in pair):
            return frozenset()
        if pair not in key_states:
            key_states[pair] = food_reference.identity_states(*pair)
        return key_states[pair]
    matched: dict[str, tuple[str, str] | None] = {}
    weighed: dict[str, tuple[str, str] | None] = {}
    lot_names: dict[int, str] = {}

    def vouched_for(name: str, identity, by_identity, fresh) -> frozenset[int]:
        # The lots that make `name` — words the lexicon does not list — the
        # name of a food all the same: a lot called exactly that, or a lot
        # keyed to a food foodcore itself calls that.
        for pos in fresh:
            if pos not in lot_names:
                lot_names[pos] = _lot_name(on_hand[pos])
        folded = food_resolve.fold(name)
        keyed = bool(identity) and food_reference.is_a_name_of(name, identity[0])
        return frozenset(pos for pos in fresh if lot_names[pos] == folded
                         or (keyed and pos in by_identity))

    def identity_to_match(text: str):
        # foodcore is only asked which food a line is when the answer can
        # matter. To MATCH, that is when some lot carries an identity — and
        # then only for a text that could resolve to one of those keys
        # (`among`): a resolution is a full scan of the dataset the first time
        # a food is seen, and a household's recipe book is thousands of lines.
        if not stocked_keys or not text:
            return None
        if text not in matched:
            matched[text] = food_reference.food_identity(text, among=stocked_keys)
        return matched[text]

    def identity_to_weigh(text: str):
        # To WEIGH — a lot in grams against a line in cups — whatever the food
        # is, but only once such a pair has actually turned up.
        if text not in weighed:
            weighed[text] = food_reference.food_identity(text) if text else None
        return weighed[text]

    scored = []
    for recipe in recipes:
        # Expand linked components so a sub-recipe's ingredients count toward the
        # match (a French onion soup that links a stock recipe is judged on the
        # stock's ingredients too, not one opaque "stock" line).
        leaves = list(iter_leaf_ingredients(recipe))
        if not leaves:
            continue
        # Which leaves came through a component row whose multiplier is a
        # guess is not something the expansion reports, so when any row in the
        # tree is one, every leaf from a sub-recipe is treated as unscaled.
        guessed = _scale_is_a_guess(recipe)
        claimed: dict[int, float] = {}
        lines, missing = [], []
        have = short = unknown = 0
        shortfall = 0.0
        for ing, mult in leaves:
            text = _food_text(ing)
            identity = identity_to_match(text)
            by_identity = identities.get(identity, [])
            by_name = _name_matches(ing, names)
            positions = sorted(set(by_identity) | set(by_name))
            stated, need_qty, need_unit, words = _need(ing, mult)
            if guessed and getattr(ing, "recipe_id", recipe.id) != recipe.id:
                need_qty = None
            basis = None

            def grams_of(unit, _text=text):
                identity = identity_to_weigh(_text)
                return (food_reference.grams_per_for_key(unit, identity[0])
                        if identity else None)

            if positions:
                have += 1
                # Only lots still in date are counted; when none is, the
                # verdict below is about the expired ones and says `unknown`.
                fresh = [p for p in positions if p not in expired]
                counted = fresh or positions
                # The weakest link: `identity` only when EVERY lot counted was
                # matched by key. One lot matched by name makes the line a name
                # match, because the verdict below may rest on that lot.
                matched_on = ("identity" if set(counted) <= set(by_identity)
                              else "name")
                # A name match is a match of CANONICAL names, which drop
                # "dried", "cooked", "canned". That is right for "do I have
                # it" and wrong for "do I have enough": 150 g of mushrooms is
                # not 100 g of dried mushrooms. A lot matched only by name is
                # on hand with its amount unjudged when its name declares a
                # different state from the line — or when the name is silent
                # and the key it carries is not: a lot called "Rice" and keyed
                # to cooked rice is not 200 g of the rice the recipe means.
                # A note is part of the line ("100 g mushrooms", noted "dried")
                # and no part of what the key was looked up from: a state only
                # the note declares is asked of every lot, keyed or not.
                named_states = food_reference.declared_states(text)
                states = named_states | food_reference.declared_states(
                    " ".join(_beside_the_line(ing)))
                unsure = frozenset(
                    p for p in fresh
                    if (p not in by_identity or states != named_states)
                    and (food_reference.declared_states(
                            on_hand[p].get("name") or "") != states
                         or states_of_its_key(on_hand[p]) - states))
                # Which of those lots the line's own words are proved to
                # name. All of them when the lexicon lists the name; otherwise
                # only the ones that vouch for it; none when a word is left
                # unexplained — and then nothing below can say `enough`.
                named = _named_food(words, stated)
                if named is None:
                    proven = frozenset()
                elif named[0]:
                    proven = frozenset(fresh)
                else:
                    proven = vouched_for(named[1], identity, by_identity, fresh)
                if not proven:
                    # Everything that matched is past its date — it is there,
                    # and whether it is usable is not this module's to say —
                    # or the line says something nobody here can read.
                    state, short_by, fraction = "unknown", None, 0.0
                elif not stated:
                    # No amount asked for, so there is nothing to compare and
                    # nothing to spend from the ledger: having the food — any
                    # lot that is not empty, a presence-only one included — is
                    # the requirement.
                    held = {_holds_some(on_hand[p]) for p in proven}
                    if True in held:
                        state, short_by, fraction = "enough", None, 0.0
                        basis = "no_amount_required"
                    elif None in held:
                        state, short_by, fraction = "unknown", None, 0.0
                    else:
                        state, short_by, fraction = "short", None, 1.0
                else:
                    # A lot the words do not name is there, uncounted: what
                    # the others add up to is then a floor, not a total.
                    state, short_by, fraction = _assess(
                        need_qty, need_unit,
                        [(p, on_hand[p]) for p in fresh], claimed, grams_of,
                        unsure=unsure | (frozenset(fresh) - proven))
                    if state != "unknown":
                        basis = "compared"
            else:
                # Not on hand at all: short by the whole amount, when there is
                # one to state.
                missing.append(ing.display)
                matched_on, state, fraction = None, "short", 1.0
                short_by = round(need_qty, 3) if need_qty else None
            short += state == "short"
            unknown += state == "unknown"
            shortfall += fraction
            lines.append({
                "ingredient": ing.display,
                "onHand": bool(positions),
                "matchedOn": matched_on,
                "quantity": state,
                "basis": basis,
                "shortBy": ({"quantity": short_by, "unit": need_unit or ""}
                            if short_by is not None else None),
            })
        total = len(leaves)
        scored.append({
            "recipeId": recipe.id,
            "name": recipe.name,
            "slug": recipe.slug,
            "haveCount": have,
            "totalCount": total,
            "missingCount": total - have,
            "coverage": round(have / total, 3),
            "missing": missing,
            "canMake": short == 0 and unknown == 0,
            "shortCount": short,
            "unknownCount": unknown,
            "ingredients": lines,
            "_shortfall": shortfall,
        })
    # What can be made outright, first. Then how much of the recipe is on
    # hand — the order this list has always had, so a recipe that cannot be
    # made sits where it did before amounts were compared, and one missing a
    # single line of one ("Toast", 0 of 1) does not outrank one with ten of
    # twelve. Only between recipes equally on hand do amounts decide: fewest
    # lines short, then fewest unchecked, then the smallest total shortfall
    # (each short line's missing fraction; 1 for a line not on hand). Name and
    # id make it total, so the same inputs always give the same order.
    #
    # `canMake` is spelled out though the three terms after it already imply
    # it (it IS full coverage with nothing short and nothing unknown): the
    # first promise this ranking makes should not rest on a derivation.
    scored.sort(key=lambda s: (
        not s["canMake"], -s["coverage"], s["shortCount"], s["unknownCount"],
        round(s["_shortfall"], 6), (s["name"] or "").lower(),
        str(s["recipeId"])))
    for s in scored:
        del s["_shortfall"]
    return scored


def rank_use_it_up(recipes: list, expiring: list[dict]) -> list[dict]:
    """Rank recipes by how many of the (expiring) items they would use up.

    ``expiring`` items may carry a ``daysLeft`` so the soonest-to-expire item a
    recipe uses can break ties. Recipes that use none of the items are dropped.
    """
    # Map each searchable name back to its item so we can report what's used.
    by_name = {}
    for item in expiring:
        raw = (item.get("name") or "").strip().lower()
        if len(raw) < 3:
            continue
        by_name.setdefault(raw, item)
        key = food_resolve.match_key(raw)
        if key:
            by_name.setdefault(key, item)
    scored = []
    for recipe in recipes:
        # Expand components, exactly as rank_recipes does. These two ranked the
        # same recipes by different rules: a dish whose sub-recipe used the
        # expiring item was suggested by "what can I cook" and silently absent
        # from "use it up".
        ings = [ing for ing, _ in iter_leaf_ingredients(recipe)]
        if not ings:
            continue
        used = set()
        for ing in ings:
            used |= _ingredient_keys(ing) & set(by_name)
        if not used:
            continue
        used_items = [by_name[n] for n in used]
        soonest = min((i.get("daysLeft") for i in used_items
                       if i.get("daysLeft") is not None), default=None)
        scored.append({
            "recipeId": recipe.id,
            "name": recipe.name,
            "slug": recipe.slug,
            "uses": sorted({by_name[n].get("name") for n in used}),
            "usesCount": len(used),
            "soonestDaysLeft": soonest,
        })
    # Most items used first; then the one racing the soonest expiry.
    scored.sort(key=lambda s: (-s["usesCount"],
                               s["soonestDaysLeft"] if s["soonestDaysLeft"] is not None else 999))
    return scored
