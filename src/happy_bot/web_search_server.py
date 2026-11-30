"""``happy-bot web-search-serve --searxng URL``: a SearXNG instance offered as a web-search tool.

Setup's SearXNG choices (``search_setup``) run this small stdio MCP server instead of a third-party
one, so no Node.js or downloaded server is needed: the copy Happy Bot set up for the user
(``searxng_setup``, at a loopback address) and a SearXNG the user already runs (any http(s) address
they type). Like ``file_index_server`` it is driven by ``mcp_serve.serve_lines``, so the
``web_search`` role, the web finder, the self-check and the model's tool list treat it like any other
tool server.

One tool, ``search(query, limit)``: it asks the instance's JSON API (``/search?format=json``, which
the instance must allow under ``search.formats``) and returns ``{"results": [{"title", "url",
"snippet"}]}``, which ``instant_search.extract_hits`` turns into links. Each search is one request
with a ``SEARCH_TIMEOUT_SECONDS`` limit; an unreachable instance, a refused JSON format or a reply
that is not JSON comes back as a tool error that says what to do, never as a crash.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit

from . import __version__
from .mcp_client import PROTOCOL_VERSION
from .network import urlopen

TOOL_NAME = "search"
DEFAULT_LIMIT = 8
MAX_LIMIT = 20
MAX_QUERY_CHARS = 400
MAX_REPLY_BYTES = 4 * 1024 * 1024
SEARCH_TIMEOUT_SECONDS = 20

TOOL = {
    "name": TOOL_NAME,
    "description": "Search the web through SearXNG. Returns pages with their titles, addresses and a short extract.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to search for"},
            "limit": {"type": "integer", "description": f"Most results to return (default {DEFAULT_LIMIT})"},
        },
        "required": ["query"],
    },
}


class SearchFailed(RuntimeError):
    """The instance could not answer; the message says what to do."""


def search(base_url: str, query: str, limit: int = DEFAULT_LIMIT) -> list[dict[str, str]]:
    query = " ".join(query.split())[:MAX_QUERY_CHARS]
    if not query:
        return []
    limit = max(1, min(MAX_LIMIT, limit))
    address = base_url.rstrip("/") + "/search?" + urlencode({"q": query, "format": "json"})
    try:
        with urlopen(address, timeout=SEARCH_TIMEOUT_SECONDS) as response:
            raw = response.read(MAX_REPLY_BYTES + 1)
    except HTTPError as error:
        error.close()
        if error.code == 403:
            raise SearchFailed("This SearXNG refuses JSON results. Add json to search: formats: in its "
                               "settings.yml, then restart it.") from error
        raise SearchFailed(f"SearXNG answered with an error ({error.code}). Check that it is running.") from error
    except (URLError, OSError) as error:
        raise SearchFailed(f"SearXNG could not be reached at {base_url}. Check that it is running.") from error
    if len(raw) > MAX_REPLY_BYTES:
        raise SearchFailed("SearXNG sent a reply that is too large.")
    try:
        data = json.loads(raw)
    except ValueError as error:
        raise SearchFailed("SearXNG did not send search results. Check its address.") from error
    results = []
    for item in data.get("results") or []:
        url = item.get("url") if isinstance(item, dict) else None
        if isinstance(url, str) and urlsplit(url).scheme in ("http", "https"):
            results.append({"title": str(item.get("title") or url)[:300], "url": url,
                            "snippet": " ".join(str(item.get("content") or "").split())[:500]})
        if len(results) >= limit:
            break
    return results


def handle(message: dict[str, Any], base_url: str) -> dict[str, Any] | None:
    """The reply to one JSON-RPC message, or None for a notification."""
    if "id" not in message:
        return None
    method, ident = message.get("method"), message["id"]

    def reply(result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": ident, "result": result}

    if method == "initialize":
        return reply({"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
                      "serverInfo": {"name": "happy-bot-searxng", "version": __version__}})
    if method == "ping":
        return reply({})
    if method == "tools/list":
        return reply({"tools": [TOOL]})
    if method == "tools/call":
        params = message.get("params") or {}
        arguments = params.get("arguments") or {}
        if params.get("name") != TOOL_NAME:
            return reply({"content": [{"type": "text", "text": f"unknown tool {params.get('name')!r}"}], "isError": True})
        try:
            limit = int(arguments.get("limit") or DEFAULT_LIMIT)
            results = search(base_url, str(arguments.get("query") or ""), limit)
        except (SearchFailed, ValueError) as error:
            return reply({"content": [{"type": "text", "text": str(error)}], "isError": True})
        structured = {"results": results}
        return reply({"content": [{"type": "text", "text": json.dumps(structured)}], "structuredContent": structured})
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"method not found: {method}"}}


def serve(base_url: str) -> int:
    from .mcp_serve import serve_lines

    return serve_lines(lambda message: handle(message, base_url))
