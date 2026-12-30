"""A saved AI key is sent only to the server it was entered for."""
import httpx
import pytest

from app.extensions import db
from app.models import Setting
from app.services.ai import provider_config as pc
from app.services.ai.base import KeyElsewhere, ProviderError
from app.services.ai.registry import get_provider, provider_for_group, resolve_job_provider

OPENAI = "https://api.openai.com"
A, B = "http://192.168.1.20:4000/v1", "http://192.168.1.30:4000/v1"


@pytest.fixture
def ctx(auth_client, app, gid, monkeypatch):
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    with app.app_context():
        yield app.config["SETTINGS"]


def key(base, gid, provider="openai", **kw):
    eff = pc.effective_settings(base, gid, provider=provider, **kw)
    return eff.OPENAI_API_KEY if provider == "openai" else eff.OLLAMA_API_KEY


@pytest.mark.parametrize("provider", ["openai", "ollama", "ollama_cloud"])
def test_a_key_stays_with_its_server_and_works_again_there(ctx, gid, provider):
    pc.set_overrides(gid, provider=provider, base_url=A, api_key="k-a")
    assert key(ctx, gid, provider) == "k-a"
    for other in (B, "", A.replace("http", "https"), A.replace("4000", "4001"),
                  A.replace("//", "//192.168.1.20:4000@evil.example/")):
        pc.set_overrides(gid, base_url=other)
        assert key(ctx, gid, provider) == ""
    pc.set_overrides(gid, base_url=A.replace("/v1", "/v2/"))        # the same server
    assert key(ctx, gid, provider) == "k-a"


def test_a_key_for_the_default_server_does_not_follow_to_a_gateway(ctx, gid):
    pc.set_overrides(gid, provider="openai", api_key="k-openai")
    assert key(ctx, gid) == "k-openai"
    pc.set_overrides(gid, base_url=A)
    assert key(ctx, gid) == ""
    with pytest.raises(ProviderError, match="is for https://api.openai.com, so it is not sent"):
        provider_for_group(gid)
    pc.set_overrides(gid, base_url=A, api_key="k-a")
    assert provider_for_group(gid).api_key == "k-a"


@pytest.mark.parametrize("url", [A, "http://192.168.1.20:4000"])
@pytest.mark.parametrize("provider", ["openai", "ollama"])
def test_the_model_list_does_not_send_it_to_a_typed_address(
        auth_client, ctx, monkeypatch, provider, url):
    auth_client.put("/api/v1/ai/settings", json={
        "provider": provider, "baseUrl": url, "apiKey": "k-saved"})
    sent, real = [], httpx.Client

    def answer(request):
        sent.append(request.headers.get("authorization"))
        return httpx.Response(401)
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(
        transport=httpx.MockTransport(answer), **kw))

    def ask(**form):
        return auth_client.post("/api/v1/ai/models", json={"provider": provider, **form}).get_json()
    ask()
    error = ask(baseUrl=B)["error"]
    ask(baseUrl=B, apiKey="k-typed")
    assert sent == ["Bearer k-saved", None, "Bearer k-typed"]
    assert "is for http://192.168.1.20:4000" in error and "k-saved" not in error


def test_the_add_on_key_goes_only_to_the_add_on_address(ctx, gid, monkeypatch):
    ctx.values.update(OPENAI_API_KEY="k-env")
    assert key(ctx, gid) == "k-env"
    pc.set_overrides(gid, provider="openai", base_url=A)
    assert key(ctx, gid) == ""
    ctx.values.update(OPENAI_BASE_URL=B)
    assert key(ctx, gid) == "" and key(ctx, gid, base_url="") == "k-env"
    pc.set_overrides(gid, api_key="k-a")                # both are kept, each for its own
    assert key(ctx, gid) == "k-a" and key(ctx, gid, base_url=B) == "k-env"


