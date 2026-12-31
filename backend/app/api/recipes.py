import json
import os
import re
import threading
import uuid
import secrets
from collections import OrderedDict
from types import SimpleNamespace
from urllib.parse import urljoin

import httpx
from flask import Blueprint, request, jsonify, abort, current_app, send_file
from sqlalchemy.orm import selectinload

from werkzeug.utils import safe_join

from ..extensions import db, limiter
from ..services import videos
from ..models.base import utcnow
from ..models import RecipeVideo, Recipe, RecipeIngredient, RecipeStep, Category, Tag, Unit, Food
from ..auth import login_required, current_group
from ..schemas.serializers import iso, recipe_media_out, recipe_out, recipe_summary
from ..services import recipe_resolve
from ..utils import unique_slug

bp = Blueprint("recipes", __name__)

#: RecipeIngredient.note's column width.
_NOTE_LEN = 512
_DISPLAY_LEN = 1000
#: No amount anybody types is this long.
_QUANTITY_LEN = 512
_IMAGE_EXTS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
MAX_INGREDIENT_ROWS = 200  # cap rows so a payload can't spawn unbounded Unit/Food


# Everything recipe_out traverses, eager-loaded so serializing a recipe is a
# handful of queries instead of one-per-ingredient (food/unit/refRecipe) N+1s.
def _recipe_load_opts():
    return (
        selectinload(Recipe.ingredients).selectinload(RecipeIngredient.food),
        selectinload(Recipe.ingredients).selectinload(RecipeIngredient.unit),
        selectinload(Recipe.ingredients).selectinload(RecipeIngredient.ref_recipe),
        selectinload(Recipe.steps),
        selectinload(Recipe.videos),
        selectinload(Recipe.tags),
        selectinload(Recipe.categories),
    )


def _get(recipe_id) -> Recipe:
    recipe = (db.session.query(Recipe)
              .options(*_recipe_load_opts())
              .filter_by(id=recipe_id).first())
    if not recipe or recipe.group_id != current_group().id:
        abort(404)
    return recipe


def _get_by_id_or_slug(ident, extra_opts=()) -> Recipe:
    """`extra_opts` chains further eager-loads for a caller that traverses more
    of the graph than `recipe_out` does — the component tree, say. Passed here
    rather than left to lazy loading so the expansion is one query set and not
    one query per component row."""
    gid = current_group().id
    opts = (*_recipe_load_opts(), *extra_opts)
    recipe = (db.session.query(Recipe)
              .options(*opts)
              .filter_by(id=ident).first())
    if recipe and recipe.group_id == gid:
        return recipe
    recipe = (db.session.query(Recipe)
              .options(*opts)
              .filter_by(group_id=gid, slug=ident).first())
    if not recipe:
        abort(404)
    return recipe


def _find_or_create(model, gid: str, name: str):
    """Find (case-insensitively) or create a group-scoped ``model`` by name."""
    name = (name or "").strip()
    if not name:
        return None
    obj = (
        db.session.query(model)
        .filter(model.group_id == gid, db.func.lower(model.name) == name.lower())
        .first()
    )
    if not obj:
        obj = model(name=name, group_id=gid)
        db.session.add(obj)
        db.session.flush()
    return obj.id


def _find_or_create_unit(gid: str, name: str):
    return _find_or_create(Unit, gid, name)


class _FoodCache:
    """The group's foods, loaded ONCE per recipe save.

    ``_find_or_create_food`` used to run a full ``query(Food).filter(group_id)``
    AND fold every food's terms once PER ingredient row — O(rows × foods), a
    measured ~23 s save on a large catalog and a worker-exhaustion vector. This
    loads them once and answers exact-name and folded-term lookups in memory.

    A food created for an EARLIER row is appended (``add``), so a name repeated
    within one save resolves to the row the first occurrence created rather than
    spawning a duplicate — the correctness property the per-row re-query used to
    give for free.
    """

    def __init__(self, gid: str):
        from ..services import food_resolve
        self._fr = food_resolve
        self._by_exact: dict = {}          # lower(name) -> Food
        self._by_term: dict = {}           # folded term -> Food (first wins)
        for food in db.session.query(Food).filter_by(group_id=gid).all():
            self._add(food)

    def _add(self, food) -> None:
        self._by_exact.setdefault((food.name or "").lower(), food)
        for t in [food.name] + self._fr.aliases_of(food):
            key = self._fr.fold(self._fr.normalize_text(t))
            if key:
                self._by_term.setdefault(key, food)

    def exact(self, raw: str):
        return self._by_exact.get(raw.lower())

    def by_term(self, folded: str):
        return self._by_term.get(folded)

    def add(self, food) -> None:
        self._add(food)


def _find_or_create_food(gid: str, name: str, cache: "_FoodCache | None" = None):
    """Resolve a free-text food name to a Food id, and the variety split off it.

    Returns ``(food_id, qualifier)``.

    Order matters, and it is chosen so nothing existing churns:

    1. An exact (case-insensitive) match on what the caller typed wins. A
       household that already has a Food called "Vietnamese cinnamon" keeps
       using it — this change must not orphan rows people curated by hand.
    2. Otherwise the name is split by services.food_resolve, and an existing
       Food matching the CANONICAL half is used, carrying the variety back as
       the qualifier.
    3. Otherwise a Food is created under the canonical name — "cinnamon", not
       "Vietnamese cinnamon" — which is the whole point: one row per real
       ingredient, the variety on the line.

    ``cache`` is the per-save :class:`_FoodCache`; passing None builds a
    throwaway one (single-lookup callers). The two-pass ORDER below is
    load-bearing: a household's own name/alias (what they TYPED) beats anything
    the lexicon infers — "Chinese parsley" is coriander, but "chinese" is also a
    nationality qualifier, so the split alone would strand them on a new
    "parsley" row.
    """
    from ..services import food_resolve

    raw = (name or "").strip()
    if not raw:
        return None, ""
    if cache is None:
        cache = _FoodCache(gid)

    exact = cache.exact(raw)
    if exact:
        return exact.id, ""

    canonical, qualifier, _why = food_resolve.normalize(raw)
    canonical = canonical or raw

    typed = food_resolve.fold(food_resolve.normalize_text(raw))
    hit = cache.by_term(typed)
    if hit:
        return hit.id, ""          # matched what they typed; nothing split off

    wanted = food_resolve.fold(food_resolve.normalize_text(canonical))
    hit = cache.by_term(wanted)
    if hit:
        return hit.id, qualifier

    food = Food(name=canonical[:255], group_id=gid)
    # Stamp what we know about it, so this household's own rows can take part in
    # the material-boundary guard rather than only the shipped seed list.
    seeded = food_resolve.SEED_FOODS.get(canonical)
    if seeded:
        food.classification, food.allergens = seeded[0], list(seeded[1])
    db.session.add(food)
    db.session.flush()
    cache.add(food)                # visible to later rows in the same save
    return food.id, qualifier


def _owned_id(gid: str, model, raw):
    """Return ``raw`` only if it names a row of ``model`` in this group, else None.

    The tenancy check for a caller-supplied foodId/unitId — an id that belongs
    to another group (or doesn't exist) is dropped rather than linked, so it can
    never be read back through the serializer.
    """
    if not raw:
        return None
    rid = str(raw)
    exists = db.session.query(model.id).filter_by(id=rid, group_id=gid).first()
    return rid if exists else None


#: A line that opens with an amount in words: "a pinch of salt".
_WORDED_AMOUNT_RE = re.compile(
    r"(?:an?|one|two|three|four|five|six|half|some)\b", re.IGNORECASE)
#: An amount box holding words about the use, not an amount: "to taste".
_NO_AMOUNT_RE = re.compile(r"(?:to|as|for|or|plus|if)\b|optional\b",
                           re.IGNORECASE)


