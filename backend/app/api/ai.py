"""AI endpoints: recipe import and provider status.

More AI features (meal planning, pantry suggestions, the cooking agent) attach
to this blueprint in later milestones.
"""
import json
import logging
from datetime import date, timedelta

import httpx
from flask import Blueprint, request, jsonify, current_app, stream_with_context

from ..extensions import db, limiter
from ..logsafe import scrub
from ..services import conversions, ingredient_ai, ingredient_rows, recipe_complete
from ..models import Recipe, MealPlanEntry
from ..auth import login_required, owner_required, current_group, current_user
from ..schemas.serializers import recipe_out, mealplan_entry_out
from ..utils import unique_slug
from ..services.ai.base import KeyElsewhere, ProviderError, safe_upstream_detail
from ..services.ai.registry import get_provider, list_providers
from ..services.preferences import preferences_text
from ..services.ai.recipe_import import (
    import_recipe,
    generate_recipe,
    lint_payload,
    parse_ingredients,
    UnsafeURLError,
    UnsupportedPasteError,
)
from .recipes import _apply, download_image_to_recipe, panel_states

bp = Blueprint("ai", __name__)
_LOGGER = logging.getLogger("mymeal")


@bp.get("/ai/discover-ollama")
@owner_required
def discover_ollama_endpoint():
    """Find a local Ollama server so the user does not type a URL.

    Home Assistant's Ollama integration connects OUT to an Ollama server and
    does not expose it to other apps — so myMeal cannot route through Home
    Assistant. It can, however, reach the very same server directly, which is
    what this finds. Bounded and best-effort: it never raises and never blocks
    for long.
    """
    from ..services.ai.discovery import discover_ollama

    found = discover_ollama()
    if not found:
        return jsonify({
            "found": False,
            "hint": "No Ollama server answered on the usual addresses. Start "
                    "Ollama and make sure it listens on the network "
                    "(OLLAMA_HOST=0.0.0.0), then set MYMEAL_OLLAMA_HOST.",
        })
    return jsonify({"found": True, **found})


def _no_provider(exc) -> str:
    if isinstance(exc, KeyElsewhere):
        return ("the saved AI key is for another server; enter this server's key in "
                "Settings → AI provider")
    return "no AI provider is configured"


@bp.get("/ai/providers")
@login_required
def providers():
    return jsonify({"providers": list_providers()})


@bp.get("/ai/status")
@login_required
def ai_status():
    """Whether a usable AI provider is configured, for the chat widget's setup
    state. Readable by any member (not just the owner who edits it). Returns the
    effective provider NAME only — never a key or URL — and whether the reason is a key
    saved for another server."""
    from ..services.ai import registry
    try:
        name = registry._configured_name(registry._effective()) or ""
    except Exception:  # noqa: BLE001 - status must never 500
        name = ""
    try:
        get_provider()
        enabled, elsewhere = True, False
    except ProviderError as exc:
        enabled, elsewhere = False, isinstance(exc, KeyElsewhere)
    return jsonify({"enabled": enabled, "provider": name, "keyElsewhere": elsewhere})


@bp.get("/ai/chat-settings")
@login_required
def get_chat_settings():
    """This household's default for streaming chat replies. Any member reads it
    (each browser can also override on the chat widget); only the owner sets it."""
    from ..services.ai.provider_config import get_chat_stream
    return jsonify({"stream": get_chat_stream(current_group().id)})


@bp.put("/ai/chat-settings")
@owner_required
def put_chat_settings():
    from ..services.ai.provider_config import set_chat_stream
    stream = bool((request.get_json(force=True) or {}).get("stream"))
    set_chat_stream(current_group().id, stream)
    return jsonify({"stream": stream})


@bp.get("/ai/job-settings")
@login_required
def get_ai_job_settings():
    """The async-job AI preference: provider, model, SERVER and key for background
    work, separate from chat. `enrich` = the nutrition job; `organize` =
    categorize + cluster. Blank field = same as chat. Never returns the key —
    only `apiKeySet`."""
    from ..services.ai.provider_config import get_job_prefs
    prefs = get_job_prefs(current_group().id)
    if not current_user().is_owner:         # it can name chat's server
        for area in prefs.values():
            area.pop("keyServers")
    return jsonify(prefs)


