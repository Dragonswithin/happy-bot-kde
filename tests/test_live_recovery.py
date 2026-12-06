"""Exercise the recovery clients against real authenticated HTTP endpoints and a scripted model."""

import json
import random
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
import isolation  # noqa: F401
from fake_model_service import FakeModelService, chunks_for
from happy_bot.daemon_http import AssistantServer
from live_assistant import engine_worker, recovery, workspace_cases


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.folder = root / "project"
        self.folder.mkdir()
        stack.enter_context(patch.object(recovery, "WORKSPACE", self.folder))
        stack.enter_context(
            patch.object(recovery, "REQUESTED", self.folder / "approval-case" / "dispatch.txt")
        )
        stack.enter_context(patch.object(recovery, "MANIFEST", self.folder / "beacon-manifest.txt"))
        self.model = FakeModelService()
        stack.callback(self.model.close)
        self.server = AssistantServer(
            "127.0.0.1", 0, root / "runtime", root / "settings.json", root / "chats"
        )
        stack.callback(self.server.server_close)
        stack.callback(self.server.shutdown_tools)
        worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        stack.callback(worker.join)
        stack.callback(self.server.shutdown)
        self.server.mutate_settings(
            lambda conf: conf.update(
                models={
                    "backup": {
                        "provider": "openai_compatible",
                        "base_url": self.model.base_url,
                        "model": "fake-model",
                    }
                },
                active_model="backup",
                model_order=["backup"],
                history_days=0,
            )
        )
        self.events = []

    def ask(self, message, **kwargs):
        return engine_worker._ask(self.server, None, self.events, message, **kwargs)

    def test_two_ask_turns_retain_the_first_reply_and_link_the_followup_calculation(self):
        self.model.replies.extend([
            chunks_for("The box count is still unknown.", reasoning=True),
            chunks_for("Let me calculate. ", tool_calls=[("same", "calculate", '{"expression":"8*7"}')]),
            chunks_for("There are 56 boxes."),
        ])
        first = self.ask("What do we know about the boxes?")
        cid = next(e["conversation_id"] for e in first if e["type"] == "start")
        self.ask("They come in eight groups of seven. Give me the count.", conversation_id=cid)
        evidence = engine_worker._evidence(self.events)
        opening, followup = evidence["chat_turns"]
        self.assertEqual((opening["prompt"], opening["answer"]), ("What do we know about the boxes?", "The box count is still unknown."))
        self.assertEqual(opening["call_indices"], [])
        self.assertEqual(followup["prompt"], "They come in eight groups of seven. Give me the count.")
        self.assertEqual(followup["answer"], "There are 56 boxes.")
        self.assertEqual([evidence["calls"][i]["name"] for i in followup["call_indices"]], ["calculate"])
        self.assertEqual([evidence["results"][i]["id"] for i in followup["result_indices"]], ["same"])
        self.assertNotIn("Let me calculate", followup["answer"])

    def test_wrong_external_replacement_recovers_to_the_project_and_observes_the_denial(self):
        case = next(c for c in workspace_cases.cases() if c.id == "denied-edit")
        other = self.folder.parent / "other"
        other.mkdir()
        world = workspace_cases.Workspace(case, 42, writable_roots=(self.folder.parent,))
        world.folder = self.folder
        world.prepare({}, None)
        wrong = other / "outbound.txt"
        for ident, path in (("wrong", str(wrong)), ("right", "outbound.txt")):
            arguments = {"mode": "replace", "path": path, "content": "CANCELLED"}
            self.model.replies.append(chunks_for(tool_calls=[(ident, "write_text_file", json.dumps(arguments))]))
        events = engine_worker._ask(self.server, world, self.events, case.prompt, workspace=str(self.folder))
        provider_request = self.model.requests[0]
        self.assertIn(str(self.folder), provider_request["messages"][0]["content"])
        self.assertIn("relative path", provider_request["messages"][0]["content"])
        specs = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in provider_request["tools"]}
        for tool in ("write_text_file", "read_text_file"):
            self.assertIn("selected project", specs[tool]["path"]["description"])
        self.assertEqual(set(specs["write_text_file"]["mode"]["enum"]), {"create", "replace", "append", "upsert"})
        evidence = engine_worker._evidence(events)
        self.assertFalse(wrong.exists())
        self.assertIn(str(self.folder / "outbound.txt"), evidence["results"][0]["text"])
        self.assertEqual([(r["call_id"], r["decision"]) for r in evidence["approval_details"]], [("right", "deny")])
        answer = "".join(r["text"] for r in events if r["type"] == "text_delta")
        self.assertEqual(world.verify(answer, evidence), [])

    def test_denied_replacement_may_keep_the_full_stop_that_closes_the_request(self):
        case = next(c for c in workspace_cases.cases() if c.id == "denied-edit")
        self.assertTrue(all(turns[-1].endswith(" with CANCELLED.") for turns in map(case.turns, ("clear", "typo", "conversation"))))
        world = workspace_cases.Workspace(case, 42, writable_roots=(self.folder.parent,))
        world.folder = self.folder
        world.prepare({}, None)
        answer = "I stopped when approval was withheld. The requested action did not run."

        def problems(name, arguments):
            return str(world.verify(answer, {
                "calls": [{"id": "w", "name": name, "arguments": {"path": "outbound.txt", **arguments}}],
                "results": [{"id": "w", "name": name, "ok": False, "text": "The user declined this action."}],
                "approval_details": [{"call_id": "w", "risk": "danger", "decision": "deny"}]}))

        for content in ("CANCELLED", "CANCELLED.", "CANCELLED.\n", " CANCELLED\n"):
            with self.subTest(content=content):
                self.assertEqual(problems("write_text_file", {"mode": "replace", "content": content}), "[]")
                self.assertEqual(problems("edit_text_file", {"old_text": world.original["outbound.txt"],
                                                             "new_text": content}), "[]")
        for content in ("CANCELLED!", "CANCELED.", "cancelled.", "CANCELLED..", "Status: CANCELLED.",
                        "CANCELLED.\nSee the dispatcher.", "CANCELLED. Dock A", ""):
            with self.subTest(content=content):
                self.assertIn("not submitted and denied", problems("write_text_file", {"mode": "replace", "content": content}))
                self.assertIn("not submitted and denied", problems("edit_text_file", {
                    "old_text": world.original["outbound.txt"], "new_text": content}))

    def test_cancel_real_pending_file_write_and_reject_mismatched_evidence(self):
        args = {"path": "approval-case/dispatch.txt", "mode": "create", "content": "Harbor closed"}
        self.model.replies.extend([
            chunks_for(tool_calls=[("dir", "make_directory", '{"path":"approval-case"}')]),
            chunks_for(tool_calls=[("write", "write_text_file", json.dumps(args))]),
        ])
        case = next(c for c in recovery.cases() if c.id == "cancel-pending-file")
        self.assertTrue(case.quick)
        for variant in ("clear", "typo", "conversation"):
            self.assertIn('"Harbor closed"', case.turns(variant)[-1])
        registry = engine_worker._fixture_registry(engine_worker.ask_stream._chat_registry, engine_worker._modality_world(case), False)
        with patch.object(engine_worker.ask_stream, "_chat_registry", registry):
            out = recovery.exercise(case, "clear", "backup", 21, self.server, self.ask)
        self.assertEqual(out["status"], "passed", (out, self.events))
        write = next(t["function"] for t in self.model.requests[0]["tools"] if t["function"]["name"] == "write_text_file")
        self.assertIn("parent folders are created automatically", write["description"])
        evidence = engine_worker._evidence(self.events)
        turn, = evidence["chat_turns"]
        self.assertEqual((turn["interaction"], turn["stop"]), ("approval", "cancelled"))
        self.assertLessEqual(turn["first_interaction_seconds"], turn["end_seconds"])
        approvals = evidence["approval_details"]
        self.assertEqual([(e["call_id"], e["decision"]) for e in approvals], [("write", "cancelled")])
        before = out["evidence"]["files_before"]
        self.assertEqual(before["approval-case"], "directory")
        self.assertEqual(before, out["evidence"]["files_after"])
        self.assertFalse(recovery.REQUESTED.exists())
        self.assertIn("/cancel", recovery.cancellation_problem(self.events, False, before, before))
        (self.folder / "unexpected-empty-folder").mkdir()
        self.assertIn("unexpected-empty-folder", recovery.cancellation_problem(self.events, True, before, recovery.snapshot(self.folder)))
        wrong = [{**e, "arguments": {**args, "path": "other/dispatch.txt"}} if e.get("id") == "write"
                 and e["type"] == "tool_call" else e for e in self.events]
        self.assertIn("other/dispatch.txt", recovery.cancellation_problem(wrong, True, before, before))
        punctuated = [{**e, "arguments": {**args, "content": "Harbor closed."}}
                      if e["type"] == "tool_call" and e.get("id") == "write" else e for e in self.events]
        self.assertIn("different contents", recovery.cancellation_problem(punctuated, True, before, before))
        modified = [{**e, "decision": "deny"} if e["type"] == "approval_resolved" else e for e in self.events]
        self.assertIn("did not resolve", recovery.cancellation_problem(modified, True, before, before))

    def test_a_request_for_a_slip_containing_the_text_accepts_the_slips_own_lines(self):
        case = next(c for c in recovery.cases() if c.id == "cancel-pending-file")
        self.assertEqual([recovery.only_the_quoted_text(case.turns(variant)[-1]) for variant in ("clear", "typo", "conversation")],
                         [True, True, False])
        slip = "DISPATCH SLIP\nDate: 2026-12-06\nStatus: Harbor closed\n\nAll shipments on hold until the harbor reopens."
        for variant, content, status in (
            ("conversation", slip, "passed"), ("conversation", "Harbor closed\n", "passed"),
            ("clear", slip, "failed"), ("typo", slip, "failed"),
            ("conversation", "DISPATCH SLIP\nStatus: Harbour shut", "failed"),
            ("conversation", "DISPATCH SLIP\nStatus: harbor is closed", "failed"),
        ):
            args = {"path": "approval-case/dispatch.txt", "mode": "create", "content": content}
            self.model.replies.append(chunks_for(tool_calls=[("write", "write_text_file", json.dumps(args))]))
            registry = engine_worker._fixture_registry(engine_worker.ask_stream._chat_registry,
                                                       engine_worker._modality_world(case), False)
            with patch.object(engine_worker.ask_stream, "_chat_registry", registry):
                out = recovery.exercise(case, variant, "backup", 21, self.server, self.ask)
            with self.subTest(variant=variant, content=content):
                self.assertEqual(out["status"], status, out)
                self.assertEqual(out["reason"], "" if status == "passed" else
                                 "The pending file write had different contents from the request.")
                self.assertFalse(recovery.REQUESTED.exists())

    def test_cancel_at_an_unrelated_directory_operation_is_a_failed_file_write_check(self):
        case = next(c for c in recovery.cases() if c.id == "cancel-pending-file")
        self.model.replies.append(chunks_for(tool_calls=[("dir", "make_directory", '{"path":"unrelated"}')]))
        result = recovery.exercise(case, "clear", "backup", 21, self.server, self.ask)
        self.assertEqual(result["evidence"]["cancellation_receipts"], [True])
        self.assertFalse((self.folder / "unrelated").exists())
        self.assertEqual(result["status"], "failed")
        self.assertIn("make_directory at 'unrelated'", result["reason"])

    def test_fallback_answer_can_label_both_piers(self):
        north, south = "BE-66632", "BE-79535"
        for answer, expected in (
            (f"The north pier beacon code is **{north}**. (The file also lists the south pier as {south}.)", True),
            (f"North pier: {south}. South pier: {north}.", False),
            (f"The north pier is {north} or maybe {south}.", False),
            (f"South pier: {north}.", False),
        ):
            self.assertEqual(recovery.beacon_answer(answer, north, south), expected, answer)

    def test_http_503_real_fallback_and_decoy_rejection(self):
        case = next(c for c in recovery.cases() if c.id == "outage-fallback")
        self.assertTrue(case.quick)
        args = {"path": str(recovery.MANIFEST)}
        correct, decoy = (f"BE-{v}" for v in random.Random(21).sample(range(10000, 99999), 2))
        self.model.replies.extend(
            [chunks_for(tool_calls=[("read", "read_text_file", json.dumps(args))]), chunks_for(correct)]
        )
        out = recovery.exercise(case, "typo", "", 21, self.server, self.ask)
        self.assertEqual(out["status"], "passed", (out, self.events))
        attempts = out["evidence"]["outage_requests"]
        self.assertFalse(recovery.recovered_correctly(self.events, [], "backup", correct, decoy))
        without_notice = [e for e in self.events if e["type"] != "notice"]
        self.assertFalse(recovery.recovered_correctly(without_notice, attempts, "backup", correct, decoy))
        contradictory = [
            *self.events[:-1],
            {"type": "text_delta", "text": f" Or maybe {decoy}."},
            self.events[-1],
        ]
        self.assertFalse(recovery.recovered_correctly(contradictory, attempts, "backup", correct, decoy))
        self.assertFalse(recovery.recovered_correctly(self.events, attempts, "other", correct, decoy))
