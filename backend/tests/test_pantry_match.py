"""What can I cook with what I have — by food identity and real amounts.

Before this, "on hand" meant an Edibl lot had a similar NAME, and a recipe was
"covered" by counting ingredients that were PRESENT: 10 g of flour covered a
recipe needing 500 g, and a jar labelled "Tesco Finest Clear Blossom" covered
nothing because it is not called honey.

The rules these tests hold down, each of which is a wrong answer in someone's
kitchen if it slips:

1. **Identity first, name as fallback, never a guess.** A foodcore key from the
   same dataset snapshot on both sides makes two differently-named things the
   same food. A key from another snapshot, or no key, is not evidence — the
   line falls back to the name rule it always had, and says so (`matchedOn`).
2. **Three states, never optimistic.** `unknown` is what is reported whenever
   two amounts cannot be compared. It is never `enough`, and a recipe with one
   is not `canMake`.
3. **Several lots of one food are one supply** — and one supply is not spent
   twice by two lines of the same recipe.
4. **Both version mismatches work.** An Edibl too old to send `foodIdentity` /
   `baseQuantity` gives exactly the name/presence answer myMeal gave before.

The datasets are built with foodcore's public `build_dataset`, so every weight
below is a row this file wrote, not a number borrowed from USDA.
"""
import json
import random
from datetime import date
from types import SimpleNamespace

import foodcore
import pytest

from app.services import food_reference, food_resolve, inventory, units

VERSION = "April 2025"

HONEY = "usda:169640"
MILK = "usda:171265"
FLOUR = "usda:168894"
BUTTER_SALTED = "usda:173410"      # what foodcore's vocabulary says "butter" means
BUTTER_UNSALTED = "usda:173430"
EGG = "usda:171287"
RICE_COOKED = "usda:168878"
MUSHROOM_DRIED = "usda:168436"
QUINOA = "usda:qn7"                # a provider id with letters in it
TEFF = "usda:168917"               # a food myMeal's own lexicon does not list


def _food(key, name):
    return {"key": key, "name": name, "provider": "usda",
            "source_id": key.split(":")[-1]}


def _portion(key, measure, grams):
    return {"food_key": key, "measure": measure, "grams": grams,
            "method": "measured", "confidence": 0.9,
            "source_id": f"{key}#{measure}"}


@pytest.fixture(autouse=True)
def dataset(tmp_path, monkeypatch):
    """A small reference dataset every test in this file runs against."""
    path = tmp_path / "ref.sqlite"
    foods = [
        _food(HONEY, "Honey"),
        _food(MILK, "Milk, whole, 3.25% milkfat, with added vitamin D"),
        _food(FLOUR, "Wheat flour, white, all-purpose, enriched, bleached"),
        _food(BUTTER_SALTED, "Butter, salted"),
        _food(BUTTER_UNSALTED, "Butter, without salt"),
        _food(EGG, "Egg, whole, raw, fresh"),
        _food(RICE_COOKED, "Rice, white, long-grain, regular, enriched, cooked"),
        _food(MUSHROOM_DRIED, "Mushrooms, shiitake, dried"),
        _food(QUINOA, "Quinoa, uncooked"),
        # Not "Teff, uncooked": foodcore 0.3.0 is not sure that a bare "teff" is
        # the dry row, because what a cupboard holds may be cooked.
        _food(TEFF, "Teff"),
    ]
    portions = [
        _portion(HONEY, "cup", 339.0),
        _portion(MILK, "cup", 244.0),
        _portion(FLOUR, "cup", 125.0),
        _portion(BUTTER_SALTED, "cup", 227.0),
        # Not the real figure, on purpose: it differs from salted butter's so a
        # test can tell WHICH butter a cup was weighed as.
        _portion(BUTTER_UNSALTED, "cup", 300.0),
    ]
    foodcore.build_dataset(
        path,
        sources=[foodcore.SourceRecord("usda", VERSION, "2025-04-01", "CC0-1.0",
                                       len(foods))],
        foods=foods, portions=portions, nutrients=[],
    )
    monkeypatch.setattr(food_reference, "dataset_path",
                        lambda settings=None: str(path))
    food_reference.reset_cache()
    yield path
    food_reference.reset_cache()


# ------------------------------------------------------------------ fakes

class _Unit:
    def __init__(self, name):
        self.name, self.abbreviation = name, ""


class _Ing:
    """Just enough of a RecipeIngredient for the matcher: the line as written
    and the structured amount parsed out of it, exactly as the API stores it."""

    def __init__(self, display):
        parsed = units.parse_line(display)
        self.display = display
        self.quantity = parsed["qty"] or 0.0
        self.unit = _Unit(parsed["unit"]) if parsed["unit"] else None
        self.food = None


class _Recipe:
    def __init__(self, name, lines, rid=None):
        self.id, self.name, self.slug = rid or name.lower(), name, name.lower()
        self.ingredients = []
        for line in lines:
            self.add(line)

    def add(self, line, **attrs):
        """Append an ingredient row; `attrs` overrides what parsing found."""
        ing = _Ing(line)
        ing.recipe_id = self.id
        for name, value in attrs.items():
            setattr(ing, name, value)
        self.ingredients.append(ing)
        return self


def _component(parent, sub, quantity, unit):
    """Link `sub` into `parent` as a component row: "<quantity> <unit> <sub>"."""
    return parent.add(f"{quantity} {unit} {sub.name}", quantity=quantity,
                      unit=_Unit(unit), ref_recipe_id=sub.id, ref_recipe=sub)


def lot(name, quantity=None, unit="g", *, base=None, key=None, version=VERSION,
        kind=None):
    """One stock item in the shape `EdiblClient.get_stock()` returns.

    `base` is Edibl's `baseQuantity` as `(value, unit)`. Leaving it out is what
    an OLD Edibl sends; so is leaving out `key`.
    """
    item = {"name": name, "quantity": quantity, "unit": unit, "expiresAt": None}
    if base is not None:
        item["baseQuantity"] = {"value": base[0], "unit": base[1]}
    if key is not None:
        item["foodIdentity"] = {"foodKey": key, "datasetVersion": version}
    if kind is not None:
        item["quantityKind"] = kind
    return item


def grams(name, amount, **kw):
    return lot(name, amount, "g", base=(amount, "g"), **kw)


def ml(name, amount, **kw):
    return lot(name, amount, "ml", base=(amount, "ml"), **kw)


def count(name, amount, **kw):
    return lot(name, amount, "count", base=(amount, "count"), **kw)


def line(ingredient, stock):
    """The matcher's verdict on ONE ingredient line."""
    result = inventory.rank_recipes([_Recipe("R", [ingredient])], stock)
    return result[0]["ingredients"][0]


# ============================================================ the seam

def test_the_seam_names_a_food_and_the_snapshot_it_was_named_in():
    assert food_reference.food_identity("honey") == (HONEY, VERSION)
    assert food_reference.food_identity("honey, warmed") == (HONEY, VERSION)
    # Preparation and grade come off on the way to the canonical name...
    assert food_reference.food_identity("unsalted butter, softened") == (
        BUTTER_SALTED, VERSION)
    assert food_reference.dataset_version("usda") == VERSION


@pytest.mark.parametrize("text, weighed_as", [
    ("vegan butter", 227.0), ("goat milk", 244.0), ("runny honey", 339.0)])
def test_a_line_that_lost_a_variety_word_has_a_weight_but_no_identity(
        text, weighed_as):
    """...and a VARIETY does not. myMeal's canonical name for all three is the
    head noun, which is what they are weighed as — near enough. It is not
    enough to say a jar keyed as butter IS vegan butter, and "runny" is dropped
    by the very rule that drops "vegan". As written, foodcore knows none of
    them, so none has an identity and each is matched by name."""
    assert food_reference.grams_per("cup", text) == weighed_as

    assert food_reference.food_identity(text) is None


@pytest.mark.parametrize("ingredient, stock_key", [
    ("100 g vegan butter", BUTTER_SALTED), ("1 cup goat milk", MILK)])
def test_a_keyed_lot_is_not_matched_to_a_variety_it_was_not_keyed_as(
        ingredient, stock_key):
    got = line(ingredient, [grams("Blue top", 5000, key=stock_key)])

    assert (got["onHand"], got["matchedOn"], got["quantity"]) == (
        False, None, "short")


# --- `among`: skipping the scan, never changing the answer ---------------

_TEXTS = ["honey", "butter", "unsalted butter", "milk", "whole milk", "eggs",
          "flour", "plain flour", "vegan butter", "saffron", "egg",
          "butter, salted", "wheat flour", "usda:169640", "169640", ""]


def test_among_never_loses_a_match_the_full_resolution_would_make():
    keys = [HONEY, MILK, FLOUR, BUTTER_SALTED, BUTTER_UNSALTED, EGG]
    resolved = 0
    for text in _TEXTS:
        full = food_reference.food_identity(text)
        resolved += full is not None
        for key in keys:
            narrowed = food_reference.food_identity(text, among=frozenset({key}))
            if full is not None and full[0] == key:
                assert narrowed == full, (text, key)
            else:
                # Either skipped, or resolved in full to the same other food.
                assert narrowed in (None, full), (text, key)
    assert resolved >= 8      # the list is not vacuous


def test_among_skips_the_scan_for_a_text_that_cannot_be_one_of_those_foods(
        monkeypatch):
    scanned = []
    real = food_reference._lookup_reference_food_key

    def spy(ds, text, canonical, states):
        scanned.append(text)
        return real(ds, text, canonical, states)

    spy.cache_clear = real.cache_clear      # `reset_cache` clears it by name
    monkeypatch.setattr(food_reference, "_lookup_reference_food_key", spy)
    honey_only = frozenset({HONEY})

    assert food_reference.food_identity("milk", among=honey_only) is None
    assert food_reference.food_identity("saffron", among=honey_only) is None
    assert scanned == []
    assert food_reference.food_identity("honey", among=honey_only) == (
        HONEY, VERSION)
    assert scanned == ["honey"]


def test_among_agrees_with_the_shipped_dataset_too(monkeypatch):
    """The skip rests on foodcore's own rule — a food is only ever resolved
    from a query whose every token its name contains. Asserted against the real
    7,793-food snapshot so a foodcore that changes the rule fails here instead
    of quietly turning identity matches back into name matches."""
    monkeypatch.undo()
    food_reference.reset_cache()

    resolved = 0
    for text in ["honey", "butter", "milk", "eggs", "olive oil", "sugar",
                 "rice", "cooked rice", "salt", "water", "oats", "lemon juice",
                 "maple syrup", "all-purpose flour", "garlic", "onions",
                 # Named only by the household vocabulary: no token of the
                 # query appears in "Catsup" or "Cornstarch".
                 "ketchup", "cornflour", "icing sugar", "double cream"]:
        full = food_reference.food_identity(text)
        if full is None:
            continue
        resolved += 1
        assert food_reference.food_identity(
            text, among=frozenset({full[0]})) == full, text
    assert resolved >= 10


# --- what it costs: the food, not the spelling, and not the pantry --------

def _without_the_index(monkeypatch):
    def no_index(ds):
        return None

    no_index.cache_clear = lambda: None     # `reset_cache` clears it by name
    monkeypatch.setattr(food_reference, "_name_index", no_index)
    food_reference.reset_cache()


def _lookups():
    return food_reference._lookup_reference_food_key.cache_info().misses


def test_the_index_holds_every_food_foodcore_built():
    index = food_reference._name_index(food_reference._dataset())

    assert set(index.keys) == {HONEY, MILK, FLOUR, BUTTER_SALTED,
                               BUTTER_UNSALTED, EGG, RICE_COOKED,
                               MUSHROOM_DRIED, QUINOA, TEFF}
    assert {index.keys[p] for p in index.covering("butter")} == {
        BUTTER_SALTED, BUTTER_UNSALTED}
    assert {index.keys[p] for p in index.covering("salted butter")} == {
        BUTTER_SALTED}
    assert index.covering("peanut butter") == set()
    assert index.covering("") == set()
    assert {"usda:169640", "169640", "usda:qn7", "qn7"} <= index.identifiers


def test_a_dataset_it_cannot_read_gets_no_index_rather_than_a_wrong_one(
        tmp_path):
    """The index reads the dataset file's `food` table, whose layout foodcore
    versions. Another version, the bundled dataset (no file) or a file that
    will not open all mean "no shortcut" — the slower path, the same answers."""
    ds = food_reference._dataset()
    assert ds.schema_version == food_reference._INDEXED_SCHEMA   # as pinned

    class Handle:
        def __init__(self, path, schema_version):
            self.path, self.schema_version = path, schema_version

    assert food_reference._name_index(
        Handle(ds.path, ds.schema_version)) is not None
    for unreadable in (Handle(ds.path, ds.schema_version + 1),
                       Handle(None, ds.schema_version),
                       Handle(str(tmp_path / "gone.sqlite"), ds.schema_version)):
        assert food_reference._name_index(unreadable) is None


