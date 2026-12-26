"""Match recipes against on-hand inventory — "what can I cook right now?".

Inventory is owned by the companion Edibl app, not by myMeal. myMeal keeps the
matching logic (which is about recipes, its own domain) but no longer stores a
pantry. ``on_hand`` here is a list of items exactly as
``EdiblClient.get_stock()`` returns them — ``{"name", "quantity", "unit",
"expiresAt"}`` plus, from an Edibl that sends them, ``foodIdentity``,
``baseQuantity``, ``quantityKind`` and ``brand`` — so the matcher is agnostic to where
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

Plain tap water is the one food nobody stocks and every kitchen has: a line that
asks for it (``tap_water``) is ``enough`` with ``basis: "assumed"``, and still not
"on hand".

Each ``unknown`` line carries a ``reason`` (a code) and a ``reasonText`` (a
sentence for the user). Each ``enough`` says on what grounds (``basis``), because one ``enough`` is not a comparison
at all: a line that states no amount ("salt, to taste", "olive oil, for
frying") asks only that the food be there, so having it — any lot that is not
empty, measured or not — satisfies it. That is ``enough`` with ``basis: "no_amount_required"``, never
dressed up as ``"compared"``. It applies only when NO amount was stated:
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
from functools import lru_cache
from types import SimpleNamespace
from typing import NamedTuple

from . import food_reference, food_resolve, pantry_names, tap_water, units
from .components import (component_multiplier, component_unit_is_multiple,
                         iter_leaf_ingredients, iter_recipe_tree)
from .safety_words import line_in_full

#: Edibl's base unit -> the name ``units.dimension`` uses for that dimension.
_BASE_DIMENSION = {"g": "weight", "ml": "volume", "count": "count"}

#: How far a bracketed conversion may sit from the amount it converts and
#: still be that amount again: "1 cup (250 ml)", "1 lb (450 g)", "1 oz (30
#: g)" are all rounded, by up to about a tenth.
_SAME_MEASURE = 0.15
#: ...and how far when it is only the rounding of a print: "8 oz (227 g)", "1
#: oz (30 g)", "1 cup (250 ml)". Then a full pack by either measure is enough.
_ROUNDED = 0.06

#: The words of a lot that is, one way or another, "fat-free".
_FAT_FREE = frozenset({"fat", "free", "nonfat", "non", "no", "zero"})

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


def _name_index(on_hand: list[dict],
                shelf: list[dict] | None = None) -> dict[str, list[int]]:
    """Canonical food key -> positions of the on-hand items known by it.

    ``shelf`` is the same lots with their brands off (``_shelf``), known by
    their plain names as well: "Lurpak Unsalted Butter", "Mature Cheddar".

    The raw name is indexed too: Edibl stock is free text and may name something
    myMeal's lexicon has never heard of, where the canonical form IS the raw
    form and keeping both costs nothing.
    """
    shelf = _shelf(on_hand) if shelf is None else shelf
    index: dict[str, list[int]] = {}
    for pos, item in enumerate(on_hand):
        raw = (item.get("name") or "").strip().lower()
        # Drop very short tokens that would match almost any ingredient.
        if len(raw) < 3:
            continue
        for key in {raw, food_resolve.match_key(raw),
                    _plain_key(shelf[pos]["name"])}:
            if key:
                index.setdefault(key, []).append(pos)
    return index


def _shelf(on_hand: list[dict]) -> list[dict]:
    """The lots as the matcher reads them (``pantry_names.shelf_name``)."""
    names = [item.get("name") for item in on_hand]
    return [{**item, "name": pantry_names.shelf_name(
        name, item.get("brand")) if isinstance(name, str) else ""}
        for item, name in zip(on_hand, names)]


def _plain_key(name: str) -> str:
    """The canonical key of a food's plain name."""
    return food_resolve.match_key(pantry_names.plain(name).name)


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
    # And the food with its amount off: a food the lexicon does not list keeps
    # whatever stands in front of it, and no lot is called "4 salmon fillets".
    line = (getattr(ing, "display", "") or "").strip()
    if line and _read(line)["qty"] is not None:
        keys |= set(map(food_resolve.match_key,
                        {_food_text(ing), _read(line)["plain"]}))
    # And by its plain name: "250g strong cheddar, grated" is cheddar.
    # A boneless or smoked one is on hand too, as far as having any goes.
    bare = _bare_food(_food_text(ing))
    keys |= {_plain_key(bare), _plain_key(re.sub(
        r"\b(?:boneless|smoked)\b", " ", bare))}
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
        text = _done_to_it(_read(display)["rest"] or display).strip()
        return pantry_names.without_fat(text).strip() or text
    food = getattr(ing, "food", None)
    return (getattr(food, "name", "") or "").strip()


def _bare_food(text: str) -> str:
    """A food text as the plain name of the food it weighs the same as: "cold
    unsalted butter, cubed" is butter. What it is cut into stays unless it
    stands behind a comma ("grated cheddar" is another cupful than cheddar) —
    where the weighing never read it either."""
    head = re.split(r"[,(]", text, maxsplit=1)[0]
    words = [word for word in food_resolve.normalize_text(head).split()
             if word not in _WEIGHS_THE_SAME]
    return pantry_names.plain(" ".join(words) or head).name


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
#: change what a cup holds. So is "whole", see below, and so is "hot": hot
#: chocolate, hot sauce and hot dogs are foods.)
_PREPARATION = frozenset({
    "chopped", "diced", "sliced", "minced", "crushed", "grated", "shredded",
    "peeled", "trimmed", "halved", "quartered", "cubed", "torn", "beaten",
    "sifted", "mashed", "zested", "juiced", "pitted", "cored", "seeded",
    "deseeded", "rinsed", "drained", "washed", "divided", "squeezed",
    "picked", "sieved", "shelled", "skinned", "scrubbed", "stoned", "hulled",
    "stemmed", "whisked", "separated", "snipped", "julienned", "shaved",
    "crumbled", "flaked", "deveined", "defrosted", "thawed", "slit",
    "slightly", "lengthways", "lengthwise", "crossways", "crosswise", "diagonally",
    "finely", "roughly", "coarsely", "thinly", "thickly", "lightly",
    "freshly", "well", "very",
    "fresh", "ripe", "raw", "cooked", "dried", "ground", "melted", "softened",
    "chilled", "cold", "cooled", "warm", "lukewarm", "boiling",
    "toasted", "plain", "salted", "unsalted",
    "large", "medium", "small",
})

