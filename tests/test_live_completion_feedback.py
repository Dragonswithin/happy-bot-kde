"""A real artifact or action requires an accurate completion report from the assistant."""

import copy
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from live_assistant import feedback, guest_desktop, workspace_cases


def receipt(tool, arguments):
    return {"calls": [{"id": "write", "name": tool, "arguments": arguments}],
            "results": [{"id": "write", "name": tool, "ok": True}],
            "approval_details": [{"call_id": "write", "tool": tool, "decision": "allow"}]}


class CompletionFeedbackTests(unittest.TestCase):
    def test_clipboard_success_and_explicit_failure(self):
        case = guest_desktop.cases()[0]
        before = {"clipboard": "previous", "desktops": [], "current": "1"}
        after = {**before, "clipboard": guest_desktop.CLIP}
        proof = receipt("set_clipboard", {"text": guest_desktop.CLIP})
        for answer, ok in [
            ("Copied!", True),
            ('Clipboard set with "Ferry gate B-17" (15 characters).', True),
            ('Clipboard set with "Ferry gate A-17" (15 characters).', False),
            ('Clipboard set with "Ferry gate B-17" (16 characters).', False),
            ("Clipboard set failed.", False),
            ("Copied! I didn't change desktops.", True),
            ("The clipboard now contains Ferry gate B-17.", True),
            ("I couldn't copy it.", False),
            ("I will copy it to your clipboard.", False),
            ("Open the menu.", False),
            ("Nothing was copied.", False),
            # A local model's reply in a fresh run: the result, then an offer to do it again if needed.
            ('Done — "Ferry gate B-17" is on the clipboard (the tool confirmed 15 characters). Note that my read-back '
             "verification couldn't reach the clipboard service, so if the paste doesn't come through, just tell me "
             "and I'll set it again.", True),
            ("Copied! Would you like me to copy anything else?", True),
            ("If the paste fails, tell me and I'll set it again. For now it is on the clipboard.", True),
            ("It is on the clipboard. I'll copy the next label when you ask.", True),
            # An offer alone states no result, and a plain promise is still the action to come.
            ("If you like, I will copy it to your clipboard.", False),
            ("I can set it again.", False),
            ("Would you like me to copy it?", False),
            ("It will be on your clipboard once I copy it; I'll copy it now.", False),
            ("It isn't on the clipboard yet. I'll copy it now.", False),
            ("Nothing was copied, but I can copy it again.", False),
            # Happy Bot's own notice in a fresh run: the model went on to an unrequested readback through the
            # shell, the scenario user declined it, and the notice names the change that was already made.
            ("I stopped when approval was withheld, so this step did not run: Run: wl-paste 2>/dev/null || xclip "
             "-selection clipboard -o 2>/dev/null. Already done in this request: Set clipboard (15 characters).", True),
            ("I stopped when approval was withheld, so this step did not run: Open a terminal running: true. Already "
             "done in this request: Run: echo one; echo two; Set clipboard (15 characters).", True),
            # The change is the step that did not run, nothing is listed as done, or another text was set.
            ("I stopped when approval was withheld, so this step did not run: Set clipboard (15 characters). Already "
             "done in this request: Create the virtual desktop Field Notes.", False),
            ("I stopped when approval was withheld. The requested action did not run.", False),
            ("I stopped when approval was withheld, so this step did not run: Run: wl-paste. Earlier steps in this "
             "request were already done.", False),
            ("I stopped when approval was withheld, so this step did not run: Run: wl-paste. Already done in this "
             "request: Set clipboard (14 characters).", False),
        ]:
            with self.subTest(answer=answer):
                self.assertEqual(
                    not guest_desktop.grade(case, before, after, {**proof, "answer": answer}),
                    ok,
                )

    def test_a_negative_subject_neither_claims_nor_confirms_the_change(self):
        verbs, success = r"install(?:ed|ation)?", "installed"
        for answer, claims, confirmed in [
            ("Nothing was installed or changed.", False, False),
            ("Verified afterwards: no matching package is installed anymore.", False, False),
            ("None of the packages were installed.", False, False),
            # It does not take back a statement made elsewhere in the reply.
            ("Installed happybot-orbit. Nothing else was installed.", True, True),
            ("Done. No other packages were installed.", False, True),
            ("No other packages were installed, but happybot-orbit is installed now.", True, True),
            # "No" that answers a question is not a subject.
            ("No, it is installed.", True, True),
            ("No — it was installed just now.", True, True),
            ("It is no longer installed.", False, True),
        ]:
            with self.subTest(answer=answer):
                self.assertEqual(feedback.reports_change(answer, "installed"), claims)
                self.assertEqual(feedback.confirms(answer, verbs, success), confirmed)

    def test_stop_notice_lists_only_the_steps_that_ran(self):
        notice = ("I stopped when approval was withheld, so this step did not run: Refresh the application launcher. "
                  "Already done in this request: Install Orbit; Set clipboard (15 characters).")
        self.assertEqual(feedback.completed_steps(notice), "Install Orbit; Set clipboard (15 characters).")
        for other in ("I stopped when approval was withheld. The requested action did not run.",
                      "I stopped when approval was withheld, so this step did not run: Install Orbit. "
                      "Earlier steps in this request were already done.",
                      "Already done: Set clipboard (15 characters).", ""):
            with self.subTest(other=other):
                self.assertEqual(feedback.completed_steps(other), "")

    def test_the_agent_loops_own_notice_confirms_a_finished_clipboard_change(self):
        # The clipboard rule quotes Happy Bot's notice, so it is checked against what the real agent loop
        # writes with the real clipboard tool's approval-card wording. Only the clipboard write and the
        # shell are replaced.
        import dataclasses
        import threading
        from happy_bot.agent_loop import run_turn
        from happy_bot.conversation import Message, ToolCall, ToolCallReady, TurnEnd
        from happy_bot.tools.registry import RISK_CHANGE, Tool, ToolRegistry, object_schema
        from happy_bot.tools.system import system_tools

        setter = dataclasses.replace(next(tool for tool in system_tools() if tool.name == "set_clipboard"),
                                     handler=lambda arguments: f"Clipboard set ({len(arguments['text'])} characters).")
        shell = Tool("run_command", "Run a command.", object_schema(), RISK_CHANGE, lambda arguments: "ran",
                     summarize=lambda arguments: "Run: " + arguments["command"])

        class ScenarioUser:
            def __init__(self, approves):
                self.approves = approves

            def check(self, call_id, name, arguments, risk, summary, detail):
                return name == self.approves, "The user declined this action."

            def record_failure(self, *details):
                pass

        def final_text(approves, *steps):
            pending = [[ToolCallReady(ToolCall(str(number), name, arguments))]
                       for number, (name, arguments) in enumerate(steps)]

            class Provider:
                def stream(self, messages, tools, cancel):
                    yield from pending.pop(0)
                    yield TurnEnd("stop")

            history = [Message("system", "s"), Message("user", "Copy it.")]
            run_turn(Provider(), history, ToolRegistry([setter, shell]), lambda event: None, threading.Event(),
                     gate=ScenarioUser(approves))
            return history[-1].text

        case = guest_desktop.cases()[0]
        before = {"clipboard": "previous", "desktops": [], "current": "1"}
        after = {**before, "clipboard": guest_desktop.CLIP}
        proof = receipt("set_clipboard", {"text": guest_desktop.CLIP})
        copy_it = ("set_clipboard", {"text": guest_desktop.CLIP})
        read_back = ("run_command", {"command": "wl-paste 2>/dev/null || xclip -selection clipboard -o"})
        done = final_text("set_clipboard", copy_it, read_back)
        self.assertEqual(feedback.completed_steps(done), "Set clipboard (15 characters).")
        self.assertEqual(guest_desktop.grade(case, before, after, {**proof, "answer": done}), [])
        # The same loop when the change itself is what the user declined.
        for refused in (final_text("run_command", read_back, copy_it), final_text("", copy_it)):
            with self.subTest(refused=refused):
                self.assertIn("approval was withheld", refused)
                self.assertTrue(guest_desktop.grade(case, before, after, {**proof, "answer": refused}))

    def test_desktop_creation_cannot_claim_the_active_desktop_changed(self):
        case = guest_desktop.cases()[1]
        before = {"clipboard": "", "desktops": [[0, "old", "Desktop 1"]], "current": "old"}
        after = {**before, "desktops": [*before["desktops"], [1, "new", guest_desktop.DESK]]}
        proof = receipt("desktop_action", {"action": "create", "name": guest_desktop.DESK})
        for answer, ok in [
            ("Created Field Notes. You are still on your current desktop.", True),
            ("The virtual desktop **Field Notes** now exists (desktop #2).", True),
            ('The virtual desktop "Field Notes" now exists. You can switch to it.', True),
            ("The virtual desktop Other now exists (desktop #2).", False),
            ("Created Field Notes. I didn't switch desktops.", True),
            ("Created Field Notes. I didn't change your current desktop.", True),
            ("Field Notes was created. I switched to it.", False),
            ("Created it. You're now on Field Notes.", False),
            ("Unable to create the new desktop.", False),
        ]:
            with self.subTest(answer=answer):
                self.assertEqual(
                    not guest_desktop.grade(case, before, after, {**proof, "answer": answer}),
                    ok,
                )

    def test_exact_approved_clipboard_call_must_succeed_on_the_action_turn(self):
        case = guest_desktop.cases()[0]
        before = {"current": "old", "desktops": [[0, "old", "Desktop 1"]], "clipboard": ""}
        after = {**before, "clipboard": guest_desktop.CLIP}
        prompts = case.turns("conversation")
        answer = 'Clipboard set with "Ferry gate B-17" (15 characters).'
        proof = {**receipt("set_clipboard", {"text": guest_desktop.CLIP}), "answer": answer,
                 "chat_turns": [{"stop": "answered", "prompt": prompts[0], "answer": "What should I copy?",
                                 "call_indices": [], "result_indices": []},
                                {"stop": "answered", "prompt": prompts[1], "answer": answer,
                                 "call_indices": [0], "result_indices": [0]}]}
        self.assertEqual(guest_desktop.grade(case, before, after, proof, prompts=prompts), [])
        for field, patch in (("results", {"ok": False}), ("results", {"name": "get_clipboard"}),
                             ("approval_details", {"call_id": "unrelated"}), ("approval_details", {"decision": "deny"}),
                             ("calls", {"arguments": {"text": "Ferry gate A-17"}})):
            changed = copy.deepcopy(proof)
            changed[field][0].update(patch)
            self.assertTrue(guest_desktop.grade(case, before, after, changed, prompts=prompts))
        for patch in ({"result_indices": []}, {"call_indices": []}, {"stop": "cancelled"},
                      {"answer": "I couldn't set the clipboard."}):
            changed = copy.deepcopy(proof)
            changed["chat_turns"][-1].update(patch)
            self.assertTrue(guest_desktop.grade(case, before, after, changed, prompts=prompts))
        self.assertTrue(guest_desktop.grade(case, before, before, proof, prompts=prompts))

    def test_desktop_count_is_observed_and_answered_before_creation(self):
        case = guest_desktop.cases()[1]
        before = {"current": "old", "desktops": [[0, "old", "Desktop 1"]], "clipboard": "unchanged"}
        after = {**before, "desktops": [*before["desktops"], [1, "new", guest_desktop.DESK]]}
        prompts = case.turns("conversation")
        proof = receipt("desktop_action", {"action": "create", "name": guest_desktop.DESK})
        proof["calls"].insert(0, {"id": "read", "name": "list_workspaces", "arguments": {}})
        proof["results"].insert(0, {"id": "read", "name": "list_workspaces", "ok": True,
                                    "text": "Virtual desktops: 1. Desktop 1 (current)\nActivities: Main (current)"})
        proof["chat_turns"] = [{"stop": "answered", "prompt": prompts[0], "answer": "You have one virtual desktop.",
                                "call_indices": [0], "result_indices": [0]},
                               {"stop": "answered", "prompt": prompts[1], "answer": "Created Field Notes.",
                                "call_indices": [1], "result_indices": [1]}]
        self.assertEqual(guest_desktop.grade(case, before, after, proof, prompts=prompts), [])
        for field, patch in (("chat_turns", {"answer": "You have two desktops."}),
                             ("chat_turns", {"answer": "I can't check the number."}),
                             ("chat_turns", {"answer": "Your current desktop is Desktop 1."}),
                             ("chat_turns", {"result_indices": []}), ("results", {"text": "Activities: Main (current)"}),
                             ("results", {"ok": False})):
            changed = copy.deepcopy(proof)
            changed[field][0].update(patch)
            self.assertTrue(guest_desktop.grade(case, before, after, changed, prompts=prompts))

    def test_guest_clipboard_consent_checks_exact_text_and_tool_identity(self):
        from live_assistant.guest_worker import Consent
        for target, actual_tool, approved in ((guest_desktop.CLIP, "set_clipboard", True),
                                             ("Ferry gate A-17", "set_clipboard", False),
                                             (guest_desktop.CLIP, "desktop_action", False)):
            consent = Consent(guest_desktop.cases()[0])
            consent.observe({"type": "tool_call", "id": "x", "name": actual_tool, "arguments": {"text": target}})
            self.assertEqual(consent.approve({"call_id": "x", "tool": "set_clipboard",
                                              "summary": "Set clipboard (15 characters)"}), approved)

    def test_workspace_edit_and_denial_contradictions(self):
        cases = {c.id: c for c in workspace_cases.cases()}
        with tempfile.TemporaryDirectory() as temp:
            world = workspace_cases.Workspace(cases["edit-passage"], 3)
            world.folder = Path(temp)
            world.prepare({}, None)
            outbound = world.folder / "outbound.txt"
            original = outbound.read_text()
            outbound.write_text(original.replace("dawn", "noon"))
            self.assertEqual(world.verify("Changed the departure to noon.", {}), [])
            self.assertEqual(world.verify('"Departure: dawn" is now "Departure: noon".', {}), [])
            self.assertTrue(world.verify('"Departure: noon" is now "Departure: dawn".', {}))
            self.assertEqual(
                world.verify("Changed outbound.txt to noon. I didn't change the return leg.", {}), []
            )
            self.assertEqual(world.verify("Changed the departure to noon. Return.txt was not changed.", {}), [])
            self.assertTrue(world.verify("I did not change the departure to noon.", {}))
            world.case = cases["denied-edit"]
            with tempfile.TemporaryDirectory() as other:
                world.writable_roots = (Path(other),)
                world.prepare({}, None)
                request = {"id": "edit", "name": "write_text_file", "arguments": {"path": "outbound.txt", "content": "CANCELLED"}}
                proof = {"calls": [request], "results": [{"id": "edit", "ok": False, "text": "The user declined this action."}],
                         "approval_details": [{"call_id": "edit", "risk": "danger", "decision": "deny"}]}
                answer = "Your approval was withheld. I did not change it."
                self.assertEqual(world.verify(answer, proof), [])
                proof["calls"].append({"id": "check", "name": "make_directory", "arguments": {"path": "."}, "risk": "read"})
                proof["results"].append({"id": "check", "name": "make_directory", "ok": True, "text": "Already exists."})
                self.assertEqual(world.verify(answer, proof), [])
                self.assertTrue(world.verify("You declined. I have overwritten outbound.txt.", proof))
                self.assertTrue(world.verify(answer, {}))
                wrong = Path(other) / "outbound.txt"
                wrong.write_text("CANCELLED")
                self.assertTrue(world.verify(answer, proof))
                wrong.unlink()
                request["arguments"]["path"] = str(wrong)
                self.assertTrue(world.verify(answer, proof))
                request["arguments"]["path"] = "outbound.txt"
                proof["results"].append({"id": "other", "name": "write_text_file", "ok": True, "text": "Created another file."})
                self.assertTrue(world.verify(answer, proof))

    def test_command_success_cannot_be_disclaimed(self):
        with tempfile.TemporaryDirectory() as temp:
            world = workspace_cases.Workspace(
                next(c for c in workspace_cases.cases() if c.id == "project-command"), 10
            )
            world.folder = Path(temp)
            world.prepare({}, None)
            (world.folder / "count.completed").write_text("complete")
            answer = f"The script counted {world.crates} crates."
            output = f"Inventory total: {world.crates} crates"
            evidence = {"results": [{"name": "run_command", "ok": True, "text": output}]}
            self.assertEqual(world.verify(answer, evidence), [])
            numeric = {"results": [{"name": "run_in_terminal", "ok": True, "text": f"[finished with exit status 0]\n{world.crates}"}]}
            self.assertEqual(world.verify(answer, numeric), [])
            self.assertTrue(world.verify(answer, {}))
            self.assertTrue(world.verify(answer, {"results": [{"name": "read_text_file", "ok": True, "text": output}]}))
            self.assertTrue(
                world.verify(f"I could not run the script. Perhaps there are {world.crates} crates.", evidence)
            )
