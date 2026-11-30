"""The daemon's endpoints for the large-downloads folder (download_storage.py), merged into its ``ROUTES``.

- ``GET /storage``: the folder in use (``""`` for Happy Bot's own), its free space, what it holds and any
  move under way; the settings page polls it while a move runs.
- ``POST /storage/check`` (``{"folder"}``): whether a folder can be used, with its free space and any
  warning (a removable or network drive), before anything changes.
- ``POST /storage`` (``{"folder"}``): use that folder (``""`` for the default); what is already downloaded
  moves there in the background.
- ``POST /storage/cancel``: stop a move between chunks; nothing changes.

Errors are ``{"ok": false, "error", "code": "invalid"}``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from . import download_storage

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]


def status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, **download_storage.status(server)}


def check(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    folder = body.get("folder")
    if not isinstance(folder, str):
        return 400, {"ok": False, "error": "Choose a folder.", "code": "invalid"}
    checked = download_storage.inspect(folder)
    return 200, {**checked, "ok": checked["ok"]}


def change(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    folder = body.get("folder")
    if not isinstance(folder, str):
        return 400, {"ok": False, "error": "Choose a folder.", "code": "invalid"}
    try:
        return 200, {"ok": True, "move": server.download_storage.start(server, folder)}
    except download_storage.StorageError as error:
        return 400, {"ok": False, "error": str(error), "code": "invalid"}


def cancel(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    server.download_storage.cancel.set()
    return status(server, query, body)


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("GET", "/storage"): status,
    ("POST", "/storage/check"): check,
    ("POST", "/storage"): change,
    ("POST", "/storage/cancel"): cancel,
}
