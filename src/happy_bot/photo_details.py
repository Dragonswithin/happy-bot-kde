"""A photo's or video's own details, read with the standard library: when it was taken, where, and the camera.

Happy Bot's own photo search (photo_index.py) knows a picture only by what the file says about itself,
so this module reads the details cameras and phones write into the file, without decoding the picture:

- EXIF in a TIFF structure (``_tiff``): ``DateTimeOriginal`` (else ``DateTimeDigitized``, else
  ``DateTime``), the GPS position and the camera's make and model. It is found inside JPEG (``APP1``),
  PNG (``eXIf``), WebP (``EXIF``), HEIF/HEIC/AVIF (the ``Exif`` item of the ``meta`` box), Fujifilm RAF (its
  preview JPEG), Canon CR3 (``CMT1``/``CMT2``/``CMT4``) and the TIFF-based raw formats (DNG, NEF, CR2, ARW,
  ORF, RW2, PEF, SRW), which are TIFF themselves.
- MP4, MOV and 3GP videos (``_movie``): the ``mvhd`` creation time (UTC, shown in this computer's time
  zone), GPS from ``©xyz`` (Android) or Apple's ``com.apple.quicktime`` keys, which also give the local
  creation date and the camera.

``read(path)`` returns ``{"taken", "lat", "lon", "camera"}`` with what it found: ``taken`` is local time as
``YYYY-MM-DDTHH:MM:SS`` (EXIF has no time zone) or ``""``, ``lat``/``lon`` decimal degrees or ``None``,
``camera`` text or ``""``. Any other file, or one that is damaged, gives empty details and never an error:
the caller falls back to the file's modification time. Each read is bounded (``MAX_BOX_READ``, entry
counts, loop limits), so a hostile file costs at most a few small reads; nothing is written.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import struct
from typing import Any, BinaryIO

PHOTO_TYPES = frozenset({".jpg", ".jpeg", ".jpe", ".heic", ".heif", ".avif", ".png", ".webp", ".gif", ".tif", ".tiff",
                         ".dng", ".nef", ".cr2", ".cr3", ".arw", ".orf", ".rw2", ".raf", ".pef", ".srw"})
VIDEO_TYPES = frozenset({".mp4", ".m4v", ".mov", ".3gp", ".mkv", ".webm", ".avi"})
MAX_BOX_READ = 1 << 20  # the most read from one structure (an ``iloc`` table, a ``keys`` list)
MAX_ENTRIES = 1000
HEIF_BRANDS = frozenset({b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1", b"avif", b"avis"})
_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8}
_MAKE, _MODEL, _DATE_TIME, _EXIF_IFD, _GPS_IFD = 0x010F, 0x0110, 0x0132, 0x8769, 0x8825
_ORIGINAL, _DIGITIZED = 0x9003, 0x9004
_QUICKTIME_EPOCH = dt.datetime(1904, 1, 1, tzinfo=dt.timezone.utc)
_DATE = re.compile(r"(\d{4})[:-](\d{1,2})[:-](\d{1,2})[ T] ?(\d{1,2}): ?(\d{1,2}): ?(\d{1,2})")
_ISO6709 = re.compile(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)")


class _Damaged(ValueError):
    """The file ended or pointed outside itself where a structure should be."""


def _at(file: BinaryIO, offset: int, length: int) -> bytes:
    if offset < 0 or length < 0:
        raise _Damaged("negative offset")
    file.seek(offset)
    data = file.read(length)
    if len(data) != length:
        raise _Damaged("short read")
    return data


# --- EXIF (TIFF structure) ---------------------------------------------------------------------------

def _ifd(file: BinaryIO, base: int, order: str, offset: int) -> dict[int, tuple[int, int, bytes]]:
    """One image file directory: ``{tag: (type, count, the entry's 4 value bytes)}``."""
    count = struct.unpack(order + "H", _at(file, base + offset, 2))[0]
    if count > MAX_ENTRIES:
        raise _Damaged("too many entries")
    raw = _at(file, base + offset + 2, count * 12)
    entries = {}
    for n in range(count):
        tag, kind, values = struct.unpack(order + "HHI", raw[n * 12:n * 12 + 8])
        entries[tag] = (kind, values, raw[n * 12 + 8:n * 12 + 12])
    return entries


def _value(file: BinaryIO, base: int, order: str, entry: tuple[int, int, bytes]) -> bytes:
    kind, count, inline = entry
    length = _TYPE_SIZES.get(kind, 1) * count
    if length <= 4:
        return inline[:length]
    return _at(file, base + struct.unpack(order + "I", inline)[0], min(length, 4096))


def _text(file, base, order, entries, tag) -> str:
    if tag not in entries or entries[tag][0] != 2:
        return ""
    return _value(file, base, order, entries[tag]).split(b"\0")[0].decode("utf-8", "replace").strip()


def _number(order, entry) -> int:
    kind, _count, inline = entry
    return struct.unpack(order + ("H" if kind == 3 else "I"), inline[:2] if kind == 3 else inline)[0]


def _degrees(file, base, order, entries, tag, ref_tag, negative: bytes) -> float | None:
    if tag not in entries or entries[tag][0] != 5 or entries[tag][1] != 3:
        return None
    parts = struct.unpack(order + "6I", _value(file, base, order, entries[tag]))
    if 0 in parts[1::2]:
        return None
    value = parts[0] / parts[1] + parts[2] / parts[3] / 60 + parts[4] / parts[5] / 3600
    ref = _value(file, base, order, entries[ref_tag])[:1] if ref_tag in entries else b""
    return -value if ref == negative else value


def _date(text: str) -> str:
    """``2023:07:04 15:20:11`` (or with ``-``, ``T``, or the space-padded ``16:52: 4`` some cameras write) as
    ``2023-07-04T15:20:11``; "" if it is not a real date."""
    found = _DATE.match(text.strip())
    if not found:
        return ""
    try:
        return dt.datetime(*(int(part) for part in found.groups())).isoformat(timespec="seconds")
    except ValueError:
        return ""


def _camera(make: str, model: str) -> str:
    return model if model.lower().startswith(make.lower().split(" ")[0]) else " ".join(p for p in (make, model) if p)


def _place(lat: float | None, lon: float | None) -> dict[str, Any]:
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return {}
    return {"lat": round(lat, 6), "lon": round(lon, 6)}


def _tiff_start(file: BinaryIO, base: int) -> tuple[str, dict]:
    head = _at(file, base, 8)
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    if order is None:
        raise _Damaged("not TIFF")
    return order, _ifd(file, base, order, struct.unpack(order + "I", head[4:8])[0])


def _exif_date(file, base, order, entries) -> str:
    for tag in (_ORIGINAL, _DIGITIZED, _DATE_TIME):
        found = _date(_text(file, base, order, entries, tag))
        if found:
            return found
    return ""


def _gps(file, base, order, entries) -> dict[str, Any]:
    return _place(_degrees(file, base, order, entries, 2, 1, b"S"), _degrees(file, base, order, entries, 4, 3, b"W"))


def _tiff(file: BinaryIO, base: int) -> dict[str, Any]:
    """The details in a TIFF structure starting at ``base`` (offsets inside it count from there)."""
    order, first = _tiff_start(file, base)
    details: dict[str, Any] = {"camera": _camera(_text(file, base, order, first, _MAKE),
                                                 _text(file, base, order, first, _MODEL))}
    date = ""
    if _EXIF_IFD in first:
        date = _exif_date(file, base, order, _ifd(file, base, order, _number(order, first[_EXIF_IFD])))
    details["taken"] = date or _exif_date(file, base, order, first)
    if _GPS_IFD in first:
        details.update(_gps(file, base, order, _ifd(file, base, order, _number(order, first[_GPS_IFD]))))
    return details


# --- Containers that hold EXIF -----------------------------------------------------------------------

def _jpeg(file: BinaryIO, base: int) -> dict[str, Any]:
    position = base + 2
    for _ in range(MAX_ENTRIES):
        marker = _at(file, position, 4)
        if marker[0] != 0xFF:
            return {}
        if marker[1] == 0xFF:  # fill byte
            position += 1
            continue
        if marker[1] in (0xD9, 0xDA):  # end of image, start of the picture data
            return {}
        length = struct.unpack(">H", marker[2:4])[0]
        if marker[1] == 0xE1 and _at(file, position + 4, 6) == b"Exif\0\0":
            return _tiff(file, position + 10)
        position += 2 + length
    return {}


def _png(file: BinaryIO, size: int) -> dict[str, Any]:
    position = 8
    for _ in range(100_000):
        if position + 8 > size:
            return {}
        length, kind = struct.unpack(">I4s", _at(file, position, 8))
        if kind == b"eXIf":
            return _tiff(file, position + 8)
        if kind == b"IEND":
            return {}
        position += 12 + length
    return {}


def _webp(file: BinaryIO, size: int) -> dict[str, Any]:
    position = 12
    while position + 8 <= size:
        kind, length = struct.unpack("<4sI", _at(file, position, 8))
        if kind == b"EXIF":
            start = position + 8
            return _tiff(file, start + 6 if _at(file, start, 6) == b"Exif\0\0" else start)
        position += 8 + length + (length & 1)
    return {}


def _boxes(file: BinaryIO, start: int, end: int):
    """The ISO base media boxes between ``start`` and ``end``: ``(type, content start, box end)``."""
    position = start
    for _ in range(100_000):
        if position + 8 > end:
            return
        size, kind = struct.unpack(">I4s", _at(file, position, 8))
        header = 8
        if size == 1:
            size, header = struct.unpack(">Q", _at(file, position + 8, 8))[0], 16
        elif size == 0:
            size = end - position
        if size < header or position + size > end:
            return
        yield kind, position + header, position + size
        position += size


def _iloc(data: bytes) -> dict[int, tuple[int, int, int]]:
    """An ``iloc`` box's items: ``{item id: (construction method, offset, length)}`` of their first extent."""
    position = 4
    version = data[0]

    def take(width: int) -> int:
        nonlocal position
        if position + width > len(data):
            raise _Damaged("iloc ends early")
        position += width
        return int.from_bytes(data[position - width:position], "big")

    sizes = take(2)
    offset_size, length_size, base_size = sizes >> 12, (sizes >> 8) & 15, (sizes >> 4) & 15
    index_size = sizes & 15 if version in (1, 2) else 0
    found = {}
    for _ in range(min(take(2 if version < 2 else 4), 10_000)):
        item = take(2 if version < 2 else 4)
        method = take(2) & 15 if version in (1, 2) else 0
        take(2)  # data reference index
        base = take(base_size)
        first = None
        for _ in range(take(2)):
            take(index_size)
            offset, length = take(offset_size), take(length_size)
            first = first or (method, base + offset, length)
        if first:
            found[item] = first
    return found


def _heif(file: BinaryIO, size: int) -> dict[str, Any]:
    meta = next(((start, stop) for kind, start, stop in _boxes(file, 0, size) if kind == b"meta"), None)
    if meta is None:
        return {}
    exif_items, locations, idat = [], {}, 0
    for kind, start, stop in _boxes(file, meta[0] + 4, meta[1]):  # ``meta`` is a full box
        if kind == b"iinf":
            version = _at(file, start, 1)[0]
            for entry, entry_start, _end in _boxes(file, start + 4 + (2 if version == 0 else 4), stop):
                entry_version = _at(file, entry_start, 1)[0]
                if entry == b"infe" and entry_version >= 2:
                    width = 2 if entry_version == 2 else 4
                    head = _at(file, entry_start + 4, width + 6)
                    if head[width + 2:] == b"Exif":
                        exif_items.append(int.from_bytes(head[:width], "big"))
        elif kind == b"iloc":
            locations = _iloc(_at(file, start, min(stop - start, MAX_BOX_READ)))
        elif kind == b"idat":
            idat = start
    for item in exif_items:
        if item in locations:
            method, offset, _length = locations[item]
            offset += idat if method == 1 else 0
            return _tiff(file, offset + 4 + struct.unpack(">I", _at(file, offset, 4))[0])
    return {}


def _raf(file: BinaryIO) -> dict[str, Any]:
    return _jpeg(file, struct.unpack(">I", _at(file, 84, 4))[0])


# --- Videos (and Canon CR3, which shares their format) -----------------------------------------------

def _iso6709(text: str) -> dict[str, Any]:
    found = _ISO6709.match(text.strip())
    return _place(float(found.group(1)), float(found.group(2))) if found else {}


def _apple_keys(file: BinaryIO, start: int, stop: int) -> dict[str, Any]:
    """QuickTime ``meta``: ``keys`` names the values in ``ilst`` (``com.apple.quicktime.*``)."""
    if _at(file, start + 4, 4) != b"hdlr":  # an MP4 ``meta`` is a full box; QuickTime's is not
        start += 4
    names, values = [], {}
    for kind, box_start, box_stop in _boxes(file, start, stop):
        if kind == b"keys":
            data = _at(file, box_start, min(box_stop - box_start, MAX_BOX_READ))
            position = 8
            for _ in range(min(struct.unpack(">I", data[4:8])[0], MAX_ENTRIES)):
                length = struct.unpack(">I", data[position:position + 4])[0]
                if length < 8:
                    break
                names.append(data[position + 8:position + length].decode("utf-8", "replace"))
                position += length
        elif kind == b"ilst":
            for index, item_start, item_stop in _boxes(file, box_start, box_stop):
                for inner, data_start, data_stop in _boxes(file, item_start, item_stop):
                    if inner == b"data" and data_stop - data_start <= 4096:
                        values[int.from_bytes(index, "big")] = _at(file, data_start + 8, data_stop - data_start - 8)
    named = {names[n - 1]: value.decode("utf-8", "replace") for n, value in values.items() if 0 < n <= len(names)}
    details: dict[str, Any] = _iso6709(named.get("com.apple.quicktime.location.ISO6709", ""))
    date = _date(named.get("com.apple.quicktime.creationdate", ""))
    if date:
        details["taken"] = date
    camera = _camera(named.get("com.apple.quicktime.make", ""), named.get("com.apple.quicktime.model", ""))
    if camera:
        details["camera"] = camera
    return details


def _canon(file: BinaryIO, start: int, stop: int) -> dict[str, Any]:
    details: dict[str, Any] = {}
    for kind, box_start, _end in _boxes(file, start + 16, stop):  # after the box's 16-byte UUID
        if kind == b"CMT1":
            found = _tiff(file, box_start)
            details.setdefault("camera", found.get("camera", ""))
            details.setdefault("taken", found.get("taken", ""))
        elif kind == b"CMT2":
            order, entries = _tiff_start(file, box_start)
            details["taken"] = _exif_date(file, box_start, order, entries) or details.get("taken", "")
        elif kind == b"CMT4":
            order, entries = _tiff_start(file, box_start)
            details.update(_gps(file, box_start, order, entries))
    return details


def _movie(file: BinaryIO, size: int) -> dict[str, Any]:
    moov = next(((start, stop) for kind, start, stop in _boxes(file, 0, size) if kind == b"moov"), None)
    if moov is None:
        return {}
    details: dict[str, Any] = {}
    created = ""
    for kind, start, stop in _boxes(file, *moov):
        if kind == b"mvhd":
            head = _at(file, start, 12)
            seconds = struct.unpack(">Q", head[4:12])[0] if head[0] == 1 else struct.unpack(">I", head[4:8])[0]
            if seconds:
                moment = _QUICKTIME_EPOCH + dt.timedelta(seconds=seconds)
                if 1990 <= moment.year <= dt.date.today().year + 1:
                    created = moment.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
        elif kind == b"udta":
            for inner, inner_start, inner_stop in _boxes(file, start, stop):
                if inner == b"\xa9xyz" and inner_stop - inner_start <= 256:
                    details.update(_iso6709(_at(file, inner_start + 4, inner_stop - inner_start - 4).decode("ascii", "ignore")))
        elif kind == b"meta":
            details.update(_apple_keys(file, start, stop))
        elif kind == b"uuid":
            details.update({key: value for key, value in _canon(file, start, stop).items() if value})
    details.setdefault("taken", created)
    return details


# --- Entry point -------------------------------------------------------------------------------------

def read(path: str | os.PathLike[str]) -> dict[str, Any]:
    """The details ``path`` carries: ``{"taken", "lat", "lon", "camera"}``, each empty when not found."""
    details: dict[str, Any] = {}
    try:
        with open(path, "rb") as file:
            size = os.fstat(file.fileno()).st_size
            head = file.read(16)
            if head[:3] == b"\xff\xd8\xff":
                details = _jpeg(file, 0)
            elif head[:8] == b"\x89PNG\r\n\x1a\n":
                details = _png(file, size)
            elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                details = _webp(file, size)
            elif head[:15] == b"FUJIFILMCCD-RAW":
                details = _raf(file)
            elif head[:2] in (b"II", b"MM"):
                details = _tiff(file, 0)
            elif head[4:8] == b"ftyp":
                details = _heif(file, size) if head[8:12] in HEIF_BRANDS else _movie(file, size)
            elif head[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip"):  # QuickTime from before ``ftyp``
                details = _movie(file, size)
    except (OSError, _Damaged, struct.error, ValueError, OverflowError):
        details = {}
    return {"taken": details.get("taken") or "", "lat": details.get("lat"), "lon": details.get("lon"),
            "camera": " ".join(str(details.get("camera") or "").split())}
