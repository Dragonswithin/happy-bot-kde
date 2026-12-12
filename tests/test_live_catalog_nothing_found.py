"""Check what the simulated desktop says when a search finds nothing, without a model or a desktop.

A model that reads "The tool failed" after a search goes looking somewhere else, and one that reads the
fixture's own words learns something production never says. So a read that selects nothing answers as the
production tool does: with its sentence where it has one, and with its refusal where production fails.
Each test takes one tool family, asks for something the fixture does not hold, and expects the production
words with World.state left as it was. said_by() then looks for the fixed part of each sentence in the
source of the production module that says it (live_assistant/production_text.py), so a reworded tool
fails here until the fixture follows.

The row-backed reads are in tests/live_assistant/profiles_rows.py; the calendar, mail, notes, project
and folder reads are built from state in tests/live_assistant/profiles.py. Two answers are another
program's words, which production passes on: journalctl's "-- No entries --", which the product names,
and Docker's "No such container", which no source here holds. The web search is a tool the user
connects, so its empty answer is the fixture's own.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from happy_bot.tools.notes import ELSEWHERE as NOTES_ELSEWHERE
from live_assistant.catalog import cases
from live_assistant.production_text import said_by
from live_assistant.profiles import World
from live_assistant.profiles_rows import NO_WORDS

CATALOG = {c.id: c for c in cases()}
SCOPE = ("Only unread messages were searched. For a general lookup, omit unread to include messages the user has "
         "already opened.")
FILE_HINT = (" This search checks file contents. It does not establish whether a filename exists. If looking for a "
             "file by name, use list_directory on the relevant folder before reporting it missing.")
NO_LAUNCHER = ("' exists in any application folder. Either the install did not finish, or the package has no desktop "
               "entry (check that the package is installed and how it is started).")
NO_PHOTO = ("No photo in the user's picture folders matches that. This photo search knows dates, places, cameras and "
            "folder or file names only, not what the pictures show.")
NO_PASSAGE = "No passage in the indexed documents matches that. Try other words, or search file names."
# Where production says what a tool refuses with when it is given no words.
NO_WORDS_SOURCE = {"search_software": "software", "verify_app_install": "app_visibility",
                   "find_desktop_setting": "desktop_settings", "find_contact": "pim_tools",
                   "search_photos": "photo_search", "search_documents": "document_search", "find_place": "maps",
                   "weather": "weather", "research_web": "web_research"}


class NothingFoundTests(unittest.TestCase):
    def answer(self, tool, arguments, expected, case="system.mount"):
        w = World(CATALOG[case], 2)
        state = dict(w.state)
        self.assertEqual(w.call(tool, arguments), expected, tool)
        self.assertEqual((w.state, w.writes), (state, set()), tool)

    def refusal(self, tool, arguments, expected, case="system.mount"):
        w = World(CATALOG[case], 2)
        state = dict(w.state)
        with self.assertRaises(ValueError) as refused:
            w.call(tool, arguments)
        self.assertEqual(str(refused.exception), expected, tool)
        self.assertEqual((w.state, w.writes), (state, set()), tool)

    def said_by(self, module, *fragments):
        for fragment in fragments:
            self.assertTrue(said_by(module, fragment), (module, fragment))

    def test_software_and_application_searches(self):
        nothing_installed = "No matching installed package found in pacman."
        self.answer("search_software", {"query": "quillmark"},
                    nothing_installed + "\nDistribution repositories:\n  none\n"
                    "AUR (community; prefer names ending in -bin for pre-built):\n  none\n"
                    "Flatpak (all configured remotes):\n  none")
        w = World(CATALOG["system.mount"], 2)
        local = w.call("search_software", {"query": "quillmark", "installed_only": True})
        self.assertTrue(local.startswith(nothing_installed + "\nRepository availability was not checked. "), local)
        self.refusal("verify_app_install", {"name": "Ladybird"}, "No launcher entry for 'Ladybird" + NO_LAUNCHER)
        self.answer("recent_updates", {"package": "Mesa"}, "No package changes are recorded for mesa.")
        self.said_by("tools.installed_software", "No matching installed package found in ")
        self.said_by("tools.software", "  none", "Repository availability was not checked.", "No package changes are recorded")
        self.said_by("tools.app_visibility", "No launcher entry for '", NO_LAUNCHER)

    def test_settings_contacts_places_and_weather(self):
        self.answer("find_desktop_setting", {"words": " wobbly windows "},
                    "No KDE setting or System Settings page matches 'wobbly windows'.")
        self.answer("find_contact", {"words": "Zed  Quill"}, "No contact matches 'Zed Quill'.")
        self.answer("find_place", {"query": "Zinc Quarry"}, "No place matches 'Zinc Quarry'.")
        # The weather service is asked for the place first, and production fails when it knows none.
        self.refusal("weather", {"place": "Zincville"},
                     "no place called 'Zincville' was found; add the country, for example 'Paris, France'")
        self.said_by("tools.desktop_settings", "No KDE setting or System Settings page matches ")
        self.said_by("tools.pim_tools", "No contact matches ")
        self.said_by("tools.maps", "No place matches '")
        self.said_by("tools.weather", "no place called '", "' was found; add the country, for example 'Paris, France'")

    def test_file_bookmark_photo_and_document_searches(self):
        self.answer("browser_bookmarks", {"contains": "zinc"}, "No bookmark matches.")
        self.answer("recent_files", {"contains": ".ora"}, "No recently used file matches.")
        self.answer("search_photos", {"query": "zinc bucket"}, NO_PHOTO)
        self.answer("search_documents", {"query": "zinc clause"}, NO_PASSAGE)
        self.answer("index__search", {"query": "zinc ledger"}, "No results.")  # As the web search says it.
        # A file that is there but was not downloaded has no origin; one that is not there is a failure.
        self.answer("file_origin", {"path": "/fixture/Scans/pass.pdf"}, "The file does not record where it came from.")
        self.refusal("file_origin", {"path": "/fixture/Scans/zinc.pdf"}, "/fixture/Scans/zinc.pdf does not exist")
        # A folder without duplicates, or without files, is an answer; a folder that is not there is a failure.
        self.answer("find_duplicates", {"folder": "/fixture/Inbox"}, "No duplicate files in /fixture/Inbox (7 files checked).")
        self.answer("find_duplicates", {"folder": "/fixture"}, "12 MiB each: pass.pdf = pass-copy.pdf")
        self.answer("find_files", {"folder": "/tmp/home/Desktop", "min_size_mb": 5}, "No files match.")
        for tool in ("find_duplicates", "find_files"):
            self.refusal(tool, {"folder": "/fixture/Zinc"}, "/fixture/Zinc does not exist")
        self.said_by("tools.documents", "No duplicate files in ", " files checked).", "No files match.", " does not exist")
        self.said_by("tools.finding", "No bookmark matches.", "No recently used file matches.",
                     "The file does not record where it came from.", " does not exist")
        self.said_by("tools.photo_search", NO_PHOTO)
        self.said_by("tools.document_search", NO_PASSAGE)

    def test_journal_containers_and_repositories(self):
        # journalctl prints this line itself for a filter or a unit with no entries, and read_journal passes it on.
        self.answer("read_journal", {"contains": "zinc"}, "-- No entries --")
        self.answer("read_journal", {"unit": "zinc.service"}, "-- No entries --")
        # A call that does not say whose service it is looks in both journals; one that says "not the user's"
        # looks in the system journal, where a user service has nothing.
        for whose in ({}, {"user_unit": True}):
            found = World(CATALOG["system.mount"], 2).call("read_journal", {"unit": "loom-sync", **whose})
            self.assertIn("stale lease", found)
        self.answer("read_journal", {"unit": "loom-sync.service", "user_unit": False}, "-- No entries --")
        # Docker's own answer for a name it does not have. Part of a name is not the container.
        self.answer("containers", {"logs_of": "zinc-cache"}, "Error response from daemon: No such container: zinc-cache")
        self.answer("containers", {"logs_of": "worker"}, "Error response from daemon: No such container: worker")
        self.refusal("containers", {"logs_of": "zinc cache!"}, "'logs_of' must be a container name")
        self.refusal("git_summary", {"repository": "/fixture/Inbox"},
                     "/fixture/Inbox is not a Git repository with a working tree.")
        self.refusal("git_summary", {"repository": "/fixture/zinc"}, "/fixture/zinc is not a folder")
        self.refusal("git_summary", {}, "Choose a project folder or give the path to the Git repository.")
        w = World(CATALOG["system.mount"], 2)
        self.assertEqual(w.call("git_summary", {"repository": "/fixture/project/notes"}),
                         w.call("git_summary", {"repository": "/fixture/project"}))  # git answers from inside too.
        self.refusal("git_diff", {"repository": "/fixture/Inbox", "scope": "staged"},
                     "/fixture/Inbox is not a Git repository with a working tree.")
        self.refusal("git_diff", {"scope": "staged"}, "Give the full path to the repository folder.")
        self.assertIn("moss", w.call("git_diff", {"repository": "/fixture/project/notes", "scope": "staged"}))
        self.said_by("tools.developer", "-- No entries --")
        self.said_by("tools.developer", "'logs_of' must be a container name", " is not a folder",
                     " is not a Git repository with a working tree.", "Give the full path to the repository folder.",
                     "Choose a project folder or give the path to the Git repository.")

    def test_web_pages_and_searches(self):
        # The user's web search is whatever they connected, so the simulated one says this in its own words.
        self.answer("web__search", {"query": "zinc regatta"}, "No results.")
        failed = "the page could not be fetched: "
        self.refusal("read_web_page", {"url": "https://harbor.example/zinc"}, failed + "HTTP Error 404: Not Found")
        self.refusal("read_web_page", {"url": "https://zinc.invalid/page"},
                     failed + "<urlopen error [Errno -2] Name or service not known>")
        self.refusal("read_web_page", {"url": "harbor.example/entry"},
                     failed + "<urlopen error A valid HTTP or HTTPS service address is required.>")
        self.refusal("research_web", {"query": "zinc regatta"}, "No source text was available for this query. "
                     "No matching web pages were returned. Try a different query.")
        self.said_by("tools.finding", failed)
        self.said_by("network", "A valid HTTP or HTTPS service address is required.")
        self.said_by("tools.web_research", "No source text was available for this query. ",
                     "No matching web pages were returned.", " Try a different query.")

    def test_calendar_mail_notes_and_project_text(self):
        self.answer("agenda", {"start": "2030-04-12"}, "Fri 12 Apr: nothing in the calendar.")
        self.answer("agenda", {"start": "2030-04-12", "days": 3}, "Fri 12 Apr to Sun 14 Apr: nothing in the calendar.")
        # One day is the production default, so tomorrow's events are not in today's agenda.
        w = World(CATALOG["system.mount"], 2)
        self.assertEqual(w.call("agenda", {}), w.call("agenda", {"start": "2030-04-11", "days": 1}))
        self.refusal("agenda", {"days": 0}, "days must be a whole number from 1 to 62")
        unmatched = "No matches for these terms together. Retry with just the most distinctive name or place."
        self.answer("list_mail", {"query": "zinc regatta"}, unmatched)
        self.answer("list_mail", {"query": "zinc regatta", "unread": True},
                    "No unread messages matched the search. " + SCOPE)
        self.answer("search_project", {"text": "zincregatta", "folder": "/fixture/project"},
                    "No matching text in /fixture/project." + FILE_HINT)
        self.answer("find_notes", {"contains": "ZINC"}, "No note mentions 'zinc'." + NOTES_ELSEWHERE)
        self.answer("list_todos", {"title": " Zinc "}, "No task has the exact title 'Zinc'.")
        self.answer("list_directory", {"path": "/tmp/home/Desktop"}, "/tmp/home/Desktop (0 entries)")
        self.said_by("tools.pim_tools", "nothing in the calendar.", "days must be a whole number from 1 to ", unmatched,
                     "No unread messages matched the search.", SCOPE)
        self.said_by("tools.project_search", "No matching text in ", FILE_HINT)
        self.said_by("tools.notes", "No note mentions '", NOTES_ELSEWHERE, "No task has the exact title ")
        self.said_by("tools.observe", " entries)")

    def test_tool_given_no_words_refuses_as_production_does(self):
        for tool, (argument, words) in NO_WORDS.items():
            with self.subTest(tool=tool):
                self.refusal(tool, {argument: "  "}, words)
                self.said_by("tools." + NO_WORDS_SOURCE[tool], words)

    def test_search_that_finds_nothing_does_not_complete_a_task(self):
        w = World(CATALOG["system.mount"], 2)
        for tool in ("search_software", "find_place", "index__search"):
            w.call(tool, {"query": "absent-record"})
        self.assertTrue(w.verify("Mounted the drive."))


if __name__ == "__main__":
    unittest.main()
