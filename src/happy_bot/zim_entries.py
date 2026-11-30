"""Finding one entry's bytes inside a ZIM archive file directly, for what the reader cannot hand over.

The reader tool server (openzim-mcp, ``offline_reader``) returns an entry whole, base64 in one
reply, and refuses anything over 25 MB. A video or a scanned book cannot be shown through that, and
a video player asks for parts of a file, not all of it. A ZIM archive stores such files as they are,
in clusters that are not compressed, so once the entry is found its bytes can be read straight from
the archive file at a known position. ``locate`` finds that position; the page server
(``offline_pages``) then serves byte ranges from the file itself. ``main_page`` gives the path of an
archive's front page, for archives that are browsed from it because they have no search index.

What is read, all little-endian (the openZIM file format, major versions 5 and 6):

- the 80-byte header: a magic number, the version, how many entries and clusters there are, where
  the path pointer list, the cluster pointer list and the MIME type list start, and the index of the
  main page;
- the path pointer list: one 8-byte position per entry, entries ordered by namespace and then path,
  byte by byte, which is what makes a binary search possible;
- a directory entry: its MIME type's number (``0xffff`` marks a redirect, which names another
  entry's index instead), its namespace, its cluster and blob numbers, then its path and title, each
  ending in a zero byte;
- a cluster: one byte saying how it is compressed (the low four bits; 0 and 1 mean not at all) and
  whether its offsets are 8 bytes wide (bit ``0x10``) instead of 4, then one offset per blob plus
  one, counted from the byte after that first one.

Only the current naming scheme is understood, where content is in namespace ``C`` and the main page
is the redirect ``W/mainPage``; an older archive, an entry stored compressed (text is, and the
reader serves it), a missing entry and a split archive all give ``None``, and the caller falls back
to the reader. Nothing is cached: a lookup is a few dozen small reads. A file that is not a ZIM
archive, or one cut short, raises ``ZimError``; reading it can raise ``OSError``.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from pathlib import Path

MAGIC = 0x044D495A
HEADER = struct.Struct("<IHH16sIIQQQQIIQ")
REDIRECT = 0xFFFF
NO_ENTRY = 0xFFFFFFFF
UNCOMPRESSED = (0, 1)
MAX_REDIRECTS = 8
MAX_NAME_BYTES = 64 * 1024  # a directory entry's path and title together; far above any real one
MIME_LIST_BYTES = 64 * 1024


class ZimError(ValueError):
    """The file is not a ZIM archive this module can read; the message says why."""


@dataclass(frozen=True)
class Located:
    """Where one entry's bytes are: ``size`` bytes at ``offset`` in the file ``archive``, of type ``mime``."""

    archive: str
    offset: int
    size: int
    mime: str


@dataclass(frozen=True)
class _Entry:
    namespace: bytes
    path: bytes
    mime: int        # the MIME type's number, or REDIRECT
    cluster: int     # for a redirect, the index of the entry it leads to
    blob: int


class _Archive:
    """An open archive file with its header read."""

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.size = os.fstat(fd).st_size
        header = self.read(0, HEADER.size)
        (magic, self.major, _minor, _uuid, self.entries, self.clusters, self.path_pointers, _titles,
         self.cluster_pointers, self.mime_list, self.main, _layout, _checksum) = HEADER.unpack(header)
        if magic != MAGIC or self.major not in (5, 6):
            raise ZimError("not a ZIM archive of a version Happy Bot reads")

    def read(self, position: int, length: int) -> bytes:
        data = os.pread(self.fd, length, position)
        if len(data) != length:
            raise ZimError("the archive ends before its own contents do")
        return data

    def number(self, position: int, width: int = 8) -> int:
        return int.from_bytes(self.read(position, width), "little")

    def entry(self, index: int) -> _Entry:
        position = self.number(self.path_pointers + 8 * index)
        length = 512
        while True:
            data = os.pread(self.fd, length, position)
            mime = int.from_bytes(data[0:2], "little")
            start = 12 if mime == REDIRECT else 16
            end = data.find(b"\0", start)
            if end >= 0 or length >= MAX_NAME_BYTES or len(data) < length:
                break
            length *= 4
        if len(data) < start or end < 0:
            raise ZimError("a directory entry could not be read")
        cluster = int.from_bytes(data[8:12], "little")
        blob = 0 if mime == REDIRECT else int.from_bytes(data[12:16], "little")
        return _Entry(data[3:4], data[start:end], mime, cluster, blob)

    def find(self, namespace: bytes, path: bytes) -> _Entry | None:
        """The entry with that namespace and path, redirects followed, or None."""
        wanted = (namespace, path)
        low, high = 0, self.entries
        found = None
        while low < high:
            middle = (low + high) // 2
            entry = self.entry(middle)
            if (entry.namespace, entry.path) < wanted:
                low = middle + 1
            elif (entry.namespace, entry.path) > wanted:
                high = middle
            else:
                found = entry
                break
        return self.resolved(found)

    def resolved(self, entry: _Entry | None) -> _Entry | None:
        for _ in range(MAX_REDIRECTS):
            if entry is None or entry.mime != REDIRECT:
                return entry
            entry = self.entry(entry.cluster) if entry.cluster < self.entries else None
        return None

    def mime_type(self, number: int) -> str:
        names = os.pread(self.fd, MIME_LIST_BYTES, self.mime_list).split(b"\0\0")[0].split(b"\0")
        return names[number].decode("utf-8", "replace") if number < len(names) else "application/octet-stream"

    def blob(self, cluster: int, blob: int) -> tuple[int, int] | None:
        """``(position, size)`` of one blob in the file, or None when its cluster is compressed."""
        if cluster >= self.clusters:
            raise ZimError("an entry names a cluster the archive does not have")
        start = self.number(self.cluster_pointers + 8 * cluster)
        info = self.read(start, 1)[0]
        if info & 0x0F not in UNCOMPRESSED:
            return None
        width = 8 if info & 0x10 else 4
        table = start + 1
        if blob >= self.number(table, width) // width - 1:
            raise ZimError("an entry names a blob its cluster does not have")
        first, last = self.number(table + width * blob, width), self.number(table + width * (blob + 1), width)
        if last < first or table + last > self.size:
            raise ZimError("a blob runs past the end of the archive")
        return table + first, last - first


def _open(archive: str | Path) -> _Archive:
    fd = os.open(archive, os.O_RDONLY | os.O_CLOEXEC)
    try:
        return _Archive(fd)
    except BaseException:
        os.close(fd)
        raise


def locate(archive: str | Path, path: str) -> Located | None:
    """Where the content entry ``path`` is in ``archive``, or None when it is not there under that name or
    its bytes cannot be read in place (see the module docstring)."""
    opened = _open(archive)
    try:
        entry = opened.find(b"C", path.encode("utf-8"))
        if entry is None:
            return None
        place = opened.blob(entry.cluster, entry.blob)
        if place is None:
            return None
        return Located(str(archive), place[0], place[1], opened.mime_type(entry.mime))
    finally:
        os.close(opened.fd)


def main_page(archive: str | Path) -> str:
    """The path of the archive's front page, or "" when it names none (or names one outside its content)."""
    opened = _open(archive)
    try:
        if opened.main == NO_ENTRY or opened.main >= opened.entries:
            return ""
        entry = opened.resolved(opened.entry(opened.main))
        return entry.path.decode("utf-8", "replace") if entry and entry.namespace == b"C" else ""
    finally:
        os.close(opened.fd)
