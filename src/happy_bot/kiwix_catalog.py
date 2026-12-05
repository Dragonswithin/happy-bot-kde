"""Kiwix's published archives: reading what can be downloaded, and downloading one safely.

Kiwix publishes offline copies of reference sites as ZIM archives under ``BASE``, one directory per
project (``wikipedia``, ``wiktionary``, ``stack_exchange``, ``devdocs``, ``other`` ...). A directory
is one listing page naming every file with its size. A file is ``<book>_<build>.zim``: the book says
what it is (``wikipedia_en_all_nopic``, ``archlinux_en_all_maxi``, ``unix.stackexchange.com_en_all``)
and the build when it was made (``2026-06``, with a letter when Kiwix rebuilt it, ``2026-11c``).
This module reads those listings and downloads from them. Which books Happy Bot offers, and what it
says about each, belongs to ``offline_catalog``.

``books(directory)`` is the newest build of every book in one directory, kept for ``LISTING_TTL``
seconds because setup's list reads a dozen directories and is reopened often. ``update`` brings one
book in one folder to the newest build: used by setup's downloads (``offline_downloads.DownloadJob``, in
a background thread, reporting through a ``Progress``) and by the monthly timer (``happy-bot library
update``, ``offline_library.sync_timer``). It always reads the listing afresh.

How ``update`` keeps the archive safe (adapted from the maintainer's own updater):

- one run at a time per folder: an ``fcntl`` lock on ``offline_library.OWN_LOCK``; a second run
  returns ``{"action": "busy"}``;
- the download goes to ``NAME.zim.partial`` and resumes from its size with an HTTP Range request
  after an interruption (up to ``ATTEMPTS`` tries); the Kiwix address redirects to a nearby mirror;
- free space for the rest of the file plus ``FREE_SPACE_MARGIN`` is checked first;
- the finished file is checked against the SHA-256 Kiwix publishes beside it (always fetched from
  Kiwix itself); a mismatch deletes the partial file so the next run starts clean;
- only then is it renamed into place (atomic within the folder, so a reader never sees half an
  archive) and the older builds of the same book are deleted.

``Progress`` is shared with the HTTP thread that reports it (``GET /library``); ``cancel`` (a
``threading.Event``) stops a download between chunks and keeps the partial file for later. Network
calls time out after ``SOCKET_TIMEOUT`` seconds. Errors raise ``CatalogError`` with a plain message.
"""

from __future__ import annotations

import fcntl
import hashlib
import http.client
import re
import shutil
import threading
import time
import urllib.request

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context

from .network import urlopen
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .offline_library import BOOK, BUILD, OWN_LOCK, archives

BASE = "https://download.kiwix.org/zim"
USER_AGENT = "happy-bot-library/1"
CHUNK = 8 * 1024 * 1024
FREE_SPACE_MARGIN = 5 * 1024**3
SOCKET_TIMEOUT = 120
ATTEMPTS = 3
# The Kiwix redirector participates alongside direct mirrors so its regional choice can win.
MIRROR_BASES = ("https://ftpmirror.your.org/pub/kiwix/zim", "https://ftp.fau.de/kiwix/zim",
                "https://mirror.accum.se/mirror/kiwix.org/zim")
PROBE_BYTES = 1024 * 1024
PROBE_TIMEOUT = 5
MIN_MIRROR_CHECK = 32 * 1024**2
LISTING_TTL = 900.0
# One file on a listing page: its name, book, build and the size shown at the end of its line.
_LISTING = re.compile(r'href="((' + BOOK + r"?)_(" + BUILD + r')\.zim)"[^\n]*?\s(\d+(?:\.\d+)?[KMGT]?)\s*$', re.M)
_DIRECTORY = re.compile(r"[a-z0-9][a-z0-9_-]*")
_UNITS = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}
_listings: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
_listings_lock = threading.Lock()


class CatalogError(RuntimeError):
    """The catalog could not be read or a download failed; the message says why."""


@dataclass
class Progress:
    """A download's state for the settings page: ``state`` is idle, downloading, verifying, done, failed or
    stopped (the user stopped it; the page says nothing, and the partial file resumes next time).
    ``title`` names what is downloading, and ``index`` of ``count`` where it is in a queue of several."""

    state: str = "idle"
    book: str = ""
    title: str = ""
    index: int = 0
    count: int = 0
    done_bytes: int = 0
    total_bytes: int = 0
    message: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def set(self, **changes: Any) -> None:
        with self.lock:
            for key, value in changes.items():
                setattr(self, key, value)

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {"state": self.state, "book": self.book, "title": self.title, "index": self.index,
                    "count": self.count, "done_bytes": self.done_bytes, "total_bytes": self.total_bytes,
                    "message": self.message}


