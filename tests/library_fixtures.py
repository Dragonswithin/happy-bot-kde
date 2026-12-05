"""Shared fakes for the offline library tests (test_offline_library.py, test_offline_setup.py).

Nothing here touches the network, the user's archives or their systemd. ``LISTINGS`` holds small
copies of Kiwix's listing pages by folder, in the format Kiwix serves; ``listing_text`` answers
``kiwix_catalog._text`` from them, and ``FakeKiwix`` answers ``kiwix_catalog.urlopen`` with a
listing, one archive's bytes (with Range), its checksum and its size. ``make_archive`` writes a small
file with a Kiwix name, ``FakeServer`` stands in for the daemon with real settings validation and a
real download queue, and ``COMPUTER`` is a fixed ``offline_catalog.System`` (an Arch-based computer
with Git and Python) so recommendations do not depend on the machine running the tests. ``make_zim``
writes a real, tiny ZIM archive (header, MIME list, directory entries, pointer lists and clusters, as
``zim_entries`` reads them) for the tests that read one directly.
"""

from __future__ import annotations

import copy
import hashlib
import io
import struct
from pathlib import Path
from unittest import mock

from happy_bot import offline_catalog, offline_downloads, settings as settings_store

LISTINGS = {
    "wikipedia": """<a href="wikipedia_en_all_maxi_2026-02.zim">wikipedia_en_all_maxi_2026-02.zim</a>   2026-02-26 02:08  115G
<a href="wikipedia_en_all_maxi_2026-08.zim">wikipedia_en_all_maxi_2026-08.zim</a>   2026-09-08 18:38  119G
<a href="wikipedia_en_all_mini_2026-09.zim">wikipedia_en_all_mini_2026-09.zim</a>   2026-09-17 04:44   13G
<a href="wikipedia_en_all_nopic_2026-06.zim">wikipedia_en_all_nopic_2026-06.zim</a>  2026-06-26 09:02   49G
<a href="wikipedia_de_all_mini_2026-10.zim">wikipedia_de_all_mini_2026-10.zim</a>   2026-10-01 01:00  4.4G
<a href="wikipedia_en_all_mini_2026-09.zim.sha256">sha</a>  2026-09-17 04:44   97
""",
    "wiktionary": """<a href="wiktionary_en_all_nopic_2026-11.zim">wiktionary_en_all_nopic_2026-11.zim</a>  2026-11-02 01:00   14G
<a href="wiktionary_de_all_nopic_2026-10a.zim">wiktionary_de_all_nopic_2026-10a.zim</a>  2026-10-02 01:00  1.5G
""",
    "other": """<a href="archlinux_en_all_maxi_2026-10.zim">archlinux_en_all_maxi_2026-10.zim</a>  2026-10-21 01:00   37M
<a href="gentoo_en_all_maxi_2026-07.zim">gentoo_en_all_maxi_2026-07.zim</a>  2026-07-21 01:00   92M
""",
    "stack_exchange": """<a href="unix.stackexchange.com_en_all_2026-10.zim">unix.stackexchange.com_en_all_2026-10.zim</a>  2026-10-21 01:00  1.2G
<a href="askubuntu.com_en_all_2026-10.zim">askubuntu.com_en_all_2026-10.zim</a>  2026-10-21 01:00  2.6G
<a href="stackoverflow.com_en_all_2026-07.zim">stackoverflow.com_en_all_2026-07.zim</a>  2026-07-21 01:00  107G
""",
    "devdocs": """<a href="devdocs_en_python_2026-10.zim">devdocs_en_python_2026-10.zim</a>  2026-10-21 01:00  4.6M
<a href="devdocs_en_rust_2026-10.zim">devdocs_en_rust_2026-10.zim</a>  2026-10-21 01:00  5.9M
""",
    "ifixit": """<a href="ifixit_en_all_2025-12.zim">ifixit_en_all_2025-12.zim</a>  2025-12-21 01:00  3.3G
<a href="ifixit_de_all_2026-03.zim">ifixit_de_all_2026-03.zim</a>  2026-03-21 01:00  3.3G
""",
}
COMPUTER = offline_catalog.System("Test Linux", frozenset({"testos", "arch"}), frozenset({"git", "python3"}))
GIB = 1024**3


def listing_text(url: str) -> str:
    """Kiwix's listing page for the folder a listing address names; a folder not in ``LISTINGS`` is empty."""
    return LISTINGS.get(url.rstrip("/").rsplit("/", 1)[-1], "")


def make_archive(folder: Path, name: str, data: bytes = b"zim") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(data)
    return path


