"""Boundaries between model-only tool details, a visible step receipt, and existing string tools."""

import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import isolation  # noqa: F401,E402
from test_provider_and_agent_loop import ScriptedProvider, call
from happy_bot import app_context, tool_storage
from happy_bot.agent_loop import EVENT_RESULT_CHARS, run_turn
from happy_bot.conversation import Message, TextDelta
from happy_bot.tools.registry import MAX_RESULT_CHARS, RISK_READ, Tool, ToolFailure, ToolRegistry, ToolResult, object_schema


class ToolResultTests(unittest.TestCase):
    def test_typed_results_and_failures_protect_both_audiences_and_preserve_card_input(self):
        token = tool_storage.secret_values.set(("fixture-credential",))
        self.addCleanup(tool_storage.secret_values.reset, token)
        result = ToolResult("lookup ref 123; fixture-credential password=hunter22 " + "a" * MAX_RESULT_CHARS,
                            "visible summary: fixture-credential password=hunter22 " + "b" * EVENT_RESULT_CHARS)
        for success in (True, False):
            with self.subTest(success=success):
                def read(args):
                    if not success:
                        raise ToolFailure(result)
                    return result
                card_input = []
                def make_card(text):
                    card_input.append(text)
                    return {"kind": "status"}
                registry = ToolRegistry([Tool("read", "Inspect", object_schema(), RISK_READ, read, card=make_card)])
                self.assertIs(type(registry.run("read", {})[1]), str)
                model = ScriptedProvider([call("once", "read")], [TextDelta("Finished.")])
                history, events = [Message("user", "Check it.")], []
                run_turn(model, history, registry, events.append, threading.Event(), redact=True)
                event, = [e for e in events if e["type"] == "tool_result"]
                evidence, = [m.text for m in model.seen[1] if m.role == "tool"]
                self.assertEqual((event["ok"], event["show_text"]), (success, True))
                self.assertEqual(len(event["text"]), EVENT_RESULT_CHARS)
                self.assertIn("visible summary", event["text"])
                self.assertNotIn("lookup ref", str(event))
                self.assertIn("lookup ref 123", evidence)
                self.assertIn("[result cut", evidence)
                self.assertNotIn("visible summary", evidence)
                for text in (evidence, event["text"]):
                    self.assertNotIn("fixture-credential", text)
                    self.assertNotIn("hunter22", text)
                self.assertEqual(card_input, [evidence] if success else [])
                self.assertEqual(event.get("card"), {"kind": "status"} if success else None)

    def test_private_result_policy_and_legacy_string_events(self):
        registry = ToolRegistry([
            Tool("application_read", "Read", object_schema(), RISK_READ,
                 lambda _: ToolResult("sensitive desktop contents", "Read the active document."), private=True),
            Tool("plain", "Read", object_schema(), RISK_READ, lambda _: "legacy result"),
        ])
        model = ScriptedProvider([call("1", "application_read"), call("2", "plain")], [TextDelta("Done.")])
        history, events = [Message("user", "Read both.")], []
        run_turn(model, history, registry, events.append, threading.Event(),
                 prepare=lambda messages: app_context.for_model(messages, "local", local_model=False))
        private, legacy = [e for e in events if e["type"] == "tool_result"]
        self.assertEqual((private["text"], private["show_text"]), ("Read the active document.", True))
        self.assertEqual(legacy, {"type": "tool_result", "id": "2", "name": "plain", "ok": True, "text": "legacy result"})
        model_outputs = [m.text for m in model.seen[1] if m.role == "tool"]
        self.assertEqual(model_outputs, [app_context.WITHHELD, "legacy result"])
        self.assertEqual([m.text for m in history if m.private], ["sensitive desktop contents"])

    def test_failed_precheck_shows_its_safe_receipt_without_executing_the_handler(self):
        def missing(_):
            raise ToolFailure(ToolResult("Record key RZ-74 no longer exists.", "The selected record is no longer available."))

        ran = []
        registry = ToolRegistry([Tool("record", "Find record", object_schema(), RISK_READ,
                                      lambda args: ran.append(args), precheck=missing)])
        model = ScriptedProvider([call("x", "record")], [TextDelta("Finished.")])
        events = []
        run_turn(model, [Message("user", "Find my record.")], registry, events.append, threading.Event())
        self.assertFalse(ran)
        event, = [e for e in events if e["type"] == "tool_result"]
        self.assertEqual((event["ok"], event["text"], event["show_text"]),
                         (False, "The selected record is no longer available.", True))
        self.assertIn("RZ-74", next(m.text for m in model.seen[1] if m.role == "tool"))