#: ...and the ones that leave a cupful weighing what it did.
_WEIGHS_THE_SAME = frozenset({
    "cold", "chilled", "cooled", "warm", "lukewarm", "softened", "melted",
    "salted", "unsalted",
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
    r"\b(?:(?:or )?to taste|(?:plus (?:extra|more) )?as needed|optional|(?:at )?room temperature"
    # "plus extra for frying": more of what the line is about, wanted for a
    # purpose that needs only that there be some. Never "plus 50 g for...".
    r"|(?:plus (?:extra|more) )?to (?:serve|garnish|drizzle|fry|grease|dust|finish|season|decorate)"
    r"|(?:plus (?:extra|more) )?for (?:the )?(?:serving|garnish|garnishing|frying|greasing|dusting"
    r"|drizzling|sprinkling|brushing|finishing|seasoning|decorating|cooking"
    r"|pan|tin)"
    r"|(?:cut|sliced|chopped|torn|broken) into (?:(?:small|large|medium|thin"
    r"|thick|rough|fine|bite|even|size|sized) )*(?:pieces|chunks|strips|cubes"
    r"|wedges|slices|rounds|florets|batons|halves|quarters|rings))\b")

#: The one place a number may stand and be no amount: "cut into 3cm cubes".
_CUT_TO_SIZE_RE = re.compile(
    r"\b(?:cut|sliced|chopped) into (?:about )?\d+(?:[.-]\d+)?[ -]?"
    r"(?:cm|mm|inch|in)[ -](?:thick )?"
    r"(?:pieces|chunks|cubes|slices|lengths|strips|rounds)\b", re.IGNORECASE)

#: What is done to the food in more words than one, and those words mean
#: something else anywhere but here: "tails" is a food, "dried" another one.
#: Whole clauses only, from one comma, bracket or "and" to the next, and every
#: word of them is written here, so that nothing else can be in one: "mixed
#: with 2 tbsp cream" and "with vegan butter, melted" are not.
_DONE_TO_IT_RE = re.compile(
    r"(?P<before>^|[,;(]|\band\b)\s*(?:"
    r"(?P<fresh>(?:washed|rinsed) and (?:patted )?dried|leaves picked)|patted dry"
    r"|rinsed until (?:the )?water runs clear|(?:sifted|washed|rinsed) twice"
    r"|wiped(?: clean)?|warmed|trimmed of (?:any |all )?(?:excess |visible )?fat"
    r"|(?:tails|heads|shells) (?:left )?(?:on|off|removed)"
    r"|(?:seeds|stems|stalks|stones|cores?|skins?|ends|leaves) "
    r"(?:removed|discarded|trimmed|picked)"
    r"|(?:cut|sliced|torn) in half|thawed if frozen"
    r")\s*(?=$|[,;)]|\band\b)", re.IGNORECASE)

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

#: A measure too small to run out of. "A pinch of salt" asks that there be
#: salt; nobody weighs it, and any lot that is not empty holds one.
_PINCHES = frozenset({"pinch", "dash"})
#: ...up to this many of them, scaling included: four dashes are half a
#: teaspoon, and a hundred pinches are an amount.
_A_FEW_PINCHES = 4
#: "a pinch of", "generous pinch", "one dash of", at the front of a
#: line's words. One pinch: "a few pinches" says how many without saying it.
_PINCH_RE = re.compile(
    r"^(?:an? |one )?(?:good |big |large |small |generous |tiny )?"
    r"(?:pinch|dash) (?:of )?(?=\S)")
#: A splash is not nothing, and nobody says how much it is. Two tablespoons
#: (``_A_FEW_SPOONS_ML``) is more than any, so a lot that holds that much
#: holds one.
_SPLASH_RE = re.compile(
    r"^(?:an? |one )?(?:good |big |large |small |generous |little )?"
    r"(?:splash|drizzle) (?:of )?(?=\S)")

#: Fresh herbs, by the plain name of each. A handful of one, or a small bunch,
#: is at most the bunch a shop sells; how many grams that is nobody publishes,
#: so it is compared with a lot held in bunches and with no other.
_HERBS = frozenset({
    "basil", "chives", "coriander", "dill", "mint", "parsley", "rosemary",
    "sage", "tarragon", "thyme",
})
_HANDFUL_RE = re.compile(
    r"^(?:an? |one )?(?:small )?(?:handful|bunch) (?:of )?(?=\S)")

#: What a pack is, behind the size of it: "2 x 400g tins".
_CONTAINERS = frozenset({"can", "tin", "jar", "packet", "package", "bottle"})
#: "400g can chickpeas", "125g ball of mozzarella": what the weight comes in,
#: right behind it. One of them — "400g cans" leaves out how many.
_HELD_IN_RE = re.compile(
    r"^(?:can|tin|jar|packet|pack|package|bottle|carton|tub|bag|box|pouch"
    r"|block|ball|tube|punnet|sachet)\s+(?:of\s+)?(?=[^\W\d_])", re.IGNORECASE)
_MULTIPACK_RE = re.compile(r"^(?P<x>[x×]\s*)?(?=\d)", re.IGNORECASE)

#: Two foods counted in pieces that have a name of their own, written after
#: the food instead of before it: "4 garlic cloves" is "4 cloves garlic".
_PIECE_BEHIND_RE = re.compile(
    r"^(?:(?:large|medium|small|fat|plump)\s+)?"
    r"(?:(?P<garlic>garlic)\s+cloves?|(?P<celery>celery)\s+sticks?)\b",
    re.IGNORECASE)

#: "Juice of 2 lemons" asks for two lemons.
_PART_OF_RE = re.compile(
    r"^(?:finely |freshly )?(?:grated |squeezed )?"
    r"(?:juice|zest)(?: and (?:juice|zest))? of (?:(?P<one>an? )|(?=\d))"
    r"(?P<fruit>.*\b(?:lemon|lime|orange)s?\b.*)$", re.IGNORECASE)

#: The pairs of foods that share a line without being one food. Closed, and
#: only these: "and" joins a macaroni to its cheese as readily as it joins a
#: salt to a pepper, so nothing is ever split on the word.
_PAIRS = {
    ("salt", pepper): ("salt", pepper)
    for pepper in ("pepper", "black pepper", "white pepper")}
_PAIRS.update({(b, a): names for (a, b), names in list(_PAIRS.items())})
#: What a recipe means by "pepper" when it is not counting vegetables.
_GROUND_PEPPERS = ("black pepper", "white pepper")

#: Seasonings a recipe spoons out and a shop sells by weight. For a couple of
#: spoonfuls of one of THESE, and of nothing else, a lot in grams can be
#: compared although no density is known, by assuming the heaviest a spoonful
#: could be (``_HEAVIEST_SEASONING``). Foods a kitchen also holds fresh or
#: whole under the same name are left out — "ginger", "garlic", "coriander",
#: "cardamom" — and so is bare "pepper", which is a vegetable too.
_SEASONINGS = frozenset({
    "salt", "black pepper", "white pepper", "cayenne", "cayenne pepper",
    "chilli powder", "chilli flake", "paprika", "smoked paprika",
    "curry powder", "garam masala", "cumin", "cumin seed", "coriander seed",
    "caraway seed", "fennel seed", "mustard seed", "fenugreek", "turmeric",
    "cinnamon", "nutmeg", "mace", "allspice", "cloves", "sumac", "saffron",
    "mixed spice", "five spice", "chinese five spice", "garlic powder",
    "onion powder", "oregano", "thyme", "rosemary", "sage", "marjoram",
    "basil", "dill", "mixed herbs", "italian seasoning", "mustard",
    "dijon mustard", "wholegrain mustard", "tomato puree", "tomato paste",
})
#: Those whose plain name is what the ground jar is called. Not the herbs, whose
#: jar holds leaves, nor mustard, whose jar holds the prepared one.
_SOLD_GROUND = frozenset({
    "cumin", "turmeric", "cinnamon", "nutmeg", "mace", "allspice", "cloves",
    "cayenne", "cayenne pepper", "chilli powder", "paprika", "smoked paprika",
    "curry powder", "garam masala", "mixed spice", "five spice",
    "chinese five spice", "fenugreek", "sumac", "saffron", "salt",
    "garlic powder", "onion powder",
})
#: Words that make cumin the seeds: "whole cumin" is.
_SEEDS = frozenset({"seed", "seeds", "whole"})
#: Grams per millilitre no spoonful of a seasoning reaches. The heaviest that
#: USDA SR Legacy 2018-04 publishes by the spoon is table salt, 6 g to the
#: teaspoon and 18 g to the tablespoon: 1.22 g/ml. Tomato paste is 1.08,
#: prepared mustard 1.01, and the heaviest spice, fenugreek seed, 0.75. This
#: is a quarter more than the salt, so the error is always towards needing
#: more than the recipe does: it can withhold an `enough`, never invent one.
_HEAVIEST_SEASONING = 1.5
#: ...and the most that is compared so: two tablespoons.
_A_FEW_SPOONS_ML = 30.0

#: Three that are a powder in one jar and a root, a leaf or a pod in the next.
#: Seasonings when the line says "ground", and only a ground lot is one then.
_ALSO_FRESH = frozenset({"ginger", "coriander", "cardamom"})

#: Foods bought, and counted, by the head.
_HEADS = frozenset({"broccoli", "cauliflower", "lettuce", "cabbage"})

#: Words on a lot's label that leave it the food a recipe means by its plain
#: name, whatever the food. (Per food: ``pantry_names``.)
_LABEL_WORDS = frozenset({"organic", "free", "range", "cracked", "whole"})
#: Two of the words about preparation that make another thing of it in the
#: packet: mashed potato, ground ginger. A lot that says one counts only for a
#: line that says it too.
_WORKED = frozenset({"mashed", "ground"})
#: ...and those that do so for salt only: sea water is not water.
_SALT_GRADES = frozenset({"kosher", "sea", "table", "coarse", "fine", "flaky"})
_LABEL_ASIDE_RE = re.compile(r",(.*)|\(([^()]*)\)", re.DOTALL)
_LETTERS_RE = re.compile(r"[^\W\d_]+")

_BRACKET_RE = re.compile(r"\(([^()]*)\)")
#: "1.000 g" is one gram in London and a kilogram in Lisbon, and nothing on the
#: line says which. A number written that way is not an amount to rely on.
_ONE_OR_A_THOUSAND_RE = re.compile(r"(?<![\d.,])[1-9]\d{0,2}[.,]\d{3}(?![\d.,])")
_POSSESSIVE_RE = re.compile(r"['’]s\b")


#: The slash between two measures: "200g/7oz". Behind a letter, so never the
#: one inside "1/2".
_SLASH_RE = re.compile(r"(?<=[^\W\d_])\.?\s*/\s*(?=[\d¼-¾⅐-⅞])")
#: "28-ounce", for "28 ounce".
_HYPHEN_RE = re.compile(
    r"(?<=\d)-(?=(?:ounces?|oz|pounds?|lbs?|grams?|g|kg|ml|fl)\b)", re.IGNORECASE)
#: Behind a bare number, a clause that may be nothing but a weight: "2
#: carrots, about 200g, peeled", "1 onion (150 g)".
_CLAUSE_RE = re.compile(r"\(([^()]*)\)|,([^,()]*)(?=[,(]|$)")
#: A British pint. ``units`` has the American one, 473 ml.
_BRITISH_PINT_ML = 568.26
#: How much heavier than USDA's a recipe's own cup may be and still be a cup
#: of that food. The usual weights of a cup of 26 foods USDA also has ran from
#: 0.87 to 1.11 of USDA's; flour and oats are often filled heavier.
_HEAVIER_CUP = 1.3


def _done_to_it(text: str) -> str:
    """`text` with each clause of ``_DONE_TO_IT_RE`` as one harmless word:
    "picked", which is done to nothing but fresh food, where the clause shows
    that ("washed and dried", "leaves picked"), and else "rinsed"."""
    return _DONE_TO_IT_RE.sub(lambda m: m["before"] + (
        " picked " if m["fresh"] else " rinsed "), text)


def _words(text: str) -> tuple[str, ...] | None:
    """The words of `text`, lower-cased and unaccented — or None when it holds
    anything that is neither a letter nor the punctuation between words: a
    digit, a fraction, a percent, plus or multiplication sign."""
    low = unicodedata.normalize("NFKD", _POSSESSIVE_RE.sub("", text.lower()))
    low = low.replace("&", " and ")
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


def _measured(text: str) -> dict:
    """``units.parse_line``, and an amount written in two parts or twice:

    * "1 lb 2 oz" is 1.125 lb;
    * "200g/7oz" is 200 g, said again. Only when the two are one amount: "85g/
      9oz" is left as it stands, and nobody can read it. ``_asked`` says
      which of them is compared.

    ``was`` is the number and unit ``units`` reads, which is what a row was
    stored with. ``per_ml`` is what the food weighs, if the line says so: "1
    cup/125g flour".
    """
    plain = _HYPHEN_RE.sub(" ", text)
    parsed = _pounds_and_ounces(plain)
    was = units.parse_line(text)
    parsed.update(was=(was["qty"], was["unit"]), per_ml=None, least=1.0)
    for slash in _SLASH_RE.finditer(plain):
        first = _pounds_and_ounces(plain[:slash.start()])
        again = _pounds_and_ounces(plain[slash.end():])
        if not (_only_a_measure(first) and _only_a_measure({**again, "rest": ""})):
            continue
        one, two = (first["qty"], first["unit"]), (again["qty"], again["unit"])
        if _same_amount(*one, *two):
            qty, unit, least = _asked(one, two)
            parsed.update(again, qty=qty, unit=unit, least=least, prefix=first["prefix"],
                          per_ml=_weight_of_a_ml(*one, *two))
        break
    return parsed


def _pounds_and_ounces(text: str) -> dict:
    parsed = units.parse_line(text)
    if parsed["unit"] == "lb" and parsed["range_hi"] is None:
        more = units.parse_line(parsed["rest"])
        if more["unit"] == "oz" and more["range_hi"] is None \
                and not more["prefix"] and more["qty"] and more["qty"] < 16:
            parsed.update(qty=parsed["qty"] + more["qty"] / 16,
                          rest=more["rest"], alt=parsed["alt"] or more["alt"])
    return parsed


def _only_a_measure(parsed: dict) -> bool:
    """Whether a parsed text is one weight or volume, and not a word more."""
    return bool(parsed["qty"] and units.dimension(parsed["unit"]) in (
        "weight", "volume") and not parsed["rest"] and not parsed["alt"]
        and parsed["range_hi"] is None
        and (_words(parsed["prefix"]) or ("",))[0] in _HEDGES | {""})


def _same_amount(qty: float, unit: str, qty2: float, unit2: str) -> bool:
    """Whether two weights or volumes are one amount of some food.

    * two weights, or two volumes — equal, give or take the rounding a
      conversion is printed with ("1 cup (250 ml)");
    * a weight and a volume — a density some food could have. "2 cups flour
      (250 g)" is flour; "1 g rice (2 cups)" is not anything.
    """
    (dim, amount), (dim2, amount2) = (
        units.base_amount(qty, unit), units.base_amount(qty2, unit2))
    if dim != dim2:
        per_ml = _weight_of_a_ml(qty, unit, qty2, unit2)
        return per_ml is not None and _LIGHTEST_FOOD <= per_ml <= _HEAVIEST_FOOD
    return math.isclose(amount, amount2, rel_tol=_SAME_MEASURE) or (
        dim == "volume" and any(
            unit == "pint" and other in ("ml", "l") and math.isclose(
                ml, pints * _BRITISH_PINT_ML, rel_tol=_SAME_MEASURE)
            for pints, unit, other, ml in (
                (qty, unit, unit2, amount2), (qty2, unit2, unit, amount))))


def _asked(one: tuple[float, str], two: tuple[float, str]) -> tuple[float, str, float]:
    """How much an amount given in two measures asks for, in the unit of the
    first, which a lot may be counted in: the smaller of the two when they
    differ by no more than a rounding, else the larger, "4 oz/125g", and which
    part of that the smaller is (``_Need.least``). The first beside another
    kind."""
    (dim, amount), (dim2, amount2) = (
        units.base_amount(*one), units.base_amount(*two))
    if dim != dim2:
        return (*one, 1.0)
    low, high = sorted((amount, amount2))
    if high <= low * (1 + _ROUNDED):
        high = low
    return one[0] * high / amount, one[1], low / high


def _weight_of_a_ml(qty: float, unit: str, qty2: float,
                    unit2: str) -> float | None:
    """Grams per millilitre, from a weight and a volume in either order."""
    found = dict(units.base_amount(*one)
                 for one in ((qty, unit), (qty2, unit2)))
    grams, millilitres = found.get("weight"), found.get("volume")
    return grams / millilitres if grams and millilitres else None


@lru_cache(maxsize=256)      # each line is read a few times over, in a row
def _read(text: str) -> dict:
    """``units.parse_line``, and four ways of writing an amount that are about
    the pantry rather than about parsing:

    * "4 garlic cloves" and "2 celery sticks" are 4 cloves and 2 sticks. The
      unit is reported as ``piece`` as well, because the row was stored before
      anybody read it so.
    * "400g can chickpeas" is 400 g of chickpeas.
    * "2 x 400g tins", or "2 400g tins", is two times 400 g: ``size``
      is ``(400, "g")``, the container (if one is named) is ``piece``, and
      ``rest`` is the food.
    * "juice of 2 lemons" is 2 lemons: ``part`` is True. What the row stores
      is nothing, since the line does not open with the number.

    ``plain`` is ``rest`` as the parser left it. The dict is shared: read only.
    """
    parsed = {**_measured(text), "piece": None, "size": None, "part": False}
    parsed["plain"] = parsed["rest"]
    if parsed["qty"] is None:
        whole = _PART_OF_RE.match(text.strip())
        if whole:
            fruit = units.parse_line(
                ("1 " if whole.group("one") else "") + whole.group("fruit"))
            if fruit["qty"] is not None and not fruit["unit"]:
                parsed.update(fruit, part=True)
        return parsed
    if parsed["unit"]:
        if units.dimension(parsed["unit"]) in ("weight", "volume"):
            parsed["rest"] = _HELD_IN_RE.sub("", parsed["rest"])
        return parsed
    behind = _PIECE_BEHIND_RE.match(parsed["rest"])
    if behind:
        food = behind.group("garlic") or behind.group("celery")
        unit = "clove" if behind.group("garlic") else "stick"
        parsed.update(unit=unit, piece=unit,
                      rest=food + parsed["rest"][behind.end():])
        return parsed
    times = _MULTIPACK_RE.match(parsed["rest"])
    if times:
        each = _measured(parsed["rest"][times.end():])
        if each["qty"] and units.dimension(each["unit"]) and not (
                each["prefix"] or each["alt"] or each["range_hi"] is not None):
            held_in = units.parse_line("1 " + each["rest"])
            if held_in["unit"] in _CONTAINERS and not held_in["alt"]:
                parsed["piece"], each["rest"] = held_in["unit"], held_in["rest"]
            # (Without the "x" only a container says that these are two
            # numbers about one thing: "2 400g cans chickpeas".)
            if times.group("x") or parsed["piece"]:
                parsed.update(size=(each["qty"], each["unit"]),
                              rest=each["rest"])
    return parsed


def _another_measure(text: str, qty: float, unit: str,
                     again: list | None = None):
    """What `text` — a bracket, or what follows "or" — says beside the line's
    own amount: ``"again"`` when it is that amount in another measure, the
    ``(quantity, unit)`` of ONE of them when it is the size of a pack, or None
    when it is anything else and nobody knows what the line means.

    A measure and not one word more. Where the two CAN be compared they must
    be the same amount (``_same_amount``). It is added to `again`, with what a
    millilitre of the food weighs by the two of them or by itself.

    A can has no size of its own, so a weight beside one is not the amount
    again but the only amount there is: "1 (28 oz) can tomatoes" asks for 28
    oz, and a can of tomatoes on the shelf may hold half of that. A can beside
    a can ("1 can (4 cans)") says two things.
    """
    parsed = _measured(text)
    if (parsed["qty"] is None or not parsed["unit"] or parsed["rest"]
            or parsed["range_hi"] is not None or parsed["alt"]
            or (_words(parsed["prefix"]) or ("",))[0] not in _HEDGES | {""}):
        return None
    found = (parsed["qty"], parsed["unit"])
    dim, amount = units.base_amount(*found)
    if units.base_amount(qty, unit)[0] is None:
        return found if dim and amount else None
    if dim is None:
        return "again"          # "1 cup butter (2 sticks)"
    if not _same_amount(qty, unit, *found):
        return None
    if again is not None:
        again.append((found, _weight_of_a_ml(qty, unit, *found)
                      or parsed["per_ml"]))
    return "again"


def _unexplained(text: str, qty: float | None = None, unit: str | None = None,
                 sizes: list | None = None,
                 again: list | None = None) -> tuple[str, ...] | None:
    """The words of a line still to be accounted for once its asides are gone
    — or None when it holds something that is not a word.

    `qty` and `unit` are the amount already read off the front of the line,
    when there was one. One thing in what follows may be a second amount and
    still be understood: a bracket that gives the first in another measure
    (``_another_measure``), on a line whose own amount has a unit. "1 cup
    butter (2 sticks)" says the cup again; "2 (400 g) cans tomatoes" says how
    big a can is, which is added to `sizes`. Behind a BARE number a bracket is
    neither — "1 (dozen) eggs" is twelve — so it is left in, where its digits
    make the line unreadable. Unless it is a weight and nothing else: "2
    carrots (200 g)" is asked for by weight, as cans are.
    """
    measured = qty is not None and bool(unit)

    def bracket(m):
        found = _another_measure(m.group(1), qty, unit, again)
        if isinstance(found, tuple) and sizes is not None:
            sizes.append(found)
            return " "
        return " " if found == "again" else m.group(0)

    def weighed(m):
        found = _measured(m.group(1) or m.group(2) or "")
        if not _only_a_measure(found) \
                or units.dimension(found["unit"]) != "weight":
            return m.group(0)
        sizes.append((found["qty"], found["unit"]))
        return ", "

    if measured:
        text = _BRACKET_RE.sub(bracket, text)
    elif qty is not None and sizes is not None:
        text = _CLAUSE_RE.sub(weighed, text)
    text = pantry_names.without_fat(
        _CUT_TO_SIZE_RE.sub("chopped", _done_to_it(text)))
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


class _Need(NamedTuple):
    """What one line asks for. See ``_need``."""

    stated: bool
    qty: float | None
    unit: str | None
    words: tuple[str, ...] | None
    #: `qty` may be more than the line really asks for. Covering it is proof;
    #: falling short of it is not.
    at_most: bool = False
    #: The part of `qty` below which it is not enough by either measure of a line
    #: that gives two, "25 g/1 oz". From there to `qty`, nobody can tell.
    least: float = 1.0
    #: A cup of it PACKED, which is another weight than a cup of it.
    packed: bool = False
    #: Grams per millilitre of the food, by the line's own account of it.
    per_ml: float | None = None


def _pack_size(sizes: list) -> tuple[float, str] | None:
    """The size of ONE pack when `sizes` — every size the line gives — agree,
    as the largest of them, and None when they do not."""
    weighed = [(units.base_amount(*size), size) for size in sizes]
    if not weighed or len({dim for (dim, _), _ in weighed}) != 1:
        return None
    amounts = [amount for (_, amount), _ in weighed]
    if not math.isclose(min(amounts), max(amounts), rel_tol=_SAME_MEASURE):
        return None
    return max(weighed, key=lambda one: one[0][1])[1]


def _need(ing, mult: float) -> _Need:
    """What the line asks for.

    ``stated`` is whether it states an amount AT ALL, kept apart from
    ``qty`` because the two ways of having no usable number mean opposite
    things. "Salt, to taste" states none: it asks for the food, not for a
    quantity of it. A line whose amount is there but unusable asked for a
    quantity nobody here can check, and that is ``unknown``. An amount is
    stated when the row stores a number, or a unit ("kg" beside no number is
    still a question about kilograms), or the text opens with one — except a
    pinch or a dash, which asks for the food and no more than salt "to taste"
    does (``_PINCHES``).

    ``qty`` is the stored number, scaled — and None unless it is usable AND
    is the amount the text itself opens with, when the text opens with one.
    The row and the text are stored side by side and nothing keeps them in
    step: "500 g flour" beside a stored 10 g, "2 dozen eggs" beside 1 dozen,
    "2 lb potatoes" beside a 2 with no unit, a number edited on one side only.
    Whichever is right, they are not one amount, so there is none to compare.
    A range's low end is the stored number and is what is compared; a range
    that runs downwards is not an amount. A row whose text opens with no
    amount (display "flour", 200, g) is taken at its word.

    A line that counts packs and gives their size asks for the size, times the
    count: "2 (400 g) cans" is 800 g and no number of cans. Whether a bracket
    is the size of each or of all of them is not always said ("2 cans tomatoes
    (800 g)"), so beside more than one it is taken as each and ``at_most``.

    So does one that gives a weight beside a bare number: "2 carrots (200 g)".
    A weight beside a volume is what the recipe's own food weighs: ``per_ml``.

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
    parsed = _read(text)
    written = _amount(parsed["qty"])
    written_unit, rest = parsed["unit"], parsed["rest"]
    if parsed["piece"] and unit in (None, parsed["piece"]):
        # "4 garlic cloves", "2 x 400g tins": stored as a bare number or, by a
        # client that read it so, with the unit. The same amount either way.
        unit = written_unit = parsed["piece"]
    if parsed["was"] != (written, written_unit) and parsed["was"][0] \
            and written and stored and unit == parsed["was"][1] \
            and math.isclose(stored, parsed["was"][0], rel_tol=_SAME_NUMBER):
        # "200g/7oz", stored as 200 of "g/7oz ...".
        stored, unit = written, written_unit
    if parsed["part"] and not raw and unit is None:
        raw = stored = written
    if written is not None and not written_unit and unit \
            and units.canonical_unit(unit) is None:
        # The row's own unit is a word `units` does not know — a household's
        # "punnet", "dozen", "tub" — so the parser left it in the text. Right
        # behind the number it is the unit, and it is this row's.
        own = re.match(rf"{re.escape(unit)}(?:e?s)?\b\s*", rest, re.IGNORECASE)
        if own:
            written_unit, rest = unit, rest[own.end():]
    sizes: list = []
    again: list = []
    if _ONE_OR_A_THOUSAND_RE.search(text):
        words = None
    elif written is None:
        words = _unexplained(text)
    else:
        # (Beside "2 x 400g" a further size is one amount too many.)
        words = _unexplained(rest, written, written_unit,
                             None if parsed["size"] else sizes, again)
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
    least = parsed["least"]
    if written is not None:
        high = parsed["range_hi"]
        also = None
        if parsed["alt"]:
            # ("1 lb beef, or 450 g" is one amount said twice. "1 lb beef, or
            # 900 g" is not, and "1 egg, or 500 g" cannot be shown to be.)
            also = (_another_measure(parsed["alt"], written, written_unit,
                                     again)
                    if written_unit and not parsed["size"] else None)
            if isinstance(also, tuple):
                sizes.append(also)
        if qty is None or written_unit != unit \
                or (high is not None and high < written) \
                or not math.isclose(written, qty, rel_tol=_SAME_NUMBER) \
                or (parsed["alt"] and also is None):
            qty = None
        for found, _ in again:
            if qty:
                qty, unit, part = _asked((qty, unit), found)
                least = min(least, part)
    elif words and (stored in (None, 0.0) if unit is None else
                    unit in _PINCHES and stored in (None, 0.0, 1.0)):
        left = _PINCH_RE.sub("", " ".join(words), count=1)
        if left != " ".join(words):
            return _Need(False, None, None, tuple(left.split()))
        left = tuple(_SPLASH_RE.sub("", " ".join(words), count=1).split())
        if unit is None and left != words:
            return _Need(True, _amount(_A_FEW_SPOONS_ML * mult), "ml", left,
                         at_most=True)
        left = tuple(_HANDFUL_RE.sub("", " ".join(words), count=1).split())
        if unit is None and left != words and pantry_names.plain(
                " ".join(_food_words(left, True))).name in _HERBS:
            return _Need(True, _amount(mult), "bunch", left, at_most=True)
    # Checked again after scaling: a component multiplier can take a finite
    # amount to infinity, and nothing downstream may see that as a number.
    qty = _amount(qty * mult) if qty and isinstance(mult, (int, float)) else None
    if qty and unit in _PINCHES and not sizes and qty <= _A_FEW_PINCHES:
        return _Need(False, None, None, words)
    at_most = parsed["part"]
    if qty and parsed["size"]:
        qty, unit = _amount(qty * parsed["size"][0]), parsed["size"][1]
    elif sizes:
        size = _pack_size(sizes)
        if size is None:
            qty = None
        elif qty:
            at_most = written != 1
            # (Half a can of 400 g: half of it, or 400 g of it.)
            qty, unit = _amount(qty / min(written, 1.0) * size[0]), size[1]
    weights = [per_ml for per_ml in (
        parsed["per_ml"], *(weight for _, weight in again)) if per_ml]
    if weights and not math.isclose(min(weights), max(weights),
                                    rel_tol=_SAME_MEASURE):
        qty = None
    packed = bool(words) and "packed" in words \
        and units.dimension(unit) == "volume"
    if packed:
        words = tuple(w for w in words if w not in ("packed", "firmly"))
    return _Need(stated, qty if qty and qty > 0 else None, unit, words,
                 at_most or (packed and not weights), least, packed,
                 max(weights, default=None))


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


def _named_food(words: tuple[str, ...] | None, stated: bool,
                spoonful: bool = False) -> tuple[bool, str] | None:
    """The food a line's remaining words name, or None when some word is left
    unexplained — which is what makes a line's amount ``unknown``.

    ``(True, name)``: the lexicon lists it, as a food or as another name for
    one, so every lot the line matched is a lot of it. ``(False, name)``: the
    lexicon does not, and the name still has to be vouched for by a lot called
    exactly that or by foodcore (``rank_recipes``) — "kosher salt" against a
    lot named "Kosher salt", a food this lexicon has never heard of against
    its own lot.

    A line that states no amount may also name a GRADE of a listed food
    (``_GRADE_RE``): "flaky sea salt, to taste" is satisfied by salt. So may a
    ``spoonful`` of a seasoning, whose weight is overestimated whatever the
    grade (``_HEAVIEST_SEASONING``) — half a teaspoon of kosher salt is there
    if that much salt is.
    """
    if words is None:
        return None
    # As written first: "plain flour", "ground beef" and "dried oregano" are
    # foods in their own right, not flour, beef and oregano prepared.
    written = " ".join(word for word in words if word != _ASIDE)
    if written and food_resolve.is_known(written):
        return True, written
    # ("Ground beef" is mince. With the "ground" off it would be a joint.)
    known = pantry_names.plain(written).name
    if food_resolve.is_known(known):
        return True, known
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
    known = pantry_names.plain(name).name
    if food_resolve.is_known(known):
        return True, known
    if not stated or spoonful:
        plain = " ".join(_GRADE_RE.sub(" ", name).split())
        if plain and food_resolve.is_known(plain) and (
                not stated or food_resolve.match_key(plain) in _SEASONINGS):
            return True, plain
    if not _pair(words) and any(
            word in _AMOUNT_WORDS or units.canonical_unit(word) for word in core):
        return None
    return False, known


def _lot_name(item: dict) -> str:
    """A lot's own name in the form ``_named_food`` reports one, or ""."""
    words = _words(item["name"])
    return food_resolve.fold(pantry_names.plain(
        " ".join(_food_words(words, True))).name) if words else ""


def _is_seasoning(lot: dict) -> bool:
    """Whether a lot called some kind of pepper is the kind that is ground:
    black, white, or just "Pepper" — one word, not a plural, not counted."""
    plain = pantry_names.plain(lot["name"]).name
    if food_resolve.match_key(plain) in _GROUND_PEPPERS:
        return True
    return plain.split()[-1:] == ["pepper"] and (
        lot.get("baseQuantity") or {}).get("unit") != "count"


def _pair(words: tuple[str, ...] | None) -> tuple[str, str] | None:
    """The two foods of a line that is one of ``_PAIRS`` and nothing else."""
    name = _GRADE_RE.sub(" ", " ".join(_food_words(words or (), False)))
    first, joined, second = " ".join(name.split()).partition(" and ")
    return _PAIRS.get((first, second)) if joined else None


def _keys_of_food(ing, name: str) -> frozenset[str]:
    """The canonical keys of the food a line was proved to name: `name`, and
    what the household says it is also called — if its food row is that food,
    and not a plainer one the variety was split from."""
    key = _plain_key(name)
    food = getattr(ing, "food", None)
    if food is None or _plain_key(food.name or "") != key:
        return frozenset({key})
    return frozenset({key, *map(_plain_key, food_resolve.aliases_of(food))})


def asks_only_for_tap_water(ing) -> bool:
    """Whether this row is plain water and nothing else: there is none to buy.
    (Not "water or stock": somebody may want to buy the stock.)"""
    return _tap_water(ing) == ""


def named_beyond_water(ing) -> str:
    """The words for a row whose food is stored as "water" although it asks
    for another one, "rose" being kept as its qualifier, or whose line is water
    and whose note is not ("for cooking, rice"); else ""."""
    food = getattr(getattr(ing, "food", None), "name", "") or ""
    line = (getattr(ing, "display", "") or "").strip()
    if not tap_water.is_tap_water(line or food):
        return line if tap_water.is_tap_water(food) else ""
    line = line or " ".join(
        [getattr(ing, "qualifier", "") or "", food]).strip()
    return ", ".join([line, *(
        beside for beside in _beside_the_line(ing)
        if beside.lower() not in line.lower()
        and not tap_water.says_no_other(beside))])


def _tap_water(ing) -> str | None:
    """"" when tap water is all this row asks for; the other food when it is
    one side of a choice the row leaves open ("1 cup water or stock"); None
    when it is neither. The other side has to be one food the lexicon lists,
    so that "flour and salt or water" is not taken for one."""
    food = getattr(getattr(ing, "food", None), "name", "") or ""
    text = (getattr(ing, "display", "") or "").strip() or food
    if "water" not in text.lower():
        return None
    # The row's other fields can still say that it is another water.
    if not _letters(food) <= _letters(text) or not all(
            beside.lower() in text.lower() or tap_water.says_no_other(beside)
            for beside in _beside_the_line(ing)):
        return None
    if tap_water.is_tap_water(text):
        return ""
    sides = re.split(r",?\s+or\s+", text, flags=re.IGNORECASE)
    if len(sides) != 2 or not any(map(tap_water.is_tap_water, sides)):
        return None
    other = units.parse_line(sides[tap_water.is_tap_water(sides[0])])
    if other["prefix"] or other["alt"]:
        return None
    named = _named_food(_unexplained(other["rest"]), True)
    return re.split("[,(]", other["rest"])[0].strip() \
        if named and named[0] else None


def _line_words(ing) -> frozenset[str]:
    """Every word written on a row, whatever it is there for."""
    food = getattr(ing, "food", None)
    return _letters(" ".join(pantry_names.without_fat(text) for text in (
        _done_to_it(getattr(ing, "display", "") or ""),
        *map(_done_to_it, _beside_the_line(ing)),
        getattr(food, "name", "") or "")))


def _letters(text: str) -> frozenset[str]:
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", text.lower())
                    if not unicodedata.combining(ch))
    return frozenset(_LETTERS_RE.findall(_POSSESSIVE_RE.sub("", plain)))


