"""The MCP sidecar acts as ONE household: every outbound REST call carries the one
MYMEAL_MCP_API_TOKEN (or, with none, the REST API's shared local user). So an
inbound key is only acceptable if it belongs to that same household — otherwise
a key minted by household B authorises calls executed against household A.

These tests drive the real outbound path (the sidecar's httpx client pointed at
the Flask app over WSGI) and mint every key through `POST /tokens` as a
registered owner, so "which household" is answered by the REST API itself.
"""
import asyncio
import json
import logging
from types import SimpleNamespace

import httpx
import pytest

import mcp_server


def _register(app, email):
    c = app.test_client()
    c.post("/api/v1/users/register",
           json={"email": email, "password": "password", "name": email})
    jwt = c.post("/api/v1/users/login",
                 json={"username": email, "password": "password"}).get_json()["token"]
    c.environ_base["HTTP_AUTHORIZATION"] = jwt
    return c


def _mint(client, scope="full", access="write"):
    r = client.post("/api/v1/tokens", json={"name": "k", "scope": scope, "access": access})
    assert r.status_code == 201, r.get_json()
    return r.get_json()["token"]


@pytest.fixture()
def households(app, monkeypatch):
    """Operator A registers (first household ⇒ instance admin) and hands the
    sidecar one of their own keys as MYMEAL_MCP_API_TOKEN, as a standalone
    operator does; stranger B registers their own household.
    Returns (a_client, b_client)."""
    a = _register(app, "a@a.test")
    outbound = _mint(a, "full")
    b = _register(app, "b@b.test")
    http = httpx.Client(transport=httpx.WSGITransport(app=app),
                        base_url="http://testserver/api/v1",
                        headers={"Authorization": f"Bearer {outbound}"}, timeout=15)
    monkeypatch.setattr(mcp_server, "_get_app", lambda: app)
    monkeypatch.setattr(mcp_server, "_HTTP", http)
    monkeypatch.setattr(mcp_server, "_OUTBOUND_GROUP_ID", None)
    monkeypatch.setattr(mcp_server, "_OUTBOUND_RETRY_AT", 0.0)
    yield a, b
    http.close()


def _run_guard(raw, tool):
    """One tools/call through the guard on the externally-exposed path (where a
    key is mandatory). Returns (status or None, reached_the_app)."""
    result = {"code": None, "passed": False}

    async def inner(scope, receive, send):
        result["passed"] = True

    prev = mcp_server._expose_external
    mcp_server._expose_external = lambda: True
    try:
        guarded = mcp_server._guard(inner, server_token="")
    finally:
        mcp_server._expose_external = prev

    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": tool, "arguments": {}}}).encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            result["code"] = msg["status"]

    scope = {"type": "http", "method": "POST", "path": "/messages/",
             "headers": [(b"authorization", f"Bearer {raw}".encode())]}
    asyncio.run(guarded(scope, receive, send))
    return result["code"], result["passed"]


KEY_KINDS = [(s, a) for s in ("mcp", "full") for a in ("write", "read")]
OK = (None, True)


# --- the hole: another household's key, every scope × access ----------------

@pytest.mark.parametrize("scope,access", KEY_KINDS)
@pytest.mark.parametrize("tool", ["search_recipes", "delete_recipe"])
def test_other_household_key_cannot_reach_any_tool(households, scope, access, tool):
    _a, b = households
    assert _run_guard(_mint(b, scope, access), tool) == (401, False)


@pytest.mark.parametrize("scope,access", KEY_KINDS)
def test_key_checks_reject_other_household(households, scope, access):
    _a, b = households
    raw = _mint(b, scope, access)
    assert mcp_server._key_ok(raw) is False
    assert mcp_server._key_access(raw) is None


def test_refusal_is_a_plain_401_but_is_logged_with_the_hint(households, caplog):
    _a, b = households
    raw = _mint(b, "mcp")
    with caplog.at_level(logging.WARNING, logger="mymeal.mcp"):
        assert mcp_server._key_ok(raw) is False
    lines = [r.getMessage() for r in caplog.records if "different household" in r.getMessage()]
    assert len(lines) == 1
    assert raw[:7] in lines[0] and raw not in lines[0], "hint only, never the key"


# --- the acting household's own keys still work ------------------------------

@pytest.mark.parametrize("scope,access", KEY_KINDS)
def test_same_household_keys_pass(households, scope, access):
    a, _b = households
    raw = _mint(a, scope, access)
    assert mcp_server._key_ok(raw) is True
    assert mcp_server._key_access(raw) == access
    assert _run_guard(raw, "search_recipes") == OK
    assert _run_guard(raw, "delete_recipe") == (OK if access == "write" else (403, False))


# --- debug keys: instance-admin only, no household check, never domain ------

def test_debug_key_works_when_admin_household_is_not_the_acting_one(households, monkeypatch):
    a, _b = households
    dbg = _mint(a, "debug", "read")              # A registered first ⇒ instance admin
    monkeypatch.setattr(mcp_server, "_outbound_group_id", lambda: "some-other-household")
    assert mcp_server._key_scope(dbg) == "debug"