@dataclass(frozen=True)
class Download:
    """One book to bring to its newest build with ``update``, for a queue of several
    (``offline_downloads``). ``existing`` marks an update of an archive already in ``folder``."""

    book: str
    directory: str
    folder: str
    existing: bool = False


def _open(url: str, headers: dict[str, str] | None = None, method: str = "GET", *,
          timeout: float = SOCKET_TIMEOUT) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})}, method=method)
    return urlopen(request, timeout=timeout, public=True)


def _text(url: str) -> str:
    try:
        with _open(url) as response:
            return response.read().decode("utf-8", "replace")
    except OSError as error:
        raise CatalogError(f"Kiwix's list could not be read ({error})") from error


def _address(directory: str, name: str = "") -> str:
    if not _DIRECTORY.fullmatch(directory):
        raise CatalogError(f"{directory!r} is not one of Kiwix's folders")
    return f"{BASE}/{directory}/{name}"


def parse_listing(listing: str) -> dict[str, dict[str, Any]]:
    """The newest build of every book on one of Kiwix's listing pages: ``{book: {"name", "book", "build",
    "size"}}``, where ``size`` is in bytes as the page rounds it (the exact size is ``published_size``)."""
    newest: dict[str, dict[str, Any]] = {}
    for name, book, build, size in _LISTING.findall(listing):
        number, unit = re.fullmatch(r"([\d.]+)([KMGT]?)", size).groups()  # type: ignore[union-attr]
        if book not in newest or build > newest[book]["build"]:
            newest[book] = {"name": name, "book": book, "build": build, "size": int(float(number) * _UNITS[unit])}
    return newest


def books(directory: str, *, fresh: bool = False) -> dict[str, dict[str, Any]]:
    """The newest build of every book Kiwix publishes in ``directory`` (see ``parse_listing``); read again
    when ``fresh`` or when the copy kept is older than ``LISTING_TTL``."""
    now = time.monotonic()
    with _listings_lock:
        kept = _listings.get(directory)
    if kept and not fresh and now - kept[0] < LISTING_TTL:
        return kept[1]
    found = parse_listing(_text(_address(directory)))
    with _listings_lock:
        _listings[directory] = (now, found)
    return found


def forget_listings() -> None:
    """Drop the kept listings, so the next ``books`` reads Kiwix again."""
    with _listings_lock:
        _listings.clear()


def latest_build(directory: str, book: str) -> str:
    """The file name of the newest published build of ``book``, read from Kiwix now."""
    entry = books(directory, fresh=True).get(book)
    if entry is None:
        raise CatalogError(f"Kiwix no longer publishes {book}")
    return entry["name"]


def published_sha256(directory: str, name: str) -> str:
    text = _text(_address(directory, name + ".sha256")).split()
    digest = text[0].lower() if text else ""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise CatalogError(f"Kiwix's checksum for {name} could not be read")
    return digest


def published_size(directory: str, name: str) -> int:
    try:
        with _open(_address(directory, name), method="HEAD") as response:
            length = response.headers.get("Content-Length", "")
    except OSError as error:
        raise CatalogError(f"Kiwix did not answer ({error})") from error
    if not length.isdigit():
        raise CatalogError(f"Kiwix did not say how big {name} is")
    return int(length)


def _choose_mirror(directory: str, name: str, offset: int, total: int, cancel: threading.Event) -> str:
    """Race equal byte ranges of the requested edition. Slow probes never hold up the transfer."""
    official = _address(directory, name)
    end = offset + PROBE_BYTES - 1
    deadline = time.monotonic() + PROBE_TIMEOUT
    finished = threading.Event()

    def sample(url: str) -> str | None:
        with _open(url, {"Range": f"bytes={offset}-{end}"}, timeout=PROBE_TIMEOUT) as response:
            if response.status != 206 or response.headers.get("Content-Range") != f"bytes {offset}-{end}/{total}":
                return None
            remaining = PROBE_BYTES
            while remaining and not (finished.is_set() or cancel.is_set() or time.monotonic() >= deadline):
                chunk = response.read1(min(64 * 1024, remaining))
                if not chunk:
                    return None
                remaining -= len(chunk)
            return response.geturl() if remaining == 0 else None

    urls = [official, *(f"{base}/{directory}/{name}" for base in MIRROR_BASES)]
    pool = ThreadPoolExecutor(max_workers=len(urls), thread_name_prefix="library-mirror")
    try:
        # Each worker must inherit the caller's Local only policy.
        probes = [pool.submit(copy_context().run, sample, url) for url in urls]
        for ready in as_completed(probes, timeout=PROBE_TIMEOUT):
            _check_cancelled(cancel)
            try:
                winner = ready.result()
            except (OSError, http.client.HTTPException):
                continue
            if winner:
                return winner
    except TimeoutError:
        pass
    finally:
        finished.set()
        pool.shutdown(wait=False, cancel_futures=True)
    return official


