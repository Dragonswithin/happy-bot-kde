"""Happy Bot's own photo search, for users without Immich: reading each file's own details (photo_details.py)
from small photos and videos built here in each format, the date words of a query (photo_query.py), place
names from a fake GeoNames download (place_names.py), the index and its search (photo_index.py), and the
``"folders"`` source in the settings, routes and chat tool. Nothing is downloaded; the files live in
temporary folders."""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import (network, photo_details, photo_index, photo_library, photo_query, photo_routes,  # noqa: E402
                       place_names, settings as settings_store)
from happy_bot.tools import photo_search  # noqa: E402

TODAY = dt.date(2026, 11, 29)


# --- Building files with details ----------------------------------------------------------------------

def _ifd(entries, start, order):
    table, extra = struct.pack(order + "H", len(entries)), b""
    data_at = start + 2 + 12 * len(entries) + 4
    for tag, kind, count, data in sorted(entries):
        if len(data) <= 4:
            table += struct.pack(order + "HHI", tag, kind, count) + data.ljust(4, b"\0")
        else:
            table += struct.pack(order + "HHII", tag, kind, count, data_at + len(extra))
            extra += data
    return table + struct.pack(order + "I", 0) + extra


def tiff(order="<", make="Canon", model="Canon EOS 80D", taken="2023:07:04 15:20:11", gps=(48.8566, 2.3522)):
    def ascii(text):
        raw = text.encode() + b"\0"
        return 2, len(raw), raw

    def degrees(value):
        whole, minutes = int(value), int((value - int(value)) * 60)
        seconds = round(((value - whole) * 60 - minutes) * 60 * 1000)
        return 5, 3, struct.pack(order + "6I", whole, 1, minutes, 1, seconds, 1000)

    exif = [(0x9003, *ascii(taken))] if taken else []
    located = []
    if gps:
        lat, lon = gps
        located = [(1, *ascii("N" if lat >= 0 else "S")), (2, *degrees(abs(lat))),
                   (3, *ascii("E" if lon >= 0 else "W")), (4, *degrees(abs(lon)))]
    first = [(0x010F, *ascii(make)), (0x0110, *ascii(model))]

    def directory(exif_at, gps_at):
        entries = list(first)
        if exif:
            entries.append((0x8769, 4, 1, struct.pack(order + "I", exif_at)))
        if located:
            entries.append((0x8825, 4, 1, struct.pack(order + "I", gps_at)))
        return _ifd(entries, 8, order)

    exif_at = 8 + len(directory(0, 0))
    exif_bytes = _ifd(exif, exif_at, order) if exif else b""
    gps_at = exif_at + len(exif_bytes)
    gps_bytes = _ifd(located, gps_at, order) if located else b""
    head = (b"II" if order == "<" else b"MM") + struct.pack(order + "HI", 42, 8)
    return head + directory(exif_at, gps_at) + exif_bytes + gps_bytes


def jpeg(**details):
    exif = b"Exif\0\0" + tiff(**details)
    jfif = b"JFIF\0\x01\x01\0\0\x01\0\x01\0\0"
    return (b"\xff\xd8" + b"\xff\xe0" + struct.pack(">H", 2 + len(jfif)) + jfif
            + b"\xff\xe1" + struct.pack(">H", 2 + len(exif)) + exif + b"\xff\xda\0\x02" + b"\0" * 32 + b"\xff\xd9")


def box(kind, payload):
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def heic(**details):
    exif = struct.pack(">I", 0) + tiff(**details)
    ftyp = box(b"ftyp", b"heic\0\0\0\0mif1heic")

    def meta(offset):
        infe = box(b"infe", bytes([2, 0, 0, 0]) + struct.pack(">HH", 1, 0) + b"Exif\0")
        iinf = box(b"iinf", b"\0\0\0\0" + struct.pack(">H", 1) + infe)
        iloc = box(b"iloc", b"\0\0\0\0" + bytes([0x44, 0x00]) + struct.pack(">HHHHII", 1, 1, 0, 1, offset, len(exif)))
        hdlr = box(b"hdlr", b"\0" * 8 + b"pict" + b"\0" * 13)
        return box(b"meta", b"\0\0\0\0" + hdlr + iinf + iloc)

    offset = len(ftyp) + len(meta(0)) + 8
    return ftyp + meta(offset) + box(b"mdat", exif)


