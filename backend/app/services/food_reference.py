"""The foodcore seam: the ONLY module in myMeal that imports foodcore.

``units.to_grams`` used to answer "how much does a cup of this weigh?" from
``_DENSITY_G_PER_ML`` — 41 hand-written densities. foodcore ships a USDA-backed
reference dataset covering thousands of foods, where every answer carries its
provenance and an answer it cannot justify comes back as ``Unresolved`` rather
than a plausible number.

Everything in myMeal keeps calling ``units.to_grams``. This module is the one
place that knows foodcore exists, so the library can be swapped, upgraded or
removed without touching a caller. Only foodcore's **documented public API**
(``load_dataset``, ``Dataset.search_foods``/``resolve_food``/``portion_grams``/
``food_record``/``food_by_source_id``/``nutrient_per_100g``/``provenance_for``,
``foodcore.convert.convert``, ``foodcore.rules.household_v1``,
``foodcore.nutrition``'s record types and ``compute_recipe``,
``Resolved``/``Unresolved``, ``rule_version``) is used here; its internals are
explicitly not a contract.

Accepting an `inferred` conversion — decided, not assumed
---------------------------------------------------------
``foodcore.rules.household_v1`` answers "what does a cook mean by 'flour'?"
with a curated FDC id, and stamps every hit ``method="inferred"``, confidence
capped at 0.6, rule version recorded. Edibl refuses `inferred` conversions.
**myMeal accepts them, deliberately, and the two apps differ here because
their fallbacks differ.** ``to_grams`` returns ``float | None``, so no
confidence can travel with the number; a refusal therefore does not mean "the
user is asked", it means ``units._DENSITY_G_PER_ML`` answers instead — 41
hand-written densities with no citation, no version and no provenance at all.
The real choice is not *inferred vs nothing*, it is *a cited, versioned,
convention-labelled USDA measurement vs folklore*, and the bake-off measured
the folklore losing: 81 g for a cup of oats against the table's 97 g, 185 g
for raw rice against 201 g. Where Edibl refuses it hands the question back to
a human; where myMeal refuses it quietly prints a worse number.

Two consequences worth stating, because they are the price:
* the identification can be wrong in a way the dataset cannot see — the
  vocabulary says unqualified "cream" is heavy cream, which is a cultural
  claim about English, not a measurement;
* nothing downstream can tell an `inferred` gram weight from a `measured`
  one. If a future surface wants to show provenance per line, this seam has to
  grow a richer return type — and that, not a bigger density table, is the fix.

Two questions, one seam
-----------------------
``grams_per`` answers "what does one cup of this weigh?" (Stage 1).
``recipe_nutrition`` answers "what is this recipe's per-serving nutrition?"
(Stage 2).

**They no longer agree about who decides the food, and that is a known debt
rather than a design.** ``grams_per`` asks foodcore first
(``_reference_food``); ``recipe_nutrition`` still uses ``_nutrition_food``,
this module's own scorer. So one line can be WEIGHED as the household
vocabulary's food and have its calories computed from a different row. Today
that cannot produce a wrong panel — on every line where the two identities
differ, the nutrition path refuses outright and the recipe falls back to an AI
estimate that is labelled a guess — but nothing asserts that, and the next
vocabulary word the scorer also resolves closes the gap silently.

It was left this way on purpose: the bake-off measured *weights*, and a
convention about which rice someone meant is a weaker claim when it decides
calories than when it decides grams. Extending it needs its own corpus scored
against published nutrition, not an argument by analogy from this one.

Below that difference they still share the identity machinery — the scoring
tiers, the plural forms, the unrequested-state filter — because getting the
*food* wrong produces a confidently wrong number either way, and a second copy
of that policy is exactly the drift this module exists to prevent. They differ
in the final gate: a weight answer is checked against the other candidates'
*portion weights*, a nutrition answer against their *energy*.

Three rules this module exists to enforce
-----------------------------------------
1. **No dataset means today's behaviour, exactly.** ``MYMEAL_FOODCORE_DATASET``
   defaults to blank, and with it blank nothing here runs: no file is opened,
   no lookup happens, and ``units.to_grams`` is the function it has always
   been. That is why this is safe to ship before anyone has imported data.
2. **A refusal is never a crash and never a zero.** Every path returns grams or
   ``None``; ``None`` means "no weight from the reference data", which is the
   same thing ``to_grams`` has always returned when it could not convert, and
   every caller already handles it (the weight view simply omits the estimate).
   No exception from foodcore, sqlite or a corrupt file escapes this module.
3. **Guessing WHICH food was meant is not allowed.** A wrong identity is worse
   than no answer, because it produces a confident number. Resolution is
   confidence-tiered (see ``_resolve``) and refuses when the evidence is weak
   or the candidates disagree about the weight.

Deliberately NOT used: ``foodcore.convert.parse_quantity`` (myMeal's own parser
handles ranges, alternatives, "optional", unicode fractions and prefixes, which
foodcore's does not) and ``load_dataset()`` with no path — that would fall back
to ``$FOODCORE_DATASET`` or the bundled minimal dataset, so "no dataset
configured" would silently mean something different in production than in the
tests. The host names its own file or this module stands down.
"""
from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass, replace
from functools import lru_cache

from ..logsafe import scrub

log = logging.getLogger(__name__)

# myMeal's canonical volume unit -> the measure name(s) a foodcore dataset uses.
#
# Two spellings per unit on purpose. FDC spells a measure in three different
# places and foodcore's importer normalises them to one household word; which
# word it picks ("tablespoon" vs "tbsp") is foodcore's internal choice, not
# something its README promises. Asking for both costs one extra indexed lookup
# on a miss and survives that choice changing.
#
# Mass units are absent deliberately: g/kg/oz/lb are definitional physics that
# units.py already does exactly, and routing them through a dataset could only
# make them worse. Count units ("clove", "stick") are absent too — those are
# Stage 1's non-goal and still go to the learned-conversions table.
_MEASURES: dict[str, tuple[str, ...]] = {
    "ml": ("milliliter", "ml"),
    "l": ("liter", "l"),
    "tsp": ("teaspoon", "tsp"),
    "tbsp": ("tablespoon", "tbsp"),
    "fl oz": ("fluid ounce", "fl oz"),
    "cup": ("cup",),
    "pint": ("pint",),
    "quart": ("quart",),
    "gallon": ("gallon",),
}

#: foodcore **dataset** nutrient key -> the nutrient id its **registry**
#: (``foodcore.nutrition.NUTRIENTS``, which myMeal's stored field names match)
#: reports it under, with the unit of that registry entry.
#:
#: THE TWO VOCABULARIES ARE NOT THE SAME, and this is the only place that knows
#: it. The USDA adapter writes the keys it reads from FDC's nutrient names
#: ("energy", "carbohydrate", "fat_total"); the arithmetic registry declares the
#: ids a panel is labelled with ("calories", "carbs", "fat"). Three of the eight
#: differ. Asking the dataset for "calories" returns ``Unresolved`` —
#: indistinguishable from "this food has no data" — so a silent miss here would
#: not raise, would not log, and would make the whole feature quietly answer
#: "unknown" for every recipe. ``test_nutrient_key_map`` asserts both halves of
#: every row against the live dataset and the live registry so a rename on
#: either side fails a test instead of emptying a nutrition panel.
#:
#: Units are stated because they are a claim, not a convention: energy is kcal
#: foodcore >= 0.2.0 emits the ids its own registry declares, so this app no
#: longer translates between two vocabularies — it just asks for every nutrient
#: the engine knows about.
#:
#: The table that used to live here mapped ten dataset keys onto registry ids
#: ("energy" -> "calories", "carbohydrate" -> "carbs", ...). It existed because
#: the library disagreed with itself: nutrition.py declared 26 nutrients, the
#: USDA importer wrote 11, and only 5 ids matched. A silent miss looked exactly
#: like "this food has no data", which is why the mapping had to be asserted
#: against both sides in a test.
#:
#: foodcore 0.2.0 fixed that at the source and now covers 31 nutrients, so the
#: mapping is the identity and keeping it would be a second vocabulary waiting
#: to drift. Units are no longer restated here either: the engine converts each
#: value from the unit the dataset row carries into the one its registry
#: declares, and duplicating that here is how the two get to disagree.


#: The dataset key whose values gate an ambiguous identity (see
#: ``_nutrition_food``). Energy, because every composition record in a USDA
#: import carries it and because it is the figure a cook actually reads.
_GATE_NUTRIENT = "calories"

#: Mass units, where grams are definitional physics rather than a lookup.
#: Mirrors ``units._WEIGHT_G``'s keys; named here rather than imported because
#: that name is private to ``units`` and this is a *claim about evidence*
#: ("these grams were computed, not estimated"), not a conversion table.
_MASS_UNITS = frozenset({"g", "kg", "oz", "lb"})

#: How many dataset candidates to score. A full USDA import answers "onion"
#: with dozens of rows; the question is only ever "is there one obvious
#: winner", and that is visible in the first handful.
_CANDIDATE_LIMIT = 8

#: Evidence tiers, with wide gaps so a stronger KIND of match always beats a
#: pile of weaker ones (the estate's standard resolution shape). USDA
#: descriptions are comma-delimited from the general to the specific —
#: "Flour, wheat, all-purpose, enriched" — so the head segment is the strongest
#: signal short of an exact name.
_SCORE_EXACT_NAME = 100
_SCORE_HEAD_SEGMENT = 70
_SCORE_PREFIX = 50
_SCORE_CONTAINS = 30

#: The weakest evidence that may resolve at all. A name that merely CONTAINS
#: the word never qualifies: "Onion rings, breaded, frozen" contains "onion".
_MIN_SCORE = _SCORE_HEAD_SEGMENT

#: When several equally-matched foods all publish a weight for the measure,
#: they are only interchangeable if they agree. Within 10% the choice cannot
#: change what a cook does; beyond it we are choosing a number, not reading
#: one, so the conversion is refused. This is what makes "1 cup onions" honest:
#: USDA publishes 160 g chopped and 115 g sliced, a 39% spread, and picking one
#: silently is exactly the guess the density table used to make.
_AGREEMENT = 0.10

_lock = threading.Lock()
#: path -> Dataset, or None when that path could not be opened. Negative
#: entries are cached too: a missing file must cost one stat, not one per
#: ingredient line on a recipe render. Both settings are restart-required, so a
#: newly-built dataset is picked up on the next start (or via reset_cache()).
_datasets: dict[str, object] = {}
#: The path resolved with no Flask app context (the MCP server, a CLI, a test).
#: In a request ``settings_access`` hands back the app's already-resolved
#: object for the price of a dict lookup; outside one it calls
#: ``load_settings()``, which stats and parses /data/options.json and runs every
#: validator — once per ingredient line, which is not a price a render should
#: pay for a feature that is off. Both fields are restart-required, so caching
#: the answer for the process is exactly as correct as reading it at startup.
_ambient_path: str | None = None
_warned = False