def _download(url: str, partial: Path, total: int, progress: Progress, cancel: threading.Event) -> None:
    offset = partial.stat().st_size if partial.exists() else 0
    if offset == total and total > 0:
        return  # A stopped verification can reuse the completed download.
    with _open(url, {"Range": f"bytes={offset}-"} if offset else None) as response:
        if offset and (response.status != 206 or response.headers.get("Content-Range") !=
                       f"bytes {offset}-{total - 1}/{total}"):
            raise CatalogError("The mirror could not resume from the saved position.")
        with partial.open("ab" if offset else "wb") as out:
            while chunk := response.read(CHUNK):
                if cancel.is_set():
                    raise CatalogError("The download was stopped; it continues from here next time.")
                if offset + len(chunk) > total:
                    raise CatalogError("The download exceeded the size published by Kiwix. Check again later.")
                out.write(chunk)
                offset += len(chunk)
                progress.set(done_bytes=offset)
    if offset != total:
        raise CatalogError(f"the download ended early ({offset} of {total} bytes)")


def _check_cancelled(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise CatalogError("The update was stopped. Retry to continue from the saved download.")


def _sha256(path: Path, cancel: threading.Event) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            _check_cancelled(cancel)
            digest.update(chunk)
    return digest.hexdigest()


def update(folder: str | Path, directory: str, book: str, progress: Progress | None = None,
           cancel: threading.Event | None = None, *, existing_only: bool = False) -> dict[str, Any]:
    """Bring ``book`` (published in Kiwix's ``directory``) in ``folder`` to the newest build (see the module
    docstring). ``existing_only`` refuses when the folder holds no build of it, so a missing drive is not
    mistaken for a first download."""
    progress = progress or Progress()
    cancel = cancel or threading.Event()
    target_folder = Path(folder)
    if not existing_only:
        target_folder.mkdir(parents=True, exist_ok=True)
    with (target_folder / OWN_LOCK).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"action": "busy"}
        local = [archive for archive in archives(target_folder) if archive.book == book]
        if existing_only and not local:
            raise CatalogError("The archive is missing. Mount its storage or choose its new location in Offline "
                               "library setup.")
        latest = latest_build(directory, book)
        # A temporarily stale mirror must never replace a newer verified local edition.
        if local and Path(local[0].path).name >= latest:
            return {"action": "current", "file": Path(local[0].path).name}
        target = target_folder / latest
        partial = target.with_name(target.name + ".partial")
        total = published_size(directory, latest)
        have = partial.stat().st_size if partial.exists() else 0
        if have > total:
            partial.unlink()
            have = 0
        free = shutil.disk_usage(target_folder).free
        if free < total - have + FREE_SPACE_MARGIN:
            raise CatalogError(f"Not enough free space: it needs {(total - have + FREE_SPACE_MARGIN) / 1024**3:.0f} GB "
                               f"and {free / 1024**3:.0f} GB are free.")
        progress.set(state="downloading", book=book, done_bytes=have, total_bytes=total, message="")
        official = _address(directory, latest)
        source = official
        if total - have >= MIN_MIRROR_CHECK:
            _check_cancelled(cancel)
            progress.set(state="checking_mirrors")
            source = _choose_mirror(directory, latest, have, total, cancel)
            progress.set(state="downloading")
        problems = []
        for attempt in range(ATTEMPTS):
            try:
                _check_cancelled(cancel)
                _download(source, partial, total, progress, cancel)
                break
            except (OSError, http.client.HTTPException, CatalogError) as error:
                if cancel.is_set():
                    raise CatalogError(str(error)) from error
                source = official
                problems.append(str(error))
                time.sleep(min(30, 5 * (attempt + 1)))
        else:
            raise CatalogError("The download kept failing: " + "; ".join(problems[-2:]))
        progress.set(state="verifying")
        expected = published_sha256(directory, latest)
        digest = _sha256(partial, cancel)
        _check_cancelled(cancel)
        if digest != expected:
            partial.unlink()
            raise CatalogError(f"{latest} did not match Kiwix's checksum, so it was deleted; it will be downloaded again.")
        partial.rename(target)
        removed = []
        for old in local:
            Path(old.path).unlink(missing_ok=True)
            removed.append(Path(old.path).name)
        return {"action": "downloaded", "file": latest, "removed": removed}