def test_debug_key_still_cannot_reach_a_domain_tool(households):
    a, _b = households
    dbg = _mint(a, "debug", "read")
    assert _run_guard(dbg, "search_recipes") == (403, False)
    assert mcp_server._key_ok(dbg) is False


# --- fail closed when the acting household can't be determined ---------------

def test_unknown_outbound_household_rejects_every_key(households, monkeypatch):
    a, _b = households
    full = _mint(a)
    # The outbound credential no longer authenticates (hardened app, no token):
    # /users/self is a 401, so the acting household is unknown.
    monkeypatch.setattr(mcp_server._HTTP, "headers", httpx.Headers({}))
    assert mcp_server._outbound_group_id() is None
    assert mcp_server._key_ok(full) is False
    assert mcp_server._key_access(full) is None


def test_key_with_no_household_is_rejected(households):
    # The column is NOT NULL, so this cannot come from the DB today; the guard
    # must not depend on that.
    assert mcp_server._outbound_group_id() is not None
    assert mcp_server._same_household(SimpleNamespace(group_id=None)) is False


def _clock(monkeypatch, start=1000.0):
    t = {"now": start}
    monkeypatch.setattr(mcp_server, "_now", lambda: t["now"])
    return t


def test_unreachable_rest_refuses_then_retries_after_the_window(households, monkeypatch):
    a, _b = households
    full = _mint(a)
    clock = _clock(monkeypatch)
    calls = {"n": 0}
    real_get = mcp_server._get

    def down(*_a, **_k):
        calls["n"] += 1
        raise httpx.ConnectError("REST not up yet")
    monkeypatch.setattr(mcp_server, "_get", down)
    assert mcp_server._key_ok(full) is False
    monkeypatch.setattr(mcp_server, "_get", real_get)
    assert mcp_server._key_ok(full) is False     # inside the window: not asked again
    assert calls["n"] == 1
    clock["now"] += mcp_server._OUTBOUND_RETRY_SECONDS + 0.1
    assert mcp_server._key_ok(full) is True      # the failure was never cached as final


def test_a_hung_rest_is_asked_once_not_per_check(households, monkeypatch):
    a, _b = households
    full = _mint(a, access="read")               # read key ⇒ _key_access runs too
    _clock(monkeypatch)
    calls = {"n": 0}

    def hung(*_a, **_k):
        calls["n"] += 1
        raise httpx.ReadTimeout("hung")
    monkeypatch.setattr(mcp_server, "_get", hung)
    assert _run_guard(full, "search_recipes") == (401, False)
    assert _run_guard(full, "search_recipes") == (401, False)
    assert mcp_server._key_access(full) is None
    assert calls["n"] == 1, "a failed lookup is not repeated for every check/request"


def test_lookup_uses_a_short_timeout(households, monkeypatch):
    seen = {}
    real_get = mcp_server._get

    def spy(path, params=None, timeout=httpx.USE_CLIENT_DEFAULT):
        seen["timeout"] = timeout
        return real_get(path, params, timeout=timeout)
    monkeypatch.setattr(mcp_server, "_get", spy)
    assert mcp_server._outbound_group_id() is not None
    assert seen["timeout"] == mcp_server._OUTBOUND_TIMEOUT_SECONDS < 15


def test_older_rest_without_a_group_field_refuses_and_retries(households, monkeypatch):
    a, _b = households
    full = _mint(a)
    clock = _clock(monkeypatch)
    real_get = mcp_server._get

    def no_group(path, *args, **kwargs):
        item = dict(real_get(path, *args, **kwargs)["item"])
        item.pop("groupId")
        return {"item": item}
    monkeypatch.setattr(mcp_server, "_get", no_group)
    assert mcp_server._key_ok(full) is False     # 200 but no group ⇒ unknown ⇒ refuse
    monkeypatch.setattr(mcp_server, "_get", real_get)
    clock["now"] += mcp_server._OUTBOUND_RETRY_SECONDS + 0.1
    assert mcp_server._key_ok(full) is True      # not cached as unknown forever


def test_open_mode_acts_as_the_shared_household(noauth_app, monkeypatch):
    # The add-on: no outbound token; REST answers as the shared local user, and a
    # key minted by an HA user (same shared household) is accepted.
    sup = {"REMOTE_ADDR": "172.30.32.2"}
    hdr = {"X-Remote-User-Id": "owner"}
    c = noauth_app.test_client()
    c.get("/api/v1/users/self", headers=hdr, environ_overrides=sup)
    raw = c.post("/api/v1/tokens", json={"name": "k", "scope": "mcp"},
                 headers=hdr, environ_overrides=sup).get_json()["token"]
    http = httpx.Client(transport=httpx.WSGITransport(app=noauth_app),
                        base_url="http://testserver/api/v1", timeout=15)
    monkeypatch.setattr(mcp_server, "_get_app", lambda: noauth_app)
    monkeypatch.setattr(mcp_server, "_HTTP", http)
    monkeypatch.setattr(mcp_server, "_OUTBOUND_GROUP_ID", None)
    monkeypatch.setattr(mcp_server, "_OUTBOUND_RETRY_AT", 0.0)
    try:
        assert mcp_server._key_ok(raw) is True
    finally:
        http.close()
