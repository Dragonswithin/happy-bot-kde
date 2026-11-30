"""Reading the offline library for the web finder: finding pages in the archives in use and showing one cleanly.

The reader is the tool server named in the ``library`` settings (openzim-mcp, set up by
``offline_setup``), asked through the daemon's ``McpManager`` like any tool server. The archives in
use are ``shelf(settings)`` (``offline_library.in_use``: the newest build of each book the user
chose); a page is addressed by its archive's book name and its path inside that archive
(``archive_for``; no book means the first in use).

``search(text)`` gives the finder its matches from every archive in use. An archive whose name is what
was typed ("ted", "arch") comes first as a hit for its front page (``zim_entries.main_page``), since
video collections and document libraries are browsed from there and some have no search index. With one archive it asks
that archive; with several it asks the reader to fan out (``cross_file``), which answers per archive,
and anything from an archive that is not in use is dropped. A page whose title is exactly what was
typed comes first (``zim_search`` mode "title", typo-tolerant), then the full-text search's matches
(mode "fulltext", ranked by relevance within an archive), taken in turn from each archive in the
settings' order so that one large archive cannot crowd out the others. On the maintainer's English
Wikipedia the full-text search found "Python (programming language)" for "python", where prefix
suggestions ranked "PYTH" and "PYTHIA" first, so those are not used. Category and list-of pages'
duplicates are left out, as are the pages an offer says to skip (``offline_catalog`` ``skip_titles``:
the ArchWiki's translations). Each hit is ``{"title", "location" (the page's path in the archive),
"snippet", "kind": "article", "source": "library", "archive" (its book), "shelf" (the archive's
title, shown beside the hit)}``. A snippet is made plain (``_plain``): links, emphasis and heading marks
go, and one that is only a manual page's COLOPHON (which every man page ends with: "This page is part of
the git project...") is left empty, since it says nothing about the page.

``article(book, path)`` gives a page as light Markdown for Happy Bot's own view (headings,
paragraphs, lists, bold and italic, links): the page's HTML is fetched raw (``zim_get`` with
``binary``, a tenth of a second) and cleaned here (``ArticleCleaner``), dropping what reads badly as
text: infoboxes and other tables, navigation boxes, reference marks and lists, pictures, edit
links and pronunciation buttons. The classes it knows are MediaWiki's, so Wikipedia, its sister
projects and other wikis come out cleanest; other sites lose their tables and pictures and keep
their text. The reader's own text conversion keeps the infobox as a heap of table cells at the top,
which is why it is not used. A link to another page keeps that page's path as its target (no
address scheme), so the view can open it in place; outside links keep their web address. Paths
arrive percent-encoded from links ("Windsor%2C_Ontario") and are decoded, since the archive names
entries as written. Very long pages are cut at ``MAX_ARTICLE_CHARS`` with a note.

``article`` is the text view, used where Happy Bot cannot show web pages; normally the page itself
is shown as it is (``offline_pages``), with ``entry`` fetching each of its files through the reader
and ``locate`` saying where a file can instead be read straight from the archive (``zim_entries``:
pictures, videos and PDF books, of any size, which the reader caps at ``MAX_ENTRY_BYTES``).

Calls block for about a second (``TIMEOUT`` at most) and raise ``ReaderError`` with a plain message.
"""

from __future__ import annotations

import base64
import json
import re
import time
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote

from .mcp_client import McpError, McpManager
from . import offline_catalog, offline_library, zim_entries

TIMEOUT = 30.0
MAX_ARTICLE_CHARS = 120_000
SKIP_TAGS = {"script", "style", "table", "figure", "audio", "video", "math", "noscript", "link", "meta", "title"}
# An element is dropped when one of its classes is one of these, or starts with one followed by "-"
# ("navbox-inner"); matching parts of names would drop the page itself ("vector-toc-available").
SKIP_CLASSES = ("infobox", "navbox", "sidebar", "metadata", "mw-editsection", "reference", "references", "reflist",
                "mw-references", "noprint", "thumb", "hatnote", "ext-phonos", "shortdescription",
                "navigation-not-searchable", "toc", "gallery", "mw-empty-elt", "mbox", "ambox", "portal",
                "catlinks", "mw-normal-catlinks", "mw-hidden-catlinks")
VOID_TAGS = {"br", "img", "hr", "wbr", "input", "meta", "link", "source", "col", "area", "base", "embed", "track"}
HEADINGS = {"h2": "## ", "h3": "### ", "h4": "#### ", "h5": "#### ", "h6": "#### "}


