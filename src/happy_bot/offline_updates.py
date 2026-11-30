"""Keeping the offline library current: which archives Happy Bot may update, checking them, and the monthly job.

An archive in use can be brought up to date when it is one Happy Bot lists (``offline_catalog``
knows Kiwix's folder for it) and its folder is Happy Bot's to change (``offline_library.
updated_elsewhere`` is empty): ``updatable``. An archive the user opened from somewhere else, or one
another program's updater keeps, is read as it is and never replaced.

- ``newer(found)`` reads Kiwix's listings once per folder and names the archives with a newer
  edition, with the new file's exact size;
- ``manual_update(server, download)`` is the page's "Check now" (the list of newer editions and
  their total size) and "Download updates" (a queue for ``server.library_download``,
  ``offline_downloads``);
- ``set_auto_update`` switches the monthly check, and the automatic download with it, on or off in
  the ``library`` settings; the daemon then writes or removes the timer
  (``offline_library.sync_timer``), and when that fails the setting is put back;
- ``scheduled_update(settings)`` is what the timer runs (``happy-bot library update``). It needs no
  daemon: it reports newer editions for the command to notify about, or, when the user also enabled
  automatic downloads, fetches them in turn before it returns.

Local only stops every check. Errors are ``{"ok": false, "error"}`` with a plain message.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import kiwix_catalog, offline_catalog, offline_downloads, offline_library

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Found = list[tuple[offline_library.Archive, str]]
MISSING = "The archives are missing. Mount their storage or choose their new location in Offline library setup."


class UpdateError(RuntimeError):
    """Nothing can be updated; the message says why."""


def updatable(settings: dict[str, Any]) -> Found:
    """``(archive, Kiwix folder)`` for each archive in use that Happy Bot may bring up to date."""
    return [(archive, directory) for archive in offline_library.in_use(settings["library"])
            if (directory := offline_catalog.directory_for(archive.book))
            and not offline_library.updated_elsewhere(archive.folder)]


def _kept_elsewhere(used: list[offline_library.Archive]) -> str:
    return next((reason for archive in used if (reason := offline_library.updated_elsewhere(archive.folder))), "")


def required(settings: dict[str, Any]) -> Found:
    """``updatable``, or ``UpdateError`` saying why there is nothing to update."""
    library = settings["library"]
    if not library["books"]:
        raise UpdateError("Choose an archive first.")
    used = offline_library.in_use(library)
    if not used:
        raise UpdateError(MISSING)
    found = updatable(settings)
    if not found:
        raise UpdateError(_kept_elsewhere(used) or "These archives did not come from Kiwix's list, so Happy Bot "
                                                   "cannot update them.")
    return found


def newer(found: Found) -> list[dict[str, Any]]:
    """The archives of ``found`` Kiwix has a newer edition of: ``{"book", "title", "file", "bytes"}`` each."""
    listings = {directory: kiwix_catalog.books(directory, fresh=True) for directory in {directory for _, directory in found}}
    result = []
    for archive, directory in found:
        latest = listings[directory].get(archive.book)
        if latest and latest["name"] > Path(archive.path).name:
            result.append({"book": archive.book, "title": offline_catalog.describe(archive.book)["title"],
                           "file": latest["name"], "bytes": kiwix_catalog.published_size(directory, latest["name"])})
    return result


def manual_update(server: "AssistantServer", download: bool) -> dict[str, Any]:
    """Check every archive Happy Bot may update for a newer edition, or (``download``) fetch those."""
    settings = server.settings
    if settings["agent"]["local_only"]:
        return {"ok": False, "error": "Local only is on. Allow internet access in Privacy to check for updates."}
    try:
        found = required(settings)
        available = newer(found)
        wanted = {item["book"] for item in available}
        if download and available:
            server.library_download.start(server, [kiwix_catalog.Download(archive.book, directory, archive.folder, True)
                                                   for archive, directory in found if archive.book in wanted])
        return {"ok": True, "started": bool(download and available), "available": available,
                "bytes": sum(item["bytes"] for item in available)}
    except (UpdateError, offline_downloads.Busy, kiwix_catalog.CatalogError, OSError) as error:
        return {"ok": False, "error": str(error)}


def set_auto_update(server: "AssistantServer", enabled: bool, download: bool = False) -> dict[str, Any]:
    previous: dict[str, Any] = {}
    changes = {"auto_update": enabled, "download_monthly": enabled and download}

    def change(settings: dict[str, Any]) -> None:
        if enabled:
            required(settings)
        previous.update(settings["library"])
        settings["library"].update(changes)

    try:
        server.mutate_settings(change)
    except (UpdateError, OSError) as error:
        return {"ok": False, "error": str(error)}
    if problem := getattr(server, "library_timer_error", ""):
        def restore(settings: dict[str, Any]) -> None:
            if settings["library"] == {**previous, **changes}:
                settings["library"] = previous.copy()

        server.mutate_settings(restore)
        return {"ok": False, "error": problem}
    return {"ok": True}


def scheduled_update(settings: dict[str, Any]) -> dict[str, Any]:
    """The monthly timer's job. ``action`` is off, local_only, updated_elsewhere, current, available (with
    ``available`` and ``bytes``) or downloaded (with ``files``); ``ok`` is false with ``error`` when a check or
    a download failed."""
    library = settings.get("library") or {}
    if settings.get("agent", {}).get("local_only"):
        return {"ok": True, "action": "local_only"}
    if not (library.get("auto_update") and library.get("folders") and library.get("books")):
        return {"ok": True, "action": "off"}
    used = offline_library.in_use(library)
    if not used:
        return {"ok": False, "error": MISSING}
    found = updatable(settings)
    if not found:
        return {"ok": True, "action": "updated_elsewhere", "reason": _kept_elsewhere(used)}
    if not library["download_monthly"]:
        try:
            available = newer(found)
        except (kiwix_catalog.CatalogError, OSError) as error:
            return {"ok": False, "error": str(error)}
        return {"ok": True, "action": "available" if available else "current", "available": available,
                "bytes": sum(item["bytes"] for item in available)}
    files, problems = [], []
    for archive, directory in found:
        try:
            result = kiwix_catalog.update(archive.folder, directory, archive.book, existing_only=True)
            if result.get("action") == "downloaded":
                files.append(result["file"])
        except (kiwix_catalog.CatalogError, OSError) as error:
            problems.append(f"{offline_catalog.describe(archive.book)['title']}: {error}")
    outcome: dict[str, Any] = {"ok": not problems, "action": "downloaded" if files else "current", "files": files}
    if problems:
        outcome["error"] = "; ".join(problems)
    return outcome
