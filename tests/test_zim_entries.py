"""Tests for reading files straight from a ZIM archive (``zim_entries``) and the page server sending them in
pieces (``offline_pages``), with the reader's part in between (``offline_reader.locate`` and its front-page
hits).

The archives are real ZIM files a few hundred bytes long, written by ``library_fixtures.make_zim``;
nothing is downloaded and no reader is started. The page server is started for real on a loopback
port and asked over HTTP. ``zim_entries`` was also compared byte for byte with the reader on four
of Kiwix's archives when it was written (docs/ROADMAP.md, Phase 10 findings); these tests keep the
layout it reads from drifting.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import offline_pages, offline_reader, zim_entries  # noqa: E402
from happy_bot.mcp_client import ToolResult  # noqa: E402
from library_fixtures import make_zim  # noqa: E402

VIDEO = bytes(range(256)) * 40  # 10,240 bytes that differ along their length
FILES = {"index": ("text/html", b"<html><head></head><body>front</body></html>"),
         "videos/1/video.webm": ("video/webm", VIDEO),
         "books/Knots & Splices.pdf": ("application/pdf", b"%PDF-1.4 knots"),
         "assets/logo.png": ("image/png", b"\x89PNG logo"),
         "Zürich": ("image/png", b"\x89PNG city")}
BOOK = "ted_mul_street-art"


class ArchiveCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.archive = make_zim(self.folder / f"{BOOK}_2026-09.zim", FILES, compressed=("index",),
                                wide=("assets/logo.png",), redirects={"Start": "videos/1/video.webm"}, main="index")
        self.settings = {"library": {"server": "library", "folders": [str(self.folder)], "books": [BOOK]}}

    def read(self, found: zim_entries.Located) -> bytes:
        with open(found.archive, "rb") as archive:
            archive.seek(found.offset)
            return archive.read(found.size)


class ZimEntryTests(ArchiveCase):
    def test_a_stored_file_is_found_with_its_type_size_and_place(self) -> None:
        for name, (mime, data) in FILES.items():
            if name == "index":
                continue
            with self.subTest(entry=name):
                found = zim_entries.locate(self.archive, name)
                self.assertEqual((found.archive, found.mime, found.size), (str(self.archive), mime, len(data)))
                self.assertEqual(self.read(found), data)  # also from the cluster with 8-byte offsets

    def test_redirects_are_followed_and_what_cannot_be_read_in_place_is_left_alone(self) -> None:
        self.assertEqual(self.read(zim_entries.locate(self.archive, "Start")), VIDEO)
        self.assertIsNone(zim_entries.locate(self.archive, "index"))  # compressed: the reader's to fetch
        for missing in ("videos/1/video", "", "zzz", "Aardvark", "W/mainPage"):
            with self.subTest(entry=missing):
                self.assertIsNone(zim_entries.locate(self.archive, missing))

    def test_the_front_page_is_the_one_the_archive_names(self) -> None:
        self.assertEqual(zim_entries.main_page(self.archive), "index")
        plain = make_zim(self.folder / "plain.zim", {"a": ("text/plain", b"a")})
        self.assertEqual(zim_entries.main_page(plain), "")

    def test_a_file_that_is_not_an_archive_or_is_cut_short_is_refused(self) -> None:
        other = self.folder / "notes.zim"
        other.write_bytes(b"not an archive at all" * 10)
        with self.assertRaisesRegex(zim_entries.ZimError, "not a ZIM archive"):
            zim_entries.locate(other, "index")
        short = self.folder / "short.zim"
        short.write_bytes(self.archive.read_bytes()[:60])
        with self.assertRaisesRegex(zim_entries.ZimError, "ends before"):
            zim_entries.main_page(short)
        cut = self.folder / "cut.zim"
        cut.write_bytes(self.archive.read_bytes()[:-200])
        with self.assertRaises(zim_entries.ZimError):
            zim_entries.locate(cut, "videos/1/video.webm")
        with self.assertRaises(OSError):
            zim_entries.locate(self.folder / "missing.zim", "index")


class ReaderTests(ArchiveCase):
    def test_the_reader_says_where_a_file_is_and_leaves_the_rest_to_itself(self) -> None:
        found = offline_reader.locate(self.settings, BOOK, "videos/1/video.webm")
        self.assertEqual((found.mime, found.size), ("video/webm", len(VIDEO)))
        self.assertIsNone(offline_reader.locate(self.settings, BOOK, "index"))
        self.assertIsNone(offline_reader.locate(self.settings, "not_in_use", "videos/1/video.webm"))
        (self.folder / "broken_2026-01.zim").write_bytes(b"x" * 200)
        broken = {"library": {"server": "library", "folders": [str(self.folder)], "books": ["broken"]}}
        self.assertIsNone(offline_reader.locate(broken, "broken", "anything"))

    def test_typing_an_archives_name_offers_its_front_page_first(self) -> None:
        class Manager:
            def call_tool(self, server, tool, arguments, timeout):
                return ToolResult(json.dumps({"results": [{"path": "street", "title": "Street art", "snippet": "Talks"}]}))

        for typed, expected in (("ted", ["TED talks", "Street art"]), ("talk", ["TED talks", "Street art"]),
                                ("te", ["Street art"]), ("street", ["Street art"])):
            with self.subTest(typed=typed), mock.patch.object(
                    offline_reader.offline_catalog, "describe", return_value={"title": "TED talks"}):
                hits = offline_reader.search(Manager(), self.settings, typed)
                self.assertEqual([hit["title"] for hit in hits], expected)
        self.assertEqual((hits[0]["archive"], hits[0]["shelf"]), (BOOK, "TED talks"))
        with mock.patch.object(offline_reader.offline_catalog, "describe", return_value={"title": "TED talks"}):
            front = offline_reader.search(Manager(), self.settings, "ted")[0]
        self.assertEqual((front["location"], front["snippet"], front["source"]),
                         ("index", offline_reader.FRONT_PAGE, "library"))


class RangeTests(unittest.TestCase):
    def test_a_range_header_names_the_bytes_wanted(self) -> None:
        cases = {"": None, "bytes=0-": (0, 999), "bytes=0-0": (0, 0), "bytes=200-299": (200, 299),
                 "bytes=990-2000": (990, 999), "bytes=-100": (900, 999), "bytes=-5000": (0, 999),
                 "bytes=0-99,200-299": None, "items=0-9": None, "bytes=-": None, "bytes=50-10": None}
        for header, expected in cases.items():
            with self.subTest(header=header):
                self.assertEqual(offline_pages.byte_range(header, 1000), expected)
        self.assertIsNone(offline_pages.byte_range("bytes=0-", 0))
        for header in ("bytes=1000-", "bytes=5000-6000", "bytes=-0"):
            with self.subTest(header=header), self.assertRaises(offline_pages.Unsatisfiable):
                offline_pages.byte_range(header, 1000)


class DirectServingTests(ArchiveCase):
    def setUp(self) -> None:
        super().setUp()
        self.fetched = []

        def fetch(book, entry):
            self.fetched.append(entry)
            if entry == "index":
                return FILES["index"][1], "text/html"
            raise offline_reader.ReaderError("not there")

        self.pages = offline_pages.PageServer(fetch, lambda book, entry: offline_reader.locate(self.settings, book, entry))
        self.addCleanup(self.pages.close)

    def get(self, entry, method="GET", **headers):
        request = urllib.request.Request(self.pages.url(BOOK, entry), headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, dict(error.headers), b""

    def test_a_video_is_sent_from_the_archive_whole_or_in_the_pieces_asked_for(self) -> None:
        status, headers, body = self.get("videos/1/video.webm")
        self.assertEqual((status, body), (200, VIDEO))
        self.assertEqual((headers["Content-Type"], headers["Accept-Ranges"], headers["Content-Length"]),
                         ("video/webm", "bytes", str(len(VIDEO))))
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        status, headers, body = self.get("videos/1/video.webm", Range="bytes=1000-1999")
        self.assertEqual((status, body, headers["Content-Range"]), (206, VIDEO[1000:2000], f"bytes 1000-1999/{len(VIDEO)}"))
        status, headers, body = self.get("videos/1/video.webm", Range="bytes=10000-")
        self.assertEqual((status, body, headers["Content-Length"]), (206, VIDEO[10000:], "240"))
        self.assertEqual(self.get("videos/1/video.webm", Range="bytes=-16")[2], VIDEO[-16:])
        status, headers, _ = self.get("videos/1/video.webm", Range="bytes=99999-")
        self.assertEqual((status, headers["Content-Range"]), (416, f"bytes */{len(VIDEO)}"))
        status, headers, body = self.get("videos/1/video.webm", method="HEAD")
        self.assertEqual((status, headers["Content-Length"], body), (200, str(len(VIDEO)), b""))
        self.assertEqual(self.fetched, [])  # the reader was never asked

    def test_a_book_with_spaces_in_its_name_and_a_redirect_are_found(self) -> None:
        status, headers, body = self.get("books/Knots & Splices.pdf")
        self.assertEqual((status, headers["Content-Type"], body), (200, "application/pdf", b"%PDF-1.4 knots"))
        self.assertEqual(self.get("Start")[2], VIDEO)
        self.assertEqual(self.get("Zürich")[2], b"\x89PNG city")

    def test_pages_and_whatever_cannot_be_located_still_come_through_the_reader(self) -> None:
        status, headers, body = self.get("index")
        self.assertEqual(status, 200)
        self.assertIn(b"happy-bot-fit", body)  # a page keeps the style that fits it to the view
        self.assertNotIn("Accept-Ranges", headers)
        self.assertEqual(self.get("nowhere")[0], 404)
        self.assertEqual(self.fetched, ["index", "nowhere"])
        self.pages.locate = lambda book, entry: 1 / 0  # a lookup that fails is the reader's to answer
        self.assertEqual(self.get("index")[0], 200)


if __name__ == "__main__":
    unittest.main()
