"""Setting up the offline library from the setup wizard: what to offer, putting archives in use, turning it off.

The wizard's Offline library step asks ``choices`` what is possible and sends the user's picks to ``use``:

- ``folder:<path>``: archives already on this computer (``offline_library.find_folders``, which
  finds, for example, the folder another AI program's ZIM reader was given). Nothing is downloaded,
  and every archive in the folder is put in use. When another program keeps that folder up to date
  (``updated_elsewhere``), Happy Bot never updates it, whatever the user ticks.
- ``archive:<path>``: one ``.zim`` file the user opened; it is read where it is.
- ``books``: archives from ``offline_catalog.OFFERS`` to download, as many as the user ticked. Each
  offer comes with what it is, its editions with their sizes from Kiwix's listings (read together,
  ``_published``), whether it fits, and whether it is recommended for this computer. Recommended
  are the offers ``offline_catalog.recommendation`` gives a reason for (the distribution's own
  wiki, documentation for the tools installed, Wikipedia and a dictionary for everyone), taken in
  the catalog's order while they fit in ``RECOMMEND_SHARE`` of the free space; for Wikipedia that
  means every article without pictures when it fits, else the introductions. They are downloaded
  one after another into Happy Bot's own folder (download_storage.py ``library_folder``) by the
  background queue (``offline_downloads.DownloadJob``); the page follows it through ``status``, and
  each archive is put in use as soon as it is checked, so a stopped queue keeps what finished.

``_apply`` adds the reader tool server and saves the ``library`` settings: the reader is openzim-mcp
in its "advanced" mode with the archives' folders as its arguments and its rate limit raised for
whole pages (``READER_ENV``), run from the ``openzim-mcp`` program when one is installed and
otherwise through ``uvx`` at ``READER_VERSION`` (checked 2026-11-25 on PyPI and started against a
real archive, later with two folders). Its entry is marked read-only and lends the AI only
``AI_TOOLS``, so the AI can look things up without approval. Before the first archive is saved the
reader is started once and asked for a title; if that fails the settings are left as they were.
``auto_update`` turns the monthly timer on (``offline_library.sync_timer``, run by the daemon after
every settings change); checking and the monthly job are ``offline_updates``'.

``remove`` stops using one archive and ``turn_off`` all of them, removing the reader; the files stay
on disk, and the message says where, so the user can delete them. A removed archive's folder is no
longer given to the reader once nothing else in it is in use. ``status`` is what the page shows as
in use. Everything here runs on the request's thread; only the downloads run in the background.
"""

from __future__ import annotations

import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import (download_storage, feature_runtime, kiwix_catalog, offline_catalog, offline_downloads, offline_library,
               offline_updates, tool_storage)
from .mcp_client import McpError, McpServerSpec, McpSession

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

READER_VERSION = "3.5.2"
# openzim-mcp limits how fast it is asked (about 10 reads a second by default) to protect it from runaway
# AI clients; a page asks for its style sheets and pictures all at once (60 or more), so the reader Happy
# Bot starts allows bursts. Its own settings, read from these environment variables.
READER_ENV = {"OPENZIM_MCP_RATE_LIMIT__REQUESTS_PER_SECOND": "200", "OPENZIM_MCP_RATE_LIMIT__BURST_SIZE": "600"}
SERVER_NAME = "library"
AI_TOOLS = ["zim_query", "zim_search", "zim_get"]
FIRST_START_SECONDS = 240.0
RECOMMEND_SHARE = 0.4  # the recommended downloads together take at most this much of the free space
LISTING_THREADS = 6
MAX_PICKS = 60


class SetupError(RuntimeError):
    """The choice could not be used; the message says why."""


def language_code() -> str:
    value = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or "en"
    code = value.split(".")[0].split("@")[0].split("_")[0].lower()
    return code if code.isalpha() and code not in ("c", "posix") else "en"


def _local_only(settings: dict[str, Any]) -> bool:
    return bool(settings.get("agent", {}).get("local_only"))


def reader_entry(folders: list[str], offline: bool = False) -> dict[str, Any]:
    """The tool-server entry that reads the archives in ``folders``."""
    package = f"openzim-mcp=={READER_VERSION}"
    installed = feature_runtime.executable(package, "openzim-mcp")
    if installed:
        command, args = installed, ["--mode", "advanced", *folders]
    elif shutil.which("uvx"):
        command, args = "uvx", ["--from", package, "openzim-mcp", "--mode", "advanced", *folders]
    else:
        if offline:
            raise SetupError("The offline reader still needs to be installed. Allow downloads in Privacy, then retry setup.")
        command = feature_runtime.executable(package, "openzim-mcp", install=True)
        args = ["--mode", "advanced", *folders]
    return {"command": command, "args": args, "env": dict(READER_ENV), "enabled": True, "read_only": True,
            "tools": list(AI_TOOLS)}