def _say_quantity(row: dict, display: str, index: int) -> str:
    """`display`, saying the quantity `row` was sent with as text.

    Only a number fits in the quantity column. A string that is anything more
    ("2 dozen", "2-3", "three", "1.000") is kept where every other word of the
    line is kept: in the line. With the rest of it dropped the row would read
    as two eggs, or as eggs with no amount at all. A line that says it already
    — the editor composes one that does — is left as it is, so saving it again
    changes nothing.

    In front of the food, where an amount stands; behind a line that opens with
    an amount of its own, where the two can be seen to disagree.

    A line with no room for it refuses the save: an amount is not something to
    lose quietly.
    """
    from ..services import units

    given = row.get("quantity")
    text = given.strip() if isinstance(given, str) else ""
    # Before anything parses it: what cannot be kept is not worth reading, and
    # the parser is not built for a megabyte.
    if len(text) > _QUANTITY_LEN:
        _refuse_quantity(index)
    if not text or units.is_plain_number(text) or re.search(
            rf"(?<!\w){re.escape(text)}(?!\w)", display, re.IGNORECASE):
        return display
    # (A row with no line is read from its fields, so the line has to hold them.)
    display = display or " ".join(
        str(row.get(part) or "") for part in ("unit", "food")).strip()
    behind = (_NO_AMOUNT_RE.match(text) or _WORDED_AMOUNT_RE.match(display)
              or units.parse_line(display)["qty"] is not None)
    display = (f"{display}, {text}" if behind and display
               else f"{text} {display}".strip())
    if len(display) > _DISPLAY_LEN:
        _refuse_quantity(index)
    return display


def _refuse_quantity(index: int):
    refusal = jsonify({"error": (
        f"Ingredient {index + 1}: the amount is too long to keep. "
        "Shorten it, or write it as a number.")})
    refusal.status_code = 422
    abort(refusal)


def _set_ingredients(recipe: Recipe, rows):
    """Replace a recipe's ingredient lines with ``rows`` (list of dicts).

    When a row isn't already structured (no explicit quantity/unit), parse its
    free-text ``display`` into quantity + unit — the Mealie-style structured
    ingredient — so scaling and shopping-list consolidation work. ``display``
    stays the human source of truth; the parse is best-effort (may be partial).
    """
    from ..services import units

    recipe.ingredients.clear()
    gid = recipe.group_id
    # Load the group's foods ONCE for the whole save, not once per ingredient
    # (that was an O(rows × foods) ~23 s worker-hog on a large catalog).
    food_cache = _FoodCache(gid)
    # Cap rows + clamp names so a large/adversarial payload can't spawn thousands
    # of Unit/Food rows or overflow their columns (Unit.name 120, Food.name 255)
    # — a raw string from the AI parser would otherwise 500 on Postgres.
    for i, row in enumerate((rows or [])[:MAX_INGREDIENT_ROWS]):
        display = str(row.get("display", ""))[:_DISPLAY_LEN]
        qty = row.get("quantity")
        food_text = str(row.get("food") or "").strip()
        if not display and not row.get("foodId") and (
                "," in food_text or food_text != " ".join(food_text.split())):
            # A food's name keeps neither, so "rice, milk" would be saved as
            # rice and "rice  milk" as rice milk. The line keeps both.
            amount = units.format_qty(qty) if isinstance(qty, (int, float)) \
                and qty > 0 else str(qty or "").strip()
            display = " ".join(x for x in (
                amount, str(row.get("unit") or "").strip(), food_text) if x)[:_DISPLAY_LEN]
        # The author declared this line to be PROSE ("a good knob of butter, for
        # finishing"). Every catalog write below is skipped for it, because
        # find-or-creating that line would put the whole sentence in the shared
        # Food catalog and then in every ingredient autocomplete in the app.
        #
        # Read from the payload, never inferred from an empty food/unit:
        # emptiness already means "an importer could not structure this line",
        # and the editor deliberately re-parses THOSE into tidy rows. Deriving
        # the flag would merge the two states and silently end that re-parse.
        free_text = bool(row.get("freeText"))
        # A caller-supplied foodId/unitId must belong to THIS group, exactly
        # like refRecipeId below. Without the scope check, group A could
        # reference group B's Food/Unit by id and read its name/description/
        # aliases back through food_out — a cross-tenant disclosure. Unknown or
        # cross-group ids drop to None (the row falls back to its free-text
        # food/unit name, or none).
        unit_id = None if free_text else _owned_id(gid, Unit, row.get("unitId"))
        food_id = None if free_text else _owned_id(gid, Food, row.get("foodId"))
        # A row may LINK another recipe as a component. Validate it belongs to
        # this group and isn't the recipe itself; when set, it replaces the food
        # (a component references a recipe, not a Food).
        ref_recipe_id = None
        raw_ref = row.get("refRecipeId")
        if raw_ref and str(raw_ref) != recipe.id:
            exists = db.session.query(Recipe.id).filter_by(
                id=str(raw_ref), group_id=gid).first()
            if exists:
                ref_recipe_id = str(raw_ref)
        # A component references a recipe, so there is no prose for it to be.
        # Every reader already gives the component the precedence — the editor
        # renders it as a component row and the toggle isn't offered there — so
        # enforce that here rather than storing a combination no UI can express
        # and letting the next save silently resolve it.
        free_text = free_text and not ref_recipe_id
        # Structured unit/food NAMES (e.g. from the AI ingredient parser) win.
        if not free_text and not unit_id and row.get("unit"):
            name = (units.canonical_unit(row["unit"]) or str(row["unit"]))[:120]
            unit_id = _find_or_create_unit(gid, name)
        # An explicit qualifier from the caller (the import confirmation step)
        # always wins; otherwise take whatever the split produced.
        qualifier = str(row.get("qualifier") or "")[:120]
        if not free_text and not ref_recipe_id and not food_id and row.get("food"):
            food_id, split_qualifier = _find_or_create_food(
                gid, str(row["food"])[:255], food_cache)
            qualifier = qualifier or split_qualifier
        # Otherwise best-effort parse the free-text display for qty + unit. Not
        # for a declared prose line: this parse is the SECOND catalog writer
        # (it resolves "2 handfuls of rocket" to the handful unit and
        # find-or-creates it), so skipping only the food above would leave half
        # the pollution behind.
        if not free_text and not ref_recipe_id and not unit_id \
                and (qty in (None, 0, 0.0, "")) \
                and not row.get("unit") and display:
            parsed = units.parse_line(display)
            qty = parsed["qty"] or 0
            if parsed["unit"]:
                unit_id = _find_or_create_unit(gid, parsed["unit"])
        # "1/2" and "1 1/2" are what a person types into an amount box in a
        # recipe app, and a bare float() turned that into a 500 that lost the
        # whole edit. Parse it the same way an ingredient line is parsed, and
        # fall back to 0 rather than failing the request — display is the source
        # of truth, so an unparseable amount costs scaling, not the ingredient.
        display = _say_quantity(row, display, i)
        if isinstance(qty, str):
            typed = units.parse_line(qty)
            qty = typed["qty"]
            # "500 g" in the amount box and nothing in the unit box is 500 g.
            if typed["unit"] and not free_text and not ref_recipe_id \
                    and not unit_id:
                unit_id = _find_or_create_unit(gid, typed["unit"])
        try:
            qty = float(qty or 0)
        except (TypeError, ValueError):
            qty = 0.0
        recipe.ingredients.append(
            RecipeIngredient(
                display=display,
                quantity=qty,
                # Clamped like display/unit/food above: an AI- or import-supplied
                # value over the column width is a DataError -> 500 on Postgres
                # that loses the whole recipe save.
                note=str(row.get("note") or "")[:_NOTE_LEN],
                qualifier=qualifier,
                section=str(row.get("section") or "")[:255],
                position=row.get("position", i),
                free_text=free_text,
                unit_id=unit_id,
                food_id=None if ref_recipe_id else food_id,
                ref_recipe_id=ref_recipe_id,
            )
        )


def _set_steps(recipe: Recipe, rows):
    recipe.steps.clear()
    for i, row in enumerate(rows or []):
        recipe.steps.append(
            RecipeStep(
                position=row.get("position", i),
                title=row.get("title", ""),
                text=row.get("text", ""),
            )
        )


def _set_taxonomy(recipe: Recipe, attr, model, ids):
    gid = current_group().id
    objs = (
        db.session.query(model)
        .filter(model.id.in_(ids or []), model.group_id == gid)
        .all()
    )
    setattr(recipe, attr, objs)


def _set_tags_by_name(recipe: Recipe, names):
    """Attach tags by NAME (for import / the assistant), find-or-creating each in
    the recipe's group. Case-insensitive, deduped, capped."""
    gid = recipe.group_id or current_group().id
    objs, seen = [], set()
    for raw in names or []:
        nm = str(raw).strip()[:255]
        if not nm or nm.lower() in seen:
            continue
        seen.add(nm.lower())
        tag = (
            db.session.query(Tag)
            .filter(Tag.group_id == gid, db.func.lower(Tag.name) == nm.lower())
            .first()
        )
        if not tag:
            tag = Tag(name=nm, slug=unique_slug(Tag, gid, nm), group_id=gid)
            db.session.add(tag)
            db.session.flush()
        objs.append(tag)
        if len(objs) >= 12:
            break
    recipe.tags = objs


