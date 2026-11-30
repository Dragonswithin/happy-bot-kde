"""Tests for one-press search setup: the built-in file-index server, the choices offered, and using one.

``file_index_server`` is driven through its JSON-RPC ``handle`` with the index programs replaced by
fakes. ``search_choices`` runs with discovery, program lookups and the SearXNG probe faked, so no
server starts and no port is probed. ``search_setup.use`` runs against a stand-in daemon whose
``replace_settings`` validates with the real settings schema; the first start and the test search
are faked, so nothing is downloaded and the user's settings are never touched.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import file_index_server, search_choices, search_setup  # noqa: E402
from happy_bot.mcp_client import McpError, ToolResult  # noqa: E402
from happy_bot.settings import default_settings, validate_settings  # noqa: E402

HOME = "/home/someone"


class FileIndexServerTests(unittest.TestCase):
    def call(self, index: str, arguments: dict[str, Any]) -> dict[str, Any]:
        message = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "find_files", "arguments": arguments}}
        return file_index_server.handle(message, index)["result"]

    def test_lists_one_tool_and_ignores_notifications(self) -> None:
        listed = file_index_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, "kde")
        self.assertEqual([tool["name"] for tool in listed["result"]["tools"]], ["find_files"])
        self.assertIsNone(file_index_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, "kde"))

    def test_results_stay_in_home_skip_hidden_and_rank_whole_names_first(self) -> None:
        found = [f"{HOME}/Documents/old/tax-notes.txt", "/usr/share/doc/tax.txt", f"{HOME}/.cache/tax.bin",
                 f"{HOME}/node_modules/tax/index.js", f"{HOME}/Documents/tax return 2025.pdf"]
        with mock.patch.object(file_index_server.shutil, "which", return_value="/usr/bin/plocate"), \
                mock.patch.object(file_index_server, "_lines", return_value=found), \
                mock.patch.object(file_index_server.Path, "home", return_value=Path(HOME)):
            result = self.call("locate", {"query": "tax return", "limit": 5})
        paths = [item["path"] for item in json.loads(result["content"][0]["text"])["results"]]
        self.assertEqual(paths, [f"{HOME}/Documents/tax return 2025.pdf", f"{HOME}/Documents/old/tax-notes.txt"])

    def test_the_folder_walk_finds_names_skips_hidden_and_links_and_keeps_to_its_budget(self) -> None:
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as home:
            os.makedirs(f"{home}/Documents/Taxes")
            os.makedirs(f"{home}/.cache/Taxes")
            os.makedirs(f"{home}/node_modules")
            for path in ("Documents/Taxes/Tax Return 2025.pdf", ".cache/Taxes/tax return old.pdf",
                         "node_modules/tax return.js", "Documents/notes.txt"):
                Path(home, path).write_text("x")
            os.symlink(f"{home}/Documents", f"{home}/Linked")
            found = file_index_server.find_files("folders", "tax return", 8, home)
            self.assertEqual([item["path"] for item in found], [f"{home}/Documents/Taxes/Tax Return 2025.pdf"])
            with mock.patch.object(file_index_server, "WALK_ENTRIES", 1):
                self.assertEqual(file_index_server.find_files("folders", "tax return", 8, home), [])

    def test_a_missing_index_is_a_tool_error_with_a_reason(self) -> None:
        with mock.patch.object(file_index_server.shutil, "which", return_value=None):
            result = self.call("kde", {"query": "report"})
        self.assertTrue(result["isError"])
        self.assertIn("baloosearch6", result["content"][0]["text"])


class ChoiceTests(unittest.TestCase):
    def web(self, searxng: str = "", programs: tuple[str, ...] = ("npx", "uvx"), route: str = "container",
            installed: bool = False) -> list[dict[str, Any]]:
        with mock.patch.object(search_choices.mcp_discovery, "discover_servers", return_value=[]), \
                mock.patch.object(search_choices, "local_searxng", return_value=searxng), \
                mock.patch.object(search_choices.shutil, "which", side_effect=lambda name: name if name in programs else None), \
                mock.patch("happy_bot.searxng_setup.method", return_value=route), \
                mock.patch("happy_bot.searxng_setup.state", return_value={"method": "container"} if installed else {}):
            return search_choices.choices("web_search", default_settings())

    def test_setting_up_searxng_for_the_user_is_first_and_recommended(self) -> None:
        listed = self.web()
        self.assertEqual([item["id"] for item in listed][:3], ["builtin:searxng", "suggested:searxng", "suggested:purili"])
        self.assertEqual([item["id"] for item in listed if item["recommended"]], ["builtin:searxng"])
        self.assertIn("280 MB", listed[0]["detail"])
        contact = listed[0]["inputs"][0]
        self.assertTrue(contact["optional"])  # recommended although the contact is empty
        self.assertEqual(contact["label"], "Contact (optional)")
        self.assertIn("Wikipedia and OpenStreetMap", contact["help"])
        self.assertIn("already installed", self.web(installed=True)[0]["detail"])

    def test_without_a_way_to_run_searxng_the_no_setup_search_is_recommended(self) -> None:
        listed = self.web(route="")
        self.assertFalse(listed[0]["ready"])
        self.assertIn("Podman or Docker", listed[0]["problem"])
        self.assertEqual([item["id"] for item in listed if item["recommended"]], ["suggested:purili"])

    def test_your_own_searxng_stays_a_choice_with_its_address_filled_in(self) -> None:
        listed = self.web(searxng="http://127.0.0.1:8890", programs=())
        own = next(item for item in listed if item["id"] == "suggested:searxng")
        self.assertTrue(own["ready"])  # no Node.js needed any more
        self.assertFalse(own["recommended"])
        self.assertEqual(own["inputs"][0]["value"], "http://127.0.0.1:8890")

    def test_a_missing_program_is_explained_and_not_recommended(self) -> None:
        with mock.patch.object(search_choices.feature_runtime, "installer_supported", return_value=False):
            listed = self.web(programs=())
        self.assertFalse(next(item for item in listed if item["id"] == "suggested:duckduckgo")["ready"])
        self.assertIn("Needs uv", next(item for item in listed if item["id"] == "suggested:duckduckgo")["problem"])

    def test_keyless_search_can_install_its_own_runtime(self) -> None:
        with mock.patch.object(search_choices.feature_runtime, "installer_supported", return_value=True):
            listed = self.web(programs=())
        choice = next(item for item in listed if item["id"] == "suggested:duckduckgo")
        self.assertTrue(choice["ready"])
        self.assertIn("downloads", choice["privacy"])

    def test_baloo_reports_disabled_with_a_nonzero_exit(self):
        with mock.patch.object(search_choices.shutil, "which", return_value="/usr/bin/balooctl6"), \
                mock.patch.object(search_choices.subprocess, "run") as run:
            run.return_value.returncode = 1
            run.return_value.stdout = ""
            run.return_value.stderr = "Baloo is currently disabled."
            self.assertEqual(search_choices.kde_index_state(), "off")
            self.assertEqual(run.call_args.kwargs["env"]["LC_ALL"], "C")
            run.return_value.stderr = ""
            self.assertEqual(search_choices.kde_index_state(), "missing")

    def test_kde_index_that_is_off_says_choosing_it_switches_it_on(self) -> None:
        with mock.patch.object(search_choices.mcp_discovery, "discover_servers", return_value=[]), \
                mock.patch.object(search_choices, "kde_index_state", return_value="off"), \
                mock.patch.object(search_choices, "locate_covers_home", return_value=False):
            listed = search_choices.choices("file_search", default_settings())
        self.assertEqual([item["id"] for item in listed], ["builtin:kde", "builtin:folders"])
        self.assertTrue(listed[0]["recommended"])
        self.assertIn("switches it on", listed[0]["detail"])

    def test_with_no_index_the_folder_walk_is_offered_and_recommended(self) -> None:
        with mock.patch.object(search_choices.mcp_discovery, "discover_servers", return_value=[]), \
                mock.patch.object(search_choices, "kde_index_state", return_value="missing"), \
                mock.patch.object(search_choices, "locate_covers_home", return_value=False):
            listed = search_choices.choices("file_search", default_settings())
        self.assertEqual([(item["id"], item["recommended"]) for item in listed], [("builtin:folders", True)])
        self.assertNotIn("builtin:folders", [item["id"] for item in search_choices.choices("web_search", default_settings())])


class FakeDaemon:
    """Just what ``search_setup.use`` needs from ``AssistantServer``."""

    def __init__(self) -> None:
        self.settings = validate_settings(default_settings())
        self.mcp = object()
        self.saves = 0
        self.unit_dir = Path("/nonexistent/units")

    def mutate_settings(self, mutate) -> dict[str, Any]:
        import copy
        changed = copy.deepcopy(self.settings)
        mutate(changed)
        return self.replace_settings(changed)

    def replace_settings(self, new_settings: Any) -> dict[str, Any]:
        self.settings = validate_settings(new_settings)
        self.saves += 1
        return self.settings


class UseTests(unittest.TestCase):
    def use(self, test_result: Any, choice: str = "suggested:duckduckgo", inputs: dict[str, str] | None = None):
        daemon = FakeDaemon()
        offered = {"name": "search", "inputSchema": {"properties": {"query": {"type": "string"}}}}
        def fake_test(*_: Any) -> ToolResult:
            if isinstance(test_result, Exception):
                raise test_result
            return test_result
        session = mock.Mock()
        session.list_tools.return_value = [offered]
        session.call_tool.side_effect = fake_test
        with mock.patch.object(search_setup.shutil, "which", return_value="/usr/bin/uvx"), \
                mock.patch.object(search_setup, "McpSession", return_value=session):
            return daemon, search_setup.use(daemon, "web_search", choice, inputs or {})

    def test_imported_localcontext_keeps_quick_and_semantic_search_available(self):
        candidate = mock.Mock(name="candidate")
        candidate.name = "localcontext"
        candidate.launch_id.return_value = "known"
        candidate.as_settings_entry.return_value = {"read_only": True}
        tools = ["machine_context_hybrid_search", "machine_context_search"]
        proposals = [{"role": "file_search", "config": {"tool": tool, "query_argument": "query",
                                                        "arguments": {}}} for tool in tools]
        with mock.patch.object(search_setup.mcp_discovery, "discover_servers", return_value=[candidate]), \
                mock.patch.object(search_choices, "scan_discovered", return_value={"proposals": proposals, "tools": tools}):
            _, entry, role = search_setup._found("file_search", "found:known", True)
        self.assertEqual(role["tool"], "machine_context_search")
        self.assertEqual(set(entry["tools"]), set(tools))

    def test_a_working_choice_adds_the_server_and_the_job(self) -> None:
        daemon, result = self.use(ToolResult(text="https://example.org/weather", structured=None, is_error=False))
        self.assertTrue(result["ok"], result)
        self.assertEqual(daemon.settings["roles"]["web_search"]["server"], "duckduckgo")
        self.assertEqual(daemon.settings["tool_servers"]["duckduckgo"]["args"], ["duckduckgo-mcp-server@0.7.0"])

    def test_searxng_for_me_is_set_up_then_searched_through_happy_bot(self) -> None:
        link = ToolResult(text="https://example.org/weather", structured=None, is_error=False)
        with mock.patch("happy_bot.searxng_setup.set_up", return_value="http://127.0.0.1:18000") as set_up:
            daemon, result = self.use(link, "builtin:searxng")
        self.assertTrue(result["ok"], result)
        set_up.assert_called_once_with(Path("/nonexistent/units"), contact="")
        role = daemon.settings["roles"]["web_search"]
        entry = daemon.settings["tool_servers"][role["server"]]
        self.assertEqual(entry["args"], ["web-search-serve", "--searxng", "http://127.0.0.1:18000"])
        self.assertEqual(role["tool"], "search")
        # A failed setup leaves the settings alone and says why.
        from happy_bot.feature_runtime import SetupError
        with mock.patch("happy_bot.searxng_setup.set_up", side_effect=SetupError("SearXNG did not start.")):
            daemon, result = self.use(link, "builtin:searxng")
        self.assertEqual(result, {"ok": False, "error": "SearXNG did not start."})
        self.assertNotIn("web_search", daemon.settings["roles"])
        # It is only for web search.
        self.assertFalse(search_setup.use(FakeDaemon(), "file_search", "builtin:searxng", {})["ok"])

    def test_your_own_searxng_is_searched_at_its_address(self) -> None:
        link = ToolResult(text="https://example.org/weather", structured=None, is_error=False)
        daemon, result = self.use(link, "suggested:searxng", {"SEARXNG_URL": "https://search.example.lan/"})
        self.assertTrue(result["ok"], result)
        entry = daemon.settings["tool_servers"][daemon.settings["roles"]["web_search"]["server"]]
        self.assertEqual(entry["args"], ["web-search-serve", "--searxng", "https://search.example.lan"])
        _, missing = self.use(link, "suggested:searxng", {})
        self.assertIn("SearXNG address", missing["error"])

    def test_a_failed_test_search_puts_the_settings_back(self) -> None:
        daemon, result = self.use(McpError("no network"))
        self.assertFalse(result["ok"])
        self.assertIn("no network", result["error"])
        self.assertEqual(daemon.saves, 0)
        self.assertEqual((daemon.settings["roles"], daemon.settings["tool_servers"]), ({}, {}))

    def test_empty_web_response_cannot_pass_setup(self):
        daemon, result = self.use(ToolResult(text="No results"))
        self.assertFalse(result["ok"])
        self.assertEqual(daemon.saves, 0)

    def test_reusing_connection_preserves_credentials_and_permissions(self):
        daemon = FakeDaemon()
        existing = {"url": "https://example.test/search", "headers": {"Authorization": "example"},
                    "enabled": True, "read_only": True, "tools": ["web_lookup"]}
        daemon.replace_settings({**daemon.settings, "tool_servers": {"web_search": existing}})
        before = daemon.settings["tool_servers"]
        daemon.mcp = mock.Mock()
        from fake_mcp_server import TOOLS
        daemon.mcp.list_tools.return_value = TOOLS
        daemon.mcp.call_tool.return_value = ToolResult(text="https://example.org/weather")
        used = search_setup.use(daemon, "web_search", "connected:web_search", {})
        self.assertTrue(used["ok"], used)
        self.assertEqual(daemon.settings["tool_servers"], before)
        self.assertEqual(daemon.settings["roles"]["web_search"]["tool"], "web_lookup")

    def test_a_required_key_must_be_filled_in(self) -> None:
        daemon, result = self.use(ToolResult(text="", structured=None, is_error=False), choice="suggested:brave")
        self.assertEqual(result, {"ok": False, "error": "Fill in Brave API key first."})
        self.assertEqual(daemon.saves, 0)


if __name__ == "__main__":
    unittest.main()
