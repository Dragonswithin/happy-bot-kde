"""The panel tools (src/happy_bot/tools/panels.py) against a fake Plasma shell: listing panels, changing one through
the shell's scripting interface, the read-back that turns a change Plasma did not apply into a failure, checked
values only in the script, and picking a panel when there are several. Nothing reaches the real desktop."""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot.tools import panels  # noqa: E402
from happy_bot.tools.registry import ToolFailure  # noqa: E402


class FakeShell:
    """Answers the read script with its panels and applies ``p.key = value;`` assignments (unless ``stuck``)."""

    def __init__(self, found: list[dict], stuck: set[str] = frozenset()) -> None:
        self.panels = found
        self.stuck = stuck
        self.scripts: list[str] = []

    def __call__(self, script: str) -> str:
        self.scripts.append(script)
        if script == panels._READ:
            return json.dumps(self.panels)
        target = int(re.search(r"p\.id == (\d+)", script).group(1))
        for key, value in re.findall(r"p\.(\w+) = ([^;]+);", script):
            if key not in self.stuck:
                next(p for p in self.panels if p["id"] == target)[key] = json.loads(value)
        return ""


def panel(panel_id: int, **values) -> dict:
    return {"id": panel_id, "screen": 0, "location": "left", "alignment": "center", "height": 46, "floating": True,
            "hiding": "none", "lengthMode": "fill", "widgets": 8, **values}


class PanelToolTests(unittest.TestCase):
    def test_moving_the_only_panel_is_applied_and_read_back(self):
        shell = FakeShell([panel(218)])
        with mock.patch.object(panels, "_evaluate", shell):
            self.assertIn("panel 218 on screen 0: left edge", panels.list_panels({}))
            result = panels.change_panel({"location": "bottom", "floating": False})
        self.assertIn("bottom edge", result)
        self.assertIn("not floating", result)
        self.assertIn('p.location = "bottom";', shell.scripts[2])  # after list_panels' and change_panel's reads

    def test_a_change_plasma_did_not_apply_is_a_failure_not_a_success(self):
        shell = FakeShell([panel(218)], stuck={"location"})
        with mock.patch.object(panels, "_evaluate", shell), mock.patch.object(panels.time, "sleep"):
            with self.assertRaisesRegex(ToolFailure, "did not apply all of it: location is 'left', not 'bottom'"):
                panels.change_panel({"location": "bottom"})

    def test_only_checked_values_reach_the_script(self):
        shell = FakeShell([panel(218)])
        with mock.patch.object(panels, "_evaluate", shell):
            for bad in ({"location": "bottom'; killAll(); '"}, {"location": 8}, {"height": 5000}, {"height": True},
                        {"floating": "yes"}, {"hiding": "sometimes"}, {}):
                with self.subTest(bad=bad), self.assertRaises(ToolFailure):
                    panels.change_panel(bad)
        self.assertEqual(shell.scripts, [panels._READ] * 7)  # nothing was ever changed

    def test_several_panels_need_an_id(self):
        shell = FakeShell([panel(218), panel(300, location="top")])
        with mock.patch.object(panels, "_evaluate", shell):
            with self.assertRaisesRegex(ToolFailure, "several panels"):
                panels.change_panel({"location": "bottom"})
            with self.assertRaisesRegex(ToolFailure, "no panel 9"):
                panels.change_panel({"panel": "9", "location": "bottom"})
            self.assertIn("panel 300", panels.change_panel({"panel": "300", "alignment": "left"}))
        self.assertEqual(shell.panels[0]["alignment"], "center")  # the other panel is untouched

    def test_the_tools_are_a_read_and_a_change(self):
        tools = {tool.name: tool for tool in panels.panel_tools()}
        self.assertEqual((tools["list_panels"].risk, tools["change_panel"].risk), ("read", "change"))
        self.assertIn("Never edit Plasma's configuration files", tools["change_panel"].description)


if __name__ == "__main__":
    unittest.main()