def is_household_food(gid: str):
    """Whether the household has a food of that name, for ``ingredient_rows``."""
    return lambda name: db.session.query(Food.id).filter(
        Food.group_id == gid, db.func.lower(Food.name) == name.lower()).first() is not None


#: How much a state warns, for ``ingredient_rows``.
_WARNS = {"no_known_ingredient_identified": 0, "unknown": 1, "may_contain": 2,
          "contains": 3}


def panel_states(line: str, note: str) -> dict[str, int]:
    """What the allergen panel says of one line with a note, for
    ``ingredient_rows``: read as `_safety_lines` reads a stored row. (A diet
    follows from the allergens and the line.)"""
    from ..services import food_reference

    row = SimpleNamespace(display=line, note=note)
    try:
        found = food_reference.screen_lines(
            _safety_lines(_safety_rows(SimpleNamespace(id="", ingredients=[row]))))
    except (food_reference.NothingToScreen, food_reference.ScreeningUnavailable):
        return {}
    return {v.allergen: _WARNS[v.state.value] for v in found.allergens.verdicts}


def no_rows(data: dict):
    """An answer for ingredients that are no list of rows, or None."""
    rows = data.get("ingredients")
    if not rows or isinstance(rows, list) and all(isinstance(r, dict) for r in rows):
        return None
    return jsonify({"error": "Send ingredients as a list of objects, like "
                             '{"display": "1 cup rice"}.'}), 400


def _with_old_rows(recipe: Recipe, data: dict) -> tuple[dict, dict | None]:
    """``data`` with its ingredient rows completed from the ones they replace.

    Only for an edit. A restore or an import says what the rows are, and what
    an old snapshot lacks must not come from the recipe it replaces.
    """
    from ..services import ingredient_rows
    from .recipe_versions import snapshot_ingredients

    if "ingredients" not in data:
        return data, None
    old = [{**row, "id": ing.id, "foodId": ing.food_id,
            "refRecipeName": ing.ref_recipe.name if ing.ref_recipe else ""}
           for row, ing in zip(snapshot_ingredients(recipe), recipe.ingredients)]
    rows, changes = ingredient_rows.merge(
        old, data["ingredients"], is_household_food(recipe.group_id), panel_states)
    return {**data, "ingredients": rows}, changes


def _apply(recipe: Recipe, data: dict):
    simple = {
        "description": "description",
        "recipeYield": "recipe_yield",
        "servings": "servings",
        "prepMinutes": "prep_minutes",
        "cookMinutes": "cook_minutes",
        "totalMinutes": "total_minutes",
        "sourceUrl": "source_url",
        "rating": "rating",
        "isFavorite": "is_favorite",
        "notes": "notes",
    }
    for key, col in simple.items():
        if key in data and data[key] is not None:
            setattr(recipe, col, data[key])

    # cookTemperatureC is the one nullable field, so it applies on PRESENCE
    # (including an explicit null) — otherwise a PUT clearing the oven temp, and
    # a version restore of a null-temp snapshot, both silently kept the old
    # value (the None-skip loop above dropped them).
    if "cookTemperatureC" in data:
        recipe.cook_temperature_c = data["cookTemperatureC"]

    if "name" in data and data["name"]:
        recipe.name = data["name"]
        recipe.slug = unique_slug(
            Recipe, recipe.group_id, data["name"], exclude_id=recipe.id
        )
    if "nutrition" in data:
        from ..services.ai.nutrition import sanitize as _sanitize_nutrition
        clean = _sanitize_nutrition(data["nutrition"])
        recipe.nutrition = json.dumps(clean) if clean else ""
    if "ingredients" in data:
        _set_ingredients(recipe, data["ingredients"])
        # Its rows are another table: without this the recipe would look
        # unchanged to every page that is open.
        recipe.updated_at = utcnow()
    if "steps" in data:
        _set_steps(recipe, data["steps"])
    if "categoryIds" in data:
        _set_taxonomy(recipe, "categories", Category, data["categoryIds"])
    if "tagIds" in data:
        _set_taxonomy(recipe, "tags", Tag, data["tagIds"])
    if isinstance(data.get("tags"), list):
        _set_tags_by_name(recipe, data["tags"])


@bp.get("/recipes")
@login_required
def list_recipes():
    gid = current_group().id
    q = (request.args.get("q") or "").strip()
    query = db.session.query(Recipe).filter_by(group_id=gid)
    if q:
        like = f"%{q}%"
        query = query.filter(
            db.or_(Recipe.name.ilike(like), Recipe.description.ilike(like))
        )
    if request.args.get("favorites") in {"1", "true"}:
        query = query.filter_by(is_favorite=True)
    tag = request.args.get("tag")
    if tag:
        query = query.filter(Recipe.tags.any(Tag.slug == tag))
    category = request.args.get("category")
    if category:
        query = query.filter(Recipe.categories.any(Category.slug == category))

    # Eager-load taxonomy so the summary loop doesn't fire ~2 queries per row.
    query = query.options(
        selectinload(Recipe.tags), selectinload(Recipe.categories),
        selectinload(Recipe.videos),  # recipe_summary reads r.videos per row
    )
    recipes = query.order_by(Recipe.name.asc()).all()
    return jsonify(
        {"items": [recipe_summary(r) for r in recipes], "total": len(recipes)}
    )


@bp.post("/recipes")
@login_required
def create_recipe():
    data = request.get_json(force=True) or {}
    if (wrong := no_rows(data)) is not None:
        return wrong
    name = data.get("name") or "New Recipe"
    recipe = Recipe(
        name=name,
        slug=unique_slug(Recipe, current_group().id, name),
        group_id=current_group().id,
    )
    db.session.add(recipe)
    _apply(recipe, {k: v for k, v in data.items() if k != "name"})
    db.session.commit()
    return jsonify(recipe_out(recipe)), 201


# Registered before /recipes/<ident> for readability; Werkzeug prefers the
# static rule regardless of order, and a test pins that so "resolve" can never
# be swallowed as a recipe slug.
@bp.get("/recipes/resolve")
@login_required
def resolve_recipe():
    """Resolve a name/id to ONE recipe, or to the candidates worth asking about.

    The single source of truth for "did the user mean this recipe?", shared by
    the MCP server and the Home Assistant integration (both separate processes,
    so they consume it over HTTP rather than importing the helper).

    ``{"confidence": "high", "recipe": {...}, "matchedOn": ...}`` — safe to act.
    ``{"confidence": "low", "candidates": [...]}``  — ask which; do NOT act.
    ``{"confidence": "none"}`` — nothing matched.
    """
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"confidence": "none", "candidates": [],
                        "error": "No recipe name or id given."}), 400
    decision = recipe_resolve.lookup(current_group().id, q)
    if decision["confidence"] == "high":
        return jsonify({"confidence": "high",
                        "matchedOn": decision.get("matchedOn"),
                        "recipe": recipe_out(decision["match"])})
    return jsonify(decision)


#: How many ingredient texts one suggestion call will score.
#:
#: Guards the endpoint, not the algorithm: scoring is pure and cheap, but the
#: request body is caller-supplied and a recipe with 400 lines must not be able
#: to turn one click into an unbounded loop. Well above any real recipe.
_MAX_SUGGESTION_TEXTS = 60


