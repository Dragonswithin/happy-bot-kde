"""A loopback web server for the offline library's own pages, so Happy Bot can show them as their site looks.

Happy Bot shows a page from an archive in a web view (ArticleWebView.qml): the page exactly as Kiwix
packed it, with its pictures, tables, videos and the site's styles. A web view loads pages over HTTP
and cannot send the daemon's bearer token, and the daemon's API refuses browser requests on purpose,
so the pages come from this separate, read-only server instead of the daemon's API:

- it listens on ``127.0.0.1`` on a free port, started on first use (``url``) and kept for the
  daemon's life;
- every address starts with a random token and names the archive by its book
  (``/<token>/<book>/<entry path>``). Only the daemon hands the token out (``GET /library/page``,
  ``offline_routes``), so another local program cannot guess its way in, and a request whose
  ``Host`` is not this address is refused;
- the rest of the path is the archive entry, percent-decoded once (the archive stores names as
  written, so a picture named ``Renaissance_Center%2C…`` is asked for as ``%252C``); pages link to
  their style sheets and pictures with relative paths (``./_mw_/…css``, ``./_assets_/…``), which
  therefore resolve to the same archive on the same server;
- only ``GET`` and ``HEAD``, and each answer is one archive entry, found one of two ways. What the
  archive stores as it is (pictures, fonts, videos, PDF books) is located in the archive file by
  ``locate(book, entry)`` (``offline_reader.locate``, ``zim_entries``) and sent straight from that
  file, in pieces, honouring a ``Range`` request: a video player asks for parts of a file, and such
  files can be far larger than the reader hands over. Everything else (pages, style sheets,
  scripts, which the archive stores compressed) is fetched whole through ``fetch(book, entry)``
  (the reader, ``offline_reader.entry``). A page fetched that way also gets ``FIT_STYLE``, which
  keeps it within the view's width (``fit``);
- every answer carries a ``Content-Security-Policy`` allowing nothing from outside this server, so
  reading a page never contacts the internet (Wikipedia pages otherwise load map tiles and the
  like from Wikimedia's servers).

Requests are served on threads of their own; ``fetch`` may block for a moment. A viewer that goes
away in the middle of a file ends that answer quietly. ``close`` stops the server.
"""

from __future__ import annotations

import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import quote, unquote, urlsplit

from .offline_library import BOOK
from .zim_entries import Located

HOST = "127.0.0.1"
CHUNK = 256 * 1024
# Added to every page: Happy Bot's view is narrower than a browser, and wide tables and fixed-size
# pictures made the whole page scroll sideways. Pictures shrink to fit; wide tables scroll on their own.
FIT_STYLE = (b'<style id="happy-bot-fit">html,body{max-width:100%;overflow-x:hidden}'
             b"img{max-width:100%;height:auto}table{max-width:100%}"
             b".wikitable{display:block;overflow-x:auto}</style>")
# Frames from this server only: some archives show their documents and videos in a frame of their own.
POLICY = ("default-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob:; img-src 'self' data: blob:; "
          "connect-src 'self'; frame-src 'self'; form-action 'none'")
_RANGE = re.compile(r"bytes=(\d*)-(\d*)")


class Unsatisfiable(ValueError):
    """The range asked for starts beyond the end of the file."""


def byte_range(header: str, size: int) -> tuple[int, int] | None:
    """The first and last byte a ``Range`` header asks for of a file of ``size`` bytes, or None for the whole
    file: no header, one this server does not understand (several ranges at once), or an empty file.
    Raises ``Unsatisfiable`` when it starts beyond the end."""
    match = _RANGE.fullmatch(header.strip())
    if not match or size == 0 or match.groups() == ("", ""):
        return None
    first, last = match.groups()
    if not first:  # the last so many bytes
        if int(last) == 0:
            raise Unsatisfiable(header)
        return max(0, size - int(last)), size - 1
    if int(first) >= size:
        raise Unsatisfiable(header)
    if last and int(last) < int(first):
        return None
    return int(first), min(int(last), size - 1) if last else size - 1


