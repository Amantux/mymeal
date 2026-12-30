"""Client for a companion Edibl instance (github.com/Amantux/edibl).

Edibl is myMeal's sibling: it tracks the real food inventory (what is on hand,
how fresh). myMeal plans meals and shopping. The two fit together directly —
Edibl already ships myMeal-named endpoints
(``POST /integrations/mymeal/plan``, ``POST /integrations/mymeal/pull``), and
this is myMeal's half of that contract.

Two directions:
  * PUSH — myMeal sends planned ingredients to Edibl's
    ``/integrations/mymeal/plan`` so Edibl can reconcile them against stock.
  * PULL — myMeal reads Edibl's ``/stock`` so pantry-aware features reflect
    real, fresh inventory.

Everything here is bounded and never raises into a request: an unreachable or
unconfigured Edibl degrades to "integration unavailable", exactly like an
absent AI provider. It never takes myMeal down.
"""
from __future__ import annotations

import logging
import math

import httpx

logger = logging.getLogger(__name__)

#: The base units Edibl's ``baseQuantity`` may be expressed in. Anything else is
#: not the contract and is dropped rather than interpreted.
_BASE_UNITS = frozenset({"g", "ml", "count"})
#: A foodcore key is "<provider>:<source id>". Capped because it arrives from
#: another service and ends up as a dict key (Edibl caps its own at the same
#: width, the column's).
_KEY_MAX = 128
#: The most stock ``get_stock`` will take in. A household's pantry is a few
#: hundred lots; these are an order of magnitude past a large one, and a long
#: way short of what pins a worker — every consumer walks the whole list, and
#: "what can I cook" walks it against every recipe. Past either, the answer is
#: "unavailable", with the reason logged and shown: truncating instead would
#: report whatever fell off the end as missing.
_STOCK_MAX_ROWS = 5000
#: Edibl's own column is 255 wide; anything longer is not a brand.
_BRAND_LEN = 255
_STOCK_MAX_BYTES = 32 * 1024 * 1024
#: The deepest a body may nest and still be Edibl's answer. A real response is
#: a handful of levels (``{"items": [{"product": {...}}]}``); one nested
#: thousands deep is a decoder bomb, not a stock list. Whether the
#: interpreter's ``json`` module happens to raise on it is not something the
#: answer may depend on — CPython's C scanner parses 5,000 levels happily, so
#: the client sets its own bound and refuses past it.
_MAX_NESTING = 64

#: The quantity kinds Edibl defines (its ADR-0002). Anything else is not one.
_QUANTITY_KINDS = frozenset({"exact", "estimated", "approximate", "presence",
                             "unknown"})


def _number(value) -> float | None:
    """A finite, non-boolean number as a float, or None.

    Everything read from another service is checked before it is compared with
    anything: ``json`` happily parses ``NaN`` and ``Infinity``, ``True`` is an
    ``int`` in Python, and a string "5" is not an amount. None means "no usable
    number", which downstream is *unknown* — never zero and never enough.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:   # json parses an integer of any length
        return None
    return number if math.isfinite(number) else None


def _unusable(reason: str) -> dict:
    """Edibl answered and the answer cannot be used. Logged here, once; the
    reason is this module's own wording, never the response's."""
    logger.warning("edibl response rejected: %s", reason)
    return {"ok": False, "configured": True, "reachable": True,
            "unusable": True, "error": reason}


def _not_edibl() -> dict:
    """A 200 whose body is not an Edibl answer — not JSON, or JSON nested past
    anything Edibl sends. Classified "unreachable": the URL points at something
    that isn't Edibl, which is not Edibl telling us anything."""
    return {"ok": False, "configured": True, "reachable": False,
            "error": "not an Edibl endpoint (non-JSON response)"}


def _nests_deeper_than(value, limit: int) -> bool:
    """Does `value` nest more than `limit` levels? Walked with an explicit
    stack, never recursion: the body that gets here is one that is too deep."""
    stack = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if depth > limit:
            return True
        children = (node.values() if isinstance(node, dict)
                    else node if isinstance(node, list) else ())
        stack.extend((child, depth + 1) for child in children)
    return False