@bp.post("/recipes/component-suggestions")
@login_required
def component_suggestions():
    """Which ingredient lines look like they name another recipe.

    ``{"texts": ["Roasted Oxtail Stock", "2 onions"], "excludeId": "<id>"}``
    -> ``{"matches": {"Roasted Oxtail Stock": {"id", "name", "slug",
    "matchedOn", "score"}}}``, containing ONLY confident matches.

    Text-driven rather than derived from the saved recipe, because the moment
    this is useful is while EDITING -- the rows a user is looking at may not be
    saved yet, and an endpoint that reads the database would have nothing to
    say about them.

    One query for the group's recipes, then ``recipe_resolve.decide`` per text.
    The alternative -- a call to /recipes/resolve per row -- is N round trips
    AND N queries AND returns a full recipe payload each time, to populate a
    hint that needs three fields.

    **Confident matches only, deliberately.** A suggestion the user must
    adjudicate is worse than silence here: this decorates a row the user did
    not ask about, so a wrong hint costs attention on every render. The "low"
    branch -- show candidates and let the user choose -- is what the component
    PICKER is for, and it is one click away. Same confidence policy as every
    other recipe reference in the app (``recipe_resolve``), not a second rule.
    """
    data = request.get_json(silent=True) or {}
    raw = data.get("texts")
    if not isinstance(raw, list):
        abort(400, description="texts must be a list of ingredient strings")

    gid = current_group().id
    exclude = str(data.get("excludeId") or "")

    # Deduplicated and trimmed before scoring: a recipe repeating "stock" on
    # three lines should cost one scoring pass, and the response is keyed by
    # text anyway so duplicates could not be represented twice.
    texts, seen = [], set()
    for item in raw[:_MAX_SUGGESTION_TEXTS]:
        text = str(item or "").strip()
        if text and text.lower() not in seen:
            seen.add(text.lower())
            texts.append(text)
    if not texts:
        return jsonify({"matches": {}})

    # Three columns, not whole Recipe objects and no eager-loaded tags: the
    # response needs id/name/slug and the scoring below is given neither tags
    # nor description (see next comment), so loading them was pure waste.
    rows = (
        db.session.query(Recipe.id, Recipe.name, Recipe.slug)
        .filter_by(group_id=gid)
        .all()
    )
    # `decide` scores against name, tags and description. Tags and description
    # are deliberately NOT supplied: this asks "is this line the NAME of a
    # recipe", and a stock whose description mentions onions must not be
    # suggested for the line "2 onions". The picker still searches everything.
    #
    # Every recipe is scored against every text rather than pre-filtered with a
    # LIKE per text, because the latter is one query per ingredient row. The
    # trade is measured, not assumed: 60 texts x 500 recipes is 66 ms, and
    # x 5000 is 761 ms. Fine for a hint; if a household ever gets near the
    # upper end, pre-filter on a trigram index rather than going back to N
    # queries.
    scored = [{"id": r.id, "name": r.name, "tags": [], "description": ""}
              for r in rows if r.id != exclude]
    slugs = {r.id: r.slug for r in rows}

    matches = {}
    for text in texts:
        decision = recipe_resolve.decide(scored, text)
        if decision["confidence"] != "high":
            continue
        match = decision["match"]
        matches[text] = {
            "id": match["id"],
            "name": match["name"],
            "slug": slugs.get(match["id"]),
            "matchedOn": decision.get("matchedOn"),
            "score": decision.get("score"),
        }
    return jsonify({"matches": matches})


@bp.get("/recipes/<ident>")
@login_required
def get_recipe(ident):
    # Eager-load the component graph only when the caller asked to expand it:
    # the loader costs an extra query per request and every other read of this
    # route touches at most `ref_recipe`'s own columns.
    if str(request.args.get("components") or "").lower() == "expand":
        from ..services import components as _components
        recipe = _get_by_id_or_slug(ident, _components.component_load_opts())
    else:
        recipe = _get_by_id_or_slug(ident)
    out = recipe_out(recipe)
    _apply_view(out, recipe, request.args)
    return jsonify(out)


#: Text for a row that has nothing to say. It must SCREEN as `unknown`, so it
#: is a real phrase rather than "" — foodcore reads an empty string as a line
#: it read and matched nothing in, which is a clearance. Asserted by
#: `test_a_row_with_no_text_at_all_is_unknown_not_clean`.
_UNDESCRIBED_LINE = "unnamed ingredient"


def _ingredient_text(ing) -> str:
    """The best words available for one row, never blank.

    `display` is the author's own line and is what foodcore wants. But
    `_set_ingredients` accepts a structured row with no `display` at all (the
    SPA always composes one, a REST/MCP/HA client need not), and such a row
    used to be skipped — which reported a peanut-butter ingredient as a line
    that was read and found clean. Falling back to the food name screens it
    correctly instead.

    The fallback is anchored on the NAME, not on whatever fields happen to be
    set. A row carrying only `quantity: 2` composes to "2.0", and foodcore
    rightly discards bare numerals as noise — so the line came back fully
    screened and clean, the same false clearance one layer down. Quantity and
    unit are decoration here; without a food or a qualifier there is no
    ingredient to screen and the row has to say so.
    """
    text = (ing.display or "").strip()
    if text:
        return text
    name = " ".join(p for p in (
        (getattr(ing, "qualifier", "") or "").strip(),
        (getattr(getattr(ing, "food", None), "name", "") or "").strip(),
    ) if p)
    if not name:
        return _UNDESCRIBED_LINE
    amount = " ".join(p for p in (
        str(ing.quantity) if ing.quantity else "",
        (getattr(getattr(ing, "unit", None), "name", "") or "").strip(),
    ) if p)
    return f"{amount} {name}".strip()


def _safety_rows(recipe, seen=None, depth=0, budget=None) -> tuple:
    """Every ingredient row as ``(text, note, optional, components)``, with the
    components NESTED under their parents. Plain values, so that it is also what
    an answer is kept under: it holds all that `_safety_lines` reads.

    A tree, not the flat list `components.iter_leaf_ingredients` produces, and
    that difference is the point. foodcore stops charging a line an opacity
    `unknown` only when it is given that line's `components`; flattening threw
    the parent row away entirely, so a component whose sub-recipe happened to
    have no rows vanished from the screening and every allergen came back
    "no known ingredient identified" with `fullyScreened: true` — a false
    clearance for a recipe that may well contain the allergen. Nested, the same
    case keeps "1 batch Secret Peanut Sauce" in play and lands on `unknown`.

    Same cycle guard and the same caps as the shared expander, imported from it
    rather than copied. Beyond a cap a component is simply not expanded — it
    stays as its own line and screens as text, which is the honest answer.

    EVERY ROW IS REPRESENTED. There is no `continue` in this function, and
    there must never be one (`noted_lines` never returns nothing): a dropped
    line is indistinguishable from a clean line, and the whole feature exists
    to keep those apart.
    """
    from ..services import components, units

    seen = seen if seen is not None else frozenset({recipe.id})
    budget = budget if budget is not None else {"n": 0}

    rows = []
    for ing in recipe.ingredients:
        text = _ingredient_text(ing)
        ref = getattr(ing, "ref_recipe", None)
        ref_id = getattr(ing, "ref_recipe_id", None)
        kids = ()
        if (ref is not None and ref_id and ref_id not in seen
                and depth < components.MAX_COMPONENT_DEPTH
                and budget["n"] < components.MAX_COMPONENT_EXPANSIONS):
            budget["n"] += 1
            kids = _safety_rows(ref, seen | {ref_id}, depth + 1, budget)
        note = getattr(ing, "note", "") or ""
        # `parse_line`, not `annotations`: annotations deliberately SUPPRESSES
        # the flag when the word "optional" is still visible in the rendered
        # text, which is right for display and wrong here — "(optional) 50 g
        # peanuts" and "50 g peanuts, optional" would otherwise screen to
        # different states for the same fact. The note only when that is all
        # it says, so that "nuts optional" does not make the eggs so.
        optional = (units.parse_line(text).get("optional")
                    or note.strip(" ,;.()").lower() == "optional")
        rows.append((text, note, bool(optional), kids))
    return tuple(rows)


def _safety_lines(rows) -> tuple:
    """`_safety_rows` as the `SafetyLine`s to screen."""
    from ..services import food_reference

    return tuple(line for text, note, optional, kids in rows
                 for line in food_reference.noted_lines(
                     text, note, optional, _safety_lines(kids)))


#: How many recipes one bulk-screening call will do.
#:
#: Screening is 10 to 60 ms a recipe, so this is a latency bound, not a safety one.
#: A library past it gets `truncated: true` and the client says so — silently
#: returning a partial map would make the filter claim a recipe has no
#: allergens when it was simply never looked at, which is the exact failure the
#: per-recipe panel exists to prevent.
_MAX_BULK_SCREEN = 250


#: What the filter was told before, by a recipe's exact lines and the rules that
#: read them, the last used at the end. Nothing has to be thrown away when a
#: recipe changes: its new lines are another key. In memory only, so every
#: worker screens for itself, once after a start. Touched only by whoever holds
#: `_screening`.
#: Each with the length of its lines.
_known_tags: OrderedDict[tuple, tuple[dict, int]] = OrderedDict()
#: Some eight full libraries. A recipe takes a few kilobytes.
_MAX_KNOWN_TAGS = 2000
#: ...unless its lines are many and long: characters kept, about two bytes each.
_MAX_KNOWN_TEXT = 20_000_000
#: Held while a worker answers the filter. A second request is told to come
#: back, instead of doing the same work again or of waiting here on a thread
#: that the rest of the app needs.
_screening = threading.Lock()


