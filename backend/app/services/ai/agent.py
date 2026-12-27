"""The conversational cooking assistant.

Runs a provider-agnostic tool-calling loop: the model decides which tool to
call, we execute it against the group's data, feed the result back as text, and
repeat until the model answers. Feeding results back as plain text (rather than
each vendor's native tool-result block) keeps the loop identical across Claude,
OpenAI, and Ollama — the same tool schema and executor drive all three, and the
MCP server (later milestone) reuses these executors.
"""
from __future__ import annotations

import json
import logging
from datetime import date

from ...extensions import db
from ...models import Recipe, MealPlanEntry, ShoppingList, ShoppingListItem
from ..edibl import EdiblClient
from ..inventory import rank_recipes
from ..preferences import preferences_text
from ..tap_water import is_tap_water
from .base import AIProvider

_log = logging.getLogger("mymeal.chat")

SYSTEM = (
    "You are myMeal, a friendly and practical home cooking assistant. Help the "
    "user find recipes, decide what to cook, plan meals, and manage their "
    "shopping list. Use the provided tools to look things up in the user's own "
    "collection before answering — don't invent recipes they don't have unless "
    "they ask you to suggest something new. When the user shares a recipe URL or "
    "pastes a recipe, use import_recipe to fetch and save it. Keep answers "
    "concise and useful. "
    "If a tool comes back with needsClarification, it means the name the user "
    "gave matches several of their recipes and NOTHING was looked up or changed. "
    "Show them the candidates and ask which they meant — never pick one yourself, "
    "even if they sound impatient or already said 'yes'. "
    "Reporting a bug: if the user says something is broken or wrong, or asks to "
    "report a bug or send feedback, walk them through it conversationally — ask "
    "(one at a time if needed) what they were doing, what went wrong, and what "
    "they expected. Once you have enough, reply with a short clear summary — a "
    "one-line title, then what happened / what they expected / any steps — and "
    "END the message with [[REPORT_BUG]] on its own line. The app strips that "
    "marker and opens the bug reporter prefilled with your summary for the user "
    "to review and submit. Only emit the marker once you actually have a summary; "
    "never just because a bug was mentioned in passing."
)

_EDIBL_PROMPT = (
    " Edibl (the food-inventory app) is connected, so you can also check what's on "
    "hand, add or use up pantry stock, and add to Edibl's shopping list using the "
    "edibl_* tools."
)

#: "Vegan butter" is not butter to whoever needs it to be vegan.
_IN_FULL = ("Something that comes from a recipe or a plan, or is missing for "
            "one, keeps every word that says which food it is: never \"butter\" "
            "for \"vegan butter\".")
#: Tap water is nothing to buy, so a line copied from a recipe leaves it out. A
#: person who wants water on the list says so, and gets it.
_ASKED_FOR = {
    "type": "boolean",
    "description": "True only when the user named this item themselves, not "
                   "when it comes from a recipe or a plan.",
}
_WATER_LEFT_OUT = {
    "leftOut": "tap water",
    "why": "Nobody buys tap water. If the user asked for it themselves, call "
           "this again with asked_for_by_name true.",
}

