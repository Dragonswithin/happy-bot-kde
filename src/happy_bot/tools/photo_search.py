"""``search_photos``: the chat AI finds the user's photos, and the answer shows them.

When photo search is set up (photo_library.py), the model is offered this tool. With the user's Immich
(connected or set up by Happy Bot) each call asks Immich for photos matching the description, people's
names included ("Rex at the beach", "photos of Sarah"); with Happy Bot's own photo search (``source``
"folders", photo_index.py) it finds photos by date, place, camera and folder, and the tool's description
says so, so the model does not promise what the index cannot see. The result text, which the AI reads, lists each photo's
file name, date, place, people and its ``id``; never the picture itself. The popup draws the same photos
as a card of thumbnails (``photo_card``): the thumbnails stay in the daemon (``_recent``, the latest
results by id) and go only to the user's screen, with the actions to open them in Immich or as files.

``remembered(photo_id)`` gives a recent hit back (its ``location`` file and Immich id), so a photo found here
can be put on a presentation slide by its ``id`` (tools/office_tools.py).

Privacy: the user chose that photo details reach only AIs that are theirs, so ask_stream.py removes this
tool for any model that is not on this computer or the user's own server (``TOOL_NAME``), including a
model a request is handed to part-way. The tool is ``read``; the catalog builds it each turn from the
current settings (``read_settings``), so it appears and disappears with the setup.
"""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from typing import Any, Callable

from .. import photo_library
from .registry import MAX_RESULT_CHARS, RISK_READ, Tool, ToolFailure, object_schema

TOOL_NAME = "search_photos"
DEFAULT_LIMIT = 6
MAX_LIMIT = 12
_RECENT_SIZE = 64
_recent: "OrderedDict[str, dict[str, Any]]" = OrderedDict()  # the latest hits with thumbnails, by id
_recent_lock = threading.Lock()


def _remember(hits: list[dict[str, Any]]) -> None:
    with _recent_lock:
        for hit in hits:
            _recent[hit["id"]] = hit
            _recent.move_to_end(hit["id"])
        while len(_recent) > _RECENT_SIZE:
            _recent.popitem(last=False)


def search(read_settings: Callable[[], dict[str, Any]], arguments: dict[str, Any]) -> str:
    query = str(arguments.get("query") or "").strip()
    if not query:
        raise ToolFailure("Say what the photos show, or whose they are.")
    try:
        limit = max(1, min(MAX_LIMIT, int(arguments.get("limit") or DEFAULT_LIMIT)))
    except (TypeError, ValueError) as error:
        raise ToolFailure("limit must be a whole number") from error
    try:
        hits = photo_library.search(read_settings(), query, limit)
    except photo_library.PhotoError as error:
        raise ToolFailure(str(error)) from error
    if not hits:
        if (read_settings().get("photos") or {}).get("source") == "folders":
            return ("No photo in the user's picture folders matches that. This photo search knows dates, places, "
                    "cameras and folder or file names only, not what the pictures show.")
        return "No photo in the user's Immich matches that. Try other words, or a person's name as they named them in Immich."
    _remember(hits)
    listed = [{"id": hit["id"], "file": hit["title"], "taken": hit["taken"][:10], "place": hit["place"],
               "people": hit["people"], "video": hit["video"]} for hit in hits]
    while listed:
        text = json.dumps({"photos": listed, "note": "The user sees these photos as thumbnails under your answer."},
                          ensure_ascii=False)
        if len(text) <= MAX_RESULT_CHARS - 200:
            return text
        listed.pop()
    return "The photos found are too many to list. Ask for fewer."


def remembered(photo_id: str) -> dict[str, Any] | None:
    """A photo the latest searches found, by its ``id``; None when it is not among them."""
    with _recent_lock:
        hit = _recent.get(str(photo_id))
        return dict(hit) if hit else None


def photo_card(text: str) -> dict[str, Any] | None:
    """The card of thumbnails for a ``search_photos`` result, from the hits it remembered; None if none."""
    try:
        ids = [item["id"] for item in json.loads(text)["photos"]]
    except (ValueError, KeyError, TypeError):
        return None
    with _recent_lock:
        photos = [_recent[photo] for photo in ids if photo in _recent]
    if not photos:
        return None
    return {"kind": "photos", "photos": [{key: hit[key] for key in ("id", "title", "taken", "place", "thumbnail",
                                                                     "immich_url", "location", "video")}
                                         for hit in photos]}


def photo_search_tools(read_settings: Callable[[], dict[str, Any]] | None) -> list[Tool]:
    """The tool, when photo search is set up; otherwise none."""
    photos = ((read_settings() or {}).get("photos") or {}) if read_settings else {}
    if not photos.get("enabled"):
        return []
    if photos.get("source") == "folders":
        description = ("Search the user's own photos and videos (their picture folders) by when and where they were "
                       "taken, the camera, and folder or file names: such as 'Paris July 2023', 'videos last summer', "
                       "'iPhone 2021' or 'wedding'. It cannot see what is in a picture or who. Returns each photo's file "
                       "name, date and place; the user sees the photos themselves under your answer.")
        query = "Dates, places, camera or folder words"
    else:
        description = ("Search the user's own photos and videos (their Immich library) by what is in them and who: a "
                       "description such as 'dog on the beach' or 'birthday cake', a person's name as the user named "
                       "them in Immich, or both. Returns each photo's file name, date, place and people; the user sees "
                       "the photos themselves under your answer, so describe what you found rather than listing file "
                       "names.")
        query = "What the photos show, people's names included"
    return [Tool(
        TOOL_NAME,
        description,
        object_schema({"query": {"type": "string", "description": query},
                       "limit": {"type": "integer", "description": f"Most photos to return (default {DEFAULT_LIMIT}, "
                                 f"at most {MAX_LIMIT})"}}, ["query"]),
        RISK_READ, lambda arguments: search(read_settings, arguments),
        summarize=lambda arguments: f"Search your photos for “{arguments.get('query', '?')}”",
        card=photo_card,
    )]