def _food_identity(row: dict) -> dict | None:
    """``product.foodIdentity`` as ``{foodKey, datasetVersion}``, or None.

    None for an Edibl too old to send one, for a product with no identity, and
    for anything malformed — all three mean "match this lot by name".
    """
    product = row.get("product")
    raw = product.get("foodIdentity") if isinstance(product, dict) else None
    if not isinstance(raw, dict):
        return None
    key, version = raw.get("foodKey"), raw.get("datasetVersion")
    if not isinstance(key, str) or not key.strip() or len(key) > _KEY_MAX:
        return None
    return {"foodKey": key.strip(),
            "datasetVersion": version.strip() if isinstance(version, str) else ""}


def _base_quantity(row: dict) -> dict | None:
    """``baseQuantity`` as ``{value, unit}`` with unit g / ml / count, or None.

    None for an Edibl too old to send one, for a lot Edibl itself cannot put a
    number on ("some flour", "2 cans"), and for anything malformed. A negative
    amount is not a supply and is dropped with the rest.
    """
    raw = row.get("baseQuantity")
    if not isinstance(raw, dict):
        return None
    value, unit = _number(raw.get("value")), raw.get("unit")
    if value is None or value < 0:
        return None
    # A str first: a list or an object here is unhashable, and `in` would raise.
    if not isinstance(unit, str) or unit not in _BASE_UNITS:
        return None
    return {"value": value, "unit": unit}