def reset_cache() -> None:
    """Drop every cached handle and decision. For tests, and for a CLI that
    rebuilds the dataset in the same process."""
    global _ambient_path, _warned
    with _lock:
        _datasets.clear()
        _ambient_path = None
        _warned = False
        _lookup_grams.cache_clear()
        _lookup_reference_food_key.cache_clear()
        _reference_grams_for_key.cache_clear()
        _name_index.cache_clear()
        _scope.cache_clear()
        _lookup_composition.cache_clear()


def _setting(cfg, name: str, default):
    # getattr, not cfg.values[...]: a caller may hand us any object that looks
    # like settings, and an absent key must degrade to the default rather than
    # raise on a render path.
    try:
        return getattr(cfg, name)
    except Exception:  # noqa: BLE001 - config lookup must never break a render
        return default


def _path_from(cfg) -> str:
    if not _setting(cfg, "FOODCORE_ENABLED", True):
        return ""
    configured = str(_setting(cfg, "FOODCORE_DATASET", "") or "").strip()
    if configured:
        return configured
    # No explicit path: use the dataset foodcore ships. This is what makes the
    # feature work out of the box rather than only for an operator who built a
    # file by hand — the state it was in when it first shipped, where a correct
    # implementation delivered nothing to anybody.
    return shipped_dataset_path(cfg)


#: Where the shipped dataset is expanded to.
#:
#: EPHEMERAL on purpose. The obvious home is DATA_DIR — the only durable path an
#: add-on has — but Home Assistant backs that up wholesale, and this file is
#: 9.9 MB of data regenerable from a 2.3 MB asset inside the image. Measured,
#: expanding takes 0.05 s. Paying that once per container start is plainly
#: better than adding 10 MB to every snapshot the user ever takes of data they
#: already have.
#:
#: DATA_DIR remains the FALLBACK, for a deployment whose temp dir is unusable
#: (read-only, noexec, tiny tmpfs). There the durability is incidental; the
#: point is simply having somewhere to write.
#: The expanded file is named after the CONTENT of the asset, not the USDA
#: release it came from.
#:
#: It used to be a fixed "…-sr-legacy-2018-04.sqlite", which is the release and
#: not the build. foodcore 0.2.0 rebuilt that same release with different
#: nutrient ids, so the stale expansion from 0.1.0 was still sitting in the
#: cache, still non-empty, still "usable" — and every nutrient silently
#: resolved to nothing, because the ids no longer matched. Found by running the
#: upgrade rather than reasoning about it; it would have hit every user.
#:
#: A content hash is the only key that changes exactly when the data changes.
#: The digest costs ~15 ms on the 6 MB asset and is computed once per process.
#: Superseded expansions are swept on the way past, so the cache cannot grow a
#: new 10 MB file per release forever.
_SHIPPED_STEM = "foodcore-usda"


