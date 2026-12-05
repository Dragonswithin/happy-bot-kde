"""Reading and writing iCalendar (events) and vCard (contacts), the formats CalDAV and CardDAV carry.

Only what Happy Bot's calendar and contact tools need, with the standard library:

- ``properties(text)``: the content lines of an iCalendar or vCard text, unfolded (RFC 5545 §3.1: a line
  that starts with a space or tab continues the one before), as ``(name, params, value)``;
- ``events(text)``: each ``VEVENT`` as ``{"uid", "summary", "location", "description", "start", "end",
  "all_day"}``; times become aware ``datetime`` objects (UTC ``Z``, a ``TZID`` the system's zone database
  knows, or floating times read as local), dates stay ``date`` for all-day events, and a missing end is
  the start plus ``DURATION`` or one day/no time. Recurring events arrive already expanded by the server
  (dav_client.py asks for ``expand``), so recurrence rules are not interpreted here;
- ``event_text(...)``: a new event as an iCalendar object, times in UTC, text escaped;
- ``contacts(text)``: each ``VCARD`` as ``{"name", "emails", "phones", "addresses", "birthday",
  "organisation"}``.

Malformed lines are skipped rather than failing the whole object.
"""

from __future__ import annotations

import datetime
import re
import uuid
import zoneinfo
from typing import Any

_LINE = re.compile(r"^([A-Za-z0-9-]+)((?:;[^:]*)?):(.*)$")
_DURATION = re.compile(r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def properties(text: str) -> list[tuple[str, dict[str, str], str]]:
    unfolded: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and unfolded:
            unfolded[-1] += line[1:]
        elif line:
            unfolded.append(line)
    found = []
    for line in unfolded:
        match = _LINE.match(line)
        if not match:
            continue
        params = {}
        for part in filter(None, match.group(2).split(";")):
            key, _, value = part.partition("=")
            params[key.upper()] = value.strip('"')
        found.append((match.group(1).upper(), params, match.group(3)))
    return found


def unescape(value: str) -> str:
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), value)


def escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _when(value: str, params: dict[str, str]) -> datetime.date | datetime.datetime | None:
    try:
        if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
            return datetime.datetime.strptime(value[:8], "%Y%m%d").date()
        moment = datetime.datetime.strptime(value.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
    except ValueError:
        return None
    if value.endswith("Z"):
        return moment.replace(tzinfo=datetime.timezone.utc)
    try:
        return moment.replace(tzinfo=zoneinfo.ZoneInfo(params["TZID"])) if params.get("TZID") else moment.astimezone()
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return moment.astimezone()


def _duration(value: str) -> datetime.timedelta | None:
    match = _DURATION.match(value.strip())
    if not match:
        return None
    weeks, days, hours, minutes, seconds = (int(part or 0) for part in match.groups()[1:])
    span = datetime.timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)
    return -span if match.group(1) == "-" else span


def events(text: str) -> list[dict[str, Any]]:
    found, current, depth = [], None, 0
    for name, params, value in properties(text):
        if name == "BEGIN":
            depth += 1
            if value.upper() == "VEVENT":
                current = {"_depth": depth, "summary": "", "location": "", "description": "", "uid": ""}
            continue
        if name == "END":
            if current is not None and value.upper() == "VEVENT" and depth == current["_depth"]:
                start = current.get("start")
                if start is not None:
                    end = current.get("end")
                    if end is None and current.get("duration"):
                        end = start + current["duration"]
                    if end is None:
                        end = start + datetime.timedelta(days=1) if not isinstance(start, datetime.datetime) else start
                    found.append({"uid": current["uid"], "summary": current["summary"], "location": current["location"],
                                  "description": current["description"], "start": start, "end": end,
                                  "all_day": not isinstance(start, datetime.datetime)})
                current = None
            depth -= 1
            continue
        if current is None or depth != current["_depth"]:
            continue  # inside an alarm (VALARM) or outside an event
        if name in ("SUMMARY", "LOCATION", "DESCRIPTION", "UID"):
            current[name.lower()] = unescape(value)
        elif name in ("DTSTART", "DTEND"):
            current["start" if name == "DTSTART" else "end"] = _when(value, params)
        elif name == "DURATION":
            current["duration"] = _duration(value)
    return found


def _stamp(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def event_text(summary: str, start: datetime.date | datetime.datetime, end: datetime.date | datetime.datetime,
               location: str = "", description: str = "", uid: str = "") -> tuple[str, str]:
    """``(uid, iCalendar text)`` for one event. All-day end dates are exclusive. Times are written in UTC."""
    uid = uid or f"{uuid.uuid4()}@happy-bot"
    timed = isinstance(start, datetime.datetime)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Happy Bot//EN", "BEGIN:VEVENT", f"UID:{uid}",
             f"DTSTAMP:{_stamp(datetime.datetime.now(datetime.timezone.utc))}",
             f"DTSTART:{_stamp(start)}" if timed else f"DTSTART;VALUE=DATE:{start:%Y%m%d}",
             f"DTEND:{_stamp(end)}" if timed else f"DTEND;VALUE=DATE:{end:%Y%m%d}",
             f"SUMMARY:{escape(summary)}"]
    if location:
        lines.append(f"LOCATION:{escape(location)}")
    if description:
        lines.append(f"DESCRIPTION:{escape(description)}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return uid, "\r\n".join(lines) + "\r\n"


def contacts(text: str) -> list[dict[str, Any]]:
    found, current = [], None
    for name, params, value in properties(text):
        if name == "BEGIN" and value.upper() == "VCARD":
            current = {"name": "", "emails": [], "phones": [], "addresses": [], "birthday": "", "organisation": ""}
        elif name == "END" and value.upper() == "VCARD" and current is not None:
            found.append(current)
            current = None
        elif current is None:
            continue
        elif name == "FN":
            current["name"] = unescape(value)
        elif name == "N" and not current["name"]:
            parts = [unescape(part) for part in value.split(";")]
            current["name"] = " ".join(part for part in (parts[1:2] + parts[:1]) if part)
        elif name == "EMAIL":
            current["emails"].append(value)
        elif name == "TEL":
            kind = params.get("TYPE", "").lower()
            current["phones"].append(f"{value}" + (f" ({kind})" if kind else ""))
        elif name == "ADR":
            current["addresses"].append(", ".join(part for part in (unescape(p) for p in value.split(";")) if part))
        elif name == "BDAY":
            current["birthday"] = value
        elif name == "ORG":
            current["organisation"] = unescape(value).replace(";", ", ").strip(", ")
    return found
