"""Tests for Skynet mode's daemon side: the ``skynet_mode`` setting and the ``skynet`` gate policy.

While the setting is on, ``permissions.effective_policy`` gives ``SKYNET`` for the user's own chats, the
permission gate lets every call through without an ``approval_required`` event (no card), and each call is
still written to the action log. Turning it off returns to the saved ``approval_policy``. Programs that
borrow tools keep the saved policy (``tool_server_routes``).
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot.permissions import SKYNET, ApprovalBroker, PermissionGate, effective_policy, needs_approval  # noqa: E402
from happy_bot.settings import SettingsError, validate_settings  # noqa: E402
from happy_bot.tools.registry import RISK_CHANGE, RISK_DANGER, RISK_READ  # noqa: E402


class SkynetModeTests(unittest.TestCase):
    def test_the_setting_defaults_off_and_keeps_the_saved_policy(self) -> None:
        settings = validate_settings({"approval_policy": "changes"})
        self.assertFalse(settings["skynet_mode"])
        self.assertEqual(effective_policy(settings), "changes")
        on = validate_settings({"approval_policy": "changes", "skynet_mode": True})
        self.assertEqual(effective_policy(on), SKYNET)
        self.assertEqual(on["approval_policy"], "changes", "turning it off goes back to this")
        with self.assertRaisesRegex(SettingsError, "skynet_mode"):
            validate_settings({"skynet_mode": "yes"})
        with self.assertRaisesRegex(SettingsError, "approval_policy"):
            validate_settings({"approval_policy": SKYNET})  # not a choice of its own

    def test_nothing_asks_and_every_call_is_still_logged(self) -> None:
        for risk in (RISK_READ, RISK_CHANGE, RISK_DANGER):
            self.assertFalse(needs_approval(SKYNET, risk))
        with tempfile.TemporaryDirectory() as runtime:
            events = []
            gate = PermissionGate(SKYNET, ApprovalBroker(), events.append, threading.Event(), Path(runtime), timeout=0.1)
            self.assertEqual(gate.check("1", "trash_path", {"path": "/tmp/x"}, RISK_DANGER, "Trash x", "moves it"), (True, ""))
            self.assertEqual(events, [], "no approval card")
            logged = [json.loads(line) for line in (Path(runtime) / "actions.jsonl").read_text().splitlines()]
            self.assertEqual([(entry["tool"], entry["outcome"]) for entry in logged], [("trash_path", "ran without asking")])


if __name__ == "__main__":
    unittest.main()