def quicktime_seconds(moment):
    return int((moment - dt.datetime(1904, 1, 1, tzinfo=dt.timezone.utc)).total_seconds())


def mp4(moment, iso6709="+48.8566+002.3522/"):
    mvhd = box(b"mvhd", b"\0\0\0\0" + struct.pack(">II", quicktime_seconds(moment), 0) + b"\0" * 88)
    place = struct.pack(">HH", len(iso6709), 0x15C7) + iso6709.encode()
    return box(b"ftyp", b"isom\0\0\x02\0isomiso2") + box(b"moov", mvhd + box(b"udta", box(b"\xa9xyz", place)))


def apple_mov():
    names = [b"com.apple.quicktime.location.ISO6709", b"com.apple.quicktime.creationdate",
             b"com.apple.quicktime.make", b"com.apple.quicktime.model"]
    values = [b"+36.6002-121.8947+010.000/", b"2025-12-24T18:30:05-0800", b"Apple", b"iPhone 15"]
    keys = box(b"keys", b"\0\0\0\0" + struct.pack(">I", len(names))
               + b"".join(struct.pack(">I", 8 + len(n)) + b"mdta" + n for n in names))
    ilst = box(b"ilst", b"".join(box(struct.pack(">I", n + 1), box(b"data", b"\0\0\0\x01\0\0\0\0" + value))
                                 for n, value in enumerate(values)))
    meta = box(b"meta", box(b"hdlr", b"\0" * 8 + b"mdta" + b"\0" * 13) + keys + ilst)
    mvhd = box(b"mvhd", b"\0" * 100)  # no creation time
    return box(b"ftyp", b"qt  \0\0\0\0qt  ") + box(b"moov", mvhd + meta)


def png():
    exif = tiff(make="", model="", gps=None, taken="2021:02:03 04:05:06")
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + b"\0\0\0\0"  # noqa: E731
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", b"\0" * 13) + chunk(b"eXIf", exif) + chunk(b"IEND", b"")


def webp():
    exif = b"Exif\0\0" + tiff(make="Google", model="Pixel 8", gps=None)
    body = b"WEBP" + b"VP8X" + struct.pack("<I", 10) + b"\0" * 10 + b"EXIF" + struct.pack("<I", len(exif)) + exif
    body += b"\0" * (len(exif) & 1)
    return b"RIFF" + struct.pack("<I", len(body)) + body


