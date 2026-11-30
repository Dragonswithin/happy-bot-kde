"""The ``photos`` settings section, and searching the user's photos through their Immich server.

Photo search has two sources (``source``). ``"immich"``: Immich (immich.app) keeps a photo library and
understands it with its own machine-learning service: "Smart Search" matches photos to a description
("dog on the beach"), and face recognition gives the people in them names. Happy Bot asks it rather
than understanding pictures itself; most of this module is that client. ``"folders"``: Happy Bot's own
photo search, for users without Immich: photo_index.py indexes the ``folders`` the user chose by each
file's own details (date, place, camera, folder), and ``search`` hands the query to it. The section
(``DEFAULTS``, checked by ``validate_photos``) holds:

- ``enabled``, and ``source`` (``"immich"`` or ``"folders"``; settings from before ``source`` mean Immich);
- ``folders``: for ``"folders"``, the absolute folders whose photos are indexed (kept when the user
  switches to Immich, so switching back is quick);
- ``url``: Immich's address, such as ``http://127.0.0.1:2283`` (no ``/api``);
- ``api_key``: a key the user created in Immich (or that immich_setup.py created when it set Immich up),
  sent as ``x-api-key`` to that address only; it needs only ``REQUIRED_PERMISSIONS``;
- ``library_folder``: where Immich's ``/data`` folder is on this computer, so a photo can be opened as a
  file (``local_path``); empty for an Immich on another computer, which then opens in its web page.
  Photos from an external library (a folder Immich reads in place, mounted at the same path) open
  directly when their path exists here.

``find_local`` looks for an Immich on this computer by its public version endpoint, and ``detect_library``
reads its container's storage mount (Docker or Podman) to suggest ``library_folder``. ``check`` tests an
address and key: Immich's version, the key's permissions and whether Smart Search is on, each failure
in words the user can act on. ``search`` runs a query: names that match people the user named in
Immich (``/api/search/person``) narrow it to those people, the remaining words go to Smart Search
(``/api/search/smart``; with only names, the people's newest photos come from ``/api/search/metadata``),
and each hit carries a small thumbnail as a ``data:`` URL fetched here, so the key never leaves the
daemon. The user's Immich counts as their own server (network.py ``own_server_origins``), so it works
under Local only. Everything runs on the caller's thread; each request waits at most ``TIMEOUT``.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request

from . import network, photo_index

DEFAULTS = {"enabled": False, "source": "immich", "folders": [], "url": "", "api_key": "", "library_folder": ""}
SOURCES = ("immich", "folders")
MAX_FOLDERS = 20
REQUIRED_PERMISSIONS = ("asset.read", "asset.view", "person.read")
LOCAL_ADDRESSES = ("http://127.0.0.1:2283", "http://localhost:2283")
CONTAINER_DATA = "/data"  # where Immich's server container keeps its library (``UPLOAD_LOCATION``)
TIMEOUT = 15
THUMBNAIL_BYTES = 200_000  # a thumbnail larger than this is left out
PREVIEW_BYTES = 15_000_000  # Immich's large preview (a JPEG about 1440 pixels wide), for a slide
MAX_QUERY_CHARS = 300


class PhotoError(ValueError):
    """Immich could not be reached or used; the message says what to do."""


def validate_photos(raw: Any) -> dict[str, Any]:
    """The ``photos`` settings section, normalised; raises ``PhotoError``."""
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise PhotoError("photos must be an object")
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise PhotoError(f"photos: unknown setting {sorted(unknown)[0]!r}")
    enabled, url, key, folder = (raw.get(name, DEFAULTS[name]) for name in ("enabled", "url", "api_key", "library_folder"))
    source, folders = raw.get("source", DEFAULTS["source"]), raw.get("folders", [])
    if not isinstance(enabled, bool):
        raise PhotoError("photos.enabled must be true or false")
    if source not in SOURCES:
        raise PhotoError('photos.source must be "immich" or "folders"')
    if (not isinstance(folders, list) or len(folders) > MAX_FOLDERS
            or not all(isinstance(f, str) and os.path.isabs(f) for f in folders)):
        raise PhotoError(f"photos.folders must be a list of at most {MAX_FOLDERS} absolute folders")
    if not isinstance(url, str) or (url and network.origin(url.rstrip("/")) is None):
        raise PhotoError("photos.url must be an http:// or https:// address")
    if not isinstance(key, str) or len(key) > 512:
        raise PhotoError("photos.api_key must be text")
    if not isinstance(folder, str) or (folder and not os.path.isabs(folder)):
        raise PhotoError("photos.library_folder must be an absolute folder")
    if enabled and source == "immich" and not (url and key):
        raise PhotoError("photos: an address and an API key are needed to turn photo search on")
    if enabled and source == "folders" and not folders:
        raise PhotoError("photos: choose at least one folder of photos")
    return {"enabled": enabled, "source": source,
            "folders": list(dict.fromkeys(os.path.normpath(f) for f in folders)),
            "url": url.rstrip("/"), "api_key": key.strip(), "library_folder": folder}


def _request(url: str, key: str, method: str, path: str, body: Any = None, *, raw: bool = False,
             limit: int = THUMBNAIL_BYTES) -> Any:
    headers = {"Accept": "application/json"}
    if key:
        headers["x-api-key"] = key
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = Request(f"{url.rstrip('/')}/api{path}", data=data, headers=headers, method=method)
    try:
        with network.urlopen(request, timeout=TIMEOUT) as response:
            content = response.read(limit + 1 if raw else 20_000_000)
            return (content, response.headers.get_content_type()) if raw else json.loads(content or b"null")
    except HTTPError as error:
        with error:
            if error.code in (401, 403):
                raise PhotoError("Immich did not accept this API key, or it lacks a permission. "
                                 "Create a new one in Immich (Account settings → API keys).") from error
            raise PhotoError(f"Immich answered with an error ({error.code}).") from error
    except (URLError, OSError, ValueError) as error:
        reason = getattr(error, "reason", error)
        raise PhotoError(f"Immich did not answer at {url}: {reason}. Check the address and that Immich is running.") from error


def version(url: str) -> str:
    """Immich's version at ``url`` (a public endpoint, no key needed)."""
    found = _request(url, "", "GET", "/server/version")
    if not isinstance(found, dict) or "major" not in found:
        raise PhotoError(f"{url} did not answer like Immich.")
    return f"{found['major']}.{found.get('minor', 0)}.{found.get('patch', 0)}"