TOOLS = [
    {
        "name": "search_recipes",
        "description": "Search the user's saved recipes by name or keyword.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "get_recipe",
        "description": "Get full details (ingredients and steps) for one recipe "
        "by name or id.",
        "parameters": {
            "type": "object",
            "properties": {"name_or_id": {"type": "string"}},
            "required": ["name_or_id"],
        },
    },
    {
        "name": "list_inventory",
        "description": "List what food the user currently has on hand (from Edibl).",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "what_can_i_cook",
        "description": "Rank the user's recipes by whether their on-hand "
        "inventory (from Edibl) can make them. canMake is true only when every "
        "ingredient but tap water is on hand in a sufficient amount; a line whose quantity is "
        "'short' needs more (see shortBy) and 'unknown' means the amount could "
        "not be checked — never describe an unknown as enough. Each unknown "
        "line has a reasonText: tell the user that reason. Some end with what to "
        "do about it; for the others, do not say that anything would settle "
        "it. A line with basis 'assumed' is met by tap water: the recipe "
        "needs it, but the user does not need to have it recorded or buy it. "
        "When its reason is made_with_water, tell the user its reasonText. "
        "A line that "
        "states no amount ('salt, to taste') is enough when the item is on hand "
        "(basis: no_amount_required).",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "whats_for_dinner",
        "description": "Get the planned meals for a date (YYYY-MM-DD; defaults to "
        "today).",
        "parameters": {
            "type": "object",
            "properties": {"date": {"type": "string"}},
        },
    },
    {
        "name": "add_to_shopping_list",
        "description": "Add an item to the user's shopping list. " + _IN_FULL,
        "parameters": {
            "type": "object",
            "properties": {"item": {"type": "string"},
                           "asked_for_by_name": _ASKED_FOR},
            "required": ["item"],
        },
    },
    {
        "name": "create_recipe",
        "description": (
            "Create and save a NEW recipe in the user's collection. Use this "
            "when the user asks you to write/make/save a recipe. Provide the "
            "complete ingredient lines and step-by-step instructions; add short "
            "tags (cuisine, course, diet) when helpful."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "description": {"type": "string"},
                "servings": {"type": "integer"},
                "totalMinutes": {"type": "integer"},
                "ingredients": {"type": "array", "items": {"type": "string"}},
                "steps": {"type": "array", "items": {"type": "string"}},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["name", "ingredients", "steps"],
        },
    },
    {
        "name": "set_preference",
        "description": (
            "Record a household food preference so future suggestions honour it. "
            "Use whenever the user states a diet ('we're vegetarian'), an allergy "
            "('no peanuts'), a dislike ('kids hate mushrooms'), or a general note. "
            "Pass an empty value to clear that preference."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "field": {"type": "string",
                          "enum": ["diet", "allergies", "dislikes", "notes"]},
                "value": {"type": "string"},
            },
            "required": ["field", "value"],
        },
    },
    {
        "name": "import_recipe",
        "description": (
            "Fetch a recipe from a URL the user shares (or from pasted recipe "
            "text) and SAVE it to their collection. Use whenever the user gives "
            "a link to a recipe or pastes a full recipe. Extracts structured "
            "recipe data from the page (falling back to the AI provider), "
            "including the image when present."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "The recipe page URL."},
                "text": {"type": "string", "description": "Pasted recipe text (if no URL)."},
            },
        },
    },
]


def _resolve_recipe(gid, name_or_id):
    """Resolve a recipe reference, or hand back the candidates to ask about.

    Returns ``(recipe, ask)`` with exactly one side set. This goes through
    ``services.recipe_resolve`` — the same confidence policy the REST resolve
    endpoint, the MCP server and the HA integration use — rather than taking the
    first ``ilike`` hit. Reciting the wrong recipe's ingredients and steps in
    full confidence is the failure this prevents: with five chicken recipes
    saved, "the chicken one" is a question, not a match.

    Note the split the resolver is careful about: ``search_recipes`` is a
    SUMMARISING read and deliberately does not disambiguate (asking "which
    chicken?" when the user asked to see their chicken recipes would be a
    regression). ``get_recipe`` returns exactly one recipe, so it must ask.
    """
    from ..recipe_resolve import lookup

    decision = lookup(gid, str(name_or_id or ""))
    if decision["confidence"] == "high":
        return decision["match"], None
    if not decision.get("candidates"):
        return None, None
    return None, {
        "needsClarification": True,
        "message": (
            f"\"{name_or_id}\" matches several recipes. Ask which one they mean "
            f"— do not pick one. Nothing was looked up."
        ),
        "candidates": decision["candidates"],
    }


def _without_tap_water(suggestion: dict) -> dict:
    """A suggestion for the model to read out: water from the tap is not in
    the pantry, and "you are missing water" is not worth saying."""
    lines = suggestion["ingredients"]
    missing = [i["ingredient"] for i in lines
               if not i["onHand"] and i["basis"] != "assumed"]
    return {**suggestion, "missing": missing, "missingCount": len(missing),
            "haveCount": len(lines) - len(missing)}


