"""The daemon's saved-conversation endpoints, a running turn's cancel and approvals, and clearing saved
history; kept apart from ``daemon_routes`` and merged into its ``ROUTES`` by ``daemon_http``.

- ``POST /cancel`` ``{"conversation_id"}``: stop a conversation's running turn.
- ``POST /approve`` ``{"id", "decision": "allow"|"deny", "remember": bool}``: the user's answer to an
  approval request (``server.approvals``).
- ``GET /conversations``: saved conversations, newest first (``{id, title, created, updated, requests}``),
  with the picture sessions among them (``kind`` "pictures", picture_sessions.py), which delete, pin and
  clear below also cover.
- ``GET /conversation?id=...``: one conversation's display events, for the popup to redraw it.
- ``GET /context/usage?id=&model=``: how much of a model's context the conversation would use
  (``ask_stream.preview_context``).
- ``POST /conversations/delete``: ``{"id": ...}`` or ``{"all": true}`` (the latter clears conversations).
- ``POST /conversations/pin``: ``{"id": ..., "pinned": bool}``; pinned ones are listed first and kept past
  ``history_days``.
- ``POST /conversations/export``: save one chat (``id``) or every chat (``all: true``) to the local Markdown
  ``path`` selected in Settings (``conversation_export``).
- ``POST /history/clear`` ``{"kind"}``: clear one explicit kind: search suggestions, conversations,
  activity, undo, previous months' usage, or temporary cache files and graph samples. Clearing
  conversations or searches holds ``server.history_clear_lock`` and tells the icon (``server.activity``) so
  open windows drop what they show; the conversation clear is also recorded in
  ``server.conversation_clear_marker``.

Errors are ``{"ok": false, "error", "code"}``; a conversation that is gone is 404.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import app_context, conversation_export, spend
from .runtime_paths import write_private_file

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]
Route = Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]


def _error(status: int, message: str, code: str) -> Reply:
    return status, {"ok": False, "error": message, "code": code}


def _first(query: dict[str, list[str]], name: str, default: str = "") -> str:
    return (query.get(name) or [default])[0]


def cancel(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, "cancelled": server.conversations.cancel(str(body.get("conversation_id") or ""))}


def approve(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    accepted = server.approvals.resolve(
        str(body.get("id") or ""), str(body.get("decision") or ""), bool(body.get("remember", False)))
    if not accepted:
        return _error(404, "That request is no longer waiting for an answer.", "invalid")
    return 200, {"ok": True}


def list_conversations(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    from . import picture_sessions
    found = server.conversations.list() + picture_sessions.summaries()
    found.sort(key=lambda item: item.get("updated", 0), reverse=True)
    return 200, {"ok": True, "conversations": found}


def get_context_usage(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    from .ask_stream import preview_context

    return 200, {"ok": True, "context_usage": preview_context(server, _first(query, "id"), _first(query, "model"))}


def get_conversation(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    conversation = server.conversations.get(_first(query, "id"))
    if conversation is None:
        return _error(404, "That conversation is no longer saved.", "invalid")
    return 200, {"ok": True, "id": conversation.id, "created": conversation.created,
                 "title": conversation.title, "model": conversation.model,
                 "events": conversation.events, "context_usage": conversation.context_usage}


def export_conversations(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    path = body.get("path")
    chat_id = body.get("id")
    if not isinstance(path, str) or not (
        (set(body) == {"path", "all"} and body["all"] is True)
        or (set(body) == {"path", "id"} and isinstance(chat_id, str) and chat_id)
    ):
        return _error(400, "Select a conversation or choose all conversations and a destination file.", "invalid")
    try:
        count = conversation_export.save_markdown(server.conversations, Path(path), chat_id)
    except (OSError, ValueError) as error:
        return _error(400, str(error), "export_failed")
    return 200, {"ok": True, "count": count}


def delete_conversations(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    if body.get("all") is True:
        return clear_history(server, query, {"kind": "conversations"})
    from . import picture_sessions
    chosen = str(body.get("id") or "")
    if not (server.conversations.delete(chosen) or picture_sessions.delete(chosen)):
        return _error(404, "That conversation is no longer saved.", "invalid")
    return 200, {"ok": True, "deleted": 1}


def clear_history(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    from . import permissions, undo_journal

    kind = body.get("kind")
    if set(body) != {"kind"} or kind not in ("search", "conversations", "activity", "undo", "cache", "usage"):
        return _error(400, "Choose one type of saved data to clear.", "invalid")
    try:
        if kind == "conversations":
            with server.history_clear_lock:
                from . import picture_sessions
                deleted = server.conversations.delete_all() + picture_sessions.delete_all()
                when = server.conversations.cleared_at
                server.activity.history_cleared("conversation", when)
                write_private_file(server.conversation_clear_marker, str(when))
            return 200, {"ok": True, "deleted": deleted}
        if kind == "search":
            with server.history_clear_lock:
                server.search_history.clear()
                server.krunner.clear()
                server.activity.history_cleared("search", server.search_history.index.history_since)
        elif kind == "activity":
            permissions.clear_activity(server.runtime_dir)
        elif kind == "undo":
            undo_journal.clear_history(server.runtime_dir)
        elif kind == "usage":
            spend.clear_past_usage()
        else:
            server.voice.clear_cache()
            app_context.clear_screenshots(server.runtime_dir)
            server.system_history.clear()
    except OSError as exc:
        return _error(500, f"Could not finish clearing {kind}: {exc}", "clear_failed")
    return 200, {"ok": True}


def pin_conversation(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    from . import picture_sessions
    chosen, pinned = str(body.get("id") or ""), body.get("pinned") is True
    if not (server.conversations.set_pinned(chosen, pinned) or picture_sessions.set_pinned(chosen, pinned)):
        return _error(404, "That conversation is no longer saved.", "invalid")
    return 200, {"ok": True}


ROUTES: dict[tuple[str, str], Route] = {
    ("POST", "/cancel"): cancel,
    ("POST", "/approve"): approve,
    ("GET", "/conversations"): list_conversations,
    ("GET", "/context/usage"): get_context_usage,
    ("GET", "/conversation"): get_conversation,
    ("POST", "/conversations/export"): export_conversations,
    ("POST", "/conversations/delete"): delete_conversations,
    ("POST", "/history/clear"): clear_history,
    ("POST", "/conversations/pin"): pin_conversation,
}
