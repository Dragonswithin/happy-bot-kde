"""Hears the desktop's notifications as they arrive and presses their buttons, for notification_log.py.

Plasma's notification server (``org.freedesktop.Notifications``, in plasmashell) shares notifications
with registered watchers, the way KDE Connect mirrors them: a watcher calls
``org.kde.NotificationManager.RegisterWatcher`` and the server then calls the watcher's
``org.kde.NotificationWatcher`` object at ``/NotificationWatcher`` with ``Notify`` (the same arguments as
the standard ``Notify``, with the server's own id first) and ``CloseNotification`` (when one is dismissed,
pressed or withdrawn; an expired popup that moves to history is not closed). A watcher may press a
notification's button with ``org.kde.NotificationManager.InvokeAction``; there is no way to answer a
desktop notification's inline reply (phone notifications are answered through KDE Connect, tools/phone.py).

``NotificationWatcher.start`` publishes the object on the daemon's session connection, registers again
each time the notification server (re)appears (plasmashell restarts on every install), takes calls only
from the current server, and follows the screen locker (``org.freedesktop.ScreenSaver``
``ActiveChanged``) so the log knows when the user was away. Callbacks arrive on the shared GLib loop
(glib_loop.py). ``start`` never raises: without PyGObject or a session bus there is no record and the
notification tools are not offered.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from . import glib_loop, notification_log
from .notification_log import NotificationLog

SERVER = "org.freedesktop.Notifications"
SERVER_PATH = "/org/freedesktop/Notifications"
MANAGER = "org.kde.NotificationManager"
WATCHER_PATH = "/NotificationWatcher"
SCREENSAVER = "org.freedesktop.ScreenSaver"
_INTROSPECTION = """
<node>
  <interface name="org.kde.NotificationWatcher">
    <method name="Notify">
      <arg name="id" type="u" direction="in"/><arg name="app_name" type="s" direction="in"/>
      <arg name="replaces_id" type="u" direction="in"/><arg name="app_icon" type="s" direction="in"/>
      <arg name="summary" type="s" direction="in"/><arg name="body" type="s" direction="in"/>
      <arg name="actions" type="as" direction="in"/><arg name="hints" type="a{sv}" direction="in"/>
      <arg name="timeout" type="i" direction="in"/>
    </method>
    <method name="CloseNotification"><arg name="id" type="u" direction="in"/></method>
  </interface>
</node>
"""
_log = logging.getLogger(__name__)


class WatcherError(RuntimeError):
    """A button could not be pressed; the message says why."""


class NotificationWatcher:
    """One registration with the notification server for one ``NotificationLog``; see the module docstring."""

    def __init__(self, log: NotificationLog) -> None:
        self.log = log
        self.owner: str | None = None  # the server's unique bus name while it is running
        self._connection: Any = None

    def _on_call(self, connection, sender, path, interface, method, parameters, invocation) -> None:
        if sender != self.owner:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "only the notification server")
            return
        try:
            if method == "Notify":
                server_id, app_name, _replaces, _icon, summary, body, actions, hints, _timeout = parameters.unpack()
                self.log.received(sender, int(server_id), app_name, summary, body, list(actions), dict(hints))
            elif method == "CloseNotification":
                self.log.closed(sender, int(parameters.unpack()[0]))
        except Exception:  # noqa: BLE001 - a bad notification must not stop the server's next call
            _log.exception("could not keep a notification")
        invocation.return_value(None)

    def _appeared(self, connection, name, owner) -> None:
        self.owner = owner
        connection.call(SERVER, SERVER_PATH, MANAGER, "RegisterWatcher", None, None, 0, -1, None, None, None)

    def _vanished(self, connection, name) -> None:
        self.owner = None

    def _screen(self, connection, sender, path, interface, signal, parameters) -> None:
        self.log.screen_locked(bool(parameters.unpack()[0]))

    def _read_lock_state(self) -> None:
        from gi.repository import GLib

        try:
            active = self._connection.call_sync(SCREENSAVER, "/ScreenSaver", SCREENSAVER, "GetActive", None,
                                                None, 0, 2000, None).unpack()[0]
            if active:
                seconds = self._connection.call_sync(SCREENSAVER, "/ScreenSaver", SCREENSAVER, "GetActiveTime",
                                                     None, None, 0, 2000, None).unpack()[0]
                self.log.screen_locked(True, since=time.time() - int(seconds))
        except GLib.Error:
            pass  # no screen locker: "what did I miss" falls back to the last hour

    def start(self) -> bool:
        """Register with the notification server; False (and nothing else) when that is not possible."""
        try:
            import gi

            gi.require_version("Gio", "2.0")
            from gi.repository import Gio

            self._connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            node = Gio.DBusNodeInfo.new_for_xml(_INTROSPECTION)
            self._connection.register_object(WATCHER_PATH, node.interfaces[0], self._on_call, None, None)
            self._connection.signal_subscribe(SCREENSAVER, SCREENSAVER, "ActiveChanged", None, None,
                                              Gio.DBusSignalFlags.NONE, self._screen)
            Gio.bus_watch_name_on_connection(self._connection, SERVER, Gio.BusNameWatcherFlags.NONE,
                                             self._appeared, self._vanished)
            self._read_lock_state()
            glib_loop.ensure_running()
            return True
        except Exception:  # noqa: BLE001 - no PyGObject or bus: no record, and no notification tools
            return False

    def press(self, entry: dict[str, Any], key: str) -> None:
        """Press one of an entry's buttons, which only its own, still-showing notification can take."""
        if entry.get("closed"):
            raise WatcherError("that notification is no longer there to press")
        if self.owner is None or entry.get("owner") != self.owner:
            raise WatcherError("the desktop restarted since that notification arrived, so its buttons are gone")
        from gi.repository import GLib

        try:
            self._connection.call_sync(SERVER, SERVER_PATH, MANAGER, "InvokeAction",
                                       GLib.Variant("(us)", (int(entry["server_id"]), key)), None, 0, 3000, None)
        except GLib.Error as error:
            raise WatcherError(error.message) from error


_watcher: NotificationWatcher | None = None


def start(runtime_dir: Path) -> bool:
    """Start the daemon's record (``notification_log.current``) and its watcher; False if unavailable."""
    global _watcher
    log = NotificationLog(runtime_dir / notification_log.FILE_NAME)
    watcher = NotificationWatcher(log)
    if not watcher.start():
        return False
    _watcher = watcher
    notification_log.set_current(log)
    return True


def press(entry: dict[str, Any], key: str) -> None:
    if _watcher is None:
        raise WatcherError("Happy Bot is not following the desktop's notifications")
    _watcher.press(entry, key)
