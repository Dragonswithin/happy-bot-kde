"""The daemon's endpoints for the bar's quick results (everything it shows besides files) and an
application result's menu; kept apart from ``daemon_routes`` and merged into its ``ROUTES`` by
``daemon_http``.

- ``GET /quick?q=...[&scope=all|files|calculate|commands]``: instant commands, answers, characters,
  applications, settings pages, browser bookmarks and history when the user switched them on, and
  conversations (``quick_results.gather``); ``scope`` narrows them for "Find a file", the Calculate page and
  Home (``quick_results.SCOPES``).
- ``GET /quick/recent``: what the empty bar suggests (recent applications, files, settings pages, chats, and
  websites when recent websites are switched on; ``quick_results.recent``); ``POST /quick/recent/remove``
  ``{"kind", "target"}`` hides one.
- ``POST /quick/activate`` ``{"action": {...}}``: one of those results; an instant command runs its tool
  here and is written to the action log (``quick_results.activate``).
- ``GET /quick/app?path=...``: what an application result's menu offers (``{package, source, update,
  uninstall, autostart}``, ``app_actions``); ``POST /quick/app`` (``{"path", "action"}``) does one:
  ``update`` or ``uninstall`` opens a terminal running the user's package manager, where the user confirms;
  ``autostart_on``/``autostart_off`` change the login entry. Each is written to the action log.

Query text is cut to ``MAX_QUERY_CHARS``. Errors are ``{"ok": false, "error", "code"}``.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, Callable

from . import app_actions, quick_results

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]
Route = Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]

MAX_QUERY_CHARS = 500


def _error(status: int, message: str, code: str) -> Reply:
    return status, {"ok": False, "error": message, "code": code}


def _first(query: dict[str, list[str]], name: str, default: str = "") -> str:
    return (query.get(name) or [default])[0]


def quick(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    text = _first(query, "q").strip()[:MAX_QUERY_CHARS]
    scope = _first(query, "scope", "all")
    if scope not in quick_results.SCOPES:
        return _error(400, f"scope must be one of {', '.join(quick_results.SCOPES)}", "invalid")
    ui = server.settings.get("ui") or {}
    return 200, {"ok": True, "query": text, "results": quick_results.gather(
        text, server.conversations.list(), ui.get("search_bookmarks") is True, ui.get("search_history") is True,
        server.search_history.index, removed=server.search_history.removed_recent(), scope=scope)}


def quick_recent(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    ui = server.settings.get("ui") or {}
    return 200, {"ok": True, "results": quick_results.recent(
        server.conversations.list(), ui.get("search_history") is True, since=server.search_history.index.history_since,
        removed=server.search_history.removed_recent())}


def quick_remove_recent(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        server.search_history.remove_recent(body.get("kind"), body.get("target"))
    except ValueError as exc:
        return _error(400, str(exc), "invalid")
    except OSError:
        return _error(500, "Could not remove the recent entry.", "save_failed")
    return 200, {"ok": True}


def quick_activate(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    action = body.get("action")
    if not isinstance(action, dict):
        return _error(400, "action is required", "invalid")
    try:
        return 200, {"ok": True, "message": quick_results.activate(action, server)}
    except quick_results.ActivationError as error:
        return _error(400, str(error), "invalid")


def quick_app(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        return 200, {"ok": True, **app_actions.describe(_first(query, "path"))}
    except app_actions.AppActionError as error:
        return _error(404, str(error), "invalid")


def quick_app_action(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    from .permissions import append_audit

    path, action = str(body.get("path") or ""), str(body.get("action") or "")
    try:
        message = app_actions.carry_out(path, action, str(server.settings["agent"].get("terminal", "")))
    except app_actions.AppActionError as error:
        return _error(400, str(error), "invalid")
    append_audit(server.runtime_dir, {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tool": f"app_{action}",
                                      "risk": "danger" if action == "uninstall" else "change",
                                      "outcome": "chosen from the search bar's menu", "arguments": path[:2000]})
    return 200, {"ok": True, "message": message}


ROUTES: dict[tuple[str, str], Route] = {
    ("GET", "/quick"): quick,
    ("GET", "/quick/recent"): quick_recent,
    ("POST", "/quick/recent/remove"): quick_remove_recent,
    ("POST", "/quick/activate"): quick_activate,
    ("GET", "/quick/app"): quick_app,
    ("POST", "/quick/app"): quick_app_action,
}
