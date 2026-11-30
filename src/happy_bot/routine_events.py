"""Runs routines on events the daemon hears: a Bluetooth device connecting, switching to battery power, a
monitor being connected, and logging in (the ``on_device``, ``on_battery_power``, ``on_display`` and
``at_login`` fields of a routine, routines.py).

These events have no systemd unit a user can wait on, and polling them (as routine_conditions.py does for
networks and a low battery) would start a routine minutes late, so the daemon listens instead:

- **Bluetooth**: BlueZ on the system bus (``org.bluez``): a ``Device1`` whose ``Connected`` becomes true;
  its ``Alias`` (the name the user sees) is matched against ``on_device`` (contains, case ignored).
- **Battery power**: UPower on the system bus: ``OnBattery`` becoming true.
- **Monitors and docks**: ``udevadm monitor`` reports display (``drm``) changes; the connectors newly
  ``connected`` in ``/sys/class/drm`` are matched by their connector name (``HDMI-A-1``, ``DP-2``) and the
  monitor's own name from its EDID (``display_name``) against ``on_display`` ("any" matches every
  monitor). A dock connects its monitors this way. A monitor already connected at start does not count.
- **Login**: the first daemon start in a session (no ``LOGIN_MARKER`` in the runtime directory, which
  logout clears) runs the ``at_login`` routines after ``LOGIN_DELAY`` seconds; Happy Bot restarts do not.

A matching routine runs as its timer would (``happy-bot ask --background --notify`` with its request:
nothing that needs approval is done, and the answer arrives as a notification). One routine runs at most
once per ``REPEAT_SECONDS`` for the same kind of event, since a device can flap while connecting.
Matching (``matching``) is pure; ``RoutineEvents.start`` subscribes on the shared GLib loop
(glib_loop.py) and starts the display thread, and never raises: without PyGObject, a system bus or
``udevadm``, those events simply do not start routines.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import glib_loop, user_timers

LOGIN_MARKER = "login-routines-ran"
LOGIN_DELAY = 15.0
REPEAT_SECONDS = 60.0
DRM = Path("/sys/class/drm")
KINDS = ("device", "battery_power", "display", "login")
_log = logging.getLogger(__name__)


def matching(routines: dict[str, dict[str, Any]], kind: str, detail: str = "") -> list[str]:
    """Names of the enabled routines that ``kind`` (one of ``KINDS``) with ``detail`` (a name) starts."""
    detail = detail.lower()
    names = []
    for name, entry in sorted(routines.items()):
        if not entry.get("enabled", True):
            continue
        if kind == "device":
            wanted = str(entry.get("on_device") or "").lower()
            hit = bool(wanted) and wanted in detail
        elif kind == "display":
            wanted = str(entry.get("on_display") or "").lower()
            hit = bool(wanted) and (wanted == "any" or wanted in detail)
        elif kind == "battery_power":
            hit = entry.get("on_battery_power") is True
        else:
            hit = entry.get("at_login") is True
        if hit:
            names.append(name)
    return names


def display_name(edid: bytes) -> str:
    """The monitor's name from its EDID (the 0xFC descriptor), or ""."""
    for start in range(54, 126, 18):
        block = edid[start:start + 18]
        if len(block) == 18 and block[:3] == b"\0\0\0" and block[3] == 0xFC:
            return block[5:].split(b"\n")[0].decode("ascii", "replace").strip()
    return ""


def connected_displays(root: Path = DRM) -> dict[str, str]:
    """Connector name (``HDMI-A-1``) -> its monitor's name, for every connected connector."""
    found = {}
    for connector in sorted(root.glob("card*-*")):
        try:
            if (connector / "status").read_text().strip() != "connected":
                continue
            edid = (connector / "edid").read_bytes()
        except OSError:
            continue
        found[connector.name.split("-", 1)[1]] = display_name(edid)
    return found


