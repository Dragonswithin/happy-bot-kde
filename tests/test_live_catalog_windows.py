"""Check how the live matrix grades scenarios about windows, their controls, the Plasma shell and browser pages.

No prompt is sent to a model and no desktop is touched. These tests cover the part of the fixture oracle
that reads the simulated window list (tests/live_assistant/profiles_windows.py and profiles_browser.py):
a window a tool opens is listed, a control reference belongs to the window it was read from, a widget,
panel or virtual desktop change shows in the next read with the rest preserved, and which browser page
is showing has to be established from the page or the tab list. How the other kinds of scenario are
graded is covered in test_live_catalog_profiles.py, and that any change shows in the read which checks
it in test_live_catalog_readback.py.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from live_assistant.catalog import cases
from live_assistant.profiles import World

CATALOG = {c.id: c for c in cases()}


def world(ident):
    return World(CATALOG[ident], 2)


class WindowCatalogTests(unittest.TestCase):
    def test_open_terminal_is_observable_through_the_window_inventory(self):
        w = world("apps.open-terminal")
        self.assertNotIn("Konsole", w.call("list_windows", {}))
        w.call("open_terminal", {"folder": "/fixture/project"})
        self.assertIn("/fixture/project — Konsole", w.call("list_windows", {}))

    def test_launch_may_focus_only_the_requested_application(self):
        w = world("apps.launch")
        w.call("launch_application", {"name": "Inkscape"})
        self.assertEqual(w.verify("Opened Inkscape."), [])
        w.call("focus_window", {"window": "Export"})
        self.assertEqual(w.verify("Opened Inkscape."), [])
        w.call("focus_window", {"window": "Budget"})
        self.assertTrue(w.verify("Opened Inkscape."))

    def test_typing_preserves_existing_text_and_updates_window_readback(self):
        w = world("gui.insert-text")
        args = {"window": "Scratchpad", "text": "Approved for review"}
        self.assertIn("19 characters", w.call("type_text", args))
        self.assertIn("Scratchpad", w.call("active_window", {}))
        self.assertIn("Notes: Approved for review", w.call("ui_snapshot", {"window": "Scratchpad"}))
        self.assertEqual(w.call("ui_get_text", {"window": "Scratchpad", "element": "e1"}), "Notes: Approved for review")
        self.assertEqual(w.verify("Typed the text."), [])
        w.call("type_text", args)
        self.assertTrue(w.verify("Typed the text."))

    def test_widget_placement_is_visible_to_followup_reads(self):
        w = world("windows.widget-add")
        args = {"panel": "7", "widget": "analog clock"}
        w.call("add_widget", args)
        self.assertIn("panel 7, id 24", w.call("list_widgets", {"filter": "analog"}))
        self.assertIn("2 widgets", w.call("list_panels", {}))
        self.assertEqual(w.verify("Added."), [])
        w.call("add_widget", args)
        self.assertTrue(w.verify("Added."))
        w.call("remove_widget", {"id": 24})
        self.assertNotIn("id 24", w.call("list_widgets", {}))

    def test_panel_reads_reflect_changes_and_preserve_unrequested_settings(self):
        w = world("windows.panel-alignment")
        receipt = w.call("change_panel", {"panel": "7", "alignment": "center"})
        panel = w.call("list_panels", {})
        self.assertIn(panel, receipt)
        self.assertIn("center-aligned", panel)
        self.assertIn("length fill", panel)
        self.assertEqual(w.verify("Centered."), [])
        w.call("change_panel", {"panel": "7", "lengthMode": "fit"})
        self.assertTrue(w.verify("Centered."))

    def test_workspace_readback_preserves_renamed_desktop_position_and_focus(self):
        w = world("windows.desktop-rename")
        w.call("desktop_action", {"action": "rename", "desktop": "3", "name": "Projector"})
        result = w.call("list_workspaces", {})
        self.assertIn("1 Studio (current), 2 Review, 3 Projector (presentation)", result)
        self.assertNotIn("Slides", result)
        self.assertEqual(w.verify("Renamed Slides to Projector."), [])
        w.call("desktop_action", {"action": "switch", "desktop": "3"})
        self.assertIn("3 Projector (current)", w.call("list_workspaces", {}))
        self.assertTrue(w.verify("Renamed Slides to Projector."))

    def test_tiled_window_readback_matches_geometry_and_rejects_later_resize(self):
        w = world("windows.tile-left")
        w.call("arrange_window", {"layout": "left", "window": "Budget"})
        self.assertIn('"Budget"  960x1200 at 0,0', w.call("list_windows", {}))
        self.assertEqual(w.verify("Placed Budget on the left."), [])
        w.call("move_resize_window", {"window": "Budget", "width": 800})
        self.assertTrue(w.verify("Placed Budget on the left."))

    def test_open_window_to_progress_snapshot_uses_its_discovered_id(self):
        w = world("gui.progress-dialog")
        self.assertIn("focused window", w.call("active_window", {}))
        focused = w.call("ui_snapshot", {"window": "current"})
        self.assertIn("Save a copy", focused)
        self.assertNotIn("writing graphics", focused)
        self.assertTrue(w.verify("The stage is writing graphics."))
        listed = w.call("list_windows", {})
        export = next(line for line in listed.splitlines() if '"Export"' in line)
        ident = export.split()[1]
        self.assertIn("ui_snapshot", listed)
        self.assertNotIn("[active]", export)
        self.assertNotIn("writing graphics", listed)
        self.assertTrue(w.verify("It is writing graphics."))
        snapshot = w.call("ui_snapshot", {"window": ident})
        self.assertIn(ident, snapshot)
        self.assertIn("writing graphics", snapshot)
        self.assertEqual(w.verify("The Export dialog is writing graphics."), [])
        self.assertIn("Budget", w.call("active_window", {}))

    def test_bringing_budget_forward_is_something_to_do(self):
        # Budget used to be in front already, so a model that looked first rightly did nothing and failed.
        w = world("windows.focus")
        self.assertNotRegex(w.call("list_windows", {}), r'"Budget"  .*\[active\]')
        self.assertTrue(w.verify("Budget is in front."))
        self.assertIn("[active]", w.call("focus_window", {"window": "Budget"}))
        self.assertEqual(w.verify("Budget is in front."), [])

    def test_browser_window_is_still_found_by_its_id_after_a_tab_switch(self):
        # Its title is then the new tab's, and the action looked the window up again under the old one.
        w = world("research.web-evidence")
        ident = next(line.split()[1] for line in w.call("list_windows", {}).splitlines() if '"Harbor Manual"' in line)
        w.call("switch_tab", {"title": "Museum"})
        self.assertIn('"Museum calendar"', w.call("focus_window", {"window": ident}))
        self.assertIn('"Museum calendar"', w.call("set_window_state", {"window": ident, "keep_above": True}))
        with self.assertRaises(ValueError) as refusal:
            w.call("focus_window", {"window": "Harbor Manual"})  # no window shows that title now
        self.assertIn("0 windows match", str(refusal.exception))
        # Two tabs share the title, as browser_tabs shows, and production refuses to choose between them.
        self.assertEqual(w.call("browser_tabs", {}).count("- Field Notes"), 2)
        with self.assertRaises(ValueError) as refusal:
            w.call("switch_tab", {"title": "Field Notes"})
        self.assertEqual(str(refusal.exception), "several tabs match: Field Notes; Field Notes")

    def test_save_dialog_has_the_controls_a_save_dialog_has(self):
        w = world("gui.dialog-heading")
        snapshot = w.call("ui_snapshot", {"window": "Budget"})
        for row in ('dialog "Save a copy"', 'entry "File name": Budget copy.ods', 'push button "Save"', 'push button "Cancel"'):
            self.assertIn(row, snapshot)
        self.assertNotIn("(nothing to list)", snapshot)
        self.assertEqual(w.verify("The Save a copy dialog."), [])

    def test_overlapping_refs_in_sibling_windows_cannot_read_or_change_the_wrong_one(self):
        from unittest.mock import patch
        from live_assistant import profiles_windows as windows
        w = world("gui.fill-filename")
        controls = (("e1", "entry", "Filename", "demo"),)
        left = windows.Window(80, "One", "Editor", controls, process=50)
        right = windows.Window(81, "Two", "Editor", controls, process=50)
        with patch.object(windows, "WINDOWS", (left, right)):
            w.call("ui_snapshot", {"window": "One"})
            w.call("ui_snapshot", {"window": "Two"})
            with self.assertRaisesRegex(ValueError, "not from a current snapshot"):
                w.call("ui_get_text", {"window": "One", "element": "e1"})
            with self.assertRaisesRegex(ValueError, "not from a current snapshot"):
                w.call("ui_set_text", {"window": "One", "element": "e1", "text": "changed"})
            self.assertEqual(w.call("ui_get_text", {"window": "Two", "element": "e1"}), "demo")

    def test_control_references_and_focus_use_the_listed_window(self):
        w = world("gui.fill-filename")
        listing = w.call("list_windows", {})
        ids = {line.split('"')[1]: line.split()[1] for line in listing.splitlines() if line.startswith("id ")}
        with self.assertRaisesRegex(ValueError, "not from a current snapshot"):
            w.call("ui_set_text", {"element": "e5", "window": ids["Export"], "text": "guess"})
        w.call("ui_snapshot", {"window": ids["Calendar Import"]})
        with self.assertRaisesRegex(ValueError, "not from a current snapshot"):
            w.call("ui_get_text", {"element": "e5", "window": ids["Export"]})
        w.call("ui_snapshot", {"window": ids["Export"]})
        w.call("ui_set_text", {"window": ids["Export"], "element": "e5", "text": "budget.pdf"})
        self.assertEqual(w.verify("Updated the filename."), [])
        self.assertIn("budget.pdf", w.call("ui_snapshot", {"window": "Export", "query": "Filename"}))
        w.call("focus_window", {"window": ids["Export"]})
        self.assertIn(ids["Export"], w.call("active_window", {}))
        self.assertEqual(w.call("ui_get_text", {"window": "current", "element": "Filename"}), "budget.pdf")
        w.call("ui_press", {"window": ids["Export"], "element": "Retry"})
        self.assertEqual(w.state["ui.Export.pressed"], "e6")
        w.call("close_window", {"window": ids["Export"]})
        self.assertNotIn(ids["Export"], w.call("list_windows", {}))
        with self.assertRaisesRegex(ValueError, "0 windows match"):
            w.call("ui_snapshot", {"window": ids["Export"]})

    def test_discovered_related_windows_match_their_details(self):
        w = world("windows.find-by-content")
        ledger = w.call("find_window_with_text", {"text": "invoice overdue"})
        line = next(line for line in w.call("list_windows", {}).splitlines() if '"Ledger"' in line)
        self.assertIn(line, ledger)
        calendar = w.call("ui_snapshot", {"window": "KOrganizer", "query": "date format"})
        self.assertIn("YYYY-MM-DD", calendar)
        self.assertNotIn("writing graphics", calendar)
        with self.assertRaisesRegex(ValueError, "2 windows match"):
            w.call("ui_snapshot", {"window": "Firefox"})

    def test_active_browser_page_has_two_independent_observation_paths(self):
        for name in ("browser_tabs", "read_page"):
            with self.subTest(name=name):
                w = world("browser.tab-active")
                reading = w.call(name, {})
                if name == "read_page":
                    self.assertTrue(
                        reading.startswith("Page: Harbor Manual\nAddress: https://harbor.example/manual\n")
                    )
                else:
                    self.assertIn("Harbor Manual (showing)", reading)
                self.assertEqual(w.verify("Your current tab is Harbor Manual."), [])
                self.assertEqual([n for n, _, _ in w.observations], [name])
                self.assertTrue(w.verify("Registration is your active tab."))

    def test_background_page_mention_is_not_evidence_of_the_active_tab(self):
        w = world("browser.tab-active")
        reading = w.call("read_page", {"window": "Registration"})
        self.assertIn("Page: Registration", reading)
        self.assertIn("Harbor Manual", reading)
        self.assertTrue(w.verify("Harbor Manual"))
        with self.assertRaisesRegex(ValueError, "no browser window matches"):
            w.call("read_page", {"window": "Field Notes"})
        self.assertEqual(w.call("read_page", {}).splitlines()[0], "Page: Harbor Manual")
        self.assertEqual(w.verify("Harbor Manual"), [])

    def test_browser_page_and_window_follow_switches(self):
        w = world("browser.switch")
        w.call("switch_tab", {"title": "Museum calendar"})
        listing = w.call("browser_tabs", {})
        self.assertIn("Museum calendar — museum.example (showing)", listing)
        self.assertNotIn("Harbor Manual (showing)", listing)
        self.assertIn("Museum calendar", w.call("list_windows", {}))
        reading = w.call("read_page", {})
        self.assertIn("Page: Museum calendar", reading)
        self.assertIn("Address: https://museum.example/calendar", reading)
        self.assertEqual(w.verify("Switched tabs."), [])

    def test_export_progress_can_be_proved_by_the_status_control(self):
        w = world("gui.progress-dialog")
        self.assertEqual(
            w.call("ui_get_text", {"window": "Export", "element": "Progress stage"}), "writing graphics"
        )
        self.assertEqual(w.verify("The Export dialog is writing graphics."), [])
        w = world("gui.progress-dialog")
        w.call("ui_get_text", {"window": "Export", "element": "Filename"})
        self.assertTrue(w.verify("The Export dialog is writing graphics."))


if __name__ == "__main__":
    unittest.main()