_SPELLINGS = [f"{adj}{food}{tail}"
              for food in ("honey", "milk", "flour", "butter", "eggs", "saffron")
              for adj in ("", "fresh ", "organic ", "finely chopped ", "warm ",
                          "Large ", "unsalted ", "dried ", "cooked ")
              for tail in ("", ", divided", ", plus extra", " (see note)",
                           ", to taste")] + _TEXTS + [
    "HONEY", "Honey", "usda:169640", "USDA:169640", " 169640 ", "169640, warmed",
    "cooked rice", "rice", "dried mushrooms", "mushrooms", "shiitake",
    "butter without salt", "salted butter", "egg whole", "raw egg",
    "honey " * 70, " ".join(f"w{i}" for i in range(70)), "!!!", "%",
    # Two conditions of the shortcut that only these reach. A provider id is
    # matched case-sensitively, so "QN7" is not the food "qn7" names — and its
    # canonical name is, which must not be looked up in its place. And a line
    # of more than 64 distinct words is refused outright, whatever its
    # canonical name would resolve to.
    "qn7", "QN7", "Qn7", "quinoa",
    "honey, " + " ".join(f"w{i}" for i in range(70))]


def test_the_index_never_changes_an_answer(monkeypatch):
    """Every shortcut it takes is one whose outcome was already known. Asked
    with the index and with none, each text names the same food; narrowed to
    a food, it is that food exactly when the full answer is."""
    keys = [HONEY, MILK, FLOUR, BUTTER_SALTED, BUTTER_UNSALTED, EGG,
            RICE_COOKED, MUSHROOM_DRIED, QUINOA]
    assert food_reference._name_index(food_reference._dataset()) is not None

    indexed = {text: food_reference.food_identity(text) for text in _SPELLINGS}
    for text, full in indexed.items():
        for key in keys:
            narrowed = food_reference.food_identity(text, among=frozenset({key}))
            if full is not None and full[0] == key:
                assert narrowed == full, (text, key)
            else:
                assert narrowed in (None, full), (text, key)

    _without_the_index(monkeypatch)
    plain = {text: food_reference.food_identity(text) for text in _SPELLINGS}

    assert indexed == plain
    assert sum(found is not None for found in indexed.values()) >= 60
    assert (indexed["qn7"], indexed["QN7"]) == ((QUINOA, VERSION), None)
    assert indexed["honey"] is not None and indexed[_SPELLINGS[-1]] is None


def test_the_spellings_of_one_food_share_one_lookup():
    """270 ways of writing six foods. A lookup is a scan of the dataset the
    first time, so it must follow the food and not the line."""
    food_reference.reset_cache()

    for text in _SPELLINGS[:270]:
        food_reference.food_identity(text)

    assert len(set(_SPELLINGS[:270])) == 270
    assert _lookups() <= 24


def test_without_the_index_each_spelling_pays_for_its_own(monkeypatch):
    """The other half of the claim above: this is what the index removes."""
    _without_the_index(monkeypatch)

    for text in _SPELLINGS[:270]:
        food_reference.food_identity(text)

    assert _lookups() > 150


def test_a_bigger_pantry_does_not_mean_more_lookups():
    """Each recipe line is asked about once however many lots carry a key —
    it was once per line per key."""
    recipe = _Recipe("Cake", ["2 tbsp honey", "1 cup milk", "250 g flour",
                              "100 g butter", "2 eggs", "1 pinch saffron"])
    pantry = [grams("Clear Blossom", 500, key=HONEY), ml("Blue top", 1000, key=MILK),
              grams("Bag", 1000, key=FLOUR)]
    crowd = [grams(f"Thing {i}", 1, key=f"usda:x{i}") for i in range(3000)]

    food_reference.reset_cache()
    (small,) = inventory.rank_recipes([recipe], pantry)
    few = _lookups()

    food_reference.reset_cache()
    (big,) = inventory.rank_recipes([recipe], pantry + crowd)

    assert _lookups() == few
    assert big == small


def test_no_food_row_is_read_per_line_per_stocked_key(monkeypatch):
    """600 keyed lots — more than any memo this module keeps — against twelve
    lines. Asking whether a line could be one of the stocked keys used to read
    each key's food row for each line (7,200 reads here, 530,000 for a real
    recipe book): it is one set intersection now, so the rows read are the few
    a matched lot is checked against."""
    recipe = _Recipe("Cake", ["2 tbsp honey", "1 cup milk", "250 g flour",
                              "100 g butter", "2 eggs", "1 pinch saffron",
                              "1 onion", "2 carrots", "1 tsp cumin",
                              "3 cloves garlic", "1 lemon", "200 g rice"])
    pantry = ([grams("Clear Blossom", 500, key=HONEY)]
              + [grams(f"Thing {i}", 1, key=f"usda:x{i}") for i in range(600)])
    ds = food_reference._dataset()
    read = []
    real = type(ds).food

    def counting(self, key):
        read.append(key)
        return real(self, key)

    monkeypatch.setattr(type(ds), "food", counting)
    food_reference.reset_cache()

    (ranked,) = inventory.rank_recipes([recipe], pantry)

    assert ranked["ingredients"][0]["matchedOn"] == "identity"
    assert len(read) <= len(recipe.ingredients)
    assert food_reference._scope.cache_info().misses == 1


def test_a_name_foodcore_does_not_know_has_no_identity():
    assert food_reference.food_identity("dragon fruit") is None
    assert food_reference.food_identity("") is None


def test_no_dataset_means_no_identity_and_no_conversion(monkeypatch):
    monkeypatch.setattr(food_reference, "dataset_path", lambda settings=None: "")
    food_reference.reset_cache()

    assert food_reference.food_identity("honey") is None
    assert food_reference.dataset_version("usda") == ""
    assert food_reference.grams_per_for_key("cup", HONEY) is None


def test_a_key_whose_snapshot_cannot_be_named_yields_no_identity(monkeypatch):
    """A key that cannot say which file it belongs to cannot be compared with
    anyone else's. foodcore itself refuses to build a snapshot with no version,
    so the way this arises is a key whose provider has no source row in the
    loaded file — and then there is no identity, only a name.

    This is the ONE place the blank-version rule is enforced: the matcher looks
    lots up by (key, version), so a lot whose identity has no version is only
    reachable by an ingredient identity with none, and there is no such thing.
    """
    monkeypatch.setattr(food_reference, "dataset_version",
                        lambda provider="", settings=None: "")

    assert food_reference.grams_per("cup", "honey") == pytest.approx(339.0)
    assert food_reference.food_identity("honey") is None
    unversioned = [grams("Clear Blossom", 340, key=HONEY, version="")]
    assert line("2 tbsp honey", unversioned)["onHand"] is False


def test_identity_and_weight_agree_on_the_food():
    """The food a line is MATCHED as is the food it is WEIGHED as.

    `food_identity` repeats `grams_per`'s preamble rather than sharing it, so
    this is what stops the two drifting: for every food in the dataset, the
    weight looked up by name equals the weight looked up by the key the
    identity returned.
    """
    for text in ("honey", "milk", "whole milk", "flour", "all-purpose flour",
                 "butter", "unsalted butter, softened"):
        identity = food_reference.food_identity(text)
        assert identity is not None, text
        assert food_reference.grams_per("cup", text) == pytest.approx(
            food_reference.grams_per_for_key("cup", identity[0])), text


def test_a_key_converts_volume_only():
    """Mass is `units`' job and a count is an estimate foodcore labels as one."""
    assert food_reference.grams_per_for_key("cup", HONEY) == pytest.approx(339.0)
    assert food_reference.grams_per_for_key("g", HONEY) is None
    assert food_reference.grams_per_for_key("clove", HONEY) is None
    assert food_reference.grams_per_for_key("cup", "usda:not-a-key") is None
    assert food_reference.grams_per_for_key("cup", "") is None


def test_the_shipped_snapshot_is_the_one_edibl_keys_against(monkeypatch):
    """The cross-app anchor. Edibl's tests pin honey to this key in this
    snapshot; if myMeal's shipped dataset ever names it differently, identity
    matching between the two apps silently stops and falls back to names."""
    monkeypatch.undo()
    food_reference.reset_cache()

    assert food_reference.food_identity("honey") == (HONEY, "SR Legacy 2018-04")


def test_the_matcher_only_scans_for_lines_that_could_be_a_stocked_food(
        monkeypatch):
    """One keyed jar of honey must not cost a dataset scan for every other
    line in the recipe book — at ~8 ms each, cold, that was most of a minute
    for a household's recipes and past the MCP sidecar's timeout."""
    scanned = []
    real = food_reference._lookup_reference_food_key

    def spy(ds, text, canonical, states):
        scanned.append(text)
        return real(ds, text, canonical, states)

    spy.cache_clear = real.cache_clear
    monkeypatch.setattr(food_reference, "_lookup_reference_food_key", spy)
    stock = [grams("Clear Blossom", 340, key=HONEY), grams("Flour", 1000)]
    recipes = [_Recipe("Cake", ["250 g flour", "2 eggs", "100 g butter",
                                "300 ml milk", "2 tbsp honey"]),
               _Recipe("Tea", ["1 tsp honey", "250 ml milk"])]

    ranked = inventory.rank_recipes(recipes, stock)

    # (Asked twice — once to match, once to weigh a spoonful against grams —
    # and answered from the cache the second time.)
    assert set(scanned) == {"honey"}
    assert [i["matchedOn"] for r in ranked for i in r["ingredients"]
            if "honey" in i["ingredient"]] == ["identity", "identity"]


# ====================================================== is it on hand?

def test_identity_matches_a_lot_whose_name_says_nothing():
    """THE case names cannot do. The jar is not called honey; its product was
    given honey's foodcore key in Edibl, and that is what it is."""
    got = line("2 tbsp honey",
               [grams("Tesco Finest Clear Blossom", 340, key=HONEY)])

    assert got["onHand"] is True
    assert got["matchedOn"] == "identity"


def test_without_the_identity_that_same_lot_is_not_the_ingredient():
    """The mutation half of the test above: strip the key and nothing connects
    the jar to the line, so it is missing rather than guessed at."""
    got = line("2 tbsp honey", [grams("Tesco Finest Clear Blossom", 340)])

    assert got["onHand"] is False
    assert got["matchedOn"] is None


def test_a_name_match_says_it_is_a_name_match():
    got = line("2 tbsp honey", [grams("Honey", 340)])

    assert (got["onHand"], got["matchedOn"]) == (True, "name")


def test_same_name_but_different_identities_is_a_name_match_not_an_identity_match():
    """The lot is called butter and keyed as UNSALTED butter; foodcore's
    vocabulary says a recipe's bare "butter" is SALTED. The keys differ, so
    this is not an identity match and must not be reported as one — and nothing
    may be converted on the strength of it (next test).

    It is still on hand BY NAME, exactly as it was before identities existed.
    A differing key is deliberately not a veto: the recipe-side key is a
    convention about what a word usually means, USDA files near-identical foods
    under separate ids, and telling someone with butter in the fridge that they
    have no butter because theirs is unsalted is the worse error.
    """
    got = line("100 g butter", [grams("Butter", 250, key=BUTTER_UNSALTED)])

    assert got["onHand"] is True
    assert got["matchedOn"] == "name"
    assert got["quantity"] == "enough"      # g against g needs no identity


def test_a_key_from_another_snapshot_is_not_an_identity():
    """A foodcore key is a provider id a rebuilt dataset may re-point. The same
    string chosen against a different file proves nothing about this one."""
    stale = [grams("Clear Blossom", 340, key=HONEY, version="SR Legacy 1999-01")]

    assert line("2 tbsp honey", stale)["onHand"] is False


def test_a_key_with_no_snapshot_is_not_an_identity():
    unversioned = [grams("Clear Blossom", 340, key=HONEY, version="")]

    assert line("2 tbsp honey", unversioned)["onHand"] is False


def test_an_ingredient_foodcore_cannot_name_falls_back_to_its_name():
    """Garlic is a food myMeal's lexicon knows and this dataset does not."""
    got = line("2 cloves garlic", [count("Garlic", 2, key="usda:000001")])

    assert (got["onHand"], got["matchedOn"]) == (True, "name")


def test_identity_and_name_lots_are_one_supply_labelled_by_the_weaker():
    """A keyed jar and an unkeyed jar of honey are both honey. They add up; and
    because the verdict rests partly on a name match, that is what is reported."""
    stock = [grams("Clear Blossom", 200, key=HONEY), grams("Honey", 200)]

    got = line("350 g honey", stock)

    assert got["matchedOn"] == "name"
    assert got["quantity"] == "enough"


def test_the_name_rule_still_refuses_a_materially_different_food():
    """Identity is an addition. It must not loosen the material boundary the
    name rule already enforces."""
    assert line("2 tbsp rice vinegar", [grams("Rice", 500)])["onHand"] is False
    assert line("1 cup almond milk", [ml("Milk", 1000)])["onHand"] is False


# ===================================================== is there enough?
# --- mass ---------------------------------------------------------------

