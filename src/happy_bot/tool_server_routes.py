"""The daemon's tool server endpoints: finding and adding the user's MCP servers, and lending Happy Bot's
built-in tools to other AI programs. Kept apart from ``daemon_routes`` and merged into its ``ROUTES`` by
``daemon_http``.

- ``GET /tools/discover``: tool servers found in other programs' configs (``mcp_discovery``), each marked
  with the name it is configured as, if any.
- ``POST /tools/scan``: the discovered servers that are not configured yet.
- ``POST /tools/import`` ``{"name", "source_path", "launch_id", "as", "read_only"}``: copy one discovered
  server into the settings. ``launch_id`` must match the launch command the user reviewed, so a config that
  changed since is refused with 409 ``changed``.
- ``GET /tools/servers[?name=...]``: configured servers, their tools (with each tool's arguments and its
  likely query and result-limit arguments, ``tool_roles``) and role proposals. This starts the servers
  (``server.mcp``), so it can take seconds; a server that fails carries its ``error``.
- ``GET /tools/catalog`` / ``POST /tools/run``: the built-in tools lent to other AI programs through
  ``happy-bot mcp-serve`` (mcp_serve.py), only while the user's ``agent.serve_tools`` setting is on. A call
  that the approval policy would put to the user is refused (there is no one to ask), and every call that
  is not read-only is written to the action log (``permissions.append_audit``).

Errors are ``{"ok": false, "error", "code"}``.
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Any, Callable

from . import mcp_discovery, settings as settings_store
from .mcp_client import McpError
from .tool_roles import find_limit_argument, find_query_argument, propose_role, tool_arguments

if TYPE_CHECKING:
    from .daemon_http import AssistantServer

Reply = tuple[int, dict[str, Any]]
Route = Callable[["AssistantServer", dict[str, list[str]], dict[str, Any]], Reply]


def _error(status: int, message: str, code: str) -> Reply:
    return status, {"ok": False, "error": message, "code": code}


def _first(query: dict[str, list[str]], name: str, default: str = "") -> str:
    return (query.get(name) or [default])[0]


def discover_tools(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    configured = {
        (entry["command"], tuple(entry["args"])): name for name, entry in server.settings["tool_servers"].items()
    }
    found = []
    for candidate in mcp_discovery.discover_servers():
        described = candidate.describe()
        described["configured_as"] = configured.get((candidate.command, candidate.args))
        found.append(described)
    return 200, {"ok": True, "servers": found}


def import_tool_server(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    name = str(body.get("name") or "")
    source_path = str(body.get("source_path") or "")
    matches = [
        candidate
        for candidate in mcp_discovery.discover_servers()
        if candidate.name == name and (not source_path or candidate.source_path == source_path)
    ]
    if not matches:
        return _error(404, f"no tool server named '{name}' was found to import", "invalid")
    selected = next((candidate for candidate in matches if candidate.launch_id() == body.get("launch_id")), None)
    if selected is None:
        return _error(409, "Review the current launch command in tool discovery before importing it.", "changed")
    target = str(body.get("as") or name)
    updated = {**server.settings, "tool_servers": dict(server.settings["tool_servers"])}
    updated["tool_servers"][target] = selected.as_settings_entry(read_only=bool(body.get("read_only", False)))
    try:
        stored = server.replace_settings(updated)
    except settings_store.SettingsError as exc:
        return _error(400, str(exc), "invalid")
    return 200, {"ok": True, "imported": target, "settings": settings_store.redacted(stored)}


def list_tool_servers(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    only = _first(query, "name")
    servers = []
    for name, entry in sorted(server.settings["tool_servers"].items()):
        if only and name != only:
            continue
        item: dict[str, Any] = {
            "name": name,
            "enabled": entry["enabled"],
            "read_only": entry["read_only"],
            "tools": [],
            "proposals": [],
            "error": "",
        }
        if entry["enabled"]:
            try:
                tools = server.mcp.list_tools(name)
            except McpError as exc:
                item["error"] = str(exc)
            else:
                item["tools"] = [
                    {"name": tool["name"], "description": str(tool.get("description") or "")[:300],
                     "arguments": tool_arguments(tool), "query_argument": find_query_argument(tool) or "",
                     "limit_argument": find_limit_argument(tool) or ""}
                    for tool in tools
                ]
                item["proposals"] = [found for found in (propose_role(name, tool) for tool in tools) if found]
        servers.append(item)
    return 200, {"ok": True, "servers": servers}


def scan_tool_servers(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    configured = {(entry["command"], tuple(entry["args"])) for entry in server.settings["tool_servers"].values()}
    candidates = [c for c in mcp_discovery.discover_servers() if (c.command, c.args) not in configured]
    return 200, {"ok": True, "servers": [candidate.describe() for candidate in candidates]}


def _lent_tools(server: "AssistantServer"):
    from .tools.catalog import builtin_tools
    from .tools.registry import ToolRegistry

    return ToolRegistry(builtin_tools(server.settings.get("agent")))


def tool_catalog(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    if not server.settings["agent"].get("serve_tools"):
        return _error(403, "Lending tools to other programs is switched off in the assistant's settings.", "invalid")
    registry = _lent_tools(server)
    return 200, {"ok": True, "tools": [{"name": spec.name, "description": spec.description,
                                        "inputSchema": spec.parameters} for spec in registry.specs()]}


def run_tool(server: "AssistantServer", query: dict[str, list[str]], body: dict[str, Any]) -> Reply:
    from .tools.registry import AssessedArguments
    from .permissions import append_audit, needs_approval

    if not server.settings["agent"].get("serve_tools"):
        return _error(403, "Lending tools to other programs is switched off in the assistant's settings.", "invalid")
    name, arguments = str(body.get("name") or ""), body.get("arguments") or {}
    if not isinstance(arguments, dict):
        return _error(400, "arguments must be an object", "invalid")
    registry = _lent_tools(server)
    if registry.get(name) is None:
        return _error(404, f"there is no tool named {name}", "invalid")
    arguments = AssessedArguments(arguments)
    risk, summary, detail = registry.assess(name, arguments)
    outcome = "refused for another program"
    if needs_approval(server.settings.get("approval_policy", "danger"), risk):
        result = (False, f"Refused: '{summary}' needs the user's approval ({detail or risk}), which can only be "
                         "given in the assistant's own bar.")
    else:
        impossible = registry.precheck(name, arguments)
        result = (False, impossible) if impossible else registry.run(name, arguments)
        outcome = "ran for another program"
    if risk != "read":
        append_audit(server.runtime_dir, {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tool": name, "risk": risk,
                                          "outcome": outcome, "arguments": json.dumps(arguments)[:2000]})
    return 200, {"ok": True, "succeeded": result[0], "text": result[1]}


ROUTES: dict[tuple[str, str], Route] = {
    ("GET", "/tools/discover"): discover_tools,
    ("POST", "/tools/import"): import_tool_server,
    ("GET", "/tools/servers"): list_tool_servers,
    ("POST", "/tools/scan"): scan_tool_servers,
    ("GET", "/tools/catalog"): tool_catalog,
    ("POST", "/tools/run"): run_tool,
}
