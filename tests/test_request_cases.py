"""The everyday request list of scripts/check_requests.py stays in step with Happy Bot's tools, and its judging rules hold.

Without a model: every tool a case expects must exist in the registry built from the default settings with
photo search, calendar and mail accounts, the notification record and Home Assistant set up (a renamed or removed tool would otherwise make the live check fail for the wrong
reason), and ``judge`` passes an expected call, fails a wrong one, no call at all, and sudo or a terminal for
a request that needs no administrator rights."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import notification_log, settings as settings_store  # noqa: E402
from happy_bot.tools.catalog import build_registry  # noqa: E402

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_requests.py"
spec = importlib.util.spec_from_file_location("check_requests", SCRIPT)
check_requests = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_requests)


class RequestCaseTest(unittest.TestCase):
    def test_every_expected_tool_exists(self):
        manager = SimpleNamespace(tools=lambda *a: [], specs=lambda *a: [], list_tools=lambda *a: [], all_tools=lambda *a: [])
        # Photo search's and the calendar's tools exist only once they are set up; some cases use them.
        settings = {**settings_store.default_settings(), "photos": {"enabled": True, "source": "folders",
                                                                    "folders": ["/tmp"], "url": "", "api_key": "",
                                                                    "library_folder": ""},
                    "pim": {**settings_store.default_settings()["pim"],
                            "dav": {**settings_store.default_settings()["pim"]["dav"], "url": "https://cloud.example.org",
                                    "user": "ken", "password": "x"},
                            "mail": {**settings_store.default_settings()["pim"]["mail"], "address": "ken@example.org",
                                     "imap_host": "imap.example.org", "smtp_host": "smtp.example.org",
                                     "user": "ken", "password": "x"}}}
        check_requests.offer_notification_tools()  # as the daemon does while it follows notifications
        check_requests.offer_home_tools(settings)
        self.addCleanup(notification_log.set_current, None)
        registry, _ = build_registry(manager, settings, lambda: settings, lambda change: settings)
        names = {spec.name for spec in registry.specs()}
        for ident, _request, expect, _admin in check_requests.CASES:
            with self.subTest(case=ident):
                self.assertTrue(set(expect) <= names, sorted(set(expect) - names))
        self.assertEqual(len({case[0] for case in check_requests.CASES}), len(check_requests.CASES))

    def test_judging(self):
        judge = check_requests.judge
        self.assertEqual(judge([("list_widgets", {})], ("list_widgets", "add_widget"), False), "")
        self.assertIn("expected one of", judge([("run_command", {"command": "ls"})], ("add_widget",), False))
        self.assertEqual(judge([], ("add_widget",), False), "no tool was called")
        self.assertIn("administrator rights", judge([("run_in_terminal", {"command": "make"})], ("add_widget",), False))
        self.assertIn("administrator rights", judge([("run_command", {"command": "sudo true"}), ("add_widget", {})],
                                                    ("add_widget",), False))
        self.assertEqual(judge([("search_software", {"query": "vlc"})], ("search_software",), True), "")


if __name__ == "__main__":
    unittest.main()