def _known_or_new_tags(rows: tuple) -> dict:
    from ..services import food_reference

    key = food_reference.screening_rules(), rows
    if key in _known_tags:
        _known_tags.move_to_end(key)
        return _known_tags[key][0]
    tags = _safety_tags(food_reference.screen_lines(_safety_lines(rows)))
    _known_tags[key] = tags, len(repr(rows))
    while (len(_known_tags) > _MAX_KNOWN_TAGS or
           sum(size for _, size in _known_tags.values()) > _MAX_KNOWN_TEXT):
        _known_tags.popitem(last=False)
    return tags


@bp.get("/recipes/safety-tags")
@login_required
def recipe_safety_tags():
    """Compact allergen/diet tags for the group's recipes, for filtering.

    This is the filter the per-recipe `safety` docstring says does not exist
    yet. Its closing note is the brief: "No policy is applied and no boolean is
    returned... deciding what is acceptable needs an avoidance policy." So the
    policy lives in the CLIENT, and this endpoint reports the same four states
    the panel does -- never a boolean, never a "safe" flag.

    Per recipe: `contains`, `mayContain`, `unknown` (labels the engine could
    not decide), `incompatibleDiets`, `compatibleDiets`, `unreadable` (a count
    of lines no rule could read). `unknown` is REPORTED SEPARATELY rather than
    folded in with either answer, because that distinction is the whole point:
    "we did not find milk" and "we could not tell" must not filter alike.

    A recipe whose screening FAILS is listed under `failed` rather than being
    given an empty tag set. An empty set reads as "nothing in it".

    Computed on demand and not stored: a screening is rule-versioned derived
    data (see the per-recipe endpoint's reasons 1 and 2), so caching it in a
    column would hand a stale verdict to a filter months later under a ruleset
    that had moved. What is kept is kept in memory, under the exact lines and
    rules it came from.

    202 with ``{"status": "checking"}`` while this worker is at it for an
    earlier request: ask again.
    """
    if not _screening.acquire(blocking=False):
        return jsonify({"status": "checking"}), 202
    try:
        return jsonify(_all_safety_tags())
    finally:
        _screening.release()


def _all_safety_tags() -> dict:
    from ..services import components, food_reference

    gid = current_group().id
    recipes = (
        db.session.query(Recipe)
        .filter_by(group_id=gid)
        .order_by(Recipe.name.asc())
        .options(*components.component_load_opts())
        .limit(_MAX_BULK_SCREEN + 1)
        .all()
    )
    truncated = len(recipes) > _MAX_BULK_SCREEN
    recipes = recipes[:_MAX_BULK_SCREEN]

    out, failed = {}, []
    for recipe in recipes:
        try:
            out[recipe.id] = _known_or_new_tags(_safety_rows(recipe))
        except food_reference.NothingToScreen:
            # A draft with no ingredients. Distinct from a failure AND from a
            # clean screen: there was nothing to look at.
            out[recipe.id] = {"status": "no_ingredients"}
        except Exception:  # noqa: BLE001 - one bad recipe must not fail the list
            failed.append(recipe.id)
            continue
        # What lets a page that could not ask again see which answers are old:
        # when the recipe last changed, and whether the answer also rests on
        # something that changes without it, a linked recipe or a food's name.
        out[recipe.id] = {
            **out[recipe.id], "updatedAt": iso(recipe.updated_at),
            "restsOnOthers": any(
                ing.ref_recipe_id or not (ing.display or "").strip()
                for ing in recipe.ingredients)}

    # The filter's options, derived from what is actually AT ISSUE somewhere in
    # this library rather than from the whole ruleset. Offering "avoid sesame"
    # when no recipe contains, may-contain or is-unsure-about sesame is a
    # control that can only ever do nothing.
    #
    # `unknown` counts as at issue: a household that reacts to something needs
    # to be able to act on "we could not tell", which is precisely the state a
    # hardcoded option list would leave unreachable.
    at_issue = sorted({
        label
        for tags in out.values()
        for key in ("contains", "mayContain", "unknown")
        for label in tags.get(key, ())
    })
    diets_seen = sorted({
        label
        for tags in out.values()
        for key in ("incompatibleDiets", "compatibleDiets", "uncertainDiets")
        for label in tags.get(key, ())
    })
    return {
        "recipes": out,
        "failed": failed,
        "truncated": truncated,
        "allergens": at_issue,
        "diets": diets_seen,
    }


def _safety_tags(safety) -> dict:
    """Project a screening onto the few facts a list filter needs."""
    from ..schemas.serializers import recipe_safety_out

    full = recipe_safety_out(safety)
    allergens = full.get("allergens") or []
    diets = full.get("diets") or []

    def labels(rows, *states):
        return sorted({r["label"] for r in rows if r["state"] in states})

    return {
        "status": "screened",
        "contains": labels(allergens, "contains"),
        "mayContain": labels(allergens, "may_contain"),
        # Everything the engine could not decide. Deliberately NOT merged into
        # either list: a filter that treats "could not tell" as "does not
        # contain" is a false clearance, and as "contains" it hides food
        # needlessly. The client has to choose, visibly.
        "unknown": labels(allergens, "unknown"),
        "incompatibleDiets": labels(diets, "incompatible"),
        "compatibleDiets": labels(diets, "no_conflict_identified"),
        "uncertainDiets": labels(diets, "uncertain", "unknown"),
        # How many ingredient lines no rule could read. A tag set over a recipe
        # with unreadable lines is incomplete by construction, and the filter
        # must be able to say so.
        "unreadable": sum(1 for c in (full.get("coverage") or []) if c.get("unscreened")),
        "fullyScreened": bool(full.get("fullyScreened")),
    }


@bp.get("/recipes/<ident>/safety")
@login_required
def get_recipe_safety(ident):
    """What this recipe contains, and what could not be determined.

    A DEDICATED endpoint rather than another key on `recipe_out`, for four
    reasons that all point the same way:

    1. `recipe_out` feeds the recipe-VERSION snapshot, which is stored as a
       JSON blob "in the exact shape the update endpoint accepts". A screening
       is derived, rule-versioned data; baked into a snapshot it would be
       restored months later as a fact, under a ruleset that has since moved,
       with no way to tell. Derived state must not be snapshottable.
    2. It is also the share/export payload. A stale safety verdict travelling
       with an exported recipe is worse than none.
    3. It costs real CPU — ~5 ms per recipe for the two engines, measured —
       which is a tax `recipe_out` would pay on every detail render whether the
       panel is looked at or not.
    4. A separate resource can answer "unavailable" honestly. Folded into the
       recipe payload, an engine failure is either a 503 on the whole recipe or
       a missing key the UI cannot distinguish from "nothing found" — and that
       indistinguishability is precisely what this feature exists to end.

    No policy is applied and no boolean is returned. The four states and their
    evidence are reported; deciding what is acceptable needs an avoidance
    policy, which belongs to the filter that does not exist yet.
    """
    from ..schemas.serializers import recipe_safety_out
    from ..services import components, food_reference

    recipe = _get_by_id_or_slug(ident, components.component_load_opts())
    try:
        # Inside the guard with the screening itself: this loop lazy-loads the
        # component graph and parses arbitrary user text, and the endpoint's
        # whole promise is that it can say "unavailable" rather than hand the
        # UI a bare 500 it cannot tell apart from "nothing found".
        safety = food_reference.screen_lines(_safety_lines(_safety_rows(recipe)))
    except food_reference.NothingToScreen:
        # 200, because a draft with no ingredients is not an error. The verdict
        # arrays are ABSENT rather than empty: `[]` is the one shape a client
        # could plausibly render as "no allergens found", which over zero
        # screened lines would be a false clearance.
        return jsonify({"status": "no_ingredients", "screenedLines": 0})
    except food_reference.ScreeningUnavailable as exc:
        # The exception's own curated message — a typed domain error, so this is
        # not an upstream string being echoed at a client.
        return jsonify({"status": "unavailable", "error": str(exc)}), 503
    return jsonify(recipe_safety_out(safety))


