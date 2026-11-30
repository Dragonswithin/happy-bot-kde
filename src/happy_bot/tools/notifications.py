"""Notification tools: "what did I miss?" and opening one, from the daemon's notification record.

The record (notification_log.py ``current``) exists once the daemon's watcher is registered with
Plasma's notification server (notification_watcher.py); without it these tools are not offered. Every
AI the user chooses may read it (the maintainer's choice, 2026-11-30).

- ``recent_notifications`` (``read``): the notifications that arrived while the user was away (by
  default since the screen last locked, when that lock ended within ``AWAY_RECENT_HOURS``; otherwise
  the last hour) or in the last ``hours``, grouped by app, each with its id and buttons. Dismissed ones
  are counted, and listed on request.
- ``open_notification`` (``change``; ``danger`` for a button whose label looks irreversible or sends
  something, ``RISKY_BUTTON``): presses the notification's default action or a named button while the
  notification is still there; for opening, when it has gone, starts its app instead.

Phone notifications (KDE Connect) are read and answered with the phone tools (tools/phone.py).
"""

from __future__ import annotations

import datetime
import re
import time
from typing import Any

from .. import notification_log, notification_watcher
from .apps import launch_application
from .registry import RISK_CHANGE, RISK_DANGER, RISK_READ, Tool, ToolFailure, object_schema

AWAY_RECENT_HOURS = 2
DEFAULT_HOURS = 1
MAX_LISTED = 60
OPEN_WORDS = ("default", "open", "show", "view")
RISKY_BUTTON = re.compile(r"delete|remove|trash|decline|reject|block|spam|unsubscribe|report|send|pay|accept|"
                          r"install|update|restart|reboot|shut", re.IGNORECASE)


def _log() -> notification_log.NotificationLog:
    log = notification_log.current()
    if log is None:
        raise ToolFailure("Happy Bot is not following the desktop's notifications")
    return log


def _clock(moment: float, now: float) -> str:
    when = datetime.datetime.fromtimestamp(moment)
    return when.strftime("%H:%M") if when.date() == datetime.datetime.fromtimestamp(now).date() \
        else when.strftime("%a %d %b %H:%M")