class DetailsTest(unittest.TestCase):
    def read(self, data, suffix):
        with tempfile.NamedTemporaryFile(suffix=suffix) as file:
            file.write(data)
            file.flush()
            return photo_details.read(file.name)

    def test_exif_in_each_photo_format(self):
        expected = {"taken": "2023-07-04T15:20:11", "lat": 48.8566, "lon": 2.3522, "camera": "Canon EOS 80D"}
        for name, data in (("jpeg", jpeg()), ("big-endian jpeg", jpeg(order=">")), ("tiff raw", tiff()),
                           ("heic", heic())):
            with self.subTest(name):
                found = self.read(data, ".x")
                self.assertEqual(found["taken"], expected["taken"])
                self.assertAlmostEqual(found["lat"], expected["lat"], places=4)
                self.assertAlmostEqual(found["lon"], expected["lon"], places=4)
                self.assertEqual(found["camera"], expected["camera"])
        self.assertEqual(self.read(png(), ".png"), {"taken": "2021-02-03T04:05:06", "lat": None, "lon": None, "camera": ""})
        self.assertEqual(self.read(webp(), ".webp")["camera"], "Google Pixel 8")

    def test_southern_and_western_positions_and_padded_times(self):
        found = self.read(jpeg(gps=(-33.8688, -70.6693), taken="2016:09:28 16:52: 4"), ".jpg")
        self.assertEqual(found["taken"], "2016-09-28T16:52:04")
        self.assertLess(found["lat"], 0)
        self.assertLess(found["lon"], 0)

    def test_videos_carry_their_time_place_and_apple_camera(self):
        moment = dt.datetime(2023, 7, 4, 12, 0, tzinfo=dt.timezone.utc)
        found = self.read(mp4(moment), ".mp4")
        self.assertEqual(found["taken"], moment.astimezone().replace(tzinfo=None).isoformat(timespec="seconds"))
        self.assertEqual((found["lat"], found["lon"]), (48.8566, 2.3522))
        apple = self.read(apple_mov(), ".mov")
        self.assertEqual(apple, {"taken": "2025-12-24T18:30:05", "lat": 36.6002, "lon": -121.8947, "camera": "Apple iPhone 15"})

    def test_damaged_or_other_files_give_empty_details(self):
        empty = {"taken": "", "lat": None, "lon": None, "camera": ""}
        for data in (jpeg()[:60], b"\xff\xd8\xff\xe1\xff\xff", heic()[:40], b"not a photo", b"",
                     box(b"ftyp", b"isom") + struct.pack(">I4s", 999999, b"moov")):
            with self.subTest(data[:12]):
                self.assertEqual(self.read(data, ".jpg"), empty)
        self.assertEqual(self.read(jpeg(gps=(0.0, 0.0)), ".jpg")["lat"], None)  # "null island" means unknown


class QueryTest(unittest.TestCase):
    def test_dates_months_seasons_and_words(self):
        query = photo_query.parse("Photos from Paris in July 2023", TODAY)
        self.assertEqual((query.ranges, query.months, query.words), ([("2023-07-01", "2023-08-01")], set(), ["paris"]))
        query = photo_query.parse("beach videos last summer", TODAY)  # "last" alone is filler
        self.assertEqual((query.video, query.months, query.words), (True, {6, 7, 8}, ["beach"]))
        self.assertEqual(photo_query.parse("winter 2023", TODAY).ranges,
                         [("2023-01-01", "2023-02-01"), ("2023-02-01", "2023-03-01"), ("2023-12-01", "2024-01-01")])
        self.assertEqual(photo_query.parse("december photos 2019 2020", TODAY).months, {12})
        self.assertEqual(photo_query.parse("last month", TODAY).ranges, [("2026-10-01", "2026-11-01")])
        self.assertEqual(photo_query.parse("this week", TODAY).ranges, [("2026-11-23", "2026-11-30")])
        self.assertEqual(photo_query.parse("yesterday", TODAY).ranges, [("2026-11-28", "2026-11-29")])
        self.assertEqual(photo_query.parse("may 2024", TODAY).ranges, [("2024-05-01", "2024-06-01")])
        self.assertEqual(photo_query.parse("I may go", TODAY).words, ["go"])  # "may" alone is the verb
        self.assertEqual(photo_query.parse("IMG_1234 9999", TODAY).words, ["img", "1234", "9999"])
        self.assertEqual(photo_query.words_of("Île-de-France"), ["ile", "de", "france"])


# --- Place names ---------------------------------------------------------------------------------------

def _city(name, lat, lon, country, admin1):
    return "\t".join(["1", name, name, "", str(lat), str(lon), "P", "PPL", country, "", admin1, "", "", "", "5000",
                      "", "10", "Europe/Paris", "2024-01-01"])