def test_mass_enough():
    got = line("500 g flour", [lot("Flour", 1, "kg", base=(1000, "g"))])

    assert (got["quantity"], got["shortBy"]) == ("enough", None)


def test_mass_short_says_by_how_much_in_the_recipes_unit():
    """Ten grams of flour does not cover a recipe needing five hundred."""
    got = line("500 g flour", [grams("Flour", 10)])

    assert got["quantity"] == "short"
    assert got["shortBy"] == {"quantity": 490.0, "unit": "g"}


def test_mass_short_is_reported_in_the_unit_the_recipe_used():
    got = line("1 kg flour", [grams("Flour", 250)])

    assert got["shortBy"] == {"quantity": 0.75, "unit": "kg"}


def test_mass_unknown_when_the_lot_has_no_amount():
    """'Some flour' — an Edibl presence lot — is on hand and proves nothing
    about 500 g of it."""
    got = line("500 g flour", [lot("Flour", None, "g")])

    assert (got["onHand"], got["quantity"], got["shortBy"]) == (True, "unknown", None)


# --- volume -> mass, through a food -------------------------------------

def test_a_cup_of_honey_against_grams_of_honey_enough():
    """1 cup of honey is 339 g. That is a fact about honey, read by key."""
    got = line("1 cup honey", [grams("Clear Blossom", 500, key=HONEY)])

    assert (got["matchedOn"], got["quantity"]) == ("identity", "enough")


def test_a_cup_of_honey_against_grams_of_honey_short():
    got = line("1 cup honey", [grams("Clear Blossom", 300, key=HONEY)])

    assert got["quantity"] == "short"
    assert got["shortBy"]["unit"] == "cup"
    assert got["shortBy"]["quantity"] == pytest.approx((339 - 300) / 339, abs=1e-3)


def test_grams_of_honey_against_a_litre_of_honey():
    """The other direction, off the same published portion: 339 g per cup is
    1.4329 g/ml, so a litre is 1432.9 g."""
    litre = [ml("Clear Blossom", 1000, key=HONEY)]

    assert line("680 g honey", litre)["quantity"] == "enough"
    short = line("2 kg honey", litre)
    assert short["quantity"] == "short"
    assert short["shortBy"]["unit"] == "kg"
    assert short["shortBy"]["quantity"] == pytest.approx(
        (2000 - 1000 * 339 / units.base_amount(1.0, "cup")[1]) / 1000, abs=1e-3)


def test_a_cup_against_grams_is_unknown_when_foodcore_cannot_name_the_food():
    """No food, no density. Not the density table, not a learned conversion."""
    got = line("1 cup olive oil", [grams("Olive oil", 5000)])

    assert (got["onHand"], got["quantity"]) == (True, "unknown")


def test_a_cup_against_grams_is_unknown_when_foodcore_publishes_no_weight():
    """Egg is in the dataset and publishes no volume portion. Knowing which
    food it is does not make its density known."""
    got = line("1 cup egg", [grams("Egg", 5000, key=EGG)])

    assert (got["matchedOn"], got["quantity"]) == ("identity", "unknown")


def test_a_cup_against_grams_is_unknown_with_no_dataset(monkeypatch):
    monkeypatch.setattr(food_reference, "dataset_path", lambda settings=None: "")
    food_reference.reset_cache()

    assert line("1 cup honey", [grams("Honey", 5000)])["quantity"] == "unknown"


def test_the_density_table_is_never_what_makes_an_amount_enough(monkeypatch):
    """`units` has a hand-written density for honey. It is good enough for a
    weight readout and it is NOT evidence here: with foodcore refusing, the
    answer is unknown even though the table could have produced a number."""
    monkeypatch.setattr(food_reference, "dataset_path", lambda settings=None: "")
    food_reference.reset_cache()
    assert units.to_grams("1 cup honey") is not None     # the table does answer

    assert line("1 cup honey", [grams("Honey", 5000)])["quantity"] == "unknown"


def test_a_name_matched_lot_is_weighed_as_the_recipes_food_never_its_own():
    """The lot is unsalted butter and the line is matched by NAME (see above).
    A cup of the RECIPE's butter is 227 g, so 250 g is enough. This dataset
    says a cup of the LOT's butter is 300 g: converting with the lot's key
    would report 250 g as short. Removing the lot's key changes nothing."""
    keyed = line("1 cup butter", [grams("Butter", 250, key=BUTTER_UNSALTED)])
    bare = line("1 cup butter", [grams("Butter", 250)])

    assert keyed["quantity"] == bare["quantity"] == "enough"
    assert keyed["matchedOn"] == bare["matchedOn"] == "name"


# --- count --------------------------------------------------------------

def test_count_enough_and_short():
    assert line("3 eggs", [count("Eggs", 6)])["quantity"] == "enough"

    short = line("8 eggs", [count("Eggs", 6)])
    assert (short["quantity"], short["shortBy"]) == (
        "short", {"quantity": 2.0, "unit": ""})


def test_a_count_against_a_weight_is_unknown():
    """foodcore labels every per-item weight an estimate. Three eggs against
    500 g of egg is not a comparison anyone here can make honestly."""
    got = line("3 eggs", [grams("Eggs", 500, key=EGG)])

    assert (got["onHand"], got["quantity"]) == (True, "unknown")


@pytest.mark.parametrize("ingredient, on_shelf", [
    ("3 rashers bacon", count("Bacon", 5)),
    # Singular and invariant words count something else just the same.
    ("2 dozen eggs", count("Eggs", 2)),
    ("1 dozen eggs", count("Eggs", 6)),
    ("1 14oz can tomatoes", count("Tomatoes", 1)),
    ("1 loaf bread", count("Bread", 2)),
    ("1 bag spinach", count("Spinach", 1)),
    ("1 head garlic", count("Garlic", 1)),
])
def test_a_count_of_something_else_is_unknown(ingredient, on_shelf):
    """"3 rashers bacon" counts rashers and "2 dozen eggs" counts dozens.
    Edibl's number counts whatever was put on the shelf. Two eggs are not two
    dozen eggs, and a recipe needing them is not makeable."""
    recipe = _Recipe("R", [ingredient])

    (got,) = inventory.rank_recipes([recipe], [on_shelf])

    assert got["canMake"] is False
    assert [(i["onHand"], i["quantity"]) for i in got["ingredients"]] == [
        (True, "unknown")]


def test_a_unit_row_that_says_count_is_still_asked_what_it_counts():
    """Spelling Edibl's own unit on the recipe row is not a way round it."""
    recipe = _Recipe("R", []).add("3 rashers bacon", unit=_Unit("count"))

    (got,) = inventory.rank_recipes([recipe], [count("Bacon", 5)])
    assert got["ingredients"][0]["quantity"] == "unknown"

    eggs = _Recipe("R", []).add("3 eggs", unit=_Unit("count"))
    (got,) = inventory.rank_recipes([eggs], [count("Eggs", 5)])
    assert got["ingredients"][0]["quantity"] == "enough"


def test_a_food_the_lexicon_has_never_heard_of_counts_by_its_own_food_row():
    """"2 dragon fruit" is not in the lexicon, so nothing can say whether a
    word in it is a portion. The ingredient's own food row can: the text is
    exactly that food, so the number counts it."""
    food = SimpleNamespace(name="dragon fruit", aliases="")
    known = _Recipe("R", []).add("2 dragon fruit", food=food)
    (got,) = inventory.rank_recipes([known], [count("Dragon fruit", 3)])
    assert got["ingredients"][0]["quantity"] == "enough"

    # ...and "2 punnets dragon fruit" is not exactly that food.
    punnets = _Recipe("R", []).add("2 punnets dragon fruit", food=food)
    (got,) = inventory.rank_recipes([punnets], [count("Dragon fruit", 3)])
    assert got["ingredients"][0] == {
        "ingredient": "2 punnets dragon fruit", "onHand": True,
        "matchedOn": "name", "quantity": "unknown", "basis": None,
        "shortBy": None,
        "reason": "may_not_match",
        "reasonText": "You have Dragon fruit, but myMeal can't tell if it is "
                      "what this line means."}


def test_a_food_only_foodcore_knows_is_vouched_for_by_its_foodcore_name():
    """"Teff" is not in myMeal's lexicon and the jar is not called teff.
    The line resolves to the jar's key, and the line's words are words of the
    name foodcore gives that food — so they name it, and nothing else."""
    assert not food_resolve.is_known("teff")
    got = line("200 g teff, rinsed", [grams("Highland grain", 500, key=TEFF)])

    assert (got["matchedOn"], got["quantity"], got["basis"]) == (
        "identity", "enough", "compared")


@pytest.mark.parametrize("label", ["Teff (mix 50/50)", "Teff, sprouted"])
def test_foodcores_name_vouches_for_the_keyed_lot_and_no_other(label):
    """The second lot matches by name, and is not called just "teff", a word
    nobody here can read. The first lot's key says nothing about it."""
    recipe = _Recipe("R", []).add(
        "200 g teff", food=SimpleNamespace(name="teff", aliases=""))
    stock = [grams("Highland grain", 50, key=TEFF),
             grams(label, 500)]
    got = inventory.rank_recipes([recipe], stock)[0]["ingredients"][0]

    assert (got["matchedOn"], got["quantity"], got["basis"]) == (
        "name", "unknown", None)


def test_a_state_only_the_note_declares_is_asked_of_a_keyed_lot_too():
    """The key was looked up from "teff"; the row's note says "cooked". 500 g
    of the dry grain is not known to be 200 g of that."""
    stock = [grams("Highland grain", 500, key=TEFF)]

    def noted(note):
        recipe = _Recipe("R", []).add("200 g teff", note=note)
        return inventory.rank_recipes([recipe], stock)[0]["ingredients"][0]

    assert (noted("rinsed")["matchedOn"], noted("rinsed")["quantity"]) == (
        "identity", "enough")
    assert (noted("cooked")["matchedOn"], noted("cooked")["quantity"]) == (
        "identity", "unknown")


def test_a_key_match_does_not_explain_the_other_words_on_the_line():
    """The line is eggs by its canonical name, so it matches the keyed box.
    "For every guest" is not a word of any name of an egg."""
    assert food_reference.food_identity("eggs (for every guest)") == (
        EGG, VERSION)

    got = line("2 eggs (for every guest)", [count("Hen's finest", 12, key=EGG)])

    assert (got["matchedOn"], got["quantity"], got["basis"]) == (
        "identity", "unknown", None)


@pytest.mark.parametrize("text, key, named", [
    ("quinoa", QUINOA, True),
    ("Quinoa uncooked", QUINOA, True),
    ("quinoa flakes", QUINOA, False),         # one word that is not its name
    ("quinoa", EGG, False),                   # a name of some other food
    ("butter", BUTTER_SALTED, True),          # the household word for it
    ("butter", BUTTER_UNSALTED, True),        # and a word of this one's name
    ("flour", FLOUR, True),
    ("plain flour", FLOUR, True),             # household only: not in its name
    ("", QUINOA, False),
    ("quinoa", "usda:nope", False),
])
def test_what_is_a_name_of_a_food(text, key, named):
    assert food_reference.is_a_name_of(text, key) is named


def test_a_name_check_with_no_dataset_is_no(monkeypatch):
    monkeypatch.setattr(food_reference, "dataset_path", lambda settings=None: "")
    food_reference.reset_cache()

    assert food_reference.is_a_name_of("quinoa", QUINOA) is False


# --- the same name, a different state ------------------------------------

@pytest.mark.parametrize("ingredient, on_shelf", [
    ("100 g dried mushrooms", grams("Mushrooms", 150)),
    ("2 cups rice", grams("Cooked rice", 400)),
    ("50 g fresh basil", grams("Dried basil", 60)),
    ("3 tomatoes", count("Canned tomatoes", 3)),
    ("3 tomatoes", count("Sun-dried tomatoes", 10)),
])
def test_a_name_match_across_a_state_is_on_hand_but_its_amount_is_not_judged(
        ingredient, on_shelf):
    """The name rule drops "dried", "cooked" and "canned" — right for "do I
    have it", which is what it has always answered and still does. 150 g of
    mushrooms is not 100 g of dried mushrooms."""
    got = line(ingredient, [on_shelf])

    assert (got["onHand"], got["matchedOn"], got["quantity"]) == (
        True, "name", "unknown")


@pytest.mark.parametrize("ingredient, on_shelf", [
    ("50 g sundried tomatoes", grams("Tomatoes", 60)),
    ("200 g rice", grams("Precooked rice", 250)),
    ("200 g rice", grams("Pre-cooked rice", 250)),
    ("200 g rice", grams("Microwave rice", 250)),
    ("300 g chicken", grams("Leftover chicken", 400)),
    ("300 g chicken", grams("Roast chicken", 400)),
    ("2 potatoes", count("Baked potatoes", 3)),
    ("20 g ginger", grams("Pickled ginger", 50)),
    ("20 g ginger", grams("Crystallised ginger", 50)),
    ("200 ml milk", ml("Dry milk", 400)),
])
def test_the_spellings_a_pantry_is_labelled_with_are_states_too(
        ingredient, on_shelf):
    got = line(ingredient, [on_shelf])

    assert (got["onHand"], got["matchedOn"], got["quantity"]) == (
        True, "name", "unknown")


