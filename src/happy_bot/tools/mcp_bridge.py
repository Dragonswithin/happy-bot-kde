"""Exposes the user's MCP tool servers as assistant tools.

For each enabled tool server this lists its tools and wraps each one as a
``Tool`` whose handler forwards the call through ``McpManager``. A bridged
tool is named ``<server>__<tool>`` (other characters become ``_``, capped at
64) so two servers can offer tools with the same name.

Only an explicitly read-only server lends read tools. All other model calls
need one-time approval, including tools also assigned a search role. A
server's optional tools allow-list hides everything else.

A server that fails to start does not fail the turn: its tools are simply
absent and the reason is returned in ``warnings`` for the user.

A server marked ``on_demand`` is not bridged tool by tool, so its tools are not
sent with every request (and it is not started until used). Instead two fixed
tools reach every such server (``on_demand_tools``): ``list_app_tools`` lists
one server's tools with their arguments, and ``use_app_tool`` calls any of
them by name, with nothing lost. Their descriptions name the on-demand
servers and what each is for (``description``), and stay the same between
requests, so a local engine keeps reusing the start of the prompt it read
before (engine_warmup.py); loading real tool definitions mid-chat would make
it read all of it again.

Risk: a server's calls are ``read`` when it is ``read_only``, else ``danger``
(each waits for approval) unless the server is set not to ask
(``approve_each_call`` false, as Happy Bot sets for the Craft office apps it
adds, office_routes.py): then a call is ``change``, except one that saves,
exports or writes over a file that already exists (``_replaces``), which is
``danger``. File arguments in Happy Bot's private folders are refused
(tool_storage.py ``check_tool_paths``).
"""

from __future__ import annotations

import json
import re
from typing import Any

import os

from ..network import server_permitted
from ..instant_search import extract_hits
from ..mcp_client import McpError, McpManager, ToolResult
from ..tool_storage import check_tool_paths
from .registry import RISK_CHANGE, RISK_DANGER, RISK_READ, Tool, ToolFailure, object_schema
from .summaries import describe_search

MCP_CALL_TIMEOUT_SECONDS = 90.0
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")
_WRITES_FILES = re.compile(r"save|export|convert|write|render", re.IGNORECASE)
LIST_LIMIT_CHARS = 24_000  # a listing longer than this asks for a narrower search


def bridged_name(server: str, tool: str) -> str:
    return _UNSAFE.sub("_", f"{server}__{tool}")[:64]


def _make_handler(manager: McpManager, server: str, tool: str):
    def handler(arguments: dict[str, Any]) -> str:
        try:
            result = manager.call_tool(server, tool, arguments, MCP_CALL_TIMEOUT_SECONDS)
        except McpError as error:
            raise ToolFailure(str(error)) from error
        text = result.text
        if not text.strip() and result.structured is not None:
            text = json.dumps(result.structured, ensure_ascii=False)
        if result.is_error:
            raise ToolFailure(text or "the tool reported an error")
        return text

    return handler


def web_card(text):
    hits = [{"title": item["title"], "url": item["location"]}
            for item in extract_hits(ToolResult(text), 6) if item["kind"] == "link"]
    return {"kind": "web_sources", "links": hits} if hits else None