def execute_tool(gid: str, name: str, args: dict):
    """Run one tool against the group's data. Returns a JSON-serializable value."""
    # The model may emit a non-dict (array/scalar) as arguments — never trust it.
    if not isinstance(args, dict):
        args = {}
    if name.startswith("edibl_"):
        return _edibl_tool(name, args)
    if name == "search_recipes":
        like = f"%{(args.get('query') or '').strip()}%"
        rows = (
            db.session.query(Recipe)
            .filter(Recipe.group_id == gid, Recipe.name.ilike(like))
            .order_by(Recipe.name.asc())
            .limit(15)
            .all()
        )
        return [{"id": r.id, "name": r.name} for r in rows]

    if name == "get_recipe":
        r, ask = _resolve_recipe(gid, str(args.get("name_or_id", "")))
        if ask:
            return ask
        if not r:
            return {"error": "no matching recipe"}
        return {
            "id": r.id,
            "name": r.name,
            "servings": r.servings,
            "totalMinutes": r.total_minutes,
            "ingredients": [i.display for i in r.ingredients],
            "steps": [s.text for s in r.steps],
        }

    if name == "list_inventory":
        inv = EdiblClient.from_settings().on_hand()
        if not inv["available"]:
            return {"available": False, "message": inv["reason"], "items": []}
        return {"available": True, "items": inv["items"]}

    if name == "what_can_i_cook":
        inv = EdiblClient.from_settings().on_hand()
        if not inv["available"]:
            return {"available": False, "message": inv["reason"], "suggestions": []}
        recipes = db.session.query(Recipe).filter_by(group_id=gid).all()
        return {"available": True,
                "suggestions": [_without_tap_water(s) for s in
                                rank_recipes(recipes, inv["items"])[:5]]}

    if name == "whats_for_dinner":
        try:
            when = date.fromisoformat(str(args.get("date"))[:10])
        except (ValueError, TypeError):
            when = date.today()
        entries = (
            db.session.query(MealPlanEntry)
            .filter_by(group_id=gid, date=when)
            .all()
        )
        return {
            "date": when.isoformat(),
            "meals": [
                {
                    "mealType": e.meal_type,
                    "name": e.recipe.name if e.recipe else e.title,
                }
                for e in entries
            ],
        }

    if name == "add_to_shopping_list":
        item_text = str(args.get("item", "")).strip()
        if not item_text:
            return {"error": "no item given"}
        if is_tap_water(item_text) and args.get("asked_for_by_name") is not True:
            return _WATER_LEFT_OUT
        sl = (
            db.session.query(ShoppingList)
            .filter_by(group_id=gid)
            .order_by(ShoppingList.created_at.asc())
            .first()
        )
        if not sl:
            sl = ShoppingList(name="Shopping List", group_id=gid)
            db.session.add(sl)
            db.session.flush()
        pos = (max((i.position for i in sl.items), default=-1)) + 1
        item = ShoppingListItem(display=item_text, position=pos, shopping_list_id=sl.id)
        db.session.add(item)
        # Flush, don't commit — the request handler owns the single commit so a
        # later failure in the turn rolls this back atomically. The flush
        # populates item.id, which the action chip needs so the user can undo.
        db.session.flush()
        return {"added": item_text, "list": sl.name, "itemId": item.id}

    if name == "create_recipe":
        from ...api.recipes import _apply

        title = str(args.get("name", "")).strip()
        if not title:
            return {"error": "a recipe name is required"}
        # Cap list lengths so an over-eager/adversarial model turn can't insert
        # thousands of rows.
        ings = [{"display": str(i).strip()[:500]}
                for i in (args.get("ingredients") or [])[:100] if str(i).strip()]
        steps = [{"text": str(s).strip()[:2000]}
                 for s in (args.get("steps") or [])[:100] if str(s).strip()]
        if not ings or not steps:
            return {"error": "provide both ingredients and steps"}
        recipe = Recipe(group_id=gid, name=title, slug="")
        db.session.add(recipe)
        # _apply sets name+slug, coerces the rest, and find-or-creates tags by name.
        _apply(recipe, {
            "name": title,
            "description": str(args.get("description", "")),
            "servings": args.get("servings") or 0,
            "totalMinutes": args.get("totalMinutes") or 0,
            "ingredients": ings,
            "steps": steps,
            "tags": [str(t) for t in (args.get("tags") or [])],
        })
        db.session.flush()  # request handler owns the commit; flush populates id
        return {"created": recipe.name, "recipeId": recipe.id}

    if name == "import_recipe":
        from ...api.recipes import _apply, download_image_to_recipe
        from ...utils import unique_slug
        from .base import ProviderError
        from .recipe_import import UnsafeURLError, import_recipe
        from .registry import get_provider

        url = str(args.get("url", "")).strip()
        text = str(args.get("text", "")).strip()
        if not url and not text:
            return {"error": "provide a recipe url or pasted text to import"}
        try:
            provider = get_provider()
        except ProviderError:
            provider = None  # JSON-LD URLs import without a provider
        try:
            payload = import_recipe(url=url, text=text, provider=provider)
        except UnsafeURLError as exc:
            return {"error": str(exc)}
        except ValueError:
            return {"error": "no AI provider configured to parse this recipe"}
        except ProviderError as exc:
            return {"error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - fetch/parse errors feed back, never 500
            _log.warning("recipe import failed", exc_info=exc)
            return {"error": "could not import that recipe"}
        title = payload.get("name") or "Imported Recipe"
        recipe = Recipe(name=title, slug=unique_slug(Recipe, gid, title), group_id=gid)
        db.session.add(recipe)
        _apply(recipe, {k: v for k, v in payload.items() if k != "name"})
        db.session.flush()  # request handler owns the commit; flush populates id
        if payload.get("imageUrl"):
            download_image_to_recipe(recipe, payload["imageUrl"])  # best-effort
        return {"imported": recipe.name, "recipeId": recipe.id}

    if name == "set_preference":
        from ..preferences import FIELDS, set_preferences

        field = str(args.get("field", "")).strip()
        if field not in FIELDS:
            return {"error": f"field must be one of {', '.join(FIELDS)}"}
        value = str(args.get("value", "")).strip()[:500]
        set_preferences(gid, {field: value})
        db.session.flush()  # request handler owns the commit
        return {"preferenceSet": field, "value": value}

    return {"error": f"unknown tool {name}"}


# Maps a mutating tool's result to a user-facing "action" chip — what the
# assistant actually DID, surfaced under its reply (Edibl-style), rather than a
# raw tool-name trace. Read-only tools produce no action. Returning None skips.
_ACTION_FORMATTERS = {
    "add_to_shopping_list": lambda r: (
        {"label": f'Added "{r["added"]}" to {r.get("list", "your list")}',
         "kind": "shopping", "icon": "🛒",
         # Structured undo the frontend maps to a known, safe call — NOT a raw
         # method+path from the server. Present only when we have the item id.
         **({"undo": {"kind": "shopping_item", "id": r["itemId"]}}
            if r.get("itemId") else {})}
        if r.get("added") else None
    ),
    "create_recipe": lambda r: (
        {"label": f'Created recipe "{r["created"]}"', "kind": "recipe", "icon": "📖",
         **({"undo": {"kind": "recipe", "id": r["recipeId"]}}
            if r.get("recipeId") else {})}
        if r.get("created") else None
    ),
    "import_recipe": lambda r: (
        {"label": f'Imported recipe "{r["imported"]}"', "kind": "recipe", "icon": "📥",
         **({"undo": {"kind": "recipe", "id": r["recipeId"]}}
            if r.get("recipeId") else {})}
        if r.get("imported") else None
    ),
    "set_preference": lambda r: (
        {"label": (f'Saved preference — {r["preferenceSet"]}: {r["value"]}'
                   if r.get("value") else f'Cleared {r["preferenceSet"]} preference'),
         "kind": "preference", "icon": "⚙️"}
        if r.get("preferenceSet") else None
    ),
    # Cross-app (Edibl) mutations — all undoable via the server undo-proxy
    # (POST /ai/chat/undo -> Edibl), because the browser can't reach Edibl. The
    # undo descriptor is present only when we have the ids needed to reverse.
    "edibl_add_stock": lambda r: (
        {"label": f'Added {r.get("quantity", 1)} {r.get("unit", "")} '
                  f'{r["added"]} to the Edibl pantry'.replace("  ", " "),
         "kind": "stock", "icon": "🥫",
         **({"undo": {"kind": "edibl_stock", "id": r["lotId"]}}
            if r.get("lotId") else {})}
        if r.get("added") else None
    ),
    "edibl_record_consumption": lambda r: (
        {"label": f'Recorded {r["consumed"]} {r.get("outcome", "eaten")} in Edibl',
         "kind": "consume", "icon": "🍽️",
         **({"undo": {"kind": "edibl_unconsume", "lotId": r["lotId"],
                      "consumptionId": r["consumptionId"], "amount": r.get("amount")}}
            if r.get("lotId") and r.get("consumptionId") else {})}
        if r.get("consumed") else None
    ),
    "edibl_add_to_shopping": lambda r: (
        {"label": f'Added {r["addedToShopping"]} to Edibl\'s shopping list',
         "kind": "shopping", "icon": "🛒",
         **({"undo": {"kind": "edibl_shopping", "id": r["shoppingId"]}}
            if r.get("shoppingId") else {})}
        if r.get("addedToShopping") else None
    ),
}


def run_tool(gid: str, name: str, args) -> dict:
    """Execute one tool inside its own SAVEPOINT, never raising.

    Tools only ``flush`` — the request owns the single commit — so without a
    nested transaction one bad tool corrupts the whole turn two ways:

    * a tool that writes and *then* fails leaves its partial write staged, and
      the request's commit persists it. The ``{"error": ...}`` we hand back to
      the model is then a lie: the row is really there.
    * a tool whose own ``flush`` fails (a constraint violation) puts the session
      in a failed state, so every later tool AND the final commit raise
      ``PendingRollbackError`` — a 500, which the chat spec (§8) forbids: "a
      tool failure MUST be caught and fed back to the model as {"error": …} —
      it MUST NOT 500 the turn".

    The SAVEPOINT scopes both failures to the one tool, so the rest of the turn
    proceeds on a usable session.
    """
    try:
        with db.session.begin_nested():
            return execute_tool(gid, name, args)
    except Exception as exc:  # noqa: BLE001 - feed errors back, never 500
        # `trace` is returned to the browser and persisted as tool_trace, so the
        # exception text must not ride along: an ORM error's str() carries the
        # SQL statement and bound parameters, a connection error the DSN.
        # execute_tool returns a curated {"error": ...} for every expected case,
        # so reaching here is an unexpected failure — log it (scrubbed by the
        # global formatter) and hand the model a generic message.
        _log.warning("chat tool %s failed", name, exc_info=exc)
        return {"error": f"{name} failed unexpectedly"}


def actions_from_trace(trace: list[dict]) -> list[dict]:
    """Derive action chips from the tool trace (mutations only)."""
    actions = []
    for step in trace:
        fmt = _ACTION_FORMATTERS.get(step.get("tool"))
        if not fmt:
            continue
        action = fmt(step.get("result") or {})
        if action:
            actions.append(action)
    return actions


# --------------------------------------------------------------------------- #
# Edibl bridge — pantry management, ONLY advertised when Edibl is connected.
# A standalone myMeal never sees these tools, so there is no dependency on the
# two apps being deployed together. Each call is bounded and degrades to an
# {available: False} message when Edibl is unreachable. Cross-app mutations are
# surfaced as action chips but are NOT undoable here (myMeal's undo runs in the
# browser, which can't reach Edibl — undo those from Edibl's own chat).
# --------------------------------------------------------------------------- #
_EDIBL_TOOLS = [
    {"name": "edibl_do_i_have",
     "description": "Check whether an ingredient is on hand in Edibl (how much, where).",
     "parameters": {"type": "object", "properties": {
         "ingredient": {"type": "string"}}, "required": ["ingredient"]}},
    {"name": "edibl_whats_in_stock",
     "description": "List what food is on hand in Edibl (optionally filtered by name).",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}}}},
    {"name": "edibl_expiring_soon",
     "description": "List Edibl items expiring within N days.",
     "parameters": {"type": "object", "properties": {"days": {"type": "integer"}}}},
    {"name": "edibl_add_stock",
     "description": "Add food to the Edibl pantry (e.g. after shopping). Expiry auto-estimated.",
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string"}, "quantity": {"type": "number"},
         "unit": {"type": "string"}, "category": {"type": "string"},
         "storage_method": {"type": "string"}, "location": {"type": "string"},
         "freshness": {"type": "string"}}, "required": ["name"]}},
    {"name": "edibl_record_consumption",
     "description": "Record that Edibl food was eaten, spoiled, expired, or discarded.",
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string"}, "quantity": {"type": "number"},
         "outcome": {"type": "string"}}, "required": ["name"]}},
    {"name": "edibl_add_to_shopping",
     "description": "Add an item to Edibl's shopping list. " + _IN_FULL,
     "parameters": {"type": "object", "properties": {
         "name": {"type": "string"}, "quantity": {"type": "number"},
         "unit": {"type": "string"}, "asked_for_by_name": _ASKED_FOR},
         "required": ["name"]}},
]


