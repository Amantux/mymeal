"""AI-provider config: DB overrides on top of the env/add-on defaults.

Inspired by the companion Edibl app, hardened to per-provider storage. The user
picks an active provider and sets its base URL / model / API key; those live in
the per-group ``settings`` table and OVERRIDE the env / add-on defaults, so a
provider set in Home Assistant OR in the myMeal UI is remembered either way.

Storage is **per provider** — keys are namespaced ``<provider>_<field>`` (e.g.
``openai_api_key``, ``ollama_base_url``). This is deliberate: a single shared
key slot would let one vendor's secret be sent to another vendor's endpoint
when you switch providers. Each provider's config is remembered independently.

A key goes only to the server (scheme, host, port) it was entered for, kept beside it
as ``<...>_api_key_server``. At another address it stays saved and is not sent. The
env / add-on key belongs to the env / add-on address in the same way.

Precedence (per field): non-empty DB override  >  env / add-on default.
"""
from __future__ import annotations

import logging
import os
from types import SimpleNamespace

import httpx

from ...extensions import db
from ...models import Setting
from .openai_models import default_model, shutdown_notice

_LOGGER = logging.getLogger("mymeal")

KEY_PROVIDER = "ai_provider"          # which provider is active
FIELDS = ("base_url", "model", "api_key")   # per-provider, namespaced
VALID_PROVIDERS = ("", "claude", "ollama", "ollama_cloud", "openai")
SECRET_FIELD = "api_key"
OLLAMA_CLOUD_HOST = "https://ollama.com"
UNKNOWN_SERVER = "another server"     # kept for a key whose server cannot be told

# Attributes the provider classes read off the settings object. The effective
# object exposes exactly these, so the provider classes need no change.
_PASSTHROUGH = (
    "OLLAMA_HOST", "OLLAMA_MODEL", "CLAUDE_MODEL", "ANTHROPIC_API_KEY",
    "OPENAI_MODEL", "OPENAI_API_KEY", "OPENAI_BASE_URL", "AI_TIMEOUT_SECONDS",
)


def _pkey(provider: str, field: str) -> str:
    return f"{provider}_{field}"


def _all(gid: str) -> dict:
    return {s.key: s.value for s in
            db.session.query(Setting).filter_by(group_id=gid).all()}


def _set(gid: str, key: str, value: str) -> None:
    row = db.session.query(Setting).filter_by(group_id=gid, key=key).first()
    if row:
        row.value = value
    else:
        db.session.add(Setting(group_id=gid, key=key, value=value))


def origin(url: str) -> str:
    """``scheme://host[:port]``, read by the library that makes the request. "" when it
    cannot be read. Never any userinfo."""
    try:
        u = httpx.URL((url or "").strip())
        host = u.raw_host.decode()
    except (httpx.InvalidURL, UnicodeError):
        return ""
    if u.scheme not in ("http", "https") or not host:
        return ""
    port = "" if u.port in (None, {"http": 80, "https": 443}[u.scheme]) else f":{u.port}"
    return f"{u.scheme}://{f'[{host}]' if ':' in host else host}{port}"


def openai_url(eff) -> str:
    """With no URL in the settings the SDK reads OPENAI_BASE_URL, then asks OpenAI."""
    return (eff.OPENAI_BASE_URL or os.environ.get("OPENAI_BASE_URL")
            or "https://api.openai.com/v1")


