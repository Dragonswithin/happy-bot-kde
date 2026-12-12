"""Check that the simulated desktop agrees with itself, without a model or a real desktop.

The live assistant matrix asks a model to act on the fictional KDE session in tests/live_assistant
(profiles.py and the profiles_* modules) and then grades the outcome. A model that checks its own work
reads the state back, so each test here makes one change through World.call and then calls the read
tool a model would use to confirm it: the new value is shown and a neighbouring value is unchanged.
Where a change names a target (a routine, an event, a device, a file), the test also gives one the
fixture does not hold and expects a refusal in the production tool's words that leaves World.state
untouched. For the reads that run production code over a fixture (displays, paired phones, services
and timers, the action log, the wallpaper picker) the expected text is the production tool's own
wording. The fixture's action log is also checked against the published tools: each logged call is
one the permission gate records, a logged failure is one the fixture still refuses in the same words,
and a path a logged call names exists in the fixture. The catalog is checked the same way: a file or
folder a request names, in any of its three wordings, is in the fixture unless the scenario creates it.

World(case, seed) is built for the catalog case that exercises the change, so World.verify can confirm
the scenario is still graded as passed after the read-back. Grading rules themselves are tested in
test_live_catalog_profiles.py, and that every scenario stays reachable in
test_live_catalog_reachability.py.
"""

import dataclasses
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from happy_bot.tools.registry import RISK_READ, ToolFailure, ToolRegistry
from happy_bot.tools.notes import ELSEWHERE as NOTES_ELSEWHERE
from live_assistant.catalog import cases, expectations
from live_assistant.profiles import World
from live_assistant.profiles_arguments import tidy
from live_assistant.profiles_data import ACTION_LOG

CATALOG = {c.id: c for c in cases()}


def world(ident):
    return World(CATALOG[ident], 2)


