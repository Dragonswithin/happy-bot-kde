"""Picture sessions: what the start screen's "Make a picture" made, kept so it can be opened again from Conversations.

One visit to Make a picture (MakePicture.qml) is one session: the pictures made and changed there, each with
the words the user typed (``asked``) and the description the picture model was given (``prompt``). A session
is one private file, ``<pictures folder>/sessions/<id>.json`` (pictures.py ``store_dir``; 0600), holding
``{"id", "kind": "pictures", "title", "created", "updated", "pinned", "pictures": [...]}``; the title is
the first thing asked for. Sessions are listed beside chats in the Conversations list (``summaries``, merged
by conversation_routes.py), pinned and deleted from there, and expire with chats: unused for ``history_days``
unless pinned (``prune``). Deleting a session deletes its pictures (copies saved to the Pictures folder
stay). ``kept_pictures`` is every picture id a session or a saved chat still shows, so pictures.py never
prunes a picture something still shows. Ids use the conversations' alphabet, so one can never name another
path. Calls are serialised by ``_lock``.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from . import pictures
from .conversation_archive import archive_dir, valid_id
from .runtime_paths import write_private_file

TITLE_CHARS = 80
_lock = threading.RLock()


def folder() -> Path:
    return pictures.store_dir() / "sessions"


def _path(session_id: str) -> Path | None:
    return folder() / f"{session_id}.json" if valid_id(session_id) else None


def load(session_id: str) -> dict[str, Any] | None:
    path = _path(session_id)
    try:
        record = json.loads(path.read_text(encoding="utf-8")) if path else None
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and record.get("id") == session_id else None


def _save(record: dict[str, Any]) -> None:
    path = _path(record["id"])
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private_file(path, json.dumps(record, ensure_ascii=False))


def add(session_id: str, asked: str, made: list[dict[str, Any]]) -> dict[str, Any]:
    """Add pictures to a session, starting one when ``session_id`` is "" or gone; returns the session."""
    with _lock:
        record = load(session_id) if session_id else None
        now = time.time()
        if record is None:
            record = {"id": secrets.token_urlsafe(12), "kind": "pictures", "title": " ".join(asked.split())[:TITLE_CHARS],
                      "created": now, "updated": now, "pinned": False, "pictures": []}
        record["pictures"] += [{"id": item["id"], "asked": asked, "prompt": item.get("prompt", ""),
                                "size": item.get("size"), "edited": item.get("edited", False),
                                "cost": item.get("cost", 0), "created": item.get("created", int(now))} for item in made]
        record["updated"] = now
        _save(record)
        return record


def shown(session_id: str) -> dict[str, Any] | None:
    """A session with each picture's kept ``file`` ("" when it is gone), for the page."""
    record = load(session_id)
    if record is None:
        return None
    items = []
    for item in record.get("pictures", []):
        try:
            file = pictures.picture(item["id"])["file"]
        except pictures.PictureError:
            file = ""
        items.append({**item, "file": file})
    return {**record, "pictures": items}


def remove_picture(session_id: str, picture_id: str) -> None:
    """Delete one picture, and take it out of its session."""
    with _lock:
        pictures.delete(picture_id)
        record = load(session_id) if session_id else None
        if record is not None:
            record["pictures"] = [item for item in record["pictures"] if item["id"] != picture_id]
            record["updated"] = time.time()
            _save(record)


def summaries() -> list[dict[str, Any]]:
    """Each session as a Conversations list entry, ``kind`` "pictures"."""
    found = []
    try:
        paths = list(folder().glob("*.json"))
    except OSError:
        return []
    for path in paths:
        record = load(path.stem)
        if record:
            found.append({"id": record["id"], "kind": "pictures", "title": record.get("title") or "Pictures",
                          "created": float(record.get("created") or 0), "updated": float(record.get("updated") or 0),
                          "pinned": record.get("pinned") is True, "requests": len(record.get("pictures", []))})
    return found


def delete(session_id: str) -> bool:
    """Delete a session and its pictures; False when there is no such session."""
    with _lock:
        record = load(session_id)
        if record is None:
            return False
        for item in record.get("pictures", []):
            pictures.delete(item["id"])
        _path(session_id).unlink(missing_ok=True)
        return True


def set_pinned(session_id: str, pinned: bool) -> bool:
    with _lock:
        record = load(session_id)
        if record is None:
            return False
        record["pinned"] = bool(pinned)
        _save(record)
        return True


def delete_all() -> int:
    return sum(delete(item["id"]) for item in summaries())


def prune(days: int, now: float | None = None) -> int:
    """Delete sessions unused for longer than ``days`` (all of them when 0), except pinned ones."""
    cutoff = (now or time.time()) - days * 86400
    return sum(delete(item["id"]) for item in summaries()
               if days == 0 or (item["updated"] < cutoff and not item["pinned"]))


def kept_pictures() -> set[str]:
    """Picture ids a session or a saved chat (its picture cards) still shows."""
    kept = {item["id"] for summary in summaries() for item in (load(summary["id"]) or {}).get("pictures", [])}
    try:
        chats = list(archive_dir().glob("*.json"))
    except OSError:
        chats = []
    for path in chats:
        try:
            events = json.loads(path.read_text(encoding="utf-8")).get("events") or []
        except (OSError, ValueError, AttributeError):
            continue
        for event in events:
            card = event.get("card") if isinstance(event, dict) else None
            if isinstance(card, dict) and card.get("kind") == "pictures":
                kept.update(str(item.get("id")) for item in card.get("pictures") or [] if isinstance(item, dict))
    return kept
