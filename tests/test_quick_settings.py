"""Tests for src/happy_bot/quick_settings.py: the quick settings' readings, one change per click through the tool
registry, and the power buttons' confirmation. The readers and the tools are replaced; nothing on the computer
changes and nothing is run."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from happy_bot import quick_settings


class FakeRegistry:
    ran: list = []
    switched_off: set = set()

    def __init__(self, tools):
        pass

    def get(self, name):
        return None if name in self.switched_off else object()

    def run(self, name, arguments):
        FakeRegistry.ran.append((name, arguments))
        return True, f"{name} done."


class QuickSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.server = SimpleNamespace(settings={"agent": {}}, runtime_dir=Path(self.tmp.name))
        FakeRegistry.ran = []
        FakeRegistry.switched_off = set()
        patcher = mock.patch("happy_bot.tools.registry.ToolRegistry", FakeRegistry)
        patcher.start()
        self.addCleanup(patcher.stop)
        tools = mock.patch("happy_bot.tools.catalog.builtin_tools", return_value=[])
        tools.start()
        self.addCleanup(tools.stop)

    def test_a_reading_that_fails_is_none_and_the_rest_still_show(self) -> None:
        readers = {name: (lambda name=name: {"name": name}) for name in quick_settings.READERS}
        readers["battery"] = mock.Mock(side_effect=quick_settings.QuickSettingsError("no battery"))
        readers["bluetooth"] = mock.Mock(side_effect=OSError("no adapter"))
        with mock.patch.dict(quick_settings.READERS, readers):
            state = quick_settings.read()
        self.assertIsNone(state["battery"])
        self.assertIsNone(state["bluetooth"])
        self.assertEqual(state["volume"], {"name": "volume"})
        self.assertEqual(set(state), set(quick_settings.READERS))

    def test_each_change_runs_its_tool_and_is_logged(self) -> None:
        cases = [("volume", 30, ("set_volume", {"percent": 30})), ("mute", True, ("set_volume", {"mute": True})),
                 ("wifi", False, ("set_radio", {"radio": "wifi", "enabled": False})),
                 ("dnd", True, ("do_not_disturb", {"minutes": quick_settings.DND_MINUTES})),
                 ("dnd", False, ("do_not_disturb", {"off": True})),
                 ("power_profile", "balanced", ("set_power_profile", {"profile": "balanced"}))]
        for setting, value, expected in cases:
            quick_settings.change(self.server, setting, value)
            self.assertEqual(FakeRegistry.ran[-1], expected)
        log = (self.server.runtime_dir / "actions.jsonl").read_text(encoding="utf-8")
        self.assertEqual(log.count("ran from the quick settings"), len(cases))

    def test_bad_values_and_switched_off_tools_are_refused(self) -> None:
        for setting, value in (("volume", 400), ("volume", True), ("wifi", "yes"), ("brightness", 0), ("teleport", 1)):
            with self.assertRaises(quick_settings.QuickSettingsError):
                quick_settings.change(self.server, setting, value)
        FakeRegistry.switched_off = {"set_radio"}
        with self.assertRaisesRegex(quick_settings.QuickSettingsError, "switched off"):
            quick_settings.change(self.server, "bluetooth", True)
        self.assertEqual(FakeRegistry.ran, [])

    def test_power_buttons_that_close_applications_need_confirming(self) -> None:
        quick_settings.session(self.server, "lock")
        self.assertEqual(FakeRegistry.ran[-1], ("session_action", {"action": "lock"}))
        for action in ("logout", "restart", "shutdown"):
            with self.assertRaisesRegex(quick_settings.QuickSettingsError, "confirm"):
                quick_settings.session(self.server, action)
        quick_settings.session(self.server, "restart", confirmed=True)
        self.assertEqual(FakeRegistry.ran[-1], ("session_action", {"action": "restart"}))
        with self.assertRaises(quick_settings.QuickSettingsError):
            quick_settings.session(self.server, "reboot-into-bios", confirmed=True)

    def test_the_routes_answer_with_the_new_state_or_the_reason(self) -> None:
        with mock.patch.object(quick_settings, "read", return_value={"volume": {"percent": 30, "muted": False}}):
            status, reply = quick_settings.post_change(self.server, {}, {"setting": "volume", "value": 30})
        self.assertEqual((status, reply["volume"]["percent"]), (200, 30))
        self.assertEqual(quick_settings.post_change(self.server, {}, {"setting": "volume", "value": "loud"})[0], 400)
        self.assertEqual(quick_settings.post_session(self.server, {}, {"action": "shutdown"})[0], 400)


if __name__ == "__main__":
    unittest.main()
