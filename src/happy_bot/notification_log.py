"""The record of the desktop's notifications that answers "what did I miss?".

Plasma keeps its notification history only inside plasmashell and shares a notification with other
programs only as it arrives, through a notification watcher (notification_watcher.py
``NotificationWatcher``). So Happy Bot keeps its own record: ``NotificationLog`` takes each arriving
notification (``received``), notes when one is dismissed (``closed``) and when the screen locks and
unlocks (``screen_locked``), and answers ``entries`` and ``away_period`` for the tools
(tools/notifications.py).

What is kept, like Plasma's own history:

- Applications and services the user has hidden from Plasma's notification history
  (``~/.config/plasmanotifyrc``, ``ShowInHistory=false``; read by ``history_rules``) are never kept, nor
  transient notifications, nor low-priority ones unless Plasma's ``LowPriorityHistory`` is on.
- Text is plain: the simple markup Plasma allows in a body is removed and entities are decoded.

Storage (the maintainer's choice, 2026-11-30: kept until logout): one JSON file, 0600, in the runtime
directory (``$XDG_RUNTIME_DIR/happy-bot/notifications.json``), which lives in memory and is removed at
logout. It survives Happy Bot restarts and updates. At most ``MAX_ENTRIES`` entries are kept, none older
than ``MAX_AGE_SECONDS``.

Ids: Plasma numbers notifications from 1 each time plasmashell starts, so an entry carries Happy Bot's
own ``id`` (``n1``, ``n2``...) and, for pressing its buttons, the server's number and the bus name of the
notification server that sent it (``server_id``, ``owner``). A newer notification that replaces an
older one (same server number and owner) updates that entry in place.

Threading: the watcher calls in from the GLib loop thread, tools read from request threads; one lock
guards the entries and every change is written straight to the file.
"""

from __future__ import annotations

import html
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .runtime_paths import write_private_file

FILE_NAME = "notifications.json"
MAX_ENTRIES = 400
MAX_AGE_SECONDS = 48 * 3600
MAX_BODY_CHARS = 1500
NOTIFY_RC = Path.home() / ".config" / "plasmanotifyrc"
_TAG = re.compile(r"<[^>]+>")


def plain_text(text: str) -> str:
    """A notification body without its markup: line breaks kept, tags removed, entities decoded."""
    text = re.sub(r"<br\s*/?>", "\n", str(text or ""), flags=re.IGNORECASE)
    return html.unescape(_TAG.sub("", text)).strip()


def history_rules(path: Path | None = None) -> dict[str, Any]:
    """Plasma's history settings: ``{"hidden": {("Applications"|"Services", name)}, "low_priority": bool}``.

    plasmanotifyrc groups are written ``[Applications][org.telegram.desktop]``; a missing or unreadable
    file means Plasma's defaults (everything kept but low-priority notifications).
    """
    hidden: set[tuple[str, str]] = set()
    low_priority = False
    group: tuple[str, ...] = ()
    try:
        lines = (path or NOTIFY_RC).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        line = line.strip()
        if line.startswith("["):
            group = tuple(re.findall(r"\[([^\]]*)\]", line))
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().lower()
        if key == "ShowInHistory" and value == "false" and len(group) == 2:
            hidden.add((group[0], group[1]))
        elif key == "LowPriorityHistory" and group == ("Notifications",):
            low_priority = value == "true"
    return {"hidden": hidden, "low_priority": low_priority}


def _hint(hints: dict[str, Any], name: str) -> Any:
    value = hints.get(name)
    return value.unpack() if hasattr(value, "unpack") else value


def is_kept(app_name: str, hints: dict[str, Any], rules: dict[str, Any]) -> bool:
    """Whether Plasma's own history would keep this notification (see the module docstring)."""
    if _hint(hints, "transient"):
        return False
    urgency = _hint(hints, "urgency")
    if urgency is not None and int(urgency) == 0 and not rules["low_priority"]:
        return False
    service = str(_hint(hints, "x-kde-appname") or "")
    if service:
        return ("Services", service) not in rules["hidden"]
    entry = str(_hint(hints, "desktop-entry") or app_name or "")
    return ("Applications", entry) not in rules["hidden"]