def make_zim(path: Path, files: dict[str, tuple[str, bytes]], *, compressed: tuple[str, ...] = (),
             wide: tuple[str, ...] = (), redirects: dict[str, str] | None = None, main: str = "") -> Path:
    """Write a ZIM archive holding ``files`` (``{entry path: (MIME type, bytes)}``) in namespace ``C``.

    Entries named in ``compressed`` go into a cluster marked as zstd (its bytes are not really
    compressed: nothing here unpacks them), those in ``wide`` into a cluster with 8-byte offsets, the
    rest into a plain one. ``redirects`` maps a path to the path it leads to, and ``main`` names the
    front page, recorded as Kiwix does: the header points at the redirect ``W/mainPage``.
    """
    redirects = dict(redirects or {})
    mimes = sorted({mime for mime, _ in files.values()})
    names = sorted([(b"C", name) for name in [*files, *redirects]] + ([(b"W", "mainPage")] if main else []),
                   key=lambda item: (item[0], item[1].encode()))
    index = {item: number for number, item in enumerate(names)}
    groups = {1: [n for n in files if n not in compressed and n not in wide], 5: [n for n in files if n in compressed],
              0x11: [n for n in files if n in wide]}
    clusters, placed = [], {}
    for info, members in groups.items():
        if not members:
            continue
        width = 8 if info & 0x10 else 4
        offsets, position = [], width * (len(members) + 1)
        for blob, name in enumerate(members):
            placed[name] = (len(clusters), blob)
            offsets.append(position)
            position += len(files[name][1])
        table = b"".join(offset.to_bytes(width, "little") for offset in [*offsets, position])
        clusters.append(bytes([info]) + table + b"".join(files[name][1] for name in members))
    entries = []
    for namespace, name in names:
        if namespace == b"W":
            head = struct.pack("<HBcII", 0xFFFF, 0, namespace, 0, index[(b"C", main)])
        elif name in redirects:
            head = struct.pack("<HBcII", 0xFFFF, 0, namespace, 0, index[(b"C", redirects[name])])
        else:
            head = struct.pack("<HBcIII", mimes.index(files[name][0]), 0, namespace, 0, *placed[name])
        entries.append(head + name.encode() + b"\0" + name.encode() + b"\0")
    mime_list = b"".join(mime.encode() + b"\0" for mime in mimes) + b"\0"
    position = 80 + len(mime_list)
    entry_positions = []
    for entry in entries:
        entry_positions.append(position)
        position += len(entry)
    path_pointers = position
    position += 8 * len(entries)
    cluster_positions = []
    for cluster in clusters:
        cluster_positions.append(position)
        position += len(cluster)
    cluster_pointers = position
    header = struct.pack("<IHH16sIIQQQQIIQ", 0x044D495A, 6, 3, bytes(16), len(entries), len(clusters), path_pointers, 0,
                         cluster_pointers, 80, index[(b"W", "mainPage")] if main else 0xFFFFFFFF, 0xFFFFFFFF,
                         cluster_pointers + 8 * len(clusters))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + mime_list + b"".join(entries)
                     + b"".join(value.to_bytes(8, "little") for value in entry_positions) + b"".join(clusters)
                     + b"".join(value.to_bytes(8, "little") for value in cluster_positions) + bytes(16))
    return path


class FakeKiwix:
    """Serves the listings, one archive's bytes (with Range), its checksum and its size."""

    def __init__(self, name: str, data: bytes, digest: str | None = None, fail_after: int | None = None) -> None:
        self.name, self.data, self.fail_after = name, data, fail_after
        self.digest = digest or hashlib.sha256(data).hexdigest()
        self.ranges: list[str] = []

    def __call__(self, request, timeout, public):
        assert public
        url = request.full_url
        if url.endswith("/"):
            return io.BytesIO(listing_text(url).encode())
        if url.endswith(".sha256"):
            return io.BytesIO(f"{self.digest}  {self.name}\n".encode())
        if request.get_method() == "HEAD":
            response = io.BytesIO(b"")
            response.headers = {"Content-Length": str(len(self.data))}
            return response
        start = int(request.headers.get("Range", "bytes=0-")[6:-1] or 0)
        self.ranges.append(request.headers.get("Range", ""))
        body = self.data[start:]
        if self.fail_after is not None:
            body, self.fail_after = body[:self.fail_after], None
        response = io.BytesIO(body)
        response.headers = {"Content-Range": f"bytes {start}-{len(self.data) - 1}/{len(self.data)}"}
        response.status = 206 if start else 200
        return response


class FakeServer:
    def __init__(self) -> None:
        self.settings = settings_store.validate_settings({})
        self.mcp = mock.Mock()
        self.library_download = offline_downloads.DownloadJob()

    def replace_settings(self, new):
        self.settings = settings_store.validate_settings(new)
        return self.settings

    def mutate_settings(self, change):
        updated = copy.deepcopy(self.settings)
        change(updated)
        return self.replace_settings(updated)