def _shown(archive: offline_library.Archive) -> dict[str, Any]:
    return {**archive.describe(), **offline_catalog.describe(archive.book)}


def _newest(folder: str) -> list[offline_library.Archive]:
    newest: dict[str, offline_library.Archive] = {}
    for archive in offline_library.archives(folder):
        newest.setdefault(archive.book, archive)
    return list(newest.values())


def _published(directories: list[str]) -> tuple[dict[str, dict[str, Any]], str]:
    """Kiwix's listings for ``directories``, read together: ``(listings, problem)``. A folder that could not
    be read is left out, and ``problem`` says so."""
    with ThreadPoolExecutor(max_workers=LISTING_THREADS, thread_name_prefix="kiwix-listing") as pool:
        pending = {directory: pool.submit(copy_context().run, kiwix_catalog.books, directory) for directory in directories}
    found, problems = {}, []
    for directory, reading in pending.items():
        try:
            found[directory] = reading.result()
        except kiwix_catalog.CatalogError as error:
            problems.append(str(error))
    if not problems:
        return found, ""
    return found, problems[0] if not found else "Some of Kiwix's lists could not be read, so not every archive is shown."


def _offers(language: str, published: dict[str, dict[str, Any]], used: set[str], on_disk: set[str],
            free: int) -> list[dict[str, Any]]:
    """The catalog's offers Kiwix publishes, with their editions and which are recommended here. ``used`` are
    the books in use and ``on_disk`` those found on this computer; an offer either covers is not recommended
    again, whatever its edition or language."""
    computer = offline_catalog.system()
    budget = max(0, min(free - kiwix_catalog.FREE_SPACE_MARGIN, int(free * RECOMMEND_SHARE)))
    offers = []
    for listed in offline_catalog.OFFERS:
        listing = published.get(listed.directory)
        if listing is None:
            continue
        spoken, found = offline_catalog.editions(listed, language, listing)
        if not found:
            continue
        editions = []
        for flavour, book in found:
            label, detail = offline_catalog.FLAVOURS.get(flavour, ("", ""))
            size = listing[book]["size"]
            editions.append({"book": book, "flavour": flavour, "label": label, "detail": detail, "size": size,
                             "build": listing[book]["build"], "in_use": book in used,
                             "fits": free > size + kiwix_catalog.FREE_SPACE_MARGIN})
        installed, here = (any(known and known[0] is listed for known in map(offline_catalog.match, books))
                           for books in (used, on_disk))
        shown = next((edition for edition in editions if edition["in_use"]), editions[0])  # what is in use, if any
        item = {"id": listed.id, "title": listed.title, "description": listed.description, "group": listed.group,
                "language": spoken, "editions": editions, "edition": shown["book"], "installed": installed,
                "on_disk": here and not installed, "recommended": False, "reason": ""}
        reason = "" if installed or here else offline_catalog.recommendation(listed, computer)
        choice = next((edition for edition in editions if edition["size"] <= budget), None) if reason else None
        if choice:
            item.update(recommended=True, reason=reason, edition=choice["book"])
            budget -= choice["size"]
        offers.append(item)
    return offers


def choices(settings: dict[str, Any], language: str = "") -> dict[str, Any]:
    """What the Offline library step shows (see the module docstring): ``found`` folders, ``offers`` in
    ``groups``, the ``language`` they are in with the ``languages`` there are, and where downloads go."""
    library = settings["library"]
    used = {archive.book for archive in offline_library.in_use(library)}
    found = []
    for folder in offline_library.find_folders(settings):
        books = _newest(folder)
        found.append({"id": f"folder:{folder}", "folder": folder, "archives": [_shown(book) for book in books],
                      "size": sum(book.size for book in books),
                      "in_use": folder in library["folders"] and all(book.book in used for book in books),
                      "updated_elsewhere": offline_library.updated_elsewhere(folder)})
    own = download_storage.library_folder(settings)
    free = offline_library.free_space(own)
    language = language.strip().lower() or language_code()
    offers: list[dict[str, Any]] = []
    languages: list[str] = []
    if _local_only(settings):
        problem = "Local only is on. Use archives on this computer, or turn off Local only to see downloads."
    else:
        published, problem = _published(sorted({listed.directory for listed in offline_catalog.OFFERS}))
        languages = offline_catalog.languages(published.get("wikipedia", {}))
        on_disk = {book["book"] for folder in found for book in folder["archives"]}
        offers = _offers(language, published, used, on_disk, free)
    return {"found": found, "offers": offers,
            "groups": [{"id": ident, "title": title} for ident, title in offline_catalog.GROUPS],
            "language": language, "languages": languages, "folder": str(own), "free": free,
            "margin": kiwix_catalog.FREE_SPACE_MARGIN, "problem": problem}


