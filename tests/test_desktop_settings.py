"""KDE settings by schema (src/happy_bot/kde_schemas.py, src/happy_bot/tools/desktop_settings.py), display modes and the
global theme (src/happy_bot/tools/system.py ``set_display_mode``, tools/appearance.py ``set_theme``), and reading a KDE
setting (tools/system.py ``read_kde_value``).

Schemas are written to a temporary folder in each test; kwriteconfig6/kreadconfig6, qdbus6, kscreen-doctor and
plasma-apply-lookandfeel are fakes, so nothing on the desktop changes. Covered: parsing (files given at run time,
parameterised entries skipped), ranking, value checks, writing with --notify plus the file's reload step, refusing
a key KDE does not describe, undo, display modes only from the display's own list, and the global theme by name."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import kde_schemas, undo_journal  # noqa: E402
from happy_bot.tools import appearance, desktop_settings, system  # noqa: E402
from happy_bot.tools.registry import ToolFailure  # noqa: E402

KDEGLOBALS = """<?xml version="1.0" encoding="UTF-8"?>
<kcfg xmlns="http://www.kde.org/standards/kcfg/1.0">
  <kcfgfile name="kdeglobals" />
  <group name="KDE">
    <entry name="AnimationDurationFactor" type="Double">
      <label>Animation speed</label><default>1.0</default><min>0</min><max>8</max>
    </entry>
    <entry name="SingleClick" type="Bool"><label>Single click to open files</label><default>false</default></entry>
    <entry name="Item$(Number)" type="String"><parameter name="Number"/></entry>
  </group>
</kcfg>"""
NOTIFY = """<?xml version="1.0" encoding="UTF-8"?>
<kcfg xmlns="http://www.kde.org/standards/kcfg/1.0">
  <kcfgfile name="plasmanotifyrc" />
  <group name="Notifications">
    <entry name="PopupPosition" type="Enum">
      <choices><choice name="CloseToWidget"/><choice name="TopRight"/></choices><default>CloseToWidget</default>
    </entry>
  </group>
</kcfg>"""
KWIN = """<?xml version="1.0" encoding="UTF-8"?>
<kcfg xmlns="http://www.kde.org/standards/kcfg/1.0">
  <kcfgfile arg="true" />
  <group name="Windows"><entry name="AutoRaise" type="Bool"><default>false</default></entry></group>