class ReaderError(RuntimeError):
    """The offline library could not answer; the message says why."""


class ArticleCleaner(HTMLParser):
    """An article's HTML as light Markdown (see the module docstring); feed, then ``markdown()``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip_depth = 0       # >0 while inside something dropped
        self.stack: list[str] = []  # open tags, to know when a dropped element ends
        self.link: list[str] = []   # targets of the open links ("" for a link shown as plain text)
        self.in_body = False

    def _skipped(self, tag: str, attributes: dict[str, str]) -> bool:
        classes = (attributes.get("class") or "").split()
        return (tag in SKIP_TAGS or attributes.get("role") == "note"
                or any(token == name or token.startswith(name + "-") for token in classes for name in SKIP_CLASSES))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key: value or "" for key, value in attrs}
        if tag == "body":
            self.in_body = True
        if tag in VOID_TAGS:
            if tag == "br" and not self.skip_depth:
                self.out.append("\n")
            return
        self.stack.append(tag)
        if self.skip_depth or self._skipped(tag, attributes):
            self.skip_depth += 1
            return
        if tag == "h1":
            self.skip_depth += 1  # the title is shown by the view itself
        elif tag in HEADINGS:
            self.out.append("\n\n" + HEADINGS[tag])
        elif tag in ("p", "div", "section", "blockquote", "dl"):
            self.out.append("\n\n")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag == "dt":
            self.out.append("\n\n**")
        elif tag in ("b", "strong"):
            self.out.append("**")
        elif tag in ("i", "em"):
            self.out.append("*")  # Qt draws _text_ underlined, which reads as a link
        elif tag == "a":
            target = _link_target(attributes.get("href", ""))
            self.link.append(target)
            if target:
                self.out.append("[")

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID_TAGS or tag not in self.stack:
            return
        while self.stack:  # close anything left open inside it, as browsers do
            open_tag = self.stack.pop()
            if self.skip_depth:
                self.skip_depth -= 1
                if open_tag == tag:
                    return
                continue
            self._close(open_tag)
            if open_tag == tag:
                return

    def _close(self, tag: str) -> None:
        if tag in ("b", "strong"):
            self.out.append("**")
        elif tag in ("i", "em"):
            self.out.append("*")
        elif tag == "dt":
            self.out.append("**")
        elif tag == "a" and self.link:
            target = self.link.pop()
            if target:
                self.out.append(f"]({target})")
        elif tag in HEADINGS or tag in ("p", "ul", "ol", "dl"):
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth or not self.in_body:
            return
        text = re.sub(r"\s+", " ", data)
        if self.link and self.link[-1]:
            text = text.replace("[", "(").replace("]", ")")
        self.out.append(text)

    def markdown(self) -> str:
        text = "".join(self.out)
        text = re.sub(r"\[\s*\]\([^)]*\)", "", text)               # links around nothing
        text = re.sub(r"[ \t]+\n", "\n", text)
        text = re.sub(r"(?m)^- *$\n?", "", text)                    # empty list items
        text = re.sub(r"\n{3,}", "\n\n", text)
        text = re.sub(r"(?m)^#{2,4} *\n", "", text)                 # headings left empty
        return text.strip()


def _link_target(href: str) -> str:
    """Another article's path, a web address, or "" for a link shown as plain text (notes, anchors)."""
    if not href or href.startswith("#"):
        return ""
    if href.startswith(("http://", "https://")):
        return href
    if ":" in href.split("/")[0] or href.startswith("/"):
        return ""
    path = href.removeprefix("./").split("#")[0].split("?")[0]
    return path.replace(")", "%29").replace("(", "%28").replace(" ", "_")


def clean_article(html: str) -> tuple[str, bool]:
    """``(markdown, cut)`` for an article's HTML; ``cut`` when it was longer than ``MAX_ARTICLE_CHARS``."""
    cleaner = ArticleCleaner()
    cleaner.feed(html)
    cleaner.close()
    text = cleaner.markdown()
    if len(text) <= MAX_ARTICLE_CHARS:
        return text, False
    cut = text.rfind("\n\n", 0, MAX_ARTICLE_CHARS)
    return text[:cut if cut > 0 else MAX_ARTICLE_CHARS].rstrip(), True