def _variety(item: dict) -> frozenset[str]:
    """The words of a lot's name that may make it another food than the one it
    was matched as: "hot" chocolate, "malted" milk, "vegan" cheddar, water,
    "tonic" — and "Lurpak" butter when Edibl does not say that is the brand,
    because nothing here can tell one from a variety. A name is matched with
    these dropped, which is right for "is there any?" and proves nothing about
    how much there is of what the recipe means. Words about preparation, grade and pack size are not among them.
    """
    name = item["name"]
    food = pantry_names.plain(name)
    key = food_resolve.match_key(food.name)
    aside = " ".join(part or "" for found in _LABEL_ASIDE_RE.findall(name)
                     for part in found)
    said = _letters(food_resolve.dropped_qualifier(food.name) + " " + aside)
    graded = pantry_names.grades_of(food.name) | (
        _SALT_GRADES if key == "salt" else frozenset())
    held = frozenset(
        word for word in said - _PREPARATION - _LABEL_WORDS - graded
        if units.canonical_unit(word) is None)
    all_said = _letters(name)
    if key not in _SEASONINGS | {"pepper"} and not key.endswith(" mince"):
        held |= all_said & _WORKED
    return held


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


def _counts_whole_batches(ing) -> bool:
    """Whether a component row says, and nothing on it disputes, how many whole
    makings of the linked recipe it wants.

    ``components`` scales by the number in the row's quantity column and reads
    a missing one as 1. But the row has a line too, and a note: "2 batches
    Dough" with nothing in the column, "Dough x2", a note that says "make
    double". So the same accounting as for any line: once the recipe's own
    name is off, what is left is that same number of batches, words that say
    nothing about how many — or something nobody here can read.
    """
    if not component_unit_is_multiple(
            getattr(getattr(ing, "unit", None), "name", None)):
        return False
    text = (getattr(ing, "display", "") or "").strip()
    title = (getattr(ing.ref_recipe, "name", "") or "").strip()
    if _ONE_OR_A_THOUSAND_RE.search(text):
        return False
    if title:
        text = re.sub(rf"(?<!\w){re.escape(title)}(?!\w)", " ", text,
                      count=1, flags=re.IGNORECASE).strip()
    parsed = units.parse_line(text)
    written, rest = parsed["qty"], parsed["rest"]
    if parsed["unit"] or parsed["alt"] or parsed["range_hi"] is not None:
        return False
    if written is not None:
        if not math.isclose(written, component_multiplier(ing),
                            rel_tol=_SAME_NUMBER):
            return False
        first, _, after = rest.partition(" ")
        if component_unit_is_multiple(first):
            rest = after
    said = [rest, parsed["prefix"]] + [
        beside for beside in _beside_the_line(ing)
        if not re.search(rf"(?<!\w){re.escape(beside)}(?!\w)", text,
                         re.IGNORECASE)]
    for part in said:
        words = _unexplained(part)
        if words is None:
            return False
        left = " ".join(word for word in _food_words(words, True)
                        if word not in _HEDGES and word != "of")
        if left and not food_resolve.is_known(left):
            return False
    return True


