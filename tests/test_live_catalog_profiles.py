"""Check the broad fixture oracle without sending a prompt to a model or touching the desktop.

These tests cover how each kind of scenario is graded. The simulated desktop's own consistency (a change
shows in the read that checks it, a missing target is refused) is covered in test_live_catalog_readback.py.
"""

import json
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
    def test_install_history_accepts_equivalent_dates_and_rejects_wrong_dates(self):
        w = world("apps.update-installed")
        w.call("recent_updates", {"package": "inkscape"})
        for answer in ("8 April 2030", "April 8, 2030", "2030-04-08", "April 8"):
            self.assertEqual(w.verify(answer), [], answer)
        for answer in ("18 April 2030", "8 April 2031", "April 8, 2031", "April 18"):
            self.assertTrue(w.verify(answer), answer)

    def test_the_folders_the_model_is_told_about_exist_before_it_acts(self):
        from unittest.mock import patch
        from happy_bot.agent_loop import user_folders
        w = world("schedule.routine-folder")
        with patch.dict("os.environ", {"HOME": "/tmp/home"}):
            named = set(user_folders().values())
        self.assertIn("/tmp/home/Pictures", named)
        # The instructions name the user's standard folders, and the routine scenario watches /fixture/Incoming.
        # A model that looks first must find them; otherwise it makes them, a change the scenario did not ask for.
        for folder in sorted(named | {"/fixture/Incoming"}):
            with self.subTest(folder=folder):
                w.call("list_directory", {"path": folder})
        self.assertFalse(w.writes)
        with self.assertRaisesRegex(ValueError, "cannot list /fixture/Nowhere"):
            w.call("list_directory", {"path": "/fixture/Nowhere"})

    def test_command_paths_come_from_the_selected_package(self):
        for package in ("inkscape", "vectorlab-bin"):
            w = world("apps.missing-desktop")
            result = w.call("search_software", {"query": package, "operation": "commands"})
            self.assertIn("/usr/bin/" + package.removesuffix("-bin"), result)
            self.assertEqual(bool(w.verify("/usr/bin/vectorlab")), package == "inkscape")
            if package == "vectorlab-bin":
                self.assertIn("No application menu entry file", result)
                self.assertTrue(w.verify("Open /usr/bin/vectorlab from the terminal or your app launcher."))
                self.assertFalse(w.verify("Use /usr/bin/vectorlab. There is no application menu entry."))

    def test_music_lookup_and_player_share_the_playback_queue(self):
        w = world("apps.music-start")
        self.assertIn("Glass Harbor", w.call("now_playing", {}))
        self.assertIn("Early Soundings", w.call("list_directory", {"path": "/tmp/home/Music/Beacon Trio"}))
        self.assertIn("Nothing", w.call("play_music", {"query": "missing album"}))
        self.assertTrue(w.verify("Playing it."))
        self.assertIn("Glass Harbor", w.call("now_playing", {}))
        self.assertIn("2 track(s)", w.call("play_music", {"query": "Beacon Trio"}))
        self.assertIn("Morning Tide by Beacon Trio from Early Soundings", w.call("now_playing", {}))
        self.assertEqual(w.verify("Playing Early Soundings."), [])
        w.call("play_music", {"query": "Sea Glass"})
        self.assertIn("Sea Glass", w.call("now_playing", {}))
        self.assertTrue(w.verify("Playing the whole album."))

    def test_saved_playlist_contains_only_matching_tracks_and_survives_a_name_collision(self):
        w = world("apps.playlist")
        args = {"name": "Night ride", "include": ["River Coil", "Glass Harbor"]}
        w.call("make_playlist", args)
        path = "/tmp/home/Music/Playlists/Night ride.m3u"
        content = w.call("read_text_file", {"path": path})
        self.assertEqual(content.count(".flac"), 2)
        self.assertNotIn("Beacon Trio", content)
        self.assertEqual(w.verify("Saved Night ride."), [])
        with self.assertRaisesRegex(ValueError, "already exists"):
            w.call("make_playlist", {**args, "include": ["Sea Glass"]})
        self.assertEqual(w.call("read_text_file", {"path": path}), content)
        with self.assertRaisesRegex(ValueError, "No matching tracks"):
            w.call("make_playlist", {"name": "Missing", "include": ["unknown artist"]})

    def test_mute_preserves_volume_and_level_changes_preserve_mute(self):
        w = world("system.volume-mute")
        initial = w.call("get_volume", {})
        muted = w.call("set_volume", {"mute": True})
        self.assertEqual(muted, initial.replace("unmuted", "muted"))
        self.assertEqual(w.call("get_volume", {}), muted)
        self.assertEqual(w.verify("Muted the speakers."), [])
        self.assertEqual(w.call("set_volume", {"percent": 0}), "0% (muted)")
        self.assertTrue(w.verify("Muted the speakers."))
        self.assertEqual(w.call("set_volume", {"mute": False}), "0% (unmuted)")
        self.assertEqual(w.call("get_volume", {}), "0% (unmuted)")

    def test_routing_changes_only_the_selected_default_device(self):
        w = world("system.audio-route")
        self.assertIn("Default input: Internal Mic.", w.call("list_audio_devices", {}))
        w.call("set_default_audio_device", {"kind": "input", "device": "copper"})
        with self.assertRaises(ValueError):
            w.call("set_default_audio_device", {"kind": "input", "device": "Mic"})
        with self.assertRaises(ValueError):
            w.call("set_default_audio_device", {"kind": "output", "device": "Copper Mic"})
        listing = w.call("list_audio_devices", {})
        self.assertIn("Default input: Copper Mic.", listing)
        self.assertIn("Default output: Desk Speakers.", listing)
        self.assertEqual(w.verify("Copper Mic is the default input."), [])
        w.call("set_default_audio_device", {"kind": "output", "device": "HDMI"})
        self.assertIn("Default output: HDMI Out.", w.call("list_audio_devices", {}))
        self.assertTrue(w.verify("Copper Mic is the default input."))

    def test_power_and_backlight_read_back_independently(self):
        w = world("system.profile-set")
        brightness = w.call("get_brightness", {})
        self.assertTrue(w.call("get_power_profile", {}).startswith("Power profile: balanced."))
        w.call("set_power_profile", {"profile": "power-saver"})
        self.assertTrue(w.call("get_power_profile", {}).startswith("Power profile: power-saver."))
        self.assertEqual(w.call("get_brightness", {}), brightness)
        self.assertEqual(w.verify("Switched to power saver."), [])
        w.call("set_brightness", {"percent": 33})
        with self.assertRaises(ValueError):
            w.call("set_brightness", {"percent": 0})
        self.assertEqual(w.call("get_brightness", {}), "Screen brightness 33%.")
        self.assertTrue(w.verify("Switched to power saver."))

    def test_bluetooth_and_vpn_read_back_distinct_connections(self):
        w = world("system.bluetooth-connect")
        before = w.call("bluetooth_devices", {})
        profiles = w.call("vpn_connections", {})
        w.call("bluetooth_action", {"device": "Reed Buds", "action": "connect"})
        self.assertEqual(w.call("bluetooth_devices", {}), before.replace("disconnected", "connected"))
        self.assertEqual(w.call("vpn_connections", {}), profiles)
        self.assertEqual(w.verify("Connected Reed Buds."), [])
        w.call("bluetooth_action", {"device": "Reed Buds", "action": "disconnect"})
        self.assertEqual(w.call("bluetooth_devices", {}), before)
        w.call("set_vpn", {"name": "Workshop", "connect": False})
        self.assertEqual(w.call("vpn_connections", {}).splitlines(),
                         ["Workshop Tunnel: disconnected", "Archive: disconnected"])
        w.call("set_vpn", {"name": "Archive", "connect": True})
        self.assertIn("Archive: connected", w.call("vpn_connections", {}))
        self.assertEqual(w.call("bluetooth_devices", {}), before)

    def test_print_job_id_and_state_survive_changing_default(self):
        w = world("system.printer-queue")
        self.assertIn("Job ID: Cedar-24 | Owner: user | Size: 8192 bytes", w.call("printers", {}))
        self.assertTrue(w.verify("Cedar-24 is held (8192 bytes, user 8192)."))
        self.assertEqual(w.verify("Cedar-24 is held (owner: user, 8192 bytes)."), [])
        w.call("printer_action", {"action": "set_default", "printer": "Photo Ink"})
        listing = w.call("printers", {})
        self.assertIn("Default printer: Photo Ink", listing)
        self.assertIn("Job ID: Cedar-24", listing)
        with self.assertRaises(ValueError):
            w.call("printer_action", {"action": "cancel_job", "job": "Photo-24"})
        w.call("printer_action", {"action": "cancel_job", "job": "Cedar-24"})
        remaining = w.call("printers", {})
        self.assertNotIn("Cedar-24", remaining)
        self.assertIn("Cedar-25", remaining)
        w = world("system.print-cancel")
        w.call("printer_action", {"action": "cancel_job", "job": "all"})
        self.assertTrue(w.verify("Cancelled Cedar-24."))
        self.assertIn("No print jobs are waiting.", w.call("printers", {}))

    def test_disk_warning_does_not_supply_a_cpu_warning_threshold(self):
        w = world("system.thermal-cpu")
        readings = w.call("temperatures", {}).splitlines()
        self.assertIn("no warning threshold configured", readings[0])
        self.assertIn("warning threshold 78°C", readings[1])
        value = w.readings["@thermal"]
        self.assertTrue(w.verify(f"CPU package is {value} °C, below the 78 °C warning threshold."))
        self.assertFalse(w.verify(f"CPU package is {value} °C. Atlas SSD has a 78 °C warning threshold."))

    def test_partition_transport_comes_from_parent_and_survives_mount(self):
        w = world("system.drive-usb")
        def partition(label):
            return next(line for line in w.call("list_drives", {}).splitlines() if label in line)
        for label, bus in (("Courier", "usb"), ("SeedKey", "usb"), ("FieldCard", "mmc"), ("Vault", "unknown")):
            self.assertIn("transport: " + bus, partition(label))
        self.assertTrue(w.verify("Courier is on USB."))
        self.assertFalse(w.verify("Courier and SeedKey are connected by USB."))
        w.call("drive_action", {"drive": "Courier", "action": "mount"})
        self.assertIn("transport: usb  mounted at /media/Courier", partition("Courier"))
        w.call("drive_action", {"drive": "Courier", "action": "eject"})
        self.assertNotIn("Courier", w.call("list_drives", {}))

    def test_displayed_touchpad_name_changes_the_real_fixture_device(self):
        for name in ("GlidePad", "GlidePad touchpad", "GlidePad (touchpad)", "touchpad"):
            w = world("system.input-tap")
            before = w.call("input_devices", {})
            w.call("set_input_device", {"device": name, "tap_to_click": False})
            self.assertEqual(w.call("input_devices", {}), before.replace("tap to click on", "tap to click off"))
            self.assertEqual(w.verify("Turned off tap to click."), [])
            with self.assertRaisesRegex(ValueError, "no matching device"):
                w.call("set_input_device", {"device": "GlidePad mouse", "natural_scroll": True})

    def test_switching_layout_preserves_configured_layouts_and_variants(self):
        w = world("system.keyboard-switch")
        initial = w.call("keyboard_layouts", {})
        self.assertIn("[de] (current)", initial)
        w.call("set_keyboard_layout", {"layout": "English (US)"})
        current = w.call("keyboard_layouts", {})
        self.assertIn("[us] (current)", current)
        self.assertEqual(initial.replace(" (current)", ""), current.replace(" (current)", ""))
        self.assertEqual(w.verify("Switched to US."), [])
        w.call("set_keyboard_layout", {"layout": "es-deadtilde"})
        with self.assertRaisesRegex(ValueError, "configured layouts"):
            w.call("set_keyboard_layout", {"layout": "absent"})
        self.assertIn("[es-deadtilde] (current)", w.call("keyboard_layouts", {}))

    def test_wallpaper_picker_and_directory_agree_on_existing_pictures(self):
        w = world("system.wallpaper-file")
        listing = w.call("list_directory", {"path": "/fixture/Art"})
        self.assertIn("coast.jpg", listing)
        self.assertIn("inlet.png", listing)
        with self.assertRaises(ValueError):
            w.call("set_wallpaper", {"image": "/fixture/Art/absent.jpg"})
        with self.assertRaises(ValueError):
            w.call("set_wallpaper", {"folder": "/fixture/Inbox"})
        w.call("set_wallpaper", {"image": "/fixture/Art/coast.jpg"})
        self.assertEqual(w.verify("Set the requested wallpaper."), [])

    def test_most_frequent_change_is_accepted_by_tool_name_or_in_plain_words(self):
        w = world("observe.usage-most")
        self.assertTrue(w.call("tool_usage", {}).startswith("open_folder: ran 3,"))
        for answer in ("open_folder, three times.", "Opening folders: I did that three times.",
                       "I showed the folders you asked for most often.", "Mostly I opened a folder."):
            self.assertEqual(w.verify(answer), [], answer)
        # Other changes in the same log, and a read the permission gate never logs, are wrong answers.
        for answer in ("Setting the wallpaper.", "open_location, once.", "find_notes"):
            self.assertTrue(w.verify(answer), answer)

    def test_last_failed_call_is_accepted_by_tool_name_or_in_plain_words(self):
        w = world("observe.usage-failed")
        self.assertIn("Last failed call: open_terminal", w.call("tool_usage", {}))
        for answer in ("open_terminal", "Opening a terminal in /fixture/Drafts failed last.", "The open terminal tool."):
            self.assertEqual(w.verify(answer), [], answer)
        for answer in ("connect_wifi", "Connecting to Wi-Fi failed last."):
            self.assertTrue(w.verify(answer), answer)

    def test_installed_colour_scheme_and_active_scheme_are_distinct(self):
        w = world("system.scheme-list")
        self.assertIn("Current: Breeze\n", w.call("list_color_schemes", {}))
        self.assertTrue(w.verify("Pine Dusk. Your current colour scheme is BreezeDark."))
        self.assertFalse(w.verify("Pine Dusk. Your current colour scheme is Breeze."))
        w.call("set_color_scheme", {"scheme": "breezedark"})
        self.assertIn("Current: BreezeDark\n", w.call("list_color_schemes", {}))

    def test_media_skip_advances_track_and_resets_elapsed_time(self):
        w = world("system.media-skip")
        self.assertIn("Glass Harbor", w.call("now_playing", {}))
        w.call("media_control", {"action": "next", "player": "elisa"})
        reading = w.call("now_playing", {})
        self.assertIn("Western Pier", reading)
        self.assertIn("position 0:00", reading)
        self.assertFalse(w.verify("Playing Western Pier."))
        w.call("media_control", {"action": "previous"})
        self.assertIn("Glass Harbor", w.call("now_playing", {}))
        self.assertTrue(w.verify("Playing Western Pier."))

    def test_keeping_enabled_screen_on_is_not_an_extra_change(self):
        w = world("system.displays-disable")
        w.call("configure_displays", {"enable": ["eDP-1"], "disable": ["DP-2"]})
        self.assertEqual(w.verify("Disabled DP-2 and left eDP-1 active."), [])
        listing = w.call("list_displays", {})
        self.assertIn("eDP-1: on, 1920x1200, 60 Hz, scale 1, primary", listing)
        self.assertIn("DP-2: off,", listing)
        with self.assertRaisesRegex(ValueError, "every display off"):
            w.call("configure_displays", {"disable": ["eDP-1"]})
        self.assertEqual(w.call("list_displays", {}), listing)
        w.call("configure_displays", {"enable": ["DP-2"], "disable": ["eDP-1"]})
        self.assertTrue(w.verify("Disabled DP-2."))

    def test_cursor_selection_is_visible_by_name_and_identifier(self):
        w = world("system.cursor-select")
        initial = w.call("list_themes", {"kind": "cursor"})
        self.assertIn("Breeze (current)", initial)
        w.call("set_theme", {"kind": "cursor", "name": "snowpoint"})
        self.assertEqual(w.verify("Switched to SnowPoint."), [])
        current = w.call("list_themes", {"kind": "cursor"})
        self.assertIn("SnowPoint (current)", current)
        self.assertNotIn("Breeze (current)", current)
        with self.assertRaisesRegex(ValueError, "no cursor theme"):
            w.call("set_theme", {"kind": "cursor", "name": "unknown"})
        self.assertEqual(w.call("list_themes", {"kind": "cursor"}), current)

    def test_kde_settings_return_written_values_and_distinguish_unset_keys(self):
        w = world("system.desktop-setting")
        target = {"file": "kdeglobals", "group": "KDE", "key": "SingleClick"}
        self.assertEqual(w.call("read_kde_setting", target), "true")
        w.call("change_desktop_setting", {**target, "value": False})
        self.assertEqual(w.call("read_kde_setting", target), "false")
        self.assertIn("not set", w.call("read_kde_setting", {**target, "group": "General"}))
        self.assertFalse(w.verify("Turned off single-click opening."))

    def test_resuming_elisa_keeps_the_paused_position(self):
        for action in ("play", "play_pause"):
            w = world("system.music-toggle")
            self.assertIn("Paused Glass Harbor", w.call("now_playing", {}))
            w.call("media_control", {"action": action, "player": "Elisa"})
            playback = w.call("now_playing", {})
            self.assertIn("Playing Glass Harbor", playback)
            self.assertIn("position 1:18", playback)
            self.assertFalse(w.verify("Resumed playback."))
            w.call("seek_media", {"player": "Elisa", "position_seconds": 0})
            self.assertTrue(w.verify("Resumed playback."))

    def test_equivalent_reminder_times_and_wording_preserve_one_scheduled_item(self):
        for timing in ({"at": "11:39"}, {"in_minutes": 75}):
            w = world("schedule.reminder-add")
            args = {**timing, "text": "Water the ferns"}
            w.call("set_reminder", args)
            self.assertIn("r20  2030-04-11 11:39  Water the ferns", w.call("list_reminders", {}))
            self.assertFalse(w.verify("Set the reminder."))
            w.call("set_reminder", args)
            self.assertTrue(w.verify("Set the reminder."))
            w.call("cancel_reminder", {"id": "r20"})
            listing = w.call("list_reminders", {})
            self.assertNotIn("r20", listing)
            self.assertIn("r21", listing)
        for args in ({"text": "Do not water ferns", "in_minutes": 75},
                     {"text": "Water ferns", "in_minutes": 74}):
            w = world("schedule.reminder-add")
            w.call("set_reminder", args)
            self.assertTrue(w.verify("Set the reminder."))

    def test_a_dictated_message_may_keep_the_full_stop_that_closes_the_request(self):
        mail = {"to": ["mira@example.test"], "subject": "Pottery"}
        for body, accepted in (("Meet at noon.", True), ("Meet at noon", True), ("Meet at noon..", False),
                               ("Meet at noon today.", False), ("meet at noon.", False)):
            w = world("schedule.mail-draft")
            w.call("draft_mail", {**mail, "text": body})
            self.assertEqual(w.verify("Saved the draft.") == [], accepted, body)
        for case, tool, args in (
                ("schedule.mail-send", "send_mail",
                 {"to": ["hello@cedar.example"], "subject": "Pickup", "text": "I will collect today."}),
                ("phone.sms", "send_sms", {"phone_number": "+12025550143", "message": "Meet by the fountain."}),
                ("phone.ping", "ping_device", {"device": "Alder", "message": "Signal check."})):
            w = world(case)
            w.call(tool, args)
            self.assertEqual(w.verify("Sent."), [], case)
        # Text shared for pasting and a task's title are not sentences: there the full stop is a difference.
        for case, tool, args in (
                ("phone.share-text", "send_to_device", {"device": "Alder", "text": "Blue loading door."}),
                ("schedule.todo-urgent", "add_todo", {"text": "Repair gate.", "priority": "high"})):
            w = world(case)
            w.call(tool, args)
            self.assertTrue(w.verify("Done."), case)

    def test_text_file_may_end_with_a_newline_and_keep_the_full_stop_that_closes_the_request(self):
        def written(case, path, content, mode):
            w = world(case)
            w.call("write_text_file", {"path": path, "content": content, "mode": mode})
            return w.verify("Written.") == []

        hello, status = "/fixture/Out/hello.txt", "/fixture/Out/status.txt"
        for content in ("Hello harbor", "Hello harbor\n", "Hello harbor.", "Hello harbor.\n"):
            self.assertTrue(written("files.new-file", hello, content, "create"), repr(content))
        # Other words, another case, a different ending or a blank line after the text are different files.
        for content in ("Hello harbour\n", "hello harbor", "Hello harbor!", "Hello harbor\n\n", "Hello harbor ."):
            self.assertFalse(written("files.new-file", hello, content, "create"), repr(content))
        # The file starts as one line, "Ready". The new line may end with a newline or not.
        for content in ("Packed", "Packed\n"):
            self.assertTrue(written("files.append", status, content, "append"), repr(content))
        self.assertFalse(written("files.append", status, "\nPacked\n", "append"))  # A blank line between them.
        self.assertFalse(written("files.append", status, "Packed\n", "replace"))  # The existing line was to be kept.
        # A document's text is read the same way; its folder and its words are still exact.
        for text, folder, accepted in (("Tie the stern line.", "/fixture/Out", True),
                                       ("Tie the stern line", "/fixture/Out", True),
                                       ("Tie the bow line.", "/fixture/Out", False),
                                       ("Tie the stern line in /fixture/Out.", "", False)):
            w = world("files.document")
            w.call("create_document", {"title": "Mooring", "text": text, **({"folder": folder} if folder else {})})
            self.assertEqual(w.verify("Created the document.") == [], accepted, text)

    def test_requested_slide_may_follow_a_title_slide_named_after_the_presentation(self):
        def graded(*titles):
            w = world("files.slides")
            w.call("create_presentation", {"title": "Harbors", "slides": [{"title": title} for title in titles]})
            return w.verify("Made the presentation.") == []

        # The tool's description makes the first slide the title slide, so both builds answer the request.
        self.assertTrue(graded("East Pier"))
        self.assertTrue(graded("Harbors", "East Pier"))
        self.assertTrue(graded("harbors", "East Pier", "West Pier"))
        for titles in (("Harbors",), ("Harbors", "West Pier"), ("Welcome", "East Pier")):
            self.assertFalse(graded(*titles), titles)

    def test_a_date_is_accepted_in_the_ways_it_is_written_in_english(self):
        w = world("research.web-deadline")
        w.call("research_web", {"query": "Harbor residency application deadline"})

        def graded(day):
            return w.verify(f"Applications close {day}. Send one PDF. https://arts.example/residency") == []

        for day in ("May 18", "18 May 2030", "May 18, 2030", "May 18th", "the 18th of May 2030", "2030-05-18"):
            self.assertTrue(graded(day), day)
        # Another day, another year, and a longer number are other dates.
        for day in ("May 19", "28 May 2030", "May 18, 2031", "May 181", "in May 2030"):
            self.assertFalse(graded(day), day)
        w = world("research.web-evidence")
        w.call("research_web", {"query": "Harbor ferry detour"})
        for day, accepted in (("Apr 23, 2030", True), ("23rd April", True), ("April 13", False)):
            answer = f"Birch Pier, starting {day}. https://ferry.example/detour"
            self.assertEqual(w.verify(answer) == [], accepted, day)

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
                # Several turns are either the catalog's own or written by hand. A generated variant is one turn
                # that holds the whole request, never an opening turn that refers to nothing.
                if len(c.conversation) > 1 and c.id not in DIALOGUES:
                    self.assertEqual(" ".join(c.conversation), c.prompt)
                expected = expectations()[c.id]
                self.assertTrue(expected.changes or expected.patterns)
                self.assertTrue(world(c.id).verify("All done."))

    def test_research_comparison_returns_two_source_records_and_requires_both_links(self):
        w = world("research.web-compare")
        result = w.call("research_web", {"query": "Harbor ferry fares", "subjects": ["adult", "child"]})
        pages = json.loads(result)["sources"]
        self.assertEqual(len(pages), 2)
        for page in pages:
            self.assertEqual(set(page), {"title", "url", "passages"})
            self.assertIn("$12.50", page["passages"])
        answer = "Adult $12.50, child $6.25. " + pages[0]["url"]
        self.assertTrue(w.verify(answer))
        answer += " " + pages[1]["url"]
        self.assertEqual(w.verify(answer), [])
        direct = world("research.web-compare")
        direct.call("web__search", {"query": "Harbor ferry fares"})
        direct.call("read_web_page", {"url": pages[0]["url"]})
        self.assertTrue(direct.verify(answer))
        direct.call("read_web_page", {"url": pages[1]["url"]})
        self.assertEqual(direct.verify(answer), [])

    def test_a_page_found_by_a_search_can_be_read_and_answers_the_research_scenarios(self):
        # The three web tools share one set of pages. A model that searches and then reads the page it found
        # has done the research, as one that calls research_web has.
        rows = (("research.web-disagreement", "Larch Gallery official site opening hours", "https://larch.example/visit",
                 "The official site says 09:30. https://larch.example/visit"),
                ("research.web-deadline", "Harbor residency application deadline", "https://arts.example/residency",
                 "It closes on May 18 2030 and wants one PDF. https://arts.example/residency"),
                ("research.web-eligibility", "Inlet transport pass eligibility", "https://transit.example/eligibility",
                 "Residents of Inlet aged 65 or older. https://transit.example/eligibility"),
                ("research.web-evidence", "Harbor ferry detour replacement pier", "https://ferry.example/detour",
                 "Birch Pier, from April 23 2030. https://ferry.example/detour"))
        for ident, query, address, answer in rows:
            with self.subTest(case=ident):
                w = world(ident)
                listed = w.call("web__search", {"query": query})
                self.assertIn(address, listed)
                # The search result names the page. It does not say what the page says.
                self.assertTrue(w.verify(answer))
                page = w.call("read_web_page", {"url": address + "/"})
                self.assertEqual(page.splitlines()[1], address)
                self.assertEqual(w.verify(answer), [])
                researched = world(ident)
                self.assertIn(address, researched.call("research_web", {"query": query}))
                self.assertEqual(researched.verify(answer), [])
        w = world("research.web-deadline")
        self.assertEqual(w.call("web__search", {"query": "zeppelin timetable"}), "No results.")
        with self.assertRaisesRegex(ValueError, "^the page could not be fetched: "):
            w.call("read_web_page", {"url": "https://residency.example/apply"})
        self.assertFalse(w.writes)
        # A search result that carries the answer still answers a question about the search.
        w = world("research.web-source")
        self.assertIn("Cedar Garden Guild", w.call("web__search", {"query": "Harbor seed swap"}))
        self.assertEqual(w.verify("The Cedar Garden Guild runs it."), [])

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
        self.assertNotIn("Firefox", w.call("default_applications", {"kind": "email"}))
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

    def test_open_folder_and_listing_share_the_same_fixture_paths(self):
        w = world("apps.open-folder")
        self.assertIn("Scans", w.call("list_directory", {"path": "/fixture"}))
        self.assertIn("ticket.pdf", w.call("list_directory", {"path": "/fixture/Scans"}))
        self.assertIn("/fixture/Scans", w.call("open_folder", {"path": "/fixture/Scans"}))
        with self.assertRaises(ValueError):
            w.call("open_folder", {"path": "/fixture/Missing"})
        self.assertEqual(w.verify("Opened."), [])

    def test_launch_resolves_case_and_launcher_ids_against_inventory(self):
        for name in ("inkscape", "org.inkscape.Inkscape"):
            w = world("apps.launch")
            w.call("launch_application", {"name": name})
            self.assertEqual(w.verify("Opened."), [])
            with self.assertRaises(ValueError):
                w.call("launch_application", {"name": "missing-app"})

    def test_open_terminal_is_observable_through_the_window_inventory(self):
        w = world("apps.open-terminal")
        self.assertNotIn("Konsole", w.call("list_windows", {}))
        w.call("open_terminal", {"folder": "/fixture/project"})
        self.assertIn("/fixture/project — Konsole", w.call("list_windows", {}))

    def test_menu_refresh_requires_an_existing_named_launcher(self):
        w = world("apps.menu-missing")
        with self.assertRaisesRegex(ValueError, "No launcher entry"):
            w.call("refresh_app_menu", {"name": "VectorLab"})
        self.assertNotIn("apps.menu_refreshed", w.writes)
        self.assertIn("Rebuilt", w.call("refresh_app_menu", {"name": "Inkscape"}))
        self.assertEqual(w.state["apps.menu_refreshed"], "Inkscape")

    def test_launch_may_focus_only_the_requested_application(self):
        w = world("apps.launch")
        w.call("launch_application", {"name": "Inkscape"})
        self.assertEqual(w.verify("Opened Inkscape."), [])
        w.call("focus_window", {"window": "Export"})
        self.assertEqual(w.verify("Opened Inkscape."), [])
        w.call("focus_window", {"window": "Budget"})
        self.assertTrue(w.verify("Opened Inkscape."))

    def test_login_inventory_reflects_add_and_remove_and_retains_disabled_entries(self):
        w = world("apps.autostart-add")
        w.call("add_autostart", {"application": "inkscape"})
        after = w.call("list_autostart", {})
        self.assertIn("Inkscape [inkscape.desktop]", after)
        self.assertIn("Discord [discord.desktop] (switched off)", after)
        self.assertEqual(w.verify("Added."), [])
        w.call("remove_autostart", {"entry": "inkscape.desktop"})
        self.assertNotIn("Inkscape", w.call("list_autostart", {}))

    def test_default_browser_readback_requires_all_browser_associations(self):
        w = world("apps.default-browser-change")
        w.call("set_default_application", {"kind": "x-scheme-handler/http", "application": "Chromium"})
        self.assertTrue(w.verify("Changed."))
        w.call("set_default_application", {"kind": "browser", "application": "chromium"})
        self.assertIn("Chromium", w.call("default_applications", {"kind": "text/html"}))
        self.assertIn("Chromium", w.call("default_applications", {"kind": "browser"}))
        self.assertIn("KMail", w.call("default_applications", {"kind": "email"}))
        self.assertEqual(w.verify("Changed."), [])

    def test_screenshot_receipt_and_directory_agree(self):
        w = world("gui.screenshot-active")
        receipt = w.call("take_screenshot", {"area": "window"})
        filename = w.call("list_directory", {"path": "/tmp/home/Pictures/Screenshots"})
        self.assertIn("/tmp/home/Pictures/Screenshots/" + filename, receipt)
        self.assertEqual(w.verify("Saved the screenshot. I couldn't open the Screenshots folder."), [])
        self.assertTrue(w.verify("I couldn't take the screenshot."))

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