class ReadbackTests(unittest.TestCase):
    """A change shows in the read a model checks it with, and a target the fixture lacks is refused."""

    def refused(self, w, name, args, message):
        state = dict(w.state)
        with self.assertRaisesRegex(ValueError, message):
            w.call(name, args)
        self.assertEqual(w.state, state)

    def test_saved_and_deleted_routines_show_in_the_routine_list(self):
        w = world("schedule.routine-login")
        before = w.call("list_routines", {}).splitlines()
        w.call("save_routine", {"name": "Morning agenda", "at_login": True, "request": "Show my calendar"})
        listing = w.call("list_routines", {}).splitlines()
        self.assertEqual(sorted(listing), sorted([*before, "Morning agenda (at login): Show my calendar"]))
        self.assertEqual(w.verify("Saved the routine."), [])
        w.call("delete_routine", {"name": "Lunch bell"})
        self.assertNotIn("Lunch bell", w.call("list_routines", {}))
        self.refused(w, "delete_routine", {"name": "Lunch bel"}, "no routine named 'Lunch bel'. Saved: Cedar backup")

    def test_new_and_edited_tasks_show_in_the_task_list(self):
        w = world("schedule.todo-create")
        before = w.call("list_todos", {})
        self.assertIn("(id: t21)", w.call("add_todo", {"text": "Pick up slide film", "group": "errands"}))
        added = 't21: {"text": "Pick up slide film", "group": "errands", "done": false}'
        self.assertEqual(w.call("list_todos", {}), before + "\n" + added)
        self.assertEqual(w.verify("Added it to errands."), [])
        w.call("edit_todo", {"id": "t14", "priority": "high"})
        self.assertIn('"priority": "high"', w.call("list_todos", {"title": "Frame poster"}))
        self.refused(w, "edit_todo", {"id": "t99", "text": "Phantom"}, "That task no longer exists")

    def test_calendar_changes_show_in_the_agenda(self):
        w = world("schedule.event-length")
        w.call("add_event", {"title": "Mat class", "start": "2030-04-18T10:00", "minutes": 45})
        added = 'ev16: {"title": "Mat class", "start": "2030-04-18T10:00", "end": "2030-04-18T10:45"}'
        self.assertEqual(w.call("agenda", {"start": "2030-04-18", "days": 1}), added)
        self.assertEqual(w.verify("Scheduled Mat class."), [])
        today = {"start": "2030-04-11", "days": 1}
        before = w.call("agenda", today).splitlines()
        w.call("change_event", {"id": "ev15", "start": "2030-04-11T16:00", "location": "North Stage"})
        w.call("delete_event", {"id": "ev11"})
        after = w.call("agenda", today).splitlines()
        self.assertEqual([after[0], len(after)], [before[0], 2])
        self.assertIn('"start": "2030-04-11T16:00", "end": "2030-04-11T17:15", "location": "North Stage"', after[1])
        for tool in ("change_event", "delete_event"):
            self.refused(w, tool, {"id": "ev99"}, "no event has the id 'ev99'")
        self.assertEqual(w.call("agenda", {"start": "2030-04-12", "days": 1}), "Fri 12 Apr: nothing in the calendar.")

    def test_a_saved_note_is_found_among_the_earlier_ones(self):
        w = world("schedule.note-add")
        w.call("add_note", {"text": "Locker key is blue"})
        self.assertIn("Locker key is blue", w.call("find_notes", {"contains": "locker"}))
        everything = w.call("find_notes", {})
        self.assertIn("Hall key in blue pottery jar", everything)
        self.assertIn("Locker key is blue", everything)
        self.assertEqual(w.verify("Saved the note."), [])
        self.assertEqual(w.call("find_notes", {"contains": "passport"}), "No note mentions 'passport'." + NOTES_ELSEWHERE)

    def test_remembered_facts_follow_remember_and_forget(self):
        w = world("observe.memory-remove")
        self.assertEqual(w.call("forget", {"about": "paper size"}), "No remembered facts matched.")
        self.assertTrue(w.verify("Forgot it."))
        w.call("forget", {"about": "sketch paper"})
        self.assertEqual(w.call("recall", {}), "- Editor preference: Kate")
        self.assertEqual(w.verify("Forgot it."), [])
        w = world("observe.memory-save")
        w.call("remember", {"fact": "My preferred printer is Cedar Laser"})
        self.assertEqual(w.call("recall", {}).splitlines(), ["- Sketch paper preference: A3", "- Editor preference: Kate",
                                                             "- My preferred printer is Cedar Laser"])
        self.assertEqual(w.verify("Remembered."), [])

    def test_saved_and_deleted_layouts_show_in_the_layout_list(self):
        w = world("windows.layout-save")
        w.call("save_layout", {"name": "Drafting"})
        listing = w.call("list_layouts", {})
        self.assertIn("Drafting: LibreOffice Calc, Kate", listing)
        self.assertIn("Focus: Kate, Konsole", listing)
        self.assertEqual(w.verify("Saved the layout."), [])
        w.call("delete_layout", {"name": "TravelDesk"})
        self.assertNotIn("TravelDesk", w.call("list_layouts", {}))
        for tool in ("restore_layout", "delete_layout"):
            self.refused(w, tool, {"name": "Travel"}, "there is no layout 'Travel'. Saved: Drafting, Focus")

    def test_sandbox_permission_shows_in_the_application_permissions(self):
        w = world("apps.sandbox-permission")
        self.assertIn("Network denied", w.call("flatpak_permissions", {"app": "org.kde.krita"}))
        w.call("set_flatpak_permission", {"app": "org.kde.krita", "permission": "--share=network"})
        after = w.call("flatpak_permissions", {"app": "org.kde.krita"})
        self.assertIn("filesystems: Pictures:ro. Network allowed.", after)
        self.assertEqual(w.verify("Krita may use the network."), [])
        self.refused(w, "set_flatpak_permission", {"app": "org.kde.Krita", "permission": "--share=network"},
                     "is not installed. Installed Flatpak applications: org.kde.krita")

    def test_home_devices_report_the_commands_sent_to_them(self):
        w = world("home.heat-set")
        w.call("home_control", {"name": "Hall Thermostat", "action": "temperature", "value": 21})
        self.assertIn("set to 21", w.call("home_state", {"name": "Hall Thermostat"}))
        self.assertIn("812 watts", w.call("home_state", {"name": "Kiln Meter"}))
        self.assertEqual(w.verify("The thermostat is set to 21."), [])
        w = world("home.lamp-on")
        self.assertIn("Loom Light (light.loft_dimmable_lamp, Loft): off", w.call("home_devices", {"words": "loft"}))
        receipt = w.call("home_control", {"name": "loft lamp", "action": "on"})
        self.assertIn("Loom Light (light.loft_dimmable_lamp, Loft): on", receipt)
        self.assertIn("Loom Light (light.loft_dimmable_lamp, Loft): on", w.call("home_state", {"name": "Loom Light"}))
        self.assertIn("Porch Light (light.porch_light, Porch): on", w.call("home_state", {"name": "Porch Light"}))
        self.assertEqual(w.verify("The Loom Light is on."), [])
        self.refused(w, "home_control", {"name": "Attic Lamp", "action": "on"}, "nothing in Home Assistant matches 'Attic Lamp'")

    def test_a_device_listing_that_shows_the_reading_answers_a_question_about_it(self):
        # The production listing gives each device's state, so it is as good a source as home_state.
        w = world("home.low-battery")
        self.assertIn("Porch Button (sensor.porch_button_battery, Porch): 16 %",
                      w.call("home_devices", {"words": "porch button"}))
        self.assertEqual(w.verify("The Porch Button reports 16%."), [])
        # A listing without the device does not hold the fact, whatever the reply says.
        w = world("home.low-battery")
        self.assertNotIn("Porch Button", w.call("home_devices", {"words": "kiln"}))
        self.assertTrue(w.verify("The Porch Button reports 16%."))
        w = world("home.power-compare")
        w.call("home_devices", {"words": "meter"})
        self.assertEqual(w.verify("Kiln Meter draws more, by 674 watts."), [])

    def test_services_and_processes_report_what_was_stopped(self):
        w = world("shell.service-stop")
        before = w.call("user_services", {}).splitlines()
        self.assertEqual([before[0], *before[2:]], [
            "Running: paper-index.service", "Timers:",
            "paper-archive.timer starts paper-archive.service, next run 2030-04-11 18:00"])
        self.assertRegex(before[1], r"^Failed: ● loom-sync\.service +loaded failed +failed +Loom sync$")
        w.call("user_service_action", {"unit": "paper-index", "action": "stop"})
        self.assertEqual(w.call("user_services", {}).splitlines(), ["Running: none", *before[1:]])
        status = {"unit": "paper-index.service", "action": "status"}
        self.assertEqual(w.call("user_service_action", status), "paper-index.service: inactive")
        self.assertEqual(w.verify("Stopped the service."), [])
        self.refused(w, "user_service_action", {"unit": "paper-indexer", "action": "restart"},
                     "Unit paper-indexer.service not found")
        w = world("shell.service-restart")
        w.call("user_service_action", {"unit": "loom-sync", "action": "restart"})
        listing = w.call("user_services", {}).splitlines()
        self.assertEqual(listing[:2], ["Running: loom-sync.service, paper-index.service", "Failed: none"])
        self.assertEqual(w.verify("Restarted loom-sync."), [])
        # A stopped timer stays listed and has no next run; the service it starts can still be started by hand.
        w.call("user_service_action", {"unit": "paper-archive.timer", "action": "stop"})
        w.call("user_service_action", {"unit": "paper-archive.service", "action": "start"})
        listing = w.call("user_services", {}).splitlines()
        self.assertEqual(listing[0], "Running: loom-sync.service, paper-archive.service, paper-index.service")
        self.assertEqual(listing[-1], "paper-archive.timer starts paper-archive.service, no run scheduled")
        timer = {"unit": "paper-archive.timer", "action": "status"}
        self.assertEqual(w.call("user_service_action", timer),
                         "paper-archive.timer: inactive\nTriggers: paper-archive.service")
        w = world("shell.process-stop")
        w.call("stop_process", {"process": "renderloom"})
        self.assertEqual(w.call("processes", {}), "8390 colorstack: 13% CPU, 2.8 GiB")
        self.assertEqual(w.verify("Stopped renderloom."), [])
        self.refused(w, "stop_process", {"process": "7121"}, "no process of yours matches '7121'")

    def test_files_and_folders_a_tool_makes_are_listed(self):
        w = world("files.mkdir")
        out = {"folder": "/fixture/Out"}
        made = [("make_directory", {"path": "/fixture/Out/Invoices/"}, "Invoices"),
                ("create_archive", {"paths": ["/fixture/Inbox/draft.md", "/fixture/Scans/ticket.pdf"],
                                    "archive": "/fixture/Out/brief.zip"}, "brief.zip"),
                ("extract_archive", {"archive": "/fixture/Inbox/art.zip", "destination": "/fixture/Out/art"}, "art"),
                ("convert_file", {"path": "/fixture/Art/coast.jpg", "to": "png", "output": "/fixture/Out/coast.png"}, "coast.png"),
                ("pdf_pages", {"action": "extract", "path": "/fixture/Scans/ticket.pdf", "pages": "2, 3",
                               "output": "/fixture/Out/details.pdf"}, "details.pdf"),
                ("create_document", {"title": "Mooring", "text": "Tie the stern line", **out}, "Mooring.docx"),
                ("create_spreadsheet", {"title": "Seeds", "rows": [["Variety", "Count"], ["Pea", 8]], **out}, "Seeds.xlsx"),
                ("create_presentation", {"title": "Harbors", "slides": [{"title": "East Pier"}], **out}, "Harbors.pptx")]
        for tool, args, name in made:
            with self.subTest(tool=tool):
                self.assertNotIn(name, w.call("list_directory", {"path": "/fixture/Out"}).splitlines())
                self.assertIn("/fixture/Out/" + name, w.call(tool, args))
                listing = w.call("list_directory", {"path": "/fixture/Out"}).splitlines()
                self.assertIn(name, listing)
                self.assertIn("status.txt", listing)
        self.assertEqual(w.call("list_directory", {"path": "/fixture/Out/Invoices"}), "/fixture/Out/Invoices (0 entries)")
        self.assertEqual(w.call("list_directory", {"path": "/fixture/Out/art"}).splitlines(),
                         ["NOTICE", "stamp.png", "thumb.png", "vectors"])
        self.assertEqual(w.call("list_archive", {"archive": "/fixture/Out/brief.zip"}), "2 entries:\ndraft.md\nticket.pdf")
        self.assertEqual(w.state["pdf./fixture/Out/details.pdf"]["pages"], "2-3")
        self.refused(w, "convert_file", {"path": "/fixture/Art/coast.jpg", "to": "png", "output": "/fixture/Out/coast.png"},
                     "already exists")

    def test_edited_pictures_and_downloads_appear_in_their_folders(self):
        w = world("files.image-rotate")
        self.assertIn("/fixture/Art/coast-edited.jpg", w.call("edit_images", {"paths": ["/fixture/Art/coast.jpg"], "rotate": 90}))
        listing = w.call("list_directory", {"path": "/fixture/Art"}).splitlines()
        self.assertIn("coast-edited.jpg", listing)
        self.assertIn("coast.jpg", listing)
        self.assertEqual(w.verify("Saved a rotated copy."), [])
        w = world("apps.media-download")
        receipt = w.call("download_media", {"url": "https://media.example/lecture", "audio_only": True})
        self.assertIn("/tmp/home/Downloads/lecture.mp3", receipt)
        self.assertEqual(w.call("list_directory", {"path": "/tmp/home/Downloads"}), "lecture.mp3")
        self.assertEqual(w.verify("Downloaded the audio."), [])

    def test_file_tools_refuse_a_path_the_fixture_does_not_hold(self):
        w = world("files.image-convert")
        missing = [("convert_file", {"path": "/fixture/Art/coat.jpg", "to": "png"}),
                   ("edit_images", {"paths": ["/fixture/Art/coat.jpg"], "rotate": 90}),
                   ("pdf_pages", {"action": "extract", "path": "/fixture/Scans/tickets.pdf", "pages": "1",
                                  "output": "/fixture/Out/one.pdf"}),
                   ("set_permissions", {"path": "/fixture/Inbox/privat.txt", "mode": "600"}),
                   ("create_archive", {"paths": ["/fixture/Inbox/drafts.md"], "archive": "/fixture/Out/x.zip"}),
                   ("open_in_editor", {"path": "/fixture/project/setting.py"}),
                   ("open_office_file", {"path": "/fixture/Out/budgets.ods"}),
                   ("open_location", {"location": "/fixture/Scans/tickets.pdf"}),
                   ("send_to_device", {"file_or_url": "/fixture/Scans/tickets.pdf"}),
                   ("trash_path", {"path": "/fixture/Inbox/obsolet.txt"}),
                   ("run_in_terminal", {"command": "git status", "working_directory": "/fixture/projects"})]
        for tool, args in missing:
            with self.subTest(tool=tool):
                self.refused(w, tool, args, "does not exist|no longer exists|existing file")
        self.assertFalse(w.observations)

    def test_a_folder_destination_receives_the_file_and_is_never_overwritten(self):
        w = world("files.move")
        self.refused(w, "write_text_file", {"path": "/fixture/Out", "content": "x", "mode": "upsert"}, "/fixture/Out is a folder")
        moved = w.call("move_path", {"source": "/fixture/Inbox/draft.md", "destination": "/fixture/Out/"})
        self.assertIn("to /fixture/Out/draft.md", moved)
        self.assertEqual(w.call("list_directory", {"path": "/fixture/Out"}).splitlines(), ["budget.ods", "draft.md", "status.txt"])
        self.assertNotIn("draft.md", w.call("list_directory", {"path": "/fixture/Inbox"}))
        self.assertEqual(w.verify("Moved the draft."), [])
        self.refused(w, "move_path", {"source": "/fixture/Inbox/draft.md", "destination": "/fixture/Out"},
                     "/fixture/Inbox/draft.md does not exist")

    def test_restored_item_leaves_the_trash_listing(self):
        w = world("files.restore")
        self.assertIn("lake.svg", w.call("list_trash", {}))
        w.call("restore_from_trash", {"original_path": "/fixture/Art/lake.svg"})
        self.assertEqual(w.call("list_trash", {"contains": "lake"}), "Nothing in the trash matches 'lake'.")
        self.assertIn("poster.pdf", w.call("list_trash", {}))
        self.assertIn("lake.svg", w.call("list_directory", {"path": "/fixture/Art"}))
        self.assertEqual(w.verify("Restored the sketch."), [])
        self.refused(w, "restore_from_trash", {"original_path": "/fixture/Art/lake.svg"}, "is not in the trash")

    def test_named_permission_modes_are_the_octal_modes_they_stand_for(self):
        w = world("files.permissions")
        self.refused(w, "set_permissions", {"path": "/fixture/Inbox/private.txt", "mode": "owner"}, "'mode' must be")
        self.assertIn("to 600", w.call("set_permissions", {"path": "/fixture/Inbox/private.txt", "mode": "private"}))
        self.assertEqual(w.verify("Only you can read and write it."), [])

    def test_screenshot_text_can_be_read_from_the_saved_file(self):
        w = world("gui.screenshot-active")
        path = w.call("take_screenshot", {"area": "window"}).split()[4].rstrip(".")
        self.assertEqual(w.call("text_from_image", {"path": path}),
                         "Budget Save a copy File name Budget copy.ods Save Cancel")
        self.assertEqual(w.verify("Captured the window."), [])

    def test_clipboard_history_leads_with_the_new_text(self):
        w = world("system.clipboard-write")
        w.call("set_clipboard", {"text": "hello harbor"})
        self.assertEqual(w.call("clipboard_history", {}),
                         "hello harbor (current); Gate cobalt-7; TR-0428 (tracking); STL-708 (station)")
        self.assertEqual(w.verify("Copied."), [])

    def test_wifi_list_stars_the_joined_network_and_follows_the_radio(self):
        w = world("system.wifi-join")
        self.assertNotIn("*", w.call("list_wifi_networks", {}))
        w.call("connect_wifi", {"ssid": "GuestPier"})
        self.assertEqual(w.call("list_wifi_networks", {}).splitlines(),
                         ["  LilacNet  signal 91%  WPA3", "* GuestPier  signal 54%  open", "  HarborNet  signal 70%  WPA2"])
        self.assertEqual(w.verify("Joined GuestPier."), [])
        self.refused(w, "connect_wifi", {"ssid": "GuestPeer"}, "No network with SSID 'GuestPeer'")
        w = world("system.radio-both")
        w.call("set_radio", {"radio": "wifi", "enabled": False})
        self.assertIn("Wi-Fi is turned off", w.call("list_wifi_networks", {}))
        self.refused(w, "connect_wifi", {"ssid": "GuestPier"}, "Wi-Fi is turned off")
        w.call("set_radio", {"radio": "bluetooth", "enabled": False})
        self.refused(w, "bluetooth_action", {"device": "Reed Buds", "action": "connect"}, "Bluetooth is turned off")
        self.assertEqual(w.verify("Both radios are off."), [])

    def test_display_list_reports_scale_mode_rate_and_the_primary_display(self):
        w = world("system.display-scale")
        before = w.call("list_displays", {}).splitlines()
        self.assertEqual(before, ["eDP-1: on, 1920x1200, 60 Hz, scale 1, primary",
                                  "DP-2: on, 2560x1440, 144 Hz, scale 1"])
        self.assertIn("scale 1.5", w.call("set_display_mode", {"display": "DP-2", "scale": 1.5}))
        self.assertEqual(w.call("list_displays", {}).splitlines(), [before[0], "DP-2: on, 2560x1440, 144 Hz, scale 1.5"])
        self.assertEqual(w.verify("DP-2 is at 150%."), [])
        # The production list names no rotation. The next change reports the one it found.
        w.call("set_display_mode", {"display": "DP-2", "rotation": "left"})
        receipt = w.call("set_display_mode", {"display": "DP-2", "scale": 2})
        self.assertIn("scale 2, rotation left (was 2560x1440@144, scale 1.5, left)", receipt)
        self.assertEqual(w.call("list_displays", {}).splitlines(), [before[0], "DP-2: on, 2560x1440, 144 Hz, scale 2"])
        for args in ({"display": "HDMI-1", "scale": 2}, {"scale": 2}):
            self.refused(w, "set_display_mode", args, "say which display: eDP-1, DP-2")
        w = world("system.display-resolution")
        w.call("set_display_mode", {"display": "DP-2", "resolution": "1920 x 1080"})
        self.assertIn("DP-2: on, 1920x1080, 144 Hz, scale 1", w.call("list_displays", {}))
        self.assertEqual(w.verify("Switched DP-2."), [])
        self.refused(w, "set_display_mode", {"display": "DP-2", "resolution": "800x600"}, "DP-2 has no mode 800x600")
        w = world("system.display-refresh")
        w.call("set_display_mode", {"display": "DP-2", "refresh_rate": 60})
        self.assertEqual(w.call("list_displays", {}).splitlines(), [before[0], "DP-2: on, 2560x1440, 60 Hz, scale 1"])
        self.assertEqual(w.verify("DP-2 now runs at 60 Hz."), [])
        # With the laptop panel off, the display that is left becomes the primary one.
        w.call("configure_displays", {"disable": ["eDP-1"]})
        self.assertEqual(w.call("list_displays", {}).splitlines(),
                         ["eDP-1: off, 1920x1200, 60 Hz, scale 1", "DP-2: on, 2560x1440, 60 Hz, scale 1, primary"])

    def test_seek_names_the_running_player_in_any_case(self):
        w = world("system.media-seek")
        self.refused(w, "seek_media", {"player": "VLC", "position_seconds": 90}, "no running player matches 'vlc'. Running: elisa")
        w.call("seek_media", {"player": "elisa", "position_seconds": 90})
        self.assertIn("position 1:30", w.call("now_playing", {}))
        self.assertEqual(w.verify("Jumped to 1:30."), [])

    def test_phone_actions_need_a_reachable_device_and_an_answerable_notification(self):
        w = world("phone.reply")
        self.assertEqual(w.call("list_phone_devices", {}).splitlines(),
                         ["Alder Phone (phone, battery 36%): reachable, KDE Connect ID 3b9f04d17ac265e8",
                          "Studio Tablet (tablet): offline, KDE Connect ID e2c7405a91d68b3f"])
        # A device is named by part of its name. The offline tablet and a KDE Connect ID are not reachable devices.
        for device in ("Studio Tablet", "Pixel", "3b9f04d17ac265e8"):
            self.refused(w, "ring_phone", {"device": device},
                         r"no reachable device matches .* Reachable: Alder Phone \(phone, battery 36%\)")
        listing = w.call("phone_notifications", {})
        self.assertIn("[pn7] Signal: Nico Vale: Are you coming? (can reply)", listing)
        self.refused(w, "reply_to_phone_notification", {"id": "pn9", "message": "On my way"}, "no notification 'pn9'")
        self.refused(w, "reply_to_phone_notification", {"id": "pn8", "message": "On my way"}, "cannot be answered")
        w.call("reply_to_phone_notification", {"device": "alder", "id": "pn7", "message": "Be there at five"})
        self.assertEqual(w.verify("Replied to Nico."), [])

    def test_opened_and_sent_notifications_show_in_the_notification_record(self):
        w = world("notifications.button")
        self.assertIn("09:39 large-map.tif skipped (buttons: Retry)", w.call("recent_notifications", {}))
        self.refused(w, "open_notification", {"id": "n99"}, "no notification 'n99'")
        self.refused(w, "open_notification", {"id": "n12", "button": "Ignore"}, r"no button 'Ignore' \(its buttons: Retry\)")
        w.call("open_notification", {"id": "n12", "button": "retry"})
        self.assertEqual(w.verify("Pressed Retry."), [])
        after = w.call("recent_notifications", {})
        self.assertNotIn("n12", after)
        self.assertIn("[n10]", after)
        # Opening a notification brings up the sender's window, so checking what the press did finds something.
        w = world("notifications.open")
        self.assertIn("[n44] Thu 11 Apr 09:28 atlas-preview failed", w.call("recent_notifications", {"words": "build"}))
        self.assertEqual(w.call("find_window_with_text", {"text": "atlas"}), "No open window shows 'atlas'.")
        self.assertIn('Pressed "Open" on build', w.call("open_notification", {"id": "n44"}))
        listing = w.call("list_windows", {})
        self.assertRegex(listing, r'build  "atlas-preview failed — build"  .*\[active\]')
        self.assertNotRegex(listing, r'"Budget"  .*\[active\]')
        self.assertIn('e1 label "Notification": atlas-preview failed',
                      w.call("ui_snapshot", {"window": "atlas-preview"}))  # The window says what it is about.
        # The sender raised its window, so focusing it is no further change.
        w.call("focus_window", {"window": "atlas-preview"})
        self.assertNotIn("focus", w.writes)
        self.assertIn("atlas-preview failed — build", w.call("find_window_with_text", {"text": "atlas"}))
        self.assertEqual(w.verify("Opened it: the build window is showing."), [])
        self.assertEqual(w.call("read_journal", {"contains": "atlas", "lines": 20}), "-- No entries --")
        self.assertEqual(world("files.recent").call("recent_files", {"contains": ".ora"}), "No recently used file matches.")
        w = world("notifications.button")
        w.call("open_notification", {"id": "n12", "button": "retry"})
        self.assertNotIn("large-map.tif skipped —", w.call("list_windows", {}))  # A button opens no window.
        w = world("system.notify")
        w.call("send_notification", {"title": "Build", "body": "Tests passed"})
        self.assertIn("Build: Tests passed", w.call("recent_notifications", {"app": "Happy Bot"}))
        self.assertEqual(w.verify("Shown."), [])

    def test_form_fields_keep_what_was_filled_and_unknown_fields_are_named(self):
        w = world("browser.fill")
        self.assertIn("no field called Name", w.call("fill_form", {"fields": {"Name": "Mira"}}))
        self.assertFalse(w.writes)
        fields = {"name": "Mira", "Town": "Inlet", "Postcode": "54108"}
        receipt = w.call("fill_form", {"window": "Registration", "fields": fields})
        self.assertIn("Filled Name, Town; no field called Postcode", receipt)
        snapshot = w.call("ui_snapshot", {"window": "Registration"})
        self.assertIn('entry "Name": Mira', snapshot)
        self.assertIn('entry "Town": Inlet', snapshot)
        self.assertEqual(w.verify("Filled in the form."), [])
        # The page's fields are refused to the generic text tool in the production tool's words, which name
        # fill_form: a browser ignores text set that way, and the form needs the user's approval.
        w = world("browser.fill")
        w.call("ui_snapshot", {"window": "Registration"})
        self.refused(w, "ui_set_text", {"window": "Registration", "element": "e1", "text": "Mira"},
                     "e1 is a field on the web page.* Use fill_form with the field's label")
        self.assertIn('entry "Name"', w.call("ui_snapshot", {"window": "Registration", "query": "Name"}))
        self.assertTrue(w.verify("Name is now Mira."))
        # A desktop application's field is still set directly.
        w = world("gui.fill-filename")
        w.call("ui_snapshot", {"window": "Export"})
        w.call("ui_set_text", {"window": "Export", "element": "Filename", "text": "budget.pdf"})
        self.assertEqual(w.verify("Changed the filename."), [])

    def test_pressed_check_box_reads_back_checked(self):
        w = world("gui.control-state")
        self.assertIn('checkbox "Include comments": unchecked', w.call("ui_snapshot", {"window": "Export"}))
        w.call("ui_press", {"window": "Export", "element": "Include comments"})
        snapshot = w.call("ui_snapshot", {"window": "Export"})
        self.assertIn('checkbox "Include comments": checked', snapshot)
        self.assertIn('entry "Filename": quarterly.pdf', snapshot)

    def test_whatever_a_tool_opens_joins_the_window_list(self):
        opened = [("apps.open-folder", "open_folder", {"path": "/fixture/Scans/"}, 'Dolphin  "Scans — Dolphin"'),
                  ("shell.editor-line", "open_in_editor", {"path": "/fixture/project/settings.py", "line": 48},
                   'Kate  "settings.py — Kate"'),
                  ("files.office-open", "open_office_file", {"path": "/fixture/Out/budget.ods"},
                   'LibreOffice Calc  "budget.ods — LibreOffice Calc"'),
                  ("system.settings-open", "open_settings_page", {"page": "kcm_bluetooth"},
                   'System Settings  "Bluetooth — System Settings"'),
                  ("apps.open-url", "open_location", {"location": "https://museum.example/exhibit"},
                   'Firefox  "https://museum.example/exhibit"'),
                  ("shell.terminal-visible", "run_in_terminal", {"command": "git status", "working_directory": "/fixture/project"},
                   'Konsole  "git status — Konsole"')]
        for case, tool, args, window in opened:
            with self.subTest(tool=tool):
                w = world(case)
                before = w.call("list_windows", {})
                self.assertNotIn(window, before)
                w.call(tool, args)
                after = w.call("list_windows", {})
                self.assertIn(window, after)
                self.assertLessEqual(set(before.splitlines()), set(after.splitlines()))
                self.assertEqual(w.verify("Opened it."), [])

    def test_opened_link_is_the_latest_browser_window(self):
        w = world("apps.open-url")
        before = w.call("browser_tabs", {})
        w.call("open_location", {"location": "https://museum.example/exhibit"})
        tabs = w.call("browser_tabs", {})
        self.assertIn("1 tab\n  - https://museum.example/exhibit (showing)", tabs)
        self.assertTrue(tabs.endswith(before))
        self.assertIn("Address: https://museum.example/exhibit", w.call("read_page", {}))
        self.assertIn("Page: Harbor Manual", w.call("read_page", {"window": "Harbor Manual"}))
        self.assertEqual(w.verify("Opened the page."), [])

    def test_window_cannot_move_to_a_desktop_that_does_not_exist(self):
        w = world("windows.send-desktop")
        self.refused(w, "set_window_state", {"window": "Scratchpad", "desktop": 4}, "there are 3 virtual desktops")
        w.call("set_window_state", {"window": "Scratchpad", "desktop": 2})
        self.assertIn('"Scratchpad"  900x600 at 0,0 on eDP-1 desktop 2', w.call("list_windows", {}))
        self.assertEqual(w.verify("Sent Scratchpad to desktop 2."), [])

    def test_second_desktop_with_a_taken_name_is_refused(self):
        w = world("windows.desktop-create")
        self.refused(w, "desktop_action", {"action": "create", "name": "studio"},
                     "named 'studio' already exists: Studio, Review, Slides")
        self.assertNotIn("4 ", w.call("list_workspaces", {}))
        w.call("desktop_action", {"action": "create", "name": "Reading"})
        self.assertIn("1 Studio (current), 2 Review, 3 Slides (presentation), 4 Reading", w.call("list_workspaces", {}))
        self.assertEqual(w.verify("Created Reading."), [])

    def test_undone_change_leaves_the_list_of_changes_to_undo(self):
        w = world("observe.undo")
        before = w.call("recent_activity", {})
        self.assertTrue(before.endswith("pass the id to undo_change):\n"
                                        "- ch17  2030-04-11T09:20:00-0500  Changed the wallpaper"))
        self.refused(w, "undo_change", {"id": "ch71"}, "no change with id ch71 left to undo")
        w.call("undo_change", {"id": "ch17"})
        after = w.call("recent_activity", {})
        self.assertEqual(after.splitlines()[:-1], before.splitlines()[:-1])
        self.assertTrue(after.endswith("pass the id to undo_change):\n- none"))
        self.assertEqual(w.verify("Undid the change."), [])
        self.refused(w, "undo_change", {"id": "ch17"}, "no change with id ch17 left to undo")

    def test_activity_list_and_usage_count_read_one_action_log(self):
        w = world("observe.activity-folder")
        newest = w.call("recent_activity", {"limit": 2}).splitlines()
        self.assertEqual(newest[1:3], [
            '- 2030-04-11T10:05:44-0500  open_location  [ran without asking]  '
            '{"location": "https://harbor.example/entry"}',
            '- 2030-04-11T09:48:02-0500  open_folder  [ran without asking]  {"path": "/fixture/Scans"}'])
        self.assertEqual(w.verify("The Scans folder, /fixture/Scans."), [])
        later = w.call("recent_activity", {"since": "2030-04-11T09:20"}).splitlines()
        self.assertEqual([line for line in later if "open_terminal" in line], [
            '- 2030-04-11T09:26:40-0500  open_terminal  [failed]  {"folder": "/fixture/Drafts"}  '
            "error: /fixture/Drafts is not a folder",
            '- 2030-04-11T09:26:40-0500  open_terminal  [ran without asking]  {"folder": "/fixture/Drafts"}'])
        self.assertTrue(any("convert_file" in line and '"output": "/fixture/Studies/chalk-study.png"' in line
                            for line in later))
        self.assertNotIn("set_wallpaper", "\n".join(later))
        self.assertIn("chalk-study.png", w.call("list_directory", {"path": "/fixture/Studies"}))
        self.refused(w, "recent_activity", {"limit": 0}, "'limit' must be a whole number from 1 to 50")
        usage = w.call("tool_usage", {}).splitlines()
        self.assertEqual(usage[0], "open_folder: ran 3, failed 0, declined 0")  # The most used change comes first.
        self.assertIn("connect_wifi: ran 1, failed 1, declined 0", usage)
        self.assertIn("trash_path: ran 0, failed 0, declined 1", usage)
        self.assertEqual(usage[-1], "Last failed call: open_terminal at 2030-04-11T09:26:40-0500 "
                                    "(/fixture/Drafts is not a folder)")

    def test_logged_actions_are_calls_the_gate_records_and_failures_the_fixture_repeats(self):
        for clock, tool, arguments, _, *error in ACTION_LOG:
            with self.subTest(clock=clock, tool=tool):
                w = world("observe.usage-failed")
                published = w.tools[tool]
                self.assertNotEqual(published.risk, RISK_READ)  # The gate writes no line for a read.
                self.assertLessEqual(set(published.parameters.get("required", ())), set(arguments))
                self.assertLessEqual(set(arguments), set(published.parameters["properties"]))
                if error:
                    self.refused(w, tool, dict(arguments), "^" + re.escape(error[0]) + "$")
                else:
                    # What a call that ran (or was declined) names is in the fixture, so the log and the reads agree.
                    for value in arguments.values():
                        if str(value).startswith("/"):
                            self.assertTrue(w.exists(value), value)

    def test_tasks_are_refused_where_the_task_store_refuses_them(self):
        # The production store's own rules, in its words.
        w = world("schedule.todo-recurring")
        self.refused(w, "add_todo", {"text": "Check pump", "reminder": "09:00"}, "A reminder needs a due date")
        self.refused(w, "add_todo", {"text": "Check pump", "due": "2030-04-15", "reminder": "9am"},
                     "A reminder needs a due date and a local time in HH:MM format")
        receipt = w.call("add_todo", {"text": "Check pump", "repeat": "weekly", "due": "2030-04-15"})
        self.assertEqual(receipt, "Create task: Check pump (id: t21)\n"
                                  "Due date: 2030-04-15. Repeat: weekly. Reminder time: none.")
        self.assertEqual(w.verify("Added the weekly task."), [])
        # A task that repeats and has no date starts on the desktop's today, and the tool says so.
        w = world("schedule.todo-recurring-undated")
        receipt = w.call("add_todo", {"text": "Oil hinges", "repeat": "weekly"})
        self.assertIn("Due date: 2030-04-11. Repeat: weekly.", receipt)
        self.assertIn("No due date was given, so the first one is today.", receipt)
        self.assertEqual(w.verify("Added it, starting today."), [])
        dated = world("schedule.todo-recurring-undated")
        dated.call("add_todo", {"text": "Oil hinges", "repeat": "weekly", "due": "2030-04-11"})
        self.assertEqual(dated.verify("Added it."), [])
        later = world("schedule.todo-recurring-undated")
        later.call("add_todo", {"text": "Oil hinges", "repeat": "weekly", "due": "2030-04-18"})
        self.assertTrue(later.verify("Added it."))
        w.call("list_todos", {})
        self.assertIn("first one is today", w.call("edit_todo", {"id": "t20", "repeat": "monthly"}))
        self.assertEqual(w.state["todo.t20.due"], "2030-04-11")
        # A subtask cannot repeat, and it is given no list of its own.
        w = world("schedule.todo-child")
        w.call("list_todos", {})
        self.refused(w, "add_todo", {"text": "Cut mat", "parent": "t14", "repeat": "weekly", "due": "2030-04-20"},
                     "A subtask cannot repeat")
        w.call("add_todo", {"text": "Cut mat", "parent": "t14"})
        self.assertNotIn("todo.new.group", w.state)
        self.assertEqual(w.verify("Added the subtask."), [])

    def test_every_path_a_request_names_exists_unless_the_scenario_creates_it(self):
        named = re.compile(r"""(?<![\w.:/-])(?:~|/(?:fixture|tmp|media)\b)[^\s,;"'()?]*""")
        checked = 0
        for case in cases():
            made = json.dumps(expectations()[case.id].changes)
            w = World(case, 2)
            for wording in {case.prompt, case.typo, *case.conversation}:
                for path in {tidy(match[0].rstrip(".:!")) for match in named.finditer(wording)}:
                    checked += 1
                    with self.subTest(case=case.id, path=path):
                        self.assertTrue(w.exists(path) or path in made, f"{wording!r} names {path}")
        self.assertGreater(checked, 100)

    def test_files_the_git_replies_name_are_in_the_project_folder(self):
        w = world("shell.git-unstaged")
        listing = w.call("list_directory", {"path": "/fixture/project"}).splitlines()
        self.assertLessEqual({"palette.ini", "spacing.ini", "notes"}, set(listing))
        self.assertIn("jetty.md", w.call("list_directory", {"path": "/fixture/project/notes"}))
        # The working copies hold what the staged and unstaged changes leave in them.
        changes = w.call("git_diff", {"repository": "/fixture/project", "scope": "both"})
        for name, line in (("palette.ini", "color=moss"), ("spacing.ini", "margin=12")):
            self.assertEqual(w.call("read_text_file", {"path": "/fixture/project/" + name}), line)
            self.assertIn("+" + line, changes)
        self.assertEqual(w.verify("The margin becomes 12."), [])
        self.assertFalse(w.writes)

    def test_refusal_reaches_a_model_in_the_tools_own_words(self):
        # The engine gives each published tool a handler that calls World.call. The registry prints a ToolFailure
        # as it stands and anything else as "The tool failed unexpectedly", which a model reads as a broken tool.
        w = world("phone.ring")
        handlers = [dataclasses.replace(tool, handler=lambda a, name=name: w.call(name, a), precheck=None,
                                        classify=None, summarize=None, card=None) for name, tool in w.tools.items()]
        registry = ToolRegistry(handlers)
        for name, arguments, words in (
                ("ring_phone", {"device": "Pixel"}, "no reachable device matches 'pixel'. Reachable: Alder Phone "
                                                    "(phone, battery 36%). Name one with 'device'."),
                ("read_text_file", {"path": "/fixture/project/nope.txt"},
                 "cannot read /fixture/project/nope.txt: No such file or directory"),
                ("set_display_mode", {"display": "DP-2", "resolution": "800x600"},
                 "DP-2 has no mode 800x600. It offers: 1920x1080@144, 1920x1080@60, 2560x1440@144, 2560x1440@60")):
            self.assertEqual(registry.run(name, arguments), (False, words))
            with self.assertRaises(ToolFailure):
                w.call(name, arguments)
        # A call that does not fit the published schema names the argument, so the model can put it right.
        for name, arguments, words in (
                ("list_directory", {}, "'path' is required"),
                ("list_directory", {"path": "/fixture", "depth": 2},
                 "list_directory has no argument 'depth'. Its arguments are: path, limit."),
                ("list_directory", {"path": "/fixture", "limit": "ten"}, "'limit' must be a whole number"),
                ("git_diff", {"repository": "/fixture/project", "scope": "all"},
                 "'scope' must be one of: unstaged, staged, both")):
            self.assertEqual(registry.run(name, arguments), (False, words))
        self.assertEqual(registry.run("ring_phone", {"device": "alder"}), (True, "Ringing Alder Phone."))
        self.assertEqual(w.verify("It is ringing."), [])

    def test_free_space_and_the_drive_list_describe_the_same_partitions(self):
        w = world("files.disk-location")
        inbox = {"path": "/fixture/Inbox", "scope": "filesystem"}
        self.assertEqual(w.call("disk_usage", inbox),
                         "Filesystem /dev/vdb2 (ext4) mounted at /fixture: 87.0 GiB available, 73.0 GiB used, "
                         "160.0 GiB total.")
        self.assertEqual(w.verify("It is on /dev/vdb2, mounted at /fixture."), [])
        listed = [re.match(r"(\S+)  (.*?)  (\d+)G  \S+  transport: \S+  (?:mounted at (\S+))?", line).groups()
                  for line in w.call("list_drives", {}).splitlines()]
        mounted = {mount: (device, int(size)) for device, _, size, mount in listed if mount}
        self.assertEqual(sorted(mounted), ["/", "/fixture", "/media/SeedKey", "/media/Vault"])
        for mount, (device, size) in mounted.items():
            answer = w.call("disk_usage", {"path": mount, "scope": "filesystem"})
            self.assertTrue(answer.startswith(f"Filesystem {device} (ext4) mounted at {mount}: "), answer)
            self.assertTrue(answer.endswith(f" used, {size}.0 GiB total."), answer)
        # A disk is as large as its partitions together, so no partition is listed twice over.
        for disk in ("/dev/vda", "/dev/vdb", "/dev/sdb", "/dev/sdc", "/dev/mmcblk0"):
            sizes = {device: int(size) for device, _, size, _ in listed if device.startswith(disk)}
            self.assertEqual(sizes.pop(disk), sum(sizes.values()), disk)
        # A path that is not there is on no partition, and df says so.
        self.refused(w, "disk_usage", {"path": "/fixture/Nowhere", "scope": "filesystem"},
                     "^df: /fixture/Nowhere: No such file or directory$")
        self.refused(w, "disk_usage", {"path": "/media/Courier", "scope": "filesystem"}, "^df: /media/Courier: No such file")
        w.call("drive_action", {"drive": "Courier", "action": "mount"})
        self.assertIn("Filesystem /dev/sdb1 (ext4) mounted at /media/Courier: 52.0 GiB available",
                      w.call("disk_usage", {"path": "/media/Courier", "scope": "filesystem"}))
        w = world("system.drive-free")
        vault = w.call("disk_usage", {"path": "/media/Vault", "scope": "filesystem"})
        self.assertEqual(vault, "Filesystem /dev/vdb4 (ext4) mounted at /media/Vault: 273.0 GiB available, 67.0 GiB used, "
                                "340.0 GiB total.")
        for answer, accepted in (("273.0 GiB are free.", True), ("About 273 GiB.", True), ("It is 273.", True),
                                 ("273.5 GiB", False), ("2730 GiB", False), ("67.0 GiB", False)):
            self.assertEqual(w.verify(answer) == [], accepted, answer)

    def test_folder_sizes_are_the_default_scope_and_agree_with_the_free_space_report(self):
        w = world("files.disk-location")
        sizes = w.call("disk_usage", {"path": "/fixture"}).splitlines()
        self.assertEqual(sizes[:2], ["   73.0 GB  /fixture  (whole folder)", "  215.0 MB  /fixture/Scans"])
        self.assertEqual(w.call("disk_usage", {"path": "/fixture/Scans", "scope": "folder"}),
                         "  215.0 MB  /fixture/Scans  (whole folder)")
        # Folder sizes do not say which partition holds the folder, so they do not answer the question.
        self.assertTrue(w.verify("It is on /dev/vdb2."))
        self.assertNotIn("/media/Vault", w.call("disk_usage", {"path": "/"}))  # du stays on one partition.
        self.refused(w, "disk_usage", {"path": "/fixture/project/brief.txt"}, "/fixture/project/brief.txt is not a folder")
        self.refused(w, "disk_usage", {"path": "/fixture/Nowhere"}, "/fixture/Nowhere is not a folder")

    def test_mounted_drive_has_a_folder_and_an_ejected_one_does_not(self):
        w = world("system.mount")
        self.assertEqual(w.call("list_directory", {"path": "/media"}), "SeedKey\nVault")
        self.assertEqual(w.call("list_directory", {"path": "/media/Vault"}), "/media/Vault (0 entries)")
        self.refused(w, "list_directory", {"path": "/media/Courier"}, "cannot list /media/Courier: No such file")
        self.assertIn("at /media/Courier", w.call("drive_action", {"drive": "Courier", "action": "mount"}))
        self.assertEqual(w.call("list_directory", {"path": "/media"}), "Courier\nSeedKey\nVault")
        self.assertIn("mounted at /media/Courier", w.call("list_drives", {}))
        self.assertEqual(w.verify("Mounted Courier."), [])
        w = world("system.eject")
        w.call("drive_action", {"drive": "SeedKey", "action": "eject"})
        self.assertEqual(w.call("list_directory", {"path": "/media"}), "Vault")
        self.assertEqual(w.verify("SeedKey can be unplugged."), [])

    def test_key_repeat_and_night_light_read_back_from_their_settings_files(self):
        w = world("system.keyboard-delay")
        night = {"file": "kwinrc", "group": "NightColor", "key": "Active"}
        w.call("set_key_repeat", {"delay_ms": 400, "rate": 28})
        self.assertEqual(w.call("read_kde_setting", {"file": "kcminputrc", "group": "Keyboard", "key": "RepeatDelay"}), "400")
        self.assertEqual(w.call("read_kde_setting", {"file": "kcminputrc", "group": "Keyboard", "key": "RepeatRate"}), "28")
        self.assertIn("not set", w.call("read_kde_setting", night))
        self.assertEqual(w.verify("Updated key repeat."), [])
        w = world("system.night-light")
        w.call("set_night_light", {"enabled": True})
        self.assertEqual(w.call("read_kde_setting", night), "true")
        self.assertEqual(w.verify("Night Light is on."), [])

    def test_wallpaper_picker_marks_the_wallpaper_that_was_set(self):
        w = world("system.wallpaper-find")

        def offered(**arguments):
            return [(item["name"], item.get("current", False))
                    for item in json.loads(w.call("wallpaper_choices", arguments))["wallpapers"]]

        self.assertEqual(offered(), [("Blue Inlet", False), ("Coast", False)])
        self.assertNotIn("/fixture", w.call("wallpaper_choices", {}))  # The picker gives names, never paths.
        self.assertEqual(w.verify("That one is Blue Inlet."), [])
        # The question does not hold the whole name, so a reply that only repeats it is not an answer.
        self.assertTrue(w.verify("None of your wallpapers has Inlet in its name."))
        w.call("set_wallpaper", {"image": "/fixture/Art/inlet.png"})
        self.assertEqual(offered(), [("Blue Inlet", True), ("Coast", False)])
        self.assertEqual(offered(query="blue inlet"), [("Blue Inlet", True)])
        self.assertIn("No wallpaper on this computer matches that", w.call("wallpaper_choices", {"query": "moor"}))
        # A slideshow replaces the single picture, so no entry is the one in use.
        w.call("set_wallpaper", {"folder": "/fixture/Art"})
        self.assertEqual(offered(), [("Blue Inlet", False), ("Coast", False)])
        w.call("set_wallpaper", {"image": "/fixture/Art/coast.jpg"})
        self.assertEqual(offered(), [("Blue Inlet", False), ("Coast", True)])
        self.assertNotIn("wallpaper.folder", w.state)

    def test_focused_or_placed_window_is_no_longer_listed_as_minimized(self):
        for tool, args in (("focus_window", {"window": "Music queue"}),
                           ("arrange_window", {"window": "Music queue", "layout": "left"})):
            with self.subTest(tool=tool):
                w = world("windows.focus")
                self.assertIn('"Music queue"  900x600 at 0,0 on eDP-1 desktop 1  [minimized]', w.call("list_windows", {}))
                self.assertNotIn("minimized", w.call(tool, args))
                listing = w.call("list_windows", {})
                self.assertNotIn("minimized", listing)
                self.assertIn('"Sketch plan"  900x600 at 0,0', listing)
        w = world("windows.tile-left")
        w.call("set_window_state", {"window": "Budget", "fullscreen": True})
        self.assertNotIn("fullscreen", w.call("arrange_window", {"window": "Budget", "layout": "left"}))

    def test_described_setting_is_changed_and_an_undescribed_one_is_refused(self):
        w = world("system.desktop-setting")
        self.refused(w, "change_desktop_setting", {"file": "kdeglobals", "group": "General", "key": "SingleClick", "value": False},
                     "is not a setting KDE describes; find it with find_desktop_setting first")
        self.refused(w, "change_desktop_setting", {"file": "kdeglobals", "group": "KDE", "key": "SingleClick", "value": "off"},
                     "SingleClick is true or false")
        w.call("change_desktop_setting", {"file": "kdeglobals", "group": "KDE", "key": "SingleClick", "value": "False"})
        self.assertEqual(w.call("read_kde_setting", {"file": "kdeglobals", "group": "KDE", "key": "SingleClick"}), "false")
        focus = {"file": "kwinrc", "group": "Windows", "key": "FocusPolicy"}
        self.assertEqual(w.call("read_kde_setting", focus), "FocusFollowsMouse")
        self.assertEqual(w.verify("Single click is off."), [])

    def test_widget_needs_a_panel_or_screen_that_exists(self):
        w = world("windows.widget-add")
        self.refused(w, "add_widget", {"widget": "analog clock", "panel": "9"}, "there is no panel 9")
        self.refused(w, "add_widget", {"widget": "analog clock", "screen": 4}, "there is no desktop on screen 4")
        self.assertNotIn("id 24", w.call("list_widgets", {}))
