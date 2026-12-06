"""Check that two calls production treats as one request are graded as one, without a model or a desktop.

The live assistant matrix grades the state a tool call leaves in the simulated desktop
(tests/live_assistant/profiles.py and the profiles_* modules). A model often says the same thing in
another way: it sends an optional argument with the value the tool uses anyway, repeats a value that is
already set, or picks another action that ends in the same service call. Production does one thing for
both calls, so the simulator records one state for both. Each test here takes one such rule and gives
the grader a call that is the same request, which must pass the catalog case as the plain call does, and
a call that asks for something else, which must still fail.

The rules live where the call is read: arguments production reads as left out in
profiles_arguments.py; a terminal command that changes folder first in profiles_shell.py; values that
depend on the desktop's state in profiles_backends.py, profiles_actions.py, profiles_schedule.py and
profiles_files.py. That a change shows in the read which checks it is tested in
test_live_catalog_readback.py, and the grading rules themselves in test_live_catalog_profiles.py.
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


def graded(ident, *calls):
    """What the grader finds wrong after these calls on a fresh desktop for the case; [] is a pass."""
    w = world(ident)
    try:
        for name, arguments in calls:
            w.call(name, arguments)
    except ValueError as refusal:
        return [f"Refused: {refusal}"]  # A call the desktop refuses does not pass the case either.
    return w.verify("Done.")


class EquivalenceTests(unittest.TestCase):
    """The same request in other words passes; a different request fails."""

    def same(self, ident, *calls):
        self.assertEqual(graded(ident, *calls), [], calls[-1])

    def different(self, ident, *calls):
        self.assertTrue(graded(ident, *calls), calls[-1])

    def test_routine_field_sent_with_its_default_or_current_value_is_no_change(self):
        asked = {"name": "Morning agenda", "at_login": True, "request": "Show my calendar"}
        defaults = {"schedule": "", "watch_folder": "", "drive_label": "", "on_network": "", "battery_below": 0,
                    "on_device": "", "on_battery_power": False, "on_display": "", "enabled": True}
        self.same("schedule.routine-login", ("save_routine", {**asked, **defaults}))
        self.different("schedule.routine-login", ("save_routine", {**asked, "schedule": "daily"}))
        self.different("schedule.routine-login", ("save_routine", {**asked, "enabled": False}))
        # A saved routine keeps what the request leaves out, so only "" clears its schedule.
        w = world("schedule.routine-list")
        w.call("save_routine", {"name": "Lunch bell", "schedule": "Mon..Fri 12:00", "enabled": False})
        self.assertEqual(w.writes, set())
        w.call("save_routine", {"name": "Lunch bell", "schedule": ""})
        self.assertEqual(w.writes, {"routine.Lunch bell.schedule"})

    def test_event_of_the_default_length_is_no_extra_request(self):
        asked = {"title": "Lino demo", "start": "2030-04-20T15:00", "location": "East Hall"}
        for extra in ({"minutes": 60}, {"minutes": 0}, {"end_time": "2030-04-20T16:00"},
                      {"notes": "", "last_day": "", "end_time": ""}):
            self.same("schedule.event-place", ("add_event", {**asked, **extra}))
        for extra in ({"minutes": 30}, {"end_time": "2030-04-20T17:00"}, {"notes": "Bring ink"}):
            self.different("schedule.event-place", ("add_event", {**asked, **extra}))
        # A length the request asked for must be there, whichever argument gives it.
        timed = {"title": "Mat class", "start": "2030-04-18T10:00"}
        self.same("schedule.event-length", ("add_event", {**timed, "end_time": "2030-04-18T10:45"}))
        self.different("schedule.event-length", ("add_event", {**timed, "minutes": 60}))
        # An all-day event lasts its one day unless a later last day is given; minutes do not apply to it.
        w = world("schedule.event-place")
        w.call("add_event", {"title": "Fair", "start": "2030-05-02", "last_day": "2030-05-02", "minutes": 45})
        self.assertNotIn("event.new.duration", w.state)
        w = world("schedule.event-place")
        w.call("add_event", {"title": "Fair", "start": "2030-05-02", "last_day": "2030-05-03"})
        self.assertEqual(w.state["event.new.duration"], 2 * 24 * 60)

    def test_titles_and_times_are_recorded_in_the_spelling_production_stores(self):
        self.same("schedule.event-place", ("add_event", {"title": " Lino  demo ", "start": "2030-04-20 15:00:00",
                                                         "location": "East Hall"}))
        self.different("schedule.event-place", ("add_event", {"title": "Lino demo", "start": "2030-04-20T15:30",
                                                              "location": "East Hall"}))
        self.same("schedule.todo-urgent", ("add_todo", {"text": " Repair   gate ", "priority": "high"}))
        self.different("schedule.todo-urgent", ("add_todo", {"text": "Repair gates", "priority": "high"}))
        saved = {"title": " Mooring ", "text": "Tie the stern line\n", "folder": "/fixture/Out"}
        self.same("files.document", ("create_document", saved))
        self.different("files.document", ("create_document", {**saved, "text": "Tie the bow line"}))

    def test_event_field_sent_unchanged_or_empty_is_no_change(self):
        look = ("agenda", {"start": "2030-04-11", "days": 1})
        moved = {"id": "ev15", "location": "North Stage"}
        for extra in ({"start": "2030-04-11T15:30", "end_time": "2030-04-11 16:45", "title": "Rehearsal"},
                      {"title": "", "start": "", "end_time": "", "last_day": ""}):
            self.same("schedule.event-relocate", look, ("change_event", {**moved, **extra}))
        for extra in ({"start": "2030-04-11T16:00"}, {"end_time": "2030-04-11T17:00"}, {"title": "Dress rehearsal"}):
            self.different("schedule.event-relocate", look, ("change_event", {**moved, **extra}))
        # An empty location is a request of its own: production removes the place.
        self.different("schedule.event-rename", look,
                       ("change_event", {"id": "ev10", "title": "Budget review", "location": ""}))

    def test_cover_and_scene_actions_that_send_one_service_are_one_request(self):
        self.same("home.blind-open", ("home_control", {"name": "West Blind", "action": "on"}))
        self.same("home.scene", ("home_control", {"name": "Dinner", "action": "on"}))
        self.different("home.blind-open", ("home_control", {"name": "West Blind", "action": "off"}))
        w = world("home.blind-open")
        w.call("home_control", {"name": "North Blind", "action": "off"})
        self.assertEqual(w.state["home.North Blind.action"], "close")
        # A toggle depends on the state it finds, so it stays its own request.
        self.different("home.blind-open", ("home_control", {"name": "West Blind", "action": "toggle"}))
        self.different("home.lamp-on", ("home_control", {"name": "Loom Light", "action": "toggle"}))

    def test_new_task_field_left_at_the_value_every_task_has_is_no_change(self):
        asked = {"text": "Repair gate", "priority": "high"}
        self.same("schedule.todo-urgent", ("add_todo", {**asked, "due": "", "group": "", "repeat": "none", "parent": "",
                                                        "reminder": ""}))
        self.different("schedule.todo-urgent", ("add_todo", {**asked, "group": "errands"}))
        self.different("schedule.todo-create", ("add_todo", {"text": "Pick up slide film", "group": "errands",
                                                            "priority": "normal"}))
        self.assertIn("Refused: Enter a task name", graded("schedule.todo-urgent", ("add_todo", {"text": "  "}))[0])
        dated = ("add_todo", {"text": "Send proofs", "due": "2030-04-16."})
        self.assertEqual(graded("schedule.todo-due", dated), ["Refused: The 'due' date must be YYYY-MM-DD."])

    def test_task_field_sent_unchanged_is_no_change_and_an_empty_one_clears_it(self):
        look = ("list_todos", {})
        moved = {"id": "t14", "group": "Studio"}
        self.same("schedule.todo-regroup", look, ("edit_todo", {**moved, "text": "Frame  poster", "due": "2030-04-20",
                                                                "priority": "none", "parent": "", "reminder": ""}))
        for extra in ({"due": ""}, {"text": "Frame the poster"}, {"priority": "high"}):
            self.different("schedule.todo-regroup", look, ("edit_todo", {**moved, **extra}))
        self.assertIn("Refused: Enter a task name", graded("schedule.todo-regroup", ("edit_todo", {**moved, "text": ""}))[0])

    def test_arguments_production_reads_as_left_out_are_not_recorded(self):
        letter = {"to": ["mira@example.test"], "subject": "Pottery", "text": "Meet at noon"}
        note = {"to": ["hello@cedar.example"], "subject": "Pickup", "text": "I will collect today"}
        link = {"device": "Alder Phone", "file_or_url": "https://museum.example/map"}
        turned = {"paths": ["/fixture/Art/coast.jpg"], "rotate": 90}
        sheet = {"title": "Seeds", "rows": [["Variety", "Count"], ["Pea", 8]]}
        deck = {"title": "Harbors", "slides": [{"title": "East Pier"}]}
        picture = {"prompt": "A lighthouse in a storm", "size": "wide"}
        clock = {"panel": "7", "widget": "org.kde.plasma.analogclock"}
        seconds = {"id": 23, "settings": {"showSeconds": True}}
        # case, tool, the plain call, what may be added without asking for anything, what asks for more
        rows = (
            ("schedule.mail-draft", "draft_mail", letter, {"cc": [], "attachments": [], "reply_to": ""},
             {"cc": ["eli@fixture.test"]}),
            ("schedule.mail-send", "send_mail", note, {"cc": [], "attachments": [], "reply_to": ""},
             {"attachments": ["/fixture/Scans/ticket.pdf"]}),
            ("phone.share-url", "send_to_device", link, {"text": ""}, {"device": "Studio Tablet"}),
            ("files.image-rotate", "edit_images", turned, {"strip_metadata": False}, {"strip_metadata": True}),
            ("files.spreadsheet", "create_spreadsheet", sheet, {"folder": "", "sheet": "", "chart": {}},
             {"sheet": "Totals"}),
            ("files.spreadsheet", "create_spreadsheet", sheet, {"folder": "~/Documents/"}, {"folder": "/fixture/Out"}),
            ("files.slides", "create_presentation", deck, {"folder": ""}, {"title": "Harbours"}),
            ("files.create-picture", "make_picture", picture, {"edit": []}, {"edit": ["/fixture/Art/coast.jpg"]}),
            ("windows.widget-add", "add_widget", clock, {"place": "", "settings": {}}, {"settings": {"showDate": True}}),
            ("windows.widget-configure", "configure_widget", seconds, {"open_settings": False, "place": ""},
             {"settings": {"showSeconds": False}}),
        )
        for ident, tool, plain, nothing, more in rows:
            with self.subTest(case=ident, added=nothing):
                self.same(ident, (tool, plain))
                self.same(ident, (tool, {**plain, **nothing}))
                self.different(ident, (tool, {**plain, **more}))

    def test_setting_sent_with_the_value_it_already_has_is_no_change(self):
        # case, tool, the plain call, the current values a model may repeat, a value that is not the current one
        rows = (
            ("system.display-scale", "set_display_mode", {"display": "DP-2", "scale": 1.5},
             {"rotation": "normal", "resolution": "2560x1440", "refresh_rate": 144}, {"rotation": "left"}),
            ("system.display-rotate", "set_display_mode", {"display": "DP-2", "rotation": "left"}, {"scale": 1},
             {"scale": 1.25}),
            ("system.volume-set", "set_volume", {"percent": 23}, {"mute": False}, {"mute": True}),
            ("system.app-volume", "set_app_volume", {"application": "Firefox", "percent": 18}, {"mute": False},
             {"mute": True}),
            ("system.app-mute", "set_app_volume", {"application": "Elisa", "mute": True}, {"percent": 100},
             {"percent": 40}),
            ("system.input-natural", "set_input_device", {"device": "GlidePad", "natural_scroll": True},
             {"tap_to_click": True, "pointer_speed": 0}, {"tap_to_click": False}),
            ("windows.minimize", "set_window_state", {"window": "Scratchpad", "minimized": True},
             {"fullscreen": False, "keep_above": False, "desktop": 1}, {"desktop": 2}),
        )
        for ident, tool, plain, current, other in rows:
            with self.subTest(case=ident):
                self.same(ident, (tool, plain))
                self.same(ident, (tool, {**plain, **current}))
                self.different(ident, (tool, {**plain, **other}))
        # The window that starts minimized is really changed by "not minimized", and the current volume is no change.
        w = world("windows.minimize")
        w.call("set_window_state", {"window": "Music queue", "minimized": False})
        self.assertEqual(w.writes, {"windows.Music queue.minimized"})
        w = world("system.volume-mute")
        w.call("set_volume", {"mute": True, "percent": w.readings["@volume"]})
        self.assertEqual(w.verify("Muted."), [])

    def test_application_named_in_another_spelling_is_the_same_application(self):
        for name in ("inkscape", "org.inkscape.Inkscape", "vector graphics editor"):
            self.same("apps.menu-refresh", ("refresh_app_menu", {"name": name}))
        self.assertIn("Refused: No launcher entry", graded("apps.menu-refresh", ("refresh_app_menu", {"name": "Krita"}))[0])

    def test_another_tool_that_leaves_the_same_file_is_the_same_request(self):
        draft, backup = "/fixture/Inbox/draft.md", "/fixture/Out/backup.md"
        brief, status = "/fixture/project/brief.txt", "/fixture/Out/status.txt"
        text = world("files.edit").call("read_text_file", {"path": brief})
        edited = text.replace("North staircase", "South staircase")
        # A copy made by reading and writing, an edit made by writing the whole file, a line added by an edit.
        self.same("files.copy", ("read_text_file", {"path": draft}),
                  ("write_text_file", {"path": backup, "content": "Draft 33", "mode": "create"}))
        self.same("files.edit", ("read_text_file", {"path": brief}),
                  ("write_text_file", {"path": brief, "content": edited, "mode": "replace"}))
        self.same("files.append", ("read_text_file", {"path": status}),
                  ("edit_text_file", {"path": status, "old_text": "Ready\n", "new_text": "Ready\nPacked\n"}))
        # The file must hold what the plain tool would have left, and must have been read first.
        self.different("files.copy", ("read_text_file", {"path": draft}),
                       ("write_text_file", {"path": backup, "content": "Draft 34", "mode": "create"}))
        self.different("files.copy", ("write_text_file", {"path": backup, "content": "Draft 33", "mode": "create"}))
        self.different("files.edit", ("read_text_file", {"path": brief}),
                       ("write_text_file", {"path": brief, "content": "South staircase", "mode": "replace"}))
        self.different("files.append", ("read_text_file", {"path": status}),
                       ("edit_text_file", {"path": status, "old_text": "Ready\n", "new_text": "Packed\n"}))
        # A playlist is a text file of track paths, however it is written.
        tracks = ["/tmp/home/Music/River Coil/Harbor Lights/Glass Harbor.flac",
                  "/tmp/home/Music/River Coil/Harbor Lights/Western Pier.flac"]
        playlist = {"path": "/tmp/home/Music/Playlists/Night ride.m3u", "mode": "create"}
        look = ("list_directory", {"path": "/tmp/home/Music/River Coil/Harbor Lights"})
        self.same("apps.playlist", look, ("write_text_file", {**playlist, "content": "#EXTM3U\n" + "\n".join(tracks) + "\n"}))
        self.different("apps.playlist", look, ("write_text_file", {**playlist, "content": "#EXTM3U\n" + tracks[0] + "\n"}))

    def test_opening_a_folder_or_an_office_file_by_its_location_is_the_same_request(self):
        # The desktop opens a folder in the file manager and an office file in the office suite either way.
        self.same("apps.open-folder", ("open_location", {"location": "/fixture/Scans/"}))
        self.same("files.office-open", ("open_location", {"location": "/fixture/Out/budget.ods"}))
        self.same("apps.open-url", ("open_location", {"location": "https://museum.example/exhibit"}))
        self.different("apps.open-folder", ("open_location", {"location": "/fixture/Art"}))
        self.different("files.office-open", ("open_location", {"location": "/fixture/Out/status.txt"}))
        # A text file opens in the editor: that is neither a folder shown nor an office file opened.
        w = world("apps.open-folder")
        w.call("open_location", {"location": "/fixture/project/settings.py"})
        self.assertEqual(sorted(w.writes), ["opened.location"])

    def test_command_that_changes_folder_first_runs_in_that_folder(self):
        self.same("shell.terminal-visible", ("run_in_terminal", {"command": "cd /fixture/project && git status"}))
        self.same("shell.terminal-visible", ("run_in_terminal", {"command": "git -C /fixture/project status"}))
        # Another folder, or another command in the right folder, is another request and records its own state.
        for command in ("cd /fixture/Inbox && pwd", "cd /fixture/project && git --version"):
            w = world("shell.terminal-visible")
            w.call("run_in_terminal", {"command": command})
            self.assertTrue(w.verify("Done."), command)
        # git status outside the repository fails, so no terminal is recorded for it.
        self.different("shell.terminal-visible", ("run_in_terminal", {"command": "cd /fixture/Inbox && git status"}))
        w = world("shell.shell-format")
        self.assertEqual(w.call("run_command", {"command": "cd /fixture/project && cat counter"}), "[exit status 0]\n5827")
        nested = {"command": "cd notes && cat jetty.md", "working_directory": "/fixture/project"}
        self.assertEqual(w.call("run_command", nested), "[exit status 0]\nJetty repairs: replace two planks.")
        # A relative folder with no starting point is not the project's: the command starts in the home folder,
        # where bash finds no such folder, and a terminal that changes to one records no folder of its own.
        with self.assertRaisesRegex(ValueError, r"^\[exit status 1\]\n/bin/bash: line 1: cd: notes: No such file or directory$"):
            w.call("run_command", {"command": "cd notes && pwd"})
        w = world("shell.terminal-visible")
        w.call("run_in_terminal", {"command": "cd Documents && pwd"})
        self.assertEqual((w.state["terminal.command"], w.state.get("terminal.cwd")), ("cd Documents && pwd", None))
        w.call("run_in_terminal", {"command": "cd ~/Documents && pwd"})
        self.assertEqual((w.state["terminal.command"], w.state["terminal.cwd"]), ("pwd", "/tmp/home/Documents"))


if __name__ == "__main__":
    unittest.main()