def test_the_label_spellings_do_not_change_what_the_seam_will_weigh():
    """They are read when two NAMES are compared and nowhere else. In the
    list that decides which foods `grams_per` weighs they would take "1 cup
    dry lentils" and "dry oats" from an answer to a refusal."""
    assert food_reference.declared_states("dry milk") == {"dry"}
    assert not food_reference._LABEL_STATE_WORDS & food_reference._STATE_WORDS
    assert food_reference._declared_states("dry roast baked pickled") == set()


# --- the name is silent and the key is not --------------------------------

@pytest.mark.parametrize("ingredient, on_shelf", [
    ("200 g rice", grams("Rice", 300, key=RICE_COOKED)),
    ("150 g mushrooms", grams("Mushrooms", 150, key=MUSHROOM_DRIED)),
])
def test_a_name_matched_lot_keyed_to_another_state_is_not_compared(
        ingredient, on_shelf):
    """The lot is called "Rice" and somebody keyed it to cooked rice. The key
    is not the recipe's food, so this is a name match — and the key still says
    which rice the 300 g is."""
    got = line(ingredient, [on_shelf])

    assert (got["onHand"], got["matchedOn"], got["quantity"]) == (
        True, "name", "unknown")


def test_a_key_that_declares_the_state_the_line_asked_for_is_compared():
    cooked = line("200 g cooked rice", [grams("Cooked rice", 300, key=RICE_COOKED)])
    assert cooked["quantity"] == "enough"

    # ...and a line that names a state its lot's key is silent about is
    # judged on the names alone, as before: both say "cooked".
    silent = line("200 g cooked rice", [grams("Cooked rice", 300, key=EGG)])
    assert (silent["matchedOn"], silent["quantity"]) == ("name", "enough")


def test_a_differing_key_that_declares_no_state_is_still_a_name_match():
    """Not a veto: a lot called "Butter" and keyed to unsalted butter is
    butter for a line the vocabulary resolves to salted."""
    got = line("100 g butter", [grams("Butter", 250, key=BUTTER_UNSALTED)])

    assert (got["matchedOn"], got["quantity"]) == ("name", "enough")


def test_a_key_from_another_snapshot_says_nothing_about_the_state():
    """It may name a different food in the file it came from."""
    got = line("200 g rice", [grams("Rice", 300, key=RICE_COOKED,
                                    version="some other file")])

    assert (got["matchedOn"], got["quantity"]) == ("name", "enough")


def test_the_same_state_on_both_sides_is_compared():
    got = line("100 g dried mushrooms", [grams("Dried mushrooms", 150)])

    assert got["quantity"] == "enough"


def test_a_lot_matched_by_identity_is_not_second_guessed_by_its_name():
    """The key says what it is; the label on the jar is just a label."""
    got = line("1 cup honey", [grams("Dried-flower honey jar", 400, key=HONEY)])

    assert (got["matchedOn"], got["quantity"]) == ("identity", "enough")


def test_a_named_unit_compares_only_with_the_very_same_unit():
    assert line("1 can chickpeas", [lot("Chickpeas", 2, "can")])["quantity"] == "enough"
    assert line("3 can chickpeas", [lot("Chickpeas", 2, "can")])["shortBy"] == {
        "quantity": 1.0, "unit": "can"}
    # A can is not a tin, not a count, and not 400 g.
    for other in (lot("Chickpeas", 2, "tin"), count("Chickpeas", 2),
                  grams("Chickpeas", 800)):
        assert line("1 can chickpeas", [other])["quantity"] == "unknown"


def test_a_pantry_unit_is_never_read_through_the_recipe_unit_aliases():
    """`canonical_unit` reads "c" as cup — right for a recipe line, and in a
    pantry "c" is at least as likely to be a can. A lot's unit is compared as
    written; without Edibl's own base amount, "3 c" is not three cups."""
    assert units.canonical_unit("c") == "cup"

    assert line("2 cups flour", [lot("Flour", 3, "c")])["quantity"] == "unknown"


# --- no amount on the recipe side ---------------------------------------

_NO_AMOUNT = {"onHand": True, "quantity": "enough",
              "basis": "no_amount_required", "shortBy": None,
              "reason": None,
              "reasonText": None}


def test_a_line_with_no_amount_asks_only_that_the_food_be_there_by_name():
    """"Salt, to taste" states no quantity, so there is none to fall short of.
    Having salt satisfies it — and the line says that is WHY it is enough,
    because nothing was compared."""
    got = line("salt, to taste", [grams("Salt", 500)])

    assert got == {"ingredient": "salt, to taste", "matchedOn": "name",
                   **_NO_AMOUNT}


def test_a_line_with_no_amount_is_satisfied_by_an_identity_match_too():
    got = line("honey, to drizzle", [grams("Clear Blossom", 340, key=HONEY)])

    assert got == {"ingredient": "honey, to drizzle", "matchedOn": "identity",
                   **_NO_AMOUNT}


@pytest.mark.parametrize("on_shelf", [
    lot("Salt", None, "g"),                 # "some salt": Edibl has no number
    lot("Salt", None, "presence"),
    lot("Salt", 1, "tub"),                  # a unit nothing converts
    grams("Salt", 0.5),                     # hardly any — still asked for none
])
def test_a_line_with_no_amount_is_satisfied_by_any_lot_even_an_unmeasured_one(
        on_shelf):
    got = line("salt, to taste", [on_shelf])

    assert (got["onHand"], got["quantity"], got["basis"]) == (
        True, "enough", "no_amount_required")


@pytest.mark.parametrize("written", [
    "salt, to taste", "olive oil, for frying", "flour, for dusting",
    "butter, for greasing", "fresh spinach", "Salt"])
def test_these_lines_state_no_amount(written):
    name = written.split(",")[0].replace("fresh ", "")
    got = line(written, [lot(name.capitalize(), None, "g", kind="presence")])

    assert (got["quantity"], got["basis"]) == ("enough", "no_amount_required")


@pytest.mark.parametrize("written, on_shelf", [
    ("two dozen eggs", count("Eggs", 1)),
    ("a pound of butter", grams("Butter", 5)),
    ("two cups flour", grams("Flour", 10)),
    ("three eggs", count("Eggs", 1)),
    ("a pint of milk", ml("Milk", 0)),
    ("a kilo of flour", grams("Flour", 10)),
    ("cup of sugar", grams("Sugar", 10)),
    ("dozen eggs", count("Eggs", 1)),
    ("can of tomatoes", count("Tomatoes", 1)),
    ("half a lemon", lot("Lemons", None, "count", kind="presence")),
])
def test_an_amount_in_words_is_a_stated_amount_not_no_amount(written, on_shelf):
    """No numeral, and still an amount: it is in words this parser does not
    read. Presence is not enough for a pound of butter. The words left in
    front of the food are exactly what canonicalising drops, so the test for
    "no amount" is the test for "a bare number counts the food": the text has
    to BE the food."""
    assert units.parse_line(written)["qty"] is None     # the parser saw none

    (got,) = inventory.rank_recipes([_Recipe("R", [written])], [on_shelf])

    assert [(i["onHand"], i["quantity"], i["basis"])
            for i in got["ingredients"]] == [(True, "unknown", None)]
    assert (got["canMake"], got["unknownCount"]) == (False, 1)


def test_recipes_written_in_number_words_are_not_makeable_from_scraps():
    """The two the review found: one egg and five grams of butter made "two
    dozen eggs, a pound of butter"."""
    stock = [count("Eggs", 1), grams("Butter", 5), grams("Flour", 10),
             ml("Milk", 0)]
    recipes = [_Recipe("Brioche", ["two dozen eggs", "a pound of butter"]),
               _Recipe("Batter", ["two cups flour", "three eggs",
                                  "a pint of milk"])]

    ranked = inventory.rank_recipes(recipes, stock)

    assert [(r["name"], r["canMake"], r["unknownCount"]) for r in ranked] == [
        ("Brioche", False, 2), ("Batter", False, 3)]


# --- past its date ---------------------------------------------------------

TODAY = date(2026, 6, 15)


def _dated(item, expires_at):
    return {**item, "expiresAt": expires_at}


def _line_on(ingredient, stock, today=TODAY):
    (got,) = inventory.rank_recipes([_Recipe("R", [ingredient])], stock, today)
    return got, got["ingredients"][0]


def test_a_lot_past_its_date_is_on_hand_and_proves_nothing():
    recipe, got = _line_on("1 cup milk", [_dated(ml("Milk", 1000), "2026-06-14")])

    assert (got["onHand"], got["matchedOn"], got["quantity"], got["basis"],
            got["shortBy"]) == (True, "name", "unknown", None, None)
    # Presence is what it always was: the carton is on the shelf.
    assert (recipe["haveCount"], recipe["missing"], recipe["canMake"]) == (
        1, [], False)


@pytest.mark.parametrize("expires_at", [
    "2026-06-15", "2026-06-15T23:59:00", "2026-06-16", "2030-01-01", None, "",
    "soon", "14/06/2026", 12345, {"date": "2020-01-01"}])
def test_a_lot_on_or_before_its_date_or_with_none_counts(expires_at):
    """The day on the label is still a day to use it; a date that cannot be
    read is no date. (Not `20260614`: from Python 3.11 that IS an ISO date,
    and a lot dated yesterday.)"""
    _, got = _line_on("1 cup milk", [_dated(ml("Milk", 1000), expires_at)])

    assert (got["quantity"], got["basis"]) == ("enough", "compared")


def test_expired_lots_are_left_out_of_the_sum():
    stock = [_dated(ml("Milk", 1000), "2026-06-01"), ml("Milk", 100)]

    _, short = _line_on("200 ml milk", stock)
    assert (short["quantity"], short["shortBy"]) == (
        "short", {"quantity": 100.0, "unit": "ml"})

    _, enough = _line_on("100 ml milk", stock)
    assert enough["quantity"] == "enough"


def test_an_expired_lot_is_not_having_it_for_a_line_with_no_amount():
    _, only = _line_on("salt, to taste", [_dated(grams("Salt", 500), "2020-01-01")])
    assert (only["onHand"], only["quantity"], only["basis"]) == (
        True, "unknown", None)

    _, both = _line_on("salt, to taste", [
        _dated(grams("Salt", 500), "2020-01-01"), grams("Salt", 0)])
    assert both["quantity"] == "short"          # the one in date is empty


def test_the_match_is_labelled_by_the_lots_that_were_counted():
    stock = [_dated(grams("Honey", 500), "2020-01-01"),
             grams("Clear Blossom", 500, key=HONEY)]

    _, got = _line_on("2 tbsp honey", stock)

    assert (got["matchedOn"], got["quantity"]) == ("identity", "enough")


def test_today_is_today_unless_it_is_given():
    long_gone = [_dated(ml("Milk", 1000), "2001-01-01")]

    assert line("1 cup milk", long_gone)["quantity"] == "unknown"


# --- a number with no unit row, and a line that says otherwise ------------

@pytest.mark.parametrize("written, stored, on_shelf", [
    ("2 lb potatoes", 2, count("Potatoes", 2)),
    ("2 kg flour", 2, count("Flour", 2)),
    ("3 cups milk", 3, count("Milk", 3)),
    ("12 oz chocolate chips", 12, count("Chocolate chips", 12)),
    ("400 grams tomatoes", 400, count("Tomatoes", 400)),
])
def test_a_quantity_with_no_unit_row_is_not_a_count_when_the_line_has_a_unit(
        written, stored, on_shelf):
    """What the API stores for `{"display": "2 lb potatoes", "quantity": 2}`:
    a number and no unit. Read as a count, two potatoes cover two pounds."""
    recipe = _Recipe("R", []).add(written, quantity=stored, unit=None)

    (got,) = inventory.rank_recipes([recipe], [on_shelf])

    assert [(i["onHand"], i["quantity"], i["basis"])
            for i in got["ingredients"]] == [(True, "unknown", None)]
    assert got["canMake"] is False


def test_a_unit_typed_into_the_food_box_is_still_a_unit():
    """The editor row: amount 2, unit left blank, food "kg flour"."""
    recipe = _Recipe("R", []).add("2 kg flour", quantity=2, unit=None)
    recipe.ingredients[0].food = type("Food", (), {"name": "kg flour"})()

    (got,) = inventory.rank_recipes([recipe], [count("Flour", 2)])

    assert got["ingredients"][0]["quantity"] == "unknown"


@pytest.mark.parametrize("written, on_shelf", [
    ("2% milk", count("Milk", 2)),
    ("2 % milk", count("Milk", 2)),
])
def test_a_percentage_is_not_an_amount(written, on_shelf):
    """The parser reads the 2 of "2% milk" as a quantity. It names a milk."""
    assert units.parse_line(written)["qty"] is not None

    got = line(written, [on_shelf])

    assert (got["onHand"], got["quantity"], got["basis"]) == (
        True, "unknown", None)