def _expand_components(out: dict, recipe: Recipe, args) -> None:
    """Add ``expandedComponents`` — what each linked component is made of.

    A linked component told the reader a stock goes in and then showed them
    nothing about it. Its ingredients already reached the shopping list, the
    nutrition totals and the allergen screening, so the recipe page was the one
    place that knew about the stock and would not say what was in it.

    ADDITIVE, under its own key, and only with the query param. It deliberately
    does NOT merge into ``ingredients``:

    * that array feeds the version snapshot and the share/export payload, and
      an expanded component baked into a snapshot would be restored as the
      recipe's own ingredients -- the sub-recipe silently inlined forever;
    * every consumer of ``ingredients`` (shopping, MCP, HA, the SPA's amount
      split) would start seeing rows that are not this recipe's, which is the
      kind of change that is invisible until something double-counts.

    Expansion goes through ``components.iter_leaf_ingredients`` rather than
    walking ``ref_recipe.ingredients`` here, because that service owns the
    cycle guard, the depth and expansion caps, and the multiplier -- the thing
    this estate already shipped four slightly different copies of.
    """
    from ..services import components
    from ..schemas.serializers import ingredient_out

    try:
        factor = int(args.get("servings") or 0)
    except (TypeError, ValueError):
        factor = 0
    scale = (factor / recipe.servings) if factor > 0 and recipe.servings else 1.0

    groups = []
    for ing in recipe.ingredients:
        if ing.ref_recipe is None:
            continue
        mult = components.component_multiplier(ing) * scale
        rows = []
        for leaf, leaf_mult in components.iter_leaf_ingredients(ing.ref_recipe, mult):
            row = ingredient_out(leaf)
            # The leaf's own amount times the path multiplier. `display` is left
            # as the sub-recipe wrote it: rewriting the prose would need the
            # scaling rules `scale_line` owns, and a wrong rewrite on a line the
            # reader cannot cross-check is worse than an unscaled one. The
            # structured quantity is what a client should render here.
            if isinstance(row.get("quantity"), (int, float)) and row["quantity"]:
                row["quantity"] = round(row["quantity"] * leaf_mult, 4)
            rows.append(row)
        groups.append({
            "component": {"id": ing.ref_recipe.id, "name": ing.ref_recipe.name,
                          "slug": ing.ref_recipe.slug},
            # The multiplier actually applied, so a client can say "x2" rather
            # than leaving the reader to wonder whose amounts these are.
            "multiplier": mult,
            "ingredients": rows,
        })
    if groups:
        out["expandedComponents"] = groups


def _add_weight(ing: dict, original: str, factor: float, learned, group_id):
    """What a page that puts the weight first needs. ``weightText``,
    ``weightFood`` and ``weightMeasure``: the amount column, the food beside it and
    the cup or spoon behind that. ``weightMissing``: the
    line has a measure and no weight. ``weightFound``: one was looked up and waits
    for somebody to approve it. ``weightSource``: the page an approved one is from."""
    from ..services import conversions, units

    shown = units.weight_first(original, factor, learned)
    if shown:
        ing["weightText"], ing["weightFood"], ing["weightMeasure"] = shown
        # Without the approved weights this line would have none: so it uses one.
        if pair := units.weight_to_find(original):
            row = conversions.known(*pair, group_id, status="confirmed")
            ing["weightSource"] = row.source_url if row else ""
    elif pair := units.weight_to_find(original, learned):
        ing["weightMissing"] = True
        if row := conversions.known(*pair, group_id, status="pending"):
            ing["weightFound"] = {
                "id": row.id, "unit": row.unit, "food": row.food_term,
                "grams": row.grams_per_unit, "sourceUrl": row.source_url}


def _apply_view(out: dict, recipe: Recipe, args):
    """Optional read-only transforms driven by query params:
    ?servings=N          → scale ingredient quantities to N servings
    ?units=weight        → show weights where a food's density is known
    ?components=expand   → also list what each linked component is made of
    Pure: mutates the response only, never the stored recipe."""
    from ..services import units

    if str(args.get("components") or "").lower() == "expand":
        _expand_components(out, recipe, args)

    try:
        target = int(args.get("servings") or 0)
    except (TypeError, ValueError):
        target = 0
    # An explicit ?units= always wins; otherwise the household's standing
    # preference decides, which now defaults to weight. Weight is the more
    # reproducible number for dry bulk goods (a cup of flour swings ~20% with
    # scooping) and annotate_weight only APPENDS it, so the written measure is
    # never lost and the default is safe to flip.
    requested = str(args.get("units") or "").lower()
    if requested:
        to_weight = requested == "weight"
    else:
        from ..services.preferences import measure_bias
        to_weight = measure_bias(recipe.group_id) == "weight"
    factor = (target / recipe.servings) if target > 0 and recipe.servings else 1.0
    if factor == 1.0 and not to_weight:
        return
    out["scaledServings"] = target if target > 0 else recipe.servings
    # Built once per request, not per line: it memoises its lookups, so a recipe
    # using butter four times costs one query. Only confirmed conversions are
    # visible through it, and the built-in tables are still consulted first.
    learned = None
    if to_weight:
        from ..services import conversions
        learned = conversions.resolver(recipe.group_id)
    for ing in out.get("ingredients", []):
        original = ing.get("display", "")
        line = units.scale_line(original, factor)
        # Derived from the SCALED line but BEFORE the weight annotation. Scaling
        # rewrites the alternative measure, so the serializer's unscaled copy
        # would say "or 1/2 tsp" beside a tripled amount; but annotate_weight
        # appends "(125 g)" INSIDE the trailing "or" clause, which stops the
        # alternative being recognised at all — so the same recipe separated its
        # alternative or not depending on a display toggle.
        shown = units.annotations(line)
        # Whether this line's amount actually MOVED — which is exactly "did
        # scale_line rewrite the text", not "does the row have a number".
        # Asking the latter marked "Juice of 1 lemon" as scaled: scale_line
        # rightly declined to rewrite it (no leading quantity), so the text was
        # unchanged while a phantom scaled amount was rendered beside it.
        if factor != 1.0:
            ing["scaled"] = line != original
        if to_weight:
            _add_weight(ing, original, factor, learned, recipe.group_id)
            # Keep the original measure, append the weight in parentheses.
            line = units.annotate_weight(line, learned=learned)
        ing["display"] = line
        # Scale the STRUCTURED quantity by the same factor. Without this the
        # response carried a scaled string next to an unscaled number, and every
        # consumer that reads `quantity` (shopping list, MCP, HA, the SPA) used
        # the un-scaled one.
        if factor != 1.0 and isinstance(ing.get("quantity"), (int, float)):
            # Through the SAME count-rounding policy scale_line just applied to
            # the text, keyed off the original line's unit and food. Without it
            # the row carried 4.5 next to a text reading "5 large eggs", and
            # split_amount below prefers the structured quantity — so the amount
            # column would have re-introduced the half egg the text had just
            # rounded away.
            parsed = units.parse_line(original)
            ing["quantity"] = units.round_count(
                round(ing["quantity"] * factor, 4), parsed["unit"], parsed["rest"])
        # Re-split the REWRITTEN line, from the same function the serializer used,
        # so the amount column can never disagree with the text beside it — a raw
        # 0.6667 must never surface, and the weight view's "(120 g)" has to travel
        # with the food text.
        ing["amountText"], ing["unitText"], ing["restText"] = units.split_amount(
            line, ing.get("quantity"))
        ing["altText"] = shown["alt"]
        ing["optional"] = shown["optional"]
        ing["unmeasured"] = shown["unmeasured"]


@bp.post("/recipes/<recipe_id>/weights")
@login_required
# Each one can be a paid search at the household's AI provider.
@limiter.limit("20 per minute")
def find_weight(recipe_id):
    """Body: {ingredientId, again?}. Look up the weight one line is missing. Answers
    {found, reason}: the weight itself comes with the recipe, to be accepted there.
    ``reason`` is "not_found", "busy", "no_search", "failed" or ""."""
    from ..services import conversions, units

    recipe = _get(recipe_id)
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    row = next((i for i in recipe.ingredients if i.id == data.get("ingredientId")), None)
    if row is None:
        abort(404)
    pair = units.weight_to_find(row.display or "", conversions.resolver(recipe.group_id))
    if pair is None:
        return jsonify({"found": True, "reason": ""})
    found, reason = conversions.find(*pair, recipe.group_id, again=data.get("again") is True)
    return jsonify({"found": found is not None, "reason": reason})


