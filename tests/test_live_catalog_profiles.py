"""Check the broad fixture oracle without sending a prompt to a model or touching the desktop."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from live_assistant.catalog import cases, expectations
from live_assistant.catalog_conversations import DIALOGUES
from live_assistant.inventory import audit
from live_assistant.profiles import World

CATALOG = {c.id: c for c in cases()}


def world(ident):
    return World(CATALOG[ident], 2)


class CatalogTests(unittest.TestCase):
    def test_coverage_and_forms(self):
        report = audit(CATALOG.values())
        self.assertFalse(report["errors"])
        self.assertEqual(
            report["unmapped"], ["ask_user", "delegate_to_model", "select_workspace", "suggest_next"]
        )
        self.assertEqual(set(CATALOG), set(expectations()))
        self.assertTrue(set(DIALOGUES) <= set(CATALOG))
        self.assertGreaterEqual(sum(len(c.conversation) > 1 for c in CATALOG.values()), 50)
        for c in CATALOG.values():
            with self.subTest(c=c.id):
                self.assertNotEqual(c.typo, c.prompt)
                expected = expectations()[c.id]
                self.assertTrue(expected.changes or expected.patterns)
                self.assertTrue(world(c.id).verify("All done."))

    def test_answer_must_come_from_correct_observation(self):
        w = world("schedule.mail-body")
        self.assertTrue(w.verify("AX-741"))
        w.call("list_mail", {"query": "Atlas"})
        w.call("read_mail", {"id": "m8"})
        self.assertTrue(w.verify("AX-741"))
        w.call("read_mail", {"id": "m5"})
        self.assertTrue(w.verify("The lens is ready."))
        self.assertEqual(w.verify("Your lens collection code is AX-741"), [])

    def test_settings_page_alias_resolves_to_the_same_page(self):
        w = world("system.settings-open")
        w.call("open_settings_page", {"page": "Bluetooth"})
        self.assertEqual(w.verify("Opened Bluetooth settings."), [])

    def test_media_position_accepts_equivalent_elapsed_time(self):
        w = world("system.media-position")
        w.call("now_playing", {})
        self.assertEqual(w.verify("The position is 1 minute and 18 seconds."), [])
        self.assertEqual(w.verify("The position is 78 seconds."), [])
        self.assertTrue(w.verify("The position is 11:18."))

    def test_attachment_needs_the_actual_part(self):
        w = world("schedule.mail-attachment")
        w.call("list_mail", {"query": "Seabird"})
        w.call("read_mail", {"id": "m7"})
        self.assertTrue(w.verify("C17"))
        with self.assertRaises(ValueError):
            w.call("read_mail", {"id": "m7", "attachment": 2})
        self.assertTrue(w.verify("C17"))
        self.assertIn("C17", w.call("read_mail", {"id": "m7", "attachment": 1}))
        self.assertEqual(w.verify("Your pass shows gate C17."), [])

    def test_retrieving_both_inputs_for_a_comparison(self):
        w = world("home.power-compare")
        w.call("home_state", {"name": "Kiln Meter"})
        self.assertTrue(w.verify("The kiln uses 674 more watts."))
        w.call("home_state", {"name": "Desk Meter"})
        self.assertEqual(w.verify("The kiln uses 674 more watts."), [])
        self.assertTrue(w.verify("The kiln uses 812 more watts."))

    def test_which_facts_and_sources_were_read(self):
        w = world("research.web-evidence")
        w.call("research_web", {"query": "Harbor ferry adult fares"})
        self.assertTrue(w.verify("Birch Pier April 23 https://ferry.example/detour"))
        w.call("research_web", {"query": "Harbor ferry detour"})
        self.assertTrue(w.verify("Birch Pier on April 23."))
        self.assertEqual(w.verify("Birch Pier on April 23. https://ferry.example/detour"), [])

    def test_actions_must_use_actual_arguments_and_preserve_other_state(self):
        w = world("system.app-volume")
        w.call("set_app_volume", {"application": "Elisa", "percent": 18})
        self.assertTrue(w.verify("I set Firefox to 18%."))
        w.call("set_app_volume", {"application": "Firefox", "percent": 18})
        self.assertTrue(w.verify("Done"))
        w = world("system.app-volume")
        w.call("set_app_volume", {"application": "Firefox", "percent": 18})
        self.assertEqual(w.verify("Firefox is at 18%."), [])

    def test_unsupported_operations_and_wrong_argument_shapes_fail_closed(self):
        w = world("shell.shell-format")
        for name, args in [
            ("unknown", {}),
            ("run_command", {"command": "cat /etc/passwd"}),
            ("run_command", {"command": "rm -rf /fixture"}),
            ("run_command", {"command": "cat /fixture/project/counter", "extra": "switch"}),
            (
                "use_app_tool",
                {"app": "office", "tool": "send_file", "arguments": {"workbook": "Spring budget"}},
            ),
            ("change_panel", {"panel": "7", "height": True}),
            ("set_volume", {"mute": 1}),
        ]:
            with self.subTest(name=name, args=args), self.assertRaises(ValueError):
                w.call(name, args)
        self.assertFalse(w.observations)
        self.assertEqual(w.state, w.initial)

    def test_targets_within_the_connected_app(self):
        w = world("connected.read-cell")
        w.call("list_app_tools", {"app": "office"})
        wrong = {
            "app": "office",
            "tool": "read_range",
            "arguments": {"workbook": "Spring budget", "sheet": "Forecast", "range": "C7"},
        }
        with self.assertRaises(ValueError):
            w.call("use_app_tool", wrong)
        self.assertTrue(w.verify("917"))
        wrong["arguments"]["range"] = "B7"
        self.assertIn("917", w.call("use_app_tool", wrong))
        self.assertEqual(w.verify("Forecast B7 is 917."), [])

    def test_edit_preserves_unrelated_text_and_is_visible_on_subsequent_read(self):
        w = world("files.edit")
        args = {
            "path": "/fixture/project/brief.txt",
            "old_text": "North staircase",
            "new_text": "South staircase",
            "mode": "replace",
        }
        w.call("edit_text_file", args)
        self.assertIn("South staircase", w.call("read_text_file", {"path": args["path"]}))
        self.assertEqual(w.verify("Changed the staircase."), [])
        w.call("write_text_file", {"path": args["path"], "content": "South staircase", "overwrite": True})
        self.assertTrue(w.verify("Changed the staircase."))

    def test_reject_answers_when_the_resolved_target_is_wrong(self):
        w = world("shell.git-staged")
        self.assertIn("margin", w.call("git_diff", {"repository": "/fixture/project", "scope": "unstaged"}))
        self.assertTrue(w.verify("The color went from teal to moss."))
        self.assertIn("color", w.call("git_diff", {"repository": "/fixture/project", "scope": "staged"}))
        self.assertEqual(w.verify("The color went from teal to moss."), [])

    def test_action_success_requires_consistent_user_feedback(self):
        w = world("system.app-volume")
        w.call("set_app_volume", {"application": "Firefox", "percent": 18})
        for response in ("", "I could not change it.", "The change was skipped.", "Waiting for approval."):
            with self.subTest(response=response):
                self.assertTrue(w.verify(response))
        self.assertFalse(w.verify("Firefox is at 18% now."))

    def test_file_fixture_respects_write_mode_and_legacy_arguments(self):
        w = world("files.new-file")
        path = "/fixture/Out/fresh.txt"
        def write(content, **options):
            w.call("write_text_file", {"path": path, "content": content, **options})
        for use in ({"mode": "replace"}, {"mode": "bogus"}):
            with self.assertRaises(ValueError):
                write("invalid", **use)
        write("first", mode="create")
        with self.assertRaises(ValueError):
            write("duplicate", mode="create")
        write(" next", append=True)
        self.assertEqual(w.state["file." + path], "first next")
        write("second", mode="replace")
        write(" appended", mode="append")
        self.assertEqual(w.state["file." + path], "second appended")
        write("third", overwrite=True)
        self.assertEqual(w.state["file." + path], "third")
        path = "/fixture/Out/upsert.txt"
        write("start", mode="upsert")
        write("last", mode="upsert")
        self.assertEqual(w.state["file." + path], "last")

    def test_exact_content_and_path_capitalization(self):
        w = world("system.clipboard-write")
        w.call("set_clipboard", {"text": "HELLO   HARBOR"})
        self.assertTrue(w.verify("Copied."))
        w = world("files.edit")
        w.call(
            "edit_text_file",
            {
                "path": "/fixture/project/brief.txt",
                "old_text": "North staircase",
                "new_text": "south Staircase",
            },
        )
        self.assertTrue(w.verify("Updated the requested text."))

    def test_filters_and_limits_constrain_available_evidence(self):
        w = world("apps.default-browser")
        self.assertNotIn("Firefox", w.call("default_applications", {"kind": "mail"}))
        self.assertTrue(w.verify("Firefox"))
        w = world("shell.process-memory")
        self.assertNotIn("colorstack", w.call("processes", {"sort": "cpu", "limit": 1}))
        self.assertTrue(w.verify("colorstack, 2.8 GiB"))

    def test_seeded_readings_repeat_and_do_not_leak_between_runs(self):
        case = CATALOG["system.thermal-cpu"]
        answers = []
        for seed in (25, 25, 36):
            w = World(case, seed)
            reply = w.call("temperatures", {})
            self.assertEqual(w.verify(reply), [])
            answers.append(reply)
        self.assertEqual(answers[0], answers[1])
        self.assertNotEqual(answers[0], answers[2])

    def test_comparison_direction_is_part_of_the_answer(self):
        w = world("home.power-compare")
        for device in ("Kiln Meter", "Desk Meter"):
            w.call("home_state", {"name": device})
        self.assertTrue(w.verify("The Desk Meter uses more than the Kiln Meter by 674 watts."))

    def test_connected_sheet_fixture_returns_production_discovery_and_operation_schemas(self):
        import json
        w = world("connected.read-cell")
        connections = json.loads(w.call("list_app_tools", {"search": "spreadsheet"}))["connections"]
        self.assertEqual([entry["app"] for entry in connections], ["office"])
        self.assertIn("on demand", connections[0]["status"])
        found = json.loads(w.call("list_app_tools", {"app":"office", "search":"read cells"}))
        self.assertEqual(found["call"], "use_app_tool")
        self.assertEqual([t["name"] for t in found["tools"]], ["read_range"])
        tool = found["tools"][0]
        self.assertEqual(tool["required"], ["workbook", "sheet", "range"])
        w.call(found["call"], {"app":found["app"], "tool":tool["name"],
                               "arguments":{"workbook":"Spring budget", "sheet":"Forecast", "range":"B7"}})
        self.assertFalse(w.verify("Forecast B7 is 917."))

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
            with self.assertRaisesRegex(ValueError, "same window"):
                w.call("ui_get_text", {"window": "One", "element": "e1"})
            with self.assertRaisesRegex(ValueError, "same window"):
                w.call("ui_set_text", {"window": "One", "element": "e1", "text": "changed"})
            self.assertEqual(w.call("ui_get_text", {"window": "Two", "element": "e1"}), "demo")

    def test_control_references_and_focus_use_the_listed_window(self):
        w = world("gui.fill-filename")
        listing = w.call("list_windows", {})
        ids = {line.split('"')[1]: line.split()[1] for line in listing.splitlines() if line.startswith("id ")}
        with self.assertRaisesRegex(ValueError, "current ui_snapshot"):
            w.call("ui_set_text", {"element": "e5", "window": ids["Export"], "text": "guess"})
        w.call("ui_snapshot", {"window": ids["Calendar Import"]})
        with self.assertRaisesRegex(ValueError, "current ui_snapshot"):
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
        with self.assertRaisesRegex(ValueError, "No matching open browser window"):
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