def test_a_number_edited_on_one_side_only_is_not_compared():
    """The text says two, the row says six: nobody knows which is meant."""
    recipe = _Recipe("R", []).add("2 eggs", quantity=6.0)

    (got,) = inventory.rank_recipes([recipe], [count("Eggs", 12)])

    assert got["ingredients"][0]["quantity"] == "unknown"


@pytest.mark.parametrize("written, stored, need", [
    ("2 eggs", 2.0, 2), ("1/3 lemon", 0.33, 1), ("2-3 lemons", 2.0, 2)])
def test_a_bare_count_the_text_agrees_with_is_still_compared(
        written, stored, need):
    """Rounding is not disagreement, and a range's low end is the amount."""
    food = "lemon" if "lemon" in written else "eggs"
    recipe = _Recipe("R", []).add(written, quantity=stored)
    recipe.ingredients[0].food = type("Food", (), {"name": food})()

    (got,) = inventory.rank_recipes(
        [recipe], [count(food.capitalize(), need)])

    assert (got["ingredients"][0]["quantity"],
            got["ingredients"][0]["basis"]) == ("enough", "compared")


# --- what counts as having it --------------------------------------------

def test_a_lot_measured_at_zero_is_not_having_the_food():
    """An empty jar on the shelf is a record of something that ran out."""
    for empty in (grams("Salt", 0), lot("Salt", 0, "tub"),
                  lot("Salt", 0, "g", kind="exact"),
                  # ...whichever of its two numbers says so
                  lot("Salt", None, "tub", base=(0, "g"))):
        got = line("salt, to taste", [empty])
        assert (got["onHand"], got["quantity"], got["basis"], got["shortBy"]) == (
            True, "short", None, None), empty

    recipe = _Recipe("Chips", ["500 g potatoes", "salt, to taste"])
    (got,) = inventory.rank_recipes(
        [recipe], [grams("Potatoes", 1000), grams("Salt", 0)])
    assert (got["canMake"], got["shortCount"]) == (False, 1)


def test_a_lot_edibl_is_not_sure_exists_is_not_having_the_food_either():
    """Edibl's kind `unknown` is "we don't even know if we have it" — neither
    there nor gone, so neither enough nor short. `presence` is the opposite
    claim: there is some."""
    unsure = line("salt, to taste", [lot("Salt", None, "g", kind="unknown")])
    assert (unsure["onHand"], unsure["quantity"], unsure["basis"]) == (
        True, "unknown", None)

    some = line("salt, to taste", [lot("Salt", None, "g", kind="presence")])
    assert (some["quantity"], some["basis"]) == ("enough", "no_amount_required")


def test_one_real_lot_among_empty_and_unsure_ones_is_having_it():
    stock = [grams("Salt", 0), lot("Salt", None, "g", kind="unknown"),
             grams("Sea salt", 30)]
    stock[2]["name"] = "Salt"

    got = line("salt, to taste", stock)

    assert (got["quantity"], got["basis"]) == ("enough", "no_amount_required")


def test_an_edibl_too_old_to_send_a_kind_is_taken_at_its_word():
    """No `quantityKind` to read, so a lot with no number is some of it — as
    it was. A zero is still a zero."""
    assert line("salt, to taste", _old_edibl(("Salt", None, "g")))[
        "basis"] == "no_amount_required"
    assert line("salt, to taste", _old_edibl(("Salt", 0, "g")))[
        "quantity"] == "short"


def test_a_line_with_no_amount_whose_food_is_not_on_hand_is_still_missing():
    recipe = _Recipe("Chips", ["500 g potatoes", "salt, to taste"])

    (got,) = inventory.rank_recipes([recipe], [grams("Potatoes", 1000)])

    assert got["ingredients"][1] == {
        "ingredient": "salt, to taste", "onHand": False, "matchedOn": None,
        "quantity": "short", "basis": None, "shortBy": None,
        "reason": None,
        "reasonText": None}
    assert (got["canMake"], got["missingCount"], got["shortCount"]) == (False, 1, 1)
    assert got["missing"] == ["salt, to taste"]


def test_a_recipe_is_makeable_when_its_only_unmeasured_lines_ask_for_no_amount():
    """Most real recipes end with a line like these. None of the three could
    ever be compared — the salt is a presence lot, the oil is in a bottle —
    and none needs to be."""
    stock = [grams("Flour", 1000), lot("Salt", None, "presence"),
             lot("Olive oil", 1, "bottle")]
    recipe = _Recipe("Flatbread", ["250 g flour", "salt, to taste",
                                   "olive oil, for frying"])

    (got,) = inventory.rank_recipes([recipe], stock)

    assert (got["canMake"], got["shortCount"], got["unknownCount"]) == (True, 0, 0)
    assert [(i["quantity"], i["basis"]) for i in got["ingredients"]] == [
        ("enough", "compared"), ("enough", "no_amount_required"),
        ("enough", "no_amount_required")]


def test_the_same_recipe_with_an_amount_on_that_line_is_not_makeable():
    """The rule that did not change. Ask for FIVE GRAMS of salt and "some
    salt" can no longer answer: that is `unknown`, and it withholds canMake."""
    stock = [grams("Flour", 1000), lot("Salt", None, "presence"),
             lot("Olive oil", 1, "bottle")]
    recipe = _Recipe("Flatbread", ["250 g flour", "5 g salt",
                                   "olive oil, for frying"])

    (got,) = inventory.rank_recipes([recipe], stock)

    assert got["ingredients"][1] == {
        "ingredient": "5 g salt", "onHand": True, "matchedOn": "name",
        "quantity": "unknown", "basis": None, "shortBy": None,
        "reason": "no_amount_in_edibl",
        "reasonText": "You have Salt, but Edibl has no exact amount for it."}
    assert (got["canMake"], got["unknownCount"]) == (False, 1)


@pytest.mark.parametrize("written", [
    "a 400g tin of tomatoes",       # an amount the parser did not structure
    "tomatoes (about 3)",
    "½ tin tomatoes",
])
def test_a_numeral_in_the_line_is_a_stated_amount_even_when_it_was_not_parsed(
        written):
    """Amountless means NO amount, not "none that was understood". A number
    in the text asked for a quantity nobody here could read."""
    recipe = _Recipe("Sauce", []).add(written, quantity=0.0, unit=None)

    (got,) = inventory.rank_recipes([recipe], [count("Tomatoes", 6)])

    assert [(i["onHand"], i["quantity"], i["basis"])
            for i in got["ingredients"]] == [(True, "unknown", None)]
    assert got["canMake"] is False


def test_an_amount_that_is_stated_but_unusable_is_not_amountless():
    recipe = _Recipe("Odd", []).add("flour", quantity=float("nan")) \
                               .add("sugar", quantity=-2.0)

    (got,) = inventory.rank_recipes(
        [recipe], [grams("Flour", 1000), grams("Sugar", 1000)])

    assert [(i["quantity"], i["basis"]) for i in got["ingredients"]] == [
        ("unknown", None), ("unknown", None)]
    assert got["canMake"] is False


def test_a_line_with_no_amount_spends_nothing():
    """"Flour, for dusting" takes nothing from the bag the dough needs."""
    recipe = _Recipe("Loaf", ["flour, for dusting", "500 g flour"])

    (got,) = inventory.rank_recipes([recipe], [grams("Flour", 500)])

    assert [(i["quantity"], i["basis"]) for i in got["ingredients"]] == [
        ("enough", "no_amount_required"), ("enough", "compared")]
    assert got["canMake"] is True


def test_a_food_not_on_hand_is_short_by_the_whole_amount():
    got = line("500 g flour", [])

    assert (got["onHand"], got["matchedOn"]) == (False, None)
    assert got["quantity"] == "short"
    assert got["shortBy"] == {"quantity": 500.0, "unit": "g"}


def test_a_food_not_on_hand_with_no_amount_is_short_with_nothing_to_state():
    got = line("salt, to taste", [])

    assert (got["quantity"], got["basis"], got["shortBy"]) == ("short", None, None)


# --- components ----------------------------------------------------------

def test_a_component_in_whole_batches_scales_what_its_ingredients_need():
    stock = _Recipe("Stock", ["100 g butter"])
    soup = _component(_Recipe("Soup", []), stock, 2, "batch")

    (got,) = inventory.rank_recipes([soup], [grams("Butter", 150)])

    assert got["ingredients"][0]["shortBy"] == {"quantity": 50.0, "unit": "g"}


def test_a_scaled_bare_count_is_checked_against_the_text_before_scaling():
    """Two batches of "2 eggs" need four. The text still says two — it agrees
    with the row it was parsed from, not with the scaled amount."""
    custard = _Recipe("Custard", ["2 eggs"])
    trifle = _component(_Recipe("Trifle", []), custard, 2, "batch")

    (got,) = inventory.rank_recipes([trifle], [count("Eggs", 3)])

    assert got["ingredients"][0]["shortBy"] == {"quantity": 1.0, "unit": ""}


def test_a_component_whose_scale_is_a_guess_proves_nothing():
    """"3 cups stock" — the stock recipe's yield is not recorded, so the
    expansion reads the row as one batch and says that is a guess. One batch
    needs 100 g of butter; three cups might need far more."""
    stock = _Recipe("Stock", ["100 g butter"])
    soup = _component(_Recipe("Soup", ["50 g butter"]), stock, 3, "cups")

    (got,) = inventory.rank_recipes([soup], [grams("Butter", 500)])

    # The soup's own line is unaffected; the one from the stock is unjudged.
    assert [(i["ingredient"], i["quantity"]) for i in got["ingredients"]] == [
        ("50 g butter", "enough"), ("100 g butter", "unknown")]
    assert got["canMake"] is False


def _linked(line, quantity=0.0, unit=None, note=""):
    """100 g of butter, reached through a component row written `line`."""
    dough = _Recipe("Dough", ["100 g butter"])
    tart = _Recipe("Tart", []).add(
        line, quantity=quantity, unit=_Unit(unit) if unit else None, note=note,
        ref_recipe_id=dough.id, ref_recipe=dough)
    (got,) = inventory.rank_recipes([tart], [grams("Butter", 150)])
    return got["ingredients"][0]["quantity"], got["canMake"]


@pytest.mark.parametrize("line, quantity, unit, note", [
    ("2 batches Dough", 0, None, ""),           # only the line says two
    ("2 batches Dough", 1, "batch", ""),        # ...the column says one
    ("1 batch Dough", 2, "batch", ""),
    ("Dough x2", 0, None, ""),
    ("Dough x2", 1, "batch", ""),
    ("double Dough", 1, "batch", ""),
    ("Dough, twice", 1, "batch", ""),
    ("two batches Dough", 1, "batch", ""),
    ("half the Dough", 1, "batch", ""),
    ("1-2 batches Dough", 1, "batch", ""),
    ("1 batch Dough, or 300 g", 1, "batch", ""),
    ("1 batch Dough plus 1 batch", 1, "batch", ""),
    ("1.000 batches Dough", 1, "batch", ""),
    ("Dough", 1, "batch", "make double"),
    ("1 batch Dough", 1, "batch", "make double"),
    ("Dough", 0, None, "two"),
    ("3 cups Dough", 0, None, ""),
    ("1 cup Dough", 1, None, ""),
    ("3 cups Dough", 1, "batch", ""),
    ("Dough", 3, "cup", ""),
])
def test_a_component_whose_amount_is_disputed_proves_nothing(
        line, quantity, unit, note):
    """One batch would be covered. The row says, in its line, its note or its
    unit, that it may not be one batch that is wanted."""
    assert _linked(line, quantity, unit, note) == ("unknown", False)


@pytest.mark.parametrize("line, quantity, unit, note, state", [
    ("Dough", 0, None, "", "enough"),
    ("1 batch Dough", 1, "batch", "", "enough"),
    ("1 batch Dough", 0, None, "", "enough"),
    ("1 Dough", 1, None, "", "enough"),
    ("1 batch of dough, chilled", 1, "batch", "chilled", "enough"),
    ("1 batch Dough", 1, "batch", "chilled", "enough"),
    ("1 1/2 batches Dough", 1.5, "batch", "", "enough"),
    ("2 batches Dough", 2, "batch", "", "short"),
    ("2x Dough", 2, None, "", "short"),
    ("Dough", 2, "batch", "", "short"),
])
def test_a_component_whose_amount_is_agreed_is_compared(
        line, quantity, unit, note, state):
    assert _linked(line, quantity, unit, note) == (state, state == "enough")


def test_a_component_named_with_a_number_is_not_that_many_of_it():
    sauce = _Recipe("3 cheese sauce", ["100 g butter"])
    pasta = _component(_Recipe("Pasta", []), sauce, 1, "batch")

    (got,) = inventory.rank_recipes([pasta], [grams("Butter", 100)])

    assert got["canMake"] is True


