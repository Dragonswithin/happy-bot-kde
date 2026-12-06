"""Check that the simulated desktop refuses what the real desktop cannot do, in the production tools' words.

A model that asks for a target that is not there, or for a write the user's account cannot make, must
read what the product would tell it: then it corrects the request, where an invented sentence or a
false success sends it somewhere production never would. Each test takes one family, makes the request,
and expects the production refusal with World.state left as it was. Where the words are Happy Bot's own,
the test also looks for their fixed part in the source of the production module that says them
(live_assistant/production_text.py), so a reworded tool fails here until the fixture follows. Where
production passes on another program's words (the print system, qdbus6, the shell's ping) they were
taken from that program and no source here holds them.

That a search which finds nothing answers as production does is in test_live_catalog_nothing_found.py.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from happy_bot.tools.files import TRASH_BY_MOVE
from live_assistant.catalog import cases
from live_assistant.production_text import said_by
from live_assistant.profiles import World

CATALOG = {c.id: c for c in cases()}
DRAFT = "/fixture/Inbox/draft.md"
WORKSPACES = "Desktops: 1 Studio (current), 2 Review, 3 Slides (presentation). Activities: Workshop (current), Travel."
PING = "3 packets transmitted, 3 received, 0% packet loss, time 2003ms / rtt min/avg/max/mdev = 0.412/0.447/0.502/0.039 ms"


def world(ident="system.mount"):
    return World(CATALOG[ident], 2)


class RefusalTests(unittest.TestCase):
    def refused(self, tool, arguments, expected, before=()):
        w = world()
        for name, earlier in before:
            w.call(name, earlier)
        state, writes = dict(w.state), set(w.writes)
        with self.assertRaises(ValueError) as refusal:
            w.call(tool, arguments)
        said = str(refusal.exception)
        self.assertTrue(said == expected or (expected.endswith("…") and said.startswith(expected[:-1])), (tool, said))
        self.assertEqual((w.state, w.writes), (state, writes), tool)

    def production_says(self, module, *fragments):
        for fragment in fragments:
            self.assertTrue(said_by(module, fragment), (module, fragment))

    def test_system_location_is_not_written_and_does_not_report_success(self):
        denied = "Permission denied"
        self.refused("write_text_file", {"path": "/etc/hosts", "content": "x"}, f"could not write /etc/hosts: {denied}")
        self.refused("make_directory", {"path": "/usr/share/zinc"}, f"could not create /usr/share/zinc: {denied}")
        self.refused("move_path", {"source": DRAFT, "destination": "/usr/share/draft.md"}, f"could not move {DRAFT}: {denied}")
        self.refused("copy_path", {"source": DRAFT, "destination": "/etc/draft.md"}, f"could not copy {DRAFT}: {denied}")
        # A KDE settings file is one in the configuration folder; a path elsewhere and a name that climbs out of
        # it are refused before anything is read or written.
        outside = " is not a settings file in /tmp/home/.config. Give a file name such as kwinrc."
        for file in ("/etc/sddm.conf", "../.bashrc"):
            setting = {"file": file, "group": "Theme", "key": "Current"}
            self.refused("write_kde_setting", {**setting, "value": "x"}, file + outside)
            self.refused("read_kde_setting", setting, file + outside)
        # The tools that make a new file refuse the place before they try.
        self.refused("create_archive", {"paths": [DRAFT], "archive": "/etc/brief.zip"}, "/etc/brief.zip is a system location")
        self.refused("convert_file", {"path": "/fixture/Art/coast.jpg", "to": "png", "output": "/usr/share/coast.png"},
                     "/usr/share/coast.png is a system location")
        self.refused("create_document", {"title": "Mooring", "text": "Tie the stern line", "folder": "/etc"},
                     f"could not write /etc/Mooring.docx: {denied}")
        self.refused("create_document", {"title": "Mooring", "text": "Tie the stern line", "folder": "Notes"},
                     "folder must be a full path")
        self.production_says("tools.files", "could not write ", "could not create ", "could not ")
        self.production_says("tool_storage", " is not a settings file in ", ". Give a file name such as kwinrc.")
        self.production_says("tools.documents", " is a system location")
        self.production_says("tools.office_tools", "folder must be a full path", "could not write ")
        # The home folder is the user's, so the same requests there are carried out.
        w = world()
        self.assertEqual(w.call("write_text_file", {"path": "/tmp/home/notes.txt", "content": "x", "mode": "create"}),
                         "Created /tmp/home/notes.txt (1 characters).")
        # A settings file named by its full path in the configuration folder is the same file as its name.
        w = world("system.kwin-setting")
        w.call("write_kde_setting", {"file": "/tmp/home/.config/kwinrc", "group": "Windows", "key": "FocusPolicy",
                                     "value": "ClickToFocus"})
        self.assertEqual(w.verify("FocusPolicy is ClickToFocus now."), [])

    def test_nothing_is_moved_or_copied_into_a_trash_folder(self):
        for tool, folder in (("move_path", "/tmp/home/.local/share/Trash/files"), ("copy_path", "/media/Vault/.Trash-1000/files")):
            self.refused(tool, {"source": DRAFT, "destination": f"{folder}/draft.md"},
                         TRASH_BY_MOVE.format(path=f"{folder}/draft.md"))
        w = world("files.trash")
        w.call("trash_path", {"path": "/fixture/Inbox/obsolete.txt"})
        self.assertEqual(w.verify("It is in the trash."), [])

    def test_file_search_reads_any_folder_with_the_fixtures_sizes_and_ages(self):
        w = world("files.find-large")
        self.assertEqual(w.call("find_files", {"folder": "/fixture/Scans", "min_size_mb": 100}),
                         "1 files match:\n184.0 MB  2030-03-02  /fixture/Scans/panorama.tif")
        self.assertEqual(w.verify("The file over 100 MB is panorama.tif."), [])
        self.assertEqual(w.call("find_files", {"folder": "/fixture/Scans", "older_than_days": 90, "extensions": ["pdf"]}),
                         "1 files match:\n3.0 MB  2029-11-10  /fixture/Scans/ledger-old.pdf")
        self.assertEqual(w.call("find_files", {"folder": "/fixture/Scans", "newer_than_days": 2}),
                         "1 files match:\n2.0 MB  2030-04-10  /fixture/Scans/carton.png")
        # Every file of the folder is found, as in its listing, and a folder above finds them too.
        everything = w.call("find_files", {"folder": "/fixture/Scans"})
        self.assertTrue(everything.startswith("7 files match:\n"), everything)
        for name in w.call("list_directory", {"path": "/fixture/Scans"}).splitlines():
            self.assertIn("/fixture/Scans/" + name, everything)
        self.assertEqual(w.call("find_files", {"folder": "/fixture", "min_size_mb": 100}).splitlines()[1:],
                         ["184.0 MB  2030-03-02  /fixture/Scans/panorama.tif"])
        # Another folder answers too. A file written during the check is new; one in a hidden folder is not walked.
        inbox = w.call("find_files", {"folder": "/fixture/Inbox"})
        self.assertIn("0.0 MB  2030-03-22  /fixture/Inbox/draft.md", inbox)
        w.call("write_text_file", {"path": "/fixture/Inbox/fresh.txt", "content": "x", "mode": "create"})
        w.call("write_text_file", {"path": "/fixture/Inbox/.cache/old.txt", "content": "x", "mode": "create"})
        self.assertEqual(w.call("find_files", {"folder": "/fixture/Inbox", "newer_than_days": 2}),
                         "1 files match:\n0.0 MB  2030-04-11  /fixture/Inbox/fresh.txt")
        # Production strips a leading dot from an extension and nothing else.
        self.assertEqual(w.call("find_files", {"folder": "/fixture/Scans", "extensions": ["*.pdf"]}), "No files match.")
        self.refused("find_files", {"folder": "/fixture/Zinc"}, "/fixture/Zinc does not exist")
        self.production_says("tools.documents", " files match", "No files match.", " does not exist")

    def test_unknown_desktop_application_and_device_are_refused_as_production_refuses_them(self):
        for tool, arguments, expected in (
                ("desktop_action", {"action": "switch", "desktop": "Zinc"}, f"there is no virtual desktop 'Zinc'. {WORKSPACES}"),
                ("activity_action", {"action": "switch", "name": "Zinc"}, f"there is no activity 'Zinc'. {WORKSPACES}"),
                ("change_panel", {"panel": "9", "height": 40}, "there is no panel 9; list_panels shows the panels"),
                ("launch_application", {"name": "Zinc"},
                 "no installed application matches 'Zinc'. Use list_applications to see what exists."),
                ("set_default_application", {"kind": "browser", "application": " Zinc "},
                 "'Zinc' matches 0 applications (none); give the exact name"),
                ("add_autostart", {"application": "Zinc"}, "'Zinc' matches 0 applications; give the exact name"),
                ("remove_autostart", {"entry": "Zinc"}, "say which entry. Starts at login:\n…"),
                ("drive_action", {"action": "mount", "drive": "Zinc"}, "no drive Zinc. /dev/vda …"),
                ("drive_action", {"action": "eject", "drive": "Vault"},
                 "Vault is an internal drive; only removable drives are handled here"),
                ("bluetooth_action", {"action": "connect", "device": "Zinc"},
                 "say which device (0 match 'zinc'). Known: Reed Buds: paired, disconnected, battery 41%"),
                ("edit_todo", {"id": "t99", "text": "x"}, "That task no longer exists."),
                ("complete_todo", {"item": "zinc"}, "Say which to-do:\nt14: …"),
                ("read_mail", {"id": "m99"}, "This message is no longer in the selected mailbox."),
                ("read_mail", {"id": "m5", "attachment": 1}, "This message has no attachments."),
                ("read_text_file", {"path": "/fixture/Scans"}, "cannot read /fixture/Scans: Is a directory")):
            with self.subTest(tool=tool, arguments=arguments):
                self.refused(tool, arguments, expected)
        self.production_says("tools.workspace", "there is no virtual desktop '", "there is no activity '")
        self.production_says("tools.panels", "there is no panel ", "; list_panels shows the panels")
        self.production_says("tools.apps", "no installed application matches '", "'. Use list_applications to see what exists.")
        self.production_says("tools.defaults", "' matches ", " applications (", "); give the exact name",
                             " applications; give the exact name", "say which entry. ", " already starts at login.")
        self.production_says("tools.devices", "no drive ", " is an internal drive; only removable drives are handled here",
                             "say which device (", "). Known: ")
        self.production_says("tasks", "That task no longer exists.")
        self.production_says("tools.notes", "Say which to-do:\n")
        self.production_says("mail_client", "This message is no longer in the selected mailbox.",
                             "This message has no attachments.", "That attachment number does not exist in this message.")
        self.production_says("tools.observe", "cannot read ")
        self.assertEqual(world().call("add_autostart", {"application": "Syncthing"}), "Syncthing already starts at login.")

    def test_value_out_of_range_and_request_without_a_choice_use_the_tools_words(self):
        for tool, arguments, expected in (
                ("set_volume", {}, "give 'percent' (0 to 150), 'mute' (true or false), or both"),
                ("set_volume", {"percent": 200}, "'percent' must be a number from 0 to 150"),
                ("set_brightness", {"percent": 0}, "'percent' must be a number from 1 to 100"),
                ("set_wallpaper", {}, "give either 'image' (one picture) or 'folder' (a slideshow of its pictures)"),
                ("make_playlist", {"name": "Night", "include": ["zinc"]},
                 "nothing in /tmp/home/Music matches; check the names with list_directory"),
                ("make_playlist", {"name": " ", "include": []},
                 "give a 'name' and 'include': a list of artists, albums, songs or folders"),
                # The calendar tool's sentence, with the example dates in the desktop's own year.
                ("add_event", {"title": "Fair", "start": "2030-04-21", "last_day": "soon"},
                 "last_day must be a date (2030-04-18) or a date and time (2030-04-18T10:00)")):
            with self.subTest(tool=tool, arguments=arguments):
                self.refused(tool, arguments, expected)
        self.production_says("tools.system", "give 'percent' (0 to 150), 'mute' (true or false), or both",
                             "'percent' must be a number from 0 to 150")
        self.production_says("tools.power", "'percent' must be a number from 1 to 100")
        self.production_says("tools.appearance", "give either 'image' (one picture) or 'folder' (a slideshow of its pictures)")
        self.production_says("tools.pim_tools", " must be a date (", ") or a date and time (")
        self.production_says("tools.media", "nothing in ", " matches; check the names with list_directory",
                             "give a 'name' and 'include': a list of artists, albums, songs or folders")

    def test_unknown_control_and_tab_are_refused_as_production_refuses_them(self):
        seen = [("ui_snapshot", {"window": "Export"})]
        self.refused("ui_press", {"window": "Export", "element": "Zinc"},
                     "no control labelled 'Zinc' in \"Export\". Call ui_snapshot to see what is there.", before=seen)
        self.refused("ui_press", {"window": "Export", "element": "e44"},
                     "e44 is not from a current snapshot of this window. Call ui_snapshot again.", before=seen)
        self.refused("ui_press", {"window": "Export", "element": "e6"},
                     "e6 is not from a current snapshot of this window. Call ui_snapshot again.")
        self.refused("switch_tab", {"title": "zinc"}, "no open tab's title contains 'zinc'; use browser_tabs to see them")
        self.refused("switch_tab", {"title": "Field"}, "several tabs match: Field Notes; Field Notes")
        self.refused("close_tabs", {"title": "Field Notes"},
                     "2 tabs match; pass all_matching to close them all: Field Notes; Field Notes")
        self.refused("read_page", {"window": "zinc"}, "no browser window matches 'zinc'")
        self.production_says("tools.gui", "no control labelled '", " is not from a current snapshot of this window. "
                             "Call ui_snapshot again.")
        self.production_says("tools.browser", "no open tab's title contains '", "'; use browser_tabs to see them",
                             "several tabs match: ", " tabs match; pass all_matching to close them all: ",
                             "no browser window matches '")

    def test_network_check_reports_in_the_production_lines(self):
        w = world("shell.network-port")
        self.assertEqual(w.call("network_check", {"host": "press.fixture.test", "port": 631}),
                         f"DNS: press.fixture.test is 192.0.2.63\nPing: {PING}\nPort 631: open (0 ms)")
        self.assertEqual(w.verify("It resolves to 192.0.2.63 and port 631 is open."), [])
        self.assertEqual(w.call("network_check", {"host": "press.fixture.test", "port": 22}).splitlines()[-1],
                         "Port 22: closed or unreachable ([Errno 111] Connection refused)")
        self.assertEqual(len(w.call("network_check", {"host": "press.fixture.test"}).splitlines()), 2)
        w = world("shell.network-timeout")
        self.assertEqual(w.call("network_check", {"host": "archive.fixture.test", "port": 993}),
                         "DNS: archive.fixture.test is 192.0.2.99\nPing: 3 packets transmitted, 0 received, 100% packet "
                         "loss, time 2041ms\nPort 993: closed or unreachable (timed out)")
        self.assertEqual(w.verify("It resolved to 192.0.2.99 and the connection timed out."), [])
        self.assertEqual(w.call("network_check", {"host": "zinc.fixture.test", "port": 80}),
                         "DNS: zinc.fixture.test could not be resolved ([Errno -2] Name or service not known).")
        self.refused("network_check", {"host": "zinc host!"}, "'host' must be a host name or address")

    def test_print_system_and_message_bus_answer_in_their_own_words(self):
        self.refused("printer_action", {"action": "set_default", "printer": "Zinc"}, "lpoptions: Unknown printer or class.")
        self.refused("printer_action", {"action": "cancel_job", "job": "Cedar-99"},
                     "cancel: cancel-job failed: Job #99 does not exist.")
        self.refused("printer_action", {"action": "cancel_job", "job": "zinc"}, 'cancel: Error - unknown destination "zinc".')
        press = {"service": "org.example.Press", "path": "/Press", "method": "org.example.Press.Version"}
        self.assertEqual(world().call("dbus_call", press), "5.4.81")
        self.refused("dbus_call", {**press, "service": "org.example.Zinc"}, "Service 'org.example.Zinc' does not exist.")
        self.refused("dbus_call", {**press, "path": "/Zinc"},
                     "Error: org.freedesktop.DBus.Error.UnknownObject\nNo such object path '/Zinc'")
        self.refused("dbus_call", {**press, "method": "org.example.Press.Reboot"},
                     "Error: org.freedesktop.DBus.Error.UnknownMethod\nNo such method 'Reboot' in interface "
                     "'org.example.Press' at object path '/Press' (signature '')")


if __name__ == "__main__":
    unittest.main()