def _edibl_connected() -> bool:
    try:
        return EdiblClient.from_settings().configured
    except Exception:  # noqa: BLE001 — no config/context
        return False


def _sibling_tools() -> list[dict]:
    """Edibl tools, only when Edibl is connected — standalone myMeal shows none."""
    return _EDIBL_TOOLS if _edibl_connected() else []


def _edibl_reason(res: dict) -> str:
    if res.get("reachable"):
        return f"Edibl responded with an error ({res.get('error')})."
    return f"Edibl is unreachable ({res.get('error')})."


def _to_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _edibl_tool(name: str, args: dict):
    """Execute one Edibl management tool via the sibling client."""
    client = EdiblClient.from_settings()
    if not client.configured:
        return {"available": False, "message": "Edibl (inventory) isn't connected."}

    if name == "edibl_do_i_have":
        res = client.have(str(args.get("ingredient", "")))
        return res.get("data") if res.get("ok") else {
            "available": False, "message": _edibl_reason(res)}

    if name == "edibl_whats_in_stock":
        stock = client.get_stock()
        if not stock.get("ok"):
            return {"available": False, "message": _edibl_reason(stock)}
        items = stock["items"]
        q = str(args.get("query", "")).strip().lower()
        if q:
            items = [i for i in items if q in (i.get("name") or "").lower()]
        return {"items": items[:60]}

    if name == "edibl_expiring_soon":
        res = client.expiring(_to_int(args.get("days"), 5))
        if not res.get("ok"):
            return {"available": False, "message": _edibl_reason(res)}
        data = res.get("data") or {}
        # Edibl may return a bare list or {"items": [...]} — handle both.
        items = data if isinstance(data, list) else data.get("items", [])
        return {"items": items}

    if name == "edibl_add_stock":
        res = client.add_stock(
            str(args.get("name", "")).strip(),
            quantity=args.get("quantity") or 1, unit=args.get("unit") or "count",
            category=args.get("category") or "other",
            storage_method=args.get("storage_method") or "refrigerated",
            location=args.get("location") or "", freshness=args.get("freshness") or "")
        if not res.get("ok"):
            return {"error": _edibl_reason(res)}
        lot = res.get("data") or {}
        return {"added": args.get("name"), "quantity": args.get("quantity") or 1,
                "unit": args.get("unit") or "count", "lotId": lot.get("id")}

    if name == "edibl_record_consumption":
        lot = client.find_lot(str(args.get("name", "")))
        if not lot:
            return {"error": f"No Edibl stock matching '{args.get('name')}'."}
        res = client.consume(lot["id"], quantity=args.get("quantity") or 1,
                             outcome=args.get("outcome") or "eaten")
        if not res.get("ok"):
            return {"error": _edibl_reason(res)}
        data = res.get("data") or {}
        return {"consumed": (lot.get("product") or {}).get("name") or args.get("name"),
                "quantity": args.get("quantity") or 1,
                "outcome": args.get("outcome") or "eaten",
                "lotId": lot["id"], "consumptionId": data.get("consumptionId"),
                "amount": data.get("consumedAmount")}

    if name == "edibl_add_to_shopping":
        if is_tap_water(str(args.get("name", ""))) \
                and args.get("asked_for_by_name") is not True:
            return _WATER_LEFT_OUT
        res = client.add_shopping(str(args.get("name", "")).strip(),
                                  quantity=args.get("quantity") or 1,
                                  unit=args.get("unit") or "count")
        if not res.get("ok"):
            return {"error": _edibl_reason(res)}
        item = res.get("data") or {}
        return {"addedToShopping": args.get("name"), "shoppingId": item.get("id")}

    return {"error": f"unknown edibl tool {name}"}


