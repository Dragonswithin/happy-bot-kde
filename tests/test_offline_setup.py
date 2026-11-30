"""Tests for setting up the offline library: the choices and their recommendations, putting archives in use,
the download queue, updating, the monthly job, the self-check and the daemon's endpoints.

Nothing here touches the network, the user's archives or their systemd (see library_fixtures.py):
Kiwix's listings and files are served by fakes, the reader is never started (``offline_setup._test``
is patched), and the computer recommendations are made for is a fixed one. The parts below setup
are tested in test_offline_library.py.
"""

from __future__ import annotations

import io
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import (cli, download_storage, kiwix_catalog, offline_catalog, offline_downloads,  # noqa: E402
                       offline_library, offline_reader, offline_routes, offline_setup, offline_updates,
                       settings as settings_store)
from library_fixtures import COMPUTER, GIB, FakeKiwix, FakeServer, listing_text, make_archive  # noqa: E402

READ_FROM_KIWIX = kiwix_catalog._text  # the real reader, for tests that serve whole files through FakeKiwix
MAXI = "wikipedia_en_all_maxi"
ARCH = "archlinux_en_all_maxi"


class SetupCase(unittest.TestCase):
    """A folder holding English Wikipedia, a fake daemon, Kiwix's listings, and a reader that is never started."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "zim"
        self.own = Path(tmp.name) / "own"
        make_archive(self.folder, f"{MAXI}_2026-08.zim")
        self.server = FakeServer()
        kiwix_catalog.forget_listings()
        self.free = 200 * GIB
        for patcher in (mock.patch.object(offline_library, "find_folders", side_effect=lambda *args: self.found()),
                        mock.patch.object(offline_library, "free_space", side_effect=lambda folder: self.free),
                        mock.patch.object(download_storage, "library_folder", return_value=self.own),
                        mock.patch.object(offline_catalog, "system", return_value=COMPUTER),
                        mock.patch.object(kiwix_catalog, "_text", side_effect=listing_text),
                        mock.patch.object(offline_downloads.sounds, "play"),
                        mock.patch.object(offline_setup, "_test"),
                        mock.patch.object(offline_setup.shutil, "which",
                                          side_effect=lambda name: "/usr/bin/uvx" if name == "uvx" else None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def found(self) -> list[str]:
        return [str(self.folder)]

    def library(self) -> dict:
        return self.server.settings["library"]

    def in_use(self, *books: str, folder: Path | None = None) -> None:
        self.library().update(folders=[str(folder or self.folder)], books=list(books))


class ChoiceTests(SetupCase):
    def offers(self, language: str = "") -> dict[str, dict]:
        return {item["id"]: item for item in offline_setup.choices(self.server.settings, language)["offers"]}

    def test_choices_describe_what_is_found_and_everything_kiwix_publishes(self) -> None:
        offered = offline_setup.choices(self.server.settings)
        self.assertEqual(offered["found"], [{
            "id": f"folder:{self.folder}", "folder": str(self.folder), "size": 3, "in_use": False, "updated_elsewhere": "",
            "archives": [{"path": str(self.folder / f"{MAXI}_2026-08.zim"), "folder": str(self.folder), "book": MAXI,
                          "build": "2026-08", "size": 3, "title": "Wikipedia", "edition": "With pictures",
                          "language": "en", "offer": "wikipedia"}]}])
        self.assertEqual((offered["folder"], offered["free"], offered["languages"], offered["problem"]),
                         (str(self.own), self.free, ["de", "en"], ""))
        self.assertEqual(offered["groups"][0], {"id": "reference", "title": "Encyclopedias and dictionaries"})
        offers = {item["id"]: item for item in offered["offers"]}
        self.assertEqual(set(offers), {"wikipedia", "wiktionary", "archlinux", "gentoo", "askubuntu", "unix",
                                       "stackoverflow", "devdocs-python", "devdocs-rust", "ifixit"})
        wikipedia = offers["wikipedia"]
        self.assertEqual([(edition["flavour"], edition["label"], edition["fits"]) for edition in wikipedia["editions"]],
                         [("nopic", "Without pictures", True), ("mini", "Introductions only", True),
                          ("maxi", "With pictures", True)])
        self.assertEqual((wikipedia["editions"][0]["size"], wikipedia["editions"][0]["build"]), (49 * GIB, "2026-06"))
        self.assertTrue(all(item["description"] and item["group"] for item in offers.values()))

    def test_recommendations_fit_this_computer_and_leave_out_what_is_already_here(self) -> None:
        recommended = {ident: item["reason"] for ident, item in self.offers().items() if item["recommended"]}
        self.assertEqual(set(recommended), {"wiktionary", "archlinux", "unix", "devdocs-python"})
        self.assertIn("Test Linux", recommended["archlinux"])
        self.assertEqual((self.offers()["wikipedia"]["on_disk"], self.offers()["wikipedia"]["installed"]), (True, False))
        self.in_use(MAXI)
        wikipedia = self.offers()["wikipedia"]
        self.assertEqual((wikipedia["installed"], wikipedia["on_disk"], wikipedia["recommended"]), (True, False, False))
        self.assertEqual([edition["in_use"] for edition in wikipedia["editions"]], [False, False, True])
        self.assertEqual(wikipedia["edition"], MAXI)  # the edition in use is the one shown

    def test_wikipedia_is_recommended_in_the_size_that_leaves_room(self) -> None:
        with mock.patch.object(self, "found", return_value=[]):
            self.assertEqual(self.offers()["wikipedia"]["edition"], "wikipedia_en_all_nopic")  # 49 of 80 GB to use
            self.free = 60 * GIB  # 24 GB to use: the introductions, and the dictionary no longer fits beside them
            offers = self.offers()
            self.assertEqual((offers["wikipedia"]["edition"], offers["wikipedia"]["recommended"]),
                             ("wikipedia_en_all_mini", True))
            self.assertFalse(offers["wiktionary"]["recommended"])
            self.assertTrue(offers["archlinux"]["recommended"])
            self.assertEqual([edition["fits"] for edition in offers["wikipedia"]["editions"]], [True, True, False])
            self.free = 4 * GIB  # less than the margin kept free: nothing is recommended
            self.assertFalse(any(item["recommended"] for item in self.offers().values()))

    def test_the_language_asked_for_is_used_where_it_exists_and_english_is_marked_elsewhere(self) -> None:
        german = self.offers("de")
        self.assertEqual([edition["book"] for edition in german["wikipedia"]["editions"]], ["wikipedia_de_all_mini"])
        self.assertEqual({ident: item["language"] for ident, item in german.items() if ident in
                          ("wikipedia", "wiktionary", "ifixit", "archlinux")},
                         {"wikipedia": "de", "wiktionary": "de", "ifixit": "de", "archlinux": "en"})
        self.assertEqual(self.offers("fr")["wikipedia"]["language"], "en")
        self.assertEqual(offline_setup.choices(self.server.settings, "FR ")["language"], "fr")

    def test_local_only_and_an_unreachable_kiwix_still_show_what_is_on_this_computer(self) -> None:
        with mock.patch.object(kiwix_catalog, "_text", side_effect=kiwix_catalog.CatalogError("Kiwix's list could not be read")):
            offline = offline_setup.choices(self.server.settings)
        self.assertEqual((offline["offers"], len(offline["found"])), ([], 1))
        self.assertIn("could not be read", offline["problem"])
        self.server.settings["agent"]["local_only"] = True
        with mock.patch.object(kiwix_catalog, "_text", side_effect=AssertionError("network")):
            local = offline_setup.choices(self.server.settings)
        self.assertEqual((local["offers"], len(local["found"])), ([], 1))
        self.assertIn("Local only", local["problem"])


class UseTests(SetupCase):
    def test_open_a_specific_existing_archive_without_catalog_or_updates(self) -> None:
        selected = make_archive(self.folder, "my-own-site.zim")
        with mock.patch.object(kiwix_catalog, "_text", side_effect=AssertionError("network")), \
                mock.patch.object(offline_setup, "_test") as check:
            result = offline_setup.use(self.server, f"archive:{selected}", auto_update=True)
        self.assertEqual(result, {"ok": True, "message": "my-own-site is ready."})
        self.assertEqual(check.call_args.args[1], str(selected))
        self.assertEqual((self.library()["books"], self.library()["auto_update"]), (["my-own-site"], False))
        status = offline_setup.status(self.server)
        self.assertEqual((status["archives"][0]["path"], status["archives"][0]["updatable"]), (str(selected), False))
        self.assertFalse(offline_setup.use(self.server, f"archive:{self.folder / 'bad name.zim'}", False)["ok"])
        self.assertFalse(offline_setup.use(self.server, "archive:relative.zim", False)["ok"])

    def test_using_a_found_folder_adds_a_read_only_reader_and_respects_another_updater(self) -> None:
        (self.folder / offline_library.FOREIGN_LOCK).write_text("")
        result = offline_setup.use(self.server, f"folder:{self.folder}", auto_update=True)
        self.assertTrue(result["ok"], result)
        entry = self.server.settings["tool_servers"]["library"]
        self.assertEqual((entry["command"], entry["args"][-3:], entry["read_only"], entry["tools"]),
                         ("uvx", ["--mode", "advanced", str(self.folder)], True, offline_setup.AI_TOOLS))
        self.assertIn(f"openzim-mcp=={offline_setup.READER_VERSION}", entry["args"])
        self.assertEqual(entry["env"], offline_setup.READER_ENV)  # whole pages need bursts of reads
        self.assertEqual(self.library(), {"server": "library", "folders": [str(self.folder)], "books": [MAXI],
                                          "auto_update": False, "download_monthly": False})
        self.assertFalse(offline_updates.set_auto_update(self.server, True)["ok"])
        status = offline_setup.status(self.server)
        self.assertEqual((status["set_up"], status["archives"][0]["title"], status["missing"]), (True, "Wikipedia", []))
        self.assertIn("Another program", status["updated_elsewhere"])
        off = offline_setup.turn_off(self.server)
        self.assertIn(str(self.folder), off["message"])
        self.assertNotIn("library", self.server.settings["tool_servers"])
        self.assertEqual(self.library(), offline_library.DEFAULTS)
        self.assertTrue((self.folder / f"{MAXI}_2026-08.zim").exists())

    def test_a_reader_set_up_by_the_wikipedia_only_version_keeps_its_name(self) -> None:
        reader = {"command": "uvx", "args": ["openzim-mcp", str(self.folder)]}
        self.server.replace_settings({"tool_servers": {"wikipedia": reader},
                                      "wikipedia": {"server": "wikipedia", "folder": str(self.folder), "book": MAXI}})
        other = make_archive(self.folder.parent / "more", f"{ARCH}_2026-10.zim").parent
        with mock.patch.object(self, "found", return_value=[str(self.folder), str(other)]):
            self.assertTrue(offline_setup.use(self.server, f"folder:{other}", False)["ok"])
        self.assertEqual((self.library()["server"], self.library()["books"]), ("wikipedia", [MAXI, ARCH]))
        self.assertEqual(list(self.server.settings["tool_servers"]), ["wikipedia"])
        self.assertEqual(self.server.settings["tool_servers"]["wikipedia"]["args"][-2:], [str(self.folder), str(other)])
        self.server.mcp.restart.assert_called_with("wikipedia")

    def test_a_failing_reader_changes_nothing_and_unknown_choices_are_refused(self) -> None:
        before = self.server.settings
        with mock.patch.object(offline_setup, "_test", side_effect=offline_setup.SetupError("would not start")):
            self.assertEqual(offline_setup.use(self.server, f"folder:{self.folder}", False),
                             {"ok": False, "error": "would not start"})
        self.assertEqual(self.server.settings, before)
        self.assertFalse(offline_setup.use(self.server, "folder:/elsewhere", False)["ok"])
        self.assertFalse(offline_setup.use(self.server, "magic:x", False)["ok"])
        for books in ([], ["not_a_listed_book"], ["../../etc/passwd"]):
            with self.subTest(books=books):
                self.assertFalse(offline_setup.use(self.server, "", False, books)["ok"])
        self.server.settings["agent"]["local_only"] = True
        self.assertIn("Local only", offline_setup.use(self.server, "", False, [ARCH])["error"])
        self.assertFalse(self.server.library_download.running)

    def test_one_archive_can_be_removed_and_the_last_one_turns_the_library_off(self) -> None:
        other = make_archive(self.folder.parent / "more", f"{ARCH}_2026-10.zim").parent
        with mock.patch.object(self, "found", return_value=[str(self.folder), str(other)]):
            for folder in (self.folder, other):
                self.assertTrue(offline_setup.use(self.server, f"folder:{folder}", False)["ok"])
        self.assertEqual((self.library()["folders"], self.library()["books"]), ([str(self.folder), str(other)], [MAXI, ARCH]))
        self.assertFalse(offline_setup.remove(self.server, "gentoo_en_all_maxi")["ok"])
        removed = offline_setup.remove(self.server, ARCH)
        self.assertIn("ArchWiki is no longer used", removed["message"])
        self.assertIn(str(other), removed["message"])
        self.assertEqual((self.library()["folders"], self.library()["books"]), ([str(self.folder)], [MAXI]))
        self.assertNotIn(str(other), self.server.settings["tool_servers"]["library"]["args"])
        self.assertTrue((other / f"{ARCH}_2026-10.zim").exists())
        self.assertIn("off", offline_setup.remove(self.server, MAXI)["message"])
        self.assertEqual((self.library(), self.server.settings["tool_servers"]), (offline_library.DEFAULTS, {}))

    def test_an_older_reader_gets_the_raised_limit_and_others_are_left_alone(self) -> None:
        entry = {"command": "/usr/bin/openzim-mcp", "args": ["--mode", "advanced", "/zim"],
                 "env": {"OPENZIM_MCP_RATE_LIMIT__BURST_SIZE": "50"}}
        settings = {"library": {"server": "library"}, "tool_servers": {"library": entry, "other": {"command": "x"}}}
        upgraded = offline_setup.upgraded_settings(settings)
        self.assertEqual(upgraded["tool_servers"]["library"]["env"],
                         {**offline_setup.READER_ENV, "OPENZIM_MCP_RATE_LIMIT__BURST_SIZE": "50"})  # the user's value kept
        self.assertEqual(upgraded["tool_servers"]["other"], {"command": "x"})
        self.assertIsNone(offline_setup.upgraded_settings(upgraded))
        self.assertIsNone(offline_setup.upgraded_settings({"library": {"server": "other"},
                                                           "tool_servers": settings["tool_servers"]}))


class DownloadTests(SetupCase):
    def test_picked_archives_download_one_after_another_and_each_is_put_in_use(self) -> None:
        asked = []

        def fake_update(folder, directory, book, progress, cancel, existing_only=False):
            asked.append((folder, directory, book, existing_only, progress.snapshot()["index"]))
            if book == "gentoo_en_all_maxi":
                raise kiwix_catalog.CatalogError("Not enough free space")
            make_archive(Path(folder), f"{book}_2026-06.zim")
            return {"action": "downloaded"}

        picks = ["wikipedia_en_all_nopic", "gentoo_en_all_maxi", ARCH]
        with mock.patch.object(kiwix_catalog, "update", side_effect=fake_update), \
                mock.patch.object(offline_setup, "_test") as check:
            result = offline_setup.use(self.server, "", True, picks)
            self.assertEqual((result["ok"], result["started"]), (True, True))
            self.server.library_download._thread.join(5)
        own = str(self.own)
        self.assertEqual(asked, [(own, "wikipedia", "wikipedia_en_all_nopic", False, 1),
                                 (own, "other", "gentoo_en_all_maxi", False, 2), (own, "other", ARCH, False, 3)])
        self.assertEqual(check.call_count, 1)  # the reader is tried once, before the first archive
        progress = self.server.library_download.progress.snapshot()
        self.assertEqual((progress["state"], progress["count"]), ("failed", 3))
        self.assertEqual(progress["message"], "Ready: Wikipedia, ArchWiki. Not downloaded: Gentoo Wiki: Not enough free space")
        self.assertEqual(self.library(), {"server": "library", "folders": [own], "books": ["wikipedia_en_all_nopic", ARCH],
                                          "auto_update": True, "download_monthly": False})
        offline_downloads.sounds.play.assert_called_once_with(self.server.settings["ui"], "error")

    def test_a_second_queue_is_refused_while_one_runs(self) -> None:
        release = threading.Event()

        def slow_update(folder, directory, book, progress, cancel, existing_only=False):
            release.wait(5)
            make_archive(Path(folder), f"{book}_2026-06.zim")
            return {"action": "downloaded"}

        with mock.patch.object(kiwix_catalog, "update", side_effect=slow_update):
            self.assertTrue(offline_setup.use(self.server, "", False, [ARCH])["started"])
            self.assertEqual(offline_setup.use(self.server, "", False, ["gentoo_en_all_maxi"]),
                             {"ok": False, "error": "A download is already running."})
            release.set()
            self.server.library_download._thread.join(5)
        self.assertEqual(self.server.library_download.progress.snapshot()["message"], "ArchWiki is ready.")
        self.assertEqual(self.library()["books"], [ARCH])

    def test_download_sounds_once_for_final_outcome_and_stays_quiet_on_cancel(self) -> None:
        job = self.server.library_download
        play = offline_downloads.sounds.play
        queue = [kiwix_catalog.Download(MAXI, "wikipedia", str(self.folder), True),
                 kiwix_catalog.Download(ARCH, "other", str(self.folder), True)]
        with mock.patch.object(kiwix_catalog, "update", return_value={"action": "current"}) as update:
            job._run(self.server, queue, None)
            play.assert_called_once_with(self.server.settings["ui"], "background")
            self.assertEqual(job.progress.snapshot()["message"], "Your offline library is up to date.")
            play.reset_mock()
            update.side_effect = kiwix_catalog.CatalogError("download failed")
            job._run(self.server, queue, None)
            play.assert_called_once_with(self.server.settings["ui"], "error")
            play.reset_mock()
            job.cancel.set()
            job._run(self.server, queue, None)
            play.assert_not_called()
            self.assertEqual(job.progress.snapshot()["state"], "stopped")


class UpdateTests(SetupCase):
    def test_monthly_preference_without_reader_and_after_reopening_archive(self) -> None:
        selected = self.folder / f"{MAXI}_2026-08.zim"
        self.in_use(MAXI)
        auto = offline_routes.auto_update
        self.assertEqual(auto(self.server, {}, {"enabled": True})[0], 200)
        self.assertTrue(self.library()["auto_update"])
        self.assertTrue(offline_setup.use(self.server, f"archive:{selected}", False)["ok"])
        self.assertTrue(self.library()["auto_update"])
        self.assertEqual(auto(self.server, {}, {"enabled": False})[0], 200)
        self.assertFalse(self.library()["auto_update"])
        self.server.library_timer_error = "systemd could not start the timer"
        self.assertEqual(auto(self.server, {}, {"enabled": True})[1]["error"], self.server.library_timer_error)
        self.assertFalse(self.library()["auto_update"])

    def test_one_time_update_previews_then_replaces_only_the_books_in_use_with_schedule_off(self) -> None:
        book = "wikipedia_en_all_mini"
        old = make_archive(self.folder, f"{book}_2026-07.zim")
        make_archive(self.folder, "my-own-site.zim")
        self.in_use(book, "my-own-site")
        kiwix = FakeKiwix(f"{book}_2026-09.zim", b"new archive")
        endpoint = offline_routes.ROUTES["POST", "/library/update-now"]
        with mock.patch.object(kiwix_catalog, "urlopen", side_effect=kiwix), \
                mock.patch.object(kiwix_catalog, "_text", READ_FROM_KIWIX):
            code, result = endpoint(self.server, {}, {})
            self.assertEqual((code, result["bytes"], result["started"]), (200, len(kiwix.data), False))
            self.assertEqual(result["available"], [{"book": book, "title": "Wikipedia", "file": kiwix.name,
                                                    "bytes": len(kiwix.data)}])
            self.assertTrue(old.exists())
            self.assertEqual(kiwix.ranges, [])
            self.assertTrue(endpoint(self.server, {}, {"download": True})[1]["started"])
            self.server.library_download._thread.join(5)
            self.assertEqual(self.server.library_download.progress.snapshot()["state"], "done")
            self.assertEqual(endpoint(self.server, {}, {})[1]["available"], [])
            self.assertFalse(endpoint(self.server, {}, {"download": True})[1]["started"])
        self.assertFalse(old.exists())
        self.assertEqual((self.folder / kiwix.name).read_bytes(), kiwix.data)
        self.assertTrue((self.folder / f"{MAXI}_2026-08.zim").exists())  # in the folder, but not in use: left alone
        self.assertFalse(self.library()["auto_update"])
        self.in_use("my-own-site")
        self.assertIn("did not come from Kiwix", endpoint(self.server, {}, {})[1]["error"])
        self.in_use()
        self.assertEqual(endpoint(self.server, {}, {})[0], 400)
        self.server.settings["agent"]["local_only"] = True
        for download in (False, True):
            self.assertIn("Local only", endpoint(self.server, {}, {"download": download})[1]["error"])

    def test_the_timer_job_updates_only_what_happy_bot_keeps(self) -> None:
        make_archive(self.folder, f"{ARCH}_2026-10.zim")
        kept = {"library": {"server": "w", "folders": [str(self.folder)], "books": [MAXI, ARCH], "auto_update": True,
                            "download_monthly": True}}
        self.assertEqual(offline_updates.scheduled_update({"library": {**kept["library"], "auto_update": False}}),
                         {"ok": True, "action": "off"})
        replies = [{"action": "current"}, {"action": "downloaded", "file": f"{ARCH}_2026-12.zim"}]
        with mock.patch.object(kiwix_catalog, "update", side_effect=replies) as update:
            self.assertEqual(offline_updates.scheduled_update(kept),
                             {"ok": True, "action": "downloaded", "files": [f"{ARCH}_2026-12.zim"]})
            self.assertEqual(update.call_args_list, [mock.call(str(self.folder), "wikipedia", MAXI, existing_only=True),
                                                     mock.call(str(self.folder), "other", ARCH, existing_only=True)])
        with mock.patch.object(kiwix_catalog, "update", side_effect=[{"action": "current"}, OSError("disk full")]):
            failed = offline_updates.scheduled_update(kept)
        self.assertEqual((failed["ok"], failed["error"]), (False, "ArchWiki: disk full"))
        (self.folder / offline_library.FOREIGN_LOCK).write_text("")
        self.assertEqual(offline_updates.scheduled_update(kept)["action"], "updated_elsewhere")
        self.assertEqual(offline_updates.scheduled_update({**kept, "agent": {"local_only": True}})["action"], "local_only")

    def test_monthly_check_only_notifies(self) -> None:
        self.in_use(MAXI)
        self.assertTrue(offline_updates.set_auto_update(self.server, True)["ok"])
        newer = {MAXI: {"name": f"{MAXI}_2027-01.zim", "book": MAXI, "build": "2027-01", "size": 1}}
        with mock.patch.object(kiwix_catalog, "books", return_value=newer), \
                mock.patch.object(kiwix_catalog, "published_size", return_value=12345), \
                mock.patch.object(kiwix_catalog, "update", side_effect=AssertionError("unexpected download")):
            result = offline_updates.scheduled_update(self.server.settings)
        self.assertEqual((result["action"], result["bytes"], result["available"][0]["file"]),
                         ("available", 12345, f"{MAXI}_2027-01.zim"))

    def test_scheduled_update_waits_for_the_existing_archive_volume(self) -> None:
        folder = self.folder / "unmounted"
        settings = {"library": {"folders": [str(folder)], "books": [MAXI], "auto_update": True, "download_monthly": True}}
        with mock.patch.object(kiwix_catalog, "update", side_effect=AssertionError("unexpected download")):
            result = offline_updates.scheduled_update(settings)
        self.assertFalse(result["ok"])
        self.assertFalse(folder.exists())

    def test_monthly_job_only_announces_a_download_or_failure(self) -> None:
        available = {"ok": True, "action": "available", "bytes": 2 * GIB,
                     "available": [{"title": "Wikipedia"}, {"title": "ArchWiki"}]}
        outcomes = [({"ok": True, "action": "current"}, []), ({"ok": True, "action": "downloaded"}, ["background"]),
                    (available, []), ({"ok": False, "error": "download failed"}, ["error"])]
        for reply, events in outcomes:
            with self.subTest(reply=reply), mock.patch.object(cli, "ensure_daemon", side_effect=AssertionError), \
                    mock.patch.object(cli, "request_json"), mock.patch.object(settings_store, "load_settings", return_value={}), \
                    mock.patch.object(offline_updates, "scheduled_update", return_value=dict(reply)), \
                    mock.patch.object(cli.subprocess, "run") as run, \
                    mock.patch.object(cli, "play_scheduled_cue") as cue, mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(cli.main(["library", "update"]), 0 if reply["ok"] else 1)
                self.assertEqual(cue.call_args_list, [mock.call(event) for event in events])
                if reply.get("action") == "available":
                    self.assertIn("Wikipedia, ArchWiki (2.00 GiB)", run.call_args.args[0][-1])


class SelfCheckTests(unittest.TestCase):
    def test_a_missing_archive_and_a_failed_download_are_reported_with_a_fix(self) -> None:
        from happy_bot import self_check
        server = FakeServer()
        self.assertEqual(self_check._library(server), [])
        server.settings = {**server.settings, "library": {"server": "library", "folders": ["/nowhere"], "books": [MAXI]}}
        server.library_download.progress.set(state="failed", message="Not enough free space")
        checks = self_check._library(server)
        self.assertEqual([(check["name"], check["ok"]) for check in checks],
                         [("Offline library", False), ("Offline library download", False)])
        self.assertIn("Offline library step", checks[0]["fix"])


class RouteTests(unittest.TestCase):
    def test_routes_report_not_set_up_and_reader_failures_with_their_codes(self) -> None:
        server = FakeServer()
        status, reply = offline_routes.search(server, {"q": ["eiffel"]}, {})
        self.assertEqual((status, reply["code"]), (409, "not_configured"))
        self.assertEqual(offline_routes.search(server, {"q": [""]}, {})[1]["hits"], [])
        with mock.patch.object(offline_reader, "article", side_effect=offline_reader.ReaderError("did not answer")):
            self.assertEqual(offline_routes.article(server, {"path": ["X"]}, {})[1]["code"], "tool_failed")
        self.assertEqual(offline_routes.status(server, {}, {})[1]["set_up"], False)
        self.assertEqual(offline_routes.page(server, {"path": ["Eiffel_Tower"]}, {})[1]["code"], "not_configured")
        self.assertEqual(offline_routes.page(server, {}, {})[0], 400)
        self.assertEqual(offline_routes.remove(server, {}, {"book": MAXI})[0], 400)

    def test_a_page_is_addressed_by_its_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            make_archive(Path(tmp), f"{MAXI}_2026-08.zim")
            make_archive(Path(tmp), f"{ARCH}_2026-10.zim")
            server = FakeServer()
            server.replace_settings({"tool_servers": {"library": {"command": "uvx", "args": [tmp]}},
                                     "library": {"server": "library", "folders": [tmp], "books": [MAXI, ARCH]}})
            server.library_pages = mock.Mock(url=lambda book, path: f"page:{book}/{path}")
            code, reply = offline_routes.page(server, {"path": ["Pacman"], "archive": [ARCH]}, {})
            self.assertEqual((code, reply["url"], reply["shelf"]), (200, f"page:{ARCH}/Pacman", "ArchWiki"))
            self.assertEqual(offline_routes.page(server, {"path": ["Earth"]}, {})[1]["archive"], MAXI)
            self.assertEqual(offline_routes.page(server, {"path": ["X"], "archive": ["gentoo_en_all_maxi"]}, {})[0], 502)


if __name__ == "__main__":
    unittest.main()