def test_a_guess_nested_inside_a_component_is_still_a_guess():
    """The disputed row is not on the recipe itself but one recipe down: a
    whole batch of A, which wants three cups of B."""
    b = _Recipe("B", ["100 g butter"])
    a = _component(_Recipe("A", []), b, 3, "cups")
    dinner = _component(_Recipe("Dinner", ["1 egg"]), a, 1, "batch")

    (got,) = inventory.rank_recipes(
        [dinner], [grams("Butter", 9000), count("Eggs", 1)])

    assert [i["quantity"] for i in got["ingredients"]] == ["enough", "unknown"]
    assert got["canMake"] is False


@pytest.mark.parametrize("beside", [[], ["1 egg"]])
def test_a_component_with_nothing_in_it_does_not_vanish(beside):
    """A sauce nobody has written down yet used to disappear from the answer,
    and a recipe of nothing else with it."""
    sauce = _Recipe("Sauce", [])
    dinner = _component(_Recipe("Dinner", beside), sauce, 1, "batch")
    stock = [count("Eggs", 1)]

    (got,) = inventory.rank_recipes([dinner], stock)

    assert got["ingredients"][-1] == {
        "ingredient": "1 batch Sauce", "onHand": False, "matchedOn": None,
        "quantity": "unknown", "basis": None, "shortBy": None,
        "reason": "linked_recipe_empty",
        "reasonText": "This links to a recipe that has no ingredients yet."}
    assert (got["canMake"], got["unknownCount"], got["shortCount"],
            got["missing"]) == (False, 1, 0, ["1 batch Sauce"])
    assert (got["totalCount"], got["haveCount"]) == (
        len(beside) + 1, len(beside))
    # A jar of it on the shelf is on hand, and still not a verdict.
    dinner.ingredients[-1].display = "Sauce"
    (got,) = inventory.rank_recipes([dinner], stock + [count("Sauce", 5)])
    assert (got["ingredients"][-1]["onHand"], got["ingredients"][-1]["quantity"],
            got["canMake"]) == (True, "unknown", False)


def test_a_component_with_nothing_in_it_two_levels_down_does_not_vanish():
    a = _component(_Recipe("A", ["1 egg"]), _Recipe("B", []), 1, "batch")
    dinner = _component(_Recipe("Dinner", []), a, 1, "batch")

    (got,) = inventory.rank_recipes([dinner], [count("Eggs", 1)])

    assert (got["canMake"], got["unknownCount"]) == (False, 1)


@pytest.mark.parametrize("shelf, states", [
    (300, ["enough", "enough", "enough"]),
    (250, ["enough", "enough", "short"]),
    (150, ["enough", "short", "short"]),
])
def test_three_lines_draw_on_one_lot(shelf, states):
    recipe = _Recipe("Bread", ["100 g flour", "100 g flour, sifted",
                               "100 g flour, for dusting"])

    (got,) = inventory.rank_recipes([recipe], [grams("Flour", shelf)])

    assert [i["quantity"] for i in got["ingredients"]] == states
    assert got["shortCount"] == states.count("short")


def test_a_lot_counted_for_less_than_it_is_never_makes_a_later_line_short():
    """Two tablespoons of curry powder are taken as 44 g, which is more than
    they weigh. What is left of a 50 g jar is then unknown, not 6 g."""
    recipe = _Recipe("Curry", ["2 tbsp curry powder", "10 g curry powder"])

    (got,) = inventory.rank_recipes([recipe], [grams("Curry powder", 50)])
    (full,) = inventory.rank_recipes([recipe], [grams("Curry powder", 60)])

    assert [i["quantity"] for i in got["ingredients"]] == ["enough", "unknown"]
    assert full["canMake"] is True


def test_a_packed_cup_is_weighed_packed_and_only_by_weight(monkeypatch):
    """The shipped dataset: brown sugar is 220 g a cup packed and 145 g not."""
    monkeypatch.undo()
    food_reference.reset_cache()

    def judged(written, *stock):
        (got,) = inventory.rank_recipes([_Recipe("R", [written])], list(stock))
        return got["ingredients"][0]["quantity"]

    for written in ("1 cup packed brown sugar", "1 packed cup brown sugar",
                    "1 cup firmly packed brown sugar"):
        assert judged(written, grams("Brown sugar", 220)) != "short"
    assert judged("1 cup packed brown sugar", grams("Brown sugar", 220)) == "enough"
    assert judged("1 cup firmly packed brown sugar",
                  grams("Brown sugar", 220)) == "enough"
    assert judged("1 cup packed brown sugar", grams("Brown sugar", 219)) == "unknown"
    # Not said to be packed, it could be either; and a cup is not a packed one.
    assert judged("1 cup brown sugar", grams("Brown sugar", 900)) == "unknown"
    assert judged("1 cup packed brown sugar", ml("Brown sugar", 900)) == "unknown"
    assert judged("1 cup packed brown sugar",
                  lot("Brown sugar", 9, "cup")) == "unknown"


def test_the_aliases_of_a_plainer_food_row_do_not_name_the_variety():
    """A row filed under Onions, which the household also calls shallots, still
    asks for spring onions when its line says so."""
    def judged(written):
        recipe = _Recipe("R", []).add(written, food=SimpleNamespace(
            name="Onions", aliases="shallots"))
        (got,) = inventory.rank_recipes([recipe], [grams("Shallots", 900)])
        return got["ingredients"][0]["quantity"]

    assert judged("200 g onions") == "enough"
    assert judged("200 g spring onions") == "unknown"


def test_only_a_packed_row_weighs_a_packed_cup(monkeypatch):
    """Endive is published by the cup, chopped. That is not a packed cup."""
    monkeypatch.undo()
    food_reference.reset_cache()
    ds = food_reference._dataset(None)
    assert [p.qualifier for p in ds.food_record("usda:168412")
            .qualified_portions("cup")] == ["chopped"]
    assert food_reference.packed_grams_for_key("cup", "usda:168412") is None


def test_a_lot_keyed_to_the_lines_food_may_be_called_anything():
    """Vegan butter is not known to be butter by its name. By its key it is —
    also for a line foodcore cannot name until the "cold" is off it."""
    for written in ("100 g butter", "100 g cold butter, cubed"):
        for key, state in ((None, "unknown"), (BUTTER_SALTED, "enough"),
                           (HONEY, "unknown")):
            (got,) = inventory.rank_recipes(
                [_Recipe("R", [written])], [grams("Lurpak butter", 250, key=key)])
            assert got["ingredients"][0]["quantity"] == state, (written, key)


def test_an_amount_scaled_past_what_a_float_holds_is_unknown_not_infinite():
    huge = _Recipe("Huge", []).add("1 g butter", quantity=1e308)
    feast = _component(_Recipe("Feast", []), huge, 10, "batch")

    (got,) = inventory.rank_recipes([feast], [grams("Butter", 500)])

    assert got["ingredients"][0] == {
        "ingredient": "1 g butter", "onHand": True, "matchedOn": "name",
        "quantity": "unknown", "basis": None, "shortBy": None,
        "reason": "amount_unclear",
        "reasonText": "myMeal can't tell how much this line asks for."}


# ================================================ several lots, one supply

def test_two_cartons_of_milk_add_up():
    stock = [ml("Milk", 1000), lot("Milk", 2, "cup", base=(473.176473, "ml"))]

    assert line("6 cups milk", stock)["quantity"] == "enough"      # 1419.5 ml
    short = line("7 cups milk", stock)                             # 1656.1 ml
    assert short["quantity"] == "short"
    assert short["shortBy"]["quantity"] == pytest.approx(
        7 - 1473.176473 / units.base_amount(1.0, "cup")[1], abs=1e-3)


def test_lots_in_different_dimensions_add_up_through_the_food():
    """300 g of honey is 0.885 cup; 100 ml is 0.423 cup. Together, a cup."""
    stock = [grams("Clear Blossom", 300, key=HONEY),
             ml("Clear Blossom", 100, key=HONEY)]

    assert line("1 cup honey", stock)["quantity"] == "enough"
    assert line("1 cup honey", stock[:1])["quantity"] == "short"


def test_one_uncomparable_lot_turns_a_shortfall_into_unknown():
    """200 g that can be counted and a jar of 'some'. It may well be enough;
    saying `short` would be as much a guess as saying `enough`."""
    stock = [grams("Flour", 200), lot("Flour", None, "g")]

    assert line("500 g flour", stock)["quantity"] == "unknown"


def test_an_uncomparable_lot_does_not_withhold_enough_already_proven():
    stock = [grams("Flour", 600), lot("Flour", None, "g")]

    assert line("500 g flour", stock)["quantity"] == "enough"


def test_one_supply_is_not_spent_twice_by_two_lines_of_a_recipe():
    """200 g for the dough and 100 g for dusting, out of a 250 g bag. Judged
    one line at a time each has enough; together they do not."""
    recipe = _Recipe("Bread", ["200 g flour", "100 g flour"])

    got = inventory.rank_recipes([recipe], [grams("Flour", 250)])[0]

    assert [i["quantity"] for i in got["ingredients"]] == ["enough", "short"]
    assert got["ingredients"][1]["shortBy"] == {"quantity": 50.0, "unit": "g"}
    assert got["canMake"] is False


def test_a_line_that_is_short_still_takes_what_there_was():
    """100 g of butter, a line wanting 200 g and a line wanting 50 g. The
    first is short and has used all there is; nothing is left for the second
    to be "enough" out of."""
    recipe = _Recipe("Pastry", ["200 g butter", "50 g butter"])

    got = inventory.rank_recipes([recipe], [grams("Butter", 100)])[0]

    assert [(i["quantity"], i["shortBy"]) for i in got["ingredients"]] == [
        ("short", {"quantity": 100.0, "unit": "g"}),
        ("short", {"quantity": 50.0, "unit": "g"})]


def test_two_lines_in_different_units_draw_on_the_same_lot():
    """The ledger is a fraction of the lot, so cups and grams share it."""
    recipe = _Recipe("Cake", ["1 cup honey", "200 g honey"])     # 339 g + 200 g

    got = inventory.rank_recipes(
        [recipe], [grams("Clear Blossom", 500, key=HONEY)])[0]

    assert [i["quantity"] for i in got["ingredients"]] == ["enough", "short"]
    assert got["ingredients"][1]["shortBy"] == {"quantity": 39.0, "unit": "g"}


def test_each_recipe_is_judged_against_the_whole_pantry():
    """The ledger is per recipe: 'what can I cook' means any one of them."""
    recipes = [_Recipe("A", ["200 g flour"]), _Recipe("B", ["200 g flour"])]

    got = inventory.rank_recipes(recipes, [grams("Flour", 250)])

    assert [r["canMake"] for r in got] == [True, True]


# =========================================== the two unit tables disagree

def test_the_same_unit_is_compared_without_converting_either_side():
    """Edibl says a tablespoon is 14.78676 ml and myMeal 14.7868. Normalising
    both sides would make 2 tbsp on hand fall short of a recipe's 2 tbsp."""
    stock = [lot("Honey", 2, "tbsp", base=(29.5735295625, "ml"))]

    assert line("2 tbsp honey", stock)["quantity"] == "enough"


def test_table_rounding_is_not_reported_as_a_shortfall():
    """4 cups by Edibl's table is 946.352946 ml; a quart by myMeal's is 946.353.
    That is the two tables disagreeing in the seventh figure, not a shortage."""
    stock = [lot("Milk", 4, "cups", base=(946.352946, "ml"))]

    assert line("1 quart milk", stock)["quantity"] == "enough"


def test_a_real_shortfall_just_past_the_tolerance_is_still_short():
    got = line("1000 g flour", [grams("Flour", 999)])

    assert got["quantity"] == "short"
    assert got["shortBy"] == {"quantity": 1.0, "unit": "g"}


# ============================================== malformed upstream values

@pytest.mark.parametrize("item", [
    {"name": "Flour", "quantity": "lots", "unit": "g"},
    {"name": "Flour", "quantity": True, "unit": "g"},
    {"name": "Flour", "quantity": float("nan"), "unit": "g"},
    {"name": "Flour", "quantity": -5, "unit": "g"},
    {"name": "Flour", "quantity": 900, "unit": None},
    {"name": "Flour", "quantity": 900, "unit": "kg",
     "baseQuantity": {"value": float("inf"), "unit": "g"}},
    {"name": "Flour", "quantity": 900, "unit": "kg",
     "baseQuantity": {"value": 900000, "unit": "stone"}},
    {"name": "Flour", "quantity": 900, "unit": "kg", "baseQuantity": "900000 g"},
    {"name": "Flour", "quantity": 900, "unit": "kg",
     "baseQuantity": {"value": "900000", "unit": "g"}},
    {"name": "Flour", "quantity": 10 ** 400, "unit": "g"},
    {"name": "Flour", "quantity": 900, "unit": "kg",
     "baseQuantity": {"value": 10 ** 400, "unit": "g"}},
    {"name": "Flour", "quantity": 900, "unit": "kg",
     "baseQuantity": {"value": 900000, "unit": ["g"]}},
    {"name": "Flour", "quantity": 900, "unit": "kg", "foodIdentity": "usda:1"},
    {"name": "Flour", "quantity": 900, "unit": "kg",
     "foodIdentity": {"foodKey": 7, "datasetVersion": None}},
])
def test_an_amount_that_is_not_a_usable_number_is_unknown_never_enough(item):
    got = line("500 g flour", [item])

    assert (got["onHand"], got["quantity"]) == (True, "unknown")


