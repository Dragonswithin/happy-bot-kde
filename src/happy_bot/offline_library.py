"""The offline library on this computer: its settings, the archives on disk, and where they are kept.

Happy Bot reads reference sites offline (Wikipedia, Wiktionary, a distribution's wiki, Stack Exchange
sites, programming documentation ...) from Kiwix ZIM archives through a reader tool server
(openzim-mcp, ``offline_reader``). An archive file is ``<book>_<build>.zim``, for example
``wikipedia_en_all_nopic_2026-06.zim`` or ``archlinux_en_all_maxi_2026-10.zim``; a ``.zim`` file named
otherwise is its own book with no build. This module owns the local side:

- the ``library`` settings group (``validate_library``)::

      "library": {
        "server": "",          # the tool server that reads the archives; "" = not set up
        "folders": [],         # absolute folders the reader is given; their archives can be used
        "books": [],           # the books in use, e.g. "wikipedia_en_all_nopic"; the newest build
                               #   of each is read, and these are the ones kept up to date
        "auto_update": false,  # check the books in use for newer editions each month
        "download_monthly": false  # download automatically when a check finds a newer edition
      }

  Settings saved before the library held more than Wikipedia had a ``wikipedia`` group with one
  ``folder`` and one ``book``; ``from_wikipedia`` turns it into this one.
- ``archives(folders)``: the archives in one or several folders, newest build of each book first;
  ``in_use(library)``: the newest build of each book in use, in the settings' order (the first is
  the one a search lists first);
- ``find_folders``: folders on this computer that already hold archives, so setup can offer them
  before suggesting a download of tens of gigabytes: Happy Bot's own folder (download_storage.py
  ``library_folder``, in the user's large-downloads folder), the Kiwix desktop application's
  folders, the user's Downloads and Documents, and the folders given to a ZIM reader the user set
  up for another AI program (``mcp_discovery``) or for Happy Bot;
- ``updated_elsewhere(folder)``: why Happy Bot must not update a folder itself, or "": another
  program's updater keeps it (its lock file ``FOREIGN_LOCK``, as the maintainer's own monthly
  updater uses), or Happy Bot may not write there;
- ``sync_timer``: the monthly user timer (``user_timers``, kind ``library``) that runs
  ``happy-bot library update`` while ``auto_update`` is on, and nothing otherwise. A timer left by
  the Wikipedia-only version (kind ``wikipedia``) is removed.

Nothing here downloads or reads an archive's contents; a folder that cannot be read simply holds no
archives.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from . import user_timers

# A book's name and a build's, as Kiwix writes them; shared with kiwix_catalog's listing pattern.
BOOK = r"[A-Za-z0-9][A-Za-z0-9._-]*"
BUILD = r"\d{4}-\d{2}[a-z]?"
ARCHIVE_NAME = re.compile(r"^(" + BOOK + r"?)_(" + BUILD + r")\.zim$")
OWN_LOCK = ".happy-bot-update.lock"
FOREIGN_LOCK = ".update.lock"
TIMER_KIND = "library"
LEGACY_TIMER_KIND = "wikipedia"
TIMER_CALENDAR = "*-*-05 04:30:00"  # monthly; Kiwix publishes new builds every few months
DEFAULTS: dict[str, Any] = {"server": "", "folders": [], "books": [], "auto_update": False, "download_monthly": False}
MAX_BOOKS = 200


class LibraryError(ValueError):
    """A ``library`` setting is wrong; the message says which and why."""


@dataclass(frozen=True)
class Archive:
    path: str
    book: str    # wikipedia_en_all_nopic
    build: str   # 2026-06, or "" for a file not named as Kiwix names its archives
    size: int    # bytes

    @property
    def folder(self) -> str:
        return str(Path(self.path).parent)

    def describe(self) -> dict[str, Any]:
        return {"path": self.path, "folder": self.folder, "book": self.book, "build": self.build, "size": self.size}


def validate_library(raw: Any) -> dict[str, Any]:
    """The ``library`` settings group with defaults filled in; raises ``LibraryError``."""
    if not isinstance(raw, dict):
        raise LibraryError("'library' must be an object")
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise LibraryError(f"'library': unknown setting(s) {', '.join(sorted(unknown))}")
    merged = {**DEFAULTS, **raw}
    if not isinstance(merged["server"], str):
        raise LibraryError("'library.server' must be text")
    for key in ("folders", "books"):
        if not isinstance(merged[key], list) or not all(isinstance(item, str) for item in merged[key]):
            raise LibraryError(f"'library.{key}' must be a list of text")
        merged[key] = list(dict.fromkeys(merged[key]))
    if not all(folder.startswith("/") for folder in merged["folders"]):
        raise LibraryError("'library.folders' must be absolute paths")
    if len(merged["books"]) > MAX_BOOKS or not all(re.fullmatch(BOOK, book) for book in merged["books"]):
        raise LibraryError("'library.books' must be Kiwix book names such as wikipedia_en_all_nopic")
    for key in ("auto_update", "download_monthly"):
        if not isinstance(merged[key], bool):
            raise LibraryError(f"'library.{key}' must be true or false")
    return merged


def from_wikipedia(raw: Any) -> dict[str, Any]:
    """The ``library`` group for a ``wikipedia`` group saved by the Wikipedia-only version (unvalidated)."""
    if not isinstance(raw, dict):
        raise LibraryError("'wikipedia' must be an object")
    auto_update = raw.get("auto_update", False)
    return {"server": raw.get("server", ""), "folders": [raw["folder"]] if raw.get("folder") else [],
            "books": [raw["book"]] if raw.get("book") else [], "auto_update": auto_update,
            # Before separate check and download controls, enabling the schedule opted into both.
            "download_monthly": raw.get("download_monthly", auto_update)}


def parse_archive(path: Path) -> Archive | None:
    match = ARCHIVE_NAME.match(path.name)
    if match:
        book, build = match.group(1), match.group(2)
    elif path.suffix == ".zim" and re.fullmatch(BOOK, path.stem):
        book, build = path.stem, ""
    else:
        return None
    try:
        size = path.stat().st_size
    except OSError:
        return None
    return Archive(str(path), book, build, size)


def archives(folders: str | Path | Iterable[str | Path]) -> list[Archive]:
    """The archives in ``folders`` (one or several; not their subfolders), newest build of each book first."""
    if isinstance(folders, (str, Path)):
        folders = [folders]
    found = []
    for folder in dict.fromkeys(str(folder) for folder in folders if folder):
        try:
            entries = list(Path(folder).iterdir())
        except OSError:
            continue
        found += [archive for entry in entries if entry.is_file() and (archive := parse_archive(entry))]
    return sorted(found, key=lambda archive: (archive.book, archive.build), reverse=True)


def in_use(library: dict[str, Any]) -> list[Archive]:
    """The newest build of each book in use that is still on disk, in the settings' order."""
    newest: dict[str, Archive] = {}
    for archive in archives(library.get("folders") or []):
        newest.setdefault(archive.book, archive)
    return [newest[book] for book in library.get("books") or [] if book in newest]


