"""Place names for GPS positions, offline: the nearest town to where a photo was taken.

Happy Bot's own photo search (photo_index.py) names a photo's place ("Paris, Île-de-France, France")
from the GPS position in the file (photo_details.py). The names come from GeoNames
(geonames.org, CC BY 4.0): every town of more than 1,000 people (``cities1000.zip``, about 11 MB),
with the names of regions (``admin1CodesASCII.txt``) and countries (``countryInfo.txt``).

``prepare`` downloads the three files once (``SOURCE``, a public address; refused when the user chose
Local only, ``offline``) and builds a small SQLite table, ``places(lat, lon, name, region, country)``,
published at ``database_path`` only when complete. GeoNames changes the files daily, so they cannot be
pinned by checksum like a model; instead each download has a size limit (``LIMITS``), the archive's
member is size-checked before it is unpacked, and the table must hold at least ``MIN_PLACES`` rows.
Only the parsed text is kept. ``Places.near`` answers lookups on the caller's thread: the towns
within ``MAX_KM`` (a latitude band from the index, then distance), nearest first, cached per 0.01°.
"""

from __future__ import annotations

import io
import math
import os
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from typing import Callable

from . import feature_runtime
from .network import urlopen

SOURCE = "https://download.geonames.org/export/dump/"
LIMITS = {"cities1000.zip": 40_000_000, "admin1CodesASCII.txt": 4_000_000, "countryInfo.txt": 1_000_000}
MAX_UNPACKED = 200_000_000
MIN_PLACES = 1000
MAX_KM = 30
DOWNLOAD_MB = 11  # what ``prepare`` downloads, for the setup's wording


class PlaceError(ValueError):
    """The place names could not be prepared; the message says why."""


def database_path() -> Path:
    from .feature_locations import file_path
    return file_path("photo_index", feature_runtime.folder() / "place-names.sqlite")


def ready() -> bool:
    return database_path().is_file()


def _fetch(name: str, target: Path) -> None:
    received = 0
    with urlopen(SOURCE + name, timeout=90, public=True) as response, target.open("wb") as output:
        while chunk := response.read(256 * 1024):
            received += len(chunk)
            if received > LIMITS[name]:
                raise PlaceError("The place names download was larger than expected. Try again later.")
            output.write(chunk)


def _rows(text: str, columns: int):
    for line in text.splitlines():
        if line and not line.startswith("#"):
            parts = line.split("\t")
            if len(parts) >= columns:
                yield parts


def _build(folder: Path, target: Path) -> int:
    countries = {parts[0]: parts[4] for parts in _rows((folder / "countryInfo.txt").read_text("utf-8"), 5)}
    regions = {parts[0]: parts[1] for parts in _rows((folder / "admin1CodesASCII.txt").read_text("utf-8"), 2)}
    with zipfile.ZipFile(folder / "cities1000.zip") as archive:
        member = archive.getinfo("cities1000.txt")
        if member.file_size > MAX_UNPACKED:
            raise PlaceError("The place names list was larger than expected. Try again later.")
        cities = io.TextIOWrapper(archive.open(member), encoding="utf-8")
        db = sqlite3.connect(target)
        try:
            db.execute("CREATE TABLE places (lat REAL, lon REAL, name TEXT, region TEXT, country TEXT)")
            count = 0
            for line in cities:
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 11:
                    continue
                try:
                    lat, lon = float(parts[4]), float(parts[5])
                except ValueError:
                    continue
                region = regions.get(f"{parts[8]}.{parts[10]}", "")
                db.execute("INSERT INTO places VALUES (?, ?, ?, ?, ?)",
                           (lat, lon, parts[1], region, countries.get(parts[8], parts[8])))
                count += 1
            db.execute("CREATE INDEX places_lat ON places(lat)")
            db.commit()
        finally:
            db.close()
    return count


def prepare(offline: bool, progress: Callable[[str], None] | None = None) -> None:
    """Download and build the place names once; raises ``PlaceError``."""
    if ready():
        return
    if offline:
        raise PlaceError(f"Place names need a one-time {DOWNLOAD_MB} MB download from GeoNames, and Local only "
                         "is on. Photos are still found by date, camera and folder.")
    target = database_path()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        folder = Path(tmp)
        try:
            for name in LIMITS:
                if progress:
                    progress(f"Downloading place names ({name})…")
                _fetch(name, folder / name)
            if progress:
                progress("Preparing place names…")
            count = _build(folder, folder / "places.sqlite")
        except (OSError, zipfile.BadZipFile, KeyError, UnicodeDecodeError, sqlite3.Error) as error:
            raise PlaceError(f"Could not get place names from GeoNames: {error}") from error
        if count < MIN_PLACES:
            raise PlaceError("The place names list from GeoNames was incomplete. Try again later.")
        os.chmod(folder / "places.sqlite", 0o600)
        (folder / "places.sqlite").replace(target)


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    a = math.sin(math.radians(lat2 - lat1) / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(
        math.radians(lat2)) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12742 * math.asin(min(1.0, math.sqrt(a)))


class Places:
    """Lookups in the prepared place names; ``close`` when done. Not shared between threads."""

    def __init__(self) -> None:
        self._db = sqlite3.connect(f"file:{database_path()}?mode=ro", uri=True)
        self._cache: dict[tuple[float, float], str] = {}

    def near(self, lat: float, lon: float) -> str:
        """``"Town, Region, Country"`` nearest to the position within ``MAX_KM``, or ""."""
        key = (round(lat, 2), round(lon, 2))
        if key not in self._cache:
            band = MAX_KM / 111
            width = band / max(math.cos(math.radians(lat)), 0.01)
            rows = self._db.execute("SELECT lat, lon, name, region, country FROM places WHERE lat BETWEEN ? AND ? "
                                    "AND lon BETWEEN ? AND ?", (lat - band, lat + band, lon - width, lon + width))
            best = min(((_km(lat, lon, row[0], row[1]), row[2:]) for row in rows), default=None, key=lambda f: f[0])
            self._cache[key] = (", ".join(dict.fromkeys(part for part in best[1] if part))
                                if best and best[0] <= MAX_KM else "")
        return self._cache[key]

    def close(self) -> None:
        self._db.close()