@bp.put("/recipes/<recipe_id>")
@login_required
def update_recipe(recipe_id):
    from ..services import ingredient_rows

    recipe = _get(recipe_id)
    data = request.get_json(force=True) or {}
    if (wrong := no_rows(data)) is not None:
        return wrong
    try:
        data, changes = _with_old_rows(recipe, data)
    except ingredient_rows.Unclear as exc:
        # Its own message, written for the person; nothing is saved yet.
        return jsonify({"error": str(exc)}), 422
    # Snapshot the pre-edit state into the auto-history timeline before overwriting,
    # then prune to the cap. (Component-only relationship traversal is already loaded.)
    from .recipe_versions import snapshot_current, prune_auto
    if recipe.ingredients or recipe.steps or recipe.name:
        # Auto-history is best-effort: a snapshot failure must NEVER block the edit.
        # A SAVEPOINT rolls back only the (half-added) version on error, leaving the
        # update to proceed on the outer transaction.
        try:
            with db.session.begin_nested():
                snapshot_current(recipe, kind="auto", label="Edit")
                prune_auto(recipe)
        except Exception:  # noqa: BLE001 — history is optional; the edit must still land
            current_app.logger.warning(
                "recipe %s: auto-snapshot failed, continuing with the edit", recipe.id)
    _apply(recipe, data)
    db.session.commit()
    out = recipe_out(recipe)
    if changes is not None:
        out["ingredientChanges"] = changes
    return jsonify(out)


@bp.delete("/recipes/<recipe_id>")
@login_required
def delete_recipe(recipe_id):
    recipe = _get(recipe_id)
    if recipe.image:
        _remove_image_file(recipe.image)
    # The media rows cascade away with the recipe (delete-orphan), so this is
    # the LAST moment anything knows these filenames — after the commit the
    # files on disk are unreferenced and unreclaimable. Photos made this the
    # common case rather than the rare one.
    for item in recipe.videos:
        _remove_media_file(item.filename)
    # Detach any component links pointing at this recipe so no dangling ref is
    # left. The FK is ON DELETE SET NULL, but do it explicitly so the guarantee
    # holds even on installs whose migrated schema lacks that constraint.
    db.session.query(RecipeIngredient).filter_by(ref_recipe_id=recipe.id).update(
        {"ref_recipe_id": None}, synchronize_session=False)
    # Detach meal-plan entries too: mealplan_entries.recipe_id has no ON DELETE
    # rule and FKs are enforced, so a bare delete of a PLANNED recipe 500'd
    # (and broke the MCP delete_recipe tool + HA service). The plan slot
    # survives with a null recipe rather than blocking the delete.
    from ..models import MealPlanEntry
    db.session.query(MealPlanEntry).filter_by(recipe_id=recipe.id).update(
        {"recipe_id": None}, synchronize_session=False)
    db.session.delete(recipe)
    db.session.commit()
    return "", 204


# --- Image ---------------------------------------------------------------
def _image_path(filename: str) -> str:
    # safe_join, as in _media_path — the traversal guard is the only thing the
    # two paths share. The hero-image UPLOAD is looser than the media one: it
    # keys the extension off the client's mimetype and falls back to .jpg,
    # where add_media uses a closed extension allowlist. Worth converging on
    # the stricter rule; not changed here to keep this diff to one feature.
    # The stored name is a server-generated
    # UUID+ext today so traversal isn't currently reachable, but the repo rule
    # is safe_join even for an existence check — one hardened path, not two
    # that differ, so a future caller can't reintroduce the hole.
    path = safe_join(current_app.config["images_dir"](), filename)
    if path is None:
        abort(404)
    return path


def _remove_image_file(filename: str):
    try:
        os.remove(_image_path(filename))
    except OSError:
        # Best-effort cleanup: the image may already be gone (double delete, or
        # removed out-of-band). Failing to unlink a stale file must never break
        # the recipe delete/replace the caller actually asked for.
        pass


_MAX_IMAGE_BYTES = 8_000_000


def download_image_to_recipe(recipe: Recipe, url: str):
    """Best-effort: fetch an external image URL and store it as the recipe's
    image (used by import). SSRF-guarded per redirect hop and size/type-capped;
    any failure is swallowed so a bad image never breaks the import."""
    from ..services.ai.recipe_import import pinned_get_args

    url = (url or "").strip()
    if not url:
        return
    try:
        current = url
        with httpx.Client(follow_redirects=False, timeout=20) as client:
            for _ in range(5):
                pinned, host_hdr, conn_ext = pinned_get_args(current)
                with client.stream("GET", pinned, headers=host_hdr, extensions=conn_ext) as r:
                    if r.is_redirect and r.headers.get("location"):
                        current = urljoin(current, r.headers["location"])
                        continue
                    r.raise_for_status()
                    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                    ext = _IMAGE_EXTS.get(ctype)
                    if not ext:
                        return  # not a supported image type
                    chunks, total = [], 0
                    for chunk in r.iter_bytes():
                        chunks.append(chunk)
                        total += len(chunk)
                        if total > _MAX_IMAGE_BYTES:
                            return  # too large — skip
                    filename = f"{recipe.id}{ext}"
                    with open(_image_path(filename), "wb") as fh:
                        fh.write(b"".join(chunks))
                    recipe.image = filename
                    return
    except Exception:  # noqa: BLE001
        # Truly best-effort: a bad/oversized/unreachable image (incl. an invalid
        # URL from the imported page, which raises httpx.InvalidURL — NOT an
        # HTTPError) must never fail the import. The recipe just has no image.
        return


@bp.get("/recipes/<recipe_id>/image")
@login_required
def get_image(recipe_id):
    recipe = _get(recipe_id)
    if not recipe.image:
        abort(404)
    path = _image_path(recipe.image)
    if not os.path.isfile(path):
        abort(404)
    return send_file(path)


@bp.put("/recipes/<recipe_id>/image")
@login_required
def upload_image(recipe_id):
    recipe = _get(recipe_id)
    file = request.files.get("image") or request.files.get("file")
    if not file:
        return jsonify({"error": "no image uploaded"}), 422
    ext = _IMAGE_EXTS.get(file.mimetype, ".jpg")
    filename = f"{recipe.id}{ext}"
    file.save(_image_path(filename))
    recipe.image = filename
    db.session.commit()
    return jsonify(recipe_out(recipe))


@bp.post("/recipes/parse")
@login_required
def parse_ingredient_lines():
    """Deterministic, offline parse of free-text ingredient lines into
    structured rows (quantity / unit / food) for the builder's 'Paste list'.

    No AI: splits the leading quantity + a known unit; the remainder becomes the
    food. Fast and always available; the AI 'Structure' step refines food vs
    note. Bounded like the other ingredient inputs.

    A client that has read these lines before sends the rows they were written
    over in ``was``, one for each line. A row then says in ``stays`` what of
    their note, variety and food may stay beside the new line, and in ``gone``
    what may not, by the same rules as in an edit by line.
    """
    from ..services import ingredient_rows, units

    data = request.get_json(silent=True) or {}
    raw = data.get("lines")
    if isinstance(raw, str):
        raw = raw.splitlines()
    if not isinstance(raw, list):
        return jsonify({"error": "provide ingredient lines"}), 422
    was = data.get("was")
    was = was if isinstance(was, list) else []
    is_food = is_household_food(current_group().id)
    rows = []
    for at, line in enumerate([str(x)[:1000] for x in raw][:MAX_INGREDIENT_ROWS]):
        display = line.strip()
        if not display:
            continue
        p = units.parse_line(display)
        # The range's high end stays OUT of the note. Writing it here ("or up to 3")
        # looked like it preserved information, but the editor bakes the note
        # into `display` on save and nothing then scales it — so doubling
        # "2-3 cloves garlic" produced "4 cloves garlic, or up to 3", a range
        # whose ceiling is below its floor. `note` is also documented as
        # preparation ("finely chopped"), which the AI tidy step relies on.
        # The range survives where it can actually be scaled — inside `display`,
        # handled by units.scale_line — and the row's original line is shown in
        # the editor beside the parsed fields, so the drop is visible and fixable.
        # The alternative measure and "optional" DO go in the note, unlike the
        # range above, and the difference is whether the editor baking the note
        # into `display` loses anything. A range's ceiling cannot be scaled once
        # it is prose; an alternative can — scale_line parses "…, or 1/2 tsp"
        # straight back out and scales it with the line. Keeping them here is
        # what stops the paste parser dropping them, while leaving the FOOD
        # field clean so the shared catalog never grows a "Garlic Powder or
        # ½ teaspoon (1 g)" row.
        note = ", ".join(x for x in (f"or {p['alt']}" if p["alt"] else "",
                                     "optional" if p["optional"] else "") if x)
        rows.append({
            "display": display,
            "quantity": p["qty"] or 0,
            "unit": p["unit"] or "",
            # Any leading text ("(optional)", "About") goes back into the food,
            # where it's visible and editable. The row has nowhere else to keep
            # it, and dropping it would lose a word the user typed the moment
            # they save.
            "food": " ".join(x for x in (p["prefix"], p["rest"]) if x),
            "note": note,
            # Also at the front of `food`; apart, for a client that keeps the line.
            "prefix": p["prefix"],
        })
        if at < len(was) and isinstance(was[at], dict):
            rows[-1]["stays"], rows[-1]["gone"] = ingredient_rows.carried(
                was[at], display, is_food, panel_states)
    return jsonify({"ingredients": rows})


