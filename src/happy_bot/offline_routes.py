"""The daemon's offline library endpoints, kept apart from ``daemon_routes`` and merged into its ``ROUTES``.

- ``GET /library``: whether it is set up, the archives in use, updating, and the download queue's
  progress (``offline_setup.status``); the setup page polls it while a download runs.
- ``POST /library/choices`` (``{"language"}``): archives found on this computer and what can be
  downloaded, each with its description, sizes and whether it is recommended here
  (``offline_setup.choices``); it reads Kiwix's lists, so it takes a few seconds the first time.
- ``POST /library/use``: ``{"choice", "auto_update"}`` uses a found folder or an opened archive;
  ``{"books", "auto_update"}`` downloads those in the background.
- ``POST /library/remove`` (``{"book"}``): stop using one archive; ``POST /library/off``: all of
  them, removing the reader. The files stay.
- ``POST /library/auto-update`` (``{"enabled", "download"}``), ``POST /library/update-now``
  (``{"download"}``: check, or fetch what a check found), ``POST /library/cancel`` (stop the
  downloads, keeping what was downloaded).
- ``POST /library/reload``: the reader reopens its archives; ``happy-bot library update`` calls it
  after replacing one.
- ``GET /library/search?q=``: the web finder's offline pages (``offline_reader``).
- ``GET /library/page?archive=&path=``: ``{"url", "archive", "shelf"}``, where the article view loads
  the page itself (``offline_pages``, a separate loopback server with a secret address). ``archive``
  is a hit's book; without it the first archive in use is meant.
- ``GET /library/article?archive=&path=``: the page as light Markdown, for the text view used where
  Happy Bot cannot show web pages.

Errors are ``{"ok": false, "error", "code"}``: ``not_configured`` when the library is not set up,
``tool_failed`` when the reader did not answer, ``invalid`` for a bad request.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from . import offline_catalog, offline_reader, offline_setup, offline_updates

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]
MAX_QUERY_CHARS = 300


def _first(query: dict[str, list[str]], name: str) -> str:
    return (query.get(name) or [""])[0]


def _reader_error(error: offline_reader.ReaderError) -> Reply:
    code = "not_configured" if "not set up" in str(error) else "tool_failed"
    return (409 if code == "not_configured" else 502), {"ok": False, "error": str(error), "code": code}


def _result(result: dict[str, Any]) -> Reply:
    return (200, result) if result.get("ok") else (400, {**result, "code": "invalid"})


def status(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, **offline_setup.status(server)}


def choices(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return 200, {"ok": True, **offline_setup.choices(server.settings, str(body.get("language") or ""))}


def use(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    books = body.get("books")
    return _result(offline_setup.use(server, str(body.get("choice") or ""), body.get("auto_update") is True,
                                     books if isinstance(books, list) else None))


def remove(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return _result(offline_setup.remove(server, str(body.get("book") or "")))


def auto_update(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return _result(offline_updates.set_auto_update(server, body.get("enabled") is True, body.get("download") is True))


def update_now(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return _result(offline_updates.manual_update(server, body.get("download") is True))


def cancel(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    server.library_download.cancel.set()
    return 200, {"ok": True}


def turn_off(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    return _result(offline_setup.turn_off(server))


def reload(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    name = server.settings["library"]["server"]
    if name:
        server.mcp.restart(name)
    return 200, {"ok": True}


def search(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    text = _first(query, "q").strip()[:MAX_QUERY_CHARS]
    if not text:
        return 200, {"ok": True, "query": "", "hits": []}
    try:
        return 200, {"ok": True, "query": text, "hits": offline_reader.search(server.mcp, server.settings, text)}
    except offline_reader.ReaderError as error:
        return _reader_error(error)


def page(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    path = _first(query, "path").strip()
    if not path:
        return 400, {"ok": False, "error": "path is required", "code": "invalid"}
    try:
        archive = offline_reader.archive_for(server.settings, _first(query, "archive").strip())
    except offline_reader.ReaderError as error:
        return _reader_error(error)
    if not server.settings["library"]["server"]:
        return _reader_error(offline_reader.ReaderError("The offline library is not set up."))
    return 200, {"ok": True, "url": server.library_pages.url(archive.book, path), "archive": archive.book,
                 "shelf": offline_catalog.describe(archive.book)["title"]}


def article(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        return 200, {"ok": True, **offline_reader.article(server.mcp, server.settings, _first(query, "archive").strip(),
                                                          _first(query, "path"))}
    except offline_reader.ReaderError as error:
        return _reader_error(error)


ROUTES: dict[tuple[str, str], Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]] = {
    ("GET", "/library"): status,
    ("POST", "/library/choices"): choices,
    ("POST", "/library/use"): use,
    ("POST", "/library/remove"): remove,
    ("POST", "/library/auto-update"): auto_update,
    ("POST", "/library/update-now"): update_now,
    ("POST", "/library/cancel"): cancel,
    ("POST", "/library/off"): turn_off,
    ("POST", "/library/reload"): reload,
    ("GET", "/library/search"): search,
    ("GET", "/library/page"): page,
    ("GET", "/library/article"): article,
}