def run_chat(
    gid: str,
    provider: AIProvider,
    history: list[dict],
    user_message: str,
    max_iters: int = 6,
) -> dict:
    """Drive one assistant turn (with tool use) and return the reply + trace.

    ``history`` is prior {role, content} messages. Returns
    ``{"reply": str, "trace": [ {tool, args, result}... ]}``.
    """
    messages = list(history) + [{"role": "user", "content": user_message}]
    trace: list[dict] = []
    # Add Edibl tools only when Edibl is connected, so standalone myMeal is
    # unchanged and never depends on Edibl being deployed alongside it.
    connected = _edibl_connected()
    tools = TOOLS + _EDIBL_TOOLS if connected else TOOLS
    system = SYSTEM + _EDIBL_PROMPT if connected else SYSTEM
    # Fold in the household's saved food preferences so suggestions respect the
    # diet and never include a stated allergen.
    prefs = preferences_text(gid)
    if prefs:
        system += (
            f" This household's food preferences (honour them; never suggest a "
            f"listed allergen): {prefs}."
        )

    for _ in range(max_iters):
        result = provider.chat(messages, system=system, tools=tools)
        if not result.tool_calls:
            return {"reply": result.content or "", "trace": trace}
        # Record the assistant's intent, then run each tool and feed results back.
        messages.append(
            {"role": "assistant", "content": result.content or "(using tools)"}
        )
        for call in result.tool_calls:
            output = run_tool(gid, call.name, call.arguments)
            trace.append(
                {"tool": call.name, "args": call.arguments, "result": output}
            )
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Result of {call.name}({json.dumps(call.arguments)}): "
                        f"{json.dumps(output)}"
                    ),
                }
            )
    # Exhausted the loop — ask once more for a plain answer.
    final = provider.chat(messages, system=system)
    return {"reply": final.content or "", "trace": trace}