def _ago(seconds: float) -> str:
    minutes = int(seconds // 60)
    return f"{minutes} min ago" if minutes < 120 else f"{minutes // 60} h {minutes % 60} min ago"


def _window(log: notification_log.NotificationLog, hours: Any, now: float) -> tuple[float, str]:
    if hours not in (None, ""):
        try:
            hours = float(hours)
        except (TypeError, ValueError) as error:
            raise ToolFailure("'hours' must be a number") from error
        if not 0 < hours <= notification_log.MAX_AGE_SECONDS / 3600:
            raise ToolFailure(f"'hours' must be more than 0 and at most {notification_log.MAX_AGE_SECONDS // 3600}")
        return now - hours * 3600, f"In the last {hours:g} h"
    away = log.away_period()
    if away and (away[1] is None or now - away[1] <= AWAY_RECENT_HOURS * 3600):
        locked, unlocked = away
        still = " (still locked)" if unlocked is None else ""
        return locked, f"Since the screen locked at {_clock(locked, now)}, {_ago(now - locked)}{still}"
    return now - DEFAULT_HOURS * 3600, f"In the last {DEFAULT_HOURS} h (the screen has not been locked lately)"


def _line(entry: dict[str, Any], now: float) -> str:
    text = entry["summary"] + (f": {entry['body']}" if entry["body"] else "")
    text = " ".join(text.split())
    buttons = [label for key, label in entry["actions"] if key != "default" and label]
    extras = [f"buttons: {', '.join(buttons)}"] if buttons else []
    if entry["closed"]:
        extras.append("dismissed")
    return f"  [{entry['id']}] {_clock(entry['time'], now)} {text[:400]}" + (f" ({'; '.join(extras)})" if extras else "")


def recent_notifications(arguments: dict[str, Any]) -> str:
    log = _log()
    now = time.time()
    since, period = _window(log, arguments.get("hours"), now)
    app = str(arguments.get("app") or "").strip().lower()
    words = str(arguments.get("words") or "").lower().split()
    found = [entry for entry in log.entries(since)
             if (not app or app in entry["app"].lower() or app in entry["desktop_entry"].lower())
             and all(word in f"{entry['app']} {entry['summary']} {entry['body']}".lower() for word in words)]
    dismissed = [entry for entry in found if entry["closed"]]
    shown = found if arguments.get("include_dismissed") else [entry for entry in found if not entry["closed"]]
    groups: dict[str, list[dict[str, Any]]] = {}
    for entry in shown[-MAX_LISTED:]:
        groups.setdefault(entry["app"], []).append(entry)
    head = f"{period}: {len(shown)} notification{'s' if len(shown) != 1 else ''}"
    lines = [head + (f" from {len(groups)} app{'s' if len(groups) != 1 else ''}." if groups else ".")]
    for name, entries in sorted(groups.items(), key=lambda item: -len(item[1])):
        lines.append(f"{name} ({len(entries)}):")
        lines += [_line(entry, now) for entry in entries]
    if len(shown) > MAX_LISTED:
        lines.append(f"[{len(shown) - MAX_LISTED} older ones left out; narrow with app, words or hours]")
    if dismissed and not arguments.get("include_dismissed"):
        lines.append(f"{len(dismissed)} more were already dismissed (include_dismissed lists them).")
    return "\n".join(lines)


def _entry(arguments: dict[str, Any]) -> dict[str, Any]:
    entry_id = str(arguments.get("id") or "").strip()
    entry = _log().find(entry_id)
    if entry is None:
        raise ToolFailure(f"no notification '{entry_id}'; use recent_notifications for the ids")
    return entry


def _button(entry: dict[str, Any], wanted: str) -> tuple[str, str] | None:
    """``(key, label)`` of the button asked for (by label or key), or of the default action when none is."""
    wanted = wanted.strip().lower()
    for key, label in entry["actions"]:
        if (wanted and wanted in (key.lower(), label.lower())) or (not wanted and key == "default"):
            return key, label
    if wanted:
        for key, label in entry["actions"]:
            if wanted in label.lower():
                return key, label
    if wanted in OPEN_WORDS:
        return next(((key, label) for key, label in entry["actions"] if key == "default"), None)
    return None


def classify_open(arguments: dict[str, Any]) -> tuple[str, str]:
    try:
        entry = _entry(arguments)
    except ToolFailure:
        return RISK_CHANGE, ""  # the call itself reports the unknown id
    chosen = _button(entry, str(arguments.get("button") or ""))
    if chosen and RISKY_BUTTON.search(chosen[1] or chosen[0]):
        return RISK_DANGER, f"presses \"{chosen[1] or chosen[0]}\" on {entry['app']}'s notification \"{entry['summary']}\""
    return RISK_CHANGE, ""


def open_notification(arguments: dict[str, Any]) -> str:
    entry = _entry(arguments)
    wanted = str(arguments.get("button") or "")
    chosen = _button(entry, wanted)
    opening = not wanted.strip() or wanted.strip().lower() in OPEN_WORDS
    if chosen is None and not opening:
        labels = ", ".join(label for key, label in entry["actions"] if key != "default") or "none"
        raise ToolFailure(f"that notification has no button '{wanted}' (its buttons: {labels})")
    if chosen is not None:
        try:
            notification_watcher.press(entry, chosen[0])
            return f"Pressed \"{chosen[1] or 'Open'}\" on {entry['app']}'s notification \"{entry['summary']}\"."
        except notification_watcher.WatcherError as error:
            if not opening:
                raise ToolFailure(str(error)) from error
    if entry["desktop_entry"]:
        return launch_application({"name": entry["desktop_entry"]}) + \
            " (the notification itself could no longer be opened, so its app was started)"
    raise ToolFailure(f"{entry['app']}'s notification has nothing to open, and its app is not known")


def notification_tools() -> list[Tool]:
    if notification_log.current() is None:
        return []
    return [
        Tool("recent_notifications", "The desktop notifications that arrived while the user was away (default: since "
             "the screen last locked, else the last hour) or in the last hours, grouped by app, each with its id and "
             "buttons. For \"what did I miss?\".",
             object_schema({"hours": {"type": "number"}, "app": {"type": "string"}, "words": {"type": "string"},
                            "include_dismissed": {"type": "boolean"}}),
             RISK_READ, recent_notifications, summarize=lambda a: "Look at recent notifications"),
        Tool("open_notification", "Open a notification by its id (its default action, or its app), or press one of its "
             "buttons by label.",
             object_schema({"id": {"type": "string"}, "button": {"type": "string", "description": "A button's label; "
                            "leave out to open it"}}, ["id"]),
             RISK_CHANGE, open_notification, classify=classify_open,
             summarize=lambda a: f"Press \"{a['button']}\" on a notification" if a.get("button") else "Open a notification"),
    ]