@bp.put("/ai/job-settings")
@owner_required
def put_ai_job_settings():
    from ..services.ai.provider_config import (
        JOB_AREAS, VALID_PROVIDERS, get_job_prefs, set_job_prefs,
    )
    from ..services.ai.url_guard import llm_url_ok

    data = request.get_json(silent=True) or {}
    for area in JOB_AREAS:
        blk = data.get(area)
        if not isinstance(blk, dict):
            continue
        if blk.get("provider") and str(blk["provider"]) not in VALID_PROVIDERS:
            return jsonify({"error": f"unknown provider {blk['provider']!r}"}), 422
        # Refuse an unsafe async server here as well as at the point of use.
        # Rejecting on save is what makes the mistake visible while the user is
        # looking at the field, instead of days later in a failed job.
        if blk.get("baseUrl"):
            ok, err = llm_url_ok(str(blk["baseUrl"]).strip())
            if not ok:
                return jsonify({"error": f"{area}: {err}"}), 422
    set_job_prefs(current_group().id, data)
    return jsonify(get_job_prefs(current_group().id))


def _base_settings():
    from flask import current_app
    return current_app.config["SETTINGS"]


@bp.get("/ai/settings")
@owner_required
def get_ai_settings():
    """Editable AI-provider config for the UI. Never returns the API key —
    only whether one is set."""
    from ..services.ai.provider_config import settings_view

    return jsonify(settings_view(_base_settings(), current_group().id))


@bp.put("/ai/settings")
@owner_required
def put_ai_settings():
    """Persist the AI provider config (overrides the env / add-on default, and
    is remembered across restarts).

    Body: {provider?, baseUrl?, model?, apiKey?}. A field left out is unchanged;
    an empty string CLEARS that override (falls back to the env default). A
    blank/omitted apiKey leaves the stored key untouched.
    """
    from ..services.ai.provider_config import (
        VALID_PROVIDERS, set_overrides, settings_view,
    )

    data = request.get_json(silent=True) or {}
    provider = data.get("provider")
    if provider is not None and str(provider) not in VALID_PROVIDERS:
        return jsonify({"error": f"unknown provider {provider!r}"}), 422

    # A non-empty base URL is SSRF-guarded: the DB path bypasses the env-layer
    # URL parser, so validate the scheme AND the resolved address here to avoid
    # storing a host a later server-side httpx call would fetch from (cloud
    # metadata / link-local). Loopback + LAN stay allowed (local Ollama/SLM).
    base_url = data.get("baseUrl")
    if base_url:
        from ..services.ai.url_guard import llm_url_ok
        ok, err = llm_url_ok(str(base_url).strip())
        if not ok:
            return jsonify({"error": err}), 422

    kwargs = {}
    if "provider" in data:
        kwargs["provider"] = str(data["provider"] or "")
    if "baseUrl" in data:
        kwargs["base_url"] = str(data["baseUrl"] or "")
    if "model" in data:
        kwargs["model"] = str(data["model"] or "")
    # Only touch the key when a non-empty value is sent, so re-saving the form
    # (which never receives the stored key back) does not wipe it. An explicit
    # clearApiKey removes it (the only way to delete a wrong key).
    if data.get("clearApiKey"):
        kwargs["clear_api_key"] = True
    elif data.get("apiKey"):
        kwargs["api_key"] = str(data["apiKey"])

    set_overrides(current_group().id, **kwargs)
    return jsonify(settings_view(_base_settings(), current_group().id))


@bp.post("/ai/models")
@limiter.limit("6 per hour")
@owner_required
def list_ai_models():
    """List models available on the provider, for the UI picker. Probes the
    values in the request body (provider/baseUrl/apiKey) WITHOUT persisting, so
    'List models' does not save the form as a side effect. Best-effort — returns
    [] rather than erroring."""
    from ..services.ai.provider_config import list_models_result, probe_config
    from ..services.ai.url_guard import llm_url_ok

    data = request.get_json(silent=True) or {}
    base_url = data.get("baseUrl")
    if base_url:
        ok, err = llm_url_ok(str(base_url).strip())
        if not ok:
            return jsonify({"error": err}), 422
    eff = probe_config(_base_settings(), current_group().id,
                       provider=data.get("provider"), base_url=base_url,
                       api_key=data.get("apiKey"))
    # 200 with an `error` field, not a failure status: the picker must still
    # render (Edibl's /assistant/models does the same). An empty list and a
    # broken one are different problems and used to look identical here.
    result = list_models_result(eff)
    return jsonify({"provider": eff.AI_PROVIDER, "models": result["models"],
                    "error": result["error"]})


