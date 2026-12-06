"""Tests for the power, appearance, device and default-application tools.

Every program and DBus call is replaced by a recorder, so nothing on the
machine changes: the tests check argument validation, how each tool reads
the programs' output, what it would run, and the undo entries it records.
The drive tests check the safety rule that a drive mounted by the system
(outside the desktop's media folders) is never unmounted or ejected.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import undo_journal  # noqa: E402
from happy_bot.tools import appearance, defaults, devices, power, undo  # noqa: E402
from happy_bot.tools.registry import ToolFailure  # noqa: E402


class Recorder:
    """Stands in for ``run_checked``: records commands and answers from a table of outputs."""

    def __init__(self, outputs: dict[str, str] | None = None) -> None:
        self.commands: list[list[str]] = []
        self.outputs = outputs or {}

    def __call__(self, command, timeout=20.0):
        self.commands.append(command)
        for prefix, output in self.outputs.items():
            if " ".join(command).startswith(prefix):
                return output
        return ""


def clear_journal() -> None:
    path = Path(os.environ["XDG_RUNTIME_DIR"]) / "happy-bot" / "undo.jsonl"
    if path.exists():
        path.unlink()


class PowerTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_journal()
        self.dbus_calls = []
        self.brightness = 40

        def call(service, path, interface, method, signature="", arguments=()):
            self.dbus_calls.append((method, arguments))
            if method == "brightnessMax":
                return (200,)
            if method == "brightness":
                return (self.brightness,)
            if method == "Inhibit":
                return (7,)
            return ()

        patcher = mock.patch.object(power.session_dbus, "call", side_effect=call)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_brightness_is_in_percent_and_undoable(self) -> None:
        self.assertEqual(power.get_brightness({}), "Screen brightness 20%.")
        power.set_brightness({"percent": 75})
        self.assertIn(("setBrightness", (150,)), self.dbus_calls)
        self.assertEqual(undo_journal.pending()[0]["data"], {"percent": 20})
        with self.assertRaisesRegex(ToolFailure, "from 1 to 100"):
            power.set_brightness({"percent": 0})

    def test_do_not_disturb_holds_and_releases_the_inhibition(self) -> None:
        self.assertIn("30 minutes", power.do_not_disturb({"minutes": 30}))
        self.assertEqual(power._dnd["cookie"], 7)
        self.assertIn("off", power.do_not_disturb({"minutes": 0}))
        self.assertIn(("UnInhibit", (7,)), self.dbus_calls)
        self.assertIsNone(power._dnd["timer"])
        with self.assertRaisesRegex(ToolFailure, "'minutes'"):
            power.do_not_disturb({"minutes": 5000})

    def test_power_profile_and_battery(self) -> None:
        recorder = Recorder({"powerprofilesctl get": "balanced", "powerprofilesctl list": "  performance:\n* balanced:\n  power-saver:\n",
                             "upower -e": "/org/freedesktop/UPower/devices/battery_BAT0",
                             "upower -i": "  model: 5B10\n  state: discharging\n  percentage: 64%\n  capacity: 91%\n  time to empty: 3.2 hours"})
        with mock.patch.object(power, "run_checked", recorder):
            self.assertIn("Available: performance, balanced, power-saver", power.get_power_profile({}))
            power.set_power_profile({"profile": "power-saver"})
            self.assertEqual(undo_journal.pending()[0]["data"], {"profile": "balanced"})
            self.assertEqual(power.battery_status({}), "5B10: 64%, discharging, health 91%, 3.2 hours left")
        with self.assertRaisesRegex(ToolFailure, "'profile'"):
            power.set_power_profile({"profile": "turbo"})


class AppearanceTests(unittest.TestCase):
    CURSORS = (" * Breeze Dark [breeze_cursors] (Current theme for this Plasma session)\n"
               " * Capitaine Cursors [capitaine-cursors]\n")

    def setUp(self) -> None:
        clear_journal()

    def test_icon_theme_display_name_resolves_to_its_installed_id(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for ident, metadata in (("paper-birch", "Name=PaperBirch\nDirectories=16/apps"),
                                    ("cursor-only", "Name=Cursor")):
                folder = root / "icons" / ident
                folder.mkdir(parents=True)
                (folder / "index.theme").write_text("[Icon Theme]\n" + metadata)
            env = {"HOME": directory, "XDG_DATA_HOME": directory, "XDG_DATA_DIRS": directory}
            with mock.patch.dict(os.environ, env), mock.patch.object(appearance, "run_command",
                    return_value={"stdout": "paper-birch"}), mock.patch.object(
                    appearance, "ICON_CHANGER_PATHS", (str(root),)), mock.patch.object(appearance, "run_checked") as run:
                self.assertEqual(appearance.list_themes({"kind": "icons"}), "Icon themes: PaperBirch (current)")
                appearance.set_theme({"kind": "icons", "name": "PaperBirch"})
                run.assert_called_once_with([str(root), "paper-birch"])

    def test_cursor_only_lookup_reads_description_from_selected_theme_path(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "contrast"
            root.mkdir()
            (root / "index.theme").write_text("[Icon Theme]\nComment=High contrast pointers\n")
            with mock.patch.dict(os.environ, {"XCURSOR_PATH": folder}), mock.patch.object(
                    appearance, "_themes", return_value=([("Contrast", "contrast")], "contrast")) as read:
                self.assertIn("Contrast: High contrast pointers", appearance.list_themes({"kind": "cursor"}))
                read.assert_called_once_with("cursor")

    def test_theme_lists_are_read_and_switching_is_undoable(self) -> None:
        recorder = Recorder({"plasma-apply-cursortheme --list-themes": self.CURSORS,
                             "plasma-apply-desktoptheme --list-themes": " * default (current theme for this Plasma session)\n * breeze-dark\n"})
        with mock.patch.object(appearance, "run_checked", recorder):
            self.assertIn("Breeze Dark (current), Capitaine Cursors", appearance.list_themes({}))
            appearance.set_theme({"kind": "cursor", "name": "capitaine cursors"})
            self.assertEqual(recorder.commands[-1], ["plasma-apply-cursortheme", "capitaine-cursors"])
            with self.assertRaisesRegex(ToolFailure, "no plasma theme"):
                appearance.set_theme({"kind": "plasma", "name": "neon"})
        undo_commands = []
        with mock.patch.object(undo, "_run", side_effect=lambda command, timeout=30.0: undo_commands.append(command)):
            undo.undo_change({})
        self.assertEqual(undo_commands, [["plasma-apply-cursortheme", "breeze_cursors"]])

    def test_wallpaper_needs_an_existing_image(self) -> None:
        with self.assertRaisesRegex(ToolFailure, "not an image file"):
            appearance.set_wallpaper({"image": "/nonexistent.png"})
        with self.assertRaisesRegex(ToolFailure, "either 'image'"):
            appearance.set_wallpaper({})
        with self.assertRaisesRegex(ToolFailure, "either 'image'"):
            appearance.set_wallpaper({"image": "/a.png", "folder": "/tmp"})

    def test_a_folder_becomes_a_slideshow_that_is_checked_and_can_be_undone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "sub").mkdir()
            Path(tmp, "sub", "sky.JPG").write_bytes(b"x")
            Path(tmp, "empty").mkdir()
            previous = Path(tmp, "old.png")
            previous.write_bytes(b"x")
            scripts = []

            def evaluate(script):
                scripts.append(script)
                if script.startswith("var d = desktops()[0]"):
                    return json.dumps({"plugin": "org.kde.image", "image": f"file://{previous}",
                                       "folders": "", "interval": ""})
                return "org.kde.slideshow,org.kde.slideshow"

            with mock.patch.object(appearance, "_evaluate", side_effect=evaluate):
                with self.assertRaisesRegex(ToolFailure, "no pictures"):
                    appearance.set_wallpaper({"folder": str(Path(tmp, "empty"))})
                self.assertIn("changing every 2 minutes",
                              appearance.set_wallpaper({"folder": tmp, "interval_minutes": 2}))
            self.assertIn(json.dumps(tmp), scripts[-1])
            self.assertIn("var interval = 120;", scripts[-1])
            self.assertEqual(undo_journal.pending()[0]["data"], {"image": str(previous)})

            # The desktop not switching is a failure, not a success.
            with mock.patch.object(appearance, "_evaluate", side_effect=lambda script: "org.kde.image"):
                with self.assertRaisesRegex(ToolFailure, "did not switch"):
                    appearance.apply_slideshow([tmp], None)

            # Undoing a change made from a slideshow brings the slideshow back.
            undo_journal.record("wallpaper", "Changed the wallpaper", {"slideshow": [tmp], "interval": 600})
            with mock.patch.object(appearance, "apply_slideshow") as apply:
                undo.undo_change({})
            apply.assert_called_once_with([tmp], 600)
        with self.assertRaisesRegex(ToolFailure, "'color'"):
            appearance.set_accent_color({"color": "rgb(1,2,3); rm"})

    def test_keyboard_layout_is_chosen_from_the_configured_ones(self) -> None:
        calls = []

        def call(service, path, interface, method, signature="", arguments=()):
            calls.append((method, arguments))
            return ([("us", "", "English (US)"), ("de", "", "German")],) if method == "getLayoutsList" else (0,)

        with mock.patch.object(appearance.session_dbus, "call", side_effect=call):
            self.assertIn("German [de]", appearance.keyboard_layouts({}))
            self.assertEqual(appearance.set_keyboard_layout({"layout": "german"}), "Keyboard layout switched to German.")
            self.assertIn(("setLayout", (1,)), calls)
            with self.assertRaisesRegex(ToolFailure, "not one of the configured layouts"):
                appearance.set_keyboard_layout({"layout": "fr"})


class DriveTests(unittest.TestCase):
    LSBLK = json.dumps({"blockdevices": [
        {"name": "sda", "path": "/dev/sda", "tran": "usb", "rm": False, "hotplug": True, "type": "disk", "size": "7T",
         "mountpoints": [None], "children": [
             {"name": "sda1", "path": "/dev/sda1", "label": "data", "rm": False, "hotplug": True, "type": "part",
              "fstype": "btrfs", "size": "7T", "mountpoints": ["/srv/data"]}]},
        {"name": "sdb", "path": "/dev/sdb", "tran": "usb", "rm": True, "hotplug": True, "type": "disk", "size": "32G",
         "mountpoints": [None], "children": [
             {"name": "sdb1", "path": "/dev/sdb1", "label": "STICK", "rm": True, "hotplug": True, "type": "part",
              "fstype": "vfat", "size": "32G", "mountpoints": ["/run/media/alice/STICK"]}]},
        {"name": "nvme0n1", "path": "/dev/nvme0n1", "tran": "nvme", "rm": False, "hotplug": False, "type": "disk",
         "size": "2T", "mountpoints": [None], "children": [
             {"name": "nvme0n1p2", "path": "/dev/nvme0n1p2", "type": "part", "fstype": "btrfs", "size": "2T",
              "mountpoints": ["/"]}]},
    ]})

    def test_system_mounted_and_internal_drives_are_refused_and_media_ejected(self) -> None:
        recorder = Recorder({"lsblk": self.LSBLK})
        with mock.patch.object(devices, "run_checked", recorder):
            with self.assertRaisesRegex(ToolFailure, "part of the system's setup .*/srv/data"):
                devices.drive_action({"action": "eject", "drive": "/dev/sda1"})
            with self.assertRaisesRegex(ToolFailure, "internal drive"):
                devices.drive_action({"action": "unmount", "drive": "/dev/nvme0n1p2"})
            self.assertEqual({command[0] for command in recorder.commands}, {"lsblk"})  # nothing was run
            self.assertIn("can be unplugged", devices.drive_action({"action": "eject", "drive": "STICK"}))
        self.assertEqual(recorder.commands[-2:], [["udisksctl", "unmount", "-b", "/dev/sdb1"],
                                                   ["udisksctl", "power-off", "-b", "/dev/sdb"]])

    def test_bluetooth_devices_report_pairing_and_available_battery(self) -> None:
        headphones = "00:11:22:33:44:55"
        keyboard = "AA:BB:CC:DD:EE:FF"
        recorder = Recorder({
            "bluetoothctl devices Connected": f"Device {keyboard} Keyboard",
            "bluetoothctl devices": f"Device {headphones} Headphones\nDevice {keyboard} Keyboard",
            f"bluetoothctl info {headphones}": "\tPaired: yes\n\tBattery Percentage: 0x1f (31)",
            f"bluetoothctl info {keyboard}": "\tPaired: yes",
        })
        with mock.patch.object(devices, "run_checked", recorder):
            self.assertEqual(devices.bluetooth_devices({}),
                             "Headphones: paired, disconnected, battery 31%\nKeyboard: paired, connected")

    def test_temperature_tool_reports_configured_limits_separately(self) -> None:
        health = {"sampled": True, "sensors": [
            {"device": "Atlas SSD", "display_name": "Drive temperature", "unit": "°C",
             "mode": "custom", "value": 62.5, "low": None, "high": 78, "critical": 85},
            {"device": "Board", "display_name": "Aux", "unit": "°C", "mode": "ignore"},
        ]}
        tool = next(t for t in devices.device_tools(lambda: health) if t.name == "temperatures")
        self.assertEqual(tool.handler({}),
                         "Atlas SSD / Drive temperature: current 62.5°C, warning threshold 78°C, "
                         "critical threshold 85°C\nBoard / Aux: ignored")

    def test_temperatures_are_summarised(self) -> None:
        sensors = json.dumps({"k10temp-pci-00c3": {"Adapter": "PCI", "Tctl": {"temp1_input": 61.5}},
                              "nvme-pci-0100": {"Composite": {"temp1_input": 40.0, "temp1_max": 80.0}}})
        with mock.patch.object(devices, "run_checked", Recorder({"sensors": sensors})):
            self.assertEqual(devices.temperatures({}), "k10temp: Tctl 62°C\nnvme: Composite 40°C")


class DefaultsTests(unittest.TestCase):
    APPS = [{"id": "firefox.desktop", "name": "Firefox", "generic": "Web Browser", "keywords": "", "comment": "",
             "path": "/usr/share/applications/firefox.desktop"}]

    def test_default_application_uses_mime_types(self) -> None:
        recorder = Recorder()
        with mock.patch.object(defaults, "run_checked", recorder), \
                mock.patch.object(defaults, "installed_applications", return_value=self.APPS):
            self.assertEqual(defaults.set_default_application({"kind": "browser", "application": "firefox"}),
                             "Firefox now opens browser.")
        self.assertEqual(recorder.commands[0][:3], ["xdg-mime", "default", "firefox.desktop"])
        self.assertIn("x-scheme-handler/https", recorder.commands[0])
        with self.assertRaisesRegex(ToolFailure, "'kind'"):
            defaults.set_default_application({"kind": "spaceships", "application": "firefox"})

    def test_autostart_entries_are_added_listed_and_removed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
            source = Path(tmp) / "firefox.desktop"
            source.write_text("[Desktop Entry]\nName=Firefox\nExec=firefox\n")
            apps = [dict(self.APPS[0], path=str(source))]
            with mock.patch.object(defaults, "installed_applications", return_value=apps):
                self.assertIn("will start at login", defaults.add_autostart({"application": "Firefox"}))
            self.assertIn("Firefox [firefox.desktop]", defaults.list_autostart({}))
            recorder = Recorder()
            with mock.patch.object(defaults, "run_checked", recorder):
                defaults.remove_autostart({"entry": "firefox"})
            self.assertEqual(recorder.commands[0][:3], ["gio", "trash", "--"])


if __name__ == "__main__":
    unittest.main()
