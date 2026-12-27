"""gpt-6-luna as the default OpenAI model, and models that are shut down.

`vendor` answers by the rules OpenAI documents (26 December 2026): gpt-6-luna takes
tools in Chat Completions only with reasoning_effort "none", and an unknown model is a
404 with code "model_not_found". It also refuses max_tokens at OpenAI, as OpenAI says
"some" newer models do. The real SDKs send the requests; no real server was asked.
"""
import json
from types import SimpleNamespace

import anthropic
import httpx
import openai
import pytest

from app.services import jobs, tooling
from app.services.ai import openai_models, registry
from app.services.ai.base import ModelNotFound, ProviderError
from app.services.ai.claude import ClaudeProvider
from app.services.ai.openai import OpenAIProvider
from app.settings import FIELDS

GATEWAY = "https://93.184.216.34/v1"
EU = "https://eu.api.openai.com/v1"
LOOKALIKE = "https://api.openai.com.evil.test/v1"
OLD = "gpt-4o-mini"
API = "/api/v1/ai"
TOOLS = [{"name": "t"}]
ASK = [{"role": "user", "content": "hello"}]


@pytest.fixture
def vendor(monkeypatch):
    class Vendor(list):
        gone = ()
        refusal = None

    sent = Vendor()

    def handler(request):
        body = json.loads(request.content or b"{}")
        sent.append(body)
        if body.get("model") in sent.gone:
            return sent.refusal or httpx.Response(404, json={"error": {
                "message": "sk-echoed-secret", "code": "model_not_found"}})
        if request.url.host in ("api.openai.com", "eu.api.openai.com") and (
                "max_tokens" in body or (body["model"] == "gpt-6-luna" and body.get("tools")
                                         and body.get("reasoning_effort") != "none")):
            return httpx.Response(400, json={"error": {"code": "unsupported_parameter"}})
        if body.get("stream"):
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text='data: {"choices":[{"index":0,"delta":{"content":"{}"}}]}'
                                       "\n\ndata: [DONE]\n\n")
        return httpx.Response(200, json={"choices": [{"index": 0, "message": {
            "role": "assistant", "content": "{}"}}]})

    real = openai.OpenAI
    monkeypatch.setattr(openai, "OpenAI", lambda **k: real(
        **k, max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(handler))))
    return sent


def _provider(model, url=""):
    return OpenAIProvider(SimpleNamespace(OPENAI_API_KEY="k", OPENAI_MODEL=model,
                                          OPENAI_BASE_URL=url, AI_TIMEOUT_SECONDS=5))


CALLS = [lambda p: p._complete("s", "u", 9),
         lambda p: p._complete_image("s", "u", "aW1n", "image/png", 9),
         lambda p: p.chat(ASK, tools=TOOLS, max_tokens=9).content,
         lambda p: list(p.chat_stream(ASK, tools=TOOLS, max_tokens=9))[-1]["result"].content]


@pytest.fixture(autouse=True)
def _no_env_url(monkeypatch):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)


@pytest.mark.parametrize("url, own", [
    ("", True), (None, True), ("https://api.openai.com/v1", True),
    ("https://API.OpenAI.com:443/v1/", True),
    *((f"https://{r}.api.openai.com/v1", True) for r in ("eu", "us", "au", "jp", "in")),
    (LOOKALIKE, False), ("https://notapi.openai.com/v1", False), ("https://openai.com", False),
    ("https://evil.test/?u=api.openai.com", False), ("https://x@evil.test/.api.openai.com", False),
    ("https://[broken", False)])
def test_which_servers_are_openai(url, own):
    assert openai_models.asks_openai(url) is own


@pytest.mark.parametrize("model", ["", "gpt-6-luna"])
@pytest.mark.parametrize("url", ["", "https://api.openai.com/v1/", EU])
def test_openai_gets_the_new_names_in_every_call(vendor, url, model):
    assert [call(_provider(model, url)) for call in CALLS] == ["{}"] * 4
    for body in vendor:
        assert body["model"] == "gpt-6-luna"
        assert body["max_completion_tokens"] == 9 and "max_tokens" not in body
        assert body["reasoning_effort"] == "none"
    assert vendor[1]["messages"][1]["content"][1]["image_url"]["detail"] == "high"


@pytest.mark.parametrize("model", ["", "llama-3.3-70b", "gpt-4o-mini", "gpt-6-luna",
                                   "openai/gpt-6-luna"])
@pytest.mark.parametrize("url", [GATEWAY, LOOKALIKE])
def test_a_compatible_server_sees_no_change(vendor, model, url):
    assert [call(_provider(model, url)) for call in CALLS] == ["{}"] * 4
    for body in vendor:
        assert set(body) <= {"model", "max_tokens", "messages", "tools", "stream"}
        assert body["model"] == (model or OLD) and body["max_tokens"] == 9
    assert set(vendor[1]["messages"][1]["content"][1]["image_url"]) == {"url"}