def _import_events(data, group_id):
    """Run an import, yielding ``(event, payload)`` as each stage completes.

    One implementation behind two endpoints: ``/ai/import`` drains this and
    returns the terminal event as JSON, ``/ai/import/stream`` writes each event
    out as it happens. Anything else would be two import paths that drift.

    The terminal event is always ``done`` or ``error`` — an error is *yielded*,
    not raised, because in the streaming case the response headers have already
    been sent and raising would leave the client hanging on a truncated body.
    """
    url = str(data.get("url") or "").strip()
    text = str(data.get("text") or "").strip()
    query = str(data.get("query") or "").strip()
    if not url and not text and not query:
        yield "error", {"error": "provide a url, text, or a recipe name to import",
                        "status": 422}
        return

    # Import by name. TheMealDB first: free, structured, needs no key — before
    # it, this whole branch was a dead end without an Ollama search key, and a
    # fresh install's "By name" tab errored out of the box. A hit is already a
    # complete payload, so it skips fetching, parsing, and the model entirely.
    payload = None
    if query and not url and not text:
        from ..services import mealdb, websearch
        yield "stage", {"stage": "searching", "detail": query}
        payload = mealdb.search(query)
        if payload is not None:
            pass  # already the complete import shape; no fetch, no model
        elif not websearch.enabled():
            yield "error", {"error": f"“{query}” isn't in the free recipe "
                                     "database, and web search isn't configured — "
                                     "add an Ollama search key in Settings to "
                                     "search the wider web.",
                            "status": 404}
            return
        else:
            results = websearch.web_search(f"{query} recipe")
            url = next((str(r.get("url") or "") for r in results if r.get("url")), "")
            if not url:
                yield "error", {"error": f"No recipe found online for “{query}”.",
                                "status": 404}
                return

    # A provider is only needed for the AI fallback; resolve leniently so a
    # JSON-LD URL import still works without one.
    provider = None
    try:
        provider = get_provider()
    except ProviderError:
        provider = None

    import_meta: dict = {}
    try:
        if payload is None:
            yield "stage", {"stage": "fetching", "detail": url or "pasted text"}
            payload = import_recipe(url=url, text=text, provider=provider,
                                    meta_out=import_meta)
    except UnsupportedPasteError as exc:
        # Before ValueError (it subclasses it): pasted structured data that is
        # not a Recipe. A curated message, and NOT the "no AI provider" 503 —
        # the provider was never the problem here.
        yield "error", {"error": str(exc), "status": 422}
        return
    except UnsafeURLError as exc:
        # Must be checked before ValueError — UnsafeURLError subclasses it.
        yield "error", {"error": str(exc), "status": 400}
        return
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
        # Also before ValueError: UnicodeError subclasses it, so this arm was
        # previously unreachable and a malformed-encoding URL was reported as
        # "no AI provider configured" (503) instead of a fetch failure (502).
        # The raw exception text is not shown to the client (CWE-209) — logged
        # server-side only; the client gets the exception's class name, which
        # is enough to tell "timed out" from "bad response" from "bad URL".
        _LOGGER.warning("recipe import fetch failed: %s", scrub(safe_upstream_detail(exc)))
        yield "error", {"error": f"could not fetch the URL ({type(exc).__name__}). "
                                 "Check the server logs for details.",
                        "status": 502}
        return
    except ProviderError as exc:
        yield "error", {"error": str(exc), "status": 502}
        return
    except ValueError:
        # Reached the AI path with no provider configured.
        yield "error", {"error": "no AI provider configured for this import",
                        "status": 503}
        return

    yield "stage", {"stage": "parsing"}

    # Recipe-level gaps, filled only when the deterministic read left one AND a
    # provider exists. A paste can be read exactly for its ingredients and still
    # arrive with no title or no method (an "Ingredients"-only paste; JSON-LD
    # with no recipeInstructions, which is common), and handing the user that
    # while a perfectly good model sits unused is a waste. Additive and
    # fail-open, exactly like the ingredient pass below: nothing already read is
    # overwritten, and every proposal is checked against the source text.
    # Pasted text only: that is the text we have here. A URL import either read
    # exact markup or already handed the whole page to the model, so there is
    # nothing this could add without threading the fetched HTML back out of
    # import_recipe — worth doing if JSON-LD-without-instructions turns out to
    # be common, but not worth changing that contract on speculation.
    # Skipped when the payload CAME from the model: it already read this exact
    # text and answered with everything it could find, so asking again is a
    # second call and a second wait for the same answer.
    gaps = recipe_complete.missing_fields(payload)
    if (gaps and provider is not None and text.strip()
            and import_meta.get("source") != "ai"):
        yield "stage", {"stage": "completing", "fields": gaps}
        payload = recipe_complete.complete(payload, text.strip(), provider=provider)

    displays = [str(row.get("display") or "")
                for row in (payload.get("ingredients") or [])]

    # The structuring pass, over only the lines the deterministic parser could
    # not read. Both of these are strictly additive and fail open: with no
    # provider and no search key they do nothing and the import is byte-for-byte
    # what it was before.
    unreadable = [d for d in displays if d and ingredient_ai.needs_structuring(d)]
    proposals = {}
    if unreadable and provider is not None:
        yield "stage", {"stage": "structuring", "count": len(unreadable)}
        proposals = ingredient_ai.structure(displays, provider=provider)

    name = payload.get("name") or "Imported Recipe"
    recipe = Recipe(
        name=name,
        slug=unique_slug(Recipe, group_id, name),
        group_id=group_id,
    )
    db.session.add(recipe)
    _apply(recipe, {k: v for k, v in payload.items() if k != "name"})
    db.session.commit()

    # After the save, never before: a conversion lookup is a network call and
    # must not be able to lose the user's recipe if it hangs or fails.
    try:
        yield "stage", {"stage": "converting"}
        if conversions.learn_for_lines(displays, group_id):
            db.session.commit()
    except Exception:  # noqa: BLE001 - the recipe is already safely saved
        db.session.rollback()

    # Download the source image after the recipe has an id (filename = <id>.ext).
    # Best-effort: never fail the import over a missing/oversized image.
    if payload.get("imageUrl"):
        download_image_to_recipe(recipe, payload["imageUrl"])
        db.session.commit()

    yield "done", {**recipe_out(recipe),
                   # Proposals are transient and per-import — they live in the
                   # response for the confirmation step, not in a table.
                   "ingredientProposals": list(proposals.values()),
                   # Non-fatal observations about the source. The import
                   # succeeded; these say what was thin about it.
                   "warnings": lint_payload(payload)}


