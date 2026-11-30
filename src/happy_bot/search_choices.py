"""What can do file search or web search on this computer, as plain choices for setup.

The setup wizard's File search and Web search steps show these
(``POST /search/choices``); ``search_setup.use`` applies the one they pick. Nothing here changes
anything: it only looks, and only when asked.

Where choices come from, best first (the first ready one is marked ``recommended``):

- ``found``: configuration metadata from another program. Only choosing a server starts its tool check.
- ``builtin`` (files only): an index the computer already keeps, read by ``file_index_server``.
  KDE's file index is offered when installed; when it is switched off the choice says so and
  using it switches it on. The file-name database (plocate) is offered only when it covers the
  user's home folder, which it does not on systems whose home is a separate btrfs subvolume.
  Looking through the folders directly (no index) is always offered, after the indexes and the
  search connections other programs set up, so file search is never without a choice; it is
  recommended only when nothing better is there.
- ``builtin:searxng`` (web only, first and recommended): "Set up SearXNG for me", a private SearXNG
  Happy Bot installs and keeps updated (``searxng_setup``); offered when Podman, Docker or uv can run it.
- ``suggested`` (web only): "Your own SearXNG" (an address the user types, filled in from a configured
  local one, ``local_searxng``; searched through ``web_search_server``), then Purili (no setup, a small
  company's own index), then ``WEB_SUGGESTIONS``' providers, checked against their registries and
  started once to confirm their tool names.

A choice is a dict: ``id``, ``kind``, ``title``, ``detail`` (one or two plain sentences), ``privacy``
(where the user's words go, or ""), ``ready`` (usable as is), ``problem`` (why not, with what to do),
``inputs`` (``[{"name", "label", "secret", "value", "help_url"}]`` the user fills in; ``optional`` ones may
stay empty, and ``help`` is a note shown under the field) and
``recommended``. No vendor is assumed: suggestions are offers the user picks from.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any
from .network import is_local_address, server_permitted

from . import feature_runtime, mcp_discovery
from .mcp_client import McpError, McpServerSpec, McpSession
from .tool_roles import propose_role

SCAN_STARTUP_SECONDS = 20.0
TEST_SECONDS = 20.0
# Test searches for found servers and for ``search_setup``: plain words, nothing about the user.
TEST_QUERIES = {"file_search": "document", "web_search": "weather"}
RESULT_LIMIT = 8

# Checked 2026-11-23: each package's current version on npm or PyPI, then started over stdio to read
# its tool list. Versions are pinned so a choice runs what was checked; update them deliberately.
WEB_SUGGESTIONS: tuple[dict[str, Any], ...] = (
    {
        # Searched through Happy Bot's own web_search_server, so no program is needed ("program": "").
        "id": "searxng", "title": "Your own SearXNG",
        "detail": "Use a SearXNG you already run, by its address. It needs the JSON format switched on in "
                  "SearXNG's settings.",
        "privacy": "Your web questions go to your SearXNG, which asks the search engines it is set up for.",
        "program": "", "command": "", "args": [],
        "inputs": [{"name": "SEARXNG_URL", "label": "SearXNG address", "secret": False,
                    "help_url": "https://docs.searxng.org/"}],
        "tool": "search", "arguments": {},
    },
    {
        "id": "duckduckgo", "title": "DuckDuckGo",
        "detail": "Searches the web with DuckDuckGo. No account or key needed.",
        "privacy": "Your web questions go to DuckDuckGo.",
        "program": "uvx", "command": "uvx", "args": ["duckduckgo-mcp-server@0.7.0"],
        "inputs": [], "tool": "search", "arguments": {"max_results": RESULT_LIMIT},
    },
    {
        "id": "brave", "title": "Brave Search",
        "detail": "Searches the web with Brave Search. Needs a free API key from Brave.",
        "privacy": "Your web questions go to Brave.",
        "program": "npx", "command": "npx", "args": ["-y", "@brave/brave-search-mcp-server@2.2.0"],
        "inputs": [{"name": "BRAVE_API_KEY", "label": "Brave API key", "secret": True,
                    "help_url": "https://brave.com/search/api/"}],
        "tool": "brave_web_search", "arguments": {"count": RESULT_LIMIT},
    },
    {
        "id": "tavily", "title": "Tavily",
        "detail": "Web search made for AI assistants. Needs a free API key from Tavily.",
        "privacy": "Your web questions go to Tavily.",
        "program": "npx", "command": "npx", "args": ["-y", "tavily-mcp@0.2.22"],
        "inputs": [{"name": "TAVILY_API_KEY", "label": "Tavily API key", "secret": True,
                    "help_url": "https://tavily.com/"}],
        "tool": "tavily_search", "arguments": {"max_results": RESULT_LIMIT},
    },
)

BUILTIN_FILE_INDEXES: dict[str, dict[str, Any]] = {
    "kde": {"title": "KDE's file search",
            "detail": "Finds your files by name and by words inside documents, using the index KDE keeps."},
    "locate": {"title": "File names on this computer",
               "detail": "Finds your files by name, using the list the computer updates every day."},
    "folders": {"title": "Simple file name search",
                "detail": "Nothing to install or switch on: each time you search, Happy Bot checks the names of the "
                          "files in your home folder. It doesn't look inside documents, and it is slower than an "
                          "index, so in a very large home folder it can miss files deep inside."},
}
PROGRAM_HELP = {"npx": "Node.js (the 'npx' program)", "uvx": "uv (the 'uvx' program)"}


def scan_discovered(candidate: mcp_discovery.DiscoveredServer, offline: bool = False) -> dict[str, Any]:
    """Start one discovered server briefly: its tools and the roles they suit, or why it would not start."""
    described = candidate.describe()
    described.update({"tools": [], "proposals": [], "error": ""})
    spec = McpServerSpec(candidate.name, candidate.command, candidate.args, candidate.env, offline=offline)
    try:
        session = McpSession(spec, startup_timeout=SCAN_STARTUP_SECONDS)
    except McpError as exc:
        described["error"] = str(exc)
        return described
    try:
        tools = session.list_tools()
        described["tools"] = [tool["name"] for tool in tools]
        described["proposals"] = [found for found in (propose_role(candidate.name, tool) for tool in tools) if found]
    except McpError as exc:
        described["error"] = str(exc)
    finally:
        session.close()
    return described


def _looks_relevant(role: str, name: str) -> bool:
    words = name.lower().replace("-", "_").replace(" ", "_")
    hints = ("file_search", "find_files", "localcontext", "project_context", "machine_context") if role == "file_search" else (
        "web_search", "searxng", "duckduckgo", "brave_search", "tavily")
    return any(hint in words for hint in hints)


def connected(role: str, settings: dict[str, Any]) -> list[dict[str, Any]]:
    current = settings.get("roles", {}).get(role, {}).get("server")
    listed = []
    for name, entry in settings.get("tool_servers", {}).items():
        if not entry.get("enabled") or not entry.get("read_only") or not server_permitted(settings, name):
            continue
        if name != current and not any(_looks_relevant(role, key) for key in [name, *(entry.get("tools") or [])]):
            continue
        listed.append({"id": f"connected:{name}", "kind": "connected", "title": name.replace("_", " "),
                       "detail": "Your current search source." if name == current else "Already connected to Happy Bot.",
                       "privacy": (f"Web queries go to {name} and its search providers." if role == "web_search" else
                                   f"File search sends the words you type to your configured {name} index."),
                       "ready": True, "inputs": [], "problem": ""})
    return sorted(listed, key=lambda item: item["id"] != f"connected:{current}")


def _found(role: str, settings: dict[str, Any]) -> list[dict[str, Any]]:
    configured = {(entry["command"], tuple(entry["args"])) for entry in settings["tool_servers"].values()}
    choices = []
    for server in mcp_discovery.discover_servers():
        if (server.command, server.args) in configured:
            continue
        choices.append({
            "id": f"found:{server.launch_id()}", "kind": "found", "title": server.name,
            "guided": _looks_relevant(role, server.name),
            "detail": "Found a search connection set up by another application.",
            "privacy": "Choosing this program trusts its search tool for read-only queries and starts it for a test.",
            "ready": True, "problem": "", "inputs": [],
        })
    return choices


def kde_index_state() -> str:
    """``missing``, ``off`` or ``on`` for KDE's file index (Baloo)."""
    if not (shutil.which("baloosearch6") and shutil.which("balooctl6")):
        return "missing"
    try:
        result = subprocess.run(
            ["balooctl6", "status"], capture_output=True, text=True, timeout=10,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return "missing"
    # balooctl exits with status 1 when indexing is disabled.
    if "disabled" in (result.stdout + result.stderr).lower():
        return "off"
    return "on" if result.returncode == 0 else "missing"


def locate_covers_home(home: str | None = None) -> bool:
    """Whether the file-name database lists anything in the user's home folder."""
    program = shutil.which("plocate")
    if not program:
        return False
    home = (home or str(Path.home())).rstrip(os.sep) + os.sep
    try:
        listed = subprocess.run([program, "-l", "1", "--", home], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return listed.startswith(home)


def _builtin_files() -> list[dict[str, Any]]:
    choices = []
    state = kde_index_state()
    if state != "missing":
        info = BUILTIN_FILE_INDEXES["kde"]
        choices.append({
            "id": "builtin:kde", "kind": "builtin", "title": info["title"],
            "detail": info["detail"] + ("" if state == "on" else
                                        " It is switched off; choosing it switches it on. The first time, "
                                        "it takes a while to learn your files."),
            "privacy": "", "ready": True, "problem": "", "inputs": [],
        })
    if locate_covers_home():
        info = BUILTIN_FILE_INDEXES["locate"]
        choices.append({"id": "builtin:locate", "kind": "builtin", "title": info["title"], "detail": info["detail"],
                        "privacy": "", "ready": True, "problem": "", "inputs": []})
    return choices


def _folder_walk() -> dict[str, Any]:
    info = BUILTIN_FILE_INDEXES["folders"]
    return {"id": "builtin:folders", "kind": "builtin", "title": info["title"], "detail": info["detail"],
            "privacy": "", "ready": True, "problem": "", "inputs": []}


def local_searxng() -> str:
    """An already configured local address; opening the chooser never probes listening services."""
    address = os.environ.get("SEARXNG_URL", "")
    return address if is_local_address(address) else ""


def suggestion(choice_id: str) -> dict[str, Any] | None:
    return next((item for item in WEB_SUGGESTIONS if f"suggested:{item['id']}" == choice_id), None)


def _searxng_for_me() -> dict[str, Any]:
    """The recommended web search: a private SearXNG that Happy Bot installs and keeps updated."""
    from . import searxng_setup

    installed = bool(searxng_setup.state().get("method"))
    ready = installed or bool(searxng_setup.method())
    return {
        "id": "builtin:searxng", "kind": "builtin",
        "title": "Your SearXNG, set up by Happy Bot" if installed else "Set up SearXNG for me",
        "detail": ("SearXNG asks several search engines at once (such as Google, Bing and DuckDuckGo) and merges "
                   "what they find. Happy Bot runs its own private copy on this computer and keeps it updated. "
                   + ("It is already installed." if installed else searxng_setup.describe_download())),
        "privacy": "Your web questions go from this computer straight to the search engines SearXNG asks, "
                   "without your accounts or cookies. No one search company sees them all. A contact, if you "
                   "add one, is sent to Wikipedia and OpenStreetMap with searches.",
        "ready": ready,
        # Optional: Wikipedia, Wikidata and OpenStreetMap ask whoever runs an instance for a contact
        # (searxng_setup.contact_url); without one, SearXNG searches without them.
        "inputs": [{"name": "SEARXNG_CONTACT", "label": "Contact (optional)", "secret": False, "optional": True,
                    "value": searxng_setup.state().get("contact", "").removeprefix("mailto:"), "help_url": "",
                    "help": "Only needed for results from Wikipedia and OpenStreetMap: their rules ask anyone "
                            "running a search service for a way to reach them. Enter an email address or web "
                            "page and it is sent to them with your searches. Leave it empty to search without "
                            "them; the other search engines still work."}],
        "problem": "" if ready else "Needs Podman or Docker, or the uv installer. Install one from your software "
                                     "manager, then check again.",
    }


def _suggested_web() -> list[dict[str, Any]]:
    searxng = local_searxng()
    choices = [_searxng_for_me()]
    for item in WEB_SUGGESTIONS:
        program = item["program"]
        missing = bool(program) and not shutil.which(program)
        managed = missing and item["id"] == "duckduckgo" and feature_runtime.installer_supported()
        inputs = [{**field, "value": searxng if field["name"] == "SEARXNG_URL" else ""} for field in item["inputs"]]
        detail = item["detail"] + (" A local address is already configured." if item["id"] == "searxng" and searxng else "")
        choices.append({
            "id": f"suggested:{item['id']}", "kind": "suggested", "title": item["title"], "detail": detail,
            "privacy": item["privacy"] + (" Setup downloads the search software from PyPI." if managed else ""), "ready": not missing or managed,
            "problem": f"Needs {PROGRAM_HELP.get(program, program)} installed first. Ask Happy Bot to install it."
                       if missing and not managed else "",
            "inputs": inputs,
        })
    # After the two SearXNG choices: Purili needs nothing set up, then the providers.
    choices.insert(2, {
        "id": "suggested:purili", "kind": "suggested", "title": "Purili",
        "detail": "A small search company's own index (puri.li). Nothing to set up and no account or key, "
                  "but its index is much smaller than the big search engines', so it can miss recent or "
                  "less common pages.",
        "privacy": "Every web question you ask goes to Purili (puri.li).",
        "ready": True, "problem": "", "inputs": [],
    })
    return choices


def choices(role: str, settings: dict[str, Any]) -> list[dict[str, Any]]:
    """Every choice for ``role`` (``file_search`` or ``web_search``), best first, the best ready one recommended."""
    if role == "web_search" and settings.get("agent", {}).get("local_only"):
        return []
    found = _found(role, settings)
    known = [item for item in found if item["guided"]]
    other = [item for item in found if not item["guided"]]
    files = role == "file_search"
    listed = [*connected(role, settings), *(_builtin_files() if files else []), *known,
              *([_folder_walk()] if files else []), *(_suggested_web() if role == "web_search" else []), *other]
    recommended = next((item for item in listed if item["ready"] and item.get("guided", True) and not any(
        not field.get("value") and not field.get("optional") for field in item["inputs"])), None)
    for item in listed:
        item["recommended"] = item is recommended
    return listed