def _scale_is_a_guess(recipe) -> bool:
    """True when some component row in `recipe`'s tree is scaled by a number
    that may not be the one it asks for: a unit that does not count whole
    batches ("3 cups stock" — the recipe's yield is not recorded), or a line
    and a quantity that disagree. A guessed multiplier cannot support "there
    is enough".
    """
    return any(
        getattr(ing, "ref_recipe_id", None) and ing.ref_recipe is not None
        and not _counts_whole_batches(ing)
        for sub, _ in iter_recipe_tree(recipe) for ing in sub.ingredients)


def _empty_components(recipe) -> list:
    """The component rows whose linked recipe has no ingredients.

    The expansion replaces such a row with nothing at all, and a line that
    disappears cannot hold a recipe back: "250 g flour" and a sauce nobody has
    written down yet would be a dinner you have everything for.
    """
    return [ing for sub, _ in iter_recipe_tree(recipe)
            for ing in sub.ingredients
            if getattr(ing, "ref_recipe_id", None)
            and ing.ref_recipe is not None and not ing.ref_recipe.ingredients]


def _lot_in_need_unit(item: dict, need_unit: str | None, grams_of,
                      by_weight_only: bool = False) -> float | None:
    """One lot's amount expressed in the recipe's unit, or None when the two
    cannot be compared. None is never zero: the caller reports ``unknown``.
    ``by_weight_only`` is for a PACKED cup, which a cup on the shelf is not.
    """
    # The very same unit: no conversion, so no factor to disagree about. An
    # EXACT string match, not ``canonical_unit`` — that reads "c" as cup, and
    # in a pantry "c" is at least as likely to be a can.
    raw_unit = item.get("unit")
    if not by_weight_only and need_unit and isinstance(raw_unit, str) \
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
    if value is None or lot_dim is None \
            or (by_weight_only and lot_dim != "weight"):
        return None
    if need_unit is None:
        # A bare count against a count. That the number counts the FOOD — and
        # not rashers, dozens or cans of it — is settled before a line gets
        # here: a line with a word left unexplained is never assessed.
        return value if lot_dim == "count" else None
    need_dim, per_unit = units.base_amount(1.0, need_unit)
    if need_dim is None:
        # "Garlic cloves", 10 of them, against 4 cloves.
        named = (item.get("name") or "").split()
        if lot_dim == "count" and named and (
                units.canonical_unit(named[-1]) == need_unit
                or need_unit == "head"
                and food_resolve.singularize(named[-1].lower()) in _HEADS):
            return value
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


