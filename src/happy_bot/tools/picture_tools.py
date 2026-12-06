"""``make_picture``: the chat AI makes a picture, or edits one, and the answer shows it.

When picture making is set up (pictures.py: the image service chosen in the setup wizard), the model is
offered this tool. It writes the prompt from the user's request; ``edit`` names pictures to change
instead of starting afresh: a picture made earlier in the conversation (its ``id`` from an earlier
result) or a picture file on this computer (an attached picture's ``path``, which attachments.py puts in
the request). With ``detailed_prompts`` off (pictures.py), the model is told to use the user's own
words instead of writing a full description. ``lettering`` is the model's own reading of whether the user
asked for words in the picture; it alone decides whether pictures.py leaves its "no text" sentence off.
``pictures.generate`` checks family-safe, the spending limit and Local only, asks the
service, keeps the picture and records its cost. The result text the AI reads holds the picture's id and
cost, never the picture; the popup draws it as a card (``picture_card``, PicturesCard.qml) with Save,
Copy, Open and Set as wallpaper.

The tool is ``change`` (it makes a file and may spend money; both are within the user's settings, so it
is never asked about). It is built each turn from the current settings (``read_settings``), so it
appears and disappears with the setup; with an online service it is left out under Local only.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from .. import pictures
from .registry import RISK_CHANGE, Tool, ToolFailure, object_schema

TOOL_NAME = "make_picture"
MAX_EDIT_INPUTS = 4


def make(read_settings: Callable[[], dict[str, Any]], arguments: dict[str, Any]) -> str:
    prompt = str(arguments.get("prompt") or "").strip()
    if not prompt:
        raise ToolFailure("Describe the picture to make.")
    size = str(arguments.get("size") or "square")
    if size not in pictures.SIZES:
        raise ToolFailure(f"size must be one of {', '.join(pictures.SIZES)}")
    edit = arguments.get("edit") or []
    if not isinstance(edit, list) or len(edit) > MAX_EDIT_INPUTS or not all(isinstance(item, str) for item in edit):
        raise ToolFailure(f"edit must list at most {MAX_EDIT_INPUTS} picture ids or picture file paths")
    try:
        made = pictures.generate(read_settings(), prompt, size, edit, lettering=arguments.get("lettering") is True)
    except pictures.PictureError as error:
        raise ToolFailure(str(error)) from error
    return json.dumps({"pictures": [{"id": item["id"], "cost": item.get("cost", 0)} for item in made],
                       "note": "The user sees the picture under your answer. To change it, call make_picture "
                               "again with its id in edit."}, ensure_ascii=False)


def picture_card(text: str) -> dict[str, Any] | None:
    """The card for a ``make_picture`` result, from the pictures it kept; None when there are none."""
    try:
        ids = [item["id"] for item in json.loads(text)["pictures"]]
    except (ValueError, KeyError, TypeError):
        return None
    shown = []
    for picture_id in ids:
        try:
            record = pictures.picture(picture_id)
        except pictures.PictureError:
            continue
        shown.append({key: record.get(key) for key in ("id", "file", "prompt", "cost", "service", "model")})
    return {"kind": "pictures", "pictures": shown} if shown else None


def picture_tools(read_settings: Callable[[], dict[str, Any]] | None) -> list[Tool]:
    """The tool, when picture making is set up and allowed now; otherwise none."""
    settings = (read_settings() or {}) if read_settings else {}
    drawing = settings.get("pictures") or {}
    if not drawing.get("enabled"):
        return []
    if (settings.get("agent") or {}).get("local_only") and pictures.online(settings):
        return []
    rules = (" Family-safe pictures are on: do not make sexual, nude, gory or graphically violent pictures; "
             "say so instead." if drawing.get("family_safe", True) else "")
    cost = " Each picture from this service costs money, so make one at a time unless asked for more." \
        if pictures.online(settings) else ""
    guidance = ("Write a clear, detailed prompt in English: subject, setting, style, colours, lighting, composition. "
                if drawing.get("detailed_prompts", True) else "Use the user's own description as the prompt. ")
    return [Tool(
        TOOL_NAME,
        "Make a picture from a description, or change existing pictures (edit). " + guidance + "The user sees the "
        "picture under your answer; describe it briefly rather than repeating the prompt." + rules + cost,
        object_schema({
            "prompt": {"type": "string", "description": "What to draw, or for edit what to change"},
            "size": {"type": "string", "enum": list(pictures.SIZES),
                     "description": "square (default), wide (landscape) or tall (portrait)"},
            "edit": {"type": "array", "items": {"type": "string"},
                     "description": "Pictures to change instead of starting afresh: an id from an earlier "
                                    "make_picture result, or the path of a picture file the user attached"},
            "lettering": {"type": "boolean",
                          "description": "True when the user asks for words in the picture (a caption, a sign, a "
                                         "title, a logo with a name); put the exact words in the prompt in quotes. "
                                         "Otherwise omit it, and stray text is kept out."},
        }, ["prompt"]),
        RISK_CHANGE, lambda arguments: make(read_settings, arguments),
        summarize=lambda arguments: (f"Change a picture: {arguments.get('prompt', '?')}" if arguments.get("edit")
                                     else f"Make a picture: {arguments.get('prompt', '?')}"),
        card=picture_card,
    )]