class EdiblClient:
    def __init__(self, base_url: str, token: str, timeout: float = 10.0):
        self.base_url = (base_url or "").rstrip("/")
        self.token = token or ""
        self.timeout = timeout

    @classmethod
    def from_settings(cls, settings=None) -> "EdiblClient":
        """Build from the effective config: this group's DB overrides (set in
        the UI) merged onto the env / add-on defaults, so a connection set in
        Home Assistant OR the UI is honored."""
        from .ai.settings_access import resolved
        from .edibl_config import effective

        cfg = resolved(settings)
        gid = None
        try:
            from flask import g, has_request_context
            gid = g.current_group.id if (has_request_context()
                                         and getattr(g, "current_group", None)) else None
        except Exception:  # noqa: BLE001
            gid = None
        eff = effective(cfg, gid)
        return cls(eff["url"], eff["token"], timeout=float(cfg.HTTP_TIMEOUT_SECONDS))

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def _headers(self) -> dict:
        # Edibl authenticates callers with Authorization: Bearer <token>
        # (its tokens API), the same scheme myMeal accepts. No token is valid
        # only if Edibl itself runs with auth disabled behind ingress.
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def _finish(self, call, max_bytes: int | None = None) -> dict:
        """Run an httpx call and classify the outcome as {ok, reachable, ...}.

        `ok` is True ONLY on a 2xx with a body. `reachable` distinguishes
        "server answered with an error" (True — e.g. 401/500) from "could not
        reach the server" (False). Callers that need USABLE data must check
        `ok`, not `reachable`: a 401 is reachable but useless, and treating it
        as success is how a bad token silently became "empty inventory".
        """
        if not self.configured:
            return {"ok": False, "configured": False, "reachable": False}
        # SSRF at the point of USE: the base URL arrives from a DB Setting the
        # operator edits, which never passes the API's save-time check when set
        # via env/options. llm_url_ok blocks link-local (169.254.169.254) while
        # allowing loopback/private LAN, where a sibling Edibl add-on legitimately
        # runs. Refuse BEFORE the bearer token is attached to the request.
        from .ai.url_guard import llm_url_ok
        ok, _err = llm_url_ok(self.base_url)
        if not ok:
            return {"ok": False, "configured": True, "reachable": False,
                    "error": "connected-app URL is not allowed"}
        try:
            r = call()
            r.raise_for_status()
            if max_bytes is not None and len(r.content) > max_bytes:
                return _unusable(
                    f"its response is too large to use ({len(r.content)} bytes; "
                    f"the limit is {max_bytes})")
            try:
                data = r.json()
            except (ValueError, RecursionError):
                # A 200 that isn't JSON means the URL points at something that
                # isn't Edibl (ingress root, captive portal, wrong port). That is
                # "unreachable", not a 500 — this client's contract is to never
                # raise at the caller. JSON nested past the interpreter's
                # recursion limit is not something Edibl sends either.
                logger.warning("edibl returned non-JSON from %s", r.request.url)
                return _not_edibl()
            if _nests_deeper_than(data, _MAX_NESTING):
                # JSON, but nested past anything Edibl sends — and whether the
                # decoder raises on such a body is a property of the interpreter
                # (CPython 3.12 parses 5,000 levels of arrays without complaint).
                # Refuse on this client's own bound so the classification does
                # not depend on which build is running.
                logger.warning("edibl returned a body nested too deeply from %s",
                               r.request.url)
                return _not_edibl()
            return {"ok": True, "configured": True, "reachable": True, "data": data}
        except httpx.HTTPStatusError as exc:
            logger.warning("edibl request -> HTTP %s", exc.response.status_code)
            return {"ok": False, "configured": True, "reachable": True,
                    "error": f"HTTP {exc.response.status_code}", "status": exc.response.status_code}
        except httpx.HTTPError as exc:
            logger.warning("edibl request failed: %s", exc)
            from .ai.base import safe_upstream_detail
            return {"ok": False, "configured": True, "reachable": False,
                    "error": safe_upstream_detail(exc)}

    def _get(self, path: str, params: dict | None = None,
             max_bytes: int | None = None) -> dict:
        return self._finish(lambda: httpx.get(
            f"{self.base_url}{path}", params=params,
            headers=self._headers(), timeout=self.timeout), max_bytes)

    def _post(self, path: str, payload: dict) -> dict:
        return self._finish(lambda: httpx.post(
            f"{self.base_url}{path}", json=payload,
            headers=self._headers(), timeout=self.timeout))

    def _put(self, path: str, payload: dict) -> dict:
        return self._finish(lambda: httpx.put(
            f"{self.base_url}{path}", json=payload,
            headers=self._headers(), timeout=self.timeout))

    def _delete(self, path: str) -> dict:
        """DELETE returns 204 with no body, so don't run it through ``_finish``
        (which parses JSON). Classified the same {ok, reachable, ...} way."""
        if not self.configured:
            return {"ok": False, "configured": False, "reachable": False}
        # SSRF at the point of USE: the base URL arrives from a DB Setting the
        # operator edits, which never passes the API's save-time check when set
        # via env/options. llm_url_ok blocks link-local (169.254.169.254) while
        # allowing loopback/private LAN, where a sibling Edibl add-on legitimately
        # runs. Refuse BEFORE the bearer token is attached to the request.
        from .ai.url_guard import llm_url_ok
        ok, _err = llm_url_ok(self.base_url)
        if not ok:
            return {"ok": False, "configured": True, "reachable": False,
                    "error": "connected-app URL is not allowed"}
        try:
            r = httpx.delete(f"{self.base_url}{path}",
                             headers=self._headers(), timeout=self.timeout)
            r.raise_for_status()
            return {"ok": True, "configured": True, "reachable": True}
        except httpx.HTTPStatusError as exc:
            logger.warning("edibl DELETE -> HTTP %s", exc.response.status_code)
            return {"ok": False, "configured": True, "reachable": True,
                    "error": f"HTTP {exc.response.status_code}",
                    "status": exc.response.status_code}
        except httpx.HTTPError as exc:
            logger.warning("edibl DELETE failed: %s", exc)
            from .ai.base import safe_upstream_detail
            return {"ok": False, "configured": True, "reachable": False,
                    "error": safe_upstream_detail(exc)}

    # -- operations --------------------------------------------------------

    def status(self) -> dict:
        """Configured + reachable, for the Settings UI and a health signal.

        Reachability is a cheap GET; a down Edibl reports reachable=False rather
        than raising.
        """
        if not self.configured:
            return {"configured": False, "reachable": False}
        probe = self._get("/api/v1/integrations/status")
        return {"configured": True, "reachable": probe.get("reachable", False),
                "ok": probe.get("ok", False), "url": self.base_url,
                # Surface the error (e.g. HTTP 401) when the server answered but
                # not with usable data, so a bad token is diagnosable.
                "detail": probe.get("data") if probe.get("ok") else probe.get("error")}

    def look_up_food(self, name: str) -> dict:
        """Ask Edibl what is known about a food, a web search included. Edibl's
        docs/food-lookup.md has the answer's shape; it can take 90 seconds, and the
        search can cost the household money."""
        self.timeout = max(self.timeout, 95.0)
        return self._post("/api/v1/products/lookup", {"name": name, "web": True})

    def push_plan(self, items: list[dict], meal: str = "", source: str = "mymeal") -> dict:
        """Send planned ingredients to Edibl. Matches Edibl's documented body:
        {meal?, source?, items:[{name, quantity?, unit?, neededBy?, sourceRef?}]}."""
        return self._post("/api/v1/integrations/mymeal/plan",
                          {"meal": meal, "source": source, "items": items})

    def on_hand(self) -> dict:
        """Inventory for recipe matching. Returns
        {available: bool, reason?: str, items: [{name,...}]}.

        `available` is False (with a reason) when Edibl is not configured or
        unreachable, so callers can tell the user to connect Edibl instead of
        silently ranking against an empty inventory.
        """
        if not self.configured:
            return {"available": False, "items": [],
                    "reason": "Edibl is not configured. Inventory-aware features "
                              "need a companion Edibl instance (set MYMEAL_EDIBL_URL)."}
        stock = self.get_stock()
        # Gate on `ok`, not `reachable`: a 401 (bad token) or 500 is reachable
        # but did NOT give us inventory, so the feature is unavailable — never
        # rank against a falsely-empty stock and claim Edibl is fine.
        if not stock.get("ok"):
            if stock.get("unusable"):
                reason = f"Edibl answered, but {stock.get('error')}."
            elif stock.get("reachable"):
                reason = (f"Edibl responded with an error ({stock.get('error')}). "
                          "Check MYMEAL_EDIBL_API_TOKEN and that Edibl is healthy.")
            else:
                reason = f"Edibl is configured but unreachable: {stock.get('error')}"
            return {"available": False, "items": [], "reason": reason}
        return {"available": True, "items": stock["items"]}

    def get_stock(self) -> dict:
        """Read Edibl's current stock, normalised to myMeal's pantry shape:
        {name, quantity, unit, expiresAt} plus, when Edibl sends them,
        ``foodIdentity``, ``baseQuantity``, ``quantityKind`` and ``brand``. Returns
        {configured, reachable, items}.

        The extra keys are the pantry-match contract (Edibl's
        docs/integration.md §1a). They are ADDED ONLY WHEN PRESENT AND VALID:
        an Edibl old enough to send none of them produces exactly the four-key
        item this method has always returned — so every consumer written
        against that shape, and the matcher's name/presence fallback, see no
        difference at all.
        """
        res = self._get("/api/v1/stock", max_bytes=_STOCK_MAX_BYTES)
        if not res.get("ok"):
            # Reachable-but-errored (401/500), unreachable and unusable all
            # mean "no usable stock". Carry ok/reachable/error through so
            # callers can tell the user which it was.
            return {"ok": False, "configured": self.configured,
                    "reachable": res.get("reachable", False),
                    "error": res.get("error"), "items": [],
                    **({"unusable": True} if res.get("unusable") else {})}
        # Everything below reads a body somebody else wrote. A reachable Edibl
        # that sends the wrong shape is unusable, not a 500: a body that is
        # not an object, or whose `items` is not a list, is not a stock
        # response; a row that is not an object with a name is skipped like a
        # blank one. (An empty body — null, {} — is an empty pantry, as it
        # always was.)
        data = res.get("data") or {}
        raw = data.get("items", []) if isinstance(data, dict) else None
        if not isinstance(raw, list):
            return {**_unusable("its stock response was not in the expected form"),
                    "items": []}
        if len(raw) > _STOCK_MAX_ROWS:
            return {**_unusable(
                f"its stock is too large to use ({len(raw)} lots; the limit "
                f"is {_STOCK_MAX_ROWS})"), "items": []}
        items = []
        for row in raw:
            if not isinstance(row, dict):
                continue
            product = row.get("product")
            name = row.get("name") or (
                product.get("name") if isinstance(product, dict) else None)
            name = name.strip() if isinstance(name, str) else ""
            if not name:
                continue
            item = {
                "name": name,
                "quantity": row.get("quantity"),
                "unit": row.get("unit"),
                "expiresAt": row.get("expiryDate") or row.get("expiresAt"),
            }
            identity, base = _food_identity(row), _base_quantity(row)
            if identity:
                item["foodIdentity"] = identity
            if base:
                item["baseQuantity"] = base
            # How sure Edibl is of the amount. The matcher reads exactly one
            # value of it: "unknown" is Edibl saying it does not know whether
            # there is any, which is not the same as having some.
            kind = row.get("quantityKind")
            if isinstance(kind, str) and kind in _QUANTITY_KINDS:
                item["quantityKind"] = kind
            # Who made it, which is what lets "Lurpak Butter" be butter.
            brand = product.get("brand") if isinstance(product, dict) else None
            if isinstance(brand, str) and 0 < len(brand.strip()) <= _BRAND_LEN:
                item["brand"] = brand.strip()
            items.append(item)
        return {"ok": True, "configured": True, "reachable": True, "items": items}

    # -- management (only reached when the user has connected Edibl) --------

    def have(self, ingredient: str) -> dict:
        """Do we have an ingredient, how much, where? Wraps Edibl's /have."""
        return self._get("/api/v1/have", {"ingredient": ingredient})

    def expiring(self, days: int = 5) -> dict:
        """Items expiring within N days (Edibl's /dashboard/expiring)."""
        return self._get("/api/v1/dashboard/expiring", {"days": days})

    def _location_id(self, location: str):
        """Resolve a location NAME to its id (Edibl's POST/PUT want locationId)."""
        if not location:
            return None
        res = self._get("/api/v1/locations")
        if not res.get("ok"):
            return None
        for loc in (res.get("data") or []):
            if (loc.get("name") or "").lower() == location.lower():
                return loc.get("id")
        return None

    def find_lot(self, name: str) -> dict | None:
        """Soonest-to-expire active lot whose product name contains `name`
        (Edibl returns /stock soonest-expiry first). Mirrors edibl_mcp._find_lot."""
        res = self._get("/api/v1/stock")
        if not res.get("ok"):
            return None
        q = (name or "").lower()
        for it in (res.get("data") or {}).get("items", []):
            prod = it.get("product") or {}
            if prod.get("name") and q in prod["name"].lower():
                return it
        return None

    def add_stock(self, name: str, quantity: float = 1, unit: str = "count",
                  category: str = "other", storage_method: str = "refrigerated",
                  location: str = "", freshness: str = "", source: str = "") -> dict:
        """Add a lot to Edibl. Returns the {ok, data} envelope (data is the lot,
        with an id for undo). Expiry is auto-estimated server-side."""
        body = {"productName": name, "quantity": quantity, "unit": unit,
                "category": category, "storageMethod": storage_method,
                "freshness": freshness, "source": source}
        loc = self._location_id(location)
        if loc:
            body["locationId"] = loc
        return self._post("/api/v1/stock", body)

    def update_stock(self, lot_id: str, fields: dict) -> dict:
        """Edit an existing lot by id (only the given fields)."""
        return self._put(f"/api/v1/stock/{lot_id}", fields)

    def consume(self, lot_id: str, quantity: float = 1, outcome: str = "eaten") -> dict:
        """Record consumption from a lot (feeds runout + shelf-life learning).
        The response's data carries `consumptionId`/`consumedAmount` for undo."""
        return self._post(f"/api/v1/stock/{lot_id}/consume",
                          {"quantity": quantity, "outcome": outcome})

    def unconsume(self, lot_id: str, consumption_id=None, amount: float = 0) -> dict:
        """Reverse a consumption: restore `amount` to the lot and delete the
        ConsumptionEvent (used to undo a record-consumption)."""
        body = {"amount": amount}
        if consumption_id:
            body["consumptionId"] = consumption_id
        return self._post(f"/api/v1/stock/{lot_id}/unconsume", body)

    def delete_stock(self, lot_id: str) -> dict:
        """Remove a lot by id (used to undo an add)."""
        return self._delete(f"/api/v1/stock/{lot_id}")

    def add_shopping(self, name: str, quantity: float = 1, unit: str = "count") -> dict:
        """Add an item to Edibl's shopping list. Response data carries the item id."""
        return self._post("/api/v1/shopping",
                          {"name": name, "quantity": quantity, "unit": unit})

    def delete_shopping(self, item_id: str) -> dict:
        """Remove an Edibl shopping item by id (used to undo an add)."""
        return self._delete(f"/api/v1/shopping/{item_id}")
