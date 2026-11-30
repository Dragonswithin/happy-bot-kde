"""Using one of setup's search choices: add its tool server, give it the job, and prove it works.

``POST /search/use`` calls ``use`` with a choice from ``search_choices.choices``. In order:

1. Build the tool-server entry and the role for the choice. A ``builtin`` file choice runs
   ``happy-bot file-index-serve --index kde|locate|folders`` (``file_index_server``). ``builtin:searxng``
   first installs and starts Happy Bot's own SearXNG (``searxng_setup.set_up``: a download and a test
   search, minutes the first time), then runs ``happy-bot web-search-serve --searxng`` at its address
   (``web_search_server``), as "Your own SearXNG" does at the address the user typed. A ``found`` one is
   imported from the other AI program's configuration; another ``suggested`` one uses its pinned start
   command with what the user typed (an API key) as its environment.
2. Switch KDE's file index on if the choice needs it (``balooctl6 enable``: the user's own KDE
   setting, no root).
3. Start the selected server privately, verify the tool schema, then try an actual search.
4. Save only the tested role and connection against the latest settings. Keyword indexes can be
   empty while indexing starts. A web source must return an openable URL.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import feature_runtime, mcp_discovery, search_choices
from . import settings as settings_store
from .mcp_client import McpError, McpServerSpec, McpSession
from .instant_search import extract_hits
from .tool_roles import call_role, find_limit_argument, propose_role

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

FIRST_START_SECONDS = 180.0
TEST_SECONDS = 60.0
BUILTIN_SERVER_NAMES = {"kde": "kde_file_search", "locate": "file_names", "folders": "folder_search"}


class ChoiceError(ValueError):
    """The choice cannot be used as given; the message is shown to the user."""


def _launcher() -> str:
    return shutil.which("happy-bot") or str(Path.home() / ".local" / "bin" / "happy-bot")


def _builtin(index: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    if index == "kde" and search_choices.kde_index_state() == "off":
        try:
            subprocess.run(["balooctl6", "enable"], capture_output=True, text=True, timeout=30, check=True)
        except (OSError, subprocess.SubprocessError) as error:
            raise ChoiceError("KDE's file search could not be switched on. Switch on File Search in System "
                              "Settings (Search), then try again.") from error
    entry = {"command": _launcher(), "args": ["file-index-serve", "--index", index], "env": {},
             "enabled": True, "read_only": True, "tools": None}
    role = {"tool": "find_files", "query_argument": "query", "arguments": {"limit": search_choices.RESULT_LIMIT}}
    return BUILTIN_SERVER_NAMES[index], entry, role


def _found(role_name: str, choice_id: str, offline: bool) -> tuple[str, dict[str, Any], dict[str, Any]]:
    launch_id = choice_id.removeprefix("found:")
    candidate = next((c for c in mcp_discovery.discover_servers()
                      if c.launch_id() == launch_id), None)
    if candidate is None:
        raise ChoiceError("The server configuration changed. Reopen the list before choosing it.")
    name = candidate.name
    scanned = search_choices.scan_discovered(candidate, offline)
    proposal = next((found for found in scanned["proposals"] if found["role"] == role_name), None)
    if proposal is None:
        raise ChoiceError(scanned["error"] or f"{name} no longer offers a search tool for this.")
    if role_name == "file_search":
        proposal = next((item for item in scanned["proposals"] if item["role"] == role_name
                         and item["config"]["tool"] == "machine_context_search"), proposal)
    config = proposal["config"]
    role = {"tool": config["tool"], "query_argument": config["query_argument"], "arguments": config["arguments"]}
    entry = candidate.as_settings_entry(read_only=True)
    entry["tools"] = [config["tool"]]
    if config["tool"] == "machine_context_search" and "machine_context_hybrid_search" in scanned["tools"]:
        entry["tools"].append("machine_context_hybrid_search")
    return name, entry, role


def _searxng(name: str, address: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """A SearXNG at ``address``, searched through Happy Bot's own ``web_search_server``."""
    entry = {"command": _launcher(), "args": ["web-search-serve", "--searxng", address], "env": {},
             "enabled": True, "read_only": True, "tools": None}
    return name, entry, {"tool": "search", "query_argument": "query", "arguments": {"limit": search_choices.RESULT_LIMIT}}