@bp.post("/recipes/<recipe_id>/share")
@login_required
def share_recipe(recipe_id):
    """Enable a public read-only share link (idempotent — returns the existing
    token if already shared)."""
    recipe = _get(recipe_id)  # group-scoped; 404 for another group
    if not recipe.share_token:
        recipe.share_token = secrets.token_urlsafe(32)
        db.session.commit()
    return jsonify({"shareToken": recipe.share_token})


@bp.delete("/recipes/<recipe_id>/share")
@login_required
def unshare_recipe(recipe_id):
    """Revoke the share link — the old token stops resolving immediately."""
    recipe = _get(recipe_id)
    recipe.share_token = None
    db.session.commit()
    return "", 204


# --- Media (photos and how-to videos) ------------------------------------
#
# One slot per recipe holding both. An item is EITHER a link (YouTube/Vimeo/
# anything http(s)) or an uploaded file under <DATA_DIR>/videos. Links cost
# nothing and cover most clips; uploads are for the photo you took and the
# video you filmed. Images are uploads only — see services/videos.py rule 4.
#
# `/media` is the name; the former `/videos` paths are kept as additional rules
# on the same view functions, so a client written against them still works and
# there is no second copy of the logic to drift.
#
# Distinct from the single hero `image` column above, which is the recipe's
# thumbnail in cards and lists. One identity picture, one growable gallery.

def _media_path(filename: str) -> str:
    # The stored name is one we generated (uuid4 + an extension from our own
    # allowlist), so this can never escape the directory. safe_join
    # belts-and-braces it anyway — the repo rule is safe_join even for an
    # existence check, so a future caller cannot reintroduce the hole.
    path = safe_join(current_app.config["videos_dir"](), filename)
    if path is None:
        abort(404)
    return path


def _remove_media_file(filename: str) -> None:
    """Unlink an uploaded media file, best-effort.

    A function rather than inline code because there are two callers that must
    not diverge: deleting ONE media item, and deleting the recipe that owns
    them all. The second was missing, and because the rows cascade away with
    the recipe, nothing afterwards recorded the filename — the bytes were
    unreclaimable. On an add-on where /data is the only durable path and is
    what Home Assistant backs up, that is permanent growth in the user's
    backups for every deleted recipe.
    """
    if not filename:
        return
    try:
        os.remove(_media_path(filename))
    except OSError:
        # Best-effort, matching the hero image: the row is the source of truth
        # and a missing file must never block the delete the caller asked for.
        pass


def _get_media(recipe: Recipe, media_id: str) -> RecipeVideo:
    item = db.session.get(RecipeVideo, media_id)
    # Checked against the RECIPE we already tenant-scoped, so a media id from
    # another household 404s rather than being served.
    if not item or item.recipe_id != recipe.id:
        abort(404)
    return item


@bp.get("/recipes/<recipe_id>/media")
@bp.get("/recipes/<recipe_id>/videos")
@login_required
def list_media(recipe_id):
    recipe = _get(recipe_id)
    return jsonify([recipe_media_out(v) for v in recipe.videos])


@bp.post("/recipes/<recipe_id>/media")
@bp.post("/recipes/<recipe_id>/videos")
@login_required
def add_media(recipe_id):
    """Add a link (JSON: {url, title}) or an upload (multipart: file, title).

    `kind` may be given explicitly, but for an upload it is normally left out
    and read off the file's extension instead: that is the one case where the
    type is reliably derivable, because the extension has to be on one of our
    allowlists to be accepted at all. It lets the UI offer a single
    "add a photo or video" picker rather than asking the user to classify
    their own file.
    """
    recipe = _get(recipe_id)
    upload = request.files.get("file")
    body = request.get_json(silent=True) or {}
    title = (request.form.get("title") if upload else body.get("title")) or ""
    raw_kind = (request.form.get("kind") if upload else body.get("kind")) or ""

    item = RecipeVideo(recipe_id=recipe.id, group_id=recipe.group_id,
                       title=str(title)[:videos.MAX_TITLE_LENGTH].strip(),
                       position=len(recipe.videos))
    if upload:
        name = upload.filename or ""
        if raw_kind:
            try:
                item.kind = videos.normalize_kind(raw_kind)
            except videos.VideoError as exc:
                # Its own message, written for the person.
                return jsonify({"error": str(exc)}), 422
            ext = videos.upload_ext(item.kind, name)
            if not ext:
                return jsonify({"error": f"that file is not a {item.kind} we can show "
                                         f"({videos.accepted_extensions(item.kind)})"}), 422
        else:
            # Derive: try each kind's allowlist. Unknown to both is a 422 that
            # names everything accepted, so the user is not left guessing.
            for kind in videos.KINDS:
                ext = videos.upload_ext(kind, name)
                if ext:
                    item.kind = kind
                    break
            else:
                accepted = ", ".join(videos.accepted_extensions(k) for k in videos.KINDS)
                return jsonify({"error": "that file is not a photo or video we can "
                                         f"show ({accepted})"}), 422
        # The stored name is ours end to end: a uuid plus an extension taken
        # from the allowlist table, never the client's filename.
        item.filename = f"{uuid.uuid4().hex}{ext}"
        if not item.title:
            # basename only, NOT secure_filename: this is a display string that
            # never touches the filesystem (the stored name is the uuid above),
            # and secure_filename strips non-ASCII — so a photo off a phone
            # called "我的照片.png" came out titled "png". Control characters
            # are dropped because this gets rendered and logged.
            raw_title = os.path.basename(name)
            item.title = "".join(
                c for c in raw_title if c.isprintable())[:videos.MAX_TITLE_LENGTH]
    else:
        try:
            item.kind = videos.normalize_kind(raw_kind)
            # validate() BEFORE normalize_url for a declared image: otherwise
            # `{"kind": "image"}` with no url answers "a video link is
            # required", which tells the user to supply the one thing an image
            # may not have. The kind-specific refusal is the useful message.
            if item.kind == videos.KIND_IMAGE:
                videos.validate(item)
            item.url = videos.normalize_url(body.get("url", ""))
        except videos.VideoError as exc:
            # Its own message, written for the person.
            return jsonify({"error": str(exc)}), 422
        if not item.title:
            item.title = "Video"

    try:
        videos.validate(item)
    except videos.VideoError as exc:
        # Its own message, written for the person.
        return jsonify({"error": str(exc)}), 422

    # Write the file only once the row is known-good, so a REJECTED request
    # never leaves an orphan on disk. (A failed commit still can — the write
    # is not transactional with the database. Narrow enough to accept rather
    # than build a two-phase write for.)
    if upload:
        upload.save(_media_path(item.filename))
    db.session.add(item)
    db.session.commit()
    return jsonify(recipe_media_out(item)), 201


@bp.delete("/recipes/<recipe_id>/media/<media_id>")
@bp.delete("/recipes/<recipe_id>/videos/<media_id>")
@login_required
def delete_media(recipe_id, media_id):
    recipe = _get(recipe_id)
    item = _get_media(recipe, media_id)
    _remove_media_file(item.filename)
    db.session.delete(item)
    db.session.commit()
    return "", 204


@bp.get("/recipes/<recipe_id>/media/<media_id>/file")
@bp.get("/recipes/<recipe_id>/videos/<media_id>/stream")
@login_required
def get_media_file(recipe_id, media_id):
    """Serve an uploaded photo or video for inline display.

    conditional=True (send_file's default) answers Range requests, which is
    what lets a video player seek. The Content-Type comes from our own
    extension allowlist keyed on the row's kind, never from the uploaded
    filename — that is what stops a file called "clip.mp4" full of HTML
    executing in the app's origin, and what stops an image row ever being
    served as a video (or the reverse).
    """
    recipe = _get(recipe_id)
    item = _get_media(recipe, media_id)
    if not item.filename:
        abort(404)  # a link has nothing to serve
    mime = videos.media_mime(item.kind, item.filename)
    if not mime:
        abort(404)
    path = _media_path(item.filename)
    if not os.path.isfile(path):
        abort(404)
    return send_file(path, mimetype=mime, conditional=True)