class PageServer:
    """Serves archive entries at ``http://127.0.0.1:<port>/<token>/<book>/<entry>`` (see the module docstring)."""

    def __init__(self, fetch: Callable[[str, str], tuple[bytes, str]],
                 locate: Callable[[str, str], Located | None] | None = None) -> None:
        self.fetch = fetch
        self.locate = locate
        self.token = secrets.token_urlsafe(24)
        self._server: ThreadingHTTPServer | None = None
        self._lock = threading.Lock()

    def _start(self) -> ThreadingHTTPServer:
        pages = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - quiet, like the daemon
                return

            def _answer(self, body: bool) -> None:
                server_host = f"{HOST}:{self.server.server_address[1]}"
                prefix = f"/{pages.token}/"
                path = urlsplit(self.path).path
                if self.headers.get("Host") != server_host or not path.startswith(prefix):
                    self.send_error(404)
                    return
                book, _, entry = path[len(prefix):].partition("/")
                if not entry or not re.fullmatch(BOOK, book):
                    self.send_error(404)
                    return
                entry = unquote(entry)
                found = pages.located(book, entry)
                if found is not None:
                    self._send_file(found, body)
                    return
                try:
                    data, mime = pages.fetch(book, entry)
                except Exception:  # noqa: BLE001 - anything that cannot be read is simply not there
                    self.send_error(404)
                    return
                data = pages.fit(data) if mime.startswith("text/html") else data
                self._head(200, mime, len(data))
                if body:
                    self.wfile.write(data)

            def _head(self, status: int, mime: str, length: int, extra: dict[str, str] | None = None) -> None:
                self.send_response(status)
                self.send_header("Content-Type", mime + ("; charset=utf-8" if mime.startswith("text/") and
                                                         "charset" not in mime else ""))
                self.send_header("Content-Length", str(length))
                for name, value in (extra or {}).items():
                    self.send_header(name, value)
                self.send_header("Content-Security-Policy", POLICY)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "private, max-age=3600")
                self.end_headers()

            def _send_file(self, found: Located, body: bool) -> None:
                """One entry straight from the archive file, whole or the range asked for."""
                try:
                    asked = byte_range(self.headers.get("Range", ""), found.size)
                except Unsatisfiable:
                    self._head(416, found.mime, 0, {"Content-Range": f"bytes */{found.size}"})
                    return
                first, last = asked or (0, found.size - 1)
                ranges = {"Accept-Ranges": "bytes"}
                if asked:
                    ranges["Content-Range"] = f"bytes {first}-{last}/{found.size}"
                self._head(206 if asked else 200, found.mime, last - first + 1, ranges)
                if not body:
                    return
                try:
                    with open(found.archive, "rb") as archive:
                        archive.seek(found.offset + first)
                        left = last - first + 1
                        while left > 0 and (chunk := archive.read(min(CHUNK, left))):
                            self.wfile.write(chunk)
                            left -= len(chunk)
                except OSError:  # the viewer went away, or the archive's drive did
                    self.close_connection = True

            def do_GET(self) -> None:  # noqa: N802 - the standard library's name
                self._answer(True)

            def do_HEAD(self) -> None:  # noqa: N802
                self._answer(False)

        server = ThreadingHTTPServer((HOST, 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, name="library-pages", daemon=True).start()
        return server

    def located(self, book: str, entry: str) -> Located | None:
        """Where ``entry`` can be read straight from its archive file, or None to fetch it through the reader:
        there is no ``locate``, it found nothing or failed, or the entry is a page (which needs ``fit``)."""
        if self.locate is None:
            return None
        try:
            found = self.locate(book, entry)
        except Exception:  # noqa: BLE001 - the reader is asked instead
            return None
        return None if found is None or found.mime.startswith("text/html") else found

    @staticmethod
    def fit(page: bytes) -> bytes:
        """``page`` with ``FIT_STYLE`` added at the end of its head (or its start, when it has none)."""
        at = page.find(b"</head>")
        return page[:at] + FIT_STYLE + page[at:] if at >= 0 else FIT_STYLE + page

    def url(self, book: str, entry: str) -> str:
        """The address of ``entry``'s page in the archive of ``book``, starting the server if needed."""
        with self._lock:
            if self._server is None:
                self._server = self._start()
            port = self._server.server_address[1]
        return f"http://{HOST}:{port}/{self.token}/{quote(book, safe='._-')}/{quote(entry, safe='/(),_-.~')}"

    def close(self) -> None:
        with self._lock:
            server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()