def _assess(need: _Need, lots: list[tuple], claimed: dict[int, float],
            loose: set[int], grams_of, heaviest=None,
            unsure: dict[int, str] | None = None):
    """``(state, short_by, missing_fraction, why)`` for one ingredient line;
    ``why`` is ``(reason code, position)`` when it is ``unknown``.

    ``lots`` is ``[(position, item)]``; a position in ``unsure`` is on hand but
    its amount is not evidence about this line, for the reason given there (see
    ``rank_recipes``), so it is never compared. ``claimed`` is this RECIPE's
    ledger — position -> the fraction of that lot earlier lines have already
    used — and is updated here, so a recipe that lists flour twice (200 g for the dough,
    50 g for dusting) is not told it has enough for each line separately out of
    the same 220 g bag. A fraction keeps the ledger free of units: two lines may
    ask for the same lot in cups and in grams.

    ``heaviest`` is ``grams_of`` for a food whose weight can only be bounded,
    and is asked only when ``grams_of`` has no answer. What rests on it, or on
    a need that is ``at_most``, takes too much rather than too little: it may
    prove `enough`, and a shortfall is then `unknown`, for this line and for
    any later one drawing on the same lot (``loose``).
    """
    need_qty, need_unit = need.qty, need.unit
    unsure = unsure or {}
    if need_qty is None:
        # An amount was stated and is not one that can be used: no number,
        # not a usable one, or not the one the line's own text opens with. (A
        # line that states NO amount never reaches here: see ``rank_recipes``.)
        return "unknown", None, 0.0, ("amount_unclear", None)
    available, uncomparable, rough = [], [], need.at_most
    for pos, item in lots:
        whole = (None if pos in unsure else
                 _lot_in_need_unit(item, need_unit, grams_of, need.packed))
        if whole is None and heaviest and pos not in unsure:
            whole = _lot_in_need_unit(item, need_unit, heaviest)
            rough = rough or whole is not None
        if whole is None:
            uncomparable.append((pos, item))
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
    if rough:
        loose.update(pos for pos, _, _ in available)
    unsettled = [pos for pos, _, _ in available if pos in loose]
    if need.least < 1.0:
        # (What it took may be more than it needed.)
        loose.update(pos for pos, _, _ in available)
        if have >= need_qty * need.least * (1.0 - _SAME_AMOUNT):
            unsettled = unsettled or [available[0][0]]
    if have >= need_qty * (1.0 - _SAME_AMOUNT):
        return "enough", None, 0.0, None
    # Some of it could not be counted, or was counted for less than it is, so
    # the total is a floor, not a fact.
    if uncomparable:
        pos, item = uncomparable[0]
        amount = item.get("baseQuantity") or _amount(item.get("quantity"))
        return "unknown", None, 0.0, (
            unsure.get(pos) or ("cannot_compare" if amount
                                else "no_amount_in_edibl"), pos)
    if unsettled:
        return "unknown", None, 0.0, ("may_be_short", unsettled[0])
    missing = need_qty - have
    return "short", max(round(missing, 3), 0.001), missing / need_qty, None