def shelf(settings: dict[str, Any]) -> list[offline_library.Archive]:
    """The archives in use, in the settings' order."""
    return offline_library.in_use(settings.get("library") or {})


def archive_for(settings: dict[str, Any], book: str = "") -> offline_library.Archive:
    """The archive in use for ``book``, or the first in use when none is named."""
    used = shelf(settings)
    if not used:
        raise ReaderError("The offline library is not set up, or its archives are no longer there.")
    if not book:
        return used[0]
    for archive in used:
        if archive.book == book:
            return archive
    raise ReaderError("That archive is not in use any more.")


def _call(manager: McpManager, settings: dict[str, Any], tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    server = (settings.get("library") or {}).get("server")
    if not server:
        raise ReaderError("The offline library is not set up.")
    try:
        result = manager.call_tool(server, tool, arguments, TIMEOUT)
    except McpError as error:
        raise ReaderError(f"The offline library did not answer ({error})") from error
    try:
        data = result.structured if isinstance(result.structured, dict) else json.loads(result.text)
    except ValueError as error:
        raise ReaderError(f"The offline library gave an answer Happy Bot cannot read: {result.text[:200]}") from error
    if result.is_error or data.get("error"):
        raise ReaderError(str(data.get("message") or data.get("error") or result.text[:200]))
    return data


def _plain(snippet: str) -> str:
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", snippet or "")
    text = re.sub(r"(?<!\w)_([^_]+)_(?!\w)", r"\1", text.replace("**", ""))  # Markdown emphasis
    text = re.sub(r"(?:^|(?<=\s))#{1,6}\s+", "", text)  # heading marks ("## Name git-rebase")
    text = " ".join(text.split())
    return "" if text.startswith("COLOPHON ") else text[:200]


SKIPPED_PREFIXES = ("Category:", "Template:", "Portal:", "Wikipedia:", "File:")
FRONT_PAGE = "The front page of this archive."
FRONT_PAGES = 3  # at most this many archives are offered by name for one search
NAME_CHARS = 3   # typed characters before an archive's name is matched
# Full-text matches asked of each archive when several are searched together. More than the finder shows,
# because an archive's best matches can be pages that are then left out: the ArchWiki's first six for
# "pacman" were five translations and one English page.
PER_ARCHIVE = 12


def _listed(archive: offline_library.Archive, shelves: dict[str, tuple[str, re.Pattern[str] | None]], title: str) -> bool:
    skip = shelves[archive.book][1]
    return not title.startswith(SKIPPED_PREFIXES) and not (skip and skip.search(title))


def search(manager: McpManager, settings: dict[str, Any], text: str, limit: int = 8) -> list[dict[str, str]]:
    """Pages for the typed text from every archive in use, best first (see the module docstring)."""
    used = shelf(settings)
    if not used:
        archive_for(settings)  # raises: nothing is in use
    by_path = {archive.path: archive for archive in used}
    shelves = {}
    for archive in used:
        known = offline_catalog.match(archive.book)
        skip = known[0].skip_titles if known else ""
        shelves[archive.book] = (offline_catalog.describe(archive.book)["title"], re.compile(skip) if skip else None)
    together = len(used) > 1
    scope: dict[str, Any] = {"cross_file": True} if together else {"zim_file_path": used[0].path}
    exact = _call(manager, settings, "zim_search", {"query": text, "mode": "title", "limit": max(3, 2 * len(used)), **scope})
    full = _call(manager, settings, "zim_search", {"query": text, "limit": PER_ARCHIVE if together else limit + 4, **scope})
    hits: dict[tuple[str, str], dict[str, str]] = {}

    def add(archive: offline_library.Archive, row: dict[str, Any], snippet: str) -> None:
        title, path = str(row.get("title", "")), str(row.get("path", ""))
        if not path or not _listed(archive, shelves, title):
            return
        known = hits.get((archive.book, path))
        if known:
            known["snippet"] = known["snippet"] or snippet
            return
        hits[(archive.book, path)] = {"title": title, "location": path, "snippet": snippet, "kind": "article",
                                      "source": "library", "archive": archive.book, "shelf": shelves[archive.book][0]}

    wanted = text.strip().lower()
    for archive in _named(used, shelves, wanted):
        add(archive, {"title": shelves[archive.book][0], "path": front_page(archive)}, FRONT_PAGE)
    for row in exact.get("results") or []:
        archive = by_path.get(str(row.get("zim_file", ""))) if together else used[0]
        if archive and str(row.get("title", "")).lower() == wanted:
            add(archive, row, "")
    if together:
        found = {str(row.get("zim_file_path", "")): ((row.get("result") or {}).get("results") or [])
                 for row in full.get("results") or [] if isinstance(row.get("result"), dict)}
        ranked = [found.get(archive.path, []) for archive in used]
    else:
        ranked = [full.get("results") or []]
    for position in range(max((len(rows) for rows in ranked), default=0)):  # each archive's best, then its next
        for archive, rows in zip(used, ranked):
            if position < len(rows):
                add(archive, rows[position], _plain(rows[position].get("snippet", "")))
    return list(hits.values())[:limit]


def front_page(archive: offline_library.Archive) -> str:
    """The path of the archive's front page, or "" when it has none or cannot be read for one."""
    try:
        return zim_entries.main_page(archive.path)
    except (zim_entries.ZimError, OSError):
        return ""


def _named(used: list[offline_library.Archive], shelves: dict[str, tuple[str, re.Pattern[str] | None]],
           wanted: str) -> list[offline_library.Archive]:
    """The archives whose title, or a word of it, starts with what was typed."""
    if len(wanted) < NAME_CHARS:
        return []
    named = [archive for archive in used
             if any(word.startswith(wanted) for word in [shelves[archive.book][0].lower(),
                                                         *shelves[archive.book][0].lower().split()])]
    return named[:FRONT_PAGES]


def locate(settings: dict[str, Any], book: str, path: str) -> zim_entries.Located | None:
    """Where ``path`` can be read straight from the archive file of ``book``, for the page server; None
    when the reader has to fetch it instead (text, which the archive compresses) or the archive cannot be
    read this way."""
    try:
        return zim_entries.locate(archive_for(settings, book).path, path)
    except (ReaderError, zim_entries.ZimError, OSError):
        return None


MAX_ENTRY_BYTES = 25_000_000  # openzim-mcp refuses a larger binary fetch
RATE_LIMIT_RETRIES = 3  # a reader set up before its limit was raised asks a page's files to wait


def entry(manager: McpManager, settings: dict[str, Any], book: str, path: str) -> tuple[bytes, str]:
    """``(bytes, mime type)`` of any entry in the archive of ``book`` (a page, its style sheet, a picture),
    for the page server (``offline_pages``); raises ``ReaderError``."""
    if not path or len(path) > 1000:
        raise ReaderError("That is not in the archive.")
    arguments = {"zim_file_path": archive_for(settings, book).path, "entry_path": path, "binary": True,
                 "max_content_length": MAX_ENTRY_BYTES}
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        try:
            data = _call(manager, settings, "zim_get", arguments)
            break
        except ReaderError as error:
            wait = re.search(r"Rate limit exceeded.*?wait ([\d.]+) seconds", str(error))
            if not wait or attempt == RATE_LIMIT_RETRIES:
                raise
            time.sleep(min(1.0, float(wait.group(1)) + 0.05))
    if data.get("truncated"):
        raise ReaderError("That is too big to show.")
    try:
        return base64.b64decode(str(data.get("data") or "")), str(data.get("mime_type") or "application/octet-stream")
    except ValueError as error:
        raise ReaderError("That could not be read.") from error


def article(manager: McpManager, settings: dict[str, Any], book: str, path: str) -> dict[str, Any]:
    """``{"title", "path", "archive", "shelf", "text" (light Markdown), "cut"}`` for the page at ``path`` in
    the archive of ``book``."""
    path = unquote(path)  # the archive names entries as written ("Windsor,_Ontario"), links encode them
    if not path or len(path) > 500:
        raise ReaderError("That is not an article.")
    archive = archive_for(settings, book)
    data = _call(manager, settings, "zim_get", {"zim_file_path": archive.path, "entry_path": path,
                                                "binary": True, "max_content_length": 8 * 1024 * 1024})
    if not str(data.get("mime_type", "")).startswith("text/html"):
        raise ReaderError("That page is not an article.")
    try:
        html = base64.b64decode(str(data.get("data") or "")).decode("utf-8", "replace")
    except ValueError as error:
        raise ReaderError("The article could not be read.") from error
    text, cut = clean_article(html)
    return {"title": str(data.get("title") or path.replace("_", " ")), "path": str(data.get("path") or path),
            "archive": archive.book, "shelf": offline_catalog.describe(archive.book)["title"], "text": text, "cut": cut}