GEONAMES = {
    "countryInfo.txt": b"#ISO\tISO3\tnum\tfips\tCountry\nFR\tFRA\t250\tFR\tFrance\nUS\tUSA\t840\tUS\tUnited States\n",
    "admin1CodesASCII.txt": "FR.11\tÎle-de-France\tIle-de-France\t1\nUS.CA\tCalifornia\tCalifornia\t2\n".encode(),
}
_zip = io.BytesIO()
with zipfile.ZipFile(_zip, "w") as _archive:
    _archive.writestr("cities1000.txt", "\n".join([_city("Paris", 48.85341, 2.3488, "FR", "11"),
                                                   _city("Versailles", 48.80359, 2.13424, "FR", "11"),
                                                   _city("Monterey", 36.60024, -121.89468, "US", "CA")]) + "\n")
GEONAMES["cities1000.zip"] = _zip.getvalue()


def fake_fetch(name, target):
    target.write_bytes(GEONAMES[name])


class PlacesCase(unittest.TestCase):
    def setUp(self):
        place_names.database_path().unlink(missing_ok=True)
        photo_index.database_path().unlink(missing_ok=True)
        self.addCleanup(place_names.database_path().unlink, missing_ok=True)
        self.addCleanup(photo_index.database_path().unlink, missing_ok=True)
        for patcher in (mock.patch.object(place_names, "_fetch", fake_fetch),
                        mock.patch.object(place_names, "MIN_PLACES", 2)):
            patcher.start()
            self.addCleanup(patcher.stop)


class PlaceNamesTest(PlacesCase):
    def test_the_nearest_town_within_reach_or_none(self):
        with self.assertRaisesRegex(place_names.PlaceError, "Local only"):
            place_names.prepare(offline=True)
        place_names.prepare(offline=False)
        self.assertEqual(oct(place_names.database_path().stat().st_mode & 0o777), "0o600")
        places = place_names.Places()
        self.addCleanup(places.close)
        self.assertEqual(places.near(48.8566, 2.3522), "Paris, Île-de-France, France")
        self.assertEqual(places.near(48.80, 2.13), "Versailles, Île-de-France, France")
        self.assertEqual(places.near(36.6002, -121.8947), "Monterey, California, United States")
        self.assertEqual(places.near(10.0, 10.0), "")  # far from every town

    def test_an_incomplete_list_is_refused_and_nothing_is_kept(self):
        with mock.patch.object(place_names, "MIN_PLACES", 100):
            with self.assertRaisesRegex(place_names.PlaceError, "incomplete"):
                place_names.prepare(offline=False)
        self.assertFalse(place_names.ready())


# --- The index ---------------------------------------------------------------------------------------