def server_of(eff) -> str:
    """The server requests with these settings go to."""
    p = eff.AI_PROVIDER
    if p in ("ollama", "ollama_cloud"):
        return origin(eff.OLLAMA_HOST)
    if p == "openai":
        return origin(openai_url(eff))
    if p == "claude":       # no setting of ours; the SDK reads this one
        return origin(os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com")
    return ""


def withheld_text(key_server: str, server: str) -> str:
    return (f"The API key is for {key_server}, so it is not sent to "
            f"{server or 'this address'}. Enter the key for this server in Settings.")


def _mark(key: str) -> str:
    """Enough to tell that a key was replaced. It is kept in the same table as the key."""
    return key[-6:]


def _save_key(gid, name: str, key: str, eff) -> None:
    _set(gid, name, key)
    _set(gid, f"{name}_server",
         f"{server_of(eff) or UNKNOWN_SERVER}\n{_mark(key)}" if key else "")


def _key_server(over: dict, name: str) -> str:
    """The server a saved key is for, or "" when that is not known: also for a key that an
    earlier version (after a downgrade) put in the place of the one we noted it for."""
    server, _, mark = over.get(f"{name}_server", "").partition("\n")
    return server if mark == _mark(over.get(name, "")) else ""


def bind_saved_keys(base) -> None:
    """At startup: a key saved before servers were kept belongs to the address in use."""
    rows = db.session.query(Setting).filter(
        Setting.key.endswith("_api_key", autoescape=True), Setting.value != "").all()
    for gid in {r.group_id for r in rows}:
        over = _all(gid)
        for p in VALID_PROVIDERS[1:]:
            name = _pkey(p, "api_key")
            if over.get(name) and not _key_server(over, name):
                _save_key(gid, name, over[name], effective_settings(base, gid, provider=p))
        for area in JOB_AREAS:
            name = f"{area}_api_key"
            if not over.get(name):
                continue
            noted = _key_server(over, name)
            if over.get(f"{area}_provider"):
                if not noted:
                    _save_key(gid, name, over[name], _job_settings(base, gid, over, area))
            elif not noted or noted == server_of(effective_settings(base, gid)):
                # Left from another choice. 1.2.90 noted chat's server for it, which may
                # be wrong. The address left may have changed since, so it proves nothing
                # about a key that has a note.
                left = "" if noted else origin(over.get(f"{area}_base_url", ""))
                _set(gid, f"{name}_server", f"{left or UNKNOWN_SERVER}\n{_mark(over[name])}")
    db.session.commit()


def active_provider(base, gid: str | None) -> str:
    over = _all(gid) if gid else {}
    return over.get(KEY_PROVIDER) or base.AI_PROVIDER


def set_overrides(gid, provider=None, base_url=None, model=None,
                  api_key=None, clear_api_key=False) -> None:
    """Upsert overrides for the ACTIVE provider.

    ``provider`` (if given) sets which provider is active. base_url / model /
    api_key apply to that provider (or the current active one if provider is
    omitted), stored under namespaced keys so they never cross providers.

    - a field left None is untouched;
    - base_url/model '' clears that field (falls back to env);
    - api_key is written only when a non-empty value is given (so re-saving a
      form that never receives the key back does not wipe it);
    - clear_api_key=True explicitly removes the stored key.

    A key is kept for the address that is saved after this call.
    """
    from .settings_access import resolved
    if provider is not None:
        _set(gid, KEY_PROVIDER, provider.strip())

    # Which provider do the field writes belong to?
    target = (provider.strip() if provider is not None else "") or _all(gid).get(KEY_PROVIDER, "")
    if target:
        if base_url is not None:
            _set(gid, _pkey(target, "base_url"), base_url.strip())
        if model is not None:
            _set(gid, _pkey(target, "model"), model.strip())
        if clear_api_key or api_key:  # non-empty only
            _save_key(gid, _pkey(target, "api_key"), "" if clear_api_key else api_key,
                      effective_settings(resolved(), gid, provider=target))
    db.session.commit()


CHAT_STREAM_KEY = "chat_streaming"


def get_chat_stream(gid: str | None) -> bool:
    """This group's household default for streaming chat replies (default False)."""
    return (_all(gid).get(CHAT_STREAM_KEY) or "").strip().lower() == "true" if gid else False


def set_chat_stream(gid: str, on: bool) -> None:
    _set(gid, CHAT_STREAM_KEY, "true" if on else "false")
    db.session.commit()


# --- async-job AI preference ---------------------------------------------
# Background jobs can run on a DIFFERENT provider, model, server and key from
# chat. "enrich" covers the nutrition job; "organize" covers categorize+cluster.
#
# The base URL matters on its own: the usual setup is a fast hosted model for
# interactive chat and a small local model on your own box for the slow async
# work. Without a per-area host you could only do that when the two happened to
# be different PROVIDERS — two Ollama servers (a mini PC and a workstation, say)
# were impossible, because both would resolve the one shared `ollama_base_url`.
JOB_AREAS = ("enrich", "organize")


def job_override(gid: str | None, kind: str) -> dict:
    """Stored async override for a background job: provider/model/base_url/api_key.

    Blank fields mean "same as chat". Without a provider that is chat's server and key
    too: Settings hides an address and a key left from before, and they are not used.
    """
    area = "enrich" if kind == "nutrition" else "organize"
    over = _all(gid) if gid else {}
    return {
        "provider": over.get(f"{area}_provider") or None,
        "model": over.get(f"{area}_model") or None,
        "base_url": _job_url(over, area),
        "api_key": (over.get(f"{area}_api_key") or None) if over.get(f"{area}_provider") else None,
        "api_key_server": _key_server(over, f"{area}_api_key") or None,
    }


def _job_url(over: dict, area: str) -> str | None:
    """"Same as chat" is chat's server too: Settings hides an address left from before."""
    return (over.get(f"{area}_base_url") or None) if over.get(f"{area}_provider") else None


def _job_settings(base, gid, over, area):
    """Where an area's requests go: its own provider and address, else chat's."""
    return effective_settings(base, gid, provider=over.get(f"{area}_provider") or None,
                              base_url=_job_url(over, area))


def get_job_prefs(gid: str | None) -> dict:
    """UI view. Never includes the API key value — only whether one is stored."""
    from .settings_access import resolved
    over = _all(gid) if gid else {}

    def notice(area):
        """About the model the job ends up with, also when the area leaves it blank. An
        area that is the same as chat has chat's own warning."""
        own = {f: over.get(f"{area}_{f}") for f in ("provider", "model", "base_url")}
        eff = _job_settings(resolved(), gid, over, area)
        if eff.AI_PROVIDER != "openai" or not any(own.values()):
            return None
        return shutdown_notice(own["model"] or openai_model(eff), eff.OPENAI_BASE_URL)

    return {area: {"provider": over.get(f"{area}_provider", ""),
                   "model": over.get(f"{area}_model", ""),
                   "modelNotice": notice(area),
                   "baseUrl": over.get(f"{area}_base_url", ""),
                   "apiKeySet": bool(over.get(f"{area}_api_key", "")),
                   "keyServers": [_key_server(over, f"{area}_api_key") or UNKNOWN_SERVER]
                   if over.get(f"{area}_api_key") else []}
            for area in JOB_AREAS}


def set_job_prefs(gid: str, prefs: dict) -> None:
    """Upsert async job preferences.

    Follows the same secret rules as the chat provider config: a blank apiKey
    leaves the stored one alone (the form never receives it back, so treating
    blank as "clear" would wipe the key on every unrelated save), and clearing
    is an explicit flag.
    """
    from .settings_access import resolved
    for area in JOB_AREAS:
        blk = prefs.get(area)
        if not isinstance(blk, dict):
            continue
        if "provider" in blk:
            _set(gid, f"{area}_provider", str(blk.get("provider") or ""))
        if "model" in blk:
            _set(gid, f"{area}_model", str(blk.get("model") or "")[:100])
        if "baseUrl" in blk:
            _set(gid, f"{area}_base_url", str(blk.get("baseUrl") or "").strip()[:300])
        if blk.get("clearApiKey") or blk.get("apiKey"):          # non-empty only
            _save_key(gid, f"{area}_api_key",
                      "" if blk.get("clearApiKey") else str(blk["apiKey"]),
                      _job_settings(resolved(), gid, _all(gid), area))
    db.session.commit()


def effective_settings(base, gid: str | None, provider: str | None = None,
                       base_url: str | None = None):
    """Env-derived settings with the chosen provider's fields overridden by this
    group's non-empty DB values. Per-provider namespacing means a stored key or
    host for one provider can never leak into another.

    ``provider`` forces which provider is resolved (e.g. a background job that runs
    on a different provider than the group's active chat one); default None resolves
    the group's active provider. ``base_url`` is another address than the saved one
    ("" = the default).

    Only a key for the resulting server is filled in. ``KEY_SERVERS`` says which servers
    there are keys for."""
    over = _all(gid) if gid else {}

    def pick(provider, field, fallback):
        v = over.get(_pkey(provider, field))
        if field == "base_url" and base_url is not None:
            v = base_url.strip()
        return v if v else fallback  # non-empty override wins; else env default

    def pick_key(provider, env_key, env_settings):
        saved = _pkey(provider, "api_key")
        keys = [(over.get(saved), _key_server(over, saved) or UNKNOWN_SERVER)]
        if env_key:
            keys.append((env_key, server_of(env_settings) or UNKNOWN_SERVER))
        keys = [k for k in keys if k[0]]
        ns.KEY_SERVERS = [at for _, at in keys]
        return next((key for key, at in keys if at == server_of(ns)), "")

    ns = SimpleNamespace(**{attr: getattr(base, attr) for attr in _PASSTHROUGH})
    ns.AI_PROVIDER = provider or over.get(KEY_PROVIDER) or base.AI_PROVIDER
    ns.KEY_SERVERS = []
    env = SimpleNamespace(AI_PROVIDER=ns.AI_PROVIDER, OLLAMA_HOST=base.OLLAMA_HOST,
                          OPENAI_BASE_URL=base.OPENAI_BASE_URL)

    if ns.AI_PROVIDER in ("ollama", "ollama_cloud"):
        p = ns.AI_PROVIDER
        # Ollama Cloud is the same wire API pinned to the hosted host; a local
        # Ollama defaults to the env host. Both read the OLLAMA_* attrs the
        # provider class expects, from their own namespaced settings.
        default_host = OLLAMA_CLOUD_HOST if p == "ollama_cloud" else base.OLLAMA_HOST
        ns.OLLAMA_HOST = pick(p, "base_url", default_host)
        ns.OLLAMA_MODEL = pick(p, "model", base.OLLAMA_MODEL)
        # The env OLLAMA_API_KEY only applies to a local Ollama, not the cloud.
        ns.OLLAMA_API_KEY = pick_key(p, base.OLLAMA_API_KEY if p == "ollama" else "", env)
    elif ns.AI_PROVIDER == "openai":
        ns.OPENAI_BASE_URL = pick("openai", "base_url", base.OPENAI_BASE_URL)
        ns.OPENAI_MODEL = pick("openai", "model", base.OPENAI_MODEL)
        ns.OPENAI_API_KEY = pick_key(
            "openai", base.OPENAI_API_KEY or os.environ.get("OPENAI_API_KEY"), env)
    elif ns.AI_PROVIDER == "claude":
        ns.CLAUDE_MODEL = pick("claude", "model", base.CLAUDE_MODEL)
        ns.ANTHROPIC_API_KEY = pick_key("claude", base.ANTHROPIC_API_KEY, env)
    return ns


def openai_model(eff) -> str:
    """The chosen model, or the default of the server the settings point at."""
    return eff.OPENAI_MODEL or default_model(eff.OPENAI_BASE_URL)


def _active_view(eff) -> dict:
    """The active provider's base_url/model and whether a key is set — for the
    editable UI. NEVER includes the API key value."""
    p = eff.AI_PROVIDER
    if p in ("ollama", "ollama_cloud"):
        return {"baseUrl": eff.OLLAMA_HOST, "model": eff.OLLAMA_MODEL,
                "apiKeySet": bool(eff.KEY_SERVERS)}
    if p == "openai":
        return {"baseUrl": eff.OPENAI_BASE_URL, "model": openai_model(eff),
                "apiKeySet": bool(eff.KEY_SERVERS)}
    if p == "claude":
        return {"baseUrl": "", "model": eff.CLAUDE_MODEL,
                "apiKeySet": bool(eff.KEY_SERVERS)}
    return {"baseUrl": "", "model": "", "apiKeySet": False}


def settings_view(base, gid: str | None) -> dict:
    """Redacted, UI-facing view of the effective AI config. No secret values."""
    eff = effective_settings(base, gid)
    over = _all(gid) if gid else {}

    def view(eff):
        out = _active_view(eff)
        # A default is not the household's choice: the form must not save it as one.
        # The form compares these with the address in it, to say when a key is not sent.
        return {**out, "keyServers": eff.KEY_SERVERS,
                "defaultServer": server_of(effective_settings(
                    base, gid, provider=eff.AI_PROVIDER, base_url="")),
                "modelSaved": bool(over.get(_pkey(eff.AI_PROVIDER, "model"))),
                "modelNotice": (shutdown_notice(out["model"], out["baseUrl"])
                                       if eff.AI_PROVIDER == "openai" else None)}
    return {"provider": eff.AI_PROVIDER, **view(eff),
            # Every provider's own values, for the form to show when one is chosen.
            "connections": {p: view(effective_settings(base, gid, provider=p))
                            for p in VALID_PROVIDERS if p},
            "validProviders": list(VALID_PROVIDERS),
            "source": {"provider": "saved" if over.get(KEY_PROVIDER)
                       else ("env" if base.AI_PROVIDER else "unset")}}


def probe_config(base, gid, provider=None, base_url=None, api_key=None):
    """Build a throwaway effective config for a model probe against the values
    currently in the form (not necessarily saved). Falls back to the saved/env
    effective config for anything not supplied."""
    # Resolve for the provider the FORM is asking about, not the saved one.
    # This previously resolved with the saved provider and then patched, which
    # broke both ways: with a local Ollama saved, probing "ollama_cloud" kept
    # http://localhost:11434 (so the cloud model picker queried a local server
    # and came back empty, with no error); and with the cloud saved, probing
    # "ollama" kept ollama.com AND carried the cloud API key with it — exactly
    # the cross-provider bleed effective_settings exists to prevent.
    p = (provider or effective_settings(base, gid).AI_PROVIDER or "").strip()
    # An emptied address means the default server, as it does on Save.
    eff = effective_settings(base, gid, provider=p, base_url=base_url)
    eff.AI_PROVIDER = p
    if api_key:             # typed now, for the address in the form
        if p in ("ollama", "ollama_cloud"):
            eff.OLLAMA_API_KEY = api_key
        elif p == "openai":
            eff.OPENAI_API_KEY = api_key
        eff.KEY_SERVERS = []
    return eff


def _model_list_hint(exc, provider: str, base_url: str) -> str:
    """An actionable one-liner for why the model list is empty.

    Mirrors the curated messages the Ollama provider gives for chat: the raw
    httpx string leads with the URL, which is almost never the cause and sends
    people looking in the wrong place.
    """
    from .url_guard import UnsafeHostError, is_ollama_cloud_host

    where = "Ollama Cloud" if is_ollama_cloud_host(base_url or "") else base_url
    if isinstance(exc, UnsafeHostError):
        return f"{where} is not allowed: {exc}"
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403):
            return f"{where} rejected the API key — check the key for this provider."
        if code == 404:
            return f"{where} has no model list at this address — check the base URL."
        return f"{where} refused the model list ({code})."
    if isinstance(exc, httpx.ConnectError):
        return f"Could not reach {where} — is it running, and is the base URL right?"
    if isinstance(exc, httpx.TimeoutException):
        return f"{where} did not respond in time."
    # Unrecognised failure: the caller already logged the redacted (but still
    # exception-derived, CWE-209) detail server-side — the client only gets a
    # message built from data we control (where + the exception's class).
    return f"Could not list models from {where} ({type(exc).__name__}). Check the server logs for details."