def _test(entry: dict[str, Any], archive: str, offline: bool = False) -> None:
    """Start the reader once and look up one title, so nothing broken is saved."""
    spec = McpServerSpec(SERVER_NAME, entry["command"], tuple(entry["args"]), (), offline=offline)
    try:
        session = McpSession(spec, startup_timeout=FIRST_START_SECONDS)
    except McpError as error:
        raise SetupError(f"The archive reader would not start: {error}") from error
    try:
        result = session.call_tool("zim_search", {"query": "Earth", "mode": "title", "limit": 1,
                                                  "zim_file_path": archive}, 60)
    except McpError as error:
        raise SetupError(f"The archive reader started but did not answer: {error}") from error
    finally:
        session.close()
    if result.is_error:
        raise SetupError(f"The archive reader could not read the archive: {result.text[:200]}")


def _apply(server: "AssistantServer", folder: str, books: list[str], auto_update: bool, *, test: bool = True) -> dict[str, Any]:
    """Put ``books`` (archives in ``folder``) in use beside what already is: the reader is given the folder,
    and updating follows ``auto_update`` or what is already set."""
    present = {archive.book: archive for archive in _newest(folder)}
    books = [book for book in dict.fromkeys(books) if book in present]
    if not books:
        raise SetupError(f"There is no archive in {folder} any more.")
    offline = _local_only(server.settings)
    folders = list(dict.fromkeys([*server.settings["library"]["folders"], folder]))
    entry = reader_entry(folders, offline)
    if test:
        _test(entry, present[books[0]].path, offline)

    def change(settings: dict[str, Any]) -> None:
        saved = settings["library"]
        name = saved["server"] or SERVER_NAME
        every = list(dict.fromkeys([*saved["folders"], folder]))
        keep = (auto_update or saved["auto_update"]) and not all(map(offline_library.updated_elsewhere, every))
        settings["tool_servers"][name] = {**entry, "args": [*entry["args"][:-len(folders)], *every]}
        settings["library"] = {"server": name, "folders": every, "books": list(dict.fromkeys([*saved["books"], *books])),
                               "auto_update": bool(keep), "download_monthly": bool(keep and saved["download_monthly"])}

    server.mutate_settings(change)
    server.mcp.restart(server.settings["library"]["server"])
    titles = [offline_catalog.describe(book)["title"] for book in books]
    message = f"{titles[0]} is ready." if len(titles) == 1 else f"{len(titles)} archives are ready."
    if server.settings["library"]["auto_update"]:
        message += " " + (getattr(server, "library_timer_error", "") or "Monthly update checks are on.")
    return {"ok": True, "message": message}


def point_reader(settings: dict[str, Any], old: str, new: str) -> None:
    """In ``settings``, read the archives from ``new`` where they were read from ``old``: Happy Bot's own
    folder moved with the large downloads (download_storage.py). The reader's other arguments stay."""
    library = settings["library"]
    if old == new or old not in library.get("folders", []):
        return
    library["folders"] = list(dict.fromkeys(new if folder == old else folder for folder in library["folders"]))
    entry = settings["tool_servers"].get(library.get("server") or "")
    if entry:
        entry["args"] = list(dict.fromkeys(new if arg == old else arg for arg in entry.get("args", [])))


def _downloads(settings: dict[str, Any], books: list[str]) -> list[kiwix_catalog.Download]:
    if not isinstance(books, list) or not books or len(books) > MAX_PICKS:
        raise SetupError("Choose at least one archive to download.")
    folder = str(download_storage.library_folder(settings))
    queue = []
    for book in dict.fromkeys(str(book) for book in books):
        directory = offline_catalog.directory_for(book)
        if not directory:
            raise SetupError("Choose downloads from the list of available archives.")
        queue.append(kiwix_catalog.Download(book, directory, folder))
    return queue


def use(server: "AssistantServer", choice: str, auto_update: bool, books: list[str] | None = None) -> dict[str, Any]:
    """Use one of ``choices``, or download ``books``; a download starts in the background and returns at once."""
    kind, _, value = choice.partition(":")
    try:
        if books is not None:
            queue = _downloads(server.settings, books)
            if _local_only(server.settings):
                raise SetupError("Downloads are turned off by Local only.")
            reader_entry([queue[0].folder])  # say now, not after hours, if it could not be read

            def put_in_use(server: "AssistantServer", download: kiwix_catalog.Download, first: bool) -> None:
                _apply(server, download.folder, [download.book], auto_update, test=first)

            server.library_download.start(server, queue, put_in_use)
            return {"ok": True, "started": True, "message": "Downloading… you can close this; it carries on."}
        if kind == "archive":
            path = Path(value)
            if not path.is_absolute():
                raise SetupError("Choose a ZIM archive file from this computer.")
            path = tool_storage.checked_path(path).resolve(strict=True)
            archive = offline_library.parse_archive(path) if path.is_file() else None
            if archive is None:
                raise SetupError("Choose a .zim archive whose name has only letters, digits, dots, dashes and underscores.")
            return _apply(server, str(path.parent), [archive.book], False)
        if kind == "folder":
            if value not in offline_library.find_folders(server.settings):
                raise SetupError("That folder no longer holds archives.")
            return _apply(server, value, [archive.book for archive in _newest(value)], auto_update)
        raise SetupError("That choice is not offered any more.")
    except (SetupError, offline_downloads.Busy, feature_runtime.SetupError, tool_storage.PrivateStorageError,
            OSError) as error:
        return {"ok": False, "error": str(error)}