@pytest.mark.parametrize("model", ["gpt-5.5", "gpt-6-luna-healthcare"])
def test_another_model_at_openai_is_not_told_how_to_reason(vendor, model):
    CALLS[-1](_provider(model))
    assert vendor[0]["max_completion_tokens"] == 9 and "reasoning_effort" not in vendor[0]


@pytest.mark.parametrize("env, own", [(GATEWAY, False), (EU, True)])
def test_a_blank_url_means_the_one_the_sdk_reads(vendor, monkeypatch, env, own):
    """The SDK falls back to the environment, so that is the server to judge."""
    monkeypatch.setenv("OPENAI_BASE_URL", env)
    provider = _provider("")
    assert CALLS[0](provider) == "{}"
    assert str(provider._client.base_url).rstrip("/") == env
    assert vendor[0]["model"] == ("gpt-6-luna" if own else OLD)
    assert ("max_completion_tokens" in vendor[0]) is own
    assert bool(openai_models.shutdown_notice(OLD, "")) is own


# ---- a model that is gone ----

@pytest.mark.parametrize("call", CALLS)
def test_a_shut_down_model_says_which_setting_to_change_and_to_what(vendor, call):
    vendor.gone = (OLD,)
    with pytest.raises(ModelNotFound) as e:
        call(_provider(OLD))
    assert str(e.value) == (
        "OpenAI has no model “gpt-4o-mini”. OpenAI's shutdown date for it is 14 January 2027. "
        "Choose gpt-6-luna in Settings → AI provider → Model.")
    assert [b["model"] for b in vendor] == [OLD]        # never swapped for another


@pytest.mark.parametrize("url, status, answer, label", [
    (GATEWAY, 404, {"error": {"message": "The model `m` does not exist"}}, "The AI server"),
    (GATEWAY, 404, {"error": "model 'm' not found"}, "The AI server"),
    (GATEWAY, 404, {"object": "error", "message": "The model `m` does not exist.",  # vLLM
                    "type": "NotFoundError", "param": None, "code": 404}, "The AI server"),
    (GATEWAY, 400, {"error": {"message": "/chat/completions: Invalid model name passed in "
                              "model=m. Call `/v1/models` to view available models for your "
                              "key.", "param": "model", "code": "400"}}, "The AI server"),  # LiteLLM
    (GATEWAY, 404, {"error": {"code": "DeploymentNotFound", "message": "The API deployment for "
                              "this resource does not exist."}}, "The AI server"),         # Azure
    ("", 403, {"error": {"code": "model_not_found"}}, "OpenAI")])
def test_every_server_says_it_plainly(vendor, url, status, answer, label):
    vendor.gone, vendor.refusal = ("m",), httpx.Response(status, json=answer)
    for call in CALLS:
        with pytest.raises(ModelNotFound, match=f"^{label} has no model “m”. It may be") as e:
            call(_provider("m", url))
        assert "exist" not in str(e.value) and "Call" not in str(e.value)  # nothing upstream wrote


def test_claude_says_it_too():
    def gone(**k):
        raise anthropic.NotFoundError("gone", body=None, response=httpx.Response(
            404, request=httpx.Request("POST", "https://api.anthropic.com"),
            json={"type": "error", "error": {"type": "not_found_error", "message": "model: m"}}))

    p = ClaudeProvider(SimpleNamespace(ANTHROPIC_API_KEY="k", CLAUDE_MODEL="m",
                                       AI_TIMEOUT_SECONDS=5))
    p._client = SimpleNamespace(messages=SimpleNamespace(create=gone, stream=gone))
    for call in CALLS:
        with pytest.raises(ModelNotFound, match="^Claude has no model “m”. It may be"):
            call(p)


@pytest.mark.parametrize("answer", [
    httpx.Response(404, json={"error": {"code": None, "message":
                   "Invalid URL (POST /v1/models/chat/completions)"}}),
    httpx.Response(404, json={"error": "path /v1/model x not found"}),
    httpx.Response(404, json={"error": "path not found"}), httpx.Response(404, text="model?"),
    httpx.Response(404, json=["model"]), httpx.Response(400, json={"error": "bad model options"}),
    httpx.Response(500, json={"error": {"code": "model_not_found"}})])
def test_another_failure_is_not_blamed_on_the_model(vendor, answer):
    vendor.gone, vendor.refusal = ("m",), answer
    for call in CALLS:
        with pytest.raises(ProviderError, match="unexpectedly") as e:
            call(_provider("m", GATEWAY))
        assert not isinstance(e.value, ModelNotFound)


# ---- through the app ----

def test_nutrition_says_it_when_some_recipes_came_from_reference_data(
        noauth_app, home, vendor, monkeypatch):
    from app.extensions import db
    from app.models import Group, Job
    from app.services.ai import nutrition

    def one_known(lines, servings, provider):
        if provider is None:
            return {"calories": 1}
        return provider.complete_json("x")
    monkeypatch.setattr(nutrition, "nutrition_for_recipe", one_known)
    with noauth_app.app_context():
        job = Job(group_id=db.session.query(Group).first().id, kind="nutrition")
        db.session.add(job)
        db.session.commit()
        got = jobs._nutrition_job(job)
    assert got["estimated"] == 1 and got["scanned"] == 2
    assert "Choose gpt-6-luna in Settings" in got["problem"]


