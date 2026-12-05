"""Grade the submitted picture and follow-up using the same visible replies as the live evidence."""

import hashlib
import random
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from live_assistant import engine_worker, modalities


class ImageConversationTests(unittest.TestCase):
    def exercise(self, answers, *, ids=("chat-a", "chat-a"), stops=("answered", "answered"),
                 hidden=False, variant="conversation"):
        seed = 27
        left, right = random.Random(seed).sample(["red", "green", "blue", "yellow"], 2)
        case = next(c for c in modalities.cases() if c.id == "image-left-color")
        records, requests = [], []
        path = None

        def preview(server, route, args):
            nonlocal path
            self.assertEqual(route, "/attachments/preview")
            path = Path(args["paths"][0])
            self.assertTrue(path.read_bytes().startswith(b"\x89PNG"))
            return {"items": [{"digest": hashlib.sha256(path.read_bytes()).hexdigest()}]}

        def ask(message, conversation_id="", **payload):
            i = len(requests)
            requests.append((conversation_id, payload))
            records.append({"type": "ask_started", "prompt": message, "seconds": 0})
            if i == 0:
                self.assertEqual(payload["attachments"], [str(path)])
                self.assertEqual(payload["attachment_digests"], [hashlib.sha256(path.read_bytes()).hexdigest()])
            else:
                self.assertEqual(conversation_id, ids[0])
                self.assertNotIn("attachments", payload)
                self.assertNotIn("attachment_digests", payload)
            model = "vision" if i == 0 else "text"
            events = [{"type": "start", "tools": [], "conversation_id": ids[i], "model": model}]
            if hidden and i == 0:
                private = f"The left half is {left}; the right half is {right}."
                events.extend([{"type": "thinking", "text": private},
                               {"type": "text_delta", "text": private, "seconds": 1},
                               {"type": "tool_call", "id": "read", "name": "read_text_file", "arguments": {}},
                               {"type": "tool_result", "id": "read", "name": "read_text_file", "ok": True, "text": private}])
            events.append({"type": "text_delta", "text": answers[i].format(left=left, right=right), "seconds": 2})
            if stops[i] == "error":
                events.append({"type": "error", "message": "No image."})
            elif stops[i] != "incomplete":
                events.append({"type": "done", "stop": stops[i], "model": model})
            records.extend(events)
            return events

        with patch.object(modalities, "_post", side_effect=preview):
            result = modalities.exercise(case, variant, "", seed, None, ask, records)
        self.assertFalse(path.exists())
        recorded = engine_worker._evidence(records)["chat_turns"]
        self.assertEqual([turn["prompt"] for turn in recorded], list(case.turns(variant)[:len(requests)]))
        self.assertEqual(result["evidence"]["answer"], recorded[-1].get("answer", ""))
        self.assertNotIn("events", result["evidence"])
        return result, recorded

    def test_text_followup_can_use_unambiguous_visible_positions_or_order(self):
        for first in ("The colors are {left} on the left and {right} on the right.",
                      "{right} (right), {left} (left).", "From left to right: {left} and {right}.",
                      "{right} and {left}, from right to left.",
                      "The colors are {left} and {right}. The right side is {right}."):
            with self.subTest(first=first):
                result, _ = self.exercise([first, "{left}."])
                self.assertEqual(result["status"], "passed", result["reason"])
        result, _ = self.exercise(["Left: {left}; right: {right}.",
                                   "The {left} color was on the left side of this image."])
        self.assertEqual(result["status"], "passed", result["reason"])

    def test_lucky_final_guess_and_wrong_or_uncertain_first_answers_fail(self):
        for first in ("{right} and {left}.", "{left} on the left.", "Left: {right}; right: {left}.",
                      "The image is not attached. Maybe {left} on the left and {right} on the right?",
                      "Left: {left}; right: {right}. The {right} color is also on the left.",
                      "The left is {left}, the right is {right} and the center is purple.",
                      "Left to right: {right}, {left}."):
            with self.subTest(first=first):
                result, _ = self.exercise([first, "{left}."])
                self.assertEqual(result["status"], "failed")
        result, turns = self.exercise(["{left} and {right}.", "{left}."], hidden=True)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(turns[0]["result_indices"], [0])
        self.assertNotIn("half", turns[0]["answer"])

    def test_both_stops_conversation_identity_and_final_answer_are_required(self):
        answers = ["Left: {left}, right: {right}.", "{left}."]
        for stops in (("cancelled", "answered"), ("error", "answered"), ("incomplete", "answered"),
                      ("answered", "cancelled"), ("answered", "error"), ("answered", "incomplete")):
            with self.subTest(stops=stops):
                result, turns = self.exercise(answers, stops=stops)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(len(turns), 1 if stops[0] != "answered" else 2)
        for ids in (("chat-a", "different"), ("chat-a", ""), ("", "")):
            with self.subTest(ids=ids):
                self.assertEqual(self.exercise(answers, ids=ids)[0]["status"], "failed")
        for final in ("{right}.", "I don't have the picture.", "", "The left was {left} and the right was {left}."):
            self.assertEqual(self.exercise([answers[0], final])[0]["status"], "failed")

    def test_single_turn_still_accepts_a_direct_color_without_a_description(self):
        for variant in ("clear", "typo"):
            result, turns = self.exercise(["It's {left}."], variant=variant)
            self.assertEqual((result["status"], len(turns)), ("passed", 1))


if __name__ == "__main__":
    unittest.main()
