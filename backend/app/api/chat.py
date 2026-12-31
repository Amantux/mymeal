"""Conversational cooking-assistant endpoints."""
import json

from flask import Blueprint, request, jsonify, abort, Response, stream_with_context

from ..extensions import db, limiter
from ..models import ChatSession, ChatMessage
from ..auth import login_required, current_group
from ..schemas.serializers import (
    chat_session_out,
    chat_session_summary,
    chat_message_out,
)
from ..services.ai.base import ProviderError
from ..services.metrics import Timer
from ..services.ai.registry import get_provider
from ..services.ai.agent import run_chat, run_chat_stream, actions_from_trace

bp = Blueprint("chat", __name__)


def _get_session(session_id) -> ChatSession:
    s = db.session.get(ChatSession, session_id)
    if not s or s.group_id != current_group().id:
        abort(404)
    return s


@bp.get("/ai/chat/sessions")
@login_required
def list_sessions():
    sessions = (
        db.session.query(ChatSession)
        .filter_by(group_id=current_group().id)
        .order_by(ChatSession.updated_at.desc())
        .all()
    )
    return jsonify({"items": [chat_session_summary(s) for s in sessions]})


@bp.get("/ai/chat/sessions/<session_id>")
@login_required
def get_session(session_id):
    return jsonify(chat_session_out(_get_session(session_id)))


@bp.delete("/ai/chat/sessions/<session_id>")
@login_required
def delete_session(session_id):
    db.session.delete(_get_session(session_id))
    db.session.commit()
    return "", 204


_EDIBL_UNREACHABLE = "Couldn't reach Edibl to undo — check the Edibl connection."
_INVALID_ID = "Invalid undo reference."


def _safe_id(value):
    """An id that goes into a sibling URL path segment must be a plain id — never
    a path. Reject anything with `/` or `..` so the id can't smuggle a different
    resource into the request (the whitelist names a kind + id, not a path)."""
    s = str(value or "")
    return s if (s and "/" not in s and ".." not in s) else None


def _reversed(res):
    """Reversal succeeded, or the target was already gone (404) — either way the
    action is undone. Anything else is a real failure."""
    if res.get("ok") or res.get("status") == 404:
        return True, None
    return False, _EDIBL_UNREACHABLE


def _undo_edibl_stock(data):
    """Undo an `edibl_add_stock` by deleting the lot in Edibl."""
    from ..services.edibl import EdiblClient
    lot_id = _safe_id(data.get("id"))
    if not lot_id:
        return False, _INVALID_ID
    return _reversed(EdiblClient.from_settings().delete_stock(lot_id))


def _undo_edibl_shopping(data):
    """Undo an `edibl_add_to_shopping` by deleting the Edibl shopping item."""
    from ..services.edibl import EdiblClient
    item_id = _safe_id(data.get("id"))
    if not item_id:
        return False, _INVALID_ID
    return _reversed(EdiblClient.from_settings().delete_shopping(item_id))


def _undo_edibl_unconsume(data):
    """Undo an `edibl_record_consumption` by restoring the amount to the lot and
    deleting the consumption event in Edibl. Idempotent on the Edibl side."""
    from ..services.edibl import EdiblClient
    lot_id = _safe_id(data.get("lotId"))
    if not lot_id:
        return False, _INVALID_ID
    # consumptionId/amount travel in the JSON body, not the URL — no path risk.
    return _reversed(EdiblClient.from_settings().unconsume(
        lot_id, data.get("consumptionId"), data.get("amount") or 0))


# Undo kinds the SERVER must reverse because the browser can't reach the target
# (a sibling app on the internal network). Client-reversible kinds like
# `shopping_item` are handled in the frontend and never hit this endpoint.
# Whitelisted — the client names a kind + the ids to reverse, never a path.
_SERVER_UNDO = {
    "edibl_stock": _undo_edibl_stock,
    "edibl_shopping": _undo_edibl_shopping,
    "edibl_unconsume": _undo_edibl_unconsume,
}


@bp.post("/ai/chat/undo")
@login_required
def undo_action():
    """Reverse a cross-app chat action the browser cannot reverse itself.
    Body: {kind, ...ids}. Only whitelisted kinds are accepted."""
    data = request.get_json(force=True) or {}
    handler = _SERVER_UNDO.get(data.get("kind"))
    if not handler:
        return jsonify({"error": f"unknown undo kind {data.get('kind')}"}), 400
    try:
        ok, err = handler(data)
    except Exception:  # noqa: BLE001 — undo must never 500; degrade to 502
        ok, err = False, _EDIBL_UNREACHABLE
    if ok:
        return jsonify({"undone": True})
    return jsonify({"undone": False, "error": err}), 502


def _provider_name(provider) -> str:
    """The provider's short id, for the metric only.

    getattr, not attribute access: the tool loop needs nothing from a provider
    but .chat/.chat_stream, so a perfectly valid adapter may not carry a name —
    and a metric must never be the reason a chat turn fails.
    """
    return getattr(provider, "name", "?")


def _next_position(session) -> int:
    return (max((m.position for m in session.messages), default=-1)) + 1


