"""Which picture generator and models "Set it up for me" offers: a reviewed list, refreshed as data.

The list is ``picture_models.json`` beside this file, reviewed by the project and published from its
repository (``FEED``); Happy Bot refreshes it at most once a day (``catalog(refresh=True)``) and keeps
the last good published copy in the runtime folder, like the chat starters (starter_catalog.py). A copy
older than the bundled one (its ``revision``) is never used, and a failed refresh keeps only its time, so
the bundled list of a newer Happy Bot is always the one in use until a newer one is published. No hardware, settings or account leave the
computer: the request is a plain fetch of a public file. ``scripts/check_picture_catalog.py`` (run
weekly on GitHub) flags new upstream generator builds and changed model files for the next review.

The document (``schema`` 1, checked by ``checked``):

- ``server``: the pinned stable-diffusion.cpp ``release`` and its Linux ``builds``, ``vulkan`` (graphics
  cards) and ``cpu`` (computers without Vulkan), each ``{"file", "bytes", "sha256"}``; picture_setup.py
  downloads ``https://github.com/leejet/stable-diffusion.cpp/releases/download/<release>/<file>`` and
  checks it, and updates an installed generator to a newer pin (``picture_setup.update_loop``).
- ``models``: each one quantization of a model, with ``id``, ``title``, ``maker``, ``about``, ``licence``
  (``name``, ``free``: any use including commercial, ``terms`` in plain words, ``url``), ``edits`` (it can
  change a picture), ``sizes`` (the computer sizes it is offered for, ``SIZES``) and ``recommended`` (the
  sizes it is the suggestion for; only a free-licence model may be), ``memory_gib`` (graphics or, for
  ``cpu``, main memory it needs), ``picture`` (its side in pixels), its sampling ``steps`` and ``cfg``,
  whether parts stay in main memory (``offload``) and the picture is decoded in tiles (``vae_tiling``),
  ``no_text_hint`` (default true; false for a model that paints prompt words as lettering, so the
  "no text" sentence, pictures.py ``NO_TEXT``, must not be added for it), and ``files``: ``{"role",
  "repo", "path", "bytes", "sha256"}`` from Hugging Face, ``role`` being the
  ``sd-server`` option the file is given with (``ROLES``).

``size_of`` names this computer's size from its graphics memory (``SIZES``: ``cpu`` below 4 GiB or
without Vulkan, ``small`` from 4, ``middle`` from 8, ``large`` from 20), and ``offered`` lists the models
for it: those for its size and the smaller sizes, the size's suggestion first, then free licences, then
the rest, each marked whether it fits. Everything here is pure data and validation, except the fetch.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .runtime_paths import ensure_runtime_root, write_private_file

BUNDLED = Path(__file__).with_name("picture_models.json")
FEED = "https://raw.githubusercontent.com/Dragonswithin/happy-bot-kde/main/src/happy_bot/picture_models.json"
DAY = 24 * 3600
MAX_BYTES = 256 * 1024
SIZES = ("cpu", "small", "middle", "large")
SIZE_FROM_GIB = {"small": 4, "middle": 8, "large": 20}
ROLES = ("diffusion-model", "model", "llm", "vae", "clip_l", "t5xxl", "clip_g", "llm_vision")
_ID = re.compile(r"^[a-z0-9][a-z0-9.-]{0,63}$")
_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,255}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_ASSET = re.compile(r"^sd-[A-Za-z0-9._-]{1,200}\.zip$")
_RELEASE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_lock = threading.Lock()


class _DirectOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _text(value: Any, limit: int = 400) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit


def _build(value: Any) -> dict[str, Any]:
    if not (isinstance(value, dict) and _ASSET.match(str(value.get("file", ""))) and type(value.get("bytes")) is int
            and 0 < value["bytes"] < 2 * 1024**3 and _SHA.match(str(value.get("sha256", "")))):
        raise ValueError("Invalid generator build")
    return {key: value[key] for key in ("file", "bytes", "sha256")}


def _file(value: Any) -> dict[str, Any]:
    if not (isinstance(value, dict) and value.get("role") in ROLES and _REPO.match(str(value.get("repo", "")))
            and _PATH.match(str(value.get("path", ""))) and ".." not in str(value.get("path")).split("/")
            and type(value.get("bytes")) is int and 0 < value["bytes"] < 64 * 1024**3
            and _SHA.match(str(value.get("sha256", "")))):
        raise ValueError("Invalid model file")
    return {key: value[key] for key in ("role", "repo", "path", "bytes", "sha256")}


def _model(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or not _ID.match(str(value.get("id", ""))):
        raise ValueError("Invalid model id")
    if not all(_text(value.get(key)) for key in ("title", "maker", "about")):
        raise ValueError("Invalid model description")
    licence = value.get("licence")
    if not (isinstance(licence, dict) and _text(licence.get("name"), 80) and type(licence.get("free")) is bool
            and _text(licence.get("terms")) and str(licence.get("url", "")).startswith("https://")):
        raise ValueError("Invalid model licence")
    sizes, recommended = value.get("sizes"), value.get("recommended")
    if not (isinstance(sizes, list) and sizes and set(sizes) <= set(SIZES) and isinstance(recommended, list)
            and set(recommended) <= set(sizes)):
        raise ValueError("Invalid model sizes")
    if recommended and not licence["free"]:
        raise ValueError("Only a free-licence model may be recommended")
    if not (type(value.get("edits")) is bool and type(value.get("offload")) is bool and type(value.get("vae_tiling")) is bool
            and type(value.get("steps")) is int and 1 <= value["steps"] <= 100
            and type(value.get("cfg")) in (int, float) and 0 <= value["cfg"] <= 30
            and type(value.get("picture")) is int and 256 <= value["picture"] <= 2048
            and type(value.get("memory_gib")) in (int, float) and 0 < value["memory_gib"] <= 256):
        raise ValueError("Invalid model settings")
    files = value.get("files")
    if not isinstance(files, list) or not 1 <= len(files) <= 8:
        raise ValueError("Invalid model files")
    checked_files = [_file(item) for item in files]
    if len({item["role"] for item in checked_files}) != len(checked_files):
        raise ValueError("A model file role is repeated")
    no_text_hint = value.get("no_text_hint", True)
    if type(no_text_hint) is not bool:
        raise ValueError("Invalid model settings")
    return {**{key: value[key] for key in ("id", "title", "maker", "about", "edits", "offload", "vae_tiling", "steps",
                                           "picture", "memory_gib")}, "no_text_hint": no_text_hint,
            "cfg": float(value["cfg"]), "licence": {key: licence[key] for key in ("name", "free", "terms", "url")},
            "sizes": list(sizes), "recommended": list(recommended), "files": checked_files}


def checked(document: Any) -> dict[str, Any]:
    """The document, validated and reduced to known fields; raises ``ValueError``."""
    if not isinstance(document, dict) or document.get("schema") != 1:
        raise ValueError("Unsupported picture model list")
    revision = document.get("revision")
    if type(revision) is not int or revision < 1:
        raise ValueError("Invalid revision")
    server = document.get("server")
    if not (isinstance(server, dict) and _RELEASE.match(str(server.get("release", ""))) and isinstance(server.get("builds"), dict)
            and set(server["builds"]) == {"vulkan", "cpu"}):
        raise ValueError("Invalid generator")
    models = document.get("models")
    if not isinstance(models, list) or not 1 <= len(models) <= 64:
        raise ValueError("Invalid model list")
    checked_models = [_model(item) for item in models]
    if len({item["id"] for item in checked_models}) != len(checked_models):
        raise ValueError("A model id is repeated")
    for size in SIZES:
        if sum(size in item["recommended"] for item in checked_models) != 1:
            raise ValueError(f"Exactly one model must be recommended for {size} computers")
    return {"schema": 1, "revision": revision, "reviewed_on": str(document.get("reviewed_on", "")),
            "server": {"release": server["release"], "builds": {kind: _build(build) for kind, build in server["builds"].items()}},
            "models": checked_models}


def _fetch(url: str) -> Any:
    with build_opener(_DirectOnly()).open(Request(url, headers={"Accept": "application/json"}), timeout=8) as reply:
        body = reply.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("The picture model list is too large")
    return json.loads(body)


def catalog(root: Path | None = None, *, refresh: bool = False) -> dict[str, Any]:
    """The newest good list: the refreshed copy when it is not older than the bundled one, else the bundled."""
    bundled = checked(json.loads(BUNDLED.read_bytes()))
    path = ensure_runtime_root(root) / "picture-catalog.json"

    def saved() -> dict[str, Any]:
        state: dict[str, Any] = {}
        try:
            state = json.loads(path.read_bytes())
            if state.get("source") != "project":
                raise ValueError("no published list saved")  # only a failed refresh's time
            document = checked(state)
            if document["revision"] < bundled["revision"]:
                raise ValueError("older than the bundled list")
            return {**document, "checked_at": int(state.get("checked_at", 0)), "source": "project"}
        except (OSError, ValueError, TypeError, AttributeError):
            checked_at = state.get("checked_at", 0) if isinstance(state, dict) else 0
            return {**bundled, "checked_at": int(checked_at) if isinstance(checked_at, int) else 0, "source": "bundled"}

    state = saved()
    if not refresh or time.time() - state["checked_at"] < DAY:
        return state
    with _lock:
        state = saved()
        if time.time() - state["checked_at"] < DAY:
            return state
        try:
            document = checked(_fetch(FEED))
            if document["revision"] >= state["revision"]:
                state = {**document, "source": "project"}
        except (OSError, ValueError) as error:  # offline, not published yet, or broken: keep what we have
            state["update_failed"] = str(error)[:200]
            if isinstance(error, HTTPError):
                error.close()
        state["checked_at"] = int(time.time())
        # Only a published list is kept; after a failed refresh only the time is, so a newer Happy Bot's
        # bundled list is never hidden by an old copy of an earlier one.
        kept = state if state.get("source") == "project" else {"source": "bundled", "checked_at": state["checked_at"],
                                                                 "update_failed": state.get("update_failed", "")}
        write_private_file(path, json.dumps(kept))
        return state


def size_of(gpu_bytes: int, vulkan: bool) -> str:
    """This computer's size for pictures, from its graphics memory."""
    gib = gpu_bytes / 1024**3 if vulkan else 0
    return next((size for size in ("large", "middle", "small") if gib >= SIZE_FROM_GIB[size]), "cpu")


def offered(document: dict[str, Any], size: str) -> list[dict[str, Any]]:
    """The models for a computer of ``size`` (and smaller sizes): its suggestion first, then free licences."""
    reach = SIZES[:SIZES.index(size) + 1] if size != "cpu" else ("cpu",)
    found = [item for item in document["models"] if set(item["sizes"]) & set(reach)]
    return sorted(found, key=lambda item: (size not in item["recommended"], not item["licence"]["free"],
                                           -max(SIZES.index(s) for s in item["sizes"] if s in reach)))


def model(document: dict[str, Any], model_id: str) -> dict[str, Any] | None:
    return next((item for item in document["models"] if item["id"] == model_id), None)
