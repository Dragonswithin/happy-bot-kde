"""Happy Bot's own photo search: an index of the photos and videos in the folders the user chose.

For users who do not run Immich (photo_library.py's other ``source``), the ``photos`` settings section
can hold ``source: "folders"`` and ``folders``. This module keeps one SQLite table of the photos found
there (``database_path``, private to the user), with what each file says about itself
(photo_details.py): when it was taken (the file's modification time when it does not say), the GPS
position and the nearest town's name (place_names.py), and the camera. Nothing looks at the pictures
themselves, so a search finds photos by date, place, camera, folder and file name (photo_query.py),
not by what they show or who is in them.

``PhotoIndex`` is the daemon's one indexer. Its thread (``run``, started by daemon_http.py) reads the
folders when the daemon starts, when the settings change (``wake``) and every ``RESCAN_SECONDS``, at the
lowest CPU priority. A pass first prepares the place names (once; a failure, or Local only, is noted in
``status`` and the photos are indexed without them), then walks the folders (hidden folders skipped,
links not followed), reads only files that are new or whose size or time changed, names the places of
photos read before the place names arrived, and forgets files that are gone or outside the folders.
``forget`` stops a pass and deletes the index file, for when the user turns this photo search off.
``status`` is ``{"state": "idle"|"reading"|"done"|"failed", "photos", "read", "message", "places"}``.

``search`` runs on the caller's thread against the table, read-only: photos matching every date and
word of the query, newest first, as the same hits photo_library.py returns for Immich (``kind``
"photo", ``id`` the path, no ``people``, no ``immich_url``). A hit's ``thumbnail`` is the file's
picture in the freedesktop thumbnail cache when one is current, else the photo itself (the popup
scales it), else "" (a video without a cached thumbnail).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from . import feature_runtime, photo_details, photo_query, place_names

RESCAN_SECONDS = 6 * 3600
COMMIT_EVERY = 200
MEDIA_TYPES = photo_details.PHOTO_TYPES | photo_details.VIDEO_TYPES
SCHEMA = ("CREATE TABLE IF NOT EXISTS photos (path TEXT PRIMARY KEY, size INTEGER, stamp INTEGER, taken TEXT, "
          "lat REAL, lon REAL, place TEXT, camera TEXT, video INTEGER, words TEXT, place_words TEXT)",
          "CREATE INDEX IF NOT EXISTS photos_taken ON photos(taken)")


def database_path() -> Path:
    from .feature_locations import file_path
    return file_path("photo_index", feature_runtime.folder().parent / "photo-index.sqlite")


def _connect() -> sqlite3.Connection:
    path = database_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = not path.exists()
    db = sqlite3.connect(path)
    if fresh:
        os.chmod(path, 0o600)
    for statement in SCHEMA:
        db.execute(statement)
    return db


def _key(words: list[str]) -> str:
    """Words stored with a space before each, so ``LIKE '% word%'`` matches a word's start."""
    return "".join(" " + word for word in words)


def _walk(folders: list[str]):
    for folder in folders:
        for root, dirs, files in os.walk(folder):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in files:
                if not name.startswith(".") and os.path.splitext(name)[1].lower() in MEDIA_TYPES:
                    path = os.path.join(root, name)
                    yield path, os.path.relpath(path, folder)


def _row(path: str, relative: str, stat: os.stat_result, places: place_names.Places | None) -> tuple:
    details = photo_details.read(path)
    taken = details["taken"] or dt.datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")
    lat, lon = details["lat"], details["lon"]
    place = places.near(lat, lon) if places and lat is not None else ""
    video = os.path.splitext(path)[1].lower() in photo_details.VIDEO_TYPES
    words = _key(photo_query.words_of(relative) + photo_query.words_of(details["camera"]))
    return (path, stat.st_size, stat.st_mtime_ns, taken, lat, lon, place, details["camera"], int(video), words,
            _key(photo_query.words_of(place)))


