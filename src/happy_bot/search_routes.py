"""The daemon's search endpoints (files, documents, the web) and search setup, kept apart from
``daemon_routes`` and merged into its ``ROUTES`` by ``daemon_http``.

- ``GET /search?q=...[&limit=N]``: instant file search through the ``file_search`` role
  (``instant_search.search_files``); 409 ``not_configured`` until a tool fills that role.
- ``GET /search/documents?q=...``: the documents whose contents match, for Find a file beside its filename
  matches (``semantic_search.matches``: the user's document index, or a connected LocalContext). Never an
  error: with no index, or when the search fails, there are no hits and ``problem`` says why.
- ``GET /search/web?q=...``: the web finder's pages through the ``web_search`` role; refused while Local
  only is on.
- ``GET /web/start``: pinned and frequently visited sites and recent web searches (``web_preferences``,
  ``server.search_history``). ``POST /web/site`` saves a pin, unpin, hide or unhide action;
  ``POST /web/search/remember`` keeps a query the user chose.
- ``GET``/``POST /search/meaning/setup``: the document index's state, and pausing, clearing, restarting or
  starting it (``server.meaning_index``). ``POST /search/meaning`` ``{"query"}``: documents described in
  words, falling back to keyword file matches with the reason.
- ``POST /search/choices`` ``{"role"}``: what could do file search or web search here, best first, for the
  settings page's "Set up" (``search_choices``).
- ``POST /search/use``: use one of those choices: add its server, assign the job, run a test search, and
  undo it all if the test fails (``search_setup``). Can take a minute when a server is downloaded first.

Query text is cut to ``MAX_QUERY_CHARS``. Errors are ``{"ok": false, "error", "code"}``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from . import instant_search, search_choices, search_setup, settings as settings_store, web_preferences
from .mcp_client import McpError
from .tool_roles import RoleNotConfigured

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]
Route = Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]

MAX_QUERY_CHARS = 500


def _error(status: int, message: str, code: str) -> Reply:
    return status, {"ok": False, "error": message, "code": code}


def _first(query: dict[str, list[str]], name: str, default: str = "") -> str:
    return (query.get(name) or [default])[0]


def search(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    text = _first(query, "q").strip()[:MAX_QUERY_CHARS]
    if not text:
        return 200, {"ok": True, "query": "", "hits": []}
    try:
        limit = max(1, min(instant_search.MAX_HITS, int(_first(query, "limit", "8"))))
    except ValueError:
        return _error(400, "limit must be a number", "invalid")
    try:
        hits = instant_search.search_files(server.mcp, server.settings, text, limit)
    except RoleNotConfigured:
        return _error(409, "File search is not set up yet.", "not_configured")
    except McpError as exc:
        return _error(502, str(exc), "tool_failed")
    return 200, {"ok": True, "query": text, "hits": hits}


def search_documents(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    """Documents whose contents match ``q``, for Find a file beside its filename matches (semantic_search.py
    ``matches``: the user's document index, or a connected LocalContext). Never an error: with no index,
    or when the search fails, there are no hits and ``problem`` says why, so the filename matches stand."""
    import subprocess
    from . import semantic_search
    text = _first(query, "q").strip()[:MAX_QUERY_CHARS]
    try:
        limit = max(1, min(instant_search.MAX_HITS, int(_first(query, "limit", "8"))))
    except ValueError:
        return _error(400, "limit must be a number", "invalid")
    cfg = server.settings.get("semantic_search") or {}
    if len(text) < 3 or not (cfg.get("folders") or semantic_search.local_context(server.settings)):
        return 200, {"ok": True, "query": text, "hits": [], "available": False}
    try:
        hits, _ = semantic_search.matches(server, text, limit)
    except (McpError, ValueError, OSError, subprocess.TimeoutExpired) as error:
        return 200, {"ok": True, "query": text, "hits": [], "available": True, "problem": str(error)}
    return 200, {"ok": True, "query": text, "hits": hits, "available": True}


def search_web(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    if server.settings.get("agent", {}).get("local_only"):
        return _error(403, "Web search is turned off by Local only.", "local_only")
    text = _first(query, "q").strip()[:MAX_QUERY_CHARS]
    if not text:
        return 200, {"ok": True, "query": "", "hits": []}
    try:
        hits = instant_search.search_web(server.mcp, server.settings, text, 8)
    except RoleNotConfigured:
        return _error(409, "Web search is not set up yet.", "not_configured")
    except McpError as exc:
        return _error(502, str(exc), "tool_failed")
    return 200, {"ok": True, "query": text, "hits": hits}


def web_start(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    index = server.search_history.index
    ranked = index.frequent_sites() if server.settings["ui"]["search_history"] else []
    # A first load may take a moment to read browser databases. Respect a change
    # to privacy settings or a clear that happened while those reads were running.
    ui = server.settings["ui"]
    current = server.search_history.index
    if index is not current or not ui["search_history"]:
        ranked = []
    sites = web_preferences.site_rows(ranked, ui)
    favicons = current.favicons(sites)
    for site in sites:
        if site["host"] in favicons:
            site["favicon"] = favicons[site["host"]]
    return 200, {"ok": True, "sites": sites, "history_enabled": ui["search_history"],
                 "searches": server.search_history.web_queries(), "search_clear_revision": current.history_since}


def change_web_site(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        server.change_web_site(body.get("url"), body.get("action"))
    except ValueError as exc:
        return _error(400, str(exc), "invalid")
    except OSError:
        return _error(500, "Could not save the site preference.", "save_failed")
    return web_start(server, {}, {})


def remember_web_search(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    try:
        server.search_history.remember_web_query(body.get("query"), body.get("revision"))
    except ValueError as exc:
        return _error(400, str(exc), "invalid")
    except OSError:
        return _error(500, "Could not save the web search.", "save_failed")
    return 200, {"ok": True}


def meaning_status(server, query, body) -> Reply:
    return 200, {"ok": True, **server.meaning_index.status(server)}


def meaning_setup(server, query, body) -> Reply:
    try:
        action = body.get("action")
        if action == "pause":
            server.meaning_index.pause()
        elif action == "clear":
            server.meaning_index.clear(server)
        elif action == "restart":  # start over: a fresh index of the same folders, with the same options
            server.meaning_index.restart(server)
        elif action == "index":
            server.meaning_index.start(server, {key: body[key] for key in ("folders", "model", "ocr", "max_file_mb",
                                                                       "max_chars") if key in body})
        else:
            return _error(400, "Choose an indexing action.", "invalid")
    except (ValueError, OSError) as error:
        # The journal keeps why a document index was refused (the form shows it too, but briefly).
        print(f"Document index {action or 'request'} refused: {error}", flush=True)
        return _error(400, str(error), "setup_failed")
    return meaning_status(server, query, body)


def meaning_search(server, query, body) -> Reply:
    import subprocess
    from . import semantic_search
    text = str(body.get("query") or "").strip()[:MAX_QUERY_CHARS]
    if not text:
        return _error(400, "Enter words describing the document you want.", "invalid")
    try:
        hits, used = semantic_search.matches(server, text, 8)
        if hits:
            return 200, {"ok":True, "hits":hits, "semantic_used":used, "message":
                         "Matches from document embeddings." if used else "LocalContext returned keyword matches."}
        reason = "No matching indexed document was found."
    except (McpError, ValueError, OSError, subprocess.TimeoutExpired) as error:
        reason = str(error)
    try:
        hits = instant_search.search_files(server.mcp, server.settings, text, 8)
    except (RoleNotConfigured, McpError):
        hits = []
    return 200, {"ok":True, "hits":hits, "semantic_used":False,
                 "message":reason + (" Showing keyword matches." if hits else " Try other words or review the selected folders.")}


def search_choices_route(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    role = str(body.get("role") or "")
    if role not in settings_store.ROLE_NAMES:
        return _error(400, f"unknown job '{role}'", "invalid")
    return 200, {"ok": True, "choices": search_choices.choices(role, server.settings)}


def search_use(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    inputs = body.get("inputs") if isinstance(body.get("inputs"), dict) else {}
    result = search_setup.use(server, str(body.get("role") or ""), str(body.get("choice") or ""),
                              {str(key): str(value) for key, value in inputs.items()})
    if not result["ok"]:
        return _error(400, result["error"], "invalid")
    return 200, {**result, "settings": settings_store.redacted(server.settings)}


ROUTES: dict[tuple[str, str], Route] = {
    ("GET", "/search"): search,
    ("GET", "/search/documents"): search_documents,
    ("GET", "/search/web"): search_web,
    ("GET", "/web/start"): web_start,
    ("POST", "/web/site"): change_web_site,
    ("POST", "/web/search/remember"): remember_web_search,
    ("GET", "/search/meaning/setup"): meaning_status,
    ("POST", "/search/meaning/setup"): meaning_setup,
    ("POST", "/search/meaning"): meaning_search,
    ("POST", "/search/choices"): search_choices_route,
    ("POST", "/search/use"): search_use,
}