def _asset_digest(source: str) -> str:
    """Short content hash of the shipped asset, memoised per path."""
    import hashlib

    cached = _DIGESTS.get(source)
    if cached:
        return cached
    h = hashlib.sha256()
    with open(source, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest()[:12]
    _DIGESTS[source] = digest
    return digest


_DIGESTS: dict[str, str] = {}


def _sweep_superseded(directory: str, keep: str) -> None:
    """Delete expansions of OTHER builds. Never raises; best effort."""
    import os as _os

    try:
        for name in _os.listdir(directory):
            if name.startswith(f"{_SHIPPED_STEM}-") and name != keep:
                try:
                    _os.unlink(_os.path.join(directory, name))
                except OSError:
                    pass
    except OSError:
        pass

#: The expansion lives in a PRIVATE per-euid directory, never directly in the
#: temp dir. A predictable name in a world-writable directory is somewhere any
#: other local user can leave a file — or a symlink — for us to open as our
#: reference data, and every weight, nutrient and portion the app reports would
#: silently become theirs. Proven before this was added: planting a symlink at
#: the old fixed path made "1 cup quinoa" answer 1700 g instead of 170 g, and
#: the value still arrived stamped `usda` / `CC0-1.0` / `measured`, laundered
#: through the very provenance meant to make it trustworthy.
#:
#: In the HA add-on /tmp belongs to the container and nobody else is there; a
#: standalone or compose install shares the host's. The hardening costs one
#: mkdir, so it is not worth deciding which case we are in.
#:
#: The euid suffix keeps a root-created directory (the container starts as root
#: and drops) from locking out the unprivileged server. Ported from Edibl, which
#: hardened this independently — the sibling sweep that should have happened
#: when it was written.
_EXPANSION_DIR = "mymeal-foodcore"


def shipped_dataset_path(cfg=None) -> str:
    """The expanded shipped dataset, expanding it on first use. "" if absent.

    foodcore ships the reference data gzipped (2.3 MB against 10.4 MB), because
    a frozen CC0 release is better committed than downloaded during a build that
    would then depend on a third party being reachable. SQLite cannot read a
    gzip stream, so it is expanded once into DATA_DIR and opened read-only
    thereafter.

    Every failure here degrades to "" — the pre-existing hand-table behaviour —
    and never raises. A read-only data dir, a half-written file from a killed
    container, a packaging change that drops the asset: none of them are worth
    taking the app down for a conversion refinement.
    """
    try:
        import foodcore
    except Exception:  # noqa: BLE001 - library absent is a valid deployment
        return ""

    source = os.path.join(os.path.dirname(os.path.abspath(foodcore.__file__)),
                          "data", "usda-sr-legacy-2018-04.sqlite.gz")
    if not os.path.isfile(source):
        return ""

    name = f"{_SHIPPED_STEM}-{_asset_digest(source)}.sqlite"
    for base in _expand_targets(cfg):
        directory = _private_dir(base)
        if not directory:
            continue
        _sweep_superseded(directory, name)
        target = os.path.join(directory, name)
        existing = _usable_existing(target)
        if existing:
            return existing
        if _expand_to(source, target):
            return target
    return ""


def _expand_targets(cfg) -> list[str]:
    """Temp first, data dir second — see the note on _SHIPPED_STEM."""
    import tempfile

    out = [tempfile.gettempdir()]
    data_dir = str(_setting(cfg, "DATA_DIR", "") or "").strip()
    if data_dir:
        out.append(data_dir)
    return [d for d in out if d]


def _private_dir(base: str) -> str:
    """A 0700 directory under `base` that belongs to us alone, or "".

    Refuses rather than repairs. A directory at this path that we do not own, or
    that anyone else can write to, is not a situation to silently take over —
    returning "" costs the conversion refinement, which is exactly the behaviour
    that preceded the shipped dataset.
    """
    import stat

    path = os.path.join(base, f"{_EXPANSION_DIR}-{os.geteuid()}")
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        # scrub: the path is composed from $TMPDIR, which is operator-supplied
        # and so must not be able to forge a log line.
        log.warning("could not create the food reference cache directory (%s); "
                    "using the built-in density table", scrub(exc))
        return ""
    try:
        # lstat, NOT stat: a symlink planted here has to be seen as a symlink
        # rather than followed to whatever it points at.
        st = os.lstat(path)
    except OSError:
        return ""
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid()
            or st.st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
        log.warning("the food reference cache directory is not private to this "
                    "user; using the built-in density table")
        return ""
    return path


def _usable_existing(target: str) -> str:
    """`target` if it is a real, non-empty file we can reuse, else "".

    Anything else at that path — a symlink, a directory, a truncated file — is
    removed rather than opened. `os.path.isfile` follows symlinks and so cannot
    tell the difference, which is how the unhardened version could be handed a
    dataset of someone else's choosing.
    """
    import stat

    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return ""
    except OSError:
        return ""
    if stat.S_ISREG(st.st_mode) and st.st_size > 0:
        return target
    if stat.S_ISDIR(st.st_mode):
        return ""
    try:
        os.unlink(target)
    except OSError:
        return ""
    return ""


def _expand_to(source: str, target: str) -> bool:
    """Expand the gzipped dataset, atomically. False on any failure.

    Never raises: a read-only directory, a full disk, or a packaging change
    that drops the asset must all cost the conversion refinement and not the
    app, which worked without any of this yesterday.
    """
    import gzip
    import shutil
    import zlib

    # Package DATA, not a sibling directory: foodcore is pip-installed, so the
    # asset has to travel inside the package. Deriving the path from the repo
    # layout worked in a checkout and silently found nothing once installed.
    # Expand to a temporary name and rename into place, so a container killed
    # mid-write leaves no truncated database for the next boot to open.
    tmp = f"{target}.partial-{os.getpid()}"
    try:
        with gzip.open(source, "rb") as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
        os.replace(tmp, target)
    # A truncated or corrupt asset raises EOFError or zlib.error, NEITHER of
    # which is an OSError — only gzip.BadGzipFile is. Catching OSError alone
    # made this function's "never raises" docstring false AND left the cleanup
    # below unreachable, so every boot leaked a ~10 MB partial into the temp
    # directory. Found in Edibl, which hit it first.
    except (OSError, EOFError, zlib.error) as exc:
        log.warning(
            "could not expand the shipped food reference dataset to %s (%s); "
            "trying the next location", scrub(target), exc)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False
    log.info("expanded the shipped food reference dataset to %s", scrub(target))
    return True


def dataset_path(settings=None) -> str:
    """The configured dataset path, or "" when foodcore is not in use."""
    from flask import has_app_context

    from .ai.settings_access import resolved  # local: keeps imports light

    if settings is not None or has_app_context():
        return _path_from(resolved(settings))

    # No app context: memoise, per the note on _ambient_path.
    global _ambient_path
    if _ambient_path is None:
        _ambient_path = _path_from(resolved(None))
    return _ambient_path


def _dataset(settings=None):
    """The open dataset, or None when there is nothing configured/usable."""
    path = dataset_path(settings)
    if not path:
        return None
    # Opened under the lock. Two threads racing a first lookup would otherwise
    # both build a Dataset, and the loser's handle can already be pinned by the
    # lru_cache below — keeping its thread-local sqlite connections open for the
    # life of the process, and surviving reset_cache() by being written back
    # after the clear.
    with _lock:
        if path in _datasets:
            return _datasets[path]
        ds = None
        try:
            import foodcore

            # allow_minimal=False: we passed an explicit path, so the bundled
            # minimal dataset can never be what comes back — but saying so
            # means a future foodcore cannot quietly substitute it for a file
            # we named.
            ds = foodcore.load_dataset(path, allow_minimal=False)
        except Exception as exc:  # noqa: BLE001 - a bad dataset must not break the app
            # Named, not echoed: foodcore's DatasetError messages are curated,
            # but the path comes from operator config, so only the exception
            # class and the path we already know are logged.
            log.warning(
                "foodcore dataset at %r could not be opened (%s); falling back "
                "to myMeal's built-in densities",
                path, type(exc).__name__,
            )
        _datasets[path] = ds
        return ds


def _forms(canonical: str) -> frozenset[str]:
    """The canonical name and its plural spellings.

    myMeal canonicalises a food to the singular ("onion"); USDA describes the
    same food in the plural ("Onions, raw"). Without this, the strong evidence
    tiers silently never fire for a whole class of foods and every lookup falls
    through to the weakest one — which is then rejected, so a dataset would
    appear to be loaded and useless. Pluralising the QUESTION rather than
    singularising the data is deliberate: stripping a trailing 's' from
    dataset names would turn "molasses" into "molasse" and "oats" into "oat".
    """
    forms = {canonical, canonical + "s", canonical + "es"}
    if canonical.endswith("y"):
        forms.add(canonical[:-1] + "ies")
    return frozenset(forms)


def _score(forms: frozenset[str], name: str) -> int:
    name = (name or "").strip().lower()
    if not name:
        return 0
    if name in forms:
        return _SCORE_EXACT_NAME
    if name.split(",")[0].strip() in forms:
        return _SCORE_HEAD_SEGMENT
    if any(name.startswith(form) for form in forms):
        return _SCORE_PREFIX
    return _SCORE_CONTAINS


#: States that change what a cup of something WEIGHS, as opposed to which food
#: it is. ``food_resolve.PREPARATION_WORDS`` deliberately strips these from an
#: ingredient line before matching, because "dried oregano" and "oregano" are
#: the same shopping item — correct there, and dangerous here, where a cup of
#: dried onion is a third of the weight of a cup of raw onion. So this list has
#: the opposite safety property to that one and therefore lives apart from it,
#: the same way PREPARATION_WORDS lives apart from the splitting qualifiers.
#:
#: Membership rule: a word belongs here only if it changes the MASS of a given
#: volume. "raw", "fresh", "chopped", "sliced", "large" do not and are absent —
#: a chopped/sliced spread is a disagreement between measured rows, which the
#: value gate already catches, not a different substance.
_STATE_WORDS = frozenset({
    "dried", "dehydrated", "freeze-dried", "powder", "powdered", "flakes",
    "granules", "granulated", "instant", "cooked", "boiled", "steamed",
    "braised", "roasted", "toasted", "fried", "canned", "frozen", "condensed",
    "concentrate", "concentrated", "puffed", "popped", "juice", "paste",
    "syrup", "extract", "freeze",
})


def _declares_unrequested_state(name: str, text_states: frozenset[str]) -> bool:
    """True when the dataset row names a state the cook did not ask for.

    "1 cup onions" must not be answered by "Onions, dehydrated flakes" (46 g
    against ~160 g raw). The check is symmetric and therefore also an
    improvement: "1 cup dried onions" now MAY use the dried row, because the
    word is in the line. It cannot be left to the value gate — two dried forms
    agree with each other perfectly and would endorse the wrong answer.
    """
    words = set(re.split(r"[^a-z0-9-]+", (name or "").lower()))
    return bool((words & _STATE_WORDS) - text_states)


def _candidates(ds, canonical: str, forms: frozenset[str]) -> list:
    """The pool to score, from the dataset's deliberately-dumb substring search.

    ``search_foods`` returns the SHORTEST matching names first, so on a real
    FDC import a plain search for "rice" comes back as eight short near-misses
    ("Rice cake", "Rice bran", "Rice milk") and the generic "Rice, white,
    long-grain, raw" never reaches the scorer — the dataset would be loaded and
    useless. Asking additionally for "<food>," targets USDA's description
    grammar, where the comma is exactly the boundary after the head noun, so
    the rows that can actually win the top tier are surfaced regardless of how
    many short branded names exist. Results are unioned and deduped; the whole
    lookup is memoised, so this costs a handful of queries per food per process.
    """
    rows, seen = [], set()
    for needle in (canonical, *(f"{form}," for form in sorted(forms))):
        for row in ds.search_foods(needle, _CANDIDATE_LIMIT):
            if row.key not in seen:
                seen.add(row.key)
                rows.append(row)
    return rows


def _resolve(ds, canonical: str, measures: tuple[str, ...],
             text_states: frozenset[str]) -> float | None:
    """Grams for one `measure` of `canonical`, or None if nothing qualifies.

    Confidence-tiered, because every kind of ambiguity here produces a
    confidently wrong number rather than a visible failure:

    * **state** — drop any row declaring a preparation the line did not ask
      for (``_declares_unrequested_state``).
    * **identity** — score what is left by the KIND of evidence and keep only
      the strongest tier. A tier below ``_MIN_SCORE`` never resolves.
    * **completeness** — every food in that tier must publish a weight for the
      measure. If only some do, the answer is being decided by which rows
      happen to be in the ``portion`` table, not by the evidence: "Milk, whole"
      having no cup row would otherwise hand "1 cup milk" to "Milk, dry,
      whole" (128 g against 244 g). An incomplete tier is ambiguity.
    * **value** — the weights that tier publishes must agree within
      ``_AGREEMENT`` to be interchangeable. If they don't, refuse.

    Ties are broken by shortest name, which in USDA's description grammar is
    the least-qualified (most generic) food — and it only ever picks between
    candidates that already agree about the weight.
    """
    import foodcore

    forms = _forms(canonical)
    candidates = [row for row in _candidates(ds, canonical, forms)
                  if not _declares_unrequested_state(row.name, text_states)]
    if not candidates:
        return None
    scored = [(_score(forms, row.name), len(row.name or ""), row) for row in candidates]
    best = max(s for s, _, _ in scored)
    if best < _MIN_SCORE:
        return None

    version = foodcore.rule_version("convert")
    values: list[float] = []
    for _s, _len, row in sorted(
        (item for item in scored if item[0] == best), key=lambda i: (i[1], i[2].name)
    ):
        grams = None
        for measure in measures:
            outcome = ds.portion_grams(row.key, measure, version=version)
            if outcome.resolved:
                grams = float(outcome.value)
                break
        # A zero is a broken row, not a fact about a food, and counts as no
        # weight — which makes the tier incomplete, which refuses.
        if not grams or grams <= 0:
            return None
        values.append(grams)

    if not values:
        return None
    if max(values) / min(values) > 1 + _AGREEMENT:
        return None
    return values[0]


#: Memoised per (dataset, food, measure, requested states). A recipe render
#: converts every line and a shopping list converts every recipe, so the same
#: handful of foods is asked for repeatedly; the dataset handle is cached per
#: path, so its identity is a stable cache key. The state set is part of the
#: key because it changes the answer ("dried onion" is not "onion"), and it is
#: empty for almost every line, so the hit rate survives.
@lru_cache(maxsize=2048)
def _lookup_grams(ds, canonical: str, measures: tuple[str, ...],
                  text_states: frozenset[str]) -> float | None:
    return _resolve(ds, canonical, measures, text_states)


# ===========================================================================
# Identity, foodcore's way (the one resolver)
#
# Everything above this line is myMeal's own scorer. It is still here and still
# used, but it is no longer FIRST — see ``grams_per``. The order was decided by
# a measured bake-off over 122 real recipe lines
# (``tests/test_conversion_bakeoff.py``), not by preference:
#
#     strategy                       converts   correct   wrong   overclaims
#     A  myMeal's scorer -> table      85/122    77/105      7        0/11
#     B  foodcore -> table             91/122    85/105      4        1/11
#     C  foodcore -> myMeal -> table   94/122    88/105      4        1/11
#
# B beats A because of ``foodcore.rules.household_v1``: a curated, versioned,
# cited vocabulary mapping the bare words cooks write ("flour", "milk", "rice")
# to one specific FDC id. myMeal's scorer cannot answer those at all — against
# 7,793 foods "flour" legitimately matches arrowroot, carob and millet flour,
# so the strongest evidence tier never fires and the line falls through to the
# hand-written density table. The vocabulary is also the only thing that knows
# "rice" means RAW rice (185 g/cup, against the table's 201 g) and that a cup
# of oats is 81 g rather than 97 g.
#
# C beats B because the household vocabulary is deliberately small (~60 words).
# Where it is silent and foodcore's matcher refuses, myMeal's scorer still
# answers a real tail of lines correctly from the same data ("quinoa" 170 g,
# "parsley" 3.8 g/tbsp, "vinegar" 239 g). Deleting it would have cost four
# correct conversions to buy an architectural tidiness nobody can taste.
#
# So the division of labour is: foodcore owns identity when it can establish
# one, myMeal's scorer is the documented fallback for the tail, and the density
# table in ``units`` stays last. Two policies remain, but they are ORDERED and
# the order is justified by a number instead of by whichever file you read.
# ===========================================================================


def _household_food(ds, key: str):
    """The food foodcore's household vocabulary says a bare word means, or None.

    ``household_source_id`` is an exact lookup — no stemming, no substring — so
    it either IS one of the conventions or it is not. The id it returns is an
    FDC number, which this dataset may not contain (releases differ), and that
    must degrade to "no default" rather than to an error.
    """
    from foodcore.rules.household_v1 import household_source_id

    source_id = household_source_id(key)
    if not source_id:
        return None
    return ds.food_by_source_id(source_id)


def _reference_food(ds, food_text: str, canonical: str,
                    text_states: frozenset[str]):
    """The one dataset food a line means, by foodcore's rules, or None.

    Three steps, strongest evidence first — the order
    ``foodcore.convert.convert_text`` itself uses, so the two stay one policy:

    1. ``resolve_food`` on the text AS WRITTEN. Its rule is unique full-token
       coverage, so "arrowroot flour" resolves on its own merits and an
       explicit qualifier is never overridden by a convention.
    2. ``resolve_food`` on myMeal's canonical name, because myMeal writes
       "unsalted butter" where USDA writes "Butter, without salt".
    3. the household vocabulary, consulted ONLY after the matcher has refused.
       Every hit is stamped ``inferred`` at confidence 0.6 inside foodcore.

    **Two of myMeal's gates are kept, as rejects.** They are the half of A
    that is about mass rather than about identity, and foodcore has no
    equivalent:

    * Steps 2 and 3 are skipped when canonicalisation dropped a state word.
      ``match_key`` strips "dried" — right for identity, wrong for mass — so
      without this "1 cup dried celery" would be answered by the "celery"
      convention with raw celery's weight.
    * A food the MATCHER chose must pass ``_declares_unrequested_state``.
      foodcore calls a lone candidate confident, which is right for a
      catalogue and wrong for a question: against a dataset holding one onion
      food, "1 cup onions" would otherwise be answered by "Onions, dried" at
      46 g instead of raw onion's 160 g. The operator can point
      ``FOODCORE_DATASET`` at any built dataset, so "the shipped one is big
      enough for that not to happen" is not a safety argument.

      **The vocabulary is exempt from that reject, deliberately.** It is a
      reviewed citation of one specific id with a stated reason, and the form
      is part of what it decided — "rice" is raw, "oats" are dry, "sugar" is
      granulated. Running a word blacklist over it would have a heuristic
      overrule a curated claim, and measurably does: it rejects granulated
      sugar for "1 cup sugar" and sends the line back to the density table.

    Both are asserted, and both fail when removed — see
    ``test_canonical_fallback_refuses_when_a_state_word_was_stripped`` and
    ``test_asking_for_the_preparation_does_use_it``.

    **What the vocabulary route does NOT get, said plainly:** a word it
    answers skips the agreement gate too (``_AGREEMENT``), because that gate
    compares rival candidates and a cited id has no rivals. The remaining
    protection for those ~60 words is foodcore's qualifier refusal, which is
    why ``_reference_grams`` goes out of its way to honour it. And two state
    words that matter are not in ``_STATE_WORDS`` at all — "whipped" and
    "sifted" — so "1 cup whipped cream" takes the fluid-cream convention and
    answers ~240 g where the measured whipped row is 120 g. That is not a
    regression (the density table said 230 g) and it is not fixed here:
    adding words to that list changes what myMeal's own scorer refuses too,
    which moves the bake-off's baseline, so it needs its own measurement.
    """
    text = " ".join((food_text or "").split())
    if not text:
        return None
    # A free-text field reaches this function, and ``resolve_food`` binds one
    # SQL parameter per distinct token — so a pathological line can raise
    # instead of refusing. ``grams_per`` would catch it, but catching it there
    # latches ``_warned`` and silences every LATER genuine warning for the
    # life of the process. No food has sixty-four words in its name.
    if len(set(text.split())) > 64:
        return None
    food = _matched_food(ds, text, text_states)
    if food is not None:
        return food
    # The canonical name is only a safe substitute for the written one when
    # canonicalisation did not drop a word that changes the MASS.
    stripped = bool(text_states - _declared_states(canonical))
    if canonical and canonical != text.lower() and not stripped:
        food = _matched_food(ds, canonical, text_states)
        if food is not None:
            return food
    # The vocabulary is keyed on exact phrases, so asking it about the text as
    # written is safe even when a state word was stripped: "cooked rice" is
    # itself one of its keys, and "dried onions" is not a key at all.
    food = _household_food(ds, text)
    if food is None and canonical and not stripped:
        food = _household_food(ds, canonical)
    return food


def _matched_food(ds, query: str, text_states: frozenset[str]):
    """foodcore's confident match for `query`, or None — with an evidence floor.

    ``resolve_food`` calls a LONE candidate confident whatever it scored, and
    its score 50 means only "the query's tokens appear somewhere in the full
    description". That is the one case where its own rule does not apply: with
    two or more candidates it already requires ``top >= 70``. The consequence
    is not theoretical and not small. Against the shipped 7,793-food dataset:

        1 cup whole oats    -> "Cereals ready-to-eat, QUAKER WHOLE HEARTS oat
                               cereal"                     37 g, was 97 g
        1 cup raw flour     -> "Soy flour, full-fat, raw"  83 g, was 125 g
        1 cup canned lentils-> "Soup, lentil with ham"     248 g
        1 cup fresh cabbage -> "Cabbage, japanese style, fresh, pickled" 150 g

    Each is a lone score-50 row, and each produces a plausible-looking number
    for a food nobody asked for — "a wrong identity is worse than no answer",
    rule 3 in this module's docstring, and a 2.6x regression on a line any
    porridge recipe writes.

    So the same floor this file already states for its own tiers is required of
    foodcore's published one. **This is not a second scorer**: it is one
    comparison against the score foodcore returns in ``candidates``, and the
    two scales are the same three tiers with the same meanings (100 the head
    noun, 70 inside the head, 50 anywhere) — asserted by
    ``test_the_two_score_scales_still_mean_the_same_thing`` so a library change
    to either scale fails a test instead of silently moving the floor.

    foodcore 0.3.0 has the same floor (``_SCORE_HEAD_SUBSET``), so this one is
    now the second of two.
    """
    match = ds.resolve_food(query)
    if not match.confident or not match.candidates:
        return None
    food, score = match.candidates[0]
    if score < _MIN_SCORE:
        return None
    # Since foodcore 0.3.0 the matcher itself returns the reviewed foods and
    # says so in `convention`: "sugar" is "Sugars, granulated". Exempt like the
    # vocabulary below, and for the same reason.
    if match.convention:
        return food
    return _without_unrequested_state(food, text_states)


def _without_unrequested_state(food, text_states: frozenset[str]):
    """`food`, unless its name declares a preparation the line did not ask for."""
    if food is None:
        return None
    if _declares_unrequested_state(food.description, text_states):
        return None
    return food


def _declared_states(text: str) -> frozenset[str]:
    """The ``_STATE_WORDS`` `text` declares — the states the cook asked for."""
    words = frozenset(re.split(r"[^a-z0-9-]+", (text or "").lower()))
    return frozenset(words & _STATE_WORDS)


def _reference_grams(ds, food, unit: str) -> float | None:
    """Grams for ONE `unit` of an already-identified `food`, or None.

    ``foodcore.convert.convert`` rather than ``Dataset.portion_grams``, because
    a USDA food usually publishes a weight for ONE household measure and the
    others have to come from its density: "1 tbsp flour" has no row of its own,
    and tahini publishes a tablespoon but no cup. ``convert`` derives that and
    carries the provenance.

    **But it is asked about the qualified rows first.** ``convert`` prefers an
    unqualified portion in ANY volume unit over the requested unit's qualified
    rows, which quietly reverses this app's ambiguity rule: celery publishes
    "cup, chopped" 101 g and an unqualified tablespoon, so a cup of celery
    comes back as 120 g — 19% away from the dataset's own cup measurement,
    where the refusal it replaced was right. ``portion_grams`` says
    ``qualifier_required`` for exactly that shape, so it is consulted and its
    refusal is honoured. Measured: this costs one conversion over the bake-off
    corpus and takes the overclaims from one to none.

    The provenance is read and then dropped, because ``to_grams`` returns
    ``float | None`` and has nowhere to put it. That is a real loss and it is
    the reason this path is allowed to answer at all: the alternative for these
    lines is not silence, it is the hand-written density table, which has no
    provenance whatsoever. See the module docstring on ``inferred``.
    """
    import foodcore
    from foodcore.convert import convert

    if _only_qualified(ds, food, unit, foodcore.rule_version("convert")):
        return None
    outcome = convert(1.0, unit, "g", food=food, dataset=ds)
    if not getattr(outcome, "resolved", False):
        return None
    grams = float(outcome.value)
    # A zero or negative is a broken row, not a fact about a food.
    return grams if grams > 0 else None


def _only_qualified(ds, food, unit: str, version: str) -> bool:
    """True when every spelling of `unit` is published ONLY as qualified rows
    that differ materially — the one refusal ``convert`` would talk us out of."""
    reasons = []
    for measure in _MEASURES.get(unit, ()):
        outcome = ds.portion_grams(food.key, measure, version=version)
        if outcome.resolved:
            return False
        reasons.append(outcome.reason)
    return bool(reasons) and all(r == "qualifier_required" for r in reasons)


@lru_cache(maxsize=2048)
def _lookup_reference_food_key(ds, food_text: str, canonical: str,
                               text_states: frozenset[str]) -> str | None:
    """Memoised, for the reason ``_lookup_grams`` is: ``resolve_food``
    prefilters with a leading-wildcard LIKE, which is a full scan of 7,793
    rows, and a recipe render asks for the same handful of foods repeatedly.

    The UNIT is deliberately not part of the key: identity is the expensive
    half and does not depend on it, so a recipe using the same food in two
    measures pays for one scan rather than two.

    ⚠️ Returns the food's KEY, not the ``FoodRecord``, and that is the whole
    point of the indirection. ``Dataset.food_record`` materialises every
    portion row AND every nutrient row (~30 per food), so an identity cache
    holding records retained ~9.5 kB per entry — measured at 3.81 MB over 400
    distinct foods against 0.24 MB when the cache held a float. Saturated that
    is ~19 MB per process per dataset handle, times four gunicorn workers, on
    a platform whose target hardware is a 1-2 GB Raspberry Pi. A key is a short
    string, and re-fetching by it is an indexed primary-key read.

    Caching the key is sound because ``_without_unrequested_state`` is a
    REJECT and not a filter: it returns the food untouched or None, so the key
    identifies exactly what the resolver chose. Were it ever to start trimming
    portions, this indirection would silently drop the trimming.
    """
    food = _reference_food(ds, food_text, canonical, text_states)
    return food.key if food is not None else None


@lru_cache(maxsize=2048)
def _reference_grams_for_key(ds, food_key: str, unit: str) -> float | None:
    """Grams for one `unit` of the food at `food_key`, memoised.

    Restores the memoisation the grams half used to get for free. When the
    identity cache held grams, ``_reference_grams`` ran once per (food, unit);
    after identity and mass were split it ran on EVERY call, doing one or two
    ``portion_grams`` queries plus a ``convert`` each time — measured at 1.84 ms
    against main's 0.66 ms for 20 warm ingredient lines, a 2.8x increase on the
    exact repeated path the original cache existed to protect. A meal plan or
    shopping list multiplies that by line count.

    Keyed on the KEY rather than the record so the two caches compose: this one
    holds a float, that one holds a short string, and neither retains a
    nutrient table.
    """
    food = ds.food_record(food_key)
    if food is None:
        return None
    return _reference_grams(ds, food, unit)


def grams_per(unit: str, food_text: str, settings=None) -> float | None:
    """Grams for ONE `unit` of `food_text`, from the reference dataset.

    Deliberately the same shape as the ``learned`` callable ``to_grams``
    already accepts — ``(unit, food) -> grams_per_unit | None`` — so the
    reference lookup slots in beside it instead of reshaping the caller.

    Returns None, never raises, whenever the answer is not justified: no
    dataset configured (the shipped default), no such food, no portion weight
    for that measure, weak identity evidence, or candidates that disagree.
    """
    global _warned
    try:
        measures = _MEASURES.get(unit)
        if not measures:
            return None
        ds = _dataset(settings)
        if ds is None:
            return None

        from . import food_resolve  # local: keeps this module import-light

        canonical = food_resolve.match_key(food_text)
        if not canonical:
            return None
        canonical = canonical.strip().lower()
        # The states the LINE asked for, read before canonicalisation strips
        # them: match_key removes "dried" (right for identity, wrong for mass),
        # so without this the dried/raw distinction would be unrecoverable.
        states = _declared_states(food_text)
        # foodcore's resolver and its household vocabulary first; myMeal's own
        # scorer only where they refuse. The order is the bake-off's result,
        # not a preference — see the section comment above ``_household_food``.
        #
        # Once foodcore has established WHICH food this is, its answer stands —
        # including its refusal. Falling through to myMeal's scorer there would
        # let a different food answer a question the dataset has already said
        # is ambiguous for this one, which is the refusal defeating itself.
        food_key = _lookup_reference_food_key(
            ds, " ".join((food_text or "").split()), canonical, states)
        if food_key is not None:
            return _reference_grams_for_key(ds, food_key, unit)
        return _lookup_grams(ds, canonical, measures, states)
    except Exception as exc:  # noqa: BLE001 - a lookup must never break a render
        if not _warned:
            _warned = True
            log.warning(
                "foodcore lookup failed (%s); myMeal's built-in densities will "
                "be used for the rest of this process", type(exc).__name__,
            )
        else:
            log.debug("foodcore lookup failed (%s)", type(exc).__name__)
        return None


# ===========================================================================
# Food identity, for matching an ingredient to someone else's stock
#
# Edibl persists a foodcore key on a product (its ADR-0006) and serves it on
# every stock lot. "Is this lot the food my ingredient names?" can therefore be
# answered by KEY instead of by name — but only if both apps mean the same
# thing by the key, and a foodcore key is a provider id that a rebuilt dataset
# may legitimately re-point. So an identity here is always the pair
# (key, snapshot version), and the two apps compare both.
#
# Nothing below decides a food. The identity is ``grams_per``'s own —
# ``_lookup_reference_food_key``, foodcore's resolver first and its household
# vocabulary second — so wherever a line HAS an identity it is the food the
# line is weighed as, asserted by
# ``test_identity_and_weight_agree_on_the_food``. It has one less often than it
# has a weight: see ``food_identity``.
# ===========================================================================


def dataset_version(provider: str = "", settings=None) -> str:
    """The loaded snapshot's version for `provider` ("SR Legacy 2018-04"), or "".

    Mirrors foodcore's own precedence when a file holds several snapshots of
    one provider (``Dataset._source_for``: most recent wins, tie-broken on the
    version), because reporting a different snapshot than the one conversions
    actually cite is how a version check starts passing for the wrong file.
    Edibl's seam states the same rule for the same reason.
    """
    try:
        ds = _dataset(settings)
        if ds is None:
            return ""
        want = (provider or "").strip().lower()
        matches = [s for s in ds.sources if not want or s.provider == want]
        if not matches:
            return ""
        best = max(matches, key=lambda s: (s.retrieved_at, s.dataset_version))
        return str(best.dataset_version)
    except Exception as exc:  # noqa: BLE001 - provenance must never break a caller
        log.debug("foodcore dataset version unavailable (%s)", type(exc).__name__)
        return ""


#: State spellings a pantry is labelled with and the weighing seam's list
#: does not carry. ``declared_states`` reads both lists; ``_STATE_WORDS`` is
#: deliberately left alone, because that list also decides which foods
#: ``grams_per`` will weigh, and widening it there is a different change with
#: a cost of its own — measured, these nine words take "1 cup dry lentils"
#: (192 g), "dry oats", "dry breadcrumbs", "leftover rice" and "1 tbsp dry
#: mustard" from an answer to a refusal. Here a word only ever makes two names
#: LESS alike, and the cost of a false positive is an amount reported
#: ``unknown``.
_LABEL_STATE_WORDS = frozenset({
    "sundried", "precooked", "microwave", "leftover", "roast", "baked",
    "pickled", "crystallised", "crystallized", "dry",
})


def declared_states(text: str) -> frozenset[str]:
    """The mass-changing states a food text declares: dried, cooked, canned...

    For a caller outside this module that is comparing two NAMES rather than
    choosing a food to weigh: blind to hyphens ("sun-dried tomatoes" declares
    *dried*) and reading the label spellings above as well as
    ``_STATE_WORDS``. Two texts that declare different states name foods whose
    amounts are not interchangeable, however alike their canonical names — the
    reason ``_reference_food`` refuses to let a canonical name stand in for a
    line that lost a state word.
    """
    words = frozenset(
        re.split(r"[^a-z0-9]+", (text or "").lower()))
    return frozenset(words & (_STATE_WORDS | _LABEL_STATE_WORDS))


def is_ground(food_key: str) -> bool:
    """Whether the NAME of the food at `food_key` says that it is ground or a
    powder: "Spices, cloves, ground". False when it cannot be shown. Never
    raises."""
    try:
        ds = _dataset(None)
        row = ds.food(food_key) if ds is not None else None
        return row is not None and bool(
            {"ground", "powder"} & set(re.findall(r"[a-z]+", row.name.lower())))
    except Exception as exc:  # noqa: BLE001 - a lookup must never break a caller
        log.debug("foodcore name lookup failed (%s)", type(exc).__name__)
        return False


def identity_states(food_key: str, version: str, settings=None) -> frozenset[str]:
    """The states declared by the NAME of the food at `food_key`, when
    `version` is the snapshot in use. Empty for no dataset, a key from another
    snapshot (which may name another food), or a key that names nothing.

    For a lot that carries an identity the caller could not use as one: the
    lot is called "Rice" and keyed to "Rice, white, long-grain, cooked". The
    name says rice; the key says which rice. Never raises.
    """
    try:
        ds = _dataset(settings)
        if ds is None or not food_key or not version:
            return frozenset()
        provider = food_key.split(":", 1)[0] if ":" in food_key else ""
        if dataset_version(provider, settings) != version:
            return frozenset()
        row = ds.food(food_key)
        return declared_states(row.name) if row is not None else frozenset()
    except Exception as exc:  # noqa: BLE001 - a lookup must never break a caller
        log.debug("foodcore state lookup failed (%s)", type(exc).__name__)
        return frozenset()


#: The foodcore dataset schema whose ``food`` table ``_name_index`` knows how
#: to read. Any other version gets no index — every lookup then takes the full
#: path, which is slower and gives the same answers.
_INDEXED_SCHEMA = 3


@dataclass(frozen=True)
class _NameIndex:
    """Every food name in a dataset, inverted: which foods contain a token."""

    keys: tuple[str, ...]                    # position -> food key
    source_ids: tuple[str, ...]              # position -> provider id
    position: dict[str, int]                 # food key -> position
    postings: dict[str, tuple[int, ...]]     # name token -> positions
    identifiers: frozenset[str]              # every key and provider id

    def covering(self, query: str) -> set[int]:
        """Positions of the foods whose name contains EVERY token of `query` —
        foodcore's "full-token coverage", the only way ``resolve_food`` puts a
        food forward for a query that is not literally its key or provider id.
        """
        from foodcore.units import tokenise

        lists = sorted((self.postings.get(token, ())
                        for token in set(tokenise(query))), key=len)
        if not lists or not lists[0]:
            return set()
        found = set(lists[0])
        for more in lists[1:]:
            found.intersection_update(more)
            if not found:
                break
        return found


@lru_cache(maxsize=2)
def _name_index(ds) -> _NameIndex | None:
    """The name index for `ds`, built once per dataset handle; None when it
    cannot be built, which every caller reads as "no shortcut".

    **Why it exists.** ``resolve_food`` prefilters with a leading-wildcard
    LIKE — a full scan, ~8 ms on the shipped dataset — and "what can I cook"
    asks which food a line is for every distinct line in a household's recipe
    book. Most of those lines provably cannot resolve as written ("finely
    chopped onion, plus extra" is in no food's name), and the scan is how
    foodcore finds that out. Reading it off this index instead is what makes
    the cost follow the number of FOODS a household cooks with rather than the
    number of ways its recipes spell them.

    **It decides nothing.** It answers one question — could ``resolve_food``
    put any food forward for this text — and only ever to skip work whose
    outcome is already known. Tokens come from foodcore's own ``tokenise``.

    foodcore has no public way to list its foods, so this reads the ``food``
    table of the dataset FILE, whose layout is a versioned contract
    (``DATASET_SCHEMA_VERSION``): one read-only query, guarded on that version.
    ~1.4 MB and ~0.1 s for the shipped 7,793 foods.
    """
    try:
        if ds is None or ds.path is None or ds.schema_version != _INDEXED_SCHEMA:
            return None
        import sqlite3
        from contextlib import closing

        from foodcore.units import tokenise

        with closing(sqlite3.connect(f"file:{ds.path}?mode=ro", uri=True)) as con:
            rows = con.execute("SELECT key, name, source_id FROM food").fetchall()
        postings: dict[str, list[int]] = {}
        for pos, (_key, name, _source_id) in enumerate(rows):
            for token in set(tokenise(name)):
                postings.setdefault(token, []).append(pos)
        keys = tuple(str(row[0]) for row in rows)
        source_ids = tuple(str(row[2] or "") for row in rows)
        return _NameIndex(
            keys=keys, source_ids=source_ids,
            position={key: pos for pos, key in enumerate(keys)},
            postings={token: tuple(where) for token, where in postings.items()},
            identifiers=frozenset(keys) | frozenset(filter(None, source_ids)))
    except Exception as exc:  # noqa: BLE001 - an index is an optimisation
        log.debug("foodcore name index unavailable (%s)", type(exc).__name__)
        return None


@lru_cache(maxsize=8)
def _scope(ds, among: frozenset[str]) -> tuple[frozenset[int], frozenset[str]]:
    """`among` as ``(index positions, provider ids)``.

    Memoised on the frozenset itself: a caller ranking a recipe book passes
    the SAME set for every line, and a frozenset hashes once.
    """
    index = _name_index(ds)
    where = [index.position[key] for key in among if key in index.position]
    return frozenset(where), frozenset(index.source_ids[pos] for pos in where)


def _may_resolve(index: _NameIndex, query: str) -> bool:
    """False only when no route ``_reference_food`` has can name a food for
    `query` AS WRITTEN: it is not a key or provider id, no food's name covers
    its tokens, and it is not a phrase of the household vocabulary."""
    from foodcore.rules.household_v1 import household_source_id

    return bool(query) and (query in index.identifiers
                            or household_source_id(query) is not None
                            or bool(index.covering(query)))


def _may_resolve_to(ds, index: _NameIndex, queries: tuple[str, ...],
                    among: frozenset[str]) -> bool:
    """False only when none of `queries` can possibly resolve to one of the
    keys in `among`.

    A NECESSARY condition, read straight off the three ways ``_reference_food``
    can name a food, so it can skip the lookup and never change an answer:

    * ``resolve_food`` returns a food only if the food's name contains EVERY
      token of the query (its "unique full-token coverage" rule) — or the query
      is literally the food's key or provider id;
    * the household vocabulary is an exact phrase -> provider id table.
    """
    from foodcore.rules.household_v1 import household_source_id

    positions, source_ids = _scope(ds, among)
    for query in queries:
        if not query:
            continue
        if query in among or query in source_ids:
            return True
        if household_source_id(query) in source_ids:
            return True
        if not positions.isdisjoint(index.covering(query)):
            return True
    return False


def food_identity(food_text: str, settings=None,
                  among=None) -> tuple[str, str] | None:
    """``(foodcore key, snapshot version)`` for the food a line names, or None.

    None whenever there is no justified identity — no dataset, a name foodcore
    refuses or does not know, or a snapshot that states no version (a key that
    cannot say which file it belongs to cannot be compared with anyone else's).
    None is the common answer and the safe one: the caller falls back to
    matching by name, exactly as it did before identities existed.

    **Stricter than ``grams_per``, on purpose.** That function may weigh
    "vegan butter" as butter and "goat milk" as milk: myMeal's canonical name
    drops the variety, and the two weigh near enough the same. An identity is a
    claim that two things ARE the same food, so the canonical name stands in
    for the written one only when canonicalising dropped nothing but
    preparation and grade ("unsalted butter, softened"). A line that lost a
    variety word must resolve as written or not at all.

    `among`, when given, is the frozenset of keys the caller can do anything
    with. A text that provably cannot resolve to one of them is answered None
    without a lookup (see ``_may_resolve_to``); any other text is resolved in
    full, so the result may still be a key outside `among`.

    **What a lookup costs follows the food, not the spelling.** A line whose
    text cannot resolve as written (``_may_resolve``) is looked up under its
    canonical name — exactly what ``_reference_food`` would have fallen back
    to after a scan that finds nothing — so "onion, finely chopped", "1 large
    onion" and "onions (see note)" share one memoised answer instead of paying
    for a scan each and filling the memo with three entries.

    Never raises.
    """
    try:
        ds = _dataset(settings)
        if ds is None:
            return None

        from . import food_resolve  # local: keeps this module import-light

        text = " ".join((food_text or "").split())
        canonical = (food_resolve.match_key(food_text) or "").strip().lower()
        if not canonical:
            return None
        if food_resolve.dropped_qualifier(food_text):
            # An empty canonical switches off ``_reference_food``'s second and
            # third steps and leaves the text as written to stand on its own.
            canonical = ""
        states = _declared_states(food_text)
        index = _name_index(ds)
        if index is not None:
            if among is not None and not _may_resolve_to(
                    ds, index, (text, canonical),
                    among if isinstance(among, frozenset) else frozenset(among)):
                return None
            if not _may_resolve(index, text):
                # Steps 1 and 3 of ``_reference_food`` find nothing for the
                # text as written, so all that is left is its step 2 — the
                # canonical name — and the conditions on it are repeated here
                # rather than discovered by a scan: there must be one, it must
                # differ from the text, and canonicalising must not have
                # dropped a state word. Asked as its own text, the canonical
                # name gets precisely that step and no other.
                if (not canonical or canonical == text.lower()
                        or states - _declared_states(canonical)
                        or len(set(text.split())) > 64):
                    return None
                text = canonical
        key = _lookup_reference_food_key(ds, text, canonical, states)
        if key is None:
            return None
        version = dataset_version(key.split(":", 1)[0] if ":" in key else "",
                                  settings)
        return (key, version) if version else None
    except Exception as exc:  # noqa: BLE001 - a lookup must never break a caller
        log.debug("foodcore identity lookup failed (%s)", type(exc).__name__)
        return None


def is_a_name_of(food_text: str, food_key: str, settings=None) -> bool:
    """Whether `food_text`, exactly as written, is a name for the food at
    `food_key`: every word of it is a word of the name foodcore gives that
    food, or it is the household word for it.

    Narrower than ``food_identity`` on purpose. That function may fall back to
    a line's canonical name, which is right for "which food is this" and no
    use for "is this text ONLY the food": the fallback is exactly where the
    words that were not the food get dropped. Nothing is canonicalised here.

    False whenever it cannot be shown — no dataset, no index, an unknown key.
    Never raises.
    """
    try:
        ds = _dataset(settings)
        index = _name_index(ds) if ds is not None else None
        position = index.position.get(food_key) if index is not None else None
        if position is None:
            return False
        from foodcore.rules.household_v1 import household_source_id

        text = " ".join((food_text or "").split())
        household = household_source_id(text)
        return ((household is not None
                 and household == index.source_ids[position])
                or position in index.covering(text))
    except Exception as exc:  # noqa: BLE001 - a lookup must never break a caller
        log.debug("foodcore name check failed (%s)", type(exc).__name__)
        return False


def grams_per_for_key(unit: str, food_key: str, settings=None) -> float | None:
    """Grams for ONE volume `unit` of the food at `food_key`, or None.

    ``grams_per`` with the identity already in hand: an exact key lookup and no
    name resolution at all. Volume units only (``_MEASURES``) — mass is
    definitional and belongs to ``units``, and a COUNT ("1 clove") is absent
    for the reason it is absent everywhere else in this module: foodcore
    answers those from a convention it labels ``estimated``, and a bare float
    cannot say so.

    None on every foodcore refusal (unknown key, no portion row, published
    variants that disagree). Never raises.
    """
    try:
        if unit not in _MEASURES or not (food_key or "").strip():
            return None
        ds = _dataset(settings)
        if ds is None:
            return None
        return _reference_grams_for_key(ds, food_key.strip(), unit)
    except Exception as exc:  # noqa: BLE001 - a lookup must never break a caller
        log.debug("foodcore key conversion failed (%s)", type(exc).__name__)
        return None


def packed_grams_for_key(unit: str, food_key: str, settings=None) -> float | None:
    """Grams for ONE volume `unit` of the food PACKED ("1 cup packed brown
    sugar"), or None.

    ``grams_per_for_key`` refuses a food whose published portions differ by
    preparation, because a bare "cup" does not say which. A line that does say
    has its own row. The heaviest, if there are several. Never raises.
    """
    try:
        ds = _dataset(settings)
        food = ds.food_record(food_key) if ds is not None else None
        if food is None:
            return None
        return max((p.gram_weight for measure in _MEASURES.get(unit, ())
                    for p in food.qualified_portions(measure)
                    if p.qualifier == "packed"), default=None)
    except Exception as exc:  # noqa: BLE001 - a lookup must never break a caller
        log.debug("foodcore packed portion failed (%s)", type(exc).__name__)
        return None


# ===========================================================================
# Recipe nutrition (Stage 2)
#
# `(edible_grams / 100) x per_100g`, summed, divided by servings — but the
# arithmetic itself is `foodcore.nutrition.compute_recipe`'s and none of it is
# reimplemented here. This section's whole job is to put myMeal's two facts
# about an ingredient line (how many grams, and which food) into the shape that
# engine demands, and to refuse where the evidence does not justify an answer.
# ===========================================================================

#: A dataset state word -> the composition BASIS it implies. foodcore refuses a
#: raw record used as cooked rather than guessing a yield, so this mapping has
#: to be conservative: only the words that genuinely fix a basis map, and
#: "dry"/"dried"/"canned"/"frozen" deliberately do not — they describe a form,
#: not whether water has been driven off or taken up by cooking, and claiming a
#: basis we do not know would turn an honest `inferred` into a false `raw`.
_BASIS_FOR_STATE: dict[str, str] = {
    "raw": "raw",
    "cooked": "cooked",
    "boiled": "cooked",
}

#: Line words that say the cook is using the food COOKED. A superset of the
#: dataset's own state vocabulary, because a recipe writes "roasted"/"steamed"
#: where USDA writes "cooked".
_COOKED_WORDS = frozenset({
    "cooked", "boiled", "steamed", "braised", "roasted", "fried", "baked",
    "poached", "grilled", "sauteed", "sautéed",
})

#: How far the top identity tier's energy values may spread and still be
#: treated as the same food — ``_AGREEMENT``'s role, for nutrition. "Egg,
#: white, raw" and "Egg, whole, raw" both match the line "2 eggs" at the
#: head-segment tier and publish 52 and 143 kcal/100 g, a 175% spread. Picking
#: one silently is how a nutrition panel comes to be confidently wrong, so a
#: tier that disagrees refuses — and the recipe falls back to an AI estimate
#: which is at least labelled as a guess.
_ENERGY_AGREEMENT = 0.10


def _basis_of_record(record) -> str:
    """The basis a dataset record was measured on, from the states it declares."""
    import foodcore.nutrition as fcn

    for state in sorted(record.states):
        basis = _BASIS_FOR_STATE.get(state)
        if basis:
            return basis
    return fcn.BASIS_UNSPECIFIED


def _basis_used_as(words: frozenset[str]) -> str:
    """The basis the RECIPE LINE says it uses the food on.

    Only "cooked" is ever asserted. A line that says nothing gets
    ``unspecified``, NOT ``raw``: foodcore treats a one-sided ``unspecified``
    as "used as-is, method capped at inferred", which is an honest record of
    "we assumed the bases matched". Asserting ``raw`` would claim we knew.
    """
    import foodcore.nutrition as fcn

    return fcn.BASIS_COOKED if (words & _COOKED_WORDS) else fcn.BASIS_UNSPECIFIED


def _energy_of(record) -> float | None:
    value = record.nutrients.get(_GATE_NUTRIENT)
    return float(value[0]) if value else None


def _nutrition_food(ds, canonical: str, text_states: frozenset[str], used_as: str):
    """The one dataset food a line means, or None when nothing qualifies.

    The tiers are ``grams_per``'s, for the reason given in the module
    docstring. Two gates are this path's own:

    * **basis** — when the line says it uses the food cooked and some candidate
      was measured cooked, only those candidates remain. That is extra
      evidence, not a guess, and without it "cooked rice" ties raw rice
      (365 kcal) against cooked rice (130 kcal) and refuses a line it could
      have answered exactly.
    * **energy** — every candidate in the winning tier must publish energy and
      the values must agree within ``_ENERGY_AGREEMENT``. An incomplete tier is
      ambiguity (the answer would be decided by which rows happen to carry a
      nutrient row), and a disagreeing tier means choosing a number rather than
      reading one.
    """
    import foodcore.nutrition as fcn

    forms = _forms(canonical)
    candidates = [row for row in _candidates(ds, canonical, forms)
                  if not _declares_unrequested_state(row.name, text_states)]
    if not candidates:
        return None
    scored = [(_score(forms, row.name), len(row.name or ""), row) for row in candidates]
    best = max(s for s, _, _ in scored)
    if best < _MIN_SCORE:
        return None

    tier = sorted((item for item in scored if item[0] == best),
                  key=lambda i: (i[1], i[2].name))
    records = [r for r in (ds.food_record(row.key) for _s, _len, row in tier)
               if r is not None]
    if not records:
        return None

    if used_as != fcn.BASIS_UNSPECIFIED:
        exact = [r for r in records if _basis_of_record(r) == used_as]
        if exact:
            records = exact

    energies = [_energy_of(r) for r in records]
    if any(e is None or e < 0 for e in energies):
        return None
    hi, lo = max(energies), min(energies)
    # A tier of genuinely zero-energy foods (water, salt) agrees trivially, but
    # the ratio test cannot be applied to it — so say so rather than divide by
    # zero, and refuse a tier that mixes zero with non-zero.
    if lo <= 0:
        if hi > 0:
            return None
    elif hi / lo > 1 + _ENERGY_AGREEMENT:
        return None
    return records[0]


def _composition(ds, record, version: str):
    """A ``Composition`` for one dataset food, or None when it reports nothing.

    Every value comes back through ``nutrient_per_100g`` rather than being read
    off ``record.nutrients`` directly, because that is the call carrying the
    per-value provenance — method, confidence, and the snapshot it came from.
    ``Composition`` holds ONE provenance for the record, so the fields that can
    differ per nutrient are reduced the way foodcore reduces them elsewhere:
    weakest method, lowest confidence. A record is only as trustworthy as its
    least trustworthy value.
    """
    import foodcore.nutrition as fcn

    per_100g: dict = {}
    methods: list[str] = []
    confidences: list[float] = []
    # Ask for everything the engine declares. A nutrient the dataset lacks for
    # this food simply does not resolve, which is already the "absent, not
    # zero" path — so widening the registry upstream widens coverage here with
    # no change needed, which is the point of sharing one vocabulary.
    for nutrient_id in fcn.NUTRIENTS:
        if nutrient_id not in record.nutrients:
            continue
        outcome = ds.nutrient_per_100g(record.key, nutrient_id, version=version)
        if not outcome.resolved:
            continue
        per_100g[nutrient_id] = fcn.NutrientAmount(
            amount=float(outcome.value), unit=outcome.unit
        )
        methods.append(outcome.provenance.method)
        confidences.append(float(outcome.provenance.confidence))
    if not per_100g:
        return None
    return fcn.Composition(
        food_id=record.key,
        description=record.description,
        basis=_basis_of_record(record),
        per_100g=per_100g,
        provenance=ds.provenance_for(
            record.provider, record.source_id,
            fcn.weakest_method(*methods), min(confidences), version,
        ),
    )


@lru_cache(maxsize=2048)
def _lookup_composition(ds, canonical: str, text_states: frozenset[str],
                        used_as: str, version: str):
    """Memoised per (dataset, food, requested states, basis, rule version), for
    the reason ``_lookup_grams`` is: a recipe render asks for the same handful
    of foods repeatedly, and a composition costs one query per nutrient."""
    record = _nutrition_food(ds, canonical, text_states, used_as)
    return _composition(ds, record, version) if record is not None else None


def _grams_outcome(line: str, parsed: dict, version: str):
    """``Resolved`` grams for one line, or ``Unresolved`` with a reason.

    Grams come from ``units.to_grams`` — myMeal's existing, already-tested
    answer, which itself consults this module for volume measures and falls
    back to the density table. A second gram calculation here would let the
    weight shown beside an ingredient and the weight its calories were
    computed from disagree.
    """
    import foodcore
    import foodcore.nutrition as fcn

    from . import units  # local: keeps this module import-light

    grams = units.to_grams(line)
    if grams is None or grams <= 0:
        return fcn.Unresolved(
            reason="no_gram_weight",
            detail=(
                f"{line}: myMeal cannot weigh this line, so it has no mass to "
                "contribute and no denominator to count against."
            ),
        )
    # Definitional for a mass unit, derived for anything else. foodcore's
    # weakest-link rule reads this, so over-claiming here would let "3 medium
    # onions" produce a figure labelled `calculated`.
    definitional = parsed.get("unit") in _MASS_UNITS
    return fcn.Resolved(
        value=float(grams),
        unit="g",
        provenance=foodcore.Provenance(
            source="internal",
            source_id="",
            retrieved="",
            method="calculated" if definitional else "estimated",
            version=version,
            confidence=1.0 if definitional else 0.9,
            # "internal" is the honest licence for a number myMeal's own unit
            # code produced. It AND-joins with the dataset's CC0 on the way
            # out, so a derived total never claims a licence nothing granted.
            license="internal",
        ),
    )


def recipe_nutrition(lines, servings, nutrients=None, settings=None):
    """Deterministic per-serving nutrition for a recipe, or ``None``.

    ``None`` means **this module declined to answer**, and the caller must fall
    back to whatever it did before: no dataset configured (the shipped
    default), the dataset unusable, no ingredient lines, or any unexpected
    failure. It never means "zero", and it is never an exception, because this
    sits on the same request path as a recipe render.

    A ``RecipeNutrition`` means the arithmetic ran. That is still not a promise
    that every nutrient has a value — each one carries its own completeness and
    is ``Unresolved`` below foodcore's floor. Reading ``.value`` (never
    ``.partial_value``) is what keeps "unknown" from being printed as a number.

    ``nutrients`` is the registry ids to report, supplied by the caller so this
    module needs no opinion about which fields myMeal stores. ``None`` reports
    the union of what the matched records happen to publish, which is useful
    for diagnostics and wrong for a panel: a nutrient no record mentions would
    simply not appear, rather than appearing as an explicit absence.
    """
    global _warned
    try:
        texts = [str(line).strip() for line in (lines or []) if str(line).strip()]
        if not texts:
            return None
        ds = _dataset(settings)
        if ds is None:
            return None

        import foodcore
        import foodcore.nutrition as fcn

        from . import food_resolve, units  # local: keeps this module import-light

        version = foodcore.rule_version("nutrition")
        recipe_lines = []
        for text in texts:
            parsed = units.parse_line(text)
            words = frozenset(re.split(r"[^a-z0-9-]+", text.lower()))
            used_as = _basis_used_as(words)
            canonical = food_resolve.match_key(parsed.get("rest") or text)
            composition = None
            if canonical:
                composition = _lookup_composition(
                    ds, canonical.strip().lower(),
                    frozenset(words & _STATE_WORDS), used_as, version,
                )
            recipe_lines.append(fcn.RecipeLine(
                label=text,
                edible_grams=_grams_outcome(text, parsed, version),
                composition=composition if composition is not None else fcn.Unresolved(
                    reason="no_composition",
                    detail=(
                        f"{text}: the reference dataset has no food this line "
                        "unambiguously names. This is not zero."
                    ),
                ),
                used_as=used_as,
            ))

        return fcn.compute_recipe(
            fcn.RecipeInput(label="", servings=servings or None, lines=recipe_lines),
            nutrients=tuple(nutrients) if nutrients else None,
        )
    except Exception as exc:  # noqa: BLE001 - nutrition must never break a request
        if not _warned:
            _warned = True
            log.warning(
                "foodcore nutrition failed (%s); myMeal will fall back to an AI "
                "estimate for the rest of this process", type(exc).__name__,
            )
        else:
            log.debug("foodcore nutrition failed (%s)", type(exc).__name__)
        return None


# ===========================================================================
# Recipe safety (Stage 3): allergen screening + dietary compatibility
#
# `foodcore.allergens` / `foodcore.dietary` are PURE RULE ENGINES — no dataset,
# no sqlite, no I/O. So unlike `grams_per` and `recipe_nutrition` above, nothing
# here is gated on `MYMEAL_FOODCORE_DATASET`: the rules ship inside the package,
# so screening works on a stock install with no operator setup at all.
#
# ---------------------------------------------------------------------------
# TWO LEXICONS, DELIBERATELY NOT RECONCILED. Do not "fix" this.
# ---------------------------------------------------------------------------
# `food_resolve.py` seeds `Food.allergens`; this seam screens the ingredient
# TEXT through foodcore. They disagree, on purpose, and the canonical instance
# is coconut:
#
#   food_resolve.py  "coconut": ("fruit", ())   -> no allergens
#   foodcore         "coconut milk"             -> tree_nuts: CONTAINS
#
# Both are right in their own frame. `food_resolve`'s question is "which
# material is this, and may a substring match cross into another material?"
# (ADR-0001: almond milk is not milk) — botany answers that, and a coconut is a
# drupe. foodcore's question is "what must a US label declare?" — and the FDA
# counts coconut as a tree nut.
#
# Merging them yields ONE list that is wrong for one of its two consumers: fold
# the FDA view into `Food.allergens` and the material-boundary rule starts
# treating coconut as a nut for substitution and canonicalisation; fold botany
# into foodcore and someone avoiding tree nuts is served a coconut curry.
#
# So: this module NEVER READS `Food.allergens`, and nothing here writes it.
# foodcore's verdicts are the labelling answer and the only thing this seam
# reports; `Food.allergens` stays exactly what it is, for exactly its own
# callers. See docs/food-intelligence-platform.md §3.2.
#
# ---------------------------------------------------------------------------
# AND: an empty `Food.allergens` is not "free from".
# ---------------------------------------------------------------------------
# `Food.allergens` is `[]` for everything a user typed, which means "nobody has
# said", not "contains nothing". That is the whole reason this seam exists, and
# it is why `[]` has no path to the wire from here: the four states come from
# foodcore, `NO_KNOWN_INGREDIENT_IDENTIFIED` is the closest one to "nothing
# found", and even that one says "(not a safety claim)" in its own `str()`.
#
# ---------------------------------------------------------------------------
# No boolean without a policy — kept, not routed around.
# ---------------------------------------------------------------------------
# foodcore makes `bool(verdict)` raise and gives `permitted_under(policy)` /
# `decide(policy)` no default. `RecipeSafety` below mirrors that (its own
# `__bool__` raises) and this module adds NO convenience predicate: there is no
# `is_safe`, no `free_of`, no `allergen_free`. A caller that wants a boolean
# reaches through to `safety.allergens.decide(policy)` and therefore has to name
# the policy, in code, where review can see it. `screening_policies()` hands the
# enums over so doing that never requires a second foodcore importer.
#
# Which allergens and which diets are screened is foodcore's own default set
# (`US_MAJOR_ALLERGENS`, `DIET_KEYS`), read from the library rather than
# restated here. A local copy of either list would be a second place for the
# policy to live, and the ruleset is versioned precisely so the answer may
# change — every verdict carries the version it was produced under.
# ===========================================================================


class ScreeningUnavailable(RuntimeError):
    """Screening could not run.

    A TYPED domain exception carrying a curated message with no upstream text
    in it, because "we cannot tell you" must never be rendered the same way as
    "nothing to report". The API turns it into a 503, not an empty panel.
    """


class NothingToScreen(ScreeningUnavailable):
    """There were no ingredient lines.

    Separate from its parent because it is not a malfunction: a recipe with no
    ingredients is a perfectly normal draft. It is still not a success — a panel
    reading "no allergens found" over zero screened lines is exactly the false
    clearance this seam exists to prevent — so the caller must handle it
    explicitly rather than receive an empty verdict list.
    """


@dataclass(frozen=True)
class SafetyLine:
    """One ingredient line to screen, as plain data.

    `text` is the line AS WRITTEN, not the resolved food name. foodcore's
    `normalize_text` keeps commas and parentheticals precisely because that is
    where allergen information hides ("margarine (contains milk)", "bread, may
    contain sesame"); handing it `food.name` would discard that, and would also
    launder the author's words through a canonicalisation that deliberately
    strips preparation. `optional` comes from `units.parse_line`, myMeal's
    existing parser, so the same text is not read a second time here.

    `components` is a compound line's declared contents — a linked sub-recipe's
    own rows. Not a convenience: foodcore treats a line WITH components as
    explained by them and stops charging the parent's text an opacity
    `unknown`, while a line with none is screened on its own words. That is
    what makes "1 batch Secret Sauce" honest in both directions — expanded it
    reports what the sauce really contains, unexpandable it reports `unknown`
    rather than vanishing.

    `text` is never blank, and the constructor enforces it. foodcore reads an
    empty string as a line it DID read and found nothing in, so a blank line
    silently contributes a clearance it has not earned — the one way this seam
    can manufacture the exact failure it exists to prevent. A caller with
    nothing to say must say something unscreenable instead.
    """

    text: str
    optional: bool = False
    components: tuple["SafetyLine", ...] = ()
    #: What foodcore reads in place of `text`, when that has to differ from
    #: what a person is shown. See `noted_lines`.
    read_as: str = ""
    #: A second reading of the line before it (of the parent, for a first
    #: component). It counts, and is reported as part of that line.
    again: bool = False

    def __post_init__(self) -> None:
        if not (self.text or "").strip():
            raise ValueError(
                "SafetyLine.text is blank. An unscreenable line must carry "
                "text that screens as `unknown`, never an empty string: "
                "foodcore reads '' as a line it read and matched nothing in, "
                "which is a clearance this line has not earned."
            )


@dataclass(frozen=True)
class RecipeSafety:
    """Both screenings for one recipe, plus the lines they ran over.

    Has no truth value, for the same reason `AllergenScreening` has none: the
    shortest wrong thing to write (`if safety:`) must fail loudly instead of
    meaning something plausible and incorrect.
    """

    allergens: object  # foodcore AllergenScreening
    diets: object      # foodcore DietaryScreening
    lines: tuple[SafetyLine, ...]

    def __bool__(self) -> bool:
        raise TypeError(
            "RecipeSafety has no truth value, on purpose: 'nothing found' is "
            "not 'safe'. Call safety.allergens.decide(policy) or "
            "safety.diets.decide(policy) with an explicit policy (STRICT "
            "excludes unknown; PREFERENCE does not)."
        )


def _safety_engines():
    """The two foodcore engines, or `ScreeningUnavailable`.

    Imported lazily and at the point of USE: `import foodcore` failing is a
    valid deployment of the rest of myMeal and must cost this panel rather than
    the app. Only the error's class name is logged — its message could carry a
    filesystem path.
    """
    try:
        import foodcore.allergens as fca
        import foodcore.dietary as fcd
    except Exception as exc:  # noqa: BLE001 - library absent is a valid deployment
        log.warning("foodcore allergen/dietary engines unavailable (%s)",
                    type(exc).__name__)
        raise ScreeningUnavailable(
            "Allergen and dietary screening is unavailable on this install."
        ) from None
    return fca, fcd


def screening_policies():
    """`(AvoidancePolicy, DietPolicy)`, so a future filter can name a policy
    without becoming a second foodcore importer. Raises `ScreeningUnavailable`
    when the engines are missing."""
    fca, fcd = _safety_engines()
    return fca.AvoidancePolicy, fcd.DietPolicy


def screen_lines(lines) -> RecipeSafety:
    """Screen ingredient lines for allergens and dietary compatibility.

    `lines` is an iterable of `SafetyLine` or plain strings; blank ones are
    dropped. Returns a `RecipeSafety`, or raises — it never returns a
    falsely-empty result. `NothingToScreen` when there was nothing to read,
    `ScreeningUnavailable` when the engines are absent or failed.

    Unlike everything above in this module, a failure here is NOT swallowed into
    a `None` that the caller renders as "no data". Grams and calories degrade to
    an older answer; "what does this contain" has no older answer to degrade to,
    so silence would be indistinguishable from a clean result.
    """
    fca, fcd = _safety_engines()
    rows = tuple(
        line if isinstance(line, SafetyLine) else SafetyLine(text=str(line))
        for line in (lines or [])
        if isinstance(line, SafetyLine) or str(line).strip()
    )
    if not rows:
        raise NothingToScreen(
            "This recipe has no ingredient lines, so there is nothing to screen."
        )

    def _ref(row: SafetyLine):
        return fca.IngredientRef(
            text=row.read_as or row.text, optional=row.optional,
            components=tuple(_ref(c) for c in row.components),
        )

    try:
        # Inside the guard, not above it: building the refs is already a call
        # into the library, and a test that exploded on attribute access found
        # this escaping as a raw RuntimeError.
        refs = [_ref(r) for r in rows]
        # foodcore's own defaults for both sets — see the note above on why this
        # module keeps no copy of either list.
        allergens = fca.screen(refs, fca.SensitivityProfile.us_major_allergens())
        diets = fcd.screen_diets(refs)
    except Exception as exc:  # noqa: BLE001 - never echo the engine's own text
        log.warning("foodcore screening failed (%s)", type(exc).__name__)
        raise ScreeningUnavailable(
            "Allergen and dietary screening could not be completed for this "
            "recipe."
        ) from None
    labels = list(_labels(rows))
    # (A line that is written like a second reading of another keeps its name.)
    shown = {read: label for read, label, again in reversed(labels) if again}
    shown.update((read, label) for read, label, again in labels if not again)
    allergens, diets = (
        replace(screening, verdicts=tuple(
            replace(v, evidence=tuple(
                replace(e, ingredient=shown.get(e.ingredient, e.ingredient))
                for e in v.evidence)) for v in screening.verdicts))
        for screening in (allergens, diets))
    coverage = []
    for read, (_, label, again) in zip(allergens.coverage, labels, strict=True):
        if again:
            read, was = coverage.pop(), read
            read = replace(read, **{field: tuple(dict.fromkeys(
                (*getattr(read, field), *getattr(was, field))))
                for field in ("recognised", "unscreened")})
        coverage.append(replace(read, ingredient=label))
    return RecipeSafety(
        allergens=replace(allergens, coverage=tuple(coverage)), diets=diets,
        lines=rows)


def _labels(rows, read: str = "", shown: str = "", parent: str = ""):
    """(foodcore's label, the one to show, whether it is a second reading) of
    every line, nested and in the order foodcore has them:
    "stock → 1 onion"."""
    line = parent
    for row in rows:
        if not row.again:
            line = shown + row.text
        label = read + (row.read_as or row.text)
        yield label, line, row.again
        yield from _labels(row.components, f"{label} → ", f"{line} → ", line)


#: Of both engines, the most careful last.
_CAREFUL = ("no_known_ingredient_identified", "no_conflict_identified",
            "unknown", "uncertain", "may_contain", "incompatible", "contains")
_UNKNOWN, _FINDING = 2, 3

#: A note that is a claim and nothing else: "gluten-free", "certified vegan".
#: Not "not gluten-free", nor "use oil for a vegan version".
_CLAIM = (r"(?:vegan|(?:gluten|wheat|dairy|milk|lactose|(?:tree )?nut|peanut|egg"
          r"|soya?|fish|shellfish|sesame)[- ]free)")
_IS_A_CLAIM_RE = re.compile(
    rf"(?:(?:certified|labelled|labeled) )?{_CLAIM}"
    rf"(?:(?:, | and | & |, and ){_CLAIM})*(?: certified)?", re.IGNORECASE)


def screening_rules() -> tuple:
    """Everything but the lines that an answer depends on. An answer that is
    kept is kept under this, so none outlives the rules that gave it."""
    fca, _ = _safety_engines()
    import foodcore
    from foodcore import rules

    return (screen_lines, foodcore.__version__, rules.allergen_ruleset().version,
            rules.dietary_ruleset().version,
            fca.SensitivityProfile.us_major_allergens())


def _answers(text: str, optional: bool = False) -> dict[str, int]:
    """How careful the answer is for every allergen and diet of one line."""
    return _answers_under(screening_rules(), text, optional)


@lru_cache(maxsize=8192)
def _answers_under(rules: tuple, text: str, optional: bool) -> dict[str, int]:
    safety = screen_lines([SafetyLine(text=text, optional=optional)])
    return {key: _CAREFUL.index(state.value) for key, state in (
        *((v.allergen, v.state) for v in safety.allergens.verdicts),
        *((v.diet, v.state) for v in safety.diets.verdicts))}


def note_names_nothing(note: str) -> bool:
    """Whether all foodcore has to say of `note` on its own is that it names no
    food: "chopped". Not of one with words it could not read."""
    return _names_nothing_under(screening_rules(), note)


@lru_cache(maxsize=8192)
def _names_nothing_under(rules: tuple, note: str) -> bool:
    (read,) = screen_lines([note]).allergens.coverage
    return read.unscreened == ("unrecognised: no food is named",)


def _said_in(note: str, text: str) -> bool:
    """A single word counts as said only between the line's own punctuation:
    "milk" beside "1 cup coconut milk" is another food, "sifted" beside "flour,
    sifted" is not."""
    edge = (r"(?<!\w)", r"(?!\w)") if " " in note else (
        r"(?:^|[,;()\[\]–—])\s*", r"\s*(?:$|[.,;()\[\]–—])")
    return bool(re.search(edge[0] + re.escape(note) + edge[1],
                          text, re.IGNORECASE))


def noted_lines(text: str, note: str, optional: bool = False,
                components: tuple[SafetyLine, ...] = ()) -> tuple[SafetyLine, ...]:
    """The line `text` and the `note` kept beside it, as what to screen.

    A note may add a finding, or make one uncertain. It never clears what the
    line alone has and is never cleared by the line. Foodcore reads across a
    comma, so "butter, beans" is a bean and "1 cup rice, milk" is rice milk;
    across ", with " it does not. That is its present behaviour and no promise,
    so the answers are compared, and whichever half lost something is read once
    more by itself.

    The web editor writes the note into the line as well, so whether the line
    says it decides only whether it is shown again. Such a line was typed, and
    is read, as a whole; of the note alone only a finding is then added, for
    "plain" is no warning beside "flour, plain". Only a note that is a claim
    and nothing else makes "contains" a "may contain".

    A line with `components` is one linked to a recipe. Foodcore does not ask
    whether it could read such a line, so a note is a component of its own."""
    # (Each line of a note is a note: "coconut", "milk" is not coconut milk.
    # And a gap stays one: "rice  milk" is two foods, "rice milk" is one.)
    notes = [part for part in (
        line.strip("\t ,;.()") for line in note.splitlines())
        if part]
    whole = SafetyLine(text=text, optional=optional, components=components)
    if not notes:
        return (whole,)
    unsaid = [part for part in notes if not _said_in(part, text)]
    own = text.rstrip("\t ,;.")
    for part in reversed(notes):
        if own.lower().endswith(f", {part.lower()}"):
            own = own[:-len(part) - 2].rstrip("\t ,;.") or own
    shown = ", ".join((text, *unsaid))
    claim = _IS_A_CLAIM_RE.fullmatch(", ".join(notes))
    apart = ", with ".join((own, *notes))

    def lost(answers, half, least):
        found = _answers(half, optional)
        return any(level >= least and level > answers[key] and not (
            claim and answers[key] >= _FINDING) for key, level in found.items())

    def missing(read):
        """What reading the line as `read` loses."""
        answers = _answers(read, optional)
        return [half for half, least in (
            (own, _FINDING if components or (
                not unsaid and note_names_nothing(own)) else _UNKNOWN),
            *((part, _FINDING if components or part not in unsaid
               else _UNKNOWN) for part in notes
              if not note_names_nothing(part))) if lost(answers, half, least)]

    if components:
        return (replace(whole, components=(
            *(SafetyLine(text=text, read_as=half, optional=optional, again=True)
              for half in missing(text) if half not in unsaid),
            *components,
            *(SafetyLine(text=part) for part in unsaid
              if not note_names_nothing(part)))),)
    read = apart
    if not unsaid:
        typed = _answers(text, optional)
        # Read apart, a line must not warn of what it does not as it was typed.
        if missing(apart) or any(
                level == _UNKNOWN > typed[key]
                for key, level in _answers(apart, optional).items()):
            read = text
    return (SafetyLine(text=shown, read_as=read, optional=optional),
            *(SafetyLine(text=shown, read_as=half, optional=optional, again=True)
              for half in missing(read)))
