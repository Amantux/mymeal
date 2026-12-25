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
honey). Otherwise by NAME, as canonical foods rather than substrings — exactly
the rule this module has always had. Each ingredient reports which it was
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
a line whose amount exists but cannot be compared is still ``unknown``.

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
from datetime import date

from . import food_reference, food_resolve, units
from .components import (component_unit_is_multiple, iter_leaf_ingredients,
                         iter_recipe_tree)

#: Edibl's base unit -> the name ``units.dimension`` uses for that dimension.
_BASE_DIMENSION = {"g": "weight", "ml": "volume", "count": "count"}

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
    """Positions of the on-hand items that are the same food as `ing` BY NAME."""
    return sorted({pos for key in _ingredient_keys(ing)
                   for pos in names.get(key, ())})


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

def _need(ing, mult: float) -> tuple[bool, float | None, str | None]:
    """``(stated, amount, unit)`` the line asks for.

    ``stated`` is whether the recipe states an amount AT ALL, and it is kept
    apart from ``amount`` because the two ways of having no usable number mean
    opposite things. "Salt, to taste" states none: it asks for the food, not
    for a quantity of it. A line whose amount is there but unusable — a number
    that is not finite, or one in the text that never made it into the
    structured row ("a 400g tin of tomatoes", "juice of 1 lemon") — asked for
    a quantity nobody here can check, and that is ``unknown``. So any numeral
    in the line counts as stated. That is half the test, and only half: "two
    dozen eggs" and "a pound of butter" contain no numeral. The caller applies
    the other half — the text must BE the food (``_text_is_the_food``).

    ``amount`` is None whenever there is no usable number. ``unit`` is None for
    a bare count ("2 eggs"), a canonical unit where ``units`` knows the word,
    and otherwise the word as written, lower-cased: it can still be compared
    with a lot in the very same unit.
    """
    raw = getattr(ing, "quantity", None)
    stated = bool(raw) or any(
        ch.isnumeric() for ch in (getattr(ing, "display", "") or ""))
    stored = qty = _amount(raw)
    # Checked again after scaling: a component multiplier can take a finite
    # amount to infinity, and nothing downstream may see that as a number.
    qty = _amount(qty * mult) if qty and isinstance(mult, (int, float)) else None
    row = getattr(ing, "unit", None)
    name = ((getattr(row, "name", "") or getattr(row, "abbreviation", "") or "")
            if row is not None else "")
    unit = units.canonical_unit(name) or name.strip().lower() or None
    if unit == "count":
        # A unit row that says "count" is a bare count, and must face the same
        # question a bare count does (`_text_is_the_food`) rather than slip past
        # it by spelling Edibl's own unit.
        unit = None
    if unit is None and qty and _text_disputes_a_bare_count(ing, stored):
        qty = None
    return stated, (qty if qty and qty > 0 else None), unit


def _text_disputes_a_bare_count(ing, quantity) -> bool:
    """Whether the line as written says its number is NOT `quantity` of the
    food — so the structured row, which has no unit, cannot be read as a count.

    The row and the text are stored side by side and nothing keeps them in
    step: the API accepts a quantity with no unit beside any text, and the
    editor's food box takes whatever is typed into it. So "2 lb potatoes"
    arrives as quantity 2 with no unit, and read as a count it is satisfied by
    two potatoes. Three ways the text can say otherwise:

    * it carries a unit the row does not ("2 lb potatoes", "2 kg flour");
    * its number is a different number (an amount edited on one side only);
    * its number is a percentage ("2% milk" names a milk, not two of them).
    """
    display = (getattr(ing, "display", "") or "").strip()
    if not display:
        return False
    parsed = units.parse_line(display)
    if parsed["unit"] or (parsed["rest"] or "").lstrip().startswith("%"):
        return True
    written = _amount(parsed["qty"])
    return written is not None and not math.isclose(
        written, quantity, rel_tol=_SAME_NUMBER)


def _text_is_the_food(ing, text: str) -> bool:
    """Whether `text` — the line minus its parsed amount — names the food and
    nothing else: nothing dropped on the way to its canonical name but
    preparation and grade, and that name one the lexicon knows — or, for a
    food it has never heard of, the name on the ingredient's own food row.

    Two questions rest on it, and both fail the same way when it is false:

    * Does a bare number count the FOOD? "2 eggs" does. "2 dozen eggs",
      "3 rashers bacon", "1 loaf bread" and "1 14oz can tomatoes" do not — the
      number counts dozens, rashers, loaves and cans, and two of those are not
      two of whatever Edibl counted.
    * Does a line with no number state NO AMOUNT? "Salt, to taste" does.
      "Two dozen eggs", "a pound of butter", "half a lemon" and "cup of sugar"
      do not: the amount is in words this parser does not read, and the words
      it leaves behind are exactly the ones canonicalising drops.

    False is "not comparable", which reports ``unknown``.
    """
    if food_resolve.dropped_qualifier(text):
        return False
    key = food_resolve.match_key(text)
    if not key:
        return False
    if food_resolve.is_known(key):
        return True
    name = getattr(getattr(ing, "food", None), "name", "") or ""
    return food_resolve.match_key(name) == key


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


def _lot_in_need_unit(item: dict, need_unit: str | None, grams_of,
                      counts_food: bool) -> float | None:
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
        # A bare count against a count — but only when the number counts the
        # FOOD. "3 rashers bacon" counts rashers; three of those are not three
        # of whatever Edibl counted.
        return value if lot_dim == "count" and counts_food else None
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
            claimed: dict[int, float], grams_of, counts_food: bool,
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
        # An amount was stated and is not a usable number. (A line that states
        # NO amount never reaches here: see ``rank_recipes``.)
        return "unknown", None, 0.0
    available, uncomparable = [], False
    for pos, item in lots:
        whole = (None if pos in unsure else
                 _lot_in_need_unit(item, need_unit, grams_of, counts_food))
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
            by_identity = identities.get(identity_to_match(text), [])
            by_name = _name_matches(ing, names)
            positions = sorted(set(by_identity) | set(by_name))
            stated, need_qty, need_unit = _need(ing, mult)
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
                states = food_reference.declared_states(text)
                unsure = frozenset(
                    p for p in fresh if p not in by_identity
                    and (food_reference.declared_states(
                            on_hand[p].get("name") or "") != states
                         or states_of_its_key(on_hand[p]) - states))
                is_food = _text_is_the_food(ing, text)
                if not fresh:
                    # Everything that matched is past its date. It is there,
                    # and whether it is usable is not this module's to say.
                    state, short_by, fraction = "unknown", None, 0.0
                elif not stated and is_food:
                    # No amount asked for, so there is nothing to compare and
                    # nothing to spend from the ledger: having the food — any
                    # lot that is not empty, a presence-only one included — is
                    # the requirement.
                    held = {_holds_some(on_hand[p]) for p in fresh}
                    if True in held:
                        state, short_by, fraction = "enough", None, 0.0
                        basis = "no_amount_required"
                    elif None in held:
                        state, short_by, fraction = "unknown", None, 0.0
                    else:
                        state, short_by, fraction = "short", None, 1.0
                else:
                    # An amount that is stated in words the parser did not
                    # read arrives here with no number, and is `unknown`.
                    state, short_by, fraction = _assess(
                        need_qty, need_unit,
                        [(p, on_hand[p]) for p in fresh], claimed, grams_of,
                        counts_food=is_food, unsure=unsure)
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
