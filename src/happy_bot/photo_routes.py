"""The daemon's photo search endpoints (photo_library.py, photo_index.py, immich_setup.py), merged into
its ``ROUTES``.

- ``GET /photos``: the ``photos`` settings without the key (``has_key`` instead), an Immich found on this
  computer when none is set up (``found``, with the library folder its container uses), Happy Bot's own
  Immich (``immich``), whether this computer could run one (``readiness``), its setup's progress
  (``setup``), and Happy Bot's own photo index (``index``: photo_index.PhotoIndex.status).
- ``POST /photos/check`` (``{"url", "api_key"}``; a null key means the saved one): test a connection; with
  ``sample`` true it also returns the newest few photos as thumbnails, so the user sees it working.
- ``POST /photos`` (``{"enabled", "url", "api_key", "library_folder"}``): save an Immich. Turning it on checks
  the connection first. ``{"source": "folders", "folders"}`` turns on Happy Bot's own photo search for those
  folders instead and starts reading them; posting it again reads them again. ``{"enabled": false}`` turns
  photo search off and keeps the rest, except that the own index is deleted (it is rebuilt when turned on).
- ``POST /photos/immich`` (``{"email", "name", "password", "pictures"}``): set up Happy Bot's own Immich in
  the background; ``GET /photos/immich`` follows it. ``POST /photos/immich/remove`` (``{"delete_data"}``)
  removes it and turns photo search off.
- ``GET /photos/search?q=&limit=``: Find a file's Photos group. Never an error: when photo search is off or
  Immich does not answer there are no hits and ``problem`` says why.

Errors are ``{"ok": false, "error", "code": "invalid"}``.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Callable

from . import immich_setup, photo_library
from .feature_runtime import SetupError
from .settings import SettingsError

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]


def _first(query: dict[str, list[str]], name: str, default: str = "") -> str:
    return (query.get(name) or [default])[0]


def _invalid(message: str) -> Reply:
    return 400, {"ok": False, "error": message, "code": "invalid"}


def status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    photos = server.settings.get("photos") or photo_library.DEFAULTS
    found = None
    if not photos.get("enabled"):
        found = photo_library.find_local()
        if found:
            found["library_folder"] = photo_library.detect_library(found["url"])
    return 200, {"ok": True, "enabled": photos.get("enabled", False), "source": photos.get("source", "immich"),
                 "folders": photos.get("folders", []), "url": photos.get("url", ""),
                 "has_key": bool(photos.get("api_key")), "library_folder": photos.get("library_folder", ""),
                 "found": found, "immich": immich_setup.status(), "readiness": immich_setup.readiness(),
                 "setup": server.immich_setup.status(), "index": server.photo_index.status()}


def _key(server: "AssistantServer", body: dict[str, Any]) -> str:
    key = body.get("api_key")
    if key is None:  # the saved one, for the same address
        saved = server.settings.get("photos") or {}
        return saved.get("api_key", "") if saved.get("url") == str(body.get("url") or "").rstrip("/") else ""
    return str(key)


def check(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    url = str(body.get("url") or "").strip().rstrip("/")
    key = _key(server, body)
    try:
        found = photo_library.check(url, key)
        if body.get("sample") is True:
            trial = {"photos": {"enabled": True, "url": url, "api_key": key,
                                "library_folder": str(body.get("library_folder") or "")}}
            found["sample"] = photo_library.search(trial, "photo", 4)
    except photo_library.PhotoError as error:
        return _invalid(str(error))
    return 200, {"ok": True, **found}


def _use_folders(server: "AssistantServer", body: dict[str, Any]) -> Reply | None:
    folders = body.get("folders")
    if not isinstance(folders, list) or not folders or not all(isinstance(f, str) for f in folders):
        return _invalid("Choose at least one folder of photos.")
    missing = next((f for f in folders if not os.path.isdir(f)), None)
    if missing:
        return _invalid(f"The folder {missing} is not there. Choose it again.")
    try:
        photos = photo_library.validate_photos({**(server.settings.get("photos") or {}), "enabled": True,
                                                "source": "folders", "folders": folders})
        server.mutate_settings(lambda settings: settings.update(photos=photos))
    except (photo_library.PhotoError, SettingsError) as error:
        return _invalid(str(error))
    server.photo_index.wake()
    return None


def save(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    if body.get("enabled") is False:
        was_folders = (server.settings.get("photos") or {}).get("source") == "folders"
        server.mutate_settings(lambda settings: settings["photos"].update(enabled=False))
        if was_folders:
            server.photo_index.forget()
        return status(server, query, body)
    if body.get("source") == "folders":
        return _use_folders(server, body) or status(server, query, body)
    url = str(body.get("url") or "").strip().rstrip("/")
    key = _key(server, body)
    folder = str(body.get("library_folder") or "").strip()
    try:
        photo_library.check(url, key)
        photos = photo_library.validate_photos({**(server.settings.get("photos") or {}), "enabled": True,
                                                "source": "immich", "url": url, "api_key": key,
                                                "library_folder": folder})
        was_folders = (server.settings.get("photos") or {}).get("source") == "folders"
        server.mutate_settings(lambda settings: settings.update(photos=photos))
    except (photo_library.PhotoError, SettingsError) as error:
        return _invalid(str(error))
    if was_folders:
        server.photo_index.forget()
    return status(server, query, body)


def immich_start(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    pictures = body.get("pictures") or []
    if not isinstance(pictures, list) or not all(isinstance(p, str) for p in pictures):
        return _invalid("Choose the folders of pictures for Immich.")
    try:
        job = server.immich_setup.start(server, str(body.get("email") or ""), str(body.get("name") or ""),
                                        str(body.get("password") or ""), pictures)
    except SetupError as error:
        return _invalid(str(error))
    return 200, {"ok": True, **job}


def immich_status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, **server.immich_setup.status(), "immich": immich_setup.status()}


def immich_remove(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    ours = immich_setup.status().get("url")
    try:
        immich_setup.remove(server.unit_dir, body.get("delete_data") is True)
    except (SetupError, OSError) as error:
        return _invalid(str(error))
    saved = server.settings.get("photos") or {}
    if ours and saved.get("source", "immich") == "immich" and saved.get("url") == ours:  # it pointed at the one removed
        server.mutate_settings(lambda settings: settings.update(photos={**photo_library.DEFAULTS,
                                                                        "folders": saved.get("folders", [])}))
    return status(server, query, body)


def search(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    text = _first(query, "q").strip()
    try:
        limit = max(1, min(24, int(_first(query, "limit", "8"))))
    except ValueError:
        return _invalid("limit must be a number")
    if len(text) < 3 or not (server.settings.get("photos") or {}).get("enabled"):
        return 200, {"ok": True, "query": text, "hits": [], "available": False}
    try:
        hits = photo_library.search(server.settings, text, limit)
    except photo_library.PhotoError as error:
        return 200, {"ok": True, "query": text, "hits": [], "available": True, "problem": str(error)}
    return 200, {"ok": True, "query": text, "hits": hits, "available": True}


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("GET", "/photos"): status,
    ("POST", "/photos/check"): check,
    ("POST", "/photos"): save,
    ("POST", "/photos/immich"): immich_start,
    ("GET", "/photos/immich"): immich_status,
    ("POST", "/photos/immich/remove"): immich_remove,
    ("GET", "/photos/search"): search,
}