class NotificationLog:
    """The kept notifications and the screen's last lock; see the module docstring."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time,
                 rules: Callable[[], dict[str, Any]] = history_rules) -> None:
        self.path = path
        self._clock = clock
        self._rules = rules
        self._lock = threading.Lock()
        self._entries: list[dict[str, Any]] = []
        self._next = 1
        self._locked_at: float | None = None
        self._unlocked_at: float | None = None
        self._load()

    def _load(self) -> None:
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self._entries = [entry for entry in saved.get("entries", []) if isinstance(entry, dict)]
            self._next = int(saved.get("next", 1))
            self._locked_at, self._unlocked_at = saved.get("locked_at"), saved.get("unlocked_at")
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _save(self) -> None:
        cutoff = self._clock() - MAX_AGE_SECONDS
        self._entries = [entry for entry in self._entries if entry["time"] >= cutoff][-MAX_ENTRIES:]
        write_private_file(self.path, json.dumps({"next": self._next, "entries": self._entries,
                                                  "locked_at": self._locked_at, "unlocked_at": self._unlocked_at}))

    def received(self, owner: str, server_id: int, app_name: str, summary: str, body: str,
                 actions: list[str], hints: dict[str, Any]) -> None:
        """Keep one arriving notification (``actions`` alternate key and label, as on the bus)."""
        if not is_kept(app_name, hints, self._rules()):
            return
        display = str(_hint(hints, "x-kde-display-appname") or app_name or "An application")
        fields = {
            "app": display, "desktop_entry": str(_hint(hints, "desktop-entry") or ""),
            "summary": plain_text(summary), "body": plain_text(body)[:MAX_BODY_CHARS],
            "actions": [[str(actions[index]), str(actions[index + 1])] for index in range(0, len(actions) - 1, 2)],
            "time": self._clock(), "closed": False,
        }
        with self._lock:
            for entry in self._entries:
                if entry["owner"] == owner and entry["server_id"] == server_id:
                    entry.update(fields)
                    break
            else:
                self._entries.append({"id": f"n{self._next}", "owner": owner, "server_id": server_id, **fields})
                self._next += 1
            self._save()

    def closed(self, owner: str, server_id: int) -> None:
        """The notification was dismissed, pressed or withdrawn by its app."""
        with self._lock:
            for entry in self._entries:
                if entry["owner"] == owner and entry["server_id"] == server_id and not entry["closed"]:
                    entry["closed"] = True
                    self._save()
                    return

    def screen_locked(self, active: bool, since: float | None = None) -> None:
        """The screen locked (``since``: when, if it locked before Happy Bot heard) or unlocked."""
        with self._lock:
            if active:
                self._locked_at, self._unlocked_at = since or self._clock(), None
            elif self._locked_at is not None:
                self._unlocked_at = self._clock()
            self._save()

    def away_period(self) -> tuple[float, float | None] | None:
        """``(locked, unlocked or None while still locked)`` for the screen's last lock, if known."""
        with self._lock:
            return None if self._locked_at is None else (self._locked_at, self._unlocked_at)

    def entries(self, since: float = 0.0) -> list[dict[str, Any]]:
        """Copies of the kept notifications that arrived at or after ``since``, oldest first."""
        with self._lock:
            return [dict(entry) for entry in self._entries if entry["time"] >= since]

    def find(self, entry_id: str) -> dict[str, Any] | None:
        with self._lock:
            return next((dict(entry) for entry in self._entries if entry["id"] == entry_id), None)


_current: NotificationLog | None = None


def current() -> NotificationLog | None:
    """The daemon's running log, once its watcher is registered (notification_watcher.py ``start``)."""
    return _current


def set_current(log: NotificationLog | None) -> None:
    global _current
    _current = log