class PhotoIndex:
    """The daemon's photo indexer; ``read_settings`` gives the current settings."""

    def __init__(self, read_settings: Callable[[], dict[str, Any]]) -> None:
        self._read_settings = read_settings
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._pass = threading.Lock()  # held while a pass reads the folders
        self._lock = threading.Lock()
        self._status: dict[str, Any] = {"state": "idle", "photos": _count(), "read": 0, "message": "",
                                        "places": place_names.ready()}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._status, places=place_names.ready())

    def _report(self, **changes: Any) -> None:
        with self._lock:
            self._status.update(changes)

    def wake(self) -> None:
        """Read the folders again soon (the settings changed, or the user asked)."""
        self._wake.set()

    def forget(self) -> None:
        """Stop any pass and delete the index."""
        self._stop.set()
        with self._pass:
            database_path().unlink(missing_ok=True)
            self._stop.clear()
        self._report(state="idle", photos=0, read=0, message="")

    def run(self, closing: threading.Event) -> None:
        try:
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)
        except OSError:
            pass
        while not closing.is_set():
            self._wake.clear()
            photos = self._read_settings().get("photos") or {}
            if photos.get("enabled") and photos.get("source") == "folders":
                local_only = bool(self._read_settings().get("agent", {}).get("local_only"))
                try:
                    self.index(photos.get("folders") or [], local_only)
                except (OSError, sqlite3.Error) as error:
                    self._report(state="failed", message=f"Could not read your photos: {error}")
            self._wake.wait(RESCAN_SECONDS)

    def index(self, folders: list[str], offline: bool) -> None:
        """One pass over ``folders``; see the module header."""
        with self._pass:
            self._report(state="reading", read=0, message="")
            note = ""
            try:
                place_names.prepare(offline, lambda text: self._report(message=text))
            except place_names.PlaceError as error:
                note = str(error)
            places = place_names.Places() if place_names.ready() else None
            db = _connect()
            try:
                self._read(db, folders, places)
                if self._stop.is_set():
                    return
                if places:
                    for path, lat, lon in db.execute("SELECT path, lat, lon FROM photos WHERE lat IS NOT NULL "
                                                     "AND place = ''").fetchall():
                        place = places.near(lat, lon)
                        if place:
                            db.execute("UPDATE photos SET place = ?, place_words = ? WHERE path = ?",
                                       (place, _key(photo_query.words_of(place)), path))
                db.commit()
                total = db.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
            finally:
                db.close()
                if places:
                    places.close()
            self._report(state="done", photos=total, message=note)

    def _read(self, db: sqlite3.Connection, folders: list[str], places: place_names.Places | None) -> None:
        known = {path: (size, stamp) for path, size, stamp in db.execute("SELECT path, size, stamp FROM photos")}
        seen: set[str] = set()
        read = 0
        for path, relative in _walk(folders):
            if self._stop.is_set():
                return
            if path in seen:
                continue  # a folder inside another chosen folder
            try:
                stat = os.stat(path)
            except OSError:
                continue
            seen.add(path)
            if known.get(path) == (stat.st_size, stat.st_mtime_ns):
                continue
            db.execute("INSERT OR REPLACE INTO photos VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       _row(path, relative, stat, places))
            read += 1
            if read % COMMIT_EVERY == 0:
                db.commit()
                self._report(read=read, photos=len(seen))
        gone = [(path,) for path in known if path not in seen]
        db.executemany("DELETE FROM photos WHERE path = ?", gone)
        self._report(read=read)


def _count() -> int:
    if not database_path().is_file():
        return 0
    try:
        db = sqlite3.connect(f"file:{database_path()}?mode=ro", uri=True)
        try:
            return db.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
        finally:
            db.close()
    except sqlite3.Error:
        return 0


def thumbnail(path: str, stamp_ns: int, video: bool) -> str:
    """A picture of the photo for the popup, as a ``file://`` address; "" when there is none."""
    uri = "file://" + quote(path)
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "thumbnails"
    name = hashlib.md5(uri.encode()).hexdigest() + ".png"
    for size in ("large", "normal", "x-large"):
        cached = cache / size / name
        try:
            if cached.stat().st_mtime_ns >= stamp_ns:
                return "file://" + quote(str(cached))
        except OSError:
            continue
    return "" if video else uri


def search(query: str, limit: int, today: dt.date | None = None) -> list[dict[str, Any]]:
    """Photos matching ``query``, newest first; [] when there is no index yet."""
    if not database_path().is_file():
        return []
    wanted = photo_query.parse(query, today or dt.date.today())
    clauses, values = [], []
    if wanted.ranges:
        clauses.append("(" + " OR ".join("(taken >= ? AND taken < ?)" for _ in wanted.ranges) + ")")
        values += [day for span in wanted.ranges for day in span]
    if wanted.months:
        clauses.append(f"CAST(substr(taken, 6, 2) AS INTEGER) IN ({', '.join('?' * len(wanted.months))})")
        values += sorted(wanted.months)
    if wanted.video:
        clauses.append("video = 1")
    for word in wanted.words:
        clauses.append("(words || place_words) LIKE ?")
        values.append(f"% {word}%")
    sql = ("SELECT path, stamp, taken, place, video FROM photos" + (" WHERE " + " AND ".join(clauses) if clauses else "")
           + " ORDER BY taken DESC LIMIT ?")
    try:
        db = sqlite3.connect(f"file:{database_path()}?mode=ro", uri=True)
        try:
            rows = db.execute(sql, [*values, max(1, min(limit, 100))]).fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return []
    return [{"kind": "photo", "id": path, "title": os.path.basename(path), "taken": taken, "place": place or "",
             "people": [], "video": bool(video), "immich_url": "", "location": path,
             "thumbnail": thumbnail(path, stamp, bool(video))} for path, stamp, taken, place, video in rows]