def list_models(eff, timeout: float = 12.0) -> list[str]:
    """Just the model names. Kept as the list-returning form because the SSRF
    tests assert ``list_models(eff) == []`` for a refused URL — that contract is
    load-bearing and should not be reshaped to suit the UI."""
    return list_models_result(eff, timeout)["models"]


def list_models_result(eff, timeout: float = 12.0) -> dict:
    """Query the active provider for its model list, for the UI picker.

    Returns ``{"models": [...], "error": str|None}``. Never raises into a
    request — but unlike the old bare-list form it says WHY it is empty, which
    Edibl has done from the start (``services/assistant.list_models``). "No
    models" and "your key is wrong" are different problems and looked identical
    in the picker.
    """
    from .url_guard import llm_pinned_get_args, llm_url_ok

    p = eff.AI_PROVIDER
    # Resolve the base URL and validate it BEFORE constructing any HTTP client,
    # so an unsafe URL provably never reaches the network layer (and a test can
    # assert the request was never attempted). Validating at the point of USE
    # matters because a base URL from env / the add-on option never passes
    # through the /ai/settings guard. Loopback + private LAN stay allowed so a
    # self-hosted Ollama works; link-local (cloud metadata) does not.
    if p in ("ollama", "ollama_cloud"):
        base_url = (eff.OLLAMA_HOST or "").rstrip("/")
    elif p == "openai":
        base_url = openai_url(eff).rstrip("/")
    else:
        # claude has no list endpoint; the UI falls back to a free-text field.
        return {"models": [], "error": None}
    ok, err = llm_url_ok(base_url)
    if not ok:
        _LOGGER.warning("refusing to list models: %s", err)
        return {"models": [], "error": f"that base URL is not allowed: {err}"}

    try:
        with httpx.Client(timeout=timeout) as c:
            if p in ("ollama", "ollama_cloud"):
                oh = {"Authorization": f"Bearer {eff.OLLAMA_API_KEY}"} \
                    if getattr(eff, "OLLAMA_API_KEY", "") else {}
                # Pin to the resolved IP: llm_url_ok validated the HOSTNAME
                # above, but a second, separate resolution here (what a plain
                # `c.get(f"{base_url}/...")` would trigger) could return a
                # different address (DNS rebinding). Connecting to the exact
                # address we already checked closes that gap.
                pinned, host_hdr, ext = llm_pinned_get_args(f"{base_url}/api/tags")
                r = c.get(pinned, headers={**oh, **host_hdr}, extensions=ext)
                r.raise_for_status()
                names = sorted(m.get("name", "") for m in r.json().get("models", []) if m.get("name"))
                return {"models": names, "error": None}
            h = {"Authorization": f"Bearer {eff.OPENAI_API_KEY}"} if eff.OPENAI_API_KEY else {}
            pinned, host_hdr, ext = llm_pinned_get_args(f"{base_url}/models")
            r = c.get(pinned, headers={**h, **host_hdr}, extensions=ext)
            r.raise_for_status()
            ids = sorted(m.get("id", "") for m in r.json().get("data", []) if m.get("id"))
            return {"models": ids, "error": None}
    except Exception as exc:  # noqa: BLE001 - a model-picker failure must not 500
        # Still [] for the caller — the UI must render an empty picker, not a
        # 500. But log WHY: an empty list and a broken list looked identical
        # from the outside, so "the model list doesn't work" was unanswerable
        # without attaching a debugger. The URL is included because the usual
        # cause is probing the wrong host for the selected provider.
        from .base import safe_upstream_detail  # local: avoids an import cycle
        from ...logsafe import scrub

        detail = safe_upstream_detail(exc)
        # base_url is an operator-set value (env/add-on option or a DB override
        # that bypasses the env-layer parser) and could contain a literal
        # newline crafted to forge a fake log entry — scrub before logging.
        _LOGGER.warning("model list failed for provider=%s at %s: %s",
                        scrub(p), scrub(base_url), scrub(detail))
        at = getattr(eff, "KEY_SERVERS", [])
        if (at and server_of(eff) not in at and isinstance(exc, httpx.HTTPStatusError)
                and exc.response.status_code in (401, 403)):
            return {"models": [], "error": withheld_text(at[0], server_of(eff))}
        return {"models": [], "error": _model_list_hint(exc, p, base_url)}