def test_a_key_from_the_plain_environment_is_no_way_around_it(ctx, gid, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k-plain")
    pc.set_overrides(gid, provider="openai")
    assert provider_for_group(gid).api_key == "k-plain"
    pc.set_overrides(gid, base_url=A)
    with pytest.raises(ProviderError):
        provider_for_group(gid)


# --- background tasks ---

def test_a_task_with_its_own_address_does_not_get_chats_key(ctx, gid):
    pc.set_overrides(gid, provider="ollama", base_url=A, api_key="k-chat")
    pc.set_job_prefs(gid, {"enrich": {"provider": "ollama", "baseUrl": B}})
    p = resolve_job_provider("nutrition", gid)
    assert (p.host, p.api_key) == (B, "")
    pc.set_job_prefs(gid, {"enrich": {"baseUrl": A}})
    assert resolve_job_provider("nutrition", gid).api_key == "k-chat"
    p = resolve_job_provider("nutrition", gid, opts={"baseUrl": B})     # for one run
    assert (p.host, p.api_key) == (B, "")


def test_same_as_chat_ignores_an_address_left_from_before(ctx, gid):
    pc.set_overrides(gid, provider="openai", base_url=A, api_key="k-chat")
    pc.set_job_prefs(gid, {"enrich": {"provider": "ollama", "model": "m", "baseUrl": B}})
    pc.set_job_prefs(gid, {"enrich": {"provider": "", "model": "m", "baseUrl": B}})
    p = resolve_job_provider("nutrition", gid)
    assert (p.base_url, p.api_key) == (A, "k-chat")


def test_a_tasks_own_key_stays_with_its_server(ctx, gid):
    pc.set_overrides(gid, provider="claude", api_key="k-claude")
    pc.set_job_prefs(gid, {"enrich": {"provider": "openai", "baseUrl": A, "apiKey": "k-task"}})
    assert resolve_job_provider("nutrition", gid).api_key == "k-task"
    pc.set_job_prefs(gid, {"enrich": {"provider": "claude", "baseUrl": ""}})
    assert resolve_job_provider("nutrition", gid).api_key == "k-claude"
    pc.set_job_prefs(gid, {"enrich": {"provider": "openai", "baseUrl": B}})
    with pytest.raises(ProviderError, match="is for http://192.168.1.20:4000"):
        resolve_job_provider("nutrition", gid)
    pc.set_job_prefs(gid, {"enrich": {"provider": "ollama"}})
    assert resolve_job_provider("nutrition", gid).api_key == ""


# --- saved before servers were kept ---

def test_an_older_key_belongs_to_the_address_in_use_at_the_first_start(ctx, gid):
    for name, value in {"ai_provider": "openai", "openai_base_url": A, "openai_api_key": "k-old",
                        "claude_api_key": "k-claude", "claude_api_key_server": "",
                        "enrich_provider": "ollama", "enrich_base_url": B,
                        "enrich_api_key": "k-task", "organize_provider": "openai",
                        "organize_api_key": "k-same"}.items():
        db.session.add(Setting(group_id=gid, key=name, value=value))
    db.session.commit()
    assert key(ctx, gid) == ""              # not known yet: not sent
    pc.bind_saved_keys(ctx)
    assert key(ctx, gid) == "k-old"
    assert provider_for_group(gid, provider="claude").api_key == "k-claude"
    assert resolve_job_provider("nutrition", gid).api_key == "k-task"
    assert resolve_job_provider("categorize", gid).api_key == "k-same"
    pc.set_overrides(gid, base_url=B)
    pc.bind_saved_keys(ctx)                 # the next start does not move it
    assert key(ctx, gid) == ""


@pytest.mark.parametrize("left", [{}, {"enrich_base_url": B}])
def test_a_key_left_on_same_as_chat_is_not_taken_for_chats(ctx, gid, left):
    """It was entered for another choice, which is no longer known."""
    for name, value in {"ai_provider": "openai", "openai_base_url": A, "openai_api_key": "k-chat",
                        "enrich_provider": "", "enrich_api_key": "k-task", **left}.items():
        db.session.add(Setting(group_id=gid, key=name, value=value))
    # What 1.2.90 noted at its first start.
    db.session.add(Setting(group_id=gid, key="openai_api_key_server",
                           value="http://192.168.1.20:4000\nk-chat"))
    db.session.add(Setting(group_id=gid, key="enrich_api_key_server",
                           value="http://192.168.1.20:4000\nk-task"))
    db.session.commit()

    def sent():
        p = resolve_job_provider("nutrition", gid)
        return (p or provider_for_group(gid)).api_key
    assert sent() == "k-chat"
    pc.bind_saved_keys(ctx)
    pc.set_job_prefs(gid, {"enrich": {"provider": "openai", "baseUrl": ""}})
    assert sent() == "k-chat"
    pc.set_job_prefs(gid, {"enrich": {"apiKey": "k-new"}})
    assert sent() == "k-new"
    pc.set_job_prefs(gid, {"enrich": {"provider": ""}})
    assert sent() == "k-chat"
    pc.set_job_prefs(gid, {"enrich": {"provider": "openai"}})
    assert sent() == "k-new"


@pytest.mark.parametrize("then", [B, ""])
def test_a_restart_does_not_move_a_key_of_a_task_that_is_the_same_as_chat(ctx, gid, then):
    pc.set_overrides(gid, provider="claude", api_key="k-claude")
    pc.set_job_prefs(gid, {"enrich": {"provider": "openai", "baseUrl": A, "apiKey": "k-a"}})
    pc.set_job_prefs(gid, {"enrich": {"baseUrl": then}})
    pc.set_job_prefs(gid, {"enrich": {"provider": ""}})
    pc.bind_saved_keys(ctx)
    pc.set_job_prefs(gid, {"enrich": {"provider": "openai"}})
    with pytest.raises(KeyElsewhere):
        resolve_job_provider("nutrition", gid)
    pc.set_job_prefs(gid, {"enrich": {"baseUrl": A}})
    assert resolve_job_provider("nutrition", gid).api_key == "k-a"


def test_starting_the_app_does_it(app, gid):
    from app import _init_schema
    with app.app_context():
        db.session.add(Setting(group_id=gid, key="openai_api_key", value="k-old"))
        db.session.commit()
        _init_schema(app, app.config["SETTINGS"].data_dir)
        assert pc._key_server(pc._all(gid), "openai_api_key") == OPENAI


def test_a_key_entered_after_a_downgrade_does_not_take_over_the_noted_server(ctx, gid):
    pc.set_overrides(gid, provider="openai", base_url=A, api_key="k-a")
    pc.set_job_prefs(gid, {"enrich": {"provider": "openai", "baseUrl": A, "apiKey": "k-a"}})
    for name in ("openai", "enrich"):       # what an earlier version writes
        pc._set(gid, f"{name}_base_url", B)
        pc._set(gid, f"{name}_api_key", "k-b")
    db.session.commit()
    assert key(ctx, gid, base_url=A) == ""
    with pytest.raises(ProviderError):
        resolve_job_provider("nutrition", gid, opts={"baseUrl": A})
    pc.bind_saved_keys(ctx)
    assert key(ctx, gid) == "k-b" and key(ctx, gid, base_url=A) == ""
    assert resolve_job_provider("nutrition", gid).api_key == "k-b"


def test_an_address_nobody_can_read_does_not_stop_the_app(auth_client, app, ctx, gid, monkeypatch):
    from app import _init_schema
    for name, value in {"ai_provider": "openai", "openai_base_url": "http://xn--a/",
                        "openai_api_key": "k"}.items():
        db.session.add(Setting(group_id=gid, key=name, value=value))
    db.session.commit()
    _init_schema(app, ctx.data_dir)
    assert auth_client.get("/api/v1/ai/settings").status_code == 200

    def boom(base):
        raise RuntimeError("k-secret")
    monkeypatch.setattr(pc, "bind_saved_keys", boom)
    _init_schema(app, ctx.data_dir)


# --- addresses the SDKs read from the environment ---

def test_the_model_list_asks_the_server_chat_uses(ctx, gid, monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", A)
    pc.set_overrides(gid, provider="openai", api_key="k-a")
    sent, real = [], httpx.Client

    def answer(request):
        sent.append((request.headers["host"], request.headers["authorization"]))
        return httpx.Response(200, json={"data": []})
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(
        transport=httpx.MockTransport(answer), **kw))
    pc.list_models_result(pc.probe_config(ctx, gid))
    assert sent == [("192.168.1.20:4000", "Bearer k-a")]
    assert str(provider_for_group(gid)._get_client().base_url).startswith(A)
    monkeypatch.delenv("OPENAI_BASE_URL")
    assert key(ctx, gid) == ""


def test_the_claude_key_does_not_follow_a_changed_address(ctx, gid, monkeypatch):
    pc.set_overrides(gid, provider="claude", api_key="k-c")
    assert provider_for_group(gid).api_key == "k-c"
    monkeypatch.setenv("ANTHROPIC_BASE_URL", B)
    with pytest.raises(ProviderError, match="is for https://api.anthropic.com"):
        provider_for_group(gid)


# --- being told why ---

def test_the_app_says_why_ai_stopped(auth_client, ctx, gid):
    ctx.values.update(OPENAI_API_KEY="k-env")
    pc.set_overrides(gid, provider="openai", base_url=A)
    assert auth_client.get("/api/v1/ai/status").get_json() == {
        "enabled": False, "provider": "openai", "keyElsewhere": True}
    r = auth_client.post("/api/v1/ai/generate", json={"prompt": "soup"})
    assert r.status_code == 503 and "for another server" in r.get_json()["error"]
    pc.set_overrides(gid, provider="")
    assert auth_client.get("/api/v1/ai/status").get_json()["keyElsewhere"] is False


def test_ollama_does_not_call_an_unsent_key_rejected(ctx, gid):
    pc.set_overrides(gid, provider="ollama", base_url=A, api_key="k")
    asked = httpx.Request("POST", B)
    refused = httpx.HTTPStatusError("", request=asked, response=httpx.Response(401, request=asked))
    assert "rejected the API key" in provider_for_group(gid)._explain(refused)
    pc.set_overrides(gid, base_url=B)
    assert "is for http://192.168.1.20:4000" in provider_for_group(gid)._explain(refused)


# --- what Settings is told ---

def test_settings_says_which_server_a_key_is_for_and_never_the_key(auth_client, ctx):
    url = "http://me:hidden@192.168.1.20:4000/v1"
    auth_client.put("/api/v1/ai/settings", json={
        "provider": "openai", "baseUrl": url, "apiKey": "k-secret with a space"})
    r = auth_client.put("/api/v1/ai/settings", json={"provider": "openai", "baseUrl": B})
    got = r.get_json()["connections"]["openai"]
    assert got["keyServers"] == ["http://192.168.1.20:4000"] and " space" not in r.text
    assert got["defaultServer"] == OPENAI
    assert got["apiKeySet"] is True         # still saved, and can be cleared
    assert "k-secret" not in r.text and "hidden" not in r.text
    r = auth_client.put("/api/v1/ai/settings", json={"clearApiKey": True})
    assert r.get_json()["connections"]["openai"]["keyServers"] == []


def test_a_member_is_not_shown_the_server(auth_client, app, ctx, gid):
    from app.models import User
    pc.set_job_prefs(gid, {"enrich": {"provider": "openai", "baseUrl": A, "apiKey": "k"}})
    url = "/api/v1/ai/job-settings"
    assert auth_client.get(url).get_json()["enrich"]["keyServers"] == ["http://192.168.1.20:4000"]
    db.session.query(User).filter_by(group_id=gid).update({"is_owner": False})
    db.session.commit()
    assert "keyServers" not in auth_client.get(url).get_json()["enrich"]


@pytest.mark.parametrize("url,want", [
    ("HTTPS://API.OpenAI.com:443/v1", OPENAI), ("http://[::1]:11434/x", "http://[::1]:11434"),
    ("http://u:p@h:80/", "http://h"), ("h:11434", ""), ("", ""), ("http://h:port", ""),
    ("http://xn--a/", "http://xn--a"), ("http://" + "é" * 80 + ".x/", "")])
def test_origin(url, want):
    assert pc.origin(url) == want


def test_nothing_can_be_sent_when_the_address_cannot_be_read(ctx, gid):
    pc.set_overrides(gid, provider="openai", base_url="not a url", api_key="k")
    pc.set_overrides(gid, base_url=A)
    pc.bind_saved_keys(ctx)                 # nor does it become this one's later
    assert key(ctx, gid) == ""
    with pytest.raises(ProviderError):
        with ctx_request(gid):
            get_provider()


def ctx_request(gid):
    from contextlib import contextmanager

    from flask import current_app, g

    from app.models import Group

    @contextmanager
    def inside():
        with current_app.test_request_context():
            g.current_group = db.session.get(Group, gid)
            yield
    return inside()
