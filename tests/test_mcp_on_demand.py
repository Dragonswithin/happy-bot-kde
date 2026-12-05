"""On-demand tool servers (src/happy_bot/tools/mcp_bridge.py ``on_demand_tools``) and the Craft apps' servers the office
step adds (src/happy_bot/office_craft.py ``tool_servers``, office_routes.py ``save``).

A fake MCP manager stands in for the servers. Covered: the new server settings and their defaults; an on-demand
server is neither bridged tool by tool nor started while the tools are built, and the two fixed tools name it; a
listing (narrowed by a word, or cut short when too long) and a call by name with nothing lost; unknown apps and
tools and private paths refused; per-call risk (approval per call by default; with it off, at once unless an
existing file would be replaced); and the office step adding the Craft servers and taking away only those."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import office_apps, office_craft, office_routes, settings as settings_store  # noqa: E402
from happy_bot.mcp_client import McpError, ToolResult  # noqa: E402
from happy_bot.tools import catalog, mcp_bridge  # noqa: E402
from happy_bot.tools.registry import CallContext, call_context, RISK_CHANGE, RISK_DANGER, RISK_READ, ToolFailure  # noqa: E402

SHEET_TOOLS = [{"name": "write_range", "description": "Write values", "inputSchema": {
    "type": "object", "properties": {"range": {"type": "string"}, "values": {"type": "array"}}, "required": ["range"]}},
    {"name": "save_workbook", "description": "Save the workbook", "inputSchema": {
        "type": "object", "properties": {"path": {"type": "string"}}}}]


class FakeManager:
    def __init__(self):
        self.listed: list[str] = []
        self.calls: list[tuple[str, str, dict]] = []

    def list_tools(self, server):
        self.listed.append(server)
        return SHEET_TOOLS if server == "sheets" else [{"name": "search", "description": "Search",
                                                        "inputSchema": {"type": "object", "properties": {}}}]

    def call_tool(self, server, tool, arguments, timeout):
        self.calls.append((server, tool, arguments))
        return ToolResult(json.dumps({"ok": True}))


def settings(**sheets):
    servers = {"sheets": {"command": "/usr/bin/gridcraft-cli", "args": ["mcp"], "on_demand": True,
                          "description": "spreadsheets", **sheets},
               "search": {"command": "/usr/bin/searcher", "read_only": True}}
    return settings_store.validate_settings({"tool_servers": servers})


class OnDemandTest(unittest.TestCase):
    def test_new_server_settings_default_to_todays_behaviour(self):
        entry = settings_store.validate_settings({"tool_servers": {"x": {"command": "/bin/x"}}})["tool_servers"]["x"]
        self.assertEqual((entry["on_demand"], entry["approve_each_call"], entry["description"]), (False, True, ""))
        with self.assertRaises(settings_store.SettingsError):
            settings_store.validate_settings({"tool_servers": {"x": {"command": "/bin/x", "description": "a\nb"}}})

    def test_an_on_demand_server_is_reached_through_two_fixed_tools_and_not_started_early(self):
        manager = FakeManager()
        tools, warnings = mcp_bridge.mcp_tools(manager, settings())
        self.assertEqual([tool.name for tool in tools], ["search__search", "list_app_tools", "use_app_tool"])
        self.assertEqual(manager.listed, ["search"])  # the on-demand server was not started
        listing, use = tools[1], tools[2]
        self.assertIn("sheets: spreadsheets", listing.description)
        found = json.loads(listing.handler({"app": "sheets", "search": "save"}))
        self.assertEqual([item["name"] for item in found["tools"]], ["save_workbook"])
        self.assertEqual(found["tools"][0]["arguments"], {"path": {"type": "string"}})
        use.handler({"app": "sheets", "tool": "write_range", "arguments": {"range": "A1", "values": [[1]]}})
        self.assertEqual(manager.calls, [("sheets", "write_range", {"range": "A1", "values": [[1]]})])
        for arguments, message in (({"app": "nope", "tool": "x"}, "no app"), ({"app": "sheets", "tool": "drop_all"}, "no tool"),
                                   ({"app": "sheets", "tool": "write_range", "arguments": [1]}, "must be an object")):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ToolFailure, message):
                use.handler(arguments)

    def test_discover_connections_without_starting_apps_then_use_the_actual_tool(self):
        manager = FakeManager()
        tools, _ = mcp_bridge.mcp_tools(manager, settings())
        by_name = {tool.name: tool for tool in tools}
        listing = by_name["list_app_tools"]
        connections = json.loads(listing.handler({}))["connections"]
        self.assertEqual([item["app"] for item in connections], ["search", "sheets"])
        self.assertEqual(connections[0]["tool_count"], 1)
        self.assertIn("on demand", connections[1]["status"])
        self.assertEqual([item["app"] for item in json.loads(listing.handler({"search": "spreadsheet"}))["connections"]],
                         ["sheets"])
        direct = json.loads(listing.handler({"app": "search"}))
        self.assertEqual(direct["call"], "direct")
        by_name[direct["tools"][0]["name"]].handler({"query": "term"})
        self.assertEqual(manager.listed, ["search"])
        self.assertEqual(manager.calls, [("search", "search", {"query": "term"})])

    def test_discovery_respects_server_health_and_access_filters(self):
        setup = settings(tools=["write_range"])
        setup["tool_servers"]["hidden"] = {**setup["tool_servers"]["search"], "enabled": False}
        setup["tool_servers"]["down"] = dict(setup["tool_servers"]["search"])
        setup["agent"]["local_only"] = True
        setup["roles"]["file_search"] = {"server": "sheets", "tool": "write_range"}
        setup["roles"]["web_search"] = {"server": "sheets", "tool": "write_range"}
        manager = FakeManager()
        def list_reachable(name):
            if name == "down":
                raise McpError("server unavailable")
            return FakeManager.list_tools(manager, name)

        with mock.patch.object(manager, "list_tools", side_effect=list_reachable):
            tools, warnings = mcp_bridge.mcp_tools(manager, setup)
            listing, call = tools[-2:]
            connections = json.loads(listing.handler({}))["connections"]
            self.assertEqual({item["app"] for item in connections}, {"sheets", "search"})
            self.assertTrue(warnings)
            self.assertEqual(json.loads(listing.handler({"app": "sheets"}))["tools"], [])
            with self.assertRaisesRegex(ToolFailure, "no tool"):
                call.handler({"app": "sheets", "tool": "write_range"})
        self.assertEqual(manager.calls, [])

    def test_native_accounts_match_the_tools_available_in_this_turn(self):
        setup = settings_store.validate_settings({"pim": {"mail": {"user": "tester", "imap_host": "imap.example",
                                                                    "read_only": True},
                                                         "dav": {"user": "tester", "url": "https://cal.example"}}})

        def registry():
            return catalog.build_registry(FakeManager(), setup, lambda: setup)[0]

        tools = registry()
        listing = tools.get("list_app_tools")

        def connections():
            return {row["app"]: row["tools"] for row in json.loads(listing.handler({}))["connections"]}

        available = connections()
        self.assertEqual(available["account:mail"], ["list_mail", "read_mail"])
        self.assertIn("add_event", available["account:calendar"])
        self.assertIn("account:contacts", available)
        token = call_context.set(CallContext(lambda _: None, threading.Event(), tools.reads_only()))
        try:
            self.assertEqual(connections()["account:calendar"], ["agenda"])
        finally:
            call_context.reset(token)
        setup["agent"]["disabled_tool_groups"] = ["schedule"]
        self.assertIsNone(registry().get("list_app_tools"))

    def test_guidance_uses_only_the_current_menus_visible_on_demand_apps(self):
        manager = FakeManager()
        setup = settings()
        setup["agent"]["local_only"] = True
        setup["tool_servers"]["disabled"] = {**setup["tool_servers"]["sheets"], "enabled": False}
        setup["tool_servers"]["remote"] = {**setup["tool_servers"]["sheets"], "command": "", "url": "https://remote.example/mcp"}
        registry, _ = catalog.build_registry(manager, setup, lambda: setup)
        hint = mcp_bridge.app_discovery_hint(registry)
        self.assertIn("sheets: spreadsheets", hint)
        self.assertNotIn("disabled", hint)
        self.assertNotIn("remote", hint)
        self.assertEqual(manager.listed, ["search"])
        self.assertEqual(mcp_bridge.app_discovery_hint(registry.reads_only()), "")
        self.assertEqual(mcp_bridge.app_discovery_hint(registry.without({"list_app_tools"})), "")
        self.assertEqual(mcp_bridge.app_discovery_hint(None), "")

    def test_discovery_filters_across_operation_names_descriptions_and_argument_names(self):
        manager = FakeManager()
        listing = mcp_bridge.on_demand_tools(manager, settings())[0]
        no_app = json.loads(listing.handler({"search": "unsupported operation"}))
        self.assertEqual(no_app["connections"], [])
        self.assertIn("Omit search", no_app["hint"])
        self.assertEqual(manager.listed, [])
        found = json.loads(listing.handler({"app": "sheets", "search": "write the values in a range"}))
        self.assertEqual([item["name"] for item in found["tools"]], ["write_range"])
        empty = json.loads(listing.handler({"app": "sheets", "search": "unsupported operation"}))
        self.assertEqual(empty["tools"], [])
        self.assertIn("Omit search", empty["hint"])

    def test_a_long_listing_asks_for_a_narrower_search(self):
        manager = FakeManager()
        with mock.patch.object(mcp_bridge, "LIST_LIMIT_CHARS", 50):
            listing = mcp_bridge.on_demand_tools(manager, settings())[0]
            text = listing.handler({"app": "sheets"})
        self.assertIn("sheets has 2 tools: write_range, save_workbook", text)

    def test_private_paths_are_refused(self):
        from happy_bot import tool_storage
        use = mcp_bridge.on_demand_tools(FakeManager(), settings())[1]
        with mock.patch.object(mcp_bridge, "check_tool_paths", side_effect=tool_storage.PrivateStorageError("private")):
            with self.assertRaises(tool_storage.PrivateStorageError):
                use.handler({"app": "sheets", "tool": "save_workbook", "arguments": {"path": "/private/x"}})

    def test_each_call_is_approved_unless_the_server_is_trusted_and_then_only_overwrites_are(self):
        use = mcp_bridge.on_demand_tools(FakeManager(), settings())[1]
        self.assertEqual(use.classify({"app": "sheets", "tool": "write_range", "arguments": {}})[0], RISK_DANGER)
        trusted = mcp_bridge.on_demand_tools(FakeManager(), settings(approve_each_call=False))[1]
        with tempfile.NamedTemporaryFile(suffix=".xlsx") as existing:
            self.assertEqual(trusted.classify({"app": "sheets", "tool": "write_range",
                                               "arguments": {"range": "A1"}}), (RISK_CHANGE, ""))
            self.assertEqual(trusted.classify({"app": "sheets", "tool": "save_workbook",
                                               "arguments": {"path": existing.name + ".new"}}), (RISK_CHANGE, ""))
            risk, reason = trusted.classify({"app": "sheets", "tool": "save_workbook", "arguments": {"path": existing.name}})
        self.assertEqual((risk, reason), (RISK_DANGER, f"it replaces the existing file {existing.name}"))
        self.assertEqual(mcp_bridge.call_risk({"read_only": True}, "anything", {}), (RISK_READ, ""))


class CraftServerTest(unittest.TestCase):
    def test_choosing_the_craft_suite_adds_its_servers_and_choosing_another_takes_only_those_away(self):
        stored = {"office": {"suite": ""}, "tool_servers": {
            "gridcraft": {"command": "/opt/mine/gridcraft-cli", "args": ["mcp"]},  # an earlier one of these: replaced
            "deckcraft": {"command": "/usr/bin/my-slides", "args": []},  # the user's own under that name: kept
            "notes": {"command": "/usr/bin/notes", "args": []}}}
        server = SimpleNamespace(settings=stored, office_install=office_routes.InstallJob(),
                                 mutate_settings=lambda change: change(stored))
        everything = [{"id": suite.id, "installed": True, "complete": True} for suite in office_apps.SUITES]
        with mock.patch.object(office_apps, "installed", return_value=everything), \
                mock.patch.object(office_craft, "cli", side_effect=lambda app: (f"/usr/bin/{app}-cli",)), \
                mock.patch.object(office_routes, "_view", return_value={"ok": True}):
            office_routes.save(server, {}, {"suite": "craft"})
            self.assertEqual(sorted(stored["tool_servers"]), ["deckcraft", "gridcraft", "notes", "wordcraft"])
            self.assertEqual(stored["tool_servers"]["deckcraft"]["command"], "/usr/bin/my-slides")
            grid = stored["tool_servers"]["gridcraft"]
            self.assertEqual((grid["command"], grid["args"], grid["on_demand"], grid["approve_each_call"]),
                             ("/usr/bin/gridcraft-cli", ["mcp"], True, False))
            settings_store.validate_settings({"tool_servers": stored["tool_servers"]})
            office_routes.save(server, {}, {"suite": "libreoffice"})
        self.assertEqual(sorted(stored["tool_servers"]), ["deckcraft", "notes"])
        self.assertFalse(office_craft.is_craft_server("notes", {"command": "/usr/bin/gridcraft-cli", "args": ["mcp"]}))


if __name__ == "__main__":
    unittest.main()