def _suggested(choice_id: str, inputs: dict[str, str]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    if choice_id == "suggested:purili":
        entry = {"url": "https://puri.li/mcp", "enabled": True, "read_only": True, "tools": ["web_search"]}
        return "purili", entry, {"tool": "web_search", "query_argument": "query", "arguments": {}}
    item = search_choices.suggestion(choice_id)
    if item is None:
        raise ChoiceError("That choice is not offered any more.")
    if choice_id == "suggested:searxng":
        address = str(inputs.get("SEARXNG_URL") or "").strip().rstrip("/")
        if not address:
            raise ChoiceError("Fill in SearXNG address first.")
        if not address.startswith(("http://", "https://")):
            raise ChoiceError("SearXNG address must start with http:// or https://")
        return _searxng("my_searxng", address)
    command, args = item["command"], list(item["args"])
    if not shutil.which(item["program"]) and item["id"] == "duckduckgo":
        command = feature_runtime.executable("duckduckgo-mcp-server==0.7.0", "duckduckgo-mcp-server", install=True)
        args = []
    elif not shutil.which(item["program"]):
        raise ChoiceError(f"Needs {search_choices.PROGRAM_HELP.get(item['program'], item['program'])} installed first.")
    env = {}
    for field in item["inputs"]:
        value = str(inputs.get(field["name"]) or "").strip()
        if not value:
            raise ChoiceError(f"Fill in {field['label']} first.")
        if field["name"].endswith("_URL") and not value.startswith(("http://", "https://")):
            raise ChoiceError(f"{field['label']} must start with http:// or https://")
        env[field["name"]] = value
    entry = {"command": command, "args": args, "env": env,
             "enabled": True, "read_only": True, "tools": None}
    role = {"tool": item["tool"], "query_argument": "query", "arguments": dict(item["arguments"])}
    return item["id"], entry, role


def _free_name(wanted: str, entry: dict[str, Any], servers: dict[str, Any]) -> str:
    """``wanted``, or the name of an identical server already set up, or ``wanted_2``, ``wanted_3``..."""
    for name, existing in servers.items():
        if all(existing.get(key) == value for key, value in entry.items()) and not existing.get("headers"):
            return name
    name, number = wanted, 2
    while name in servers:
        name, number = f"{wanted}_{number}", number + 1
    return name


def _test_source(name: str, entry: dict[str, Any], role: dict[str, Any], job: str, offline: bool) -> None:
    if entry.get("url"):
        from .mcp_http import McpHttpSession
        session = McpHttpSession(McpServerSpec(name, url=entry["url"], read_only=True, offline=offline),
                                 startup_timeout=TEST_SECONDS)
    else:
        spec = McpServerSpec(name, entry["command"], tuple(entry["args"]), tuple(entry["env"].items()), offline=offline)
        session = McpSession(spec, startup_timeout=FIRST_START_SECONDS)
    try:
        offered = next((item for item in session.list_tools() if item.get("name") == role["tool"]), None)
        if offered is None:
            raise ChoiceError("This source no longer offers the selected search tool.")
        if not role["arguments"] and (limit := find_limit_argument(offered)):
            role["arguments"] = {limit: search_choices.RESULT_LIMIT}
        result = session.call_tool(role["tool"], {**role["arguments"], role["query_argument"]: search_choices.TEST_QUERIES[job]},
                                   TEST_SECONDS)
        _check_result(job, result)
    finally:
        session.close()


def _check_result(role_name: str, result) -> None:
    if result.is_error:
        raise McpError(result.text.strip() or "the test search failed")
    if role_name == "web_search" and not any(hit["kind"] == "link" for hit in extract_hits(result)):
        raise McpError("The test returned no web pages. Try again or choose another source.")


def _reuse(server: "AssistantServer", role_name: str, name: str) -> dict[str, Any]:
    settings = server.settings
    if not any(item["id"] == f"connected:{name}" for item in search_choices.connected(role_name, settings)):
        raise ChoiceError("This connection changed. Reopen setup and choose a search source.")
    previous = settings["roles"].get(role_name)
    entry = settings["tool_servers"][name]
    role = previous if previous and previous["server"] == name else None
    if role is None:
        for tool in server.mcp.list_tools(name):
            if entry["tools"] is not None and tool["name"] not in entry["tools"]:
                continue
            proposal = propose_role(name, tool)
            if proposal and proposal["role"] == role_name:
                role = proposal["config"]
                break
    if role is None:
        raise ChoiceError("This connection has no permitted search tool for this job. Choose another source.")
    candidate = {**settings, "roles": {**settings["roles"], role_name: role}}
    result = call_role(server.mcp, candidate, role_name, search_choices.TEST_QUERIES[role_name], TEST_SECONDS)
    _check_result(role_name, result)

    def save(current):
        if (current["tool_servers"].get(name) != entry or current["roles"].get(role_name) != previous
                or current["agent"]["local_only"] != settings["agent"]["local_only"]):
            raise ChoiceError("The connection changed during its test. Try again.")
        current["roles"][role_name] = role
    server.mutate_settings(save)
    return {"ok": True, "server": name, "message": "The test search succeeded."}


def use(server: "AssistantServer", role_name: str, choice_id: str, inputs: dict[str, str]) -> dict[str, Any]:
    offline = server.settings.get("agent", {}).get("local_only", False)
    if offline and (role_name == "web_search" or choice_id.startswith("suggested:")):
        return {"ok": False, "error": "Web search is turned off by Local only."}
    if role_name not in settings_store.ROLE_NAMES:
        return {"ok": False, "error": f"unknown job '{role_name}'"}
    try:
        kind = choice_id.split(":", 1)[0]
        if kind == "connected":
            return _reuse(server, role_name, choice_id.partition(":")[2])
        if choice_id == "builtin:searxng":
            if role_name != "web_search":
                raise ChoiceError("Choose a listed web source for web search.")
            from . import searxng_setup
            contact = str(inputs.get("SEARXNG_CONTACT") or "")
            wanted, entry, role = _searxng("searxng", searxng_setup.set_up(server.unit_dir, contact=contact))
        elif kind == "builtin":
            if role_name != "file_search" or choice_id.partition(":")[2] not in BUILTIN_SERVER_NAMES:
                raise ChoiceError("Choose a listed file index.")
            wanted, entry, role = _builtin(choice_id.split(":", 1)[1])
        elif kind == "found":
            wanted, entry, role = _found(role_name, choice_id, offline)
        elif kind == "suggested":
            if role_name != "web_search":
                raise ChoiceError("Choose a listed web source for web search.")
            wanted, entry, role = _suggested(choice_id, inputs)
        else:
            raise ChoiceError("That choice is not offered any more.")
        previous = server.settings["roles"].get(role_name)
        _test_source(wanted, entry, role, role_name, offline)

        def save(current):
            if current["roles"].get(role_name) != previous or current["agent"]["local_only"] != offline:
                raise ChoiceError("Search settings changed during the test. Choose the source again.")
            name = _free_name(wanted, entry, current["tool_servers"])
            current["tool_servers"][name] = entry
            current["roles"][role_name] = {"server": name, **role}

        stored = server.mutate_settings(save)
    except (ValueError, OSError, McpError) as error:
        return {"ok": False, "error": str(error)}
    return {"ok": True, "server": stored["roles"][role_name]["server"], "message": "The test search succeeded."}