class IndexTest(PlacesCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "Pictures"
        (self.root / "2023 Paris trip").mkdir(parents=True)
        (self.root / ".hidden").mkdir()
        (self.root / "2023 Paris trip/IMG_0001.jpg").write_bytes(jpeg())
        (self.root / "IMG_0002.JPG").write_bytes(jpeg(make="samsung", model="Galaxy S26", taken="2026:11:13 15:29:34",
                                                      gps=(36.6002, -121.8947)))
        (self.root / "clip.mp4").write_bytes(mp4(dt.datetime(2024, 8, 1, 12, tzinfo=dt.timezone.utc), "+48.85+002.35/"))
        (self.root / "notes.txt").write_text("not a photo")
        (self.root / ".hidden/secret.jpg").write_bytes(jpeg())
        undated = self.root / "scan.png"
        undated.write_bytes(b"\x89PNG\r\n\x1a\n")
        os.utime(undated, (dt.datetime(2020, 5, 5, 12).timestamp(),) * 2)
        self.index = photo_index.PhotoIndex(lambda: {})

    def titles(self, query):
        return [hit["title"] for hit in photo_index.search(query, 10, TODAY)]

    def test_searching_by_date_place_camera_folder_and_kind(self):
        self.index.index([str(self.root)], offline=False)
        self.assertEqual(self.index.status()["photos"], 4)  # the text file and the hidden folder are left out
        self.assertEqual(self.titles("photos"), ["IMG_0002.JPG", "clip.mp4", "IMG_0001.jpg", "scan.png"])
        self.assertEqual(self.titles("Paris 2023"), ["IMG_0001.jpg"])
        self.assertEqual(self.titles("paris"), ["clip.mp4", "IMG_0001.jpg"])  # by place, and by folder name
        self.assertEqual(self.titles("ile de france videos"), ["clip.mp4"])
        self.assertEqual(self.titles("monterey"), ["IMG_0002.JPG"])
        self.assertEqual(self.titles("samsung november 2026"), ["IMG_0002.JPG"])
        self.assertEqual(self.titles("canon"), ["IMG_0001.jpg"])
        self.assertEqual(self.titles("photos from 2020"), ["scan.png"])  # the file's own time when it says nothing
        self.assertEqual(self.titles("trip"), ["IMG_0001.jpg"])
        self.assertEqual(self.titles("dog"), [])
        hit = photo_index.search("monterey", 1, TODAY)[0]
        self.assertEqual({key: hit[key] for key in ("kind", "taken", "place", "people", "video", "immich_url")},
                         {"kind": "photo", "taken": "2026-11-13T15:29:34", "place": "Monterey, California, United States",
                          "people": [], "video": False, "immich_url": ""})
        self.assertEqual((hit["id"], hit["location"]), (str(self.root / "IMG_0002.JPG"),) * 2)
        self.assertEqual(oct(photo_index.database_path().stat().st_mode & 0o777), "0o600")

    def test_changes_are_read_again_gone_files_forgotten_and_places_named_later(self):
        with mock.patch.object(place_names, "_fetch", side_effect=OSError("offline")):
            self.index.index([str(self.root)], offline=False)
        self.assertIn("Could not get place names", self.index.status()["message"])
        self.assertEqual(self.titles("monterey"), [])
        self.index.index([str(self.root)], offline=False)  # the place list arrives: earlier photos get places
        self.assertEqual(self.titles("monterey"), ["IMG_0002.JPG"])
        self.assertEqual(self.index.status()["read"], 0)  # nothing changed, nothing read again
        (self.root / "IMG_0002.JPG").write_bytes(jpeg(make="Nikon", model="Z6", taken="2026:11:14 10:00:00", gps=None))
        (self.root / "clip.mp4").unlink()
        self.index.index([str(self.root)], offline=False)
        self.assertEqual(self.index.status()["read"], 1)
        self.assertEqual(self.titles("nikon"), ["IMG_0002.JPG"])
        self.assertEqual(self.titles("videos"), [])
        self.index.index([str(self.root / "2023 Paris trip")], offline=False)  # a folder no longer chosen
        self.assertEqual(self.titles("photos"), ["IMG_0001.jpg"])
        self.index.forget()
        self.assertFalse(photo_index.database_path().exists())
        self.assertEqual(photo_index.search("photos", 5, TODAY), [])

    def test_a_current_cached_thumbnail_is_used_and_a_video_without_one_has_none(self):
        with tempfile.TemporaryDirectory() as cache, mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache}):
            photo = str(self.root / "IMG_0002.JPG")
            stamp = os.stat(photo).st_mtime_ns
            self.assertEqual(photo_index.thumbnail(photo, stamp, False), "file://" + quote(photo))
            self.assertEqual(photo_index.thumbnail(photo, stamp, True), "")
            cached = Path(cache) / "thumbnails/normal" / (hashlib.md5(("file://" + quote(photo)).encode()).hexdigest() + ".png")
            cached.parent.mkdir(parents=True)
            cached.write_bytes(b"png")
            self.assertEqual(photo_index.thumbnail(photo, stamp, True), "file://" + quote(str(cached)))
            os.utime(cached, ns=(stamp - 10**9, stamp - 10**9))  # older than the photo: not used
            self.assertEqual(photo_index.thumbnail(photo, stamp, False), "file://" + quote(photo))


# --- Settings, routes and the chat tool --------------------------------------------------------------

