"""The daemon's routine route for the Routines page (SetupRoutines.qml): the ready-made morning briefing.

- ``GET /routines/briefing?place=Seattle``: ``{"name", "routine"}``, a name not yet used ("Morning
  briefing", or with a number) and the briefing routine for that town's weather (routines.py
  ``MORNING_BRIEFING``: an editable request and a schedule),
  for the page to add through its usual settings save. Nothing is saved here, so the briefing's wording
  lives in one place and the page saves it like any routine the user adds.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from . import routines

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]


def briefing(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    place = (query.get("place") or [""])[0]
    name, entry = routines.morning_briefing(server.settings.get("routines") or {}, place)
    return 200, {"ok": True, "name": name, "routine": entry}


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("GET", "/routines/briefing"): briefing,
}
