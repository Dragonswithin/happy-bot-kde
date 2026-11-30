"""Tests for the routines started by events (routine_events.py), their settings (routines.py) and the
ready-made morning briefing (routine_routes.py).

Matching is checked on its own: a Bluetooth name containing the routine's text, "any" or part of a
monitor's connector or EDID name, battery power and login, never a paused routine. ``RoutineEvents`` runs a
routine once per ``REPEAT_SECONDS`` for the same event, runs the login routines only on the first start in a
session (the runtime marker), and starts the display routines only for monitors newly connected, read from a
fake ``/sys/class/drm``. The BlueZ and UPower handlers are fed the signals' arguments. No bus, udev or
``happy-bot ask`` runs.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import routine_events, routine_routes, routines  # noqa: E402
from happy_bot.routines import RoutineError  # noqa: E402
from happy_bot.tools.routine_tools import describe  # noqa: E402

ROUTINES = routines.validate_routines({
    "music": {"request": "play my music", "on_device": "WH-1000"},
    "desk": {"request": "arrange my windows", "on_display": "dell"},
    "any screen": {"request": "mirror", "on_display": "any"},
    "save power": {"request": "dim the screen", "on_battery_power": True},
    "hello": {"request": "say good morning", "at_login": True},
    "paused": {"request": "never", "on_device": "WH", "at_login": True, "enabled": False},
})


def edid(name: str) -> bytes:
    data = bytearray(128)
    block = bytes([0, 0, 0, 0xFC, 0]) + name.encode().ljust(13, b"\n")[:13]
    data[72:90] = block
    return bytes(data)


class Matching(unittest.TestCase):
    def test_each_event_finds_its_routines(self):
        self.assertEqual(routine_events.matching(ROUTINES, "device", "Ken's WH-1000XM5"), ["music"])
        self.assertEqual(routine_events.matching(ROUTINES, "device", "Keyboard"), [])
        self.assertEqual(routine_events.matching(ROUTINES, "display", "DP-2 DELL U2723QE"), ["any screen", "desk"])
        self.assertEqual(routine_events.matching(ROUTINES, "display", "HDMI-A-1 LG"), ["any screen"])
        self.assertEqual(routine_events.matching(ROUTINES, "battery_power"), ["save power"])
        self.assertEqual(routine_events.matching(ROUTINES, "login"), ["hello"])

    def test_settings_are_checked(self):
        with self.assertRaisesRegex(RoutineError, "at_login"):
            routines.validate_routines({"x": {"request": "y", "at_login": "yes"}})
        with self.assertRaisesRegex(RoutineError, "on_display"):
            routines.validate_routines({"x": {"request": "y", "on_display": "a\nb"}})
        self.assertIn("when the Bluetooth device WH-1000 connects", describe("music", ROUTINES["music"]))
        self.assertIn("when a monitor is connected", describe("any screen", ROUTINES["any screen"]))
        self.assertIn("at login", describe("hello", ROUTINES["hello"]))

    def test_the_monitor_name_comes_from_its_edid(self):
        self.assertEqual(routine_events.display_name(edid("DELL U2723QE")), "DELL U2723QE")
        self.assertEqual(routine_events.display_name(bytes(128)), "")


class Events(unittest.TestCase):
    def setUp(self):
        self.ran: list[str] = []
        self.now = 1000.0
        self.runtime = Path(tempfile.mkdtemp())
        self.events = routine_events.RoutineEvents(lambda: ROUTINES, self.runtime, self.ran.append, lambda: self.now)

    def test_a_routine_runs_once_while_a_device_flaps(self):
        self.assertEqual(self.events.fire("device", "WH-1000XM5"), ["music"])
        self.assertEqual(self.events.fire("device", "WH-1000XM5"), [])
        self.now += routine_events.REPEAT_SECONDS + 1
        self.assertEqual(self.events.fire("device", "WH-1000XM5"), ["music"])
        self.assertEqual(self.ran, ["play my music", "play my music"])

    def test_login_routines_run_once_per_session(self):
        with mock.patch.object(routine_events.threading, "Timer") as timer:
            self.assertTrue(self.events.login())
            self.assertFalse(self.events.login())  # a Happy Bot restart in the same session
        timer.assert_called_once()
        self.assertEqual((timer.call_args.args[1], timer.call_args.kwargs["args"]), (self.events.fire, ("login",)))

    def test_only_newly_connected_monitors_count(self):
        drm = Path(tempfile.mkdtemp())
        for connector, status, name in (("card1-eDP-1", "connected", "Framework"), ("card1-DP-2", "disconnected", "")):
            (drm / connector).mkdir()
            (drm / connector / "status").write_text(status + "\n")
            (drm / connector / "edid").write_bytes(edid(name) if name else b"")
        self.events._displays = routine_events.connected_displays(drm)
        self.assertEqual(self.events._displays, {"eDP-1": "Framework"})
        (drm / "card1-DP-2" / "status").write_text("connected\n")
        (drm / "card1-DP-2" / "edid").write_bytes(edid("DELL U2723QE"))
        self.assertEqual(self.events.displays_changed(routine_events.connected_displays(drm)), ["any screen", "desk"])
        self.assertEqual(self.events.displays_changed(routine_events.connected_displays(drm)), [])

    def test_bus_signals_start_routines(self):
        self.events._system = mock.Mock()
        self.events._system.call_sync.return_value.unpack.return_value = ("WH-1000XM5",)
        values = lambda *items: SimpleNamespace(unpack=lambda: items)  # noqa: E731
        self.events._bluez(None, "", "/org/bluez/hci0/dev_X", "", "", values("org.bluez.Device1", {"Connected": False}, []))
        self.assertEqual(self.ran, [])
        self.events._bluez(None, "", "/org/bluez/hci0/dev_X", "", "", values("org.bluez.Device1", {"Connected": True}, []))
        self.events._upower(None, "", "/org/freedesktop/UPower", "", "", values("org.freedesktop.UPower", {"OnBattery": True}, []))
        self.assertEqual(self.ran, ["play my music", "dim the screen"])


class Briefing(unittest.TestCase):
    def test_the_briefing_gets_a_free_name_and_a_schedule(self):
        server = SimpleNamespace(settings={"routines": {"Morning briefing": ROUTINES["hello"]}})
        status, reply = routine_routes.briefing(server, {"place": ["Seattle, US"]}, {})
        self.assertEqual((status, reply["name"]), (200, "Morning briefing 2"))
        self.assertIn("weather in Seattle, US", reply["routine"]["request"])
        self.assertIn("weather in my town", routines.morning_briefing({})[1]["request"])
        self.assertEqual(reply["routine"]["schedule"], "*-*-* 07:30")
        self.assertIn("calendar", reply["routine"]["request"])
        self.assertTrue(reply["routine"]["enabled"])


if __name__ == "__main__":
    unittest.main()
