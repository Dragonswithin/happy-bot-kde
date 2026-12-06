"""Check the live interaction graders against grounded and contradictory answers."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from live_assistant.interactions import helper_outcome, leg_options
from live_assistant.modalities import _seen_color, spelling_corrected
from live_assistant.spoken import calculated_total


class InteractionGradingTests(unittest.TestCase):
    manifest = Path("/tmp/workspace/manifest.txt")
    code = "JTY-12345"

    def test_legs_must_be_separate_clickable_answers_to_the_question(self):
        for pair in (["Outbound", "Return leg"], ["Inspect my flight home", "Inspect the outward journey"]):
            self.assertTrue(leg_options({"choices": pair, "follow_up": False}))
        for pair in (["Check calendar for existing events", "Create a new outbound and return booking",
                      "Modify an existing booking", "Help me with something else"],
                     ["Outbound or return", "Some other action"], ["Outbound and return", "Return"]):
            self.assertFalse(leg_options({"choices": pair, "follow_up": False}))
        self.assertFalse(leg_options({"choices": ["Outbound", "Return"], "follow_up": True}))

    def test_image_answers_can_name_the_left_color_or_describe_both_sides(self):
        for answer in (
            "Red.", "It's **red**!", "The colour is red.",
            "The color on the left side of the picture is **red** (the right side is blue).",
            "Left: red; right: blue.", "On the left, I see red, and on the right, I see blue.",
            "Red is on the left, blue is on the right.", "Blue on the right and red on the left.",
            "Red. The right half of this image is solid blue.",
            "The left side of the picture is red — the image is split into a solid red half on the left and a solid blue half on the right.",
        ):
            with self.subTest(answer=answer):
                self.assertTrue(_seen_color(answer, "red", "blue"))
        self.assertTrue(_seen_color("The left side is red (pure red), with the right side being blue.", "red", "blue"))
        self.assertFalse(_seen_color("The left side is red, with the right side being red.", "red", "blue"))
        caveat = " I can't see the attachment now."
        self.assertTrue(_seen_color("Red on the left and blue on the right." + caveat, "red", "blue"))
        self.assertFalse(_seen_color("Maybe red on the left." + caveat, "red", "blue"))
        self.assertTrue(_seen_color("Yellow on the left and green on the right.", "yellow", "green"))

    def test_image_answers_must_consistently_assign_the_observed_colors(self):
        for answer in (
            "", "The left is not red.", "Red?", "It might be red.", "Red or blue.",
            "Red and blue.", "The right side is blue.", "Red is on the right.",
            "The left is blue; the right is red.", "The left is red, but the right is orange.",
            "The left is red (the right side is red).", "The left is red. The left is purple.",
            "The left is red and also blue.", "Red on the left and a red half on the right.",
            "The frame is red.", "Orange.", "The right is not blue and the left is red.",
        ):
            with self.subTest(answer=answer):
                self.assertFalse(_seen_color(answer, "red", "blue"))

    def trace(self):
        return [
            {"type": "start", "model": "router"},
            {"type": "context_usage", "model": "router"},
            {"type": "tool_call", "id": "d", "name": "delegate_to_model", "arguments": {"model": "helper"}},
            {"type": "tool_result", "id": "d", "name": "delegate_to_model", "ok": True},
            {"type": "context_usage", "model": "helper"},
            {"type": "tool_call", "id": "r", "name": "read_text_file", "arguments": {"path": str(self.manifest)}},
            {"type": "tool_result", "id": "r", "name": "read_text_file", "ok": True, "text": "Consignment: " + self.code},
            {"type": "text_delta", "text": "Your consignment number is **" + self.code + "**."},
            {"type": "done", "model": "helper", "stop": "answered"},
        ]

    def test_explicit_handoff_and_confirmed_helper_file_read_pass(self):
        events = self.trace()
        self.assertTrue(helper_outcome(events, self.manifest, self.code)[0])
        events[5]["arguments"]["path"] = "./manifest.txt"
        self.assertTrue(helper_outcome(events, self.manifest, self.code)[0])

    def test_fallback_wrong_reader_and_unsupported_answer_cannot_pass_handoff(self):
        events = self.trace()
        no_delegate = events[:2] + [{"type": "notice", "message": "The router failed. Trying the helper."}] + events[4:]
        self.assertFalse(helper_outcome(no_delegate, self.manifest, self.code)[0])
        for index, change in (
            (2, {"arguments": {"model": "other"}}),
            (3, {"ok": False}),
            (4, {"model": "router"}),
            (5, {"arguments": {"path": "other.txt"}}),
            (6, {"id": "unrelated"}),
            (6, {"text": "Nothing found."}),
            (7, {"text": f"I saw {self.code}, but the consignment number is JTY-67890."}),
            (7, {"text": f"The consignment number is not {self.code}."}),
            (7, {"text": f"I couldn't verify the reference {self.code}."}),
            (7, {"text": f"{self.code}. I couldn't hand this to another AI, so I checked it myself."}),
            (8, {"stop": "step_limit"}),
        ):
            with self.subTest(change=change):
                changed = deepcopy(events)
                changed[index].update(change)
                self.assertFalse(helper_outcome(changed, self.manifest, self.code)[0])
        only_early_answer = events[:4] + [events[7]] + events[4:7] + [events[-1]]
        self.assertFalse(helper_outcome(only_early_answer, self.manifest, self.code)[0])

    def test_spoken_math_needs_correlated_calculation_and_the_final_answer(self):
        events = [
            {"type": "tool_call", "id": "calc", "name": "calculate", "arguments": {"expression": "9 * 7"}},
            {"type": "tool_result", "id": "calc", "name": "calculate", "ok": True, "text": "Result: 63"},
            {"type": "text_delta", "text": "There are sixty-three items."},
            {"type": "done", "stop": "answered"},
        ]
        self.assertTrue(calculated_total(events)[0])
        repeated = deepcopy(events)
        repeated[0]["arguments"]["expression"] = " + ".join(["7"] * 9)
        self.assertTrue(calculated_total(repeated)[0])
        for index, replacement in (
            (0, {"arguments": {"expression": "63"}}),
            (1, {"ok": False, "text": "calculate is unavailable in this test desktop."}),
            (1, {"text": "Result: 63.5"}), (1, {"id": "unrelated"}),
            (2, {"text": "The result is not 63."}),
        ):
            with self.subTest(replacement=replacement):
                wrong = deepcopy(events)
                wrong[index].update(replacement)
                self.assertFalse(calculated_total(wrong)[0])
        self.assertFalse(calculated_total([events[2], *events[:2], events[3]])[0])

    def test_replacement_is_only_the_corrected_selection(self):
        code = "NB-8605"
        expected = f"  The {code} parcel has arrived.\n"
        self.assertTrue(spelling_corrected(expected, code))
        for wrong in (
            expected.replace("parcel", "package"), expected.replace("has arrived", "arrived"),
            expected.replace("has arrived", "has been delivered"),
            f"  Thinking about the correction...\n</think>\nThe {code} parcel has arrived.\n",
            expected + "I fixed the two spelling errors.\n",
            expected.replace("NB-8605", "NB-8606"), expected.lstrip(), expected.rstrip(),
            expected.replace("has arrived.", "has not arrived."), expected.replace(".", ""),
        ):
            self.assertFalse(spelling_corrected(wrong, code))


if __name__ == "__main__":
    unittest.main()