@pytest.fixture
def home(noauth_app, vendor):
    """A household that uses OpenAI with a model that is gone, and has two recipes."""
    vendor.gone = (OLD,)
    noauth_app.config["SETTINGS"].values.update(AI_PROVIDER="openai", OPENAI_API_KEY="k",
                                                OPENAI_MODEL=OLD)
    c = noauth_app.test_client()
    for name in ("Soup", "Stew"):
        assert c.post("/api/v1/recipes", json={
            "name": name, "ingredients": [{"display": "1 zorblax"}]}).status_code < 300
    return c


def test_chat_shows_it(home):
    r = home.post("/api/v1/ai/chat", json={"message": "hi"})
    assert r.status_code == 502
    assert "Choose gpt-6-luna in Settings" in r.get_json()["error"]


@pytest.mark.parametrize("opts, saved, where", [
    ({}, True, "Settings → AI for background tasks"),
    ({"model": OLD}, False, "the model field of this run"),
    ({}, False, "Settings → AI provider → Model")])
@pytest.mark.parametrize("run", [tooling.run_categorize, tooling.run_cluster, jobs._nutrition_job])
def test_a_job_stops_and_names_its_own_setting(noauth_app, home, vendor, run, opts, saved, where):
    from app.models import Group, Job
    if saved:
        home.put(f"{API}/job-settings", json={a: {"model": OLD} for a in ("enrich", "organize")})
    with noauth_app.app_context():
        from app.extensions import db
        gid = db.session.query(Group).first().id
        job = Job(group_id=gid, kind="x", params=json.dumps(opts))
        db.session.add(job)
        db.session.commit()
        with pytest.raises(jobs.JobError, match=f"Choose gpt-6-luna in {where}"):
            run(job)
    assert len(vendor) == 1                             # not once per recipe


@pytest.mark.parametrize("model, url, warned", [
    ("gpt-4o-mini", "", True), ("gpt-4o", "", True), ("gpt-4.1", "", True),
    ("gpt-4.1-mini-2025-04-14", "https://api.openai.com/v1/", True),
    ("gpt-4o-mini", EU, True), ("", GATEWAY, False), ("", "", False),
    ("gpt-6-luna", "", False), ("gpt-4o-mini", GATEWAY, False)])
def test_settings_warn_about_a_saved_model_and_keep_it(noauth_app, model, url, warned):
    c = noauth_app.test_client()
    got = c.put(f"{API}/settings", json={"provider": "openai", "model": model,
                                         "baseUrl": url}).get_json()
    assert got["model"] == (model or (OLD if url else "gpt-6-luna"))
    assert bool(got["modelNotice"]) is warned
    if warned:
        assert got["modelNotice"]["text"] == (
            f"OpenAI's shutdown date for {model} is 14 January 2027. After that, AI "
            "features that use it stop working.")
        assert got["modelNotice"]["use"] == "gpt-6-luna"
    prefs = c.put(f"{API}/job-settings", json={"enrich": {"model": model}}).get_json()
    assert bool(prefs["enrich"]["modelNotice"]) is warned
    assert prefs["enrich"]["model"] == model and prefs["organize"]["modelNotice"] is None


@pytest.mark.parametrize("saved_url, area, warned", [
    ("", dict(provider="openai"), True),                     # blank: the stored model
    ("", dict(provider="openai", model="gpt-6-luna"), False),
    ("", dict(provider="openai", baseUrl=GATEWAY), False), ("", dict(provider="claude", model=OLD), False),
    (GATEWAY, dict(provider="openai", model=OLD), False),    # a saved gateway keeps the name
    (GATEWAY, dict(provider="openai", model=OLD, baseUrl=EU), True), ("", dict(), False)])
@pytest.mark.parametrize("chat", ["ollama", "openai"])
def test_a_background_area_warns_about_the_model_it_ends_up_with(
        noauth_app, chat, saved_url, area, warned):
    c = noauth_app.test_client()
    c.put(f"{API}/settings", json={"provider": "openai", "model": OLD, "baseUrl": saved_url})
    c.put(f"{API}/settings", json={"provider": chat})
    c.put(f"{API}/job-settings", json={"organize": area})
    got = c.get(f"{API}/job-settings").get_json()["organize"]
    assert bool(got["modelNotice"]) is warned and got["model"] == area.get("model", "")


def test_no_warning_for_another_vendor(noauth_app):
    c = noauth_app.test_client()
    got = c.put(f"{API}/settings", json={"provider": "claude", "model": OLD}).get_json()
    assert got["modelNotice"] is None


def test_the_setting_has_no_default_of_its_own():
    """Blank has to stay blank until the server is known."""
    assert next(f for f in FIELDS if f.name == "OPENAI_MODEL").default == ""
    assert not openai_models.is_shut_down(openai_models.default_model(""), "")
    assert registry._REGISTRY["openai"] is OpenAIProvider