def _reader_folders(command: str, args: list[str] | tuple[str, ...]) -> list[str]:
    """Folders given to a ZIM reader server on its command line (openzim-mcp takes them as arguments)."""
    if "zim" not in (command + " " + " ".join(args)).lower():
        return []
    return [arg for arg in args if arg.startswith("/") and os.path.isdir(arg)]


def find_folders(settings: dict[str, Any], home: Path | None = None) -> list[str]:
    """Folders on this computer that hold archives, most likely first, each once."""
    from . import mcp_discovery
    from .agent_loop import user_folders

    base = home or Path.home()
    from .download_storage import library_folder

    folders = [*((settings.get("library") or {}).get("folders") or []), str(library_folder(settings)),
               str(base / ".local/share/kiwix-desktop"), str(base / ".local/share/kiwix"),
               str(base / ".var/app/org.kiwix.desktop/data/kiwix-desktop")]
    for entry in (settings.get("tool_servers") or {}).values():
        folders += _reader_folders(str(entry.get("command", "")), entry.get("args") or [])
    try:
        for candidate in mcp_discovery.discover_servers(home):
            folders += _reader_folders(candidate.command, candidate.args)
    except Exception:  # noqa: BLE001 - another program's unreadable configuration hides only its folders
        pass
    standard = user_folders(settings.get("folders"))
    folders += [standard[name] for name in ("Downloads", "Documents") if name in standard]
    unique = list(dict.fromkeys(os.path.realpath(folder) for folder in folders))
    return [folder for folder in unique if archives(folder)]


def updated_elsewhere(folder: str) -> str:
    """Why Happy Bot should not update archives in ``folder`` itself, or "" when it may."""
    path = Path(folder)
    if (path / FOREIGN_LOCK).exists():
        return "Another program on this computer keeps these archives up to date."
    if path.exists() and not os.access(path, os.W_OK):
        return "Happy Bot may not write to this folder, so it cannot update the archives in it."
    return ""


def free_space(folder: str | Path) -> int:
    """Bytes free where ``folder`` is (or would be created)."""
    path = Path(folder)
    while not path.exists() and path != path.parent:
        path = path.parent
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


def sync_timer(library: dict[str, Any], unit_dir: Path, manage: bool) -> None:
    """Have the monthly update timer exactly when ``auto_update`` is on and books are in use."""
    import sys

    def run(*args: str) -> None:
        ok, message = user_timers.systemctl(*args)
        if not ok:
            raise OSError(message or f"systemctl {args[0]} failed")

    def remove(kind: str) -> bool:
        owned = user_timers.owned_units(unit_dir, kind)
        if not owned:
            return False
        if manage:
            for unit in owned:
                run("disable", "--now", f"{unit}.timer")
        user_timers.remove_units([path for paths in owned.values() for path in paths])
        return True

    removed = remove(LEGACY_TIMER_KIND)
    name = user_timers.unit_name(TIMER_KIND, "update")
    wanted = bool(library.get("auto_update") and library.get("books") and library.get("folders"))
    if not wanted:
        if (remove(TIMER_KIND) or removed) and manage:
            run("daemon-reload")
        return
    launcher = user_timers.launcher()
    command = [launcher, "library", "update"] if os.path.exists(launcher) else [sys.executable, "-m",
                                                                                "happy_bot.cli", "library", "update"]
    user_timers.write_units(unit_dir, name, "Happy Bot: check for newer offline library editions",
                            command, "timer", TIMER_CALENDAR)
    if manage:
        run("daemon-reload")
        run("enable", "--now", f"{name}.timer")
