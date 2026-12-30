"""Learned unit→weight conversions: look one up, remember it, show where it came from.

``services.units`` ships densities for volume units of common foods. It cannot
ship a weight for a *count* unit — there is no honest gram value for "a clove" —
but plenty of specific pairs do have a real, well-known answer: a stick of butter
is 113 g, a standard can of tomatoes is 400 g. When a recipe needs one of those
and the app does not know it, this module asks the web once and remembers the
answer.

The rules, in priority order:

1. **Built-in physics always wins.** ``units.to_grams`` consults this module only
   after its own weight and density tables — and, when an operator has imported
   one, after the foodcore reference dataset — so a looked-up number can never
   override a shipped or measured one.
2. **A pending conversion is never used in a calculation.** Below the confidence
   threshold it is stored for review and treated as if it did not exist.
3. **Provenance is recorded, always.** ``source`` and ``source_url`` are what let
   the UI say "≈113 g (from the web)" rather than presenting a number the app
   found on the internet as though it shipped with one.
4. **The lookup never runs on a read path.** ``resolver()`` — used by rendering —
   only reads the cache. ``learn()`` is called explicitly, during import, and
   ``find()`` when somebody asks a recipe for its weights.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta
from urllib.parse import urlparse

from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import Setting
from ..models.unit_conversion import UnitConversion
from . import food_resolve, units, websearch

_LOGGER = logging.getLogger("mymeal.conversions")

# A lookup is worth doing for a handful of unfamiliar units in one import, not
# for every line of a badly-scraped 60-ingredient page.
MAX_LOOKUPS_PER_IMPORT = 5

# Sanity bounds on a per-unit weight. Below this is a rounding artefact ("0 g"),
# above it the model or page is talking about a case or a sack, not an
# ingredient. Either way, storing it would produce nonsense weights forever.
MIN_GRAMS = 0.1
MAX_GRAMS = 5000.0

# The model columns. Clamped at the write site because an over-long value is a
# DataError on PostgreSQL (SQLite silently accepts it, which is exactly why this
# was invisible in the tests) and a failed flush poisons the whole session.
MAX_UNIT_CHARS = 40
MAX_TERM_CHARS = 120

# "113 g", "113g", "113 grams", "approximately 400 g". Deliberately grams only:
# accepting ounces here would mean trusting our own unit inference about a
# sentence we did not write, on top of trusting the sentence.
_GRAMS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:g\b|grams?\b)", re.IGNORECASE)


def _safe_source_url(raw) -> str:
    """Keep a search result's URL only if it is http(s).

    This value comes from an external search API and is rendered as an href, so
    a ``javascript:`` or ``data:`` address would become a click target. Validated
    where it is STORED as well as where it is used — an allowlist, so anything
    invented later is rejected by not being on it.
    """
    value = str(raw or "").strip()[:1024]
    try:
        scheme = urlparse(value).scheme.lower()
    except ValueError:
        return ""
    return value if scheme in ("http", "https") else ""


# Moved to food_resolve.PREPARATION_WORDS so units._density_for keys the same
# way; re-exported because this name is the documented one.
_NOISE = food_resolve.PREPARATION_WORDS


def food_term(text: str) -> str:
    """Reduce an ingredient's food text to a stable cache key.

    "unsalted butter, softened" and "butter (softened)" must hit the same row, or
    the cache never hits and every recipe pays for another lookup.
    """
    # Everything after a comma is preparation, not identity.
    head = str(text or "").split(",")[0]
    return food_resolve.match_key(head)[:MAX_TERM_CHARS]


# What was done to a food changes what fits in a cup, though not what food it is.
# food_term leaves these out, so "dried basil" and "fresh basil" shared one weight.
_FORMS = frozenset(
    "ground powdered crushed chopped diced minced sliced slivered flaked shredded grated "
    "crumbled mashed pureed whole fresh dried frozen cooked raw toasted popped puffed "
    "melted packed sifted".split())


def weight_term(unit: str, food: str) -> str:
    """The key a weight is kept under: the food, and for a volume its form too."""
    term = food_term(food)
    if not term or units.dimension(unit) != "volume":
        return term
    has = set(term.split())
    forms = {w for w in re.findall(r"[a-z]+", str(food).lower()) if w in _FORMS}
    return " ".join([*sorted(forms - has), term])[:MAX_TERM_CHARS]


def _kept(group_id, unit: str, term: str, **only) -> UnitConversion | None:
    """The row for this pair. For a volume a row in another volume unit will do."""
    same = db.session.query(UnitConversion).filter_by(
        group_id=group_id, food_term=term, **only)
    row = same.filter_by(unit=unit).first()
    if row is None and unit in units._VOLUME_ML:
        row = (same.filter(UnitConversion.unit.in_(list(units._VOLUME_ML)))
               .order_by(UnitConversion.unit).first())
    return row


def _threshold() -> float:
    from flask import current_app
    return float(current_app.config.get("AI_CONFIDENCE_THRESHOLD", 0.8))


def resolver(group_id: str | None):
    """A ``(unit, food) -> grams_per_unit | None`` callable over the cache.

    Read-only and confirmed-only: passed into ``units.to_grams`` on render paths,
    where it must never trigger a network call and must never surface a value a
    human has not accepted.
    """
    cache: dict[tuple[str, str], float | None] = {}

    def lookup(unit: str | None, food: str) -> float | None:
        if not unit:
            return None
        key = (unit, weight_term(unit, food))
        if not key[1]:
            return None
        if key in cache:
            return cache[key]
        row = _kept(group_id, *key, status="confirmed")
        cache[key] = row.grams_per_unit if row else None
        if row and row.unit != unit:
            cache[key] *= units._VOLUME_ML[unit] / units._VOLUME_ML[row.unit]
        return cache[key]

    return lookup


# Phrases that mean the number belongs to a nutrition panel or a pack label, not
# to the question we asked. "Serving size 100 g. A stick of butter is 113 g"
# otherwise answers 100 — the first number in the snippet is frequently not its
# answer, which is how a plausible-looking wrong weight gets learned.
_NOT_THE_ANSWER = (
    "serving size", "per serving", "servings per", "nutrition", "calories",
    "net weight", "daily value", "per 100",
)


def parse_grams(text: str) -> float | None:
    """The gram figure a search snippet is asserting, or None.

    Figures introduced by nutrition-panel language are skipped; of what remains
    the first is taken, since a snippet leads with its answer.
    """
    haystack = text or ""
    for match in _GRAMS_RE.finditer(haystack):
        try:
            value = float(match.group(1))
        except ValueError:
            continue
        if not MIN_GRAMS <= value <= MAX_GRAMS:
            continue
        # Look back a short way for what introduced this number.
        lead = haystack[max(0, match.start() - 40):match.start()].lower()
        if any(phrase in lead for phrase in _NOT_THE_ANSWER):
            continue
        return value
    return None


def learn(unit: str, food: str, group_id: str | None, *, settings=None) -> UnitConversion | None:
    """Look a conversion up on the web and cache it. Returns None on any failure.

    Fail-open like everything else in this path: no search key, no results, no
    number in the results, an implausible number — all of them mean the app
    carries on without a weight for that line, which is exactly today's
    behaviour.
    """
    canonical = units.canonical_unit(unit)
    term = weight_term(canonical, food)
    if not canonical or not term:
        return None

    existing = db.session.query(UnitConversion).filter_by(
        group_id=group_id, unit=canonical, food_term=term,
    ).first()
    # Already known — including a pending row. Asking again would spend a search
    # to re-derive an answer a human has already been asked to review.
    if existing:
        return existing

    if not websearch.enabled(settings):
        return None

    query = f"how many grams is 1 {canonical} of {term}"
    results = websearch.web_search(query, max_results=3, settings=settings)
    if not results:
        return None

    # Agreement across independent pages is the only confidence signal available
    # here, and it is a real one: two sites saying 113 g is meaningfully better
    # evidence than one saying it.
    answers: list[tuple[float, str]] = []
    for result in results[:3]:
        grams = parse_grams(f"{result.get('title', '')} {result.get('content', '')}")
        if grams is not None:
            answers.append((grams, _safe_source_url(result.get("url"))))
    if not answers:
        return None

    best, url = answers[0]
    # Within 10% counts as agreement — sources round differently (113 vs 115 g
    # for a stick of butter) and treating that as disagreement would reject the
    # answers that are actually right. Counted by DISTINCT HOST: two syndications
    # of one article, or two pages from one site, are one source agreeing with
    # itself, and letting that auto-confirm was the weakest link in this gate.
    hosts = {urlparse(u).netloc.lower() for grams, u in answers
             if abs(grams - best) <= best * 0.1 and u}
    # Deliberately below the 0.8 default threshold at two hosts: corroboration
    # earns review, not automatic trust. Three independent hosts saying the same
    # number is the bar for using it without a human.
    confidence = {0: 0.4, 1: 0.5, 2: 0.7}.get(len(hosts), 0.95)

    row = UnitConversion(
        unit=canonical[:MAX_UNIT_CHARS], food_term=term, grams_per_unit=best,
        source="web", source_url=url, confidence=confidence,
        status="confirmed" if confidence >= _threshold() else "pending",
        group_id=group_id,
    )
    db.session.add(row)
    # flush(), not commit() — the request owns the single commit, so a failure
    # later in the import rolls this back with everything else.
    db.session.flush()
    _LOGGER.info("learned conversion: 1 %s %s = %sg (%s, %s)",
                 canonical, term, best, row.status, confidence)
    return row


# --- Finding one for a recipe that is open ------------------------------------

_MISSES = "weight_misses"       # Setting key: {"unit|food": the day it was not found}
_ASK_AGAIN = timedelta(days=30)
_MISSES_KEPT = 200


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if MIN_GRAMS <= value <= MAX_GRAMS else None     # not NaN either


def _from_edibl(unit: str, name: str) -> tuple[tuple[float, str] | None, str]:
    """``((grams for one volume unit, source url) or None, why not)`` from Edibl's
    lookup. ``why``: "not_found" when it looked, "busy", "no_search" when no Edibl is
    connected, else "failed"."""
    from .edibl import EdiblClient

    client = EdiblClient.from_settings()
    if not client.configured:
        return None, "no_search"
    got = client.look_up_food(name)
    if not got.get("ok"):
        return None, "busy" if got.get("status") == 429 else "failed"
    data = got.get("data")
    if not isinstance(data, dict):
        return None, "failed"

    def rows(key):
        found = data.get(key)
        return [r for r in found if isinstance(r, dict)] if isinstance(found, list) else []

    answers = []
    for r in rows("measures"):
        size = units._VOLUME_ML.get(str(r.get("unit")))
        amount, grams = r.get("amount"), _number(r.get("grams"))
        # A figure Edibl has a doubt about is for its own form, which shows the doubt
        # and the sentence. There is no room for either here, so it is left out.
        if (size and grams and not r.get("caution") and isinstance(amount, (int, float))
                and 0 < amount <= 1000):
            grams = _number(grams / (amount * size) * units._VOLUME_ML[unit])
            if grams:       # the same measure first: a cup from a spoon is rougher
                answers.append((r.get("unit") != unit, grams, r))
    if answers:
        _, grams, row = min(answers, key=lambda a: a[0])
        ids = row.get("sources") if isinstance(row.get("sources"), list) else []
        url = next((s.get("url") for s in rows("sources") if s.get("id") in ids[:1]), "")
        return (round(grams, 2), _safe_source_url(url)), ""
    status = data.get("status") if isinstance(data.get("status"), dict) else {}
    web = status.get("web") if isinstance(status.get("web"), dict) else {}
    # "empty" and "partial" looked; "skipped" and "failed" never got an answer.
    return None, "not_found" if web.get("status") in ("ok", "empty", "partial") else "failed"


def _misses(group_id) -> tuple[Setting | None, dict]:
    row = db.session.query(Setting).filter_by(group_id=group_id, key=_MISSES).first()
    try:
        kept = json.loads(row.value) if row else {}
    except ValueError:
        kept = {}
    return row, kept if isinstance(kept, dict) else {}


def remember_miss(group_id, unit: str, term: str) -> None:
    """Do not search for this pair by itself for a month."""
    key = f"{unit}|{term}"
    row, kept = _misses(group_id)
    kept.pop(key, None)
    kept[key] = date.today().isoformat()
    value = json.dumps(dict(list(kept.items())[-_MISSES_KEPT:]))
    if row:
        row.value = value
    else:
        db.session.add(Setting(group_id=group_id, key=_MISSES, value=value))


def known(unit: str, food: str, group_id) -> UnitConversion | None:
    """What was found before for this pair, whether it is in use yet or not."""
    return _kept(group_id, unit, weight_term(unit, food))


def find(unit: str, food: str, group_id, *, again=False) -> tuple[UnitConversion | None, str]:
    """Look one weight up: Edibl first, which searches with the household's own AI
    provider, then this app's web search. Commits. ``(row or None, why not)``.

    What it finds waits for a person, like every number off the web. A pair nobody
    had an answer for is not asked again for a month: each search can cost money."""
    term = weight_term(unit, food)
    if not term:
        return None, "not_found"
    if row := known(unit, food, group_id):
        return row, ""
    since = (date.today() - _ASK_AGAIN).isoformat()
    if not again and str(_misses(group_id)[1].get(f"{unit}|{term}", "")) > since:
        return None, "not_found"

    db.session.commit()         # nothing held open while others are asked
    answer, why = _from_edibl(unit, term)
    looked = why == "not_found"
    try:
        if answer:
            row = UnitConversion(
                unit=unit, food_term=term, grams_per_unit=answer[0],
                source="web" if answer[1] else "edibl", source_url=answer[1],
                confidence=0.7, status="pending", group_id=group_id)
            db.session.add(row)
        elif websearch.enabled():
            row = learn(unit, food, group_id)
            if row:         # agreeing pages or not, a person decides
                row.status = "pending"
            # Its search answers a failure and an empty page alike, so only Edibl's
            # "nothing" is remembered.
            why = "not_found"
        if row is None and looked:
            remember_miss(group_id, unit, term)
        db.session.commit()
    except IntegrityError:      # the same pair, asked twice at once
        db.session.rollback()
        row = known(unit, food, group_id)
    return row, "" if row else why


def learn_for_lines(displays: list[str], group_id: str | None, *, settings=None) -> int:
    """Look up conversions for the unit+food pairs these lines actually use.

    Bounded by :data:`MAX_LOOKUPS_PER_IMPORT` and only for pairs the built-in
    tables cannot already answer — so a recipe written in grams and cups costs
    nothing. Returns how many rows were created.
    """
    wanted: list[tuple[str, str]] = []
    seen = set()
    for display in displays or []:
        parsed = units.parse_line(display or "")
        if not parsed["unit"] or parsed["qty"] is None:
            continue
        # A pair the shipped tables already answer needs no lookup.
        if units.to_grams(display) is not None:
            continue
        term = weight_term(parsed["unit"], parsed["rest"])
        key = (parsed["unit"], term)
        if not term or key in seen:
            continue
        seen.add(key)
        wanted.append(key)

    learned = 0
    for unit, term in wanted[:MAX_LOOKUPS_PER_IMPORT]:
        try:
            # Skip pairs already known, rather than calling learn() and
            # discarding the cache hit: that counted a hit as a creation, so a
            # re-import of a recipe the app already understood fired a pointless
            # commit and reported work it had not done.
            known = db.session.query(UnitConversion.id).filter_by(
                group_id=group_id, unit=unit, food_term=term).first()
            if known:
                continue
            if learn(unit, term, group_id, settings=settings) is not None:
                learned += 1
        except Exception as exc:  # noqa: BLE001 - never fail an import for this
            # A failed flush leaves the connection in an aborted transaction on
            # PostgreSQL; without this the caller's next statement dies with
            # InFailedSqlTransaction and the user is told the import failed
            # after their recipe was already saved.
            db.session.rollback()
            _LOGGER.warning("conversion lookup failed for %s/%s: %s",
                            unit, term, exc)
    return learned
