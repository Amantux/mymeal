"""OpenAI provider (Chat Completions).

Model is configurable via ``MYMEAL_OPENAI_MODEL``. Uses the official ``openai``
SDK's ``chat.completions`` surface, which Ollama and other OpenAI-compatible
servers also speak — but a dedicated Ollama adapter ships separately so a local
install needs no OpenAI dependency.
"""
from __future__ import annotations

import json

from .base import SEARCH_SECONDS, AIProvider, ChatResult, ProviderError, ToolCall
from .openai_models import (
    DEFAULT_MODEL, asks_openai, chat_params, default_model, image_params, is_shut_down,
    search_params,
)


class OpenAIProvider(AIProvider):
    name = "openai"
    base_url = None

    def __init__(self, settings=None):
        from .settings_access import resolved
        cfg = resolved(settings)
        # OPENAI_API_KEY from the environment is in cfg, when it is for this server.
        self.api_key = cfg.OPENAI_API_KEY
        self.timeout = cfg.AI_TIMEOUT_SECONDS
        self.base_url = cfg.OPENAI_BASE_URL or None  # optional override
        self.model = cfg.OPENAI_MODEL or default_model(self.base_url)
        self._client = None

    def available(self) -> bool:
        return bool(self.api_key)

    def _get_client(self):
        if self._client is None:
            try:
                import openai
            except ImportError as exc:  # pragma: no cover - dependency missing
                raise ProviderError("openai SDK not installed") from exc
            kwargs = {"api_key": self.api_key}
            if self.base_url:
                kwargs["base_url"] = self.base_url
            self._client = openai.OpenAI(**kwargs)
        return self._client

    def _call_failed(self, exc):
        own = asks_openai(self.base_url)
        self._failed("OpenAI" if own else "The AI server", exc,
                     shut_down=is_shut_down(self.model, self.base_url),
                     use=DEFAULT_MODEL if own and self.model != DEFAULT_MODEL else "")

    def _complete(self, system: str, prompt: str, max_tokens: int) -> str:
        client = self._get_client()
        # Raw SDK errors must not escape: callers (recipe import) only handle
        # ProviderError, so an unwrapped one becomes a 500 with an HTML body and
        # unsanitized upstream text. Wrap + redact, like chat() does.
        try:
            resp = client.chat.completions.create(
                **chat_params(self.model, self.base_url, max_tokens),
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
            )
        except Exception as exc:   # normalise every SDK failure
            self._call_failed(exc)
        return resp.choices[0].message.content or ""

    def _complete_image(self, system, prompt, image_b64, media_type, max_tokens) -> str:
        client = self._get_client()
        data_uri = f"data:{media_type};base64,{image_b64}"
        try:
            resp = client.chat.completions.create(
                **chat_params(self.model, self.base_url, max_tokens),
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {
                            "url": data_uri, **image_params(self.model, self.base_url)}},
                    ]},
                ],
            )
        except Exception as exc:   # normalise every SDK failure
            self._call_failed(exc)
        return resp.choices[0].message.content or ""

    def can_search(self) -> bool:
        # Another server that speaks the protocol may ignore the tool, and an answer
        # without a search would look like one with.
        return self.available() and asks_openai(self.base_url)

    def search_web(self, system, prompt):
        """https://developers.openai.com/api/docs/guides/tools-web-search"""
        client = self._get_client()
        try:
            resp = client.with_options(timeout=SEARCH_SECONDS, max_retries=0).responses.create(
                model=self.model, instructions=system, input=prompt,
                tools=[{"type": "web_search", "search_context_size": "low"}],
                tool_choice="required", max_tool_calls=2, max_output_tokens=4096,
                store=False, **search_params(self.model),
            )
        except Exception as exc:   # normalise every SDK failure
            self._call_failed(exc)
        if resp.status != "completed":
            raise ProviderError("OpenAI's web search did not finish.")
        parts = [c for item in resp.output if item.type == "message"
                 for c in item.content if c.type == "output_text"]
        return "\n".join(c.text for c in parts), [
            (a.url, None) for c in parts for a in c.annotations if a.type == "url_citation"]

    def chat(self, messages, system="", tools=None, max_tokens=2048) -> ChatResult:
        client = self._get_client()
        msgs = ([{"role": "system", "content": system}] if system else []) + messages
        kwargs = {**chat_params(self.model, self.base_url, max_tokens), "messages": msgs}
        if tools:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t.get("description", ""),
                        "parameters": t.get("parameters", {"type": "object"}),
                    },
                }
                for t in tools
            ]
        try:
            resp = client.chat.completions.create(**kwargs)
        except Exception as exc:   # normalise every SDK failure
            self._call_failed(exc)
        msg = resp.choices[0].message
        out = ChatResult(content=msg.content or "")
        for call in msg.tool_calls or []:
            out.tool_calls.append(
                ToolCall(
                    id=call.id,
                    name=call.function.name,
                    arguments=json.loads(call.function.arguments or "{}"),
                )
            )
        return out

    def chat_stream(self, messages, system="", tools=None, max_tokens=2048):
        """True token streaming via Chat Completions ``stream=True``. Text arrives
        as ``delta.content``; tool calls arrive fragmented across chunks and are
        reassembled by index before their JSON arguments are parsed."""
        client = self._get_client()
        msgs = ([{"role": "system", "content": system}] if system else []) + messages
        kwargs = {**chat_params(self.model, self.base_url, max_tokens),
                  "messages": msgs, "stream": True}
        if tools:
            kwargs["tools"] = [
                {"type": "function", "function": {
                    "name": t["name"], "description": t.get("description", ""),
                    "parameters": t.get("parameters", {"type": "object"})}}
                for t in tools
            ]
        content = ""
        frags: dict[int, dict] = {}
        try:
            for chunk in client.chat.completions.create(**kwargs):
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta.content:
                    content += delta.content
                    yield {"type": "delta", "text": delta.content}
                for tc in (delta.tool_calls or []):
                    slot = frags.setdefault(tc.index, {"id": "", "name": "", "args": ""})
                    if tc.id:
                        slot["id"] = tc.id
                    if tc.function and tc.function.name:
                        slot["name"] = tc.function.name
                    if tc.function and tc.function.arguments:
                        slot["args"] += tc.function.arguments
        except Exception as exc:   # normalize SDK/HTTP errors
            self._call_failed(exc)
        out = ChatResult(content=content)
        for idx in sorted(frags):
            f = frags[idx]
            try:
                args = json.loads(f["args"] or "{}")
            except json.JSONDecodeError:
                args = {}
            out.tool_calls.append(ToolCall(
                id=f["id"] or f"call_{idx}", name=f["name"], arguments=args))
        yield {"type": "final", "result": out}