def run_request(request: str) -> None:
    subprocess.Popen([user_timers.launcher(), "ask", "--background", "--notify", "--", request],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


class RoutineEvents:
    """The daemon's event triggers for routines; see the module docstring."""

    def __init__(self, routines: Callable[[], dict[str, dict[str, Any]]], runtime_dir: Path,
                 run: Callable[[str], None] = run_request, clock: Callable[[], float] = time.monotonic) -> None:
        self._routines = routines
        self._runtime_dir = runtime_dir
        self._run = run
        self._clock = clock
        self._last: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()
        self._system: Any = None
        self._displays: dict[str, str] = {}

    def fire(self, kind: str, detail: str = "") -> list[str]:
        """Run the routines ``kind`` starts (not one already run for it in the last ``REPEAT_SECONDS``)."""
        routines = self._routines() or {}
        ran = []
        now = self._clock()
        for name in matching(routines, kind, detail):
            with self._lock:
                last = self._last.get((name, kind))
                if last is not None and now - last < REPEAT_SECONDS:
                    continue
                self._last[(name, kind)] = now
            try:
                self._run(routines[name]["request"])
                ran.append(name)
            except OSError:
                _log.exception("could not start the routine %s", name)
        return ran

    # --- login -------------------------------------------------------------------------------
    def login(self) -> bool:
        """At the first start in this session, run the login routines (after ``LOGIN_DELAY``); True if so."""
        marker = self._runtime_dir / LOGIN_MARKER
        if marker.exists():
            return False
        marker.touch(mode=0o600)
        timer = threading.Timer(LOGIN_DELAY, self.fire, args=("login",))
        timer.daemon = True
        timer.start()
        return True

    # --- the system bus ----------------------------------------------------------------------
    def _bluez(self, connection, sender, path, interface, signal, parameters) -> None:
        changed_interface, changed, _invalid = parameters.unpack()
        if changed_interface != "org.bluez.Device1" or changed.get("Connected") is not True:
            return
        try:
            from gi.repository import GLib

            alias = self._system.call_sync("org.bluez", path, "org.freedesktop.DBus.Properties", "Get",
                                           GLib.Variant("(ss)", ("org.bluez.Device1", "Alias")), None, 0, 3000,
                                           None).unpack()[0]
        except Exception:  # noqa: BLE001 - a device that went away: nothing to match
            return
        self.fire("device", str(alias))

    def _upower(self, connection, sender, path, interface, signal, parameters) -> None:
        changed_interface, changed, _invalid = parameters.unpack()
        if changed_interface == "org.freedesktop.UPower" and changed.get("OnBattery") is True:
            self.fire("battery_power")

    def _subscribe(self) -> None:
        from gi.repository import Gio

        self._system = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        properties = "org.freedesktop.DBus.Properties"
        self._system.signal_subscribe("org.bluez", properties, "PropertiesChanged", None, "org.bluez.Device1",
                                      Gio.DBusSignalFlags.NONE, self._bluez)
        self._system.signal_subscribe("org.freedesktop.UPower", properties, "PropertiesChanged",
                                      "/org/freedesktop/UPower", None, Gio.DBusSignalFlags.NONE, self._upower)

    # --- monitors ----------------------------------------------------------------------------
    def displays_changed(self, now: dict[str, str]) -> list[str]:
        """Note the connected monitors; run the routines for each newly connected one."""
        ran = []
        for connector, name in now.items():
            if connector not in self._displays:
                ran += self.fire("display", f"{connector} {name}")
        self._displays = now
        return ran

    def _watch_displays(self, udevadm: str) -> None:
        try:
            with subprocess.Popen([udevadm, "monitor", "--udev", "--subsystem-match=drm"], stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True) as monitor:
                for line in monitor.stdout:  # type: ignore[union-attr]
                    if " change " in line or " add " in line or " remove " in line:
                        time.sleep(1)  # let the connector settle before reading its state
                        self.displays_changed(connected_displays())
        except OSError:
            pass

    def start(self) -> None:
        """Listen for every event this computer offers (see the module docstring); never raises."""
        self.login()
        try:
            import gi

            gi.require_version("Gio", "2.0")
            self._subscribe()
            glib_loop.ensure_running()
        except Exception:  # noqa: BLE001 - no PyGObject or system bus: Bluetooth and battery events do nothing
            _log.info("routine events: no system bus")
        udevadm = shutil.which("udevadm")
        if udevadm and DRM.is_dir():
            self._displays = connected_displays()
            threading.Thread(target=self._watch_displays, args=(udevadm,), name="routine-displays",
                             daemon=True).start()
