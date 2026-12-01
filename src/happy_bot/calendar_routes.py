"""The daemon's routes for the start screen's date and time page (CalendarView.qml), merged into its ``ROUTES``.

Asked for by the maintainer on 2026-11-30, to need the panel's clock less: the page shows the date and time,
a month to pick a day from, the day's events and the user's world clocks.

- ``GET /calendar/events?start=YYYY-MM-DD&days=N`` (``days`` 1 to ``pim_tools.MAX_DAYS``, default 1): the events
  of the user's chosen calendars from that day on, in time order, through the same code as the AI's
  ``agenda`` tool (tools/pim_tools.py ``events_between``). Each event is ``{"title", "start", "end",
  "all_day", "location", "id"}``: ``start`` and ``end`` are ISO dates for an all-day event and ISO times with
  their offset otherwise; ``id`` is its path on the server (what ``agenda`` calls its id). Without a calendar
  account it answers ``{"set_up": false, "events": []}`` rather than an error, so the page can offer setup;
  a server that cannot be read is a 502 with the reason.
- ``GET /calendar/clocks``: the world clocks the user added (``ui.clock_zones``), each ``{"zone", "label",
  "time", "day", "offset"}``: the time there as ``HH:MM``, the weekday, and its offset from this computer's
  time in hours ("+9", "-5.5").
- ``POST /calendar/clocks`` ``{"place": "tokyo"}`` adds the city's time zone (quick_answers.py ``zone_for``, the
  lookup "time in tokyo" uses), up to ``ui_settings.MAX_CLOCK_ZONES``; ``{"remove": zone}`` removes one. Both
  answer like the ``GET``. The list is saved with the other look-and-feel settings (``server.update_ui``).

Errors are ``{"ok": false, "error", "code"}``; nothing here sends anything anywhere but the user's own
calendar server.
"""

from __future__ import annotations

import datetime
import zoneinfo
from typing import TYPE_CHECKING, Any, Callable

from . import quick_answers, ui_settings
from .dav_client import DavError
from .settings import SettingsError
from .tools import pim_tools

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]


def _error(status: int, message: str, code: str = "invalid") -> Reply:
    return status, {"ok": False, "error": message, "code": code}


def _first(query: dict[str, list[str]], name: str, default: str = "") -> str:
    return (query.get(name) or [default])[0]


def _iso(moment: datetime.date | datetime.datetime) -> str:
    return moment.astimezone().isoformat(timespec="minutes") if isinstance(moment, datetime.datetime) else moment.isoformat()


def events(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        day = datetime.date.fromisoformat(_first(query, "start", datetime.date.today().isoformat()))
        days = int(_first(query, "days", "1"))
    except ValueError:
        return _error(400, "start must be a date (YYYY-MM-DD) and days a whole number")
    if not 1 <= days <= pim_tools.MAX_DAYS:
        return _error(400, f"days must be from 1 to {pim_tools.MAX_DAYS}")
    if not (server.settings.get("pim") or {}).get("dav"):
        return 200, {"ok": True, "set_up": False, "events": []}
    start = datetime.datetime.combine(day, datetime.time()).astimezone()
    try:
        found = pim_tools.events_between(lambda: server.settings, start, start + datetime.timedelta(days=days))
    except (DavError, OSError) as error:
        return _error(502, f"Your calendar could not be read: {error}", "unreachable")
    return 200, {"ok": True, "set_up": True, "events": [
        {"title": event["summary"] or "(no title)", "start": _iso(event["start"]), "end": _iso(event["end"]),
         "all_day": bool(event["all_day"]), "location": event["location"] or "",
         "id": pim_tools.event_id(event)} for event in found]}


def _clocks(server: "AssistantServer") -> dict[str, Any]:
    here = datetime.datetime.now().astimezone()
    shown = []
    for zone in (server.settings.get("ui") or {}).get("clock_zones", []):
        there = here.astimezone(zoneinfo.ZoneInfo(zone))
        hours = ((there.utcoffset() or datetime.timedelta()) - (here.utcoffset() or datetime.timedelta())).total_seconds() / 3600
        shown.append({"zone": zone, "label": zone.split("/")[-1].replace("_", " "), "time": there.strftime("%H:%M"),
                      "day": there.strftime("%A"), "offset": f"{hours:+g}"})
    return {"ok": True, "clocks": shown, "limit": ui_settings.MAX_CLOCK_ZONES}


def clocks(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, _clocks(server)


def change_clocks(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    zones = list((server.settings.get("ui") or {}).get("clock_zones", []))
    if body.get("remove"):
        zones = [zone for zone in zones if zone != body["remove"]]
    else:
        place = str(body.get("place") or "").strip()
        zone = quick_answers.zone_for(place) if place else ""
        if not zone:
            return _error(400, f"No time zone is named after “{place}”. Try a large city in it, such as Tokyo or New York.")
        if zone in zones:
            return 200, _clocks(server)
        if len(zones) >= ui_settings.MAX_CLOCK_ZONES:
            return _error(400, f"Up to {ui_settings.MAX_CLOCK_ZONES} world clocks; remove one first.")
        zones.append(zone)
    try:
        server.update_ui({"clock_zones": zones})
    except (SettingsError, ValueError) as error:  # ui_settings.UiSettingsError is a ValueError
        return _error(400, str(error))
    return 200, _clocks(server)


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("GET", "/calendar/events"): events,
    ("GET", "/calendar/clocks"): clocks,
    ("POST", "/calendar/clocks"): change_clocks,
}
