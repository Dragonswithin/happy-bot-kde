"""The offline library's background downloads: one queue at a time, with progress the page can follow.

``DownloadJob`` (one per daemon, ``server.library_download``) takes a list of
``kiwix_catalog.Download`` and fetches them one after another on a thread of its own, each through
``kiwix_catalog.update`` (resumable, checked against Kiwix's checksum, put in place atomically).
Two callers use it:

- setup's picks (``offline_setup.use``): new archives. After each one is in place ``ready(server,
  download, first)`` puts it in use, so a queue the user stops, or one that fails half-way, keeps
  what finished; ``first`` is true for the first archive of a library that has no reader yet.
- updates (``offline_updates.manual_update``): archives already in use (``existing``). Nothing new
  is put in use; the reader is restarted when a newer file replaced an old one.

``progress`` (``kiwix_catalog.Progress``) is read by the HTTP thread for ``GET /library``: the book
and its title, where it is in the queue, bytes done, and at the end ``done``, ``failed`` (the
message names what was downloaded and what was not, and why) or ``stopped``. ``cancel`` stops the
queue between chunks and keeps the partial file, which the next run resumes; a stopped queue reports
nothing. One sound plays for the queue's outcome, none when the user stopped it. A second ``start``
while one runs raises ``Busy``. The thread never leaves the state "downloading": any failure of one
download is recorded and the queue goes on to the next.
"""

from __future__ import annotations

import threading
from contextvars import copy_context
from typing import TYPE_CHECKING, Callable

from . import kiwix_catalog, offline_catalog, sounds

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Ready = Callable[["AssistantServer", kiwix_catalog.Download, bool], None]


class Busy(RuntimeError):
    """A queue is already running, here or in another program's updater; the message says which."""


class DownloadJob:
    """One background queue of downloads at a time (see the module docstring)."""

    def __init__(self) -> None:
        self.progress = kiwix_catalog.Progress()
        self.cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, server: "AssistantServer", downloads: list[kiwix_catalog.Download], ready: Ready | None = None) -> None:
        from .download_storage import starting_download
        with starting_download(server, "archives", Busy), self._start_lock:
            if self.running:
                raise Busy("A download is already running.")
            self.cancel.clear()
            first = downloads[0]
            self.progress.set(state="downloading", book=first.book, title=offline_catalog.describe(first.book)["title"],
                              index=1, count=len(downloads), done_bytes=0, total_bytes=0, message="Starting…")
            self._thread = threading.Thread(target=copy_context().run, args=(self._run, server, downloads, ready),
                                            daemon=True, name="library-download")
            self._thread.start()

    def _one(self, server: "AssistantServer", download: kiwix_catalog.Download, ready: Ready | None, first: bool) -> None:
        result = kiwix_catalog.update(download.folder, download.directory, download.book, self.progress, self.cancel,
                                      existing_only=download.existing)
        if result.get("action") == "busy":
            raise Busy("An update is already running for this folder. Try again when it finishes.")
        if not download.existing:
            if ready:
                ready(server, download, first)
        elif result["action"] == "downloaded" and server.settings["library"]["server"]:
            server.mcp.restart(server.settings["library"]["server"])

    def _run(self, server: "AssistantServer", downloads: list[kiwix_catalog.Download], ready: Ready | None) -> None:
        finished: list[str] = []
        failed: list[str] = []
        for index, download in enumerate(downloads, 1):
            title = offline_catalog.describe(download.book)["title"]
            self.progress.set(state="downloading", book=download.book, title=title, index=index, count=len(downloads),
                              done_bytes=0, total_bytes=0, message="")
            try:
                self._one(server, download, ready, first=not finished and not server.settings["library"]["server"])
                finished.append(title)
            except Exception as error:  # noqa: BLE001  one failure is reported and the queue goes on; never stuck
                if self.cancel.is_set():  # the user stopped it: nothing to report (it resumes next time)
                    self.progress.set(state="stopped", message=str(error))
                    return
                failed.append(f"{title}: {error}")
        if failed:
            done = f"Ready: {', '.join(finished)}. " if finished else ""
            self.progress.set(state="failed", message=done + "Not downloaded: " + "; ".join(failed))
            sounds.play(server.settings["ui"], "error")
            return
        if all(download.existing for download in downloads):
            message = "Your offline library is up to date."
        elif len(finished) == 1:
            message = f"{finished[0]} is ready."
        else:
            message = f"{len(finished)} archives are ready: {', '.join(finished)}."
        self.progress.set(state="done", message=message)
        if not self.cancel.is_set():
            sounds.play(server.settings["ui"], "background")