def turn_off(server: "AssistantServer") -> dict[str, Any]:
    server.library_download.cancel.set()
    library = server.settings["library"]
    servers = {name: entry for name, entry in server.settings["tool_servers"].items() if name != library["server"]}
    server.replace_settings({**server.settings, "tool_servers": servers, "library": dict(offline_library.DEFAULTS)})
    folders = library["folders"]
    where = f" The archives are still in {', '.join(folders)}; delete them there to free the space." if folders else ""
    return {"ok": True, "message": "The offline library is off." + where}


def remove(server: "AssistantServer", book: str) -> dict[str, Any]:
    """Stop using one archive; the last one turns the library off (see the module docstring)."""
    library = server.settings["library"]
    if book not in library["books"]:
        return {"ok": False, "error": "That archive is not in use."}
    books = [name for name in library["books"] if name != book]
    if not books:
        return turn_off(server)
    gone = next((archive for archive in offline_library.in_use(library) if archive.book == book), None)
    kept = {archive.folder for archive in offline_library.in_use({**library, "books": books})}
    dropped = gone.folder if gone and gone.folder not in kept else ""

    def change(settings: dict[str, Any]) -> None:
        saved = settings["library"]
        saved["books"] = [name for name in saved["books"] if name != book]
        saved["folders"] = [folder for folder in saved["folders"] if folder != dropped]
        entry = settings["tool_servers"].get(saved["server"])
        if entry:
            entry["args"] = [arg for arg in entry.get("args", []) if arg != dropped]

    server.mutate_settings(change)
    if server.settings["library"]["server"]:
        server.mcp.restart(server.settings["library"]["server"])
    where = f" Its file is still in {gone.folder}; delete it there to free the space." if gone else ""
    return {"ok": True, "message": f"{offline_catalog.describe(book)['title']} is no longer used." + where}


def upgraded_settings(settings: dict[str, Any]) -> dict[str, Any] | None:
    """``settings`` with ``READER_ENV`` added to the reader Happy Bot set up, when it lacks any of it; else None.

    Readers set up before the limit was raised (2026-11-25) still had openzim-mcp's own limit, which
    made pages load slowly. Only the reader named in the ``library`` settings and started from
    openzim-mcp is changed; a value the user set is kept. The daemon applies this when it starts.
    """
    name = (settings.get("library") or {}).get("server") or ""
    entry = (settings.get("tool_servers") or {}).get(name)
    if not entry or "openzim-mcp" not in " ".join([entry.get("command", ""), *entry.get("args", [])]):
        return None
    env = {**READER_ENV, **(entry.get("env") or {})}
    if env == (entry.get("env") or {}):
        return None
    return {**settings, "tool_servers": {**settings["tool_servers"], name: {**entry, "env": env}}}


def status(server: "AssistantServer") -> dict[str, Any]:
    """What is in use, for the page: the archives with their titles, updating, and the download's progress.
    ``missing`` names books in use whose file is not there (an unplugged drive)."""
    library = server.settings["library"]
    used = offline_library.in_use(library)
    updatable = {archive.book for archive, _ in offline_updates.updatable(server.settings)}
    on_disk = {archive.book for archive in used}
    connected = server.settings["tool_servers"].get(library["server"], {})
    elsewhere = [reason for archive in used if (reason := offline_library.updated_elsewhere(archive.folder))]
    return {"set_up": bool(connected.get("enabled", False) and used), "folders": library["folders"],
            "books": library["books"],
            "archives": [{**_shown(archive), "updatable": archive.book in updatable} for archive in used],
            "missing": [offline_catalog.describe(book)["title"] for book in library["books"] if book not in on_disk],
            "auto_update": library["auto_update"], "download_monthly": library["download_monthly"],
            "schedule_error": getattr(server, "library_timer_error", ""),
            "updated_elsewhere": elsewhere[0] if elsewhere and not updatable else "",
            "download": server.library_download.progress.snapshot()}