def find_local() -> dict[str, str] | None:
    """``{"url", "version"}`` of an Immich on this computer at its usual address, or ``None``."""
    for url in LOCAL_ADDRESSES:
        try:
            return {"url": url, "version": version(url)}
        except PhotoError:
            continue
    return None


def detect_library(url: str) -> str:
    """Where a local Immich keeps ``/data`` on this computer, from its server container's mounts; "" if unknown."""
    if not network.is_local_address(url):
        return ""
    for engine in ("podman", "docker"):
        if not shutil.which(engine):
            continue
        try:
            names = subprocess.run([engine, "ps", "--format", "{{.Names}}"], capture_output=True, text=True,
                                   timeout=10).stdout.split()
            for name in (n for n in names if "immich" in n and "server" in n):
                mounts = json.loads(subprocess.run([engine, "inspect", name, "--format", "{{json .Mounts}}"],
                                                   capture_output=True, text=True, timeout=10).stdout or "[]")
                for mount in mounts or []:
                    if mount.get("Destination") == CONTAINER_DATA and Path(mount.get("Source", "")).is_dir():
                        return mount["Source"]
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
    return ""


def check(url: str, key: str) -> dict[str, Any]:
    """Test an Immich address and key: ``{"version", "smart_search", "faces", "user"}``; raises ``PhotoError``."""
    if network.origin(url.rstrip("/")) is None:
        raise PhotoError("Type Immich's address, such as http://127.0.0.1:2283.")
    found = version(url)
    if not key:
        raise PhotoError("Paste the API key you created in Immich.")
    me = _request(url, key, "GET", "/api-keys/me")
    granted = set(me.get("permissions") or []) if isinstance(me, dict) else set()
    missing = [name for name in REQUIRED_PERMISSIONS if "all" not in granted and name not in granted]
    if missing:
        raise PhotoError("This API key is missing the permission(s) " + ", ".join(missing)
                         + ". In Immich, edit the key (or make a new one) and tick them.")
    features = _request(url, "", "GET", "/server/features")
    if not (isinstance(features, dict) and features.get("smartSearch")):
        raise PhotoError("Smart Search is turned off in this Immich. Turn it on in Immich: Administration → "
                         "Settings → Machine Learning → Smart Search.")
    return {"version": found, "smart_search": True, "faces": bool(features.get("facialRecognition")),
            "key_name": me.get("name", "") if isinstance(me, dict) else ""}


