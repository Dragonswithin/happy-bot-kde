"""The daemon's endpoints for where Happy Bot keeps its files, merged into its ``ROUTES``.

Every endpoint takes a ``kind`` (a query parameter for GET, a body field for POST). The large downloads
are ``models``, ``archives`` and ``pictures``, or ``large_downloads`` (the default) for all three together;
they belong to download_storage.py and move in the background while the daemon runs. The smaller feature
stores (``feature_locations.KINDS``: history, voices, the search index and so on) belong to
feature_locations.py; a change to one is saved and applied before the daemon's next start. ``settings`` and
``session`` only report their fixed folders.

- ``GET /storage``: the folder in use (``""`` for Happy Bot's own), its paths, free space, what it holds
  and any move under way or scheduled; the settings page polls it while a move runs.
- ``POST /storage/check`` (``{"folder", "kind"}``): whether a folder can be used, with its free space and any
  warning (a removable or network drive), before anything changes.
- ``POST /storage`` (``{"folder", "kind"}``): use that folder (``""`` for the default). Large downloads move
  there in the background; a feature store is scheduled, or switched at once when it holds nothing yet.
- ``POST /storage/cancel``: stop a background move between chunks; nothing changes.
- ``POST /storage/ssds``: the SSD volumes that could hold chat models, each with a measured read speed and
  the fastest marked (ssd_check.py). Blocks for a few seconds per drive; one check at a time.

Errors are ``{"ok": false, "error", "code": "invalid"}``; the drive check reports ``{"ok": false, "error"}``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

import os
from pathlib import Path
import subprocess

from . import feature_locations, download_storage, ssd_check

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]


def status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    kind = query.get("kind", ["large_downloads"])[0]
    if kind in feature_locations.KINDS:
        return 200, {"ok": True, **feature_locations.describe(kind)}
    if kind in ("settings", "session"):
        folder = server.config_file.parent if kind == "settings" else server.runtime_dir
        return 200, {"ok": True, "readonly": True, "paths": [str(folder)], "recommended_paths": [str(folder)]}
    if kind not in ("models", "archives", "pictures", "large_downloads"):
        return 400, {"ok": False, "error": "Unknown storage location."}
    return 200, {"ok": True, **download_storage.status(server, kind)}


def check(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    folder = body.get("folder")
    if not isinstance(folder, str):
        return 400, {"ok": False, "error": "Choose a folder.", "code": "invalid"}
    kind = body.get("kind", "large_downloads")
    if isinstance(kind, str) and kind in feature_locations.KINDS:
        try:
            value = feature_locations.validate_destination(kind, folder)
            checked = download_storage.inspect(str(Path(value) / f"HappyBotData-{os.getuid()}" / kind) if value else "")
            return 200, {**checked, "folder": value}
        except ValueError as error:
            return 200, {"ok": False, "problem": str(error)}
    checked = download_storage.inspect(folder)
    return 200, {**checked, "ok": checked["ok"]}


def check_ssds(server, query, body):
    try:
        return 200, {"ok": True, "drives": ssd_check.check(server)}
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        return 400, {"ok": False, "error": str(error)}


def change(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    folder = body.get("folder")
    if not isinstance(folder, str):
        return 400, {"ok": False, "error": "Choose a folder.", "code": "invalid"}
    try:
        kind = body.get("kind", "large_downloads")
        if isinstance(kind, str) and kind in feature_locations.KINDS:
            return 200, {"ok": True, "move": feature_locations.schedule(kind, folder)}
        return 200, {"ok": True, "move": server.download_storage.start(server, folder, body.get("kind", "large_downloads"))}
    except download_storage.StorageError as error:
        return 400, {"ok": False, "error": str(error), "code": "invalid"}


def cancel(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    server.download_storage.cancel.set()
    return status(server, query, body)


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("GET", "/storage"): status,
    ("POST", "/storage/ssds"): check_ssds,
    ("POST", "/storage/check"): check,
    ("POST", "/storage"): change,
    ("POST", "/storage/cancel"): cancel,
}