def run_chat_stream(gid, provider, history, user_message, max_iters=6):
    """Streaming variant of :func:`run_chat`.

    Yields ``{"type":"delta","text"}`` / ``{"type":"tool","name"}`` events and a
    terminal ``{"type":"done","reply","trace"}``. Same tool loop as
    :func:`run_chat` (Edibl tools + prefs folded in identically); each model turn
    is streamed live. The caller owns the single commit — tools only ``flush``."""
    messages = list(history) + [{"role": "user", "content": user_message}]
    trace: list[dict] = []
    connected = _edibl_connected()
    tools = TOOLS + _EDIBL_TOOLS if connected else TOOLS
    system = SYSTEM + _EDIBL_PROMPT if connected else SYSTEM
    prefs = preferences_text(gid)
    if prefs:
        system += (
            f" This household's food preferences (honour them; never suggest a "
            f"listed allergen): {prefs}."
        )

    def _turn(use_tools: bool):
        result = None
        for ev in provider.chat_stream(messages, system=system,
                                       tools=(tools if use_tools else None)):
            if ev["type"] == "delta":
                if ev["text"]:
                    yield {"type": "delta", "text": ev["text"]}
            elif ev["type"] == "final":
                result = ev["result"]
        yield {"type": "_result", "result": result}

    for _ in range(max_iters):
        result = None
        for ev in _turn(True):
            if ev["type"] == "_result":
                result = ev["result"]
            else:
                yield ev
        if result is None or not result.tool_calls:
            yield {"type": "done", "reply": (result.content if result else ""), "trace": trace}
            return
        messages.append({"role": "assistant", "content": result.content or "(using tools)"})
        for call in result.tool_calls:
            yield {"type": "tool", "name": call.name}
            output = run_tool(gid, call.name, call.arguments)
            trace.append({"tool": call.name, "args": call.arguments, "result": output})
            messages.append({"role": "user", "content": (
                f"Result of {call.name}({json.dumps(call.arguments)}): "
                f"{json.dumps(output)}")})
    result = None
    for ev in _turn(False):
        if ev["type"] == "_result":
            result = ev["result"]
        else:
            yield ev
    yield {"type": "done", "reply": (result.content if result else ""), "trace": trace}
