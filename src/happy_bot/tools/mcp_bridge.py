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
the configured app connections or one app's tools with their arguments, and
``use_app_tool`` calls on-demand tools by name. Directly bridged tools are
listed under their actual chat tool names. Their descriptions name the on-demand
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
from .registry import MAX_RESULT_CHARS, RISK_CHANGE, RISK_DANGER, RISK_READ, Tool, ToolFailure, call_context, object_schema
from .summaries import describe_search

MCP_CALL_TIMEOUT_SECONDS = 90.0
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")
_WRITES_FILES = re.compile(r"save|export|convert|write|render", re.IGNORECASE)
LIST_LIMIT_CHARS = MAX_RESULT_CHARS  # a listing longer than this asks for a narrower search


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


def _allowed(settings: dict[str, Any], server: str, name: str) -> bool:
    allowed = settings["tool_servers"][server].get("tools")
    web = settings.get("roles", {}).get("web_search") or {}
    block_web = settings.get("agent", {}).get("local_only") and (web.get("server"), web.get("tool")) == (server, name)
    return not block_web and (allowed is None or name in allowed)


# Built-in account operations are also connections, even when the account has no MCP server.
# Derive availability from the registered tools; never inspect or expose account credentials.
NATIVE_CONNECTIONS = {
    "account:mail": ("Email", {"list_mail", "read_mail", "draft_mail", "send_mail"}),
    "account:calendar": ("Calendar", {"agenda", "add_event", "change_event", "delete_event"}),
    "account:contacts": ("Address book", {"find_contact"}),
    "account:home": ("Home Assistant", {"home_devices", "home_state", "home_control"}),
    "account:photos": ("Photo library", {"search_photos"}),
    "account:pictures": ("Image generation", {"make_picture"}),
}


def app_discovery_hint(registry) -> str:
    """Ground the chat instructions in the permitted tool menu for this turn, without opening an app."""
    if registry is None or registry.get("list_app_tools") is None:
        return ""
    use = registry.get("use_app_tool")
    if use is None:
        return ""
    apps = use.parameters["properties"]["app"]["description"]
    return (f"Connected apps with additional tools: {apps}. "
            "For a request involving a connected app or its data, call list_app_tools with that app's id "
            "to find its operations, then call use_app_tool with the returned tool name and arguments. "
            "If you are unsure which app to use, call list_app_tools with no arguments. "
            "Check the app's tools before concluding you cannot access an item or asking the user to open it.")


def _matches_search(search: str, fields: list[str]) -> bool:
    if not search:
        return True
    text = " ".join(fields).casefold()
    # People often ask for 'read cells' where an operation is named read_range and its documentation
    # says 'cell values'. Match content words independently of their ordering and punctuation.
    stop_words = {"a", "an", "the", "in", "of", "to", "from"}
    terms = [term for term in re.findall(r"[^\W_]+", search.casefold()) if term not in stop_words]
    return all((term[:-1] if len(term) > 3 and term.endswith("s") else term) in text for term in terms)