@bp.post("/ai/import")
@login_required
@limiter.limit("10 per minute")  # bounds outbound URL fetches + LLM cost
def import_recipe_endpoint():
    """Import a recipe from a URL or pasted text and save it to the group.

    URL imports try structured (JSON-LD) extraction first and only use the AI
    provider as a fallback, so a well-marked-up page imports even with no
    provider configured.
    """
    data = request.get_json(force=True) or {}
    for event, payload in _import_events(data, current_group().id):
        if event == "error":
            return jsonify({"error": payload["error"]}), payload["status"]
        if event == "done":
            return jsonify(payload), 201
    # Unreachable: the generator always ends with done or error.
    return jsonify({"error": "import produced no result"}), 500


@bp.post("/ai/import/stream")
@login_required
@limiter.limit("10 per minute")
def import_recipe_stream_endpoint():
    """The same import, reporting each stage as it completes (NDJSON).

    NDJSON rather than SSE for the same reason as chat: EventSource cannot POST
    or carry an auth header. ``X-Accel-Buffering: no`` is load-bearing — behind
    HA ingress the proxy otherwise buffers the whole response and the progress
    the user is meant to see arrives all at once, at the end.
    """
    data = request.get_json(force=True) or {}
    group_id = current_group().id

    @stream_with_context
    def generate():
        try:
            for event, payload in _import_events(data, group_id):
                yield json.dumps({"type": event, **payload}) + "\n"
        except Exception:  # noqa: BLE001 - headers are already sent; must not raise
            # A curated message, never str(exc): an unexpected exception here can
            # carry a DSN or a provider's response body, and this text goes
            # straight to the browser.
            current_app.logger.exception("import stream failed")
            yield json.dumps({"type": "error", "status": 500,
                              "error": "The import failed unexpectedly. The full "
                                       "reason is in the add-on log."}) + "\n"

    return current_app.response_class(
        generate(),
        mimetype="application/x-ndjson",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


@bp.post("/ai/generate")
@limiter.limit("30 per minute")
@login_required
def generate_recipe_endpoint():
    """Draft a recipe from a free-text idea and RETURN it (unsaved) so the recipe
    builder can prefill a form the user edits before saving."""
    data = request.get_json(silent=True) or {}
    prompt = str(data.get("prompt") or "").strip()[:4000]  # bound the LLM input
    if not prompt:
        return jsonify({"error": "describe the recipe you'd like"}), 422
    try:
        provider = get_provider()
    except ProviderError as exc:
        return jsonify({"error": _no_provider(exc)}), 503
    try:
        servings = int(data.get("servings") or 0)
    except (TypeError, ValueError):
        servings = 0
    try:
        payload = generate_recipe(
            prompt, provider, servings=servings,
            preferences=preferences_text(current_group().id),
        )
    except ProviderError as exc:
        # Our own sentence: providers never put upstream text in a ProviderError.
        return jsonify({"error": str(exc)}), 502
    return jsonify(payload)


@bp.post("/ai/parse-ingredients")
@limiter.limit("30 per minute")
@login_required
def parse_ingredients_endpoint():
    """Structure free-text ingredient lines (qty/unit/food/note) with the AI
    provider — the ML-style matching Mealie does — and return them (unsaved) for
    the builder to review."""
    data = request.get_json(silent=True) or {}
    lines = data.get("lines")
    if isinstance(lines, str):
        lines = lines.splitlines()
    if not isinstance(lines, list) or not any(str(x).strip() for x in lines):
        return jsonify({"error": "provide ingredient lines"}), 422
    # Bound the LLM input: at most 200 lines, 500 chars each.
    lines = [str(x)[:500] for x in lines][:200]
    try:
        provider = get_provider()
    except ProviderError as exc:
        return jsonify({"error": _no_provider(exc)}), 503
    try:
        result = parse_ingredients(lines, provider)
    except ProviderError as exc:
        # Our own sentence: providers never put upstream text in a ProviderError.
        return jsonify({"error": str(exc)}), 502
    sent = [line.strip() for line in lines if line.strip()]
    for item in result:
        # Who may eat it is for the author to say, not for the model.
        # (Without its line, all of it is the model's own.)
        line = "" if item["line"] is None else sent[item["line"]]
        item["invented"] = []
        for field in ("note", "qualifier", "food"):
            item[field], gone = ingredient_rows.without_invented(
                line, item[field], panel_states)
            item["invented"] += gone
        if line:
            item["invented"] += [
                claim for claim in ingredient_rows.added_claims(line, item["display"])
                if not any(claim.casefold() in gone.casefold() for gone in item["invented"])]
            item["display"] = line
    return jsonify({"ingredients": result})


@bp.post("/ai/nutrition/<recipe_id>")
@limiter.limit("30 per minute")
@login_required
def estimate_nutrition_endpoint(recipe_id):
    """Per-serving nutrition for one recipe: USDA arithmetic when the reference
    dataset can answer, a model estimate otherwise. Stored and returned."""
    from ..services.ai.nutrition import nutrition_for_recipe

    recipe = db.session.get(Recipe, recipe_id)
    if not recipe or recipe.group_id != current_group().id:
        return jsonify({"error": "recipe not found"}), 404
    lines = [i.display for i in recipe.ingredients]
    if not lines:
        return jsonify({"error": "add ingredients before estimating nutrition"}), 422
    # A missing provider is no longer fatal UP FRONT: with a reference dataset
    # imported there is arithmetic to do and nothing to ask a model. Only refuse
    # once the deterministic path has also declined — otherwise an install that
    # deliberately runs without AI could never see nutrition at all.
    try:
        provider = get_provider()
    except ProviderError:
        provider = None
    try:
        nutrition = nutrition_for_recipe(lines, recipe.servings, provider)
    except ProviderError as exc:
        # Our own sentence: providers never put upstream text in a ProviderError.
        return jsonify({"error": str(exc)}), 502
    if not nutrition and provider is None:
        return jsonify({"error": "no AI provider is configured, and the food "
                                 "reference data could not cover this recipe"}), 503
    recipe.nutrition = json.dumps(nutrition) if nutrition else ""
    db.session.commit()
    return jsonify({"nutrition": nutrition or None})


_PHOTO_MEDIA = {"image/jpeg", "image/png", "image/webp"}
_MAX_PHOTO_BYTES = 10 * 1024 * 1024


@bp.post("/ai/import/archive")
@limiter.limit("5 per minute")   # a single call can create hundreds of rows
@login_required
def import_archive_endpoint():
    """Bulk-import an export file from another recipe manager (Paprika
    ``.paprikarecipes``, a Tandoor or Mealie zip, or bare JSON/text files).

    Entirely offline — no keys, no model, no network. Each entry succeeds or is
    skipped with a reason; one broken entry never aborts a migration. The AI
    structuring/completion passes are deliberately NOT run here: a 300-recipe
    archive would mean hundreds of model calls, and the per-recipe "Tidy up with
    AI" button exists for the ones that need it.
    """
    from ..services import recipe_archive

    file = request.files.get("archive") or request.files.get("file")
    if not file:
        return jsonify({"error": "no file uploaded"}), 422
    blob = file.read()
    if not blob:
        return jsonify({"error": "empty file"}), 422

    payloads, skipped = recipe_archive.extract_payloads(file.filename or "", blob)
    if not payloads:
        return jsonify({"error": "no recipes found in that file",
                        "skipped": skipped[:50]}), 422

    group_id = current_group().id
    created = []
    for payload in payloads:
        entry = payload.pop("_entry", "")
        try:
            name = payload.get("name") or "Imported Recipe"
            recipe = Recipe(name=name, slug=unique_slug(Recipe, group_id, name),
                            group_id=group_id)
            db.session.add(recipe)
            _apply(recipe, {k: v for k, v in payload.items() if k != "name"})
            db.session.commit()
            created.append({"id": recipe.id, "name": recipe.name})
        except Exception:  # noqa: BLE001 - one bad entry must not kill the batch
            db.session.rollback()
            _LOGGER.exception("archive entry failed: %s", scrub(entry))
            skipped.append({"entry": entry, "reason": "could not be saved — see "
                                                      "the add-on log"})
    return jsonify({"created": created, "createdCount": len(created),
                    "skipped": skipped[:50], "skippedCount": len(skipped)}), 201


@bp.post("/ai/photo")
@limiter.limit("20 per minute")
@login_required
def photo_to_recipe_endpoint():
    """Extract a recipe from an uploaded photo (recipe card, cookbook page,
    handwritten note) using a vision-capable provider, save it, and keep the
    photo as the recipe image."""
    import base64

    from ..services.ai.recipe_import import recipe_from_image
    from .recipes import _IMAGE_EXTS, _image_path

    file = request.files.get("image") or request.files.get("file")
    if not file:
        return jsonify({"error": "no image uploaded"}), 422
    media_type = (file.mimetype or "").lower()
    if media_type not in _PHOTO_MEDIA:
        return jsonify({"error": "unsupported image type (use JPEG, PNG, or WebP)"}), 422
    data = file.read(_MAX_PHOTO_BYTES + 1)
    if not data:
        return jsonify({"error": "empty image"}), 422
    if len(data) > _MAX_PHOTO_BYTES:
        return jsonify({"error": "image too large (max 10 MB)"}), 413
    try:
        provider = get_provider()
    except ProviderError as exc:
        return jsonify({"error": _no_provider(exc)}), 503
    b64 = base64.standard_b64encode(data).decode()
    try:
        payload = recipe_from_image(b64, media_type, provider)
    except ProviderError as exc:
        # A provider without vision is a configuration mismatch (422), not an
        # upstream failure (502) — tell the user to pick a vision-capable model.
        if "does not support image" in str(exc):
            # Our own sentence: providers never put upstream text in a ProviderError.
            return jsonify({"error": str(exc)}), 422
        # Our own sentence: providers never put upstream text in a ProviderError.
        return jsonify({"error": str(exc)}), 502
    if not payload.get("ingredients"):
        return jsonify({"error": "could not find a recipe in that image"}), 422

    name = payload.get("name") or "Scanned recipe"
    recipe = Recipe(name=name, slug=unique_slug(Recipe, current_group().id, name),
                    group_id=current_group().id)
    db.session.add(recipe)
    _apply(recipe, {k: v for k, v in payload.items() if k != "name"})
    db.session.flush()  # need the id for the image filename
    ext = _IMAGE_EXTS.get(media_type, ".jpg")
    filename = f"{recipe.id}{ext}"
    try:
        with open(_image_path(filename), "wb") as fh:
            fh.write(data)
        recipe.image = filename
    except OSError:
        pass  # keeping the photo is best-effort; the transcription still saves
    db.session.commit()
    return jsonify(recipe_out(recipe)), 201


@bp.post("/ai/suggest")
@limiter.limit("30 per minute")
@login_required
def suggest():
    """Inventory-aware 'what can I cook now?' — deterministic, no provider needed.

    Ranks the group's recipes by whether the on-hand inventory (from the
    companion Edibl app) can make them: recipes that can be made outright, then
    the most ingredients on hand, then the fewest and smallest shortfalls.
    Optional ``limit`` caps the result count.

    Each suggestion keeps its presence fields (``haveCount``, ``totalCount``,
    ``missingCount``, ``coverage``, ``missing``) and adds ``canMake``,
    ``shortCount``, ``unknownCount`` and a per-line ``ingredients`` list —
    ``{ingredient, onHand, matchedOn: identity|name|null, quantity:
    enough|short|unknown, basis: compared|no_amount_required|assumed|null, shortBy:
    {quantity, unit}|null, reason, reasonText}``. ``unknown`` means the amounts could not be
    compared; it is never ``enough``, and ``reason`` (a short code) and
    ``reasonText`` (a sentence for the user) say why. Tap water is ``assumed``:
    ``enough`` without being on hand. A line that states no amount is ``enough``
    when the food is on hand, and says so in ``basis``. See
    ``services.inventory``.

    Inventory is owned by Edibl, not myMeal. With no Edibl configured this
    reports the feature as unavailable rather than ranking against nothing.
    """
    from ..services.edibl import EdiblClient
    from ..services.inventory import rank_recipes

    gid = current_group().id
    data = request.get_json(silent=True) or {}
    try:
        limit = min(int(data.get("limit", 20) or 20), 100)
    except (ValueError, TypeError):
        limit = 20

    inv = EdiblClient.from_settings().on_hand()
    if not inv["available"]:
        # 200 with a flag, not an error: this is a missing-optional-dependency,
        # and the UI should prompt to connect Edibl, not show a failure.
        return jsonify({"suggestions": [], "inventorySource": "edibl",
                        "ediblAvailable": False, "message": inv["reason"]})

    from ..services.components import component_load_opts
    recipes = (db.session.query(Recipe).filter_by(group_id=gid)
               .options(*component_load_opts()).all())
    return jsonify({"suggestions": rank_recipes(recipes, inv["items"])[:limit],
                    "inventorySource": "edibl", "ediblAvailable": True})


@bp.post("/ai/use-it-up")
@limiter.limit("30 per minute")
@login_required
def use_it_up():
    """Suggest recipes that use up soon-to-expire Edibl stock ('use it up').

    Degrades gracefully: with no Edibl connected it reports the feature as
    unavailable (200 + flag) rather than erroring. Deterministic, no provider.
    """
    from ..services.edibl import EdiblClient
    from ..services.inventory import days_left, rank_use_it_up

    gid = current_group().id
    data = request.get_json(silent=True) or {}
    try:
        days = min(max(int(data.get("days", 5) or 5), 1), 60)
    except (ValueError, TypeError):
        days = 5
    try:
        limit = min(int(data.get("limit", 10) or 10), 50)
    except (ValueError, TypeError):
        limit = 10

    inv = EdiblClient.from_settings().on_hand()
    if not inv["available"]:
        return jsonify({"suggestions": [], "expiring": [], "ediblAvailable": False,
                        "message": inv["reason"]})

    today = date.today()
    expiring = []
    for item in inv["items"]:
        dl = days_left(item.get("expiresAt"), today)
        if dl is not None and dl <= days:
            expiring.append({**item, "daysLeft": dl})
    expiring.sort(key=lambda x: x["daysLeft"])

    # Eager-load ingredients + their food so ranking doesn't fire O(N·M) queries.
    from sqlalchemy.orm import selectinload

    from ..models import RecipeIngredient
    recipes = (
        db.session.query(Recipe)
        .filter_by(group_id=gid)
        .options(selectinload(Recipe.ingredients).selectinload(RecipeIngredient.food))
        .all()
    )
    return jsonify({
        "suggestions": rank_use_it_up(recipes, expiring)[:limit],
        "expiring": expiring,
        "ediblAvailable": True,
        "days": days,
    })


@bp.post("/ai/plan")
@limiter.limit("20 per minute")
@login_required
def plan_week():
    """Generate a meal plan with the AI provider and save it as plan entries.

    Body: ``{start, days, mealTypes, servings, preferences}``. The model is
    given the group's saved recipes so it can reference them by id; meals it
    invents come through as free-text titles.
    """
    gid = current_group().id
    data = request.get_json(force=True) or {}
    try:
        provider = get_provider()
    except ProviderError as exc:
        # Our own sentence: providers never put upstream text in a ProviderError.
        return jsonify({"error": str(exc)}), 503

    start = _parse_date(data.get("start")) or date.today()
    try:
        days = max(1, min(int(data.get("days", 7) or 7), 14))
    except (ValueError, TypeError):
        days = 7
    # Coerce user input defensively — mealTypes may arrive as a string, a
    # non-list, or a list of non-strings; preferences/servings may be junk.
    raw_types = data.get("mealTypes")
    if isinstance(raw_types, str):
        raw_types = [raw_types]
    if not isinstance(raw_types, list) or not raw_types:
        raw_types = ["dinner"]
    meal_types = [str(t) for t in raw_types]
    try:
        servings = int(data.get("servings") or 0)
    except (ValueError, TypeError):
        servings = 0
    preferences = str(data.get("preferences") or "").strip()
    # Always fold in the household's saved diet/allergy preferences, even when
    # the request sends none of its own.
    stored = preferences_text(gid)
    if stored:
        preferences = f"{preferences}; {stored}".strip("; ") if preferences else stored

    # Explicit planning constraints (optional).
    try:
        max_minutes = int(data.get("maxMinutes") or 0)
    except (ValueError, TypeError):
        max_minutes = 0
    raw_exclude = data.get("exclude")
    if isinstance(raw_exclude, str):
        raw_exclude = [raw_exclude]
    exclude = [str(x).strip()[:80] for x in raw_exclude if str(x).strip()][:30] \
        if isinstance(raw_exclude, list) else []

    recipes = db.session.query(Recipe).filter_by(group_id=gid).all()
    catalog = [
        {"id": r.id, "name": r.name, "tags": [t.name for t in r.tags],
         "totalMinutes": r.total_minutes or None}
        for r in recipes
    ]

    system = (
        "You are a household meal planner. Prefer recipes from the provided "
        "catalog (reference them by their exact id). You may invent a meal as "
        "a plain title when nothing fits. Respect the stated preferences and "
        "dietary constraints STRICTLY — never plan a meal containing an excluded "
        "ingredient or one that breaks the time limit. Aim for variety: do not "
        "repeat the same recipe more than twice across the plan."
    )
    constraint_lines = ""
    if max_minutes:
        constraint_lines += (
            f"Time limit: each meal must take at most {max_minutes} minutes "
            f"(use each recipe's totalMinutes; skip or invent quicker ones).\n"
        )
    if exclude:
        constraint_lines += f"Exclude these ingredients entirely: {', '.join(exclude)}.\n"
    prompt = (
        f"Plan {days} day(s) of meals for these meal types: "
        f"{', '.join(meal_types)}.\n"
        f"Servings target: {servings or 'unspecified'}.\n"
        f"Preferences/constraints: {preferences or 'none'}.\n"
        f"{constraint_lines}\n"
        f"Available recipes (JSON): {json.dumps(catalog)}\n\n"
        'Return JSON: {"days":[{"offset":0,"meals":[{"mealType":"dinner",'
        '"recipeId":"<id or empty>","title":"<title if no recipe>"}]}]}. '
        "offset is the 0-based day number from the start date."
    )
    try:
        result = provider.complete_json(prompt, system=system, max_tokens=4096)
    except ProviderError as exc:
        # Our own sentence: providers never put upstream text in a ProviderError.
        return jsonify({"error": str(exc)}), 502

    valid_ids = {r.id for r in recipes}
    created = []
    days_out = result.get("days")
    if not isinstance(days_out, list):
        days_out = []
    for day in days_out:
        if not isinstance(day, dict):
            continue  # model returned an off-shape entry — skip it
        try:
            offset = int(day.get("offset", 0))
        except (ValueError, TypeError):
            offset = 0
        # Bound the model's offset: a large value overflows timedelta (500 AFTER
        # the paid provider call, losing the whole plan) and a moderate one
        # silently plans outside the window the user asked for.
        offset = max(0, min(offset, max(days - 1, 0)))
        entry_date = start + timedelta(days=offset)
        meals = day.get("meals")
        if not isinstance(meals, list):
            continue
        for meal in meals:
            if not isinstance(meal, dict):
                continue
            rid = meal.get("recipeId") or None
            if rid not in valid_ids:
                rid = None
            entry = MealPlanEntry(
                date=entry_date,
                # Clamped to the column widths: a verbose model reply would
                # otherwise DataError on Postgres and discard the whole plan.
                meal_type=str(meal.get("mealType") or "dinner")[:32],
                title=str(meal.get("title") or "")[:255],
                servings=servings,
                recipe_id=rid,
                group_id=gid,
            )
            db.session.add(entry)
            created.append(entry)
    db.session.commit()
    return jsonify({"entries": [mealplan_entry_out(e) for e in created]}), 201


def _parse_date(value):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
