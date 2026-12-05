"""Tests for the offline library's parts below setup: archives on disk, Kiwix's listings and downloads, the
list of offers and its recommendations, reading and the page server.

Nothing here touches the network, the user's archives or their systemd (see library_fixtures.py): the
reader tool server is a fake ``McpManager``, and unit files go to a temporary folder without
``systemctl``. The page server is started for real on a loopback port and asked over HTTP, with a
fake archive behind it. Setup, downloads and updating are in test_offline_setup.py.
"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import (kiwix_catalog, offline_catalog, offline_library, offline_reader,  # noqa: E402
                       settings as settings_store, user_timers)
from happy_bot.mcp_client import ToolResult  # noqa: E402
from library_fixtures import COMPUTER, LISTINGS, FakeKiwix, make_archive  # noqa: E402


class TemporaryFolder(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        kiwix_catalog.forget_listings()


class LibraryTests(TemporaryFolder):
    def test_archives_are_read_from_kiwix_names_newest_build_first(self) -> None:
        for name in ("wikipedia_en_all_maxi_2026-02.zim", "wikipedia_en_all_maxi_2026-08.zim",
                     "unix.stackexchange.com_en_all_2026-10.zim", "onemorelibrary.com_mul_all_2026-11c.zim",
                     "onemorelibrary.com_mul_all_2026-11.zim", "my-notes.zim", "bad name.zim",
                     "wikipedia_en_all_maxi_2026-09.zim.partial"):
            make_archive(self.folder, name)
        found = offline_library.archives(self.folder)
        self.assertEqual([(a.book, a.build) for a in found], [
            ("wikipedia_en_all_maxi", "2026-08"), ("wikipedia_en_all_maxi", "2026-02"),
            ("unix.stackexchange.com_en_all", "2026-10"), ("onemorelibrary.com_mul_all", "2026-11c"),
            ("onemorelibrary.com_mul_all", "2026-11"), ("my-notes", "")])
        self.assertEqual(found[0].folder, str(self.folder))
        self.assertEqual(offline_library.archives(self.folder / "missing"), [])

    def test_the_archives_in_use_are_the_newest_of_each_chosen_book_across_folders(self) -> None:
        second = self.folder / "second"
        make_archive(self.folder, "wikipedia_en_all_maxi_2026-02.zim")
        make_archive(self.folder, "gentoo_en_all_maxi_2026-07.zim")
        newest = make_archive(second, "wikipedia_en_all_maxi_2026-08.zim")
        arch = make_archive(second, "archlinux_en_all_maxi_2026-10.zim")
        library = {"folders": [str(self.folder), str(second)],
                   "books": ["archlinux_en_all_maxi", "wikipedia_en_all_maxi", "gone_en_all"]}
        self.assertEqual([archive.path for archive in offline_library.in_use(library)], [str(arch), str(newest)])
        self.assertEqual(offline_library.in_use({}), [])

    def test_folders_are_found_from_other_programs_readers_and_standard_places(self) -> None:
        library = self.folder / "zim"
        make_archive(library, "archlinux_en_all_maxi_2026-10.zim")
        empty = self.folder / "empty"
        empty.mkdir()

        class Found:
            command, args = "/usr/bin/openzim-mcp", ("--mode", "advanced", str(library))

        class Other:
            command, args = "/usr/bin/notes-mcp", (str(empty),)

        with mock.patch("happy_bot.mcp_discovery.discover_servers", return_value=[Found(), Other()]), \
                mock.patch("happy_bot.agent_loop.user_folders", return_value={"Downloads": str(empty)}):
            self.assertEqual(offline_library.find_folders({}, self.folder), [os.path.realpath(library)])

    def test_another_programs_updater_or_a_read_only_folder_means_hands_off(self) -> None:
        self.assertEqual(offline_library.updated_elsewhere(str(self.folder)), "")
        (self.folder / offline_library.FOREIGN_LOCK).write_text("")
        self.assertIn("Another program", offline_library.updated_elsewhere(str(self.folder)))
        (self.folder / offline_library.FOREIGN_LOCK).unlink()
        with mock.patch.object(offline_library.os, "access", return_value=False):
            self.assertIn("may not write", offline_library.updated_elsewhere(str(self.folder)))

    def test_settings_group_is_validated_and_a_removed_reader_means_not_set_up(self) -> None:
        self.assertEqual(offline_library.validate_library({}), offline_library.DEFAULTS)
        for bad in ({"folders": ["relative"]}, {"folders": "/srv/zim"}, {"auto_update": "yes"}, {"books": ["rm -rf"]},
                    {"colour": 1}, []):
            with self.subTest(bad=bad), self.assertRaises(offline_library.LibraryError):
                offline_library.validate_library(bad)
        stored = settings_store.validate_settings({"library": {"server": "gone", "folders": ["/srv/zim"],
                                                               "auto_update": True}})
        self.assertEqual((stored["library"]["server"], stored["library"]["auto_update"]), ("", False))
        with self.assertRaises(settings_store.SettingsError):
            settings_store.validate_settings({"library": {"folders": ["zim"]}})

    def test_settings_from_the_wikipedia_only_version_become_a_library(self) -> None:
        reader = {"command": "uvx", "args": ["openzim-mcp", "/srv/zim"]}
        old = {"tool_servers": {"wikipedia": reader},
               "wikipedia": {"server": "wikipedia", "folder": "/srv/zim", "book": "wikipedia_en_all_maxi",
                             "auto_update": True}}
        stored = settings_store.validate_settings(old)
        self.assertNotIn("wikipedia", stored)
        self.assertEqual(stored["library"], {"server": "wikipedia", "folders": ["/srv/zim"],
                                             "books": ["wikipedia_en_all_maxi"], "auto_update": True,
                                             "download_monthly": True})  # enabling the schedule once meant both
        self.assertEqual(settings_store.validate_settings(stored)["library"], stored["library"])
        both = settings_store.validate_settings({**old, "library": {"books": ["archlinux_en_all_maxi"]}})
        self.assertEqual(both["library"]["books"], ["archlinux_en_all_maxi"])
        with self.assertRaises(settings_store.SettingsError):
            settings_store.validate_settings({"wikipedia": {"folder": "zim"}})

    def test_the_monthly_timer_exists_only_while_auto_update_is_on(self) -> None:
        units = self.folder / "units"
        user_timers.write_units(units, "happy-bot-wikipedia-update", "old", ["true"], "timer", "monthly")
        on = {"auto_update": True, "books": ["wikipedia_en_all_nopic"], "folders": [str(self.folder)]}
        offline_library.sync_timer(on, units, manage=False)
        self.assertEqual(sorted(path.name for path in units.iterdir()),
                         ["happy-bot-library-update.service", "happy-bot-library-update.timer"])  # the old kind is gone
        self.assertIn(f"OnCalendar={offline_library.TIMER_CALENDAR}", (units / "happy-bot-library-update.timer").read_text())
        self.assertIn('"library" "update"', (units / "happy-bot-library-update.service").read_text())
        offline_library.sync_timer({**on, "auto_update": False}, units, manage=False)
        self.assertEqual(list(units.iterdir()), [])


class KiwixTests(TemporaryFolder):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.object(kiwix_catalog.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_listing_gives_the_newest_build_of_every_book_with_its_size(self) -> None:
        found = kiwix_catalog.parse_listing(LISTINGS["wikipedia"])
        self.assertEqual({book: (item["build"], item["name"]) for book, item in found.items()}, {
            "wikipedia_en_all_maxi": ("2026-08", "wikipedia_en_all_maxi_2026-08.zim"),
            "wikipedia_en_all_mini": ("2026-09", "wikipedia_en_all_mini_2026-09.zim"),
            "wikipedia_en_all_nopic": ("2026-06", "wikipedia_en_all_nopic_2026-06.zim"),
            "wikipedia_de_all_mini": ("2026-10", "wikipedia_de_all_mini_2026-10.zim")})
        self.assertEqual(found["wikipedia_en_all_maxi"]["size"], 119 * 1024**3)
        self.assertEqual(found["wikipedia_de_all_mini"]["size"], int(4.4 * 1024**3))
        rebuilt = kiwix_catalog.parse_listing(LISTINGS["wiktionary"] + LISTINGS["stack_exchange"])
        self.assertEqual(rebuilt["wiktionary_de_all_nopic"]["build"], "2026-10a")
        self.assertIn("unix.stackexchange.com_en_all", rebuilt)

    def test_listings_are_kept_for_a_while_and_read_again_on_request(self) -> None:
        with mock.patch.object(kiwix_catalog, "_text", return_value=LISTINGS["other"]) as read:
            self.assertIn("archlinux_en_all_maxi", kiwix_catalog.books("other"))
            kiwix_catalog.books("other")
            self.assertEqual(read.call_count, 1)
            self.assertEqual(kiwix_catalog.latest_build("other", "gentoo_en_all_maxi"), "gentoo_en_all_maxi_2026-07.zim")
            self.assertEqual(read.call_count, 2)
            with self.assertRaisesRegex(kiwix_catalog.CatalogError, "no longer publishes"):
                kiwix_catalog.latest_build("other", "nothing_en_all")
            with self.assertRaisesRegex(kiwix_catalog.CatalogError, "not one of Kiwix's folders"):
                kiwix_catalog.books("../etc")

    def test_a_newer_build_is_downloaded_checked_put_in_place_and_the_old_one_removed(self) -> None:
        old = make_archive(self.folder, "wikipedia_en_all_mini_2026-06.zim")
        kiwix = FakeKiwix("wikipedia_en_all_mini_2026-09.zim", b"x" * 3000, fail_after=1000)
        progress = kiwix_catalog.Progress()
        with mock.patch.object(kiwix_catalog, "urlopen", side_effect=kiwix), \
                mock.patch.object(kiwix_catalog, "CHUNK", 512):
            result = kiwix_catalog.update(self.folder, "wikipedia", "wikipedia_en_all_mini", progress)
        self.assertEqual(result, {"action": "downloaded", "file": kiwix.name, "removed": [old.name]})
        self.assertEqual((self.folder / kiwix.name).read_bytes(), kiwix.data)
        self.assertEqual(kiwix.ranges, ["", "bytes=1000-"])  # resumed after the interruption
        self.assertEqual(progress.snapshot()["done_bytes"], 3000)
        with mock.patch.object(kiwix_catalog, "urlopen", side_effect=kiwix):
            self.assertEqual(kiwix_catalog.update(self.folder, "wikipedia", "wikipedia_en_all_mini")["action"], "current")

    def test_mirror_check_uses_the_first_complete_matching_range_and_falls_back(self) -> None:
        directory, name = "wikipedia", "example.zim"
        official = kiwix_catalog._address(directory, name)
        good = "https://fast.example/zim/wikipedia/example.zim"
        def probe(url, headers, *, timeout):
            self.assertEqual(headers["Range"], "bytes=10-13")
            if url == official:
                raise OSError("unavailable")
            response = io.BytesIO(b"data")
            response.headers = {"Content-Range": "bytes 10-13/100"}
            response.status = 206 if url == good else 200
            response.geturl = lambda: url
            return response

        with mock.patch.object(kiwix_catalog, "_open", side_effect=probe), \
                mock.patch.object(kiwix_catalog, "PROBE_BYTES", 4):
            for bases, expected in [(("https://stale.example", "https://fast.example/zim"), good),
                                    (("https://stale.example",), official)]:
                with mock.patch.object(kiwix_catalog, "MIRROR_BASES", bases):
                    self.assertEqual(kiwix_catalog._choose_mirror(directory, name, 10, 100, threading.Event()), expected)

    def test_failed_mirror_resume_keeps_partial_and_retries_with_kiwix(self) -> None:
        kiwix = FakeKiwix("wikipedia_en_all_mini_2026-09.zim", b"test archive")
        target = self.folder / kiwix.name
        target.with_suffix(".zim.partial").write_bytes(kiwix.data[:4])
        def serve(request, timeout, public):
            if request.full_url == "https://mirror.example/archive":
                response = io.BytesIO(b"incorrect")
                response.status = 200
                return response
            return kiwix(request, timeout, public)

        with mock.patch.object(kiwix_catalog, "MIN_MIRROR_CHECK", 1), \
                mock.patch.object(kiwix_catalog, "_choose_mirror", return_value="https://mirror.example/archive") as check, \
                mock.patch.object(kiwix_catalog, "urlopen", side_effect=serve):
            kiwix_catalog.update(self.folder, "wikipedia", "wikipedia_en_all_mini")
        self.assertEqual(check.call_args.args[2], 4)
        self.assertEqual(kiwix.ranges, ["bytes=4-"])
        self.assertEqual(target.read_bytes(), kiwix.data)

    def test_a_stale_catalog_preserves_the_newer_local_build(self) -> None:
        current = make_archive(self.folder, "wikipedia_en_all_mini_2026-11.zim")
        with mock.patch.object(kiwix_catalog, "latest_build", return_value="wikipedia_en_all_mini_2026-10.zim"), \
                mock.patch.object(kiwix_catalog, "published_size", side_effect=AssertionError("unexpected download")):
            result = kiwix_catalog.update(self.folder, "wikipedia", "wikipedia_en_all_mini")
        self.assertEqual(result, {"action": "current", "file": current.name})
        self.assertTrue(current.exists())

    def test_a_wrong_checksum_deletes_the_download_and_keeps_the_old_archive(self) -> None:
        old = make_archive(self.folder, "wikipedia_en_all_mini_2026-06.zim")
        kiwix = FakeKiwix("wikipedia_en_all_mini_2026-09.zim", b"y" * 100, digest="0" * 64)
        with mock.patch.object(kiwix_catalog, "urlopen", side_effect=kiwix), \
                self.assertRaisesRegex(kiwix_catalog.CatalogError, "checksum"):
            kiwix_catalog.update(self.folder, "wikipedia", "wikipedia_en_all_mini")
        self.assertTrue(old.exists())
        self.assertEqual([path.name for path in self.folder.iterdir() if path.suffix != ".lock"], [old.name])

    def test_stop_during_verification_keeps_old_book_and_reuses_download(self) -> None:
        import threading
        stop = threading.Event()
        old = make_archive(self.folder, "wikipedia_en_all_mini_2026-06.zim")
        kiwix = FakeKiwix("wikipedia_en_all_mini_2026-09.zim", b"contents")
        digest = kiwix_catalog.published_sha256

        def stop_after_checksum(directory, name):
            stop.set()
            return digest(directory, name)

        with mock.patch.object(kiwix_catalog, "urlopen", side_effect=kiwix):
            with mock.patch.object(kiwix_catalog, "published_sha256", side_effect=stop_after_checksum), \
                    self.assertRaisesRegex(kiwix_catalog.CatalogError, "stopped"):
                kiwix_catalog.update(self.folder, "wikipedia", "wikipedia_en_all_mini", cancel=stop)
            self.assertTrue(old.exists())
            self.assertEqual((self.folder / (kiwix.name + ".partial")).read_bytes(), kiwix.data)
            self.assertEqual(kiwix_catalog.update(self.folder, "wikipedia", "wikipedia_en_all_mini")["action"], "downloaded")
            self.assertEqual(kiwix.ranges, [""])

    def test_too_little_space_a_missing_archive_and_a_second_run_are_refused(self) -> None:
        kiwix = FakeKiwix("wikipedia_en_all_mini_2026-09.zim", b"z" * 100)
        with mock.patch.object(kiwix_catalog, "urlopen", side_effect=kiwix), \
                mock.patch.object(kiwix_catalog.shutil, "disk_usage", return_value=mock.Mock(free=10)), \
                self.assertRaisesRegex(kiwix_catalog.CatalogError, "free space"):
            kiwix_catalog.update(self.folder, "wikipedia", "wikipedia_en_all_mini")
        with mock.patch.object(kiwix_catalog, "urlopen", side_effect=kiwix), \
                self.assertRaisesRegex(kiwix_catalog.CatalogError, "missing"):
            kiwix_catalog.update(self.folder, "wikipedia", "wikipedia_en_all_mini", existing_only=True)
        import fcntl
        with (self.folder / offline_library.OWN_LOCK).open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with mock.patch.object(kiwix_catalog, "urlopen", side_effect=kiwix):
                self.assertEqual(kiwix_catalog.update(self.folder, "wikipedia", "wikipedia_en_all_mini"), {"action": "busy"})


class OfferTests(unittest.TestCase):
    def test_every_offer_is_complete_and_its_book_leads_back_to_it(self) -> None:
        groups = {ident for ident, _ in offline_catalog.GROUPS}
        self.assertEqual(len({listed.id for listed in offline_catalog.OFFERS}), len(offline_catalog.OFFERS))
        for listed in offline_catalog.OFFERS:
            with self.subTest(offer=listed.id):
                self.assertIn(listed.group, groups)
                self.assertTrue(listed.title and listed.description.endswith("."))
                self.assertEqual(bool(listed.always or listed.distros or listed.programs), bool(listed.reason))
                book = listed.book.format(lang="en", flavour=(listed.flavours or ("",))[0])
                self.assertRegex(book, "^" + offline_library.BOOK + "$")
                self.assertEqual(offline_catalog.match(book), (listed, "en", (listed.flavours or ("",))[0]))
                self.assertEqual(offline_catalog.directory_for(book), listed.directory)
        self.assertEqual(offline_catalog.directory_for("my-notes"), "")

    def test_editions_come_in_the_language_asked_for_else_in_english(self) -> None:
        wikipedia = kiwix_catalog.parse_listing(LISTINGS["wikipedia"])
        offer = offline_catalog.offer("wikipedia")
        self.assertEqual(offline_catalog.editions(offer, "en", wikipedia),
                         ("en", [("nopic", "wikipedia_en_all_nopic"), ("mini", "wikipedia_en_all_mini"),
                                 ("maxi", "wikipedia_en_all_maxi")]))  # the one to prefer first
        self.assertEqual(offline_catalog.editions(offer, "de", wikipedia), ("de", [("mini", "wikipedia_de_all_mini")]))
        self.assertEqual(offline_catalog.editions(offer, "fr", wikipedia)[0], "en")
        self.assertEqual(offline_catalog.editions(offer, "fr", {}), ("fr", []))
        arch = offline_catalog.offer("archlinux")
        self.assertEqual(offline_catalog.editions(arch, "de", kiwix_catalog.parse_listing(LISTINGS["other"])),
                         ("en", [("", "archlinux_en_all_maxi")]))
        self.assertEqual(offline_catalog.languages(wikipedia), ["de", "en"])

    def test_a_book_on_disk_is_described_by_its_offer_or_by_its_own_name(self) -> None:
        self.assertEqual(offline_catalog.describe("wikipedia_de_all_nopic"),
                         {"title": "Wikipedia", "edition": "Without pictures", "language": "de", "offer": "wikipedia"})
        self.assertEqual(offline_catalog.describe("unix.stackexchange.com_en_all")["title"], "Unix & Linux")
        self.assertEqual(offline_catalog.describe("my_notes"),
                         {"title": "my notes", "edition": "", "language": "", "offer": ""})

    def test_this_computer_is_read_from_its_release_file_and_installed_programs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            release = Path(tmp) / "os-release"
            release.write_text('NAME="CachyOS Linux"\nID=cachyos\nID_LIKE=arch\n')
            computer = offline_catalog.system(release, lambda program: "/usr/bin/x" if program in ("git", "cargo") else None)
            self.assertEqual((computer.name, computer.family, computer.programs),
                             ("CachyOS Linux", frozenset({"cachyos", "arch"}), frozenset({"git", "cargo"})))
            self.assertTrue(computer.developer)
            unknown = offline_catalog.system(Path(tmp) / "missing", lambda program: None)
            self.assertEqual((unknown.name, unknown.family, unknown.developer), ("Linux", frozenset(), False))

    def test_recommendations_follow_the_distribution_and_the_tools_installed(self) -> None:
        def recommended(computer):
            return {listed.id for listed in offline_catalog.OFFERS if offline_catalog.recommendation(listed, computer)}

        everyone = {"wikipedia", "wiktionary", "unix"}
        self.assertEqual(recommended(offline_catalog.System("Plain", frozenset(), frozenset({"python3", "bash"}))), everyone)
        self.assertEqual(recommended(COMPUTER), everyone | {"archlinux", "devdocs-python", "devdocs-git"})
        mint = offline_catalog.System("Linux Mint", frozenset({"linuxmint", "ubuntu", "debian"}), frozenset())
        self.assertEqual(recommended(mint), everyone | {"askubuntu"})
        self.assertIn("Test Linux", offline_catalog.recommendation(offline_catalog.offer("archlinux"), COMPUTER))
        self.assertEqual(offline_catalog.recommendation(offline_catalog.offer("stackoverflow"), COMPUTER), "")


class FakeManager:
    def __init__(self, replies: dict[str, object]) -> None:
        self.replies, self.calls = replies, []

    def call_tool(self, server, tool, arguments, timeout):
        self.calls.append((server, tool, arguments))
        reply = self.replies[tool if tool != "zim_search" else f"zim_search:{arguments.get('mode', 'fulltext')}"]
        return ToolResult(json.dumps(reply))


ARTICLE_HTML = """<html><head><title>T</title><style>p{}</style></head><body class="vector-toc-available">
<h1>Eiffel Tower</h1><section><div class="hatnote">For other uses see X.</div>
<table class="infobox"><tr><td>Height 330 m</td></tr></table>
<p>The <b>Eiffel Tower</b> is a <a rel="mw:WikiLink" href="Lattice_tower">lattice tower</a> in
<a href="./Paris">Paris</a>.<sup class="reference"><a href="#cite_note-1">[1]</a></sup> It is <i>tall</i>.</p>
<h2>History</h2><ul><li>Built <a href="https://example.org/x">1889</a></li><li></li></ul>
<div class="navbox"><a href="Other">navigation</a></div>
<div class="catlinks">Categories: Towers</div></section></body></html>"""


class ReaderTests(TemporaryFolder):
    def setUp(self) -> None:
        super().setUp()
        self.archive = make_archive(self.folder, "wikipedia_en_all_nopic_2026-06.zim")
        self.settings = {"library": {"server": "library", "folders": [str(self.folder)],
                                     "books": ["wikipedia_en_all_nopic"], "auto_update": False}}

    def test_articles_become_clean_light_markdown(self) -> None:
        text, cut = offline_reader.clean_article(ARTICLE_HTML)
        self.assertFalse(cut)
        self.assertEqual(text, "The **Eiffel Tower** is a [lattice tower](Lattice_tower) in [Paris](Paris). It is "
                               "*tall*.\n\n## History\n\n- Built [1889](https://example.org/x)")
        with mock.patch.object(offline_reader, "MAX_ARTICLE_CHARS", 40):
            self.assertTrue(offline_reader.clean_article(ARTICLE_HTML)[1])

    def test_link_targets_keep_articles_and_web_addresses_only(self) -> None:
        cases = {"Paris": "Paris", "./Windsor%2C_Ontario#History": "Windsor%2C_Ontario", "#cite_note-1": "",
                 "https://example.org": "https://example.org", "Category%3AX": "Category%3AX", "/w/x": "",
                 "geo:42,-83": "", "Python_(language)": "Python_%28language%29"}
        for href, target in cases.items():
            with self.subTest(href=href):
                self.assertEqual(offline_reader._link_target(href), target)

    def test_search_puts_the_exact_title_first_and_skips_category_pages(self) -> None:
        manager = FakeManager({
            "zim_search:title": {"results": [{"path": "Python", "title": "Python"}]},
            "zim_search:fulltext": {"results": [
                {"path": "Python_(programming_language)", "title": "Python (programming language)",
                 "snippet": "**Python** is a [language](Language)"},
                {"path": "Category:Pythons", "title": "Category:Pythons", "snippet": ""},
                {"path": "Python", "title": "Python", "snippet": "A snake"}]}})
        hits = offline_reader.search(manager, self.settings, "python")
        self.assertEqual([(hit["title"], hit["snippet"]) for hit in hits],
                         [("Python", "A snake"), ("Python (programming language)", "Python is a language")])
        self.assertEqual(hits[0], {"title": "Python", "location": "Python", "snippet": "A snake", "kind": "article",
                                   "source": "library", "archive": "wikipedia_en_all_nopic", "shelf": "Wikipedia"})
        self.assertEqual({call[2]["zim_file_path"] for call in manager.calls}, {str(self.archive)})

    def test_snippets_lose_heading_marks_and_a_man_pages_colophon(self) -> None:
        self.assertEqual(offline_reader._plain("## Name git-rebase - Reapply commits ## Description If"),
                         "Name git-rebase - Reapply commits Description If")
        self.assertEqual(offline_reader._plain("## COLOPHON This page is part of the git project."), "")
        self.assertEqual(offline_reader._plain("C# and F#  are languages"), "C# and F# are languages")

    def test_several_archives_are_searched_together_and_take_turns(self) -> None:
        second = self.folder / "second"
        arch = make_archive(second, "archlinux_en_all_maxi_2026-10.zim")
        make_archive(second, "gentoo_en_all_maxi_2026-07.zim")  # readable by the reader, but not in use
        settings = {"library": {"server": "library", "folders": [str(self.folder), str(second)],
                                "books": ["wikipedia_en_all_nopic", "archlinux_en_all_maxi"]}}
        unused = str(second / "gentoo_en_all_maxi_2026-07.zim")
        manager = FakeManager({
            "zim_search:title": {"results": [
                {"path": "Pacman", "title": "Pacman", "zim_file": str(arch)},
                {"path": "Pac-Man", "title": "Pac-Man", "zim_file": str(self.archive)},
                {"path": "Pacman", "title": "Pacman", "zim_file": unused}]},
            "zim_search:fulltext": {"results": [
                {"zim_file_path": str(self.archive), "result": {"results": [
                    {"path": "Pac-Man", "title": "Pac-Man", "snippet": "A game"},
                    {"path": "Mr._Pacman", "title": "Mr. Pacman", "snippet": "A band"}]}},
                {"zim_file_path": str(arch), "result": {"results": [
                    {"path": "Pacman_(Русский)", "title": "Pacman (Русский)", "snippet": "Перевод"},
                    {"path": "Pacman", "title": "Pacman", "snippet": "The package manager"},
                    {"path": "Pacman/Tips", "title": "Pacman/Tips and tricks", "snippet": "Tips"}]}},
                {"zim_file_path": unused, "result": {"results": [{"path": "Z", "title": "Z", "snippet": ""}]}}]}})
        hits = offline_reader.search(manager, settings, "pacman")
        self.assertEqual([(hit["shelf"], hit["title"]) for hit in hits],
                         [("ArchWiki", "Pacman"), ("Wikipedia", "Pac-Man"), ("Wikipedia", "Mr. Pacman"),
                          ("ArchWiki", "Pacman/Tips and tricks")])
        self.assertEqual((hits[0]["snippet"], hits[0]["archive"]), ("The package manager", "archlinux_en_all_maxi"))
        self.assertTrue(all(call[2]["cross_file"] and "zim_file_path" not in call[2] for call in manager.calls))
        self.assertEqual(offline_reader.archive_for(settings, "archlinux_en_all_maxi").path, str(arch))
        self.assertEqual(offline_reader.archive_for(settings).path, str(self.archive))
        with self.assertRaisesRegex(offline_reader.ReaderError, "not in use"):
            offline_reader.archive_for(settings, "gentoo_en_all_maxi")

    def test_entries_wait_and_retry_when_the_reader_is_rate_limited(self) -> None:
        busy = {"error": "rate_limited", "message": "Rate limit exceeded for operation 'get_binary_entry'. "
                                                     "Please wait 0.11 seconds before retrying."}
        replies = [busy, {"mime_type": "image/png", "data": base64.b64encode(b"img").decode()}]

        class Manager:
            def call_tool(self, server, tool, arguments, timeout):
                return ToolResult(json.dumps(replies.pop(0)))

        book = "wikipedia_en_all_nopic"
        with mock.patch.object(offline_reader.time, "sleep") as slept:
            self.assertEqual(offline_reader.entry(Manager(), self.settings, book, "_assets_/x.png"), (b"img", "image/png"))
        slept.assert_called_once()
        replies[:] = [busy] * 5
        with mock.patch.object(offline_reader.time, "sleep"), self.assertRaisesRegex(offline_reader.ReaderError, "Rate"):
            offline_reader.entry(Manager(), self.settings, book, "_assets_/x.png")

    def test_an_article_is_fetched_raw_and_cleaned_and_problems_are_plain(self) -> None:
        manager = FakeManager({"zim_get": {"path": "Eiffel_Tower", "title": "Eiffel Tower", "mime_type": "text/html",
                                           "data": base64.b64encode(ARTICLE_HTML.encode()).decode()}})
        article = offline_reader.article(manager, self.settings, "", "Eiffel%20Tower_%28x%29")
        self.assertEqual(manager.calls[0][2]["entry_path"], "Eiffel Tower_(x)")
        self.assertEqual((article["title"], article["text"][:16], article["archive"], article["shelf"]),
                         ("Eiffel Tower", "The **Eiffel Tow", "wikipedia_en_all_nopic", "Wikipedia"))
        self.assertTrue(manager.calls[0][2]["binary"])
        with self.assertRaisesRegex(offline_reader.ReaderError, "not set up"):
            offline_reader.search(manager, {"library": {**self.settings["library"], "server": ""}}, "x")
        with self.assertRaisesRegex(offline_reader.ReaderError, "not set up"):
            offline_reader.archive_for({"library": {"folders": [str(self.folder / "none")], "books": ["x"]}})
        broken = FakeManager({"zim_get": {"error": "entry_not_found", "message": "No such article"}})
        with self.assertRaisesRegex(offline_reader.ReaderError, "No such article"):
            offline_reader.article(broken, self.settings, "", "Nope")


class PageServerTests(unittest.TestCase):
    BOOK = "wikipedia_en_all_nopic"

    def setUp(self) -> None:
        from happy_bot import offline_pages
        self.asked = []

        def fetch(book, entry):
            self.asked.append((book, entry))
            if entry == "Eiffel_Tower":
                return b"<html><head><title>Eiffel Tower</title></head><body>x</body></html>", "text/html"
            if entry.startswith("_assets_/"):
                return b"\x89PNG", "image/png"
            raise offline_reader.ReaderError("not there")

        self.pages = offline_pages.PageServer(fetch)
        self.addCleanup(self.pages.close)

    def get(self, url, host=None):
        import urllib.error
        import urllib.request
        request = urllib.request.Request(url, headers={"Host": host} if host else {})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            error.close()
            return error.code, {}, b""

    def test_pages_are_served_under_the_secret_with_the_fit_style_and_a_strict_policy(self) -> None:
        url = self.pages.url(self.BOOK, "Eiffel_Tower")
        self.assertTrue(url.startswith("http://127.0.0.1:") and f"/{self.pages.token}/{self.BOOK}/" in url)
        status, headers, body = self.get(url)
        self.assertEqual(status, 200)
        self.assertIn(b'<style id="happy-bot-fit">', body)
        self.assertLess(body.index(b"happy-bot-fit"), body.index(b"</head>"))
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
        status, headers, body = self.get(url.rsplit("/", 1)[0] + "/_assets_/a/Center%252C_Detroit.png")
        self.assertEqual((status, body), (200, b"\x89PNG"))
        # decoded once, as the archive names it, and asked of the page's own archive
        self.assertEqual(self.asked[-1], (self.BOOK, "_assets_/a/Center%2C_Detroit.png"))

    def test_wrong_secret_wrong_host_and_missing_entries_are_refused(self) -> None:
        url = self.pages.url(self.BOOK, "Eiffel_Tower")
        self.assertEqual(self.get(url.replace(self.pages.token, "guess"))[0], 404)
        self.assertEqual(self.get(url, host="evil.example")[0], 404)
        self.assertEqual(self.get(url.rsplit("/", 1)[0] + "/Nowhere")[0], 404)
        asked = len(self.asked)
        self.assertEqual(self.get(url.replace(self.BOOK, "..%2Fetc"))[0], 404)
        self.assertEqual(self.get(url.rsplit("/", 1)[0])[0], 404)  # an archive with no entry named
        self.assertEqual(len(self.asked), asked)


if __name__ == "__main__":
    unittest.main()