def _paths(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.startswith("/") else []
    if isinstance(value, dict):
        return [path for item in value.values() for path in _paths(item)]
    if isinstance(value, list):
        return [path for item in value for path in _paths(item)]
    return []


def _replaces(tool: str, arguments: dict[str, Any]) -> str:
    """The existing file a saving, exporting or writing call would replace, or ""."""
    if not _WRITES_FILES.search(tool):
        return ""
    return next((path for path in _paths(arguments) if os.path.isfile(path)), "")


def call_risk(entry: dict[str, Any], tool: str, arguments: dict[str, Any]) -> tuple[str, str]:
    """How risky one call to a server's tool is (see the module docstring)."""
    if entry.get("read_only"):
        return RISK_READ, ""
    if entry.get("approve_each_call", True):
        return RISK_DANGER, ""
    replaced = _replaces(tool, arguments)
    return (RISK_DANGER, f"it replaces the existing file {replaced}") if replaced else (RISK_CHANGE, "")


def _on_demand_servers(settings: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {server: entry for server, entry in sorted(settings.get("tool_servers", {}).items())
            if entry.get("on_demand") and entry.get("enabled", True) and server_permitted(settings, server)}


def on_demand_tools(manager: McpManager, settings: dict[str, Any]) -> list[Tool]:
    """``list_app_tools`` and ``use_app_tool`` for the on-demand servers; [] when there are none."""
    servers = _on_demand_servers(settings)
    if not servers:
        return []
    named = "; ".join(f"{server}: {entry.get('description') or 'its own tools'}" for server, entry in servers.items())

    def entry_of(arguments: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        server = str(arguments.get("app") or "")
        if server not in servers:
            raise ToolFailure(f"no app {server!r}; the apps are: {', '.join(servers)}")
        return server, servers[server]

    def listed(server: str) -> list[dict[str, Any]]:
        try:
            found = manager.list_tools(server)
        except McpError as error:
            raise ToolFailure(str(error)) from error
        allowed = servers[server].get("tools")
        return [item for item in found if allowed is None or item["name"] in allowed]

    def list_app_tools(arguments: dict[str, Any]) -> str:
        server, _entry = entry_of(arguments)
        word = str(arguments.get("search") or "").lower()
        items = [{"name": item["name"], "description": str(item.get("description") or "").strip(),
                  "arguments": (item.get("inputSchema") or {}).get("properties", {}),
                  "required": (item.get("inputSchema") or {}).get("required", [])}
                 for item in listed(server)
                 if not word or word in item["name"].lower() or word in str(item.get("description") or "").lower()]
        text = json.dumps({"app": server, "tools": items}, ensure_ascii=False)
        if len(text) > LIST_LIMIT_CHARS:
            names = ", ".join(item["name"] for item in items)
            return (f"{server} has {len(items)} tools: {names}. The full listing is too long; call list_app_tools "
                    "again with search set to a word from the tool you need.")
        return text

    def use_app_tool(arguments: dict[str, Any]) -> str:
        server, _entry = entry_of(arguments)
        tool = str(arguments.get("tool") or "")
        inner = arguments.get("arguments") or {}
        if not isinstance(inner, dict):
            raise ToolFailure("arguments must be an object of the tool's arguments")
        if tool not in {item["name"] for item in listed(server)}:
            raise ToolFailure(f"{server} has no tool {tool!r}; list_app_tools shows its tools")
        check_tool_paths(inner)
        return _make_handler(manager, server, tool)(inner)

    def classify(arguments: dict[str, Any]) -> tuple[str, str]:
        server = str(arguments.get("app") or "")
        inner = arguments.get("arguments") if isinstance(arguments.get("arguments"), dict) else {}
        return call_risk(servers.get(server, {}), str(arguments.get("tool") or ""), inner)

    app = {"type": "string", "enum": list(servers)}
    return [
        Tool("list_app_tools", f"List the tools of an app that offers more on request ({named}), with their "
             "arguments. Then call one with use_app_tool.",
             object_schema({"app": app, "search": {"type": "string", "description": "Only tools whose name or "
                                                   "description contains this word"}}, ["app"]),
             RISK_READ, list_app_tools, summarize=lambda a: f"List {a.get('app', '')}'s tools"),
        Tool("use_app_tool", f"Call one tool of an app that offers more on request ({', '.join(servers)}); "
             "list_app_tools shows each tool's name and arguments.",
             object_schema({"app": app, "tool": {"type": "string"},
                            "arguments": {"type": "object", "description": "The tool's own arguments"}},
                           ["app", "tool"]),
             RISK_DANGER, use_app_tool, classify=classify,
             summarize=lambda a: f"{a.get('app', '')}: {a.get('tool', '')}"),
    ]


def mcp_tools(manager: McpManager, settings: dict[str, Any]) -> tuple[list[Tool], list[str]]:
    """Return ``(tools, warnings)`` for every enabled tool server."""
    role_tools = {(role["server"], role["tool"]): name for name, role in settings.get("roles", {}).items()}
    query_arguments = {(role["server"], role["tool"]): role.get("query_argument") for role in settings.get("roles", {}).values()}
    tools: list[Tool] = []
    warnings: list[str] = []
    for server, entry in sorted(settings.get("tool_servers", {}).items()):
        if not entry.get("enabled", True) or not server_permitted(settings, server) or entry.get("on_demand"):
            continue
        try:
            listed = manager.list_tools(server)
        except McpError as error:
            warnings.append(str(error))
            continue
        allowed = entry.get("tools")
        for item in listed:
            name = item["name"]
            if allowed is not None and name not in allowed:
                continue
            role = role_tools.get((server, name))
            description = str(item.get("description") or name).strip()
            if role == "file_search":
                description = "Preferred tool for finding the user's local files and documents. " + description
            elif role == "web_search":
                description = "Preferred tool for current information from the web. " + description
            schema = item.get("inputSchema")
            tools.append(Tool(
                name=bridged_name(server, name),
                description=description[:1000],
                parameters=schema if isinstance(schema, dict) and schema.get("type") == "object" else object_schema(),
                risk=call_risk(entry, name, {})[0],
                classify=None if entry.get("read_only") or entry.get("approve_each_call", True)
                else (lambda arguments, tool=name, entry=entry: call_risk(entry, tool, arguments)),
                card=web_card if role == "web_search" else None,
                handler=_make_handler(manager, server, name),
                source=server,
                summarize=describe_search(role, server, name, query_arguments.get((server, name))),
            ))
    return [*tools, *on_demand_tools(manager, settings)], warnings
