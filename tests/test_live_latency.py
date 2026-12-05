"""Timing boundaries for streamed chat, interactions, and the nonstreaming rewrite endpoint."""
import json
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]
import isolation  # noqa: F401
from live_assistant import engine, engine_worker, latency, modalities, runner, trip_grading


class LatencyTests(unittest.TestCase):
    def test_partial_capture_preserves_public_replies_and_supplied_prompts_only(self):
        records = [
            {"type": "ask_started", "prompt": "First fixture question", "seconds": 0},
            {"type": "fixture_mail_draft", "text": "Unsupported appointment date"},
            {"type": "text_delta", "text": "First answer", "source_check": "corrected", "seconds": 3},
            {"type": "done", "stop": "answered", "seconds": 4},
            {"type": "ask_started", "prompt": "A follow-up", "seconds": 0},
            {"type": "thinking", "text": "HIDDEN", "seconds": 1},
            {"type": "text_delta", "text": "So far", "echo": "HIDDEN", "seconds": 2},
        ]
        private_pipe = io.StringIO()
        with contextlib.redirect_stderr(private_pipe):
            for event in records:
                engine_worker.report_public_event(event)
        self.assertNotIn("HIDDEN", private_pipe.getvalue())
        evidence = engine._interrupted_evidence(private_pipe.getvalue(), engine.ModelOffers())
        first, unfinished = evidence["chat_turns"]
        self.assertEqual((first["prompt"], first["answer"]), ("First fixture question", "First answer"))
        self.assertEqual((first["source_check"], first["corrected_drafts"]),
                         ("corrected", ["Unsupported appointment date"]))
        self.assertEqual((unfinished["prompt"], unfinished["partial_text"], unfinished["stop"]),
                         ("A follow-up", "So far", "incomplete"))
        self.assertNotIn("answer", unfinished)
        cancelled = engine_worker._evidence(records + [{"type": "done", "stop": "cancelled", "seconds": 3}])
        self.assertEqual(cancelled["chat_turns"][-1]["partial_text"], "So far")
        self.assertNotIn("answer", cancelled["chat_turns"][-1])

    def test_confirmed_attachment_fields_survive_the_tool_excerpt_and_reused_call_ids(self):
        field = "Pickup time: 07:35"
        pdf = "Mail body " + "x" * 620 + "\n\nAttachment 2: confirmed-itinerary.pdf\n" + field
        def read(message, text):
            return [{"type": "ask_started", "prompt": "Read the booking"},
                    {"type": "tool_call", "name": "read_mail", "id": "same", "arguments": {"id": message}},
                    {"type": "tool_result", "name": "read_mail", "id": "same", "ok": True, "text": text},
                    {"type": "done", "stop": "answered"}]
        events = read("all:63", pdf) + read("all:62", "Decoy")
        evidence = engine_worker._evidence(events, profile="services")
        self.assertEqual([t["call_indices"] for t in evidence["chat_turns"]], [[0], [1]])
        self.assertEqual([t["result_indices"] for t in evidence["chat_turns"]], [[0], [1]])
        self.assertTrue(trip_grading.confirmed_pdf(evidence, [field]))
        decoy = engine_worker._evidence(read("all:63", "No attachment") + read("all:62", pdf), profile="services")
        self.assertFalse(trip_grading.confirmed_pdf(decoy, [field]))

    def test_nonstreaming_rewrite_measures_only_the_endpoint_call(self):
        case = next(case for case in modalities.cases() if case.id == "selection-spelling")
        order = []
        def clock():
            order.append("clock")
            return 123 if len(order) == 1 else 124.25
        def rewrite(_server, path, request):
            order.append(path)
            text = request["text"].replace("parcell", "parcel").replace("arived", "arrived")
            return {"replaces": True, "text": text, "model": "fixture"}
        with patch.object(modalities.time, "monotonic", side_effect=clock), patch.object(modalities, "_post", side_effect=rewrite):
            result = modalities.exercise(case, "clear", "", 42, None, None)
        self.assertEqual(order, ["clock", "/selection/rewrite", "clock"])
        self.assertEqual(result["rewrite_response_seconds"], 1.25)
        self.assertNotIn("first_response_seconds", result)

    def test_each_ask_has_its_own_clock_and_visible_text_can_precede_the_answer(self):
        records = [
            {"type": "ask_started"}, {"type": "start", "model": "router", "tools": []},
            {"type": "thinking", "seconds": 0.5}, {"type": "text_delta", "text": " ", "seconds": 1},
            {"type": "text_delta", "text": "Looking.", "seconds": 2},
            {"type": "text_delta", "text": "Found it.", "seconds": 15},
            {"type": "done", "model": "helper", "stop": "answered", "seconds": 16},
            {"type": "ask_started"}, {"type": "text_delta", "text": "Sunday", "seconds": 4},
            {"type": "done", "model": "router", "stop": "answered", "seconds": 5},
        ]
        turns = engine_worker._evidence(records)["chat_turns"]
        self.assertEqual([(t["first_text_seconds"], t["stop"], t["end_seconds"]) for t in turns],
                         [(2, "answered", 16), (4, "answered", 5)])

    def test_partial_diagnostics_retain_each_turn_and_interaction_without_counting_cards_as_text(self):
        events = [
            {"type": "ask_started"}, {"type": "text_delta", "text": "[first response]", "seconds": 3},
            {"type": "done", "stop": "answered", "seconds": 6}, {"type": "ask_started"},
            {"type": "tool_result", "id": "choice", "name": "ask_user", "ok": True, "seconds": 2,
             "card": {"kind": "choices"}},
            {"type": "done", "stop": "answered", "seconds": 3}, {"type": "ask_started"},
            {"type": "approval_required", "id": "a", "seconds": 4},
            {"type": "done", "stop": "cancelled", "seconds": 5}, {"type": "ask_started"},
        ]
        evidence = engine._interrupted_evidence("\n".join("HB-LIVE " + json.dumps(e) for e in events), engine.ModelOffers())
        turns = evidence["chat_turns"]
        self.assertEqual([(t.get("interaction"), t.get("first_interaction_seconds")) for t in turns],
                         [(None, None), ("choices", 2), ("approval", 4), (None, None)])
        self.assertEqual(list(latency.samples({"evidence": evidence}, "partial")),
                         [("chat_text", 3, False), ("interactive_without_text", None, False),
                          ("cancelled_without_text", None, False), ("unmeasured", None, False)])

    def test_report_separates_endpoints_and_handles_legacy_rows_and_routed_helpers(self):
        records = {
            "selection-spelling": {"first_response_seconds": 80, "evidence": {"entrypoint": "/selection/rewrite"}},
            "selection-shorten": {"rewrite_response_seconds": 12, "evidence": {"entrypoint": "/selection/rewrite"}},
            "legacy": {"first_response_seconds": 8, "evidence": {"finished_model": "helper"}},
            "multi": {"evidence": {"chat_turns": [{"first_text_seconds": 0}, {"first_text_seconds": 4}],
                                   "models": ["router", "helper"], "finished_model": "helper"}},
            "old-card": {"evidence": {"cards": [{"kind": "choices"}], "first_text_seconds": None}},
            "no-answer": {"evidence": {"first_text_seconds": None, "answer": ""}},
        }
        jobs = [(name, "conversation", runner.ROUTED) for name in records]
        manifest = {"jobs": jobs, "scope": "filtered", "seed": 1, "source": {"revision": "test"},
                    "inventory": {"tasks": len(records), "errors": [], "unmapped": []}}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "rows").mkdir()
            for job in jobs:
                runner.save(folder / "rows" / (runner._rowid(job) + ".json"), {
                    "status": "failed" if job[0] == "no-answer" else "passed", "profile": "desktop", **records[job[0]]})
            summary = runner.summarize(folder, manifest)
            self.assertEqual(set(summary["response_timing"]), {runner.ROUTED})
            data = summary["response_timing"][runner.ROUTED]["conversation"]
            self.assertEqual(data["counts"], {"chat_text": 3, "interactive_without_text": 1, "no_text": 1, "rewrite_response": 2})
            self.assertEqual(data["chat_text_seconds_median"], 4)
            self.assertEqual(data["rewrite_response_seconds_median"], 46)
            self.assertEqual(data["legacy_case_samples"], 4)
            runner.write_report(folder, summary, manifest)
            text = (folder / "report.md").read_text()
            self.assertIn("4s (3) | 46s (2)", text)
            self.assertIn("4 older case records", text)