@bp.post("/ai/chat")
@login_required
@limiter.limit("30 per minute")  # bounds LLM cost / abuse
def chat():
    """Send a message to the assistant. Creates a session if none is given."""
    data = request.get_json(force=True) or {}
    message = str(data.get("message") or "").strip()
    if not message:
        return jsonify({"error": "message is required"}), 422

    try:
        provider = get_provider()
    except ProviderError as exc:
        # Our own sentence: providers never put upstream text in a ProviderError.
        return jsonify({"error": str(exc)}), 503

    gid = current_group().id
    session_id = data.get("sessionId")
    if session_id:
        session = _get_session(session_id)
    else:
        session = ChatSession(title=message[:60] or "New chat", group_id=gid)
        db.session.add(session)
        db.session.flush()

    history = [{"role": m.role, "content": m.content} for m in session.messages]

    with Timer("chat", mode="post", provider=_provider_name(provider)) as timer:
        try:
            result = run_chat(gid, provider, history, message)
        except ProviderError as exc:
            # Discard the flushed-but-uncommitted session and any tool writes so
            # a failed turn leaves no phantom session or partial shopping-list
            # item. ok is set explicitly: the exception is handled here, so it
            # never reaches the Timer, which would otherwise record a success.
            db.session.rollback()
            timer.set(ok=False)
            # Our own sentence: providers never put upstream text in a ProviderError.
            return jsonify({"error": str(exc)}), 502
        timer.set(toolRounds=len(result["trace"]))

    pos = _next_position(session)
    user_msg = ChatMessage(
        role="user", content=message, position=pos, session_id=session.id
    )
    assistant_msg = ChatMessage(
        role="assistant",
        content=result["reply"],
        tool_trace=json.dumps(result["trace"]),
        position=pos + 1,
        session_id=session.id,
    )
    db.session.add_all([user_msg, assistant_msg])
    db.session.commit()

    return jsonify(
        {
            "sessionId": session.id,
            "reply": result["reply"],
            "trace": result["trace"],
            "actions": actions_from_trace(result["trace"]),
            "message": chat_message_out(assistant_msg),
        }
    )


@bp.post("/ai/chat/stream")
@login_required
@limiter.limit("30 per minute")
def chat_stream():
    """Streaming twin of :func:`chat`: an NDJSON stream of
    ``{"type":"delta","text"}`` / ``{"type":"tool","name"}`` events ending with a
    terminal ``{"type":"done", sessionId, reply, actions, message}`` (or
    ``{"type":"error","error"}``). Same single-commit / rollback model as ``chat``;
    ALL writes happen inside the generator so the session INSERT and the message
    INSERTs share one transaction within the streaming context."""
    data = request.get_json(force=True) or {}
    message = str(data.get("message") or "").strip()
    if not message:
        return jsonify({"error": "message is required"}), 422

    try:
        provider = get_provider()
    except ProviderError as exc:
        # Our own sentence: providers never put upstream text in a ProviderError.
        return jsonify({"error": str(exc)}), 503

    gid = current_group().id
    session_id = data.get("sessionId")
    existing = _get_session(session_id) if session_id else None
    history = ([{"role": m.role, "content": m.content} for m in existing.messages]
               if existing is not None else [])

    def generate():
        if existing is not None:
            session = existing
        else:
            session = ChatSession(title=message[:60] or "New chat", group_id=gid)
            db.session.add(session)
            db.session.flush()

        reply, trace = "", []
        # Timed inside the generator: nothing here runs until the response body
        # is consumed, so a timer started in the view would measure the wait for
        # the client rather than the turn. ttftMs is the number that matters for
        # a stream — total time says little when tokens arrive progressively.
        with Timer("chat", mode="stream", provider=_provider_name(provider)) as timer:
            try:
                for ev in run_chat_stream(gid, provider, history, message):
                    if ev["type"] == "delta":
                        timer.mark("ttftMs")
                        yield json.dumps({"type": "delta", "text": ev["text"]}) + "\n"
                    elif ev["type"] == "tool":
                        yield json.dumps({"type": "tool", "name": ev["name"]}) + "\n"
                    elif ev["type"] == "done":
                        reply, trace = ev["reply"], ev["trace"]
            except ProviderError as exc:
                db.session.rollback()
                # ok is set explicitly on every failure path: the exception is
                # handled here, so it never reaches the Timer, which would
                # otherwise record the failed turn as a success.
                timer.set(ok=False)
                yield json.dumps({"type": "error", "error": str(exc)}) + "\n"
                return
            except Exception:  # noqa: BLE001 - never leak a stack into the stream
                db.session.rollback()
                timer.set(ok=False)
                yield json.dumps({"type": "error", "error": "The assistant failed."}) + "\n"
                return
            timer.set(toolRounds=len(trace))

            try:
                pos = _next_position(session)
                user_msg = ChatMessage(role="user", content=message, position=pos,
                                       session_id=session.id)
                assistant_msg = ChatMessage(
                    role="assistant", content=reply, tool_trace=json.dumps(trace),
                    position=pos + 1, session_id=session.id)
                db.session.add_all([user_msg, assistant_msg])
                db.session.commit()
            except Exception:  # noqa: BLE001 - a commit failure must surface, not end silently
                db.session.rollback()
                timer.set(ok=False)
                yield json.dumps(
                    {"type": "error", "error": "Could not save the reply."}) + "\n"
                return
            yield json.dumps({
                "type": "done",
                "sessionId": session.id,
                "reply": reply,
                "actions": actions_from_trace(trace),
                "message": chat_message_out(assistant_msg),
            }) + "\n"

    return Response(
        stream_with_context(generate()),
        mimetype="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