</kcfg>"""
UNKNOWN_FILE = """<kcfg><kcfgfile arg="true"/><group name="G"><entry name="K" type="Bool"/></group></kcfg>"""


class FakeConfig:
    """kwriteconfig6/kreadconfig6/qdbus6 stand-ins over a dictionary."""

    def __init__(self):
        self.values: dict[tuple[str, str, str], str] = {}
        self.commands: list[list[str]] = []

    def __call__(self, command, timeout=5.0):
        self.commands.append(command)
        assert all("\x00" not in part for part in command), "a program argument cannot hold a null byte"
        if command[0] == "kreadconfig6":
            options = dict(zip(command[1::2], command[2::2]))
            key = (options["--file"], options["--group"], options["--key"])
            return {"ok": True, "stdout": self.values.get(key, options["--default"]) + "\n", "stderr": ""}
        if command[0] == "kwriteconfig6":
            options = dict(zip(command[2:-1:2], command[3:-1:2]))
            self.values[(options["--file"], options["--group"], options["--key"])] = command[-1]
        if command[:2] == ["qdbus6", "org.kde.KWin"] and command[-1].endswith("listOfEffects"):
            return {"ok": True, "stdout": "blur\nwobblywindows\n", "stderr": ""}
        return {"ok": True, "stdout": "", "stderr": ""}


class SchemaCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        schemas = Path(folder.name) / "config.kcfg"
        schemas.mkdir()
        for name, text in (("workspace.kcfg", KDEGLOBALS), ("notify.kcfg", NOTIFY), ("kwin.kcfg", KWIN),
                           ("other.kcfg", UNKNOWN_FILE)):
            (schemas / name).write_text(text, encoding="utf-8")
        kde_schemas.settings.cache_clear()
        self.addCleanup(kde_schemas.settings.cache_clear)
        patcher = mock.patch.object(kde_schemas, "schema_dirs", return_value=[schemas])
        patcher.start()
        self.addCleanup(patcher.stop)


class SchemaTest(SchemaCase):
    def test_schemas_are_read_with_their_files_and_parameterised_entries_skipped(self):
        found = {(item.file, item.group, item.key) for item in kde_schemas.settings()}
        self.assertEqual(found, {("kdeglobals", "KDE", "AnimationDurationFactor"), ("kdeglobals", "KDE", "SingleClick"),
                                 ("plasmanotifyrc", "Notifications", "PopupPosition"), ("kwinrc", "Windows", "AutoRaise")})

    def test_words_find_settings_and_values_are_checked(self):
        self.assertEqual(kde_schemas.search("animation speed")[0].key, "AnimationDurationFactor")
        self.assertEqual(kde_schemas.search("single click")[0].key, "SingleClick")
        speed = kde_schemas.find("kdeglobals", "KDE", "AnimationDurationFactor")
        self.assertEqual([kde_schemas.checked_value(speed, value) for value in (0.5, "2", 0)], ["0.5", "2", "0"])
        for wrong in ("fast", 9, True):
            with self.assertRaises(ValueError):
                kde_schemas.checked_value(speed, wrong)
        position = kde_schemas.find("plasmanotifyrc", "Notifications", "PopupPosition")
        self.assertEqual(kde_schemas.checked_value(position, "topright"), "TopRight")
        with self.assertRaisesRegex(ValueError, "one of CloseToWidget, TopRight"):
            kde_schemas.checked_value(position, "Middle")
        click = kde_schemas.find("kdeglobals", "KDE", "SingleClick")
        self.assertEqual(kde_schemas.checked_value(click, True), "true")


class ChangeTest(SchemaCase):
    def setUp(self):
        super().setUp()
        self.config = FakeConfig()
        for patcher in (mock.patch.object(desktop_settings, "run_command", self.config),
                        mock.patch.object(system, "run_command", self.config),
                        mock.patch.object(desktop_settings.shutil, "which", return_value="/usr/bin/x"),
                        mock.patch.object(system.shutil, "which", return_value="/usr/bin/x"),
                        mock.patch.object(desktop_settings, "pages",
                                          return_value=(("kcm_fonts", "Configure user interface fonts"),))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_change_is_checked_notified_reloaded_read_back_and_undoable(self):
        result = desktop_settings.change_desktop_setting({"file": "kwinrc", "group": "Windows", "key": "AutoRaise",
                                                          "value": True})
        self.assertIn("Set kwinrc [Windows] AutoRaise = true (was the default). It applies at once.", result)
        write = next(command for command in self.config.commands if command[0] == "kwriteconfig6")
        self.assertEqual(write[:2], ["kwriteconfig6", "--notify"])
        self.assertIn(["qdbus6", "org.kde.KWin", "/KWin", "org.kde.KWin.reconfigure"], self.config.commands)
        entry = undo_journal.pending()[0]
        self.assertEqual((entry["kind"], entry["data"]["key"], entry["data"]["previous"]), ("kde_setting", "AutoRaise", None))

    def test_unknown_keys_and_wrong_values_are_refused_before_writing(self):
        with self.assertRaisesRegex(ToolFailure, "not a setting KDE describes"):
            desktop_settings.change_desktop_setting({"file": "kdeglobals", "group": "KDE", "key": "Made Up", "value": 1})
        with self.assertRaisesRegex(ToolFailure, "from 0 to 8"):
            desktop_settings.change_desktop_setting({"file": "kdeglobals", "group": "KDE",
                                                     "key": "AnimationDurationFactor", "value": 20})
        self.assertFalse(any(command[0] == "kwriteconfig6" for command in self.config.commands))

    def test_effects_and_pages_are_found_too(self):
        text = desktop_settings.find_desktop_setting({"words": "wobbly windows"})
        self.assertTrue(text.startswith("- kwinrc [Plugins] wobblywindowsEnabled: Bool"), text)
        self.assertIn("System Settings pages: kcm_fonts", desktop_settings.find_desktop_setting({"words": "fonts"}))
        result = desktop_settings.change_desktop_setting({"file": "kwinrc", "group": "Plugins",
                                                          "key": "wobblywindowsEnabled", "value": "true"})
        self.assertIn("wobblywindowsEnabled = true", result)
        with mock.patch.object(desktop_settings.subprocess, "Popen") as popen:
            self.assertIn("kcm_fonts", desktop_settings.open_settings_page({"page": "fonts"}))
        self.assertEqual(popen.call_args.args[0][1], "kcm_fonts")


OUTPUT = {"name": "HDMI-A-1", "connected": True, "enabled": True, "scale": 1.5, "rotation": 1, "currentModeId": "2",
          "modes": [{"id": "1", "size": {"width": 3840, "height": 2160}, "refreshRate": 60.0},
                    {"id": "2", "size": {"width": 1920, "height": 1080}, "refreshRate": 120.0},
                    {"id": "3", "size": {"width": 1920, "height": 1080}, "refreshRate": 60.0}]}


class DisplayAndThemeTest(unittest.TestCase):
    def test_display_modes_come_from_the_displays_own_list_and_can_be_undone(self):
        state = dict(OUTPUT)
        sent = []

        def run(command, timeout=10.0):
            sent.append(command)
            for step in command[1:]:
                parts = step.split(".")
                if parts[2] == "mode":
                    state["currentModeId"] = parts[3]
                elif parts[2] == "scale":
                    state["scale"] = float(".".join(parts[3:]))
            return ""

        with mock.patch.object(system, "_outputs", side_effect=lambda: [state]), mock.patch.object(system, "_run", run):
            result = system.set_display_mode({"resolution": "3840x2160", "scale": 1.25})
            self.assertEqual(sent[-1], ["kscreen-doctor", "output.HDMI-A-1.scale.1.25", "output.HDMI-A-1.mode.1"])
            self.assertIn("now 3840x2160@60, scale 1.25", result)
            with self.assertRaisesRegex(ToolFailure, "no mode 2560x1440"):
                system.set_display_mode({"resolution": "2560x1440"})
            with self.assertRaisesRegex(ToolFailure, "scale is a number"):
                system.set_display_mode({"scale": 4})
            entry = undo_journal.pending()[0]
            self.assertEqual(entry["kind"], "display_mode")
            system.restore_display_mode(entry["data"])
            self.assertEqual((state["currentModeId"], state["scale"]), ("2", 1.5))

    def test_the_display_list_gives_the_refresh_rate_of_the_mode_in_use(self):
        first = {**OUTPUT, "priority": 1, "size": {"width": 1920, "height": 1080}}
        second = {**OUTPUT, "name": "DP-2", "priority": 2, "currentModeId": "9", "scale": 1,
                  "size": {"width": 2560, "height": 1440},
                  "modes": [{"id": "9", "size": {"width": 2560, "height": 1440}, "refreshRate": 143.981}]}
        unknown = {**first, "name": "DP-3", "priority": 3, "currentModeId": "missing"}
        with mock.patch.object(system, "_outputs", return_value=[first, second, unknown]):
            listed = system.list_displays({}).splitlines()
        self.assertEqual(listed[0], "HDMI-A-1: on, 1920x1080, 120 Hz, scale 1.5, primary")
        self.assertEqual(listed[1], "DP-2: on, 2560x1440, 144 Hz, scale 1")
        self.assertNotIn("Hz", listed[2])  # a mode the display does not list is not guessed

    def test_the_global_theme_is_found_by_its_name(self):
        ran = []

        def checked(command):
            ran.append(command)
            return "org.kde.breeze.desktop\norg.kde.breezedark.desktop\n" if command[-1] == "--list" else ""

        with mock.patch.object(appearance, "run_checked", checked), \
                mock.patch.object(appearance, "run_command", return_value={"ok": True, "stdout": "org.kde.breeze.desktop\n"}), \
                mock.patch.object(appearance.shutil, "which", return_value="/usr/bin/kreadconfig6"):
            self.assertEqual(appearance.set_theme({"kind": "global", "name": "Breeze Dark"}),
                             "The global theme is now org.kde.breezedark.desktop.")
        self.assertEqual(ran[-1], ["plasma-apply-lookandfeel", "--apply", "org.kde.breezedark.desktop"])
        self.assertEqual(undo_journal.pending()[0]["data"], {"kind": "global", "name": "org.kde.breeze.desktop"})


class ReadSettingTest(unittest.TestCase):
    def test_reading_a_kde_setting_never_passes_a_null_byte(self):
        config = FakeConfig()
        config.values[("kdeglobals", "KDE", "SingleClick")] = "true"
        with mock.patch.object(system, "run_command", config), mock.patch.object(system.shutil, "which", return_value="/x"):
            self.assertEqual(system.read_kde_value("kdeglobals", "KDE", "SingleClick"), "true")
            self.assertIsNone(system.read_kde_value("kdeglobals", "KDE", "Missing"))


if __name__ == "__main__":
    unittest.main()