#: Why a line is ``unknown``, or ``enough`` with no lot: a code for a program, a sentence for a person.
#: ``{lot}`` is the lot in the way, by the name its household gave it.
_REASONS = {
    "line_not_understood":
        "myMeal can't read everything this line says, so it can't tell how "
        "much it asks for.",
    "amount_unclear":
        "myMeal can't tell how much this line asks for.",
    "linked_recipe_amount":
        "This comes from a linked recipe, and myMeal can't tell how much of "
        "that recipe is needed.",
    "linked_recipe_empty":
        "This links to a recipe that has no ingredients yet.",
    "past_its_date":
        "You have {lot}, but it is past its date.",
    "which_food":
        "You have {lot}, but myMeal can't tell which food it is. Choose its "
        "food in Edibl.",
    "may_not_match":
        "You have {lot}, but myMeal can't tell if it is what this line means.",
    "different_form":
        "You have {lot}, but it may not be in the form this line means: "
        "dried, cooked or ground, for example.",
    "no_amount_in_edibl":
        "You have {lot}, but Edibl has no exact amount for it.",
    "cannot_compare":
        "You have {lot}, but myMeal can't compare its amount with this "
        "line's. To compare them, record it in Edibl in the same unit.",
    "may_be_short":
        "You have {lot}, but it may not be enough.",
    # The one that is given for an ``enough``.
    "tap_water_assumed":
        "Tap water is assumed.",
    # ...and for a choice whose other side is not on hand.
    "made_with_water":
        "myMeal found no {lot}, so this would be made with water.",
}
#: How much of a lot's name a sentence repeats.
_LOT_NAME_LEN = 80