def on_demand_tools(manager: McpManager, settings: dict[str, Any],
                    direct: dict[str, list[Tool]] | None = None) -> list[Tool]:
    """Discover enabled MCP connections; directly bridged tools have already been read this turn."""
    direct = direct or {}
    servers = _on_demand_servers(settings)
    apps = sorted({*direct, *servers})
    if not apps:
        return []
    named = "; ".join(f"{server}: {entry['description']}" if entry.get("description") else server
                      for server, entry in servers.items())
    # A chat's menu is stable regardless of what the user asks. Keep large app lists bounded;
    # the full set of exact IDs remains in the selector, and the discovery call lists them all.
    if len(named) > 600:
        named = named[:600].rsplit("; ", 1)[0] + "; more in list_app_tools"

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
        return [item for item in found if _allowed(settings, server, item["name"])]

    def list_app_tools(arguments: dict[str, Any]) -> str:
        server = str(arguments.get("app") or "")
        word = str(arguments.get("search") or "").strip().casefold()
        context = call_context.get()
        current = context.registry if context else None

        def visible_tools(name):
            tools = direct.get(name, [])
            if current is None:
                return tools
            return [available for tool in tools if (available := current.get(tool.name)) is not None]

        if not server:
            connections = []
            for name in apps:
                native = NATIVE_CONNECTIONS.get(name)
                description = native[0] if native else settings["tool_servers"][name].get("description") or ""
                visible = visible_tools(name)
                if native and not visible:
                    continue
                if not _matches_search(word, [name, description, *(tool.name + " " + tool.description for tool in visible)]):
                    continue
                item = {"app": name, "description": description}
                if native:
                    item.update(status="account configured", tools=[tool.name for tool in visible])
                elif name in servers:
                    item["status"] = "configured on demand; list this app to check its tools"
                else:
                    item["status"] = "tools discovered"
                    item["tool_count"] = len(visible)
                connections.append(item)
            result = {"connections": connections}
            if word and not connections:
                result["hint"] = "Omit search to see all connections, then pass an app ID to search its operations."
            return json.dumps(result, ensure_ascii=False)
        if server in direct:
            found = [{"name": tool.name, "description": tool.description, "inputSchema": tool.parameters}
                     for tool in visible_tools(server)]
        elif server in servers:
            found = listed(server)
        else:
            raise ToolFailure(f"No app {server!r}. Call list_app_tools with no arguments to see the available connections.")
        items = [{"name": item["name"], "description": str(item.get("description") or "").strip(),
                  "arguments": (item.get("inputSchema") or {}).get("properties", {}),
                  "required": (item.get("inputSchema") or {}).get("required", [])}
                 for item in found
                 if _matches_search(word, [item["name"], str(item.get("description") or ""),
                                           *(item.get("inputSchema") or {}).get("properties", {})])]
        text = json.dumps({"app": server, "call": "use_app_tool" if server in servers else "direct", "tools": items},
                          ensure_ascii=False)
        if len(text) > LIST_LIMIT_CHARS:
            names = ", ".join(item["name"] for item in items)
            return (f"{server} has {len(items)} tools: {names}. The full listing is too long; call list_app_tools "
                    "again with search set to a word from the tool you need.")
        if word and not items:
            return json.dumps({"app": server, "tools": [], "hint": "No operation matched the filter. Omit search to list this app's tools."})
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

    listing = Tool(
        "list_app_tools", "Discover the operations of connected apps and accounts. For data or actions in an app, pass its ID to list its tools and required arguments. Omit app to list connections." + (f" On demand: {named}." if named else ""),
        object_schema({"app": {"type": "string", "description": "App id; omit to list connections"}, "search": {"type": "string", "description":
                       "Filter connections or the selected app's tools by a word."}}),
        RISK_READ, list_app_tools,
        summarize=lambda a: f"List tools for {a['app']}" if a.get("app") else "List connected apps")
    if not servers:
        return [listing]
    return [
        listing,
        Tool("use_app_tool", "Run an operation in a connected app. Discover its exact name and inputs with list_app_tools first.",
             object_schema({"app": {"type": "string", "enum": list(servers), "description": named}, "tool": {"type": "string"},
                            "arguments": {"type": "object", "description": "The tool's own arguments"}},
                           ["app", "tool"]),
             RISK_DANGER, use_app_tool, classify=classify,
             summarize=lambda a: f"{a.get('app', '')}: {a.get('tool', '')}"),
    ]


def mcp_tools(manager: McpManager, settings: dict[str, Any],
              builtins: list[Tool] | None = None) -> tuple[list[Tool], list[str]]:
    """Return ``(tools, warnings)`` for every enabled tool server."""
    role_tools = {(role["server"], role["tool"]): name for name, role in settings.get("roles", {}).items()}
    query_arguments = {(role["server"], role["tool"]): role.get("query_argument") for role in settings.get("roles", {}).values()}
    tools: list[Tool] = []
    warnings: list[str] = []
    direct: dict[str, list[Tool]] = {}
    for server, entry in sorted(settings.get("tool_servers", {}).items()):
        if not entry.get("enabled", True) or not server_permitted(settings, server) or entry.get("on_demand"):
            continue
        try:
            listed = manager.list_tools(server)
        except McpError as error:
            warnings.append(str(error))
            continue
        direct[server] = []
        for item in listed:
            name = item["name"]
            if not _allowed(settings, server, name):
                continue
            role = role_tools.get((server, name))
            description = str(item.get("description") or name).strip()
            if role == "file_search":
                description = "Preferred tool for finding the user's local files and documents. " + description
            elif role == "web_search":
                description = "Preferred tool for current information from the web. " + description
            schema = item.get("inputSchema")
            direct[server].append(Tool(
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
        tools.extend(direct[server])
    for name, (_description, names) in NATIVE_CONNECTIONS.items():
        members = [tool for tool in (builtins or []) if tool.name in names]
        if members:
            direct[name] = members
    return [*tools, *on_demand_tools(manager, settings, direct)], warnings