# ===================================================== the recipe verdict

def test_can_make_needs_every_ingredient_proven_enough():
    stock = [grams("Flour", 1000), count("Eggs", 6), ml("Milk", 1000)]
    recipe = _Recipe("Pancakes", ["250 g flour", "2 eggs", "300 ml milk"])

    got = inventory.rank_recipes([recipe], stock)[0]

    assert got["canMake"] is True
    assert (got["shortCount"], got["unknownCount"]) == (0, 0)


def test_one_unknown_withholds_can_make():
    """THE rule. Everything is on hand and nothing is known to be short — and
    that is still not 'you can make this'."""
    stock = [grams("Flour", 1000), lot("Eggs", None, "count")]
    recipe = _Recipe("Pancakes", ["250 g flour", "2 eggs"])

    got = inventory.rank_recipes([recipe], stock)[0]

    assert got["coverage"] == 1.0            # presence: everything is there
    assert got["unknownCount"] == 1
    assert got["canMake"] is False


def test_presence_fields_keep_their_meaning():
    """`coverage`, `haveCount`, `missingCount` and `missing` are what existing
    consumers read. They still count PRESENCE: flour is 'had' at 10 g."""
    recipe = _Recipe("Bread", ["500 g flour", "10 g yeast", "1 handful salt"])

    got = inventory.rank_recipes([recipe], [grams("Flour", 10), grams("Salt", 5)])[0]

    assert (got["haveCount"], got["totalCount"], got["missingCount"]) == (2, 3, 1)
    assert got["coverage"] == 0.667
    assert got["missing"] == ["10 g yeast"]
    # ...and the truth about the flour travels beside them.
    assert (got["shortCount"], got["unknownCount"], got["canMake"]) == (2, 1, False)


# ================================================================ ranking

def _names(ranked):
    return [r["name"] for r in ranked]


def test_ranking_prefers_can_make_then_fewest_then_smallest_shortfalls():
    stock = [grams("Flour", 300), count("Eggs", 2), ml("Milk", 1000)]
    recipes = [
        # two things to buy
        _Recipe("Two short", ["300 g flour", "6 eggs", "100 g sugar"]),
        # one thing short, by a lot (need 6 eggs, have 2)
        _Recipe("Short by most", ["300 g flour", "6 eggs"]),
        # one thing short, by a little (need 3 eggs, have 2)
        _Recipe("Short by little", ["300 g flour", "3 eggs"]),
        # nothing short, one amount unverifiable
        _Recipe("Unverified", ["300 g flour", "1 handful salt"]),
        # makeable outright
        _Recipe("Makeable", ["300 g flour", "2 eggs", "250 ml milk"]),
    ]

    ranked = inventory.rank_recipes(recipes, stock + [grams("Salt", 100)])

    assert _names(ranked) == ["Makeable", "Unverified", "Short by little",
                              "Short by most", "Two short"]
    assert [r["canMake"] for r in ranked] == [True, False, False, False, False]


def test_a_recipe_that_might_be_makeable_never_outranks_one_that_is():
    """Presence coverage is identical (1.0). Before, these tied."""
    stock = [grams("Flour", 1000), lot("Eggs", None, "count")]
    recipes = [_Recipe("Aaa maybe", ["250 g flour", "2 eggs"]),
               _Recipe("Zzz surely", ["250 g flour"])]

    assert _names(inventory.rank_recipes(recipes, stock)) == ["Zzz surely",
                                                              "Aaa maybe"]


def test_having_most_of_a_recipe_outranks_having_none_of_it():
    """Each is one ingredient away. Only an ingredient that is on hand can be
    `unknown`, so ranking on the unknown count before presence put the recipe
    with NOTHING on hand first — and the voice assistant reads out the first."""
    pantry = ["flour", "eggs", "milk", "butter", "sugar", "salt", "honey",
              "oats", "rice"]
    stock = [lot(name.capitalize(), None, "g") for name in pantry]
    recipes = [_Recipe("Zero of one", ["1 pinch saffron"]),
               _Recipe("One of two", ["100 g flour", "1 pinch saffron"]),
               _Recipe("Nine of ten", [f"100 g {name}" for name in pantry]
                       + ["1 pinch saffron"])]

    ranked = inventory.rank_recipes(recipes, stock)

    assert [(r["name"], r["haveCount"], r["totalCount"]) for r in ranked] == [
        ("Nine of ten", 9, 10), ("One of two", 1, 2), ("Zero of one", 0, 1)]


def test_an_unverified_amount_ranks_above_a_proven_shortfall():
    """A decision, written down: a recipe whose amounts could not be compared
    MIGHT be makeable; one that is a gram short is known not to be. Neither is
    `canMake`, and neither outranks a recipe that is."""
    stock = [grams("Flour", 499), lot("Oats", None, "g"), grams("Sugar", 100)]
    recipes = [_Recipe("Hair short", ["500 g flour"]),
               _Recipe("Unverified", ["500 g oats"]),
               _Recipe("Makeable", ["100 g sugar"])]

    ranked = inventory.rank_recipes(recipes, stock)

    assert [(r["name"], r["canMake"]) for r in ranked] == [
        ("Makeable", True), ("Unverified", False), ("Hair short", False)]


# One test per term of the order, each arranged so the NEXT term (and the
# name) would have decided the other way.

_BAKING = [grams("Flour", 1000), grams("Sugar", 500), grams("Butter", 250),
           count("Eggs", 6), ml("Milk", 1000), grams("Salt", 500),
           grams("Baking powder", 100), grams("Cocoa", 100),
           grams("Vanilla", 50), lot("Oats", None, "g")]
_TEN_ENOUGH = ["300 g flour", "200 g sugar", "100 g butter", "3 eggs",
               "200 ml milk", "5 g salt", "10 g baking powder", "30 g cocoa",
               "5 g vanilla"]


def test_ten_of_twelve_outranks_none_of_one():
    """"Toast" is one line from done and has nothing for it on hand; the cake
    is two lines from done with ten of twelve weighed out. Counting what is
    missing first put Toast on top."""
    recipes = [_Recipe("A toast", ["2 slices sourdough"]),
               _Recipe("Cake", _TEN_ENOUGH + ["100 g oats", "100 g walnuts",
                                              "50 g raisins"])]

    ranked = inventory.rank_recipes(recipes, _BAKING)

    assert [(r["name"], r["haveCount"], r["totalCount"], r["shortCount"])
            for r in ranked] == [("Cake", 10, 12, 2), ("A toast", 0, 1, 1)]


def test_term_1_what_can_be_made_comes_first():
    recipes = [_Recipe("A all there, one short", ["300 g flour", "9 eggs"]),
               _Recipe("B all there, one unchecked", ["300 g flour",
                                                      "100 g oats"]),
               _Recipe("Z makeable", ["300 g flour", "3 eggs"])]

    ranked = inventory.rank_recipes(recipes, _BAKING)

    assert [(r["name"], r["canMake"], r["coverage"]) for r in ranked] == [
        ("Z makeable", True, 1.0), ("B all there, one unchecked", False, 1.0),
        ("A all there, one short", False, 1.0)]


def test_term_2_then_the_most_of_the_recipe_on_hand():
    """More on hand wins though it has MORE lines short (2 against 1)."""
    recipes = [_Recipe("A one of two", ["300 g flour", "1 lobster"]),
               _Recipe("Z three of four", ["300 g flour", "9 eggs",
                                           "200 g sugar", "1 lobster"])]

    ranked = inventory.rank_recipes(recipes, _BAKING)

    assert [(r["name"], r["coverage"], r["shortCount"]) for r in ranked] == [
        ("Z three of four", 0.75, 2), ("A one of two", 0.5, 1)]


def test_term_3_then_the_fewest_lines_short():
    """Equally on hand. Fewer short wins though it has more unchecked (2
    against 0) and, below, though its one shortfall is the larger."""
    unchecked = [_Recipe("A one short", ["9 eggs", "300 g flour"]),
                 _Recipe("Z none short, two unchecked", ["100 g oats",
                                                         "1 handful salt"])]
    ranked = inventory.rank_recipes(unchecked, _BAKING)
    assert [(r["name"], r["shortCount"], r["unknownCount"]) for r in ranked] == [
        ("Z none short, two unchecked", 0, 2), ("A one short", 1, 0)]

    sized = [_Recipe("A two short by a hair", ["251 g butter", "7 eggs"]),
             _Recipe("Z one short by most", ["60 eggs", "300 g flour"])]
    ranked = inventory.rank_recipes(sized, _BAKING)
    assert [(r["name"], r["shortCount"]) for r in ranked] == [
        ("Z one short by most", 1), ("A two short by a hair", 2)]


def test_term_4_then_the_fewest_unchecked_amounts():
    """Equally on hand, one line short each. The one with nothing unchecked
    wins though its shortfall is the larger."""
    recipes = [_Recipe("A short by a hair, one unchecked",
                       ["7 eggs", "100 g oats"]),
               _Recipe("Z short by most, all checked",
                       ["60 eggs", "300 g flour"])]

    ranked = inventory.rank_recipes(recipes, _BAKING)

    assert [(r["name"], r["shortCount"], r["unknownCount"]) for r in ranked] == [
        ("Z short by most, all checked", 1, 0),
        ("A short by a hair, one unchecked", 1, 1)]


def test_term_5_then_the_smallest_shortfall():
    """Everything else equal: one egg short beats fifty-four short."""
    recipes = [_Recipe("A short by most", ["60 eggs", "300 g flour"]),
               _Recipe("Z short by a hair", ["7 eggs", "300 g flour"])]

    ranked = inventory.rank_recipes(recipes, _BAKING)

    assert _names(ranked) == ["Z short by a hair", "A short by most"]


def test_a_line_not_on_hand_is_a_whole_line_short():
    """What "shortfall" adds up: each short line's missing share, and 1 for a
    line with nothing on hand. Both recipes are half on hand and two lines
    short. One lacks a lobster and most of its eggs (1 + 0.9); the other
    lacks a lobster and a truffle outright (1 + 1) — further from done, though
    nothing it has is short."""
    recipes = [_Recipe("A whole lines missing", ["300 g flour", "2 eggs",
                                                 "1 lobster", "1 truffle"]),
               _Recipe("Z short of eggs", ["60 eggs", "1 lobster"])]

    ranked = inventory.rank_recipes(recipes, _BAKING)

    assert [(r["coverage"], r["shortCount"], r["unknownCount"])
            for r in ranked] == [(0.5, 2, 0)] * 2
    assert _names(ranked) == ["Z short of eggs", "A whole lines missing"]


def test_term_6_then_name_then_id():
    recipes = [_Recipe("beta", ["7 eggs"], rid="1"),
               _Recipe("Alpha", ["7 eggs"], rid="3"),
               _Recipe("alpha", ["7 eggs"], rid="2")]

    ranked = inventory.rank_recipes(recipes, _BAKING)

    assert [r["recipeId"] for r in ranked] == ["2", "3", "1"]


def test_against_an_old_edibl_no_recipe_moves_above_one_with_more_on_hand():
    """main sorted on coverage. Against an Edibl that sends neither new field
    that is still the order, for any recipes and any stock — only ties within
    one coverage are now settled (main left those in arrival order)."""
    foods = ["flour", "sugar", "butter", "eggs", "milk", "salt", "honey",
             "oats", "rice", "lobster", "saffron"]
    amounts = ["", "2 ", "100 g ", "1 cup ", "1 pinch "]
    rng = random.Random(11)
    for _ in range(60):
        stock = _old_edibl(*[(f.capitalize(), rng.choice([None, 0, 1, 500]),
                              rng.choice(["g", "count", "bag"]))
                             for f in rng.sample(foods, rng.randint(0, 8))])
        recipes = [_Recipe(f"R{i}", [rng.choice(amounts) + f for f in
                                     rng.sample(foods, rng.randint(1, 6))])
                   for i in range(rng.randint(1, 9))]

        ranked = inventory.rank_recipes(recipes, stock)

        rest = [r["coverage"] for r in ranked if not r["canMake"]]
        assert rest == sorted(rest, reverse=True)
        assert [r["canMake"] for r in ranked] == sorted(
            (r["canMake"] for r in ranked), reverse=True)