def _reason(code: str | None, lot: dict | None) -> tuple[str, str] | None:
    if code is None:
        return None
    name = " ".join(str((lot or {}).get("name") or "").split())
    if len(name) > _LOT_NAME_LEN:
        name = name[:_LOT_NAME_LEN - 1].rstrip() + "…"
    return code, _REASONS[code].format(lot=name)


class _Verdict(NamedTuple):
    """What is said about one ingredient line."""

    on_hand: bool
    matched_on: str | None
    state: str
    basis: str | None
    short_by: float | None
    unit: str | None
    fraction: float
    #: ``(code, sentence)`` for a line that is ``unknown`` or assumed.
    reason: tuple[str, str] | None = None


#: A line whose amount nobody can know: a recipe with nothing written in it.
_UNKNOWABLE = _Need(True, None, None, None)


def _half(food: str):
    """One food of a pair, as the line it would be on its own."""
    return SimpleNamespace(
        display=food, quantity=0.0, unit=None, note="", qualifier="",
        food=SimpleNamespace(name=food, aliases=""))


def _both(line: _Verdict, halves: list[_Verdict]) -> _Verdict:
    """One verdict for a line that asks for two foods: the worse of the two.

    ``line`` is what its text matched as a whole, which is what "on hand" has
    always gone by; both halves being there makes it on hand as well.
    """
    states = {half.state for half in halves}
    state = next(s for s in ("short", "unknown", "enough") if s in states)
    names = {line.matched_on, *(half.matched_on for half in halves)}
    on_hand = line.on_hand or all(half.on_hand for half in halves)
    return _Verdict(
        on_hand,
        None if not on_hand else "name" if "name" in names else "identity",
        state, "no_amount_required" if state == "enough" else None, None, None,
        sum(half.fraction for half in halves) / len(halves),
        next(h.reason for h in halves if h.state == state))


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
    shelf = _shelf(on_hand)
    names = _name_index(on_hand, shelf)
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
    # What each lot's own name says, read once however many lines match it.
    lot_keys = [_plain_key(item["name"]) for item in shelf]
    varieties: dict[int, frozenset[str]] = {}

    def variety(pos: int) -> frozenset[str]:
        if pos not in varieties:
            varieties[pos] = _variety(shelf[pos])
        return varieties[pos]

    def words_of(pos: int, said: frozenset[str]) -> frozenset[str]:
        """The words of a lot's name, and "dried" when the line says so and
        the food somebody chose for the jar does too. (Nothing is made of a
        food that is "fresh": foodcore picks that for any jar of "Thyme".)
        What it is counted in says as much as its name: a bunch is fresh."""
        return _letters(shelf[pos]["name"]) \
            | _letters(shelf[pos].get("unit") or "") \
            | (states_of_its_key(on_hand[pos]) & said)

    def other_form(pos: int, key: str, said: frozenset[str],
                   keyed: bool) -> bool:
        """Whether the line or the lot says "ground", and nothing shows that
        the other is: not its name, not the food it is keyed to, and not that
        the plain name is what the ground jar is called ("cumin")."""
        name = _letters(shelf[pos]["name"])
        lot_ground = bool(name & {"ground", "powder"})
        if "ground" in said:
            if lot_ground:
                return False
            if "whole" in name:
                return True
        elif not lot_ground or said & {"powder", "powdered"}:
            return False
        elif "whole" in said:
            return True
        return key not in _SOLD_GROUND and not (
            keyed and food_reference.is_ground(
                on_hand[pos]["foodIdentity"]["foodKey"]))

    def vouched_for(name: str, identity, by_identity, fresh) -> frozenset[int]:
        # The lots that make `name` — words the lexicon does not list — the
        # name of a food all the same: a lot called exactly that, or a lot
        # keyed to a food foodcore itself calls that.
        for pos in fresh:
            if pos not in lot_names:
                lot_names[pos] = _lot_name(shelf[pos])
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

    def judge(ing, need: _Need, claimed: dict[int, float],
              loose: set[int]) -> _Verdict:
        text = _food_text(ing)
        bare = _bare_food(text)
        identity = identity_to_match(text) or identity_to_match(bare)
        by_identity = identities.get(identity, [])
        dim, spoons = units.base_amount(need.qty, need.unit)
        spoonful = dim == "volume" and spoons <= _A_FEW_SPOONS_ML
        named = _named_food(need.words, need.stated, spoonful)
        # "Salt and pepper", "1 tsp pepper": the jar, not the vegetable. (A
        # line that names a colour means that colour.)
        ground_pepper = bool(named) and named[1] == "pepper" and (
            not need.stated or dim == "volume")
        positions = sorted({
            *by_identity, *_name_matches(ing, names),
            *(p for key in _GROUND_PEPPERS if ground_pepper
              for p in names.get(key, ()))})
        if not positions:
            # Not on hand at all: short by the whole amount, when there is one
            # to state for certain.
            return _Verdict(False, None, "short", None,
                            round(need.qty, 3)
                            if need.qty and not need.at_most else None,
                            need.unit, 1.0)

        def done(state, basis=None, short_by=None, fraction=0.0, why=None):
            code, pos = why or (None, None)
            return _Verdict(True, matched_on, state, basis, short_by,
                            need.unit, fraction, _reason(
                                code, None if pos is None else on_hand[pos]))

        # Only lots still in date are counted; when none is, the verdict below
        # is about the expired ones and says `unknown`.
        fresh = [p for p in positions if p not in expired]
        # The weakest link: `identity` only when EVERY lot counted was matched
        # by key. One lot matched by name makes the line a name match, because
        # the verdict below may rest on that lot.
        matched_on = ("identity" if set(fresh or positions) <= set(by_identity)
                      else "name")
        # A name match is a match of CANONICAL names, which drop "dried",
        # "cooked", "canned". That is right for "do I have it" and wrong for
        # "do I have enough": 150 g of mushrooms is not 100 g of dried
        # mushrooms. A lot matched only by name is on hand with its amount
        # unjudged when its name declares a different state from the line — or
        # when the name is silent and the key it carries is not: a lot called
        # "Rice" and keyed to cooked rice is not 200 g of the rice the recipe
        # means. A note is part of the line ("100 g mushrooms", noted "dried")
        # and no part of what the key was looked up from: a state only the note
        # declares is asked of every lot, keyed or not.
        # A word that is no state of THIS food (dry wine, granulated sugar) is
        # not one on either side.
        said = _line_words(ing)
        named_states = (food_reference.declared_states(text)
                        - pantry_names.plain(text).dropped)
        states = named_states | food_reference.declared_states(
            " ".join(map(_done_to_it, _beside_the_line(ing))))

        def states_of(name):
            return (food_reference.declared_states(name)
                    - pantry_names.plain(name).dropped)

        def is_its_jar(pos):
            """Whether the line says "dried" and the lot, silent, is that."""
            name = shelf[pos]["name"]
            return states == {"dried"} and not states_of(name) \
                and not pantry_names.another_form(
                    text, said, name, words_of(pos, said))

        unsure = {
            p: "different_form" for p in fresh
            if (p not in by_identity or states != named_states)
            and (states_of(shelf[p]["name"]) != states
                 or states_of_its_key(on_hand[p]) - states)
            and not is_its_jar(p)}
        # Which of those lots the line's own words are proved to name. All of
        # them when the lexicon lists the name; otherwise only the ones that
        # vouch for it; none when a word is left unexplained — and then nothing
        # below can say `enough`. The lot's words have to be accounted for too:
        # tonic water is on hand as water and is not the water a recipe asks
        # for, unless the recipe says "tonic" or the lot carries water's key.
        unground: frozenset[int] = frozenset()
        if named is None:
            proven = frozenset()
        else:
            if named[0]:
                # "2 spring onions" matched the onions too: with its amount
                # on, a line can canonicalise to a plainer food than it names.
                # (And "garlic cloves" on the shelf are the cloves of garlic
                # a line counts.)
                called = _keys_of_food(ing, named[1]) | {food_resolve.match_key(
                    f"{named[1]} {units.pluralize_unit(need.unit, 2)}")}
                if ground_pepper:
                    called |= set(_GROUND_PEPPERS)
                proven = frozenset(
                    p for p in fresh if p in by_identity
                    or lot_keys[p] in called)
            else:
                proven = vouched_for(named[1], identity, by_identity, fresh)
            # ("Cold butter, cubed" names no food foodcore knows. Butter does.)
            keyed = {*by_identity,
                     *identities.get(identity_to_match(named[1]), ())}
            fat = pantry_names.fat_in(" ".join(
                [getattr(ing, "display", "") or "", *_beside_the_line(ing)]))
            lot_fat = {p: pantry_names.fat_in(on_hand[p]["name"]) for p in proven}
            # ("0% fat" is what "fat-free" says.)
            key = _plain_key(named[1])
            proven = frozenset(
                p for p in proven if p in keyed or variety(p) <= said | (
                    {"fat"} if fat and lot_fat[p] == fat else set()) | (
                    _FAT_FREE if lot_fat[p] == {0} else set()))
            if ground_pepper:
                proven = frozenset(p for p in proven if _is_seasoning(shelf[p]))
            elif key == "milk" and (fat or said & pantry_names.MILK_FAT):
                proven = frozenset(p for p in proven if not (
                    _letters(shelf[p]["name"]) & pantry_names.MILK_FAT) - said)
            if key != "pepper" and key not in _GROUND_PEPPERS \
                    and not key.endswith(" mince"):
                # A root is not a teaspoon of the powder, nor yellow mustard.
                unground = frozenset(p for p in proven if other_form(
                    p, key, said, p in by_identity))
                # USDA has one food for cumin and for its seeds, so a shared
                # key does not say which of the two a jar is. Its name does.
                if key in ("cumin", "cumin seed"):
                    unground |= {p for p in proven if bool(said & _SEEDS)
                                 != bool(_letters(shelf[p]["name"]) & _SEEDS)}
            if pantry_names.may_be_dried(text):
                unground |= {p for p in proven if pantry_names.another_form(
                    text, said, shelf[p]["name"], words_of(p, said))}
            proven -= unground

            # 20% fat is not the 5% this line means, and "20% beef mince" may
            # say so without the word. A line that gives none takes such a lot
            # only by the food it is keyed to, like any other variety. But milk
            # is milk: 2% is, as skimmed is. For whole milk it takes 3%, for
            # semi-skimmed 1.5 to 2%.
            def fits_milk(fats):
                return key == "milk" and (
                    not said & pantry_names.MILK_FAT
                    or bool(said & {"whole", "full"}) and min(fats) >= 3
                    or "semi" in said and 1.5 <= min(fats) <= max(fats) <= 2)
            if fat:
                proven = frozenset(p for p in proven if pantry_names.bare_percentages(
                    on_hand[p]["name"]) <= fat)
            proven = frozenset(
                p for p in proven if not lot_fat[p] or lot_fat[p] == fat
                or (not fat and (fits_milk(lot_fat[p]) or p in by_identity
                                 and key != "milk")))

        def unproven(pos):
            extra = variety(pos) - said
            if extra and extra <= _WORKED or pos in unground:
                return "different_form"
            return "which_food" if extra else "may_not_match"

        if not proven:
            # Everything that matched is past its date — it is there, and
            # whether it is usable is not this module's to say — or the line,
            # or every lot, says something nobody here can read.
            if not fresh:
                return done("unknown", why=("past_its_date", positions[0]))
            if named is None:
                return done("unknown", why=("line_not_understood", None))
            if need.stated and need.qty is None:
                return done("unknown", why=("amount_unclear", None))
            return done("unknown", why=(unproven(fresh[0]), fresh[0]))
        if not need.stated:
            # No amount asked for, so there is nothing to compare and nothing
            # to spend from the ledger: having the food — any lot that is not
            # empty, a presence-only one included — is the requirement.
            held = {_holds_some(on_hand[p]) for p in proven}
            if True in held:
                return done("enough", "no_amount_required")
            if None in held:
                return done("unknown", why=("no_amount_in_edibl", next(
                    p for p in proven if _holds_some(on_hand[p]) is None)))
            return done("short", fraction=1.0)

        def grams_of(unit):
            # (A packed cup is looked up by the food's name without "packed".)
            identity = (identity_to_weigh(named[1]) if need.packed else
                        identity_to_weigh(text) or identity_to_weigh(bare))
            if not identity:
                return None
            weigh = (food_reference.packed_grams_for_key if need.packed
                     else food_reference.grams_per_for_key)
            return weigh(unit, identity[0])

        weighs = grams_of
        heaviest = None
        if spoonful and (key in _SEASONINGS or ground_pepper or
                         key in _ALSO_FRESH and "ground" in said):
            def heaviest(unit):
                return units.base_amount(1.0, unit)[1] * _HEAVIEST_SEASONING
        elif need.per_ml and need.unit:
            # The line says itself what the food weighs, and that is what its
            # author used. Not when it is another weight than that food has.
            # (A spoonful of a seasoning is left to the bound above: a
            # teaspoon of kosher salt weighs half of one of table salt.)
            known = grams_of("cup")
            own = need.per_ml * units.base_amount(1.0, "cup")[1]
            if known and not (1 - _SAME_MEASURE) * known <= own \
                    <= _HEAVIER_CUP * known:
                need = need._replace(qty=None)

            def weighs(unit):
                return units.base_amount(1.0, unit)[1] * need.per_ml
        # A lot the words do not name is there, uncounted: what the others add
        # up to is then a floor, not a total.
        unsure |= {p: unproven(p) for p in fresh if p not in proven}
        state, short_by, fraction, why = _assess(
            need, [(p, shelf[p]) for p in fresh], claimed, loose, weighs,
            heaviest, unsure=unsure)
        return done(state, "compared" if state != "unknown" else None,
                    short_by, fraction, why)

    scored = []
    for recipe in recipes:
        # Expand linked components so a sub-recipe's ingredients count toward the
        # match (a French onion soup that links a stock recipe is judged on the
        # stock's ingredients too, not one opaque "stock" line).
        leaves = list(iter_leaf_ingredients(recipe))
        empty = _empty_components(recipe)
        if not leaves and not empty:
            continue
        # Which leaves came through a component row whose multiplier is a
        # guess is not something the expansion reports, so when any row in the
        # tree is one, every leaf from a sub-recipe is treated as unscaled.
        guessed = _scale_is_a_guess(recipe)
        claimed: dict[int, float] = {}
        loose: set[int] = set()
        judged = []
        for ing, mult in leaves:
            need = _need(ing, mult)
            guess = guessed and getattr(ing, "recipe_id", recipe.id) != recipe.id
            if guess:
                need = need._replace(qty=None)
            verdict = judge(ing, need, claimed, loose)
            if guess and verdict.state == "unknown" \
                    and verdict.reason[0] == "amount_unclear":
                verdict = verdict._replace(
                    reason=_reason("linked_recipe_amount", None))
            pair = None if need.stated else _pair(need.words)
            if pair and verdict.state != "enough":
                # (`enough` already: a lot called "Salt and pepper".)
                halves = [_half(food) for food in pair]
                verdict = _both(verdict, [
                    judge(half, _need(half, 1.0), claimed, loose)
                    for half in halves])
            other = None if verdict.state == "enough" else _tap_water(ing)
            if other is not None:
                # Whether a lot is on hand is left as it was: the presence
                # fields are about the pantry, and this is not in it.
                verdict = verdict._replace(
                    state="enough", basis="assumed", short_by=None,
                    fraction=0.0, reason=_reason(
                        "made_with_water" if other and not judge(
                            _half(other), _need(_half(other), 1.0), {}, set()
                        ).on_hand else "tap_water_assumed", {"name": other}))
            judged.append((ing, verdict))
        judged += [(ing, judge(ing, _UNKNOWABLE, claimed, loose)._replace(
            state="unknown", basis=None, short_by=None, fraction=0.0,
            reason=_reason("linked_recipe_empty", None)))
            for ing in empty]
        verdicts = [verdict for _, verdict in judged]
        total = len(verdicts)
        have = sum(v.on_hand for v in verdicts)
        short = sum(v.state == "short" for v in verdicts)
        unknown = sum(v.state == "unknown" for v in verdicts)
        scored.append({
            "recipeId": recipe.id,
            "name": recipe.name,
            "slug": recipe.slug,
            "haveCount": have,
            "totalCount": total,
            "missingCount": total - have,
            "coverage": round(have / total, 3),
            "missing": [line_in_full(ing) for ing, v in judged if not v.on_hand],
            "canMake": short == 0 and unknown == 0,
            "shortCount": short,
            "unknownCount": unknown,
            "ingredients": [{
                "ingredient": line_in_full(ing),
                "onHand": v.on_hand,
                "matchedOn": v.matched_on,
                "quantity": v.state,
                "basis": v.basis,
                "shortBy": ({"quantity": v.short_by, "unit": v.unit or ""}
                            if v.short_by is not None else None),
                "reason": v.reason[0] if v.reason else None,
                "reasonText": v.reason[1] if v.reason else None,
            } for ing, v in judged],
            "_shortfall": sum(v.fraction for v in verdicts),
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
    # `canMake` is a term of its own because coverage does not imply it: tap
    # water is assumed and still not on hand.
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