class FakeIndex:
    def __init__(self):
        self.woken = self.forgotten = 0

    def wake(self):
        self.woken += 1

    def forget(self):
        self.forgotten += 1

    def status(self):
        return {"state": "idle", "photos": 0, "read": 0, "message": "", "places": False}


class FoldersSourceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.server = SimpleNamespace(settings=settings_store.default_settings(), photo_index=FakeIndex(),
                                      immich_setup=SimpleNamespace(status=lambda: {"state": "idle", "message": ""}))

        def mutate(change):
            changed = copy.deepcopy(self.server.settings)
            change(changed)
            self.server.settings = settings_store.validate_settings(changed)

        self.server.mutate_settings = mutate
        for patcher in (mock.patch.object(photo_library, "find_local", return_value=None),
                        mock.patch.object(photo_routes.immich_setup, "readiness", return_value={"ok": True}),
                        mock.patch.object(photo_routes.immich_setup, "status", return_value={"installed": False})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_settings_check_the_source_and_folders(self):
        self.assertEqual(photo_library.validate_photos({})["source"], "immich")  # settings from before ``source``
        with self.assertRaisesRegex(photo_library.PhotoError, "at least one folder"):
            photo_library.validate_photos({"enabled": True, "source": "folders"})
        with self.assertRaisesRegex(photo_library.PhotoError, "absolute"):
            photo_library.validate_photos({"source": "folders", "folders": ["Pictures"]})
        with self.assertRaisesRegex(photo_library.PhotoError, "source"):
            photo_library.validate_photos({"source": "cloud"})

    def test_turning_on_and_off_from_the_wizard(self):
        code, reply = photo_routes.save(self.server, {}, {"source": "folders", "folders": ["/no/such/folder"]})
        self.assertEqual(code, 400)
        code, reply = photo_routes.save(self.server, {}, {"source": "folders", "folders": [self.folder]})
        self.assertEqual((code, reply["enabled"], reply["source"], reply["folders"]), (200, True, "folders", [self.folder]))
        self.assertEqual(self.server.photo_index.woken, 1)
        self.assertIn("index", reply)
        self.assertNotIn("http://127.0.0.1:2283", network.own_server_origins(
            {**self.server.settings, "photos": {**self.server.settings["photos"], "url": "http://127.0.0.1:2283"}}))
        tool = photo_search.photo_search_tools(lambda: self.server.settings)[0]
        self.assertIn("cannot see what is in a picture", tool.description)
        with mock.patch.object(photo_index, "search", return_value=[]):
            self.assertIn("dates, places, cameras", tool.handler({"query": "dog"}))
        code, reply = photo_routes.save(self.server, {}, {"enabled": False})
        self.assertEqual((reply["enabled"], reply["folders"], self.server.photo_index.forgotten), (False, [self.folder], 1))

    def test_find_a_file_asks_the_own_index(self):
        photo_routes.save(self.server, {}, {"source": "folders", "folders": [self.folder]})
        hit = {"kind": "photo", "id": "/p/a.jpg", "title": "a.jpg", "taken": "2023-07-04T15:20:11", "place": "Paris",
               "people": [], "video": False, "immich_url": "", "location": "/p/a.jpg", "thumbnail": "file:///p/a.jpg"}
        with mock.patch.object(photo_index, "search", return_value=[hit]) as search:
            code, reply = photo_routes.search(self.server, {"q": ["paris"]}, {})
        self.assertEqual((code, reply["hits"]), (200, [hit]))
        self.assertEqual(search.call_args.args, ("paris", 8))
        with mock.patch.object(photo_index, "search", return_value=[hit]):
            text = photo_search.search(lambda: self.server.settings, {"query": "paris"})
        self.assertEqual(json.loads(text)["photos"][0]["file"], "a.jpg")
        self.assertEqual(photo_search.photo_card(text)["photos"][0]["thumbnail"], "file:///p/a.jpg")


if __name__ == "__main__":
    unittest.main()