def test_ranking_is_deterministic_whatever_order_the_inputs_arrive_in():
    stock = [grams("Flour", 1000), count("Eggs", 6), lot("Salt", None, "g")]
    recipes = [_Recipe("Bake", ["250 g flour"], rid="2"),
               _Recipe("Bake", ["250 g flour"], rid="1"),     # same name: id decides
               _Recipe("apple cake", ["250 g flour"], rid="3"),
               _Recipe("Omelette", ["3 eggs"], rid="4"),
               _Recipe("Seasoned", ["250 g flour", "5 g salt"], rid="5"),
               _Recipe("Seasoned", ["250 g flour", "5 g salt"], rid="6"),
               _Recipe("Custard", ["3 eggs", "1 vanilla pod"], rid="7"),
               _Recipe("Big omelette", ["9 eggs"], rid="8")]
    expected = ["3", "1", "2", "4", "5", "6", "8", "7"]

    rng = random.Random(7)
    for _ in range(20):
        shuffled_recipes, shuffled_stock = recipes[:], stock[:]
        rng.shuffle(shuffled_recipes)
        rng.shuffle(shuffled_stock)
        ranked = inventory.rank_recipes(shuffled_recipes, shuffled_stock)
        assert [r["recipeId"] for r in ranked] == expected


# ===================================== a NEW myMeal against an OLD Edibl

def _old_edibl(*rows):
    """Stock exactly as `get_stock()` returned it before Edibl sent either new
    field: four keys, nothing else."""
    return [{"name": n, "quantity": q, "unit": u, "expiresAt": None}
            for n, q, u in rows]


def test_against_an_old_edibl_matching_is_by_name_and_presence_as_before():
    """Byte-for-byte the presence answer the previous matcher gave for this
    input (computed by hand from its rule: an ingredient is covered when a
    stock name canonicalises to the same food)."""
    stock = _old_edibl(("lettuce", 1, "count"), ("Tomatoes", 4, "count"),
                       ("Clear Blossom", 340, "g"))
    recipes = [_Recipe("Salad", ["fresh lettuce", "2 ripe tomatoes"]),
               _Recipe("Steak", ["beef", "salt"]),
               _Recipe("Toast", ["2 tbsp honey", "2 slices bread"])]

    ranked = {r["name"]: r for r in inventory.rank_recipes(recipes, stock)}

    assert {k: (v["haveCount"], v["totalCount"], v["missingCount"],
                v["coverage"], v["missing"]) for k, v in ranked.items()} == {
        "Salad": (2, 2, 0, 1.0, []),
        "Steak": (0, 2, 2, 0.0, ["beef", "salt"]),
        "Toast": (0, 2, 2, 0.0, ["2 tbsp honey", "2 slices bread"]),
    }
    assert {i["matchedOn"] for r in ranked.values()
            for i in r["ingredients"]} <= {"name", None}


def test_a_one_or_two_letter_stock_name_is_not_matched_by_name_as_before():
    """main never indexed a name under three letters, and `haveCount` against
    an old Edibl is promised to be main's. An identity is not a name: the same
    lot, keyed, is matched whatever it is called."""
    recipe = _Recipe("Drink", ["oj", "1 cup rum", "2 tbsp honey"])

    by_name = inventory.rank_recipes(
        [recipe], _old_edibl(("OJ", 1, "l"), ("Rum", 1, "l")))[0]
    assert by_name["missing"] == ["oj", "2 tbsp honey"]

    keyed = inventory.rank_recipes([recipe], [grams("CB", 500, key=HONEY)])[0]
    assert keyed["missing"] == ["oj", "1 cup rum"]


def test_against_an_old_edibl_a_recipe_asking_for_no_amounts_is_makeable():
    """Nothing about "do I have lettuce" needed the new fields. With the same
    old stock, a recipe that states an amount is not makeable — old Edibl
    gives nothing to compare 200 g with a count of 1."""
    stock = _old_edibl(("lettuce", 1, "count"), ("Tomatoes", 4, "count"))
    recipes = [_Recipe("Salad", ["fresh lettuce", "ripe tomatoes"]),
               _Recipe("Weighed salad", ["200 g lettuce", "ripe tomatoes"])]

    ranked = {r["name"]: r for r in inventory.rank_recipes(recipes, stock)}

    assert (ranked["Salad"]["canMake"], ranked["Salad"]["unknownCount"]) == (
        True, 0)
    assert (ranked["Weighed salad"]["canMake"],
            ranked["Weighed salad"]["unknownCount"]) == (False, 1)


def test_against_an_old_edibl_the_order_is_the_one_it_always_was():
    """Coverage first, as on main. Every amount is `unknown` against an old
    Edibl, so nothing here can be made outright and nothing else decides."""
    stock = _old_edibl(("Flour", 1, "kg"), ("Eggs", 6, "count"),
                       ("Milk", 1, "l"), ("Butter", 250, "g"))
    recipes = [_Recipe("None of it", ["1 pinch saffron"]),
               _Recipe("Half of it", ["100 g flour", "1 pinch saffron"]),
               _Recipe("Most of it", ["100 g flour", "2 eggs", "100 ml milk",
                                      "1 cup butter", "1 pinch saffron",
                                      "1 vanilla pod"]),
               _Recipe("All of it", ["100 g flour", "1 cup butter"])]

    ranked = inventory.rank_recipes(recipes, stock)

    assert [(r["name"], r["missingCount"], r["coverage"]) for r in ranked] == [
        ("All of it", 0, 1.0), ("Most of it", 2, 0.667), ("Half of it", 1, 0.5),
        ("None of it", 1, 0.0)]


def test_against_an_old_edibl_no_amount_is_ever_called_enough_by_conversion():
    """An old Edibl sends no `baseQuantity`, and myMeal does not convert an
    Edibl amount itself. So 2 kg against 500 g is unknown — honestly less than
    a new Edibl can say, and never a guess."""
    old = _old_edibl(("Flour", 2, "kg"), ("Eggs", 6, "count"), ("Milk", 1, "l"))
    recipe = _Recipe("Pancakes", ["500 g flour", "2 eggs", "300 ml milk"])

    got = inventory.rank_recipes([recipe], old)[0]

    assert [i["quantity"] for i in got["ingredients"]] == ["unknown"] * 3
    assert (got["coverage"], got["canMake"]) == (1.0, False)


def test_against_an_old_edibl_the_very_same_unit_still_compares():
    old = _old_edibl(("Flour", 200, "g"))

    assert line("500 g flour", old)["shortBy"] == {"quantity": 300.0, "unit": "g"}
    assert line("150 g flour", old)["quantity"] == "enough"


def test_against_an_old_edibl_foodcore_is_never_asked_to_name_anything(monkeypatch):
    """No identities to compare with and no conversion to make, so the dataset
    scan (≈10 ms per distinct food, cold) is not paid at all."""
    monkeypatch.setattr(food_reference, "food_identity",
                        lambda *a, **k: pytest.fail("foodcore was consulted"))
    old = _old_edibl(("Flour", 200, "g"), ("Honey", 340, "g"))

    inventory.rank_recipes([_Recipe("R", ["500 g flour", "2 tbsp honey"])], old)


def test_no_number_in_the_result_is_ever_not_finite():
    """Whatever arrives, what leaves is JSON a browser can parse."""
    stock = [grams("Flour", 0), lot("Honey", 0, "g", base=(0, "g"), key=HONEY),
             lot("Sugar", 10 ** 400, "g"), grams("Butter", 1e308)]
    recipe = _Recipe("R", ["500 g flour", "1 cup honey", "0 g salt",
                           "5 g sugar"]).add("1 g butter", quantity=1e308)

    got = inventory.rank_recipes([recipe, recipe], stock)

    json.dumps(got, allow_nan=False)        # raises on NaN / Infinity


# -------------------------------------------------- the dataset that ships

@pytest.fixture()
def shipped(monkeypatch):
    monkeypatch.setattr(food_reference, "dataset_path",
                        lambda settings=None: food_reference.shipped_dataset_path())
    food_reference.reset_cache()


@pytest.mark.parametrize("text, lot, quantity", [
    ("1 tsp cumin seeds", "Cumin seeds", "enough"),
    ("1 tsp cumin seeds", "Ground cumin", "unknown"),
    ("1 tsp cumin seeds", "Cumin", "unknown"),
    ("1 tsp ground cumin", "Ground cumin", "enough"),
    ("1 tsp ground cumin", "Whole cumin seeds", "unknown"),
    ("1 tsp cumin", "Ground cumin", "enough"),
    ("1 tsp cumin", "Cumin seeds", "unknown"),
    ("1 tsp cumin seeds", "Whole cumin", "enough"),
    ("1 tsp cumin seeds", "Cumin, whole", "enough"),
    ("1 tsp whole cumin", "Cumin seeds", "enough"),
    ("1 tsp whole cumin", "Ground cumin", "unknown"),
    ("1 tsp ground cumin", "Cumin, whole", "unknown"),
    ("1 tsp cumin", "Whole cumin", "unknown"),
])
def test_ground_cumin_is_not_cumin_seeds_although_usda_has_one_food(
        shipped, text, lot, quantity):
    key, version = food_reference.food_identity(lot)
    jar = grams(lot, 100, key=key)
    jar["foodIdentity"]["datasetVersion"] = version

    got = line(text, [jar])

    assert (got["matchedOn"], got["quantity"]) == ("identity", quantity)
    if quantity == "unknown":
        assert got["reason"] == "different_form"


def test_a_british_word_foodcore_translates_is_not_refused_for_its_state(shipped):
    """"Tinned haricot beans" is read as canned navy beans. "Canned" is what
    the line said, in another word, and foodcore's `convention` says so."""
    assert food_reference.grams_per("cup", "tinned haricot beans") == 262.0


def test_sugar_is_granulated_sugar(shipped):
    """foodcore is sure of it and says what it assumed; a rule against rows
    that say "granulated" when the line did not must not undo that."""
    assert food_reference.grams_per("tbsp", "caster sugar") == pytest.approx(12.6, abs=.01)


def _shipped_line(text, lot, keyed):
    """`text` against 1 kg of `lot`, keyed as Edibl would key it."""
    jar = grams(lot, 1000)
    if keyed:
        # A person can key a jar whose name foodcore does not know.
        key, version = food_reference.food_identity(lot) \
            or food_reference.food_identity("ground ginger")
        jar["foodIdentity"] = {"foodKey": key, "datasetVersion": version}
    return line(text, [jar])


@pytest.mark.parametrize("keyed", [True, False])
@pytest.mark.parametrize("text, lot", [
    ("1 tsp ground mustard", "Yellow mustard"),
    ("1 tsp ground mustard", "Prepared mustard"),
    ("1 tsp ground mustard", "Mustard"),
    ("1 tsp yellow mustard", "Ground mustard"),
    ("1 tsp prepared mustard", "Ground mustard"),
    ("1 tsp mustard", "Ground mustard"),
    ("1 tsp ground fennel", "Fennel bulb"),
    ("1 tsp ground fennel", "Fennel"),
    ("100 g fennel", "Ground fennel"),
    ("100 g fennel bulb", "Ground fennel"),
    ("1 tsp ground celery", "Celery"), ("20 g celery", "Ground celery"),
    ("1 tsp ground garlic", "Garlic"), ("20 g garlic", "Ground garlic"),
    ("1 tsp ground onion", "Onion"), ("20 g onion", "Ground onion"),
    ("1 tsp ground thyme", "Thyme"), ("1 tsp thyme", "Ground thyme"),
    ("1 tsp ground rosemary", "Rosemary"),
    ("1 tsp rosemary", "Ground rosemary"),
    ("20 g ginger", "Ground ginger"),
    ("20 g ginger", "Ginger powder"),
    ("1 tsp ground allspice", "Whole allspice"),
    ("1 tsp whole allspice", "Ground allspice"),
])
def test_a_ground_spice_is_not_the_plant_nor_the_prepared_one(
        shipped, text, lot, keyed):
    assert _shipped_line(text, lot, keyed)["quantity"] != "enough"


@pytest.mark.parametrize("keyed", [True, False])
@pytest.mark.parametrize("text, lot", [
    ("1 tsp ground mustard", "Ground mustard"),
    ("1 tsp mustard", "Mustard"),
    ("100 g fennel", "Fennel"),
    ("1 tsp ground thyme", "Ground thyme"),
    ("1 tsp ground cumin", "Cumin"), ("1 tsp cumin", "Ground cumin"),
    ("1 tsp ground allspice", "Allspice"),
    ("1 tsp turmeric", "Ground turmeric"),
    ("1 tsp baking powder", "Baking powder"),
    ("1 tsp ground black pepper", "Black pepper"),
    ("1 tsp black pepper", "Ground black pepper"),
])
def test_a_spice_sold_ground_is_the_same_with_and_without_the_word(
        shipped, text, lot, keyed):
    assert _shipped_line(text, lot, keyed)["quantity"] == "enough"


def test_a_jar_keyed_to_a_ground_food_is_ground_whatever_it_is_called(shipped):
    key, version = food_reference.food_identity("ground ginger")
    jar = grams("Zenzero", 100, key=key)
    jar["foodIdentity"]["datasetVersion"] = version

    got = line("1 tsp ground ginger", [jar])

    assert (got["matchedOn"], got["quantity"]) == ("identity", "enough")