def local_path(settings: dict[str, Any], original: str) -> str:
    """The photo's file on this computer, or "" when it is not here (an Immich elsewhere)."""
    photos = settings.get("photos") or {}
    folder = photos.get("library_folder") or ""
    candidates = []
    if folder and (original == CONTAINER_DATA or original.startswith(CONTAINER_DATA + "/")):
        candidates.append(Path(folder) / original[len(CONTAINER_DATA):].lstrip("/"))
    elif network.is_local_address(photos.get("url", "")):
        candidates.append(Path(original))  # an external library, mounted at the same path
    return next((str(path) for path in candidates if path.is_absolute() and path.is_file()), "")


def _people(url: str, key: str, query: str) -> tuple[list[str], str]:
    """People the user named in Immich whose name is in ``query``, and the words left over."""
    words = re.findall(r"[\w'-]+", query)
    found: dict[str, str] = {}
    for word in dict.fromkeys(w for w in words if len(w) >= 2 and w[0].isalpha()):
        for person in _request(url, key, "GET", f"/search/person?name={quote(word, safe='')}") or []:
            name = str(person.get("name") or "")
            if name and not person.get("isHidden") and name.lower() in query.lower():
                found[person["id"]] = name
    rest = query
    for name in sorted(set(found.values()), key=len, reverse=True):
        rest = re.sub(re.escape(name), " ", rest, flags=re.IGNORECASE)
    rest = re.sub(r"\b(photos?|pictures?|pics?|of|with|and|show|me|find|my)\b", " ", rest, flags=re.IGNORECASE)
    return list(found), " ".join(rest.split())


def _thumbnail(url: str, key: str, asset: str) -> str:
    try:
        content, kind = _request(url, key, "GET", f"/assets/{quote(asset, safe='')}/thumbnail?size=thumbnail", raw=True)
    except PhotoError:
        return ""
    if len(content) > THUMBNAIL_BYTES or not kind.startswith("image/"):
        return ""
    return f"data:{kind};base64," + base64.b64encode(content).decode()


def preview(settings: dict[str, Any], asset: str) -> bytes:
    """Immich's large preview of a photo (a JPEG whatever the original's format), for a presentation slide
    (tools/office_tools.py); ``PhotoError`` when it cannot be had."""
    photos = settings.get("photos") or DEFAULTS
    if not photos.get("enabled") or photos.get("source") != "immich" or not photos.get("url"):
        raise PhotoError("Immich is not set up for photo search")
    content, kind = _request(photos["url"], photos.get("api_key", ""), "GET",
                             f"/assets/{quote(asset, safe='')}/thumbnail?size=preview", raw=True, limit=PREVIEW_BYTES)
    if len(content) > PREVIEW_BYTES or not kind.startswith("image/"):
        raise PhotoError("Immich's preview of that photo could not be used")
    return content


def search(settings: dict[str, Any], query: str, limit: int = 8, thumbnails: bool = True) -> list[dict[str, Any]]:
    """Photos matching ``query``, best first: ``[{"kind": "photo", "id", "title", "taken", "place", "people",
    "immich_url", "location", "thumbnail"}]``; ``location`` is the file here when there is one. With
    ``source`` "folders" the query goes to Happy Bot's own index (photo_index.py) instead."""
    photos = settings.get("photos") or DEFAULTS
    if not photos.get("enabled"):
        raise PhotoError("Photo search is not set up. Set it up in the setup wizard's Photo search step.")
    query = " ".join(str(query).split())[:MAX_QUERY_CHARS]
    if not query:
        return []
    if photos.get("source") == "folders":
        return photo_index.search(query, limit)
    url, key = photos["url"], photos["api_key"]
    people, rest = _people(url, key, query)
    body: dict[str, Any] = {"size": max(1, min(limit, 50)), "withExif": True}
    if people:
        body["personIds"] = people
    if rest or not people:
        found = _request(url, key, "POST", "/search/smart", {**body, "query": rest or query})
    else:
        found = _request(url, key, "POST", "/search/metadata", {**body, "order": "desc"})
    items = ((found or {}).get("assets") or {}).get("items") or []
    hits = []
    for item in items[:limit]:
        exif = item.get("exifInfo") or {}
        place = ", ".join(part for part in (exif.get("city"), exif.get("country")) if part)
        hits.append({
            "kind": "photo", "id": item["id"], "title": item.get("originalFileName") or "",
            "taken": item.get("localDateTime") or exif.get("dateTimeOriginal") or item.get("fileCreatedAt") or "",
            "place": place, "people": [p.get("name") for p in item.get("people") or [] if p.get("name")],
            "video": item.get("type") == "VIDEO", "immich_url": f"{url}/photos/{item['id']}",
            "location": local_path(settings, item.get("originalPath") or ""),
            "thumbnail": _thumbnail(url, key, item["id"]) if thumbnails else "",
        })
    return hits
