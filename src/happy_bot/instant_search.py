"""The search bar's no-model path: query the user's file-search or web-search tool, return hits.

While the user types, the applet asks the daemon for matches and shows them
without involving a model. This module runs the tool assigned to the
``file_search`` role (``search_files``), or in the popup's web finder the
one assigned to ``web_search`` (``search_web``, whose hits are web pages
marked ``"source": "web"``), and converts whatever it returns into a uniform
list of hits the applet can display and open.

Search tools do not share an output format, so ``extract_hits`` is
deliberately tolerant: it takes the tool's structured content if present,
else parses its text as JSON, and walks the result for objects that carry a
location under a commonly used key (``path``, ``url``, ...). Text that is
not JSON may still be records of ``Key: value`` lines separated by blank
lines (SearXNG's MCP server answers "Title: …", "Description: …", "URL: …"),
which are read the same way (``_records``). If nothing parses, absolute
paths and URLs are pulled from the raw text. A tool whose
output yields no locations simply produces no hits.

A hit is ``{"title", "location", "snippet", "kind"}`` where ``kind`` is
``file``, ``folder`` or ``link``. ``location`` is an absolute path or an
http(s) URL. Paths are not checked for existence beyond telling folders from
files, because the index may know files on unmounted media.

Snippets go through ``readable_snippet``: an index that read a document's
bytes rather than its text (a PDF with an unusual font encoding, say) hands
back control characters, which would show as rows of boxes, so a snippet
that is more than ``UNREADABLE_SHARE`` such characters is dropped and the
hit shows without one.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any
from urllib.parse import unquote, urlparse

from .mcp_client import McpError, McpManager, ToolResult
from .tool_roles import call_role
from .web_preferences import site_field

SEARCH_TIMEOUT_SECONDS = 8.0
MAX_HITS = 20
SNIPPET_CHARS = 200
UNREADABLE_SHARE = 0.05  # a snippet with more than this share of control or replacement characters is dropped
LOCATION_KEYS = ("path", "file_path", "filepath", "file", "filename", "uri", "url", "link", "href", "location")
TITLE_KEYS = ("title", "name", "caption", "label")
SNIPPET_KEYS = ("excerpt", "snippet", "summary", "description", "content", "text", "preview")
_TEXT_LOCATION = re.compile(r"""(https?://[^\s"'<>)\]]+|(?<![\w.])/(?:[^\s"'<>:|]+/)*[^\s"'<>:|/]+)""")


def _normalise_location(value: Any) -> tuple[str, str] | None:
    """Return ``(location, kind)`` for an absolute path or web URL, else None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.startswith(("http://", "https://")):
        return text, "link"
    if text.startswith("file://"):
        text = unquote(urlparse(text).path)
    if not text.startswith("/") or "\n" in text:
        return None
    from .tool_storage import PrivateStorageError, checked_path
    try:
        checked_path(text)
    except (PrivateStorageError, OSError, RuntimeError):
        return None
    return text, "folder" if os.path.isdir(text) else "file"


def _first_text(item: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _unreadable(character: str) -> bool:
    code = ord(character)
    return code < 0x20 or 0x7F <= code < 0xA0 or code == 0xFFFD or 0xE000 <= code < 0xF900


def readable_snippet(text: str) -> str:
    """``text`` on one line and cut to ``SNIPPET_CHARS``, or "" when it is not readable text."""
    if not text:
        return ""
    bad = sum(1 for character in text if _unreadable(character) and character not in "\t\n\r")
    if bad > len(text) * UNREADABLE_SHARE:
        return ""
    snippet = " ".join("".join(" " if _unreadable(character) else character for character in text).split())
    if len(snippet) > SNIPPET_CHARS:
        snippet = snippet[: SNIPPET_CHARS - 1].rstrip() + "…"
    return snippet


def _hit_from_object(item: dict[str, Any]) -> dict[str, str] | None:
    for key in LOCATION_KEYS:
        located = _normalise_location(item.get(key))
        if located is None:
            continue
        location, kind = located
        title = _first_text(item, TITLE_KEYS)
        if not title:
            title = location if kind == "link" else (os.path.basename(location.rstrip("/")) or location)
        return {"title": title, "location": location, "snippet": readable_snippet(_first_text(item, SNIPPET_KEYS)),
                "kind": kind}
    return None


def _walk(value: Any, found: list[dict[str, str]]) -> None:
    if isinstance(value, dict):
        hit = _hit_from_object(value)
        if hit is not None:
            found.append(hit)
            return
        for child in value.values():
            _walk(child, found)
    elif isinstance(value, list):
        for child in value:
            _walk(child, found)


_FIELD = re.compile(r"^([A-Za-z][A-Za-z _-]{0,30}):\s*(.*)$")


def _records(text: str) -> list[dict[str, str]]:
    """Blank-line-separated blocks of ``Key: value`` lines as dicts (keys lower case, spaces as ``_``)."""
    records = []
    for block in re.split(r"\n\s*\n", text):
        record: dict[str, str] = {}
        for line in block.splitlines():
            field = _FIELD.match(line.strip())
            if field:
                record.setdefault(field.group(1).strip().lower().replace(" ", "_").replace("-", "_"), field.group(2).strip())
        if record:
            records.append(record)
    return records


def extract_hits(result: ToolResult, limit: int = MAX_HITS) -> list[dict[str, str]]:
    """Convert a search tool's result into at most ``limit`` unique hits, in order."""
    found: list[dict[str, str]] = []
    data = result.structured
    if data is None and result.text.strip():
        try:
            data = json.loads(result.text)
        except ValueError:
            data = None
    if data is not None:
        _walk(data, found)
    if not found and data is None:
        _walk(_records(result.text), found)
    if not found:
        for match in _TEXT_LOCATION.findall(result.text):
            located = _normalise_location(match.rstrip(".,;"))
            if located is not None:
                location, kind = located
                title = location if kind == "link" else os.path.basename(location.rstrip("/"))
                found.append({"title": title, "location": location, "snippet": "", "kind": kind})
    unique: list[dict[str, str]] = []
    seen: set[str] = set()
    for hit in found:
        if hit["location"] not in seen:
            seen.add(hit["location"])
            unique.append(hit)
        if len(unique) >= limit:
            break
    return unique


def search_web(
    manager: McpManager,
    settings: dict[str, Any],
    query: str,
    limit: int = MAX_HITS,
    timeout: float = SEARCH_TIMEOUT_SECONDS,
) -> list[dict[str, str]]:
    """Run the ``web_search`` role; web pages only. Raises ``RoleNotConfigured`` or ``McpError``."""
    result = call_role(manager, settings, "web_search", query, timeout)
    if result.is_error:
        raise McpError(f"the web search tool reported an error: {result.text[:300]}")
    return [{**hit, "source": "web", **site_field(hit["location"])} for hit in extract_hits(result, limit) if hit["kind"] == "link"]


def search_files(
    manager: McpManager,
    settings: dict[str, Any],
    query: str,
    limit: int = MAX_HITS,
    timeout: float = SEARCH_TIMEOUT_SECONDS,
) -> list[dict[str, str]]:
    """Run the ``file_search`` role. Raises ``RoleNotConfigured`` or ``McpError``."""
    result = call_role(manager, settings, "file_search", query, timeout)
    if result.is_error:
        raise McpError(f"the file search tool reported an error: {result.text[:300]}")
    return extract_hits(result, limit)
