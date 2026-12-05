"""End-to-end tests of ``POST /ask`` and the model endpoints.

A real ``AssistantServer`` is pointed at ``tests/fake_model_service.py`` as
its model and ``tests/fake_mcp_server.py`` as its tool server. Requests go
over HTTP and the event stream is read from the socket, so the whole path is
covered: settings, registry assembly, the agent loop, tool execution through
MCP, event streaming, conversation memory and cancellation on disconnect.
Also covers model settings validation, secret redaction, the read-only
built-in tools and the conversation store.
"""

from __future__ import annotations

import base64
import http.client
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_model_service import FakeModelService, chunks_for  # noqa: E402

from happy_bot import settings as settings_store  # noqa: E402
from happy_bot.conversations import MAX_CONVERSATIONS, ConversationStore  # noqa: E402
from happy_bot.daemon_http import AssistantServer  # noqa: E402
from happy_bot.settings import SettingsError, validate_settings  # noqa: E402
from happy_bot.tools import observe  # noqa: E402
from happy_bot.tools.registry import ToolFailure  # noqa: E402

FAKE_MCP = str(Path(__file__).resolve().parent / "fake_mcp_server.py")


def done_core(event: dict) -> dict:
    """A ``done`` event without its usage and model details, which vary by model."""
    return {key: event[key] for key in ("type", "stop", "actions") if key in event}

class AskEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.model = FakeModelService()
        self.server = AssistantServer("127.0.0.1", 0, root / "runtime", root / "config.json", root / "history")
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.server.shutdown_tools()
        self._thread.join(timeout=5)
        self.model.close()
        self._tmp.cleanup()

    def request(self, method: str, path: str, body: dict | None = None) -> http.client.HTTPResponse:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        connection.request(method, path, body=None if body is None else json.dumps(body), headers={
            "Authorization": f"Bearer {self.server.auth_token}", "Content-Type": "application/json"})
        self.addCleanup(connection.close)
        return connection.getresponse()

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        return json.loads(self.request(method, path, body).read())

    def ask(self, message: str, conversation_id: str = "", **payload) -> list[dict]:
        response = self.request("POST", "/ask", {"message": message, "conversation_id": conversation_id, **payload})
        return [json.loads(line[5:]) for line in response.read().decode().splitlines() if line.startswith("data:")]

    def configure(self, read_only: bool = False) -> None:
        reply = self.call("PUT", "/settings", {"settings": {
            "tool_servers": {"fake": {"command": sys.executable, "args": [FAKE_MCP], "read_only": read_only}},
            "roles": {"file_search": {"server": "fake", "tool": "find_files", "arguments": {"limit": 2}}},
            "models": {"m": {"provider": "openai_compatible", "base_url": self.model.base_url,
                             "model": "fake-model", "api_key": "sk-secret"}},
            "active_model": "m",
        }})
        self.assertTrue(reply["ok"], reply)

    def test_router_reuses_the_warmed_prompt_across_chat_and_tool_requests(self):
        from happy_bot import ask_stream
        from happy_bot.providers import create_provider

        self.configure()
        settings = self.call("GET", "/settings")["settings"]
        settings["models"]["larger"] = {**settings["models"]["m"], "model": "larger-model"}
        settings["models"]["m"]["chat_router"] = True
        settings.update(model_order=["m", "larger"], auto_rank_models=True)
        self.assertTrue(self.call("PUT", "/settings", {"settings": settings})["ok"])

        def prefix(request):
            # Ollama puts the first system message and tool schemas before the conversation.
            # Compare serialized values so changes in content and ordering both count.
            self.assertTrue(request["tools"])
            self.assertEqual(request["messages"][0]["role"], "system")
            return json.dumps([request["model"], request["messages"][0], request["tools"]])

        evening = datetime(2026, 12, 5, 23, 59).astimezone()
        morning = datetime(2026, 12, 6, 0, 1).astimezone()
        with mock.patch.object(ask_stream, "datetime", wraps=datetime) as clock:
            clock.now.return_value = evening
            messages, tools = ask_stream.opening_request(self.server, "m")
            router = self.server.settings["models"]["m"]
            self.model.replies.append(chunks_for("Warm."))
            list(create_provider({**router, "max_reply_tokens": 1}).stream(messages, tools, threading.Event()))
            warmed = prefix(self.model.requests[0])
            self.assertTrue(any(t["function"]["name"] == "delegate_to_model" for t in self.model.requests[0]["tools"]))

            clock.now.return_value = morning
            self.model.replies.extend([
                chunks_for(tool_calls=[("clock", "current_time", "{}")]),
                chunks_for("Here is the time."),
                chunks_for("Here is the date."),
                chunks_for("Hello from a new chat."),
            ])
            with mock.patch.object(ask_stream.app_context, "background_note", return_value="Test desktop context."):
                events = self.ask("What time is it?", buttons=True, about_window={"app": "Calendar"})
            self.assertIn("current_time", [e.get("name") for e in events if e["type"] == "tool_call"])
            chat = events[0]["conversation_id"]
            clock.now.return_value = morning.replace(minute=7)
            self.ask("And what date is it?", chat, buttons=True)
            self.ask("Hello", buttons=True, ephemeral=True)

        self.assertEqual(len(self.model.requests), 5)
        for request in self.model.requests[1:]:
            self.assertEqual(prefix(request), warmed)
        first, after_tool, followup, fresh = [request["messages"] for request in self.model.requests[1:]]
        self.assertEqual(first[1], after_tool[1])
        self.assertIn("Test desktop context.", first[1]["content"])
        self.assertIn("00:01 ", first[1]["content"])
        self.assertEqual(after_tool[-1]["role"], "tool")
        self.assertIn("00:07 ", followup[-1]["content"])
        self.assertEqual(len(fresh), 2)

    def test_repeated_call_warning_reaches_the_model_and_the_chat(self):
        self.configure()
        arguments = '{"expression":"6 * 7"}'
        for number in range(3):
            self.model.replies.append(chunks_for(tool_calls=[(f"math{number}", "calculate", arguments)]))
        self.model.replies.append(chunks_for("42."))
        self.model.replies.extend([chunks_for(tool_calls=[("again", "calculate", arguments)]), chunks_for("It is still 42.")])
        with mock.patch("happy_bot.tools.calculate.calculate", return_value="42") as calculate:
            events = self.ask("What is six times seven?")
            self.assertEqual(calculate.call_count, 2)
            warning, = [event for event in events if event.get("reason") == "repeated_call"]
            self.assertEqual((warning["id"], warning["repeat_count"], warning["ok"]), ("math2", 3, False))
            self.assertTrue(warning["show_text"])
            self.assertTrue(warning["text"])
            diagnostic, = [m["content"] for m in self.model.requests[3]["messages"] if m.get("tool_call_id") == "math2"]
            self.assertIn("repeated", diagnostic.lower())
            self.assertEqual(events[-1]["stop"], "answered")
            followup = self.ask("Check that calculation again.", events[0]["conversation_id"])
            self.assertEqual(calculate.call_count, 3)
            self.assertFalse(any(event.get("reason") == "repeated_call" for event in followup))

    @unittest.skipUnless(shutil.which("git") and shutil.which("bwrap"), "needs Git and bubblewrap")
    def test_git_status_advice_is_runnable_and_followup_reads_the_selected_project(self):
        self.configure()
        project = Path(self._tmp.name) / "lighting"
        project.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "dimmer", str(project)], check=True)
        settings = project / "lamp.conf"
        settings.write_text("level=3\n")
        subprocess.run(["git", "-C", str(project), "add", "lamp.conf"], check=True)
        settings.write_text("level=9\n")
        index = project / ".git" / "index"
        original_index = index.read_bytes()

        def quote_tool_result():
            messages = self.model.requests[-1]["messages"]
            receipt = next(m["content"] for m in reversed(messages) if m["role"] == "tool")
            yield from chunks_for(receipt)

        self.model.replies.extend([chunks_for(tool_calls=[("summary", "git_summary", "{}")]), quote_tool_result(),
                                   chunks_for(tool_calls=[("changes", "git_diff", '{"scope":"both","file":"lamp.conf"}')]),
                                   quote_tool_result()])
        events = self.ask("Check the status of my selected Git project.", workspace=str(project))
        self.assertEqual(events[-1]["stop"], "answered")
        receipt, = [e for e in events if e["type"] == "tool_result"]
        self.assertEqual((receipt["name"], receipt["ok"]), ("git_summary", True))
        answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
        self.assertTrue(receipt["show_text"])
        self.assertIn("dimmer", receipt["text"])
        self.assertNotIn("git_diff", receipt["text"])
        self.assertIn("lamp.conf", answer)
        self.assertIn("git diff --cached", answer)
        self.assertRegex(answer, r"git diff(?![ -]*--cached)\b")
        self.assertNotIn("git_diff", answer)
        conversation_id = events[0]["conversation_id"]
        saved = self.server.conversations.archive.load(conversation_id)
        self.assertEqual("".join(e["text"] for e in saved["events"] if e["type"] == "text_delta"), answer)
        self.assertEqual(self.server.conversations.get(conversation_id).history[-1].text, answer)
        followup = self.ask("Which value is staged, and which is only in the working tree?", conversation_id)
        self.assertEqual(followup[-1]["stop"], "answered")
        patch, = [e for e in followup if e["type"] == "tool_result"]
        self.assertEqual((patch["name"], patch["ok"]), ("git_diff", True))
        self.assertTrue(patch["show_text"])
        self.assertIn("lamp.conf", patch["text"])
        self.assertNotIn("+level=", patch["text"])
        raw_patch = next(m["content"] for m in self.model.requests[-1]["messages"] if m.get("tool_call_id") == "changes")
        staged, unstaged = raw_patch.split("Unstaged changes (index to working tree):")
        self.assertIn("+level=3", staged.splitlines())
        self.assertIn("+level=9", unstaged.splitlines())
        self.assertEqual([(e["name"], e["risk"]) for e in events + followup if e["type"] == "tool_call"],
                         [("git_summary", "read"), ("git_diff", "read")])
        self.assertEqual(index.read_bytes(), original_index)
        self.assertEqual(settings.read_text(), "level=9\n")

    def test_explicit_git_tool_syntax_and_shell_command_examples_stay_literal(self):
        self.configure()
        draft = ('Happy Bot tool example: `git_diff(scope="both")`. '
                 'In a terminal, use `git diff --cached` and `git diff`.')
        self.model.replies.append(chunks_for(draft))
        events = self.ask("Show me an example of Happy Bot’s git_diff tool syntax and the equivalent shell commands.")
        self.assertEqual(events[-1]["stop"], "answered")
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "text_delta"), draft)
        self.assertEqual(self.server.conversations.get(events[0]["conversation_id"]).history[-1].text, draft)

    @unittest.skipUnless(shutil.which("git") and shutil.which("bwrap"), "needs Git and bubblewrap")
    def test_requested_git_values_get_a_real_scoped_diff_after_the_model_only_reads_status(self):
        self.configure()
        project = Path(self._tmp.name) / "stage lights"
        project.mkdir()
        def git(*args):
            subprocess.run(["git", "-C", str(project), "-c", "core.hooksPath=/dev/null",
                            "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                            "-c", "commit.gpgSign=false", *args], check=True, capture_output=True)
        git("init", "-q", "-b", "lights")
        lamp, other = project / "hall.cfg", project / "spare.cfg"
        original = "brightness=6\npulses=4\nunchanged_setting=7146\n"
        lamp.write_text(original)
        other.write_text("backup_port=1\n")
        git("add", "hall.cfg", "spare.cfg")
        git("commit", "-qm", "Base values")
        staged = original.replace("brightness=6", "brightness=31")
        lamp.write_text(staged)
        git("add", "hall.cfg")
        lamp.write_text(staged.replace("pulses=4", "pulses=9"))
        index = project / ".git" / "index"
        initial_index = index.read_bytes()
        offered_instructions = "To see the new settings yourself, run git diff --cached and git diff."

        def answer_from_patch():
            receipt = next(m["content"] for m in reversed(self.model.requests[-1]["messages"]) if m["role"] == "tool")
            before, _, after = receipt.partition("Unstaged changes (index to working tree):")
            def additions(section):
                return ", ".join(line[1:] for line in section.splitlines() if line.startswith("+") and not line.startswith("+++"))
            yield from chunks_for(f"Staged: {additions(before)}. Unstaged: {additions(after)}.")

        for file, question in (
                (None, "In this projct whats the staged setting and new value, and whats still unstgaed? Give both new values."),
                ("hall.cfg", "In hall.cfg, what setting and new value are staged and which are still unstaged?")):
            with self.subTest(file=file):
                if file:
                    other.write_text("backup_port=8231\n")  # outside the requested file
                self.model.replies.clear()
                self.model.replies.extend([chunks_for(tool_calls=[("status", "git_summary", "{}")]),
                                           chunks_for(offered_instructions), answer_from_patch()])
                events = self.ask(question, workspace=str(project))
                self.assertEqual(events[-1]["stop"], "answered")
                calls = [e for e in events if e["type"] == "tool_call"]
                self.assertEqual([(c["name"], c["risk"]) for c in calls], [("git_summary", "read"), ("git_diff", "read")])
                self.assertEqual((calls[1]["origin"], calls[1]["arguments"]["scope"]), ("application", "both"))
                self.assertEqual(calls[1]["arguments"].get("file"), file)
                patch, = [e for e in events if e.get("type") == "tool_result" and e["id"] == calls[1]["id"]]
                self.assertTrue(patch["ok"], patch)
                self.assertLess(events.index(patch), next(i for i, e in enumerate(events) if e["type"] == "text_delta"))
                answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
                self.assertEqual(answer, "Staged: brightness=31. Unstaged: pulses=9.")
                conversation = events[0]["conversation_id"]
                history = self.server.conversations.get(conversation).history
                self.assertFalse(any(offered_instructions in m.text for m in history))
                archive = self.server.conversations.archive.load(conversation)
                self.assertEqual("".join(e["text"] for e in archive["events"] if e["type"] == "text_delta"), answer)
                model_patch = next(m.text for m in history if m.tool_call_id == calls[1]["id"])
                self.assertNotIn("unchanged_setting", model_patch)
                self.assertNotIn("backup_port=", model_patch)
                self.assertEqual(index.read_bytes(), initial_index)
                self.assertEqual(lamp.read_text(), "brightness=31\npulses=9\nunchanged_setting=7146\n")

        # A glob is a restriction, but git_diff accepts only one literal path. Preserve the clarification.
        clarification = "Which file in that folder should I compare?"
        self.model.replies.clear()
        self.model.replies.extend([chunks_for(tool_calls=[("filter", "git_summary", "{}")]), chunks_for(clarification)])
        events = self.ask("Which new values are staged and unstaged? Only inspect config/*.cfg.", workspace=str(project))
        self.assertEqual([e["name"] for e in events if e["type"] == "tool_call"], ["git_summary"])
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "text_delta"), clarification)

    def test_instruction_only_git_value_question_leaves_the_project_unread(self):
        self.configure()
        commands = "Use `git diff --cached` for staged changes and `git diff` for unstaged changes."
        self.model.replies.append(chunks_for(commands))
        project = Path(self._tmp.name) / "project"
        project.mkdir()
        events = self.ask("How can I check the staged and unstaged values myself? Show only the Git commands.",
                          workspace=str(project))
        self.assertEqual(events[-1]["stop"], "answered")
        self.assertFalse(any(e["type"] == "tool_call" for e in events))
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "text_delta"), commands)

    @unittest.skipUnless(shutil.which("git") and shutil.which("bwrap"), "needs Git and bubblewrap")
    def test_declining_the_git_patch_read_after_approving_status_keeps_values_unread(self):
        self.configure()
        self.server.mutate_settings(lambda settings: settings.update(approval_policy="everything"))
        project = Path(self._tmp.name) / "project"
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        lamp = project / "lamp.cfg"
        lamp.write_text("strength=126\n")
        subprocess.run(["git", "-C", str(project), "add", "lamp.cfg"], check=True)
        lamp.write_text("strength=439\n")
        self.model.replies.extend([chunks_for(tool_calls=[("status", "git_summary", "{}")]),
                                   chunks_for("Run Git yourself to see the values.")])
        payload = {"message": "Which setting and new value are staged and which are still unstaged?",
                   "workspace": str(project)}
        events = []
        with mock.patch("happy_bot.tools.developer._read_patch") as read_patch, self.request("POST", "/ask", payload) as response:
            for line in response:
                if not line.startswith(b"data:"):
                    continue
                event = json.loads(line[5:])
                events.append(event)
                if event["type"] == "approval_required":
                    decision = "allow" if event["tool"] == "git_summary" else "deny"
                    self.assertTrue(self.call("POST", "/approve", {"id": event["id"], "decision": decision})["ok"])
        read_patch.assert_not_called()
        self.assertEqual([(e["name"], e["ok"]) for e in events if e["type"] == "tool_result"],
                         [("git_summary", True), ("git_diff", False)])
        answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
        self.assertNotRegex(answer, r"126|439|Run Git yourself")

    @contextmanager
    def _package_catalog(self, target, *, inventory="tide-clock 3.0-1\n", catalog=None, remote_tools=False,
                         remote_results=None):
        from types import SimpleNamespace
        from happy_bot.tools import installed_software, software

        commands = []
        def run(command, timeout):
            commands.append(command)
            contents = catalog if catalog is not None else f"community/{target} 4.8-2\n  Lighting editor\n"
            responses = {("pacman", "-Q"): inventory, ("pacman", "-Ss", target): contents,
                         ("pacman", "-Ss", f"^{re.escape(target)}$"): contents}
            if remote_results:
                responses.update(remote_results)
            output = "" if command[:2] == ["flatpak", "list"] else responses[tuple(command)]
            return output if isinstance(output, dict) else {"ok": True, "stdout": output, "stderr": "", "returncode": 0}

        programs = {"pacman", "yay", "flatpak"} if remote_tools else {"pacman"}
        tools = SimpleNamespace(which=lambda name: name if name in programs else None)
        with mock.patch.object(software, "shutil", tools), mock.patch.object(installed_software, "shutil", tools), \
                mock.patch.object(installed_software, "installed_applications", return_value=[]), \
                mock.patch.object(installed_software, "run_command", side_effect=run), \
                mock.patch.object(software, "run_command", side_effect=run):
            yield commands

    def test_package_inspection_after_a_local_only_search_uses_the_sources_the_person_asked_about(self):
        self.configure()
        target = "ember-studio"
        local_call = json.dumps({"query": target, "installed_only": True})
        both_call = json.dumps({"query": target, "installed_only": False})

        def after_local():
            messages = self.model.requests[-1]["messages"]
            question = next(m["content"] for m in reversed(messages) if m["role"] == "user")
            receipt = next(m["content"] for m in reversed(messages) if m["role"] == "tool")
            if "available" in question and "search_software" in receipt and "installed_only" in receipt:
                yield from chunks_for(tool_calls=[("sources", "search_software", both_call)])
            elif "available" in question:
                yield from chunks_for(f"{target} is not installed; it may be available.")
            else:
                yield from chunks_for(f"{target} is not installed.")

        with self._package_catalog(target) as commands:
            for combined, question in ((True, f"Is {target} already installed or only available to install? Please just check."),
                                       (False, f"Is {target} installed? Only check local package records.")):
                with self.subTest(combined=combined):
                    commands.clear()
                    before = len(self.model.requests)
                    self.model.replies[:] = [chunks_for(tool_calls=[("local", "search_software", local_call)]), after_local()]
                    events = self.ask(question)
                    self.assertEqual(events[-1]["stop"], "answered")
                    self.assertEqual(len(self.model.requests) - before, 2)
                    calls = [e for e in events if e["type"] == "tool_call"]
                    self.assertEqual([c["arguments"] for c in calls], [json.loads(local_call)] + (
                        [json.loads(both_call)] if combined else []))
                    self.assertTrue(all((c["name"], c["risk"]) == ("search_software", "read") for c in calls))
                    self.assertFalse(any(c.get("origin") == "application" for c in calls))
                    self.assertFalse(any(e["type"] == "approval_required" for e in events))
                    receipts = [e for e in events if e["type"] == "tool_result"]
                    self.assertTrue(all(e["ok"] and e["show_text"] for e in receipts))
                    self.assertIn("Repository availability was not checked", receipts[0]["text"])
                    if combined:
                        self.assertIn("ember-studio 4.8-2 [community]", receipts[1]["text"])
                    for receipt in receipts:
                        self.assertNotRegex(receipt["text"], r"installed_only|run_in_terminal|search_software")
                    expected_commands = [["pacman", "-Q"]]
                    if combined:
                        expected_commands += [["pacman", "-Q"], ["pacman", "-Ss", target]]
                    self.assertEqual(commands, expected_commands)
                    answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
                    if combined:
                        self.assertEqual(answer, receipts[1]["text"])
                        self.assertIn("4.8-2 [community]", answer)
                    else:
                        self.assertEqual(answer, f"{target} is not installed.")
                    self.assertNotIn("may be available", answer)
                    self.assertEqual(self.server.conversations.get(events[0]["conversation_id"]).history[-1].text, answer)

    def test_complete_model_selected_package_search_returns_its_source_facts_immediately(self):
        self.configure()
        target = "ember-studio"
        question = f"Is {target} already installed or only available to install? Please just check."
        invented = "No AUR or Flatpak packages match. To install it, run sudo pacman -S ember-studio."
        empty_sources = {("yay", "-Ss", "--aur", target): "",
                         ("flatpak", "search", "--columns=name,application,remotes", target): "No matches found"}
        for args, remote_tools in (({"query": target, "installed_only": False}, False), ({"query": target}, True)):
            with self.subTest(args=args), self._package_catalog(
                    target, remote_tools=remote_tools, remote_results=empty_sources) as commands:
                before = len(self.model.requests)
                self.model.replies[:] = [chunks_for(tool_calls=[("combined", "search_software", json.dumps(args))]),
                                         chunks_for(invented)]
                events = self.ask(question)
                self.assertEqual(events[-1]["stop"], "answered")
                self.assertEqual(len(self.model.requests) - before, 1)
                call, = [e for e in events if e["type"] == "tool_call"]
                self.assertEqual((call["arguments"], call["risk"]), (args, "read"))
                self.assertNotEqual(call.get("origin"), "application")
                self.assertEqual(commands.count(["pacman", "-Ss", target]), 1)
                receipt, = [e for e in events if e["type"] == "tool_result"]
                answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
                self.assertEqual(answer, receipt["text"])
                self.assertIn("No matching installed package", answer)
                self.assertIn("ember-studio 4.8-2 [community]", answer)
                self.assertNotRegex(answer, r"sudo|pacman -S|run_in_terminal")
                conversation = self.server.conversations.get(events[0]["conversation_id"])
                tool_message = next(m for m in conversation.history if m.tool_call_id == call["id"])
                self.assertTrue(tool_message.private)
                if remote_tools:
                    self.assertNotIn("Could not check", answer)
                    self.assertRegex(answer, r"(?i)no (?:matching|exact).*AUR|AUR.*no (?:matching|matches)")
                    self.assertRegex(answer, r"(?i)no (?:matching|exact).*Flatpak|Flatpak.*no (?:matching|matches)")
                    self.assertIn("Flatpak (all configured remotes):\n  none", tool_message.text)
                    self.assertTrue(all(list(cmd) in commands for cmd in empty_sources))
                else:
                    self.assertIn("Could not check AUR", answer)
                    self.assertIn("Could not check Flatpak", answer)
                    self.assertNotRegex(answer, r"No (AUR|Flatpak)")
                    self.assertEqual(commands, [["pacman", "-Q"], ["pacman", "-Ss", target]])
                self.assertTrue(conversation.history[-1].private)
                self.assertEqual(conversation.history[-1].text, answer)
                archive = self.server.conversations.archive.load(conversation.id)
                self.assertEqual("".join(e["text"] for e in archive["events"] if e["type"] == "text_delta"), answer)

    def test_other_or_batched_package_queries_continue_through_the_model(self):
        self.configure()
        target = "ember-studio"
        comparison = f"Is {target} already installed or only available to install?"
        for question, searched, batch in (
                (comparison, "ember-editor", False),
                (f"Is {target} or ember-editor installed or available to install?", target, False),
                (comparison + " If it’s available, install it.", target, False),
                (f"How do I find {target} in the distribution repository?", target, False),
                (f"Find {target} in the distribution repository, then remove its installed copy.", target, False),
                (f"Find {target} in my Git repository.", target, False),
                ("Is it installed on this computer already? Only check.", target, False),
                (comparison, target, True)):
            with self.subTest(question=question, searched=searched, batch=batch), self._package_catalog(searched):
                before = len(self.model.requests)
                calls = [("search", "search_software", json.dumps({"query": searched}))]
                if batch:
                    calls.append(("math", "calculate", '{"expression":"2 + 3"}'))
                clarification = "Which edition would you like me to look at next?"
                self.model.replies[:] = [chunks_for(tool_calls=calls), chunks_for(clarification)]
                events = self.ask(question)
                self.assertEqual(events[-1]["stop"], "answered")
                self.assertEqual(len(self.model.requests) - before, 2)
                self.assertEqual([e["name"] for e in events if e["type"] == "tool_result"], [c[1] for c in calls])
                self.assertEqual("".join(e["text"] for e in events if e["type"] == "text_delta"), clarification)

    def test_repository_find_then_local_status_reports_each_actual_read_without_install_advice(self):
        self.configure()
        target = "tide-lamp.v2"
        question = f"Look up {target} in the distribution repositories."
        draft = f"Version 4.8-2 is available. Run sudo pacman -S {target}; would you like me to install it?"
        with self._package_catalog(target, remote_tools=True) as commands:
            before = len(self.model.requests)
            self.model.replies[:] = [chunks_for(tool_calls=[("repo", "search_software", json.dumps(
                {"query": target, "cached_distribution_only": True}))]), chunks_for(draft)]
            first = self.ask(question)
            self.assertEqual(first[-1]["stop"], "answered")
            self.assertEqual(len(self.model.requests) - before, 1)
            receipt, = [e for e in first if e["type"] == "tool_result"]
            self.assertTrue(receipt["ok"])
            first_answer = "".join(e["text"] for e in first if e["type"] == "text_delta")
            self.assertIn(target, first_answer)
            self.assertIn("4.8-2", first_answer)
            self.assertIn("community", first_answer)
            self.assertNotRegex(first_answer, r"(?i)sudo|pacman -S|run_in_terminal|like me to install")
            self.assertEqual(commands, [["pacman", "-Ss", f"^{re.escape(target)}$"]])
            commands.clear()

            conversation = first[0]["conversation_id"]
            self.model.replies[:] = [chunks_for(tool_calls=[("local", "search_software", json.dumps(
                {"query": target, "installed_only": True}))]), chunks_for("You should install a new copy.")]
            second = self.ask("Is it installed on this computer already? Only check.", conversation)
            self.assertEqual(second[-1]["stop"], "answered")
            self.assertEqual(len(self.model.requests) - before, 2)
            second_answer = "".join(e["text"] for e in second if e["type"] == "text_delta")
            self.assertRegex(second_answer.lower(), r"no matching installed package|not installed|isn.t installed")
            self.assertNotRegex(second_answer.lower(), r"should install|4\.8-2")
            self.assertEqual([c for c in commands if c[:2] != ["flatpak", "list"]], [["pacman", "-Q"]])
            self.assertEqual([(e["name"], e["risk"]) for e in first + second if e["type"] == "tool_call"],
                             [("search_software", "read"), ("search_software", "read")])
            self.assertFalse(any(e.get("origin") == "application" or e["type"] == "approval_required" for e in first + second))
            saved = self.server.conversations.archive.load(conversation)
            self.assertEqual("".join(e["text"] for e in saved["events"] if e["type"] == "text_delta"),
                             first_answer + second_answer)
            reads = [m for m in self.server.conversations.get(conversation).history if m.role == "tool"]
            self.assertEqual(len(reads), 2)
            for read in reads:
                self.assertTrue(read.private)
                self.assertNotRegex(read.text, r"run_in_terminal|sudo pacman|pacman -[SR] ")

    def test_installed_package_version_uses_only_the_local_database_without_claiming_a_repository(self):
        self.configure()
        target = "tide-lamp.v2"
        stale_draft = "The package is installed with version 2.1-4 from the pacman repository."
        for question, args in ((f"What version of {target} is installed?", {"query": target}),
                               (f"I think {target} is already installed. Check and tell me its installed version.",
                                {"query": target, "installed_only": True})):
            with self.subTest(question=question), self._package_catalog(
                    target, inventory=f"{target} 2.1-4\n", remote_tools=True) as commands:
                before = len(self.model.requests)
                self.model.replies[:] = [chunks_for(tool_calls=[("local", "search_software", json.dumps(args))]),
                                         chunks_for(stale_draft)]
                events = self.ask(question)
                self.assertEqual(events[-1]["stop"], "answered")
                self.assertEqual(len(self.model.requests) - before, 1)
                self.assertEqual([c for c in commands if c[:2] != ["flatpak", "list"]], [["pacman", "-Q"]])
                call, = [e for e in events if e["type"] == "tool_call"]
                self.assertEqual((call["name"], call["risk"], call["arguments"]["query"]), ("search_software", "read", target))
                self.assertNotEqual(call.get("origin"), "application")
                receipt, = [e for e in events if e["type"] == "tool_result"]
                self.assertTrue(receipt["ok"])
                answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
                self.assertIn(target, answer)
                self.assertIn("2.1-4", answer)
                self.assertNotRegex(answer.lower(), r"from (?:the )?(?:pacman|community)|pacman repositor|4\.8-2|run_in_terminal")
                self.assertEqual(self.server.conversations.get(events[0]["conversation_id"]).history[-1].text, answer)

    def test_neutral_package_research_then_current_version_uses_the_actual_catalog_and_fresh_inventory(self):
        self.configure()
        target = "lantern-mixer"
        description = "Blends rehearsal lighting cues into timed sequences."
        catalog = (f"community/{target}-manual 8.2\n  A separate handbook.\n"
                   f"community/{target} 4.8-2 [installed: 2.1-4]\n  {description}\n")
        draft = (f"Your installed copy came from community. No AUR or Flatpak packages exist. "
                 f"Launch it with {target} or remove it with sudo pacman -R {target}.")
        self.model.replies[:] = [chunks_for(tool_calls=[("package", "search_software", json.dumps({"query": target}))]),
                                 chunks_for(draft)]
        with self._package_catalog(target, inventory=f"{target} 2.1-4\n", catalog=catalog) as commands:
            first = self.ask(f"What can you find about {target}?")
            self.assertEqual(commands, [["pacman", "-Q"], ["pacman", "-Ss", target]])
        self.assertEqual(first[-1]["stop"], "answered")
        self.assertEqual(len(self.model.requests), 1)
        first_call, = [e for e in first if e["type"] == "tool_call"]
        self.assertEqual((first_call["name"], first_call["risk"], first_call["arguments"]),
                         ("search_software", "read", {"query": target}))
        self.assertNotEqual(first_call.get("origin"), "application")
        first_receipt, = [e for e in first if e["type"] == "tool_result"]
        answer = "".join(e["text"] for e in first if e["type"] == "text_delta")
        self.assertEqual(answer, first_receipt["text"])
        for fact in (f"{target} 2.1-4", "local pacman database", f"{target} 4.8-2 [community]", description,
                     "Could not check AUR", "Could not check Flatpak"):
            self.assertIn(fact, answer)
        self.assertNotRegex(answer.lower(), r"came from|sudo|pacman -r|launch it|no aur or flatpak|separate handbook")

        # The package changed on the computer between turns. A saved conversation cannot establish its current version.
        conversation = first[0]["conversation_id"]
        self.model.replies[:] = [chunks_for(f"The installed version of {target} is still 2.1-4 from community.")]
        with self._package_catalog(target, inventory=f"{target} 3.2-7\n", remote_tools=True) as commands:
            second = self.ask("What version is currently installed on this computer?", conversation)
            self.assertEqual([c for c in commands if c[:2] != ["flatpak", "list"]], [["pacman", "-Q"]])
        self.assertEqual(second[-1]["stop"], "answered")
        self.assertEqual(len(self.model.requests), 2)
        follow_call, = [e for e in second if e["type"] == "tool_call"]
        self.assertEqual((follow_call["origin"], follow_call["name"], follow_call["risk"], follow_call["arguments"]),
                         ("application", "search_software", "read", {"query": target, "installed_only": True}))
        follow_receipt, = [e for e in second if e["type"] == "tool_result"]
        self.assertLess(second.index(follow_receipt), next(i for i, e in enumerate(second) if e["type"] == "text_delta"))
        follow_answer = "".join(e["text"] for e in second if e["type"] == "text_delta")
        self.assertIn(f"{target} 3.2-7", follow_answer)
        self.assertNotRegex(follow_answer, r"2\.1-4|4\.8-2|community|sudo|run_in_terminal")
        self.assertFalse(any(e["type"] == "approval_required" for e in first + second))
        archive = self.server.conversations.archive.load(conversation)
        self.assertEqual("".join(e["text"] for e in archive["events"] if e["type"] == "text_delta"), answer + follow_answer)

    def _ask_with_project_search(self, question, needle, reply, notes="Patch 12 uses the percussion bus."):
        project = Path(self._tmp.name) / "audio-project"
        project.mkdir(exist_ok=True)
        (project / "session.txt").write_text(notes)
        self.model.replies[:] = [chunks_for(tool_calls=[("files", "search_project", json.dumps({"text": needle}))]),
                                 chunks_for(reply)]
        events = self.ask(question, workspace=str(project))
        self.assertEqual(events[-1]["stop"], "answered")
        result = next(e for e in events if e["type"] == "tool_result")
        self.assertEqual((result["name"], result["ok"]), ("search_project", True))
        self.assertNotIn("package_query", result)
        if needle not in notes:
            self.assertEqual(result["text"], f"No matching text in {project}.")
            model_result, = [m for m in self.model.requests[-1]["messages"] if m.get("tool_call_id") == "files"]
            self.assertIn("This search checks file contents.", model_result["content"])
        return events

    @unittest.skipUnless(shutil.which("rg"), "needs ripgrep")
    def test_empty_project_research_checks_the_same_literal_in_local_package_sources(self):
        self.configure()
        target = "reed-console"
        catalog = f"studio/{target} 1.9-6\n  Records reed microphone levels.\n"
        with self._package_catalog(target, catalog=catalog, remote_tools=True) as commands:
            events = self._ask_with_project_search(f"What can you find about {target}?", target,
                                                   "Try spelling it reed-consoles instead.")
        calls = [e for e in events if e["type"] == "tool_call"]
        self.assertEqual([e["name"] for e in calls], ["search_project", "search_software"])
        self.assertEqual((calls[1]["origin"], calls[1]["risk"], calls[1]["arguments"]),
                         ("application", "read", {"query": target, "cached_distribution_only": True}))
        self.assertEqual([c for c in commands if c[:2] != ["flatpak", "list"]],
                         [["pacman", "-Q"], ["pacman", "-Ss", f"^{re.escape(target)}$"]])
        self.assertEqual([e["ok"] for e in events if e["type"] == "tool_result"], [True, True])
        answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
        self.assertIn("project", answer.lower())
        self.assertIn(f"{target} 1.9-6 [studio]", answer)
        self.assertNotRegex(answer.lower(), r"installed: reed-console|reed-consoles|sudo|remove")
        self.assertEqual(len(self.model.requests), 2)
        self.assertEqual(self.server.conversations.get(events[0]["conversation_id"]).history[-1].text, answer)

        # A user limiting the search, a different literal selected by the model, and an actual project hit
        # each keep the research in the selected project. Spelling suggestions do not authorize another query.
        for question, needle, notes in (
                (f"Find {target} only in this project.", target, "Percussion notes."),
                (f"What can you find about {target}?", "reed-consoles", "Percussion notes."),
                (f"What can you find about {target}?", target, f"Play {target} during the chorus.")):
            with self.subTest(question=question, needle=needle, notes=notes), self._package_catalog(target) as commands:
                original = "I checked the selected project."
                events = self._ask_with_project_search(question, needle, original, notes)
                self.assertEqual([e["name"] for e in events if e["type"] == "tool_call"], ["search_project"])
                self.assertFalse(commands)
                self.assertEqual("".join(e["text"] for e in events if e["type"] == "text_delta"), original)

    @unittest.skipUnless(shutil.which("rg"), "needs ripgrep")
    def test_package_discovery_after_empty_project_search_respects_each_read_permission(self):
        self.configure()
        self.server.mutate_settings(lambda settings: settings.update(approval_policy="everything"))
        project = Path(self._tmp.name) / "music"
        project.mkdir()
        target = "reed-console"
        for denied in ("search_project", "search_software"):
            with self.subTest(denied=denied), self._package_catalog(target) as commands:
                self.model.replies[:] = [chunks_for(tool_calls=[("project", "search_project", json.dumps({"text": target}))]),
                                         chunks_for("I have no verified package version.")]
                events = []
                with self.request("POST", "/ask", {"message": f"What can you find about {target}?",
                                                   "workspace": str(project)}) as response:
                    for line in response:
                        if not line.startswith(b"data:"):
                            continue
                        event = json.loads(line[5:])
                        events.append(event)
                        if event["type"] == "approval_required":
                            decision = "deny" if event["tool"] == denied else "allow"
                            self.assertTrue(self.call("POST", "/approve", {"id": event["id"], "decision": decision})["ok"])
                self.assertFalse(commands)
                results = [(e["name"], e["ok"]) for e in events if e["type"] == "tool_result"]
                expected = [("search_project", False)] if denied == "search_project" else [
                    ("search_project", True), ("search_software", False)]
                self.assertEqual(results, expected)
                self.assertFalse(any("4.8-2" in e.get("text", "") for e in events))

    @unittest.skipUnless(shutil.which("rg"), "needs ripgrep")
    def test_package_version_after_project_miss_uses_the_model_selected_local_record(self):
        self.configure()
        target = "reed-console"
        with self._package_catalog(target, catalog="") as commands:
            first = self._ask_with_project_search(f"What can you find about {target}?", target,
                                                  "Try searching other folders.")
            self.assertEqual(commands, [["pacman", "-Q"], ["pacman", "-Ss", f"^{re.escape(target)}$"]])
        chat = first[0]["conversation_id"]
        self.assertFalse(any(e.get("package_query") for e in first))
        with self._package_catalog(target, inventory=f"{target}-extras 9.4-3\n{target} 2.7-1\n") as commands:
            before = len(self.model.requests)
            args = {"query": target, "installed_only": True}
            self.model.replies[:] = [chunks_for(tool_calls=[("installed", "search_software", json.dumps(args))]),
                                     chunks_for(f"The installed version is 2.7-1. To remove it, run sudo pacman -R {target}.")]
            events = self.ask("Which version is currently installed on my computer?", chat)
            self.assertEqual(commands, [["pacman", "-Q"]])
        self.assertEqual(events[-1]["stop"], "answered")
        call, = [e for e in events if e["type"] == "tool_call"]
        self.assertEqual((call["name"], call["risk"], call["arguments"]), ("search_software", "read", args))
        self.assertNotEqual(call.get("origin"), "application")
        result, = [e for e in events if e["type"] == "tool_result"]
        self.assertTrue(result["ok"])
        answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
        self.assertIn(f"{target} 2.7-1", answer)
        self.assertIn("local pacman database", answer)
        self.assertNotRegex(answer.lower(), r"sudo|remove|9\.4-3|extras|community|run_in_terminal")
        self.assertEqual(len(self.model.requests) - before, 1)
        self.assertEqual(self.server.conversations.get(chat).history[-1].text, answer)

    @unittest.skipUnless(shutil.which("rg"), "needs ripgrep")
    def test_unverified_project_topic_cannot_initiate_or_misattribute_a_package_lookup(self):
        self.configure()
        target, other = "reed-console", "reed-pedals"
        single = f"What can you find about {target}?"
        project_reply = "I found a mention in the project's rehearsal notes."
        installed = f"{other} 7.4\n{target} 2.7\n"
        for prior, first_answer, queried, inventory in (
                (single, project_reply, None, installed),
                (single, project_reply, other, installed),
                (single, project_reply, target, f"{target}-manual 6.3\n"),
                (f"Tell me about {target} and {other}.", project_reply, target, installed),
                ("Can you look through my project?", f"The file mentioned {target}.", target, installed)):
            with self.subTest(prior=prior, queried=queried), self._package_catalog(
                    target, inventory=inventory) as commands:
                first = self._ask_with_project_search(prior, target, first_answer, notes=f"Solo cue: {target}.")
                chat = first[0]["conversation_id"]
                self.assertFalse(commands)
                clarify = "Which package did you mean?"
                self.model.replies[:] = [chunks_for(clarify)]
                if queried:
                    args = {"query": queried, "installed_only": True}
                    self.model.replies.insert(0, chunks_for(tool_calls=[("check", "search_software", json.dumps(args))]))
                followup = self.ask("Which version is currently installed on my computer?", chat)
                self.assertEqual(followup[-1]["stop"], "answered")
                calls = [e for e in followup if e["type"] == "tool_call"]
                self.assertEqual([e["arguments"]["query"] for e in calls], [queried] if queried else [])
                self.assertTrue(all(e.get("origin") != "application" for e in calls))
                self.assertEqual(commands, [["pacman", "-Q"]] if queried else [])
                self.assertEqual("".join(e["text"] for e in followup if e["type"] == "text_delta"), clarify)

    def test_find_in_distro_repository_keeps_the_scope_when_model_omits_search_flags(self):
        self.configure()
        target = "tide-lamp.v2"
        with self._package_catalog(target, remote_tools=True) as commands:
            self.model.replies.append(chunks_for(tool_calls=[("repo", "search_software", json.dumps({"query": target}))]))
            events = self.ask(f"Find {target} in the distro repository.")
        self.assertEqual(events[-1]["stop"], "answered")
        self.assertEqual(len(self.model.requests), 1)
        call, = [e for e in events if e["type"] == "tool_call"]
        self.assertEqual(call["arguments"], {"query": target})
        self.assertEqual(commands, [["pacman", "-Ss", f"^{re.escape(target)}$"]])
        answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
        self.assertIn("4.8-2", answer)
        self.assertIn("community", answer)
        self.assertNotRegex(answer, r"sudo|run_in_terminal|w(?:ould|ant) (?:you|me) to install")

    def test_neutral_research_keeps_model_selected_web_or_related_matches_and_does_not_bind_a_package(self):
        self.configure()
        target = "lantern-mixer"
        page = "https://example.test/music/lantern"
        for from_web in (True, False):
            with self.subTest(from_web=from_web), self._package_catalog(
                    target, catalog="community/lantern-mixer-sheets 1.1\n  Score collection\n") as commands, \
                    mock.patch("happy_bot.tools.finding.fetch_page", return_value=(page, "Music programme", "An outdoor concert.")) as read:
                tool = ("page", "read_web_page", json.dumps({"url": page})) if from_web else (
                    "related", "search_software", json.dumps({"query": target}))
                original = "The programme describes a concert." if from_web else "The search found related sheet music."
                self.model.replies[:] = [chunks_for(tool_calls=[tool]), chunks_for(original)]
                first = self.ask(f"What can you find about {target}?")
                self.assertEqual(first[-1]["stop"], "answered")
                self.assertEqual([(e["name"], e["ok"]) for e in first if e["type"] == "tool_result"], [(tool[1], True)])
                self.assertEqual("".join(e["text"] for e in first if e["type"] == "text_delta"), original)
                self.assertEqual(read.called, from_web)
                if from_web:
                    self.assertFalse(commands)
                commands.clear()
                clarification = "Which installed package do you mean?"
                self.model.replies[:] = [chunks_for(clarification)]
                followup = self.ask("What version is currently installed on this computer?", first[0]["conversation_id"])
                self.assertEqual(followup[-1]["stop"], "answered")
                self.assertFalse(commands)
                self.assertFalse(any(e["type"] == "tool_call" for e in followup))
                self.assertEqual("".join(e["text"] for e in followup if e["type"] == "text_delta"), clarification)

    def test_application_refresh_of_installed_package_version_respects_denial_and_hosted_context(self):
        self.configure()
        target = "lantern-mixer"
        self.model.replies[:] = [chunks_for(tool_calls=[("package", "search_software", json.dumps({"query": target}))])]
        with self._package_catalog(target):
            first = self.ask(f"Find {target} in the distro repository.")
        self.assertEqual(first[-1]["stop"], "answered")
        conversation = first[0]["conversation_id"]
        current = "What version is currently installed on this computer?"
        self.server.mutate_settings(lambda s: s["agent"].update(app_context="local"))
        self.model.replies[:] = [chunks_for("I would need the computer's current package records.")]
        with self._package_catalog(target) as commands, mock.patch("happy_bot.ask_stream.is_private_model", return_value=False):
            hosted = self.ask(current, conversation)
            self.assertEqual(hosted[-1]["stop"], "answered")
            self.assertFalse(commands)
            self.assertFalse(any(e["type"] == "tool_call" for e in hosted))
            self.assertNotIn("4.8-2", json.dumps(self.model.requests[-1]["messages"]))

        # Establish the concrete referent again, then deny the requested re-read before its local handler runs.
        self.model.replies[:] = [chunks_for(tool_calls=[("source", "search_software", json.dumps({"query": target}))])]
        with self._package_catalog(target):
            second = self.ask(f"Find {target} in the distro repository.")
        self.server.mutate_settings(lambda s: s.update(approval_policy="everything"))
        self.model.replies[:] = [chunks_for("It must still be 4.8-2.")]
        events = []
        with self._package_catalog(target) as commands, self.request("POST", "/ask", {
                "message": current, "conversation_id": second[0]["conversation_id"]}) as response:
            for line in response:
                if not line.startswith(b"data:"):
                    continue
                event = json.loads(line[5:])
                events.append(event)
                if event["type"] == "approval_required":
                    self.assertTrue(self.call("POST", "/approve", {"id": event["id"], "decision": "deny"})["ok"])
        self.assertFalse(commands)
        self.assertEqual([e["decision"] for e in events if e["type"] == "approval_resolved"], ["deny"])
        self.assertEqual([e["ok"] for e in events if e["type"] == "tool_result"], [False])
        self.assertNotIn("4.8-2", "".join(e["text"] for e in events if e["type"] == "text_delta"))

    def test_cancel_during_full_package_read_does_not_publish_a_final_answer(self):
        from happy_bot.tools import software

        self.configure()
        target = "ember-studio"
        started, release = threading.Event(), threading.Event()
        self.model.replies.append(chunks_for(tool_calls=[("combined", "search_software", json.dumps({"query": target}))]))
        with self._package_catalog(target):
            run = software.run_command
            def delayed(command, timeout):
                if command[:2] == ["pacman", "-Ss"]:
                    started.set()
                    release.wait(5)
                return run(command, timeout=timeout)
            with mock.patch.object(software, "run_command", side_effect=delayed), self.request("POST", "/ask", {
                    "message": f"Is {target} installed or only available to install?"}) as response:
                events = []
                conversation = ""
                for line in response:
                    if not line.startswith(b"data:"):
                        continue
                    event = json.loads(line[5:])
                    events.append(event)
                    if event["type"] == "start":
                        conversation = event["conversation_id"]
                    if event["type"] == "tool_call":
                        try:
                            self.assertTrue(started.wait(4))
                            self.assertTrue(self.call("POST", "/cancel", {"conversation_id": conversation})["cancelled"])
                        finally:
                            release.set()
        self.assertEqual(events[-1]["stop"], "cancelled")
        self.assertFalse(any(e["type"] == "text_delta" for e in events))
        self.assertEqual(len(self.model.requests), 1)

    def test_premature_package_answer_reads_the_requested_catalog_once_before_replying(self):
        self.configure()
        target = "ember-studio"
        question = f"Is {target} already installed or only available to install? Please just check."
        local = {"query": target, "installed_only": True}
        partial = "ember-studio is not installed."
        empty = {"ok": False, "returncode": 1, "stderr": "", "stdout": ""}
        failed = {"ok": False, "returncode": 124, "stderr": "database offline", "stdout": ""}
        for catalog, expected in ((None, "4.8-2 [community]"), (empty, "No matching package in the distribution"),
                                  (failed, "Could not check distribution repositories")):
            with self.subTest(catalog=catalog), self._package_catalog(target, catalog=catalog, remote_tools=True) as commands:
                before = len(self.model.requests)
                self.model.replies[:] = [chunks_for(tool_calls=[("local", "search_software", json.dumps(local))]),
                                         chunks_for(partial)]
                events = self.ask(question)
                self.assertEqual(events[-1]["stop"], "answered")
                self.assertEqual(len(self.model.requests) - before, 2)
                calls = [e for e in events if e["type"] == "tool_call"]
                self.assertEqual([(c["name"], c["risk"], c["arguments"]) for c in calls],
                                 [("search_software", "read", local),
                                  ("search_software", "read", {"query": target, "cached_distribution_only": True})])
                self.assertEqual(calls[1]["origin"], "application")
                self.assertEqual([c for c in commands if c[:2] != ["flatpak", "list"]],
                                 [["pacman", "-Q"], ["pacman", "-Q"], ["pacman", "-Ss", f"^{re.escape(target)}$"]])
                receipt, = [e for e in events if e["type"] == "tool_result" and e["id"] == calls[1]["id"]]
                self.assertTrue(receipt["ok"] and receipt["show_text"])
                self.assertIn(expected, receipt["text"])
                self.assertLess(events.index(receipt), next(i for i, e in enumerate(events) if e["type"] == "text_delta"))
                answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
                self.assertIn(target, answer)
                self.assertRegex(answer.lower(), r"not installed|no matching installed|isn.t installed")
                if catalog is None:
                    self.assertIn("4.8-2", answer)
                    self.assertIn("community", answer)
                elif catalog == failed:
                    self.assertRegex(answer.lower(), r"(?:could not|couldn.t|unable to) (?:check|verify)")
                    self.assertNotIn("4.8-2", answer)
                else:
                    self.assertIn("No matching package", answer)
                    self.assertIn("cached", answer.lower())
                    self.assertIn("not searched", answer.lower())
                self.assertNotEqual(partial, answer)
                conversation = events[0]["conversation_id"]
                history = self.server.conversations.get(conversation).history
                raw_receipt = next(m.text for m in history if m.tool_call_id == calls[1]["id"])
                self.assertIn("Distribution repositories:\n  none" if catalog == empty else expected, raw_receipt)
                self.assertEqual(history[-1].text, answer)
                archive = self.server.conversations.archive.load(conversation)
                self.assertEqual("".join(e["text"] for e in archive["events"] if e["type"] == "text_delta"), answer)
                if catalog is None:
                    self.server.mutate_settings(lambda settings: settings["agent"].update(app_context="local"))
                    self.model.replies.append(chunks_for("I can help with another question."))
                    with mock.patch("happy_bot.ask_stream.is_private_model", return_value=False):
                        followup = self.ask("Can we change the subject?", conversation)
                    self.assertEqual(followup[-1]["stop"], "answered")
                    self.assertNotIn("4.8-2", json.dumps(self.model.requests[-1]["messages"]))

    def test_automatic_package_catalog_lookup_requires_unambiguous_authorized_comparison(self):
        self.configure()
        target = "ember-studio"
        compare = f"Is {target} already installed or only available to install?"
        for question, query, inventory in (
                (f"Is {target} installed? Only check this computer.", target, ""),
                (f"How do I check whether {target} is installed or available?", target, ""),
                (compare + " Use local records only; do not check repositories.", target, ""),
                (compare + f" If it is available, install {target}.", target, ""),
                (f"Is {target} or tide-clock installed or available?", target, ""),
                (compare, "tide-clock", ""),
                (compare, target, "ember-studio 2.1\n"),
                (compare, target, "ember-studio-legacy 1.0\nember-studio-tools 2.1\n"),
                (compare, target, {"ok": False, "returncode": 1, "stderr": "cannot read local database", "stdout": ""})):
            with self.subTest(question=question, query=query, inventory=inventory), self._package_catalog(
                    target, inventory=inventory) as commands:
                self.model.replies[:] = [chunks_for(tool_calls=[("local", "search_software", json.dumps(
                    {"query": query, "installed_only": True}))]), chunks_for("I checked the local package records.")]
                events = self.ask(question)
                self.assertEqual(events[-1]["stop"], "answered")
                self.assertEqual(commands, [["pacman", "-Q"]])
                self.assertFalse(any(e.get("origin") == "application" for e in events))

    def test_package_catalog_recovery_respects_global_offline_and_restricted_hosted_context(self):
        self.configure()
        target = "ember-studio"
        for offline, local_model in ((True, True), (False, False)):
            self.server.mutate_settings(lambda settings: settings["agent"].update(local_only=offline, app_context="local"))
            with self.subTest(offline=offline), self._package_catalog(target, remote_tools=True) as commands, \
                    mock.patch("happy_bot.ask_stream.is_private_model", return_value=local_model):
                self.model.replies[:] = [chunks_for(tool_calls=[("local", "search_software", json.dumps(
                    {"query": target, "installed_only": True}))]), chunks_for("I checked local records.")]
                events = self.ask(f"Is {target} installed or only available to install?")
                self.assertEqual(events[-1]["stop"], "answered")
                native = [c for c in commands if c[:2] != ["flatpak", "list"]]
                requested = [e["arguments"] for e in events if e.get("origin") == "application"]
                if offline:
                    self.assertEqual(native, [["pacman", "-Q"], ["pacman", "-Q"], ["pacman", "-Ss", f"^{re.escape(target)}$"]])
                    self.assertEqual(requested, [{"query": target, "cached_distribution_only": True}])
                else:
                    self.assertEqual(native, [["pacman", "-Q"]])
                    self.assertEqual(requested, [])
        self.server.mutate_settings(lambda settings: settings["agent"].update(local_only=False, disabled_tool_groups=["apps"]))
        with self._package_catalog(target) as commands:
            self.model.replies[:] = [chunks_for("Software lookup is switched off.")]
            events = self.ask(f"Is {target} installed or only available to install?")
            self.assertEqual(events[-1]["stop"], "answered")
            self.assertNotIn("search_software", events[0]["tools"])
            self.assertFalse(commands)

    def test_package_comparison_does_not_read_catalog_when_its_own_approval_is_declined(self):
        self.configure()
        self.server.mutate_settings(lambda settings: settings.update(approval_policy="everything"))
        target = "ember-studio"
        self.model.replies.append(chunks_for(tool_calls=[("local", "search_software", json.dumps(
            {"query": target, "installed_only": True}))]))
        self.model.replies.append(chunks_for("The package is not installed."))
        events, approved = [], False
        with self._package_catalog(target, remote_tools=True) as commands, self.request("POST", "/ask", {
                "message": f"Is {target} already installed or only available to install? Please just check."}) as response:
            for line in response:
                if not line.startswith(b"data:"):
                    continue
                event = json.loads(line[5:])
                events.append(event)
                if event["type"] == "approval_required":
                    decision = "deny" if approved else "allow"
                    self.assertTrue(self.call("POST", "/approve", {"id": event["id"], "decision": decision})["ok"])
                    approved = True
        self.assertEqual([c for c in commands if c[:2] != ["flatpak", "list"]], [["pacman", "-Q"]])
        self.assertEqual([e["decision"] for e in events if e["type"] == "approval_resolved"], ["allow", "deny"])
        self.assertEqual([e["ok"] for e in events if e["type"] == "tool_result"], [True, False])
        self.assertFalse(any("4.8-2" in e.get("text", "") for e in events))

    def _configure_calendar(self):
        from http.server import ThreadingHTTPServer
        from test_pim import FakeDav

        class Calendar(FakeDav):
            events, calls = {}, []

        self.configure()
        dav = ThreadingHTTPServer(("127.0.0.1", 0), Calendar)
        thread = threading.Thread(target=dav.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(dav.server_close)
        self.addCleanup(dav.shutdown)
        base = f"http://127.0.0.1:{dav.server_port}"
        calendar = base + "/dav/cal/personal/"
        self.server.mutate_settings(lambda s: s["pim"]["dav"].update(url=base, user="ken", password="app",
                                                                    calendars=[calendar], default_calendar=calendar))
        return Calendar

    def _add_rehearsal(self, request_id=False):
        title = "Horn sectional"
        details = "The Horn sectional is on 18 June 2031 at 14:30 in Studio C."
        notes = "Bring the score named horn-parts.ics."
        draft = []

        def mislabeled_reply():
            receipt, = [m["content"] for m in self.model.requests[-1]["messages"] if m.get("tool_call_id") == "rehearsal"]
            href = re.search(r"(/dav/[^\s\]\x60]+\.ics)", receipt).group(1)
            draft.append(f"{details}\n\n✅ Calendar ID: `{href}`\n\n{notes}")
            yield from chunks_for(draft[-1])

        args = {"title": title, "start": "2031-06-18T14:30", "location": "Studio C", "notes": notes}
        self.model.replies[:] = [chunks_for(tool_calls=[("rehearsal", "add_event", json.dumps(args))]), mislabeled_reply()]
        question = f"Add the {title} to my calendar for 18 June 2031 at 14:30 in Studio C. {notes}"
        if request_id:
            question += " Include the event ID in your confirmation."
        events = self.ask(question)
        self.assertEqual(events[-1]["stop"], "answered")
        self.assertEqual(len(draft), 1)
        result, = [e for e in events if e["type"] == "tool_result"]
        self.assertEqual((result["name"], result["ok"], result["show_text"]), ("add_event", True, True))
        for fact in (title, "18 Jun 2031", "14:30", "Studio C"):
            self.assertIn(fact, result["text"])
        self.assertNotIn("/dav/", result["text"])
        answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
        self.assertIn(details, answer)
        self.assertIn(notes, answer)
        return events, answer, draft[0]

    def test_calendar_confirmation_keeps_event_editable_without_leaking_a_wrong_calendar_id(self):
        from happy_bot import pim_formats

        calendar = self._configure_calendar()
        events, answer, draft = self._add_rehearsal()
        href, = calendar.events
        self.assertIn("Calendar ID: `" + href + "`", draft)
        self.assertNotIn(href, answer)
        self.assertNotIn(href, json.dumps(events))
        self.assertNotIn("calendar id", answer.lower())
        chat = events[0]["conversation_id"]
        self.assertEqual(self.server.conversations.get(chat).history[-1].text, answer)
        saved = self.server.conversations.archive.load(chat)
        self.assertEqual("".join(e["text"] for e in saved["events"] if e["type"] == "text_delta"), answer)
        self.assertEqual(calendar.calls, [("PUT", href)])

        def change_from_source_ref():
            receipt, = [m["content"] for m in self.model.requests[-1]["messages"] if m.get("tool_call_id") == "rehearsal"]
            event_id = re.search(r"\[event id ([^\]]+)\]", receipt).group(1)
            yield from chunks_for(tool_calls=[("move", "change_event", json.dumps({"id": event_id, "location": "Studio D"}))])

        for decision in ("deny", "allow"):
            with self.subTest(decision=decision):
                self.model.replies[:] = [change_from_source_ref(), chunks_for("Moved the rehearsal to Studio D.")]
                events = []
                with self.request("POST", "/ask", {"message": "Move that rehearsal to Studio D.", "conversation_id": chat}) as response:
                    for line in response:
                        if not line.startswith(b"data:"):
                            continue
                        event = json.loads(line[5:])
                        events.append(event)
                        if event["type"] == "approval_required":
                            self.assertEqual((event["tool"], event["risk"]), ("change_event", "danger"))
                            self.assertTrue(self.call("POST", "/approve", {"id": event["id"], "decision": decision})["ok"])
                self.assertEqual(events[-1]["stop"], "answered")
                self.assertEqual([e["decision"] for e in events if e["type"] == "approval_resolved"], [decision])
                update, = [e for e in events if e["type"] == "tool_result"]
                self.assertEqual(update["ok"], decision == "allow")
                self.assertEqual(list(calendar.events), [href])
                stored, = pim_formats.events(calendar.events[href][0])
                self.assertEqual((stored["summary"], stored["location"]),
                                 ("Horn sectional", "Studio D" if decision == "allow" else "Studio C"))
                self.assertEqual(calendar.calls.count(("PUT", href)), 2 if decision == "allow" else 1)

    def test_calendar_confirmation_can_return_the_genuine_event_id_when_requested(self):
        calendar = self._configure_calendar()
        events, answer, draft = self._add_rehearsal(request_id=True)
        href, = calendar.events
        self.assertIn("Calendar ID: `" + href + "`", draft)
        self.assertIn(href, answer)
        self.assertRegex(answer.lower(), r"event (?:id|identifier|reference)")
        self.assertNotIn("calendar id", answer.lower())
        self.assertEqual(self.server.conversations.get(events[0]["conversation_id"]).history[-1].text, answer)

    def test_requested_mail_lookup_searches_before_reporting_a_future_event_message(self):
        self.configure()
        self.server.mutate_settings(lambda s: s["pim"]["mail"].update(
            imap_host="imap.example.test", user="reader", read_only=True))
        subject = "Revised Aurora Festival staffing plan for 2042"
        hit = {"subject": subject, "from": "stage-manager@example.test", "date": "2039-06-18",
               "uid": "87", "unread": False}
        fabricated = ('That festival has not happened yet, so the email cannot exist.\n\n'
                      '<function-call>\n{"name":"list_mail","arguments":{"query":"Festival"}}\n</function-call>')
        self.model.replies.extend([chunks_for(fabricated), chunks_for(fabricated)])
        with mock.patch("happy_bot.mail_client.messages", return_value=[hit]) as search, \
                mock.patch("happy_bot.mail_client._read_message") as read:
            events = self.ask("Find the revised 2042 Aurora Festival staffing email.")
        self.assertEqual(events[-1]["stop"], "answered")
        search.assert_called_once()
        self.assertIn("aurora", search.call_args.args[1].casefold())
        self.assertFalse(search.call_args.args[2])  # A request for an email includes previously read messages.
        read.assert_not_called()
        calls = [e for e in events if e["type"] == "tool_call"]
        self.assertEqual([(e["name"], e["risk"], e.get("origin")) for e in calls], [("list_mail", "read", "application")])
        receipt, = [e for e in events if e["type"] == "tool_result"]
        self.assertEqual((receipt["id"], receipt["ok"]), (calls[0]["id"], True))
        self.assertIn(subject, receipt["text"])
        self.assertTrue(any(m["role"] == "tool" and subject in m["content"]
                            for req in self.model.requests for m in req["messages"]))
        self.assertLess(events.index(receipt), next(i for i, e in enumerate(events) if e["type"] == "text_delta"))
        answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
        self.assertIn(subject, answer)
        self.assertIn(hit["from"], answer)
        self.assertNotRegex(answer.lower(), r"cannot exist|not happened|function-call|list_mail")
        conversation = self.server.conversations.get(events[0]["conversation_id"])
        self.assertEqual(conversation.history[-1].text, answer)
        for message in conversation.history:
            if message.role == "assistant":
                self.assertNotRegex(message.text.lower(), r"cannot exist|not happened|function-call")

    def test_mail_lookup_distinguishes_an_unreachable_server_from_an_empty_search(self):
        from happy_bot.mail_client import MailError

        self.configure()
        self.server.mutate_settings(lambda s: s["pim"]["mail"].update(
            imap_host="imap.example.test", user="reader", read_only=True))
        for failure in (None, MailError("The incoming mail server did not answer.")):
            with self.subTest(failure=failure):
                fabricated = 'Here is your email. <function-call>{"name":"list_mail","arguments":{}}</function-call>'
                self.model.replies[:] = [chunks_for(fabricated), chunks_for(fabricated)]
                with mock.patch("happy_bot.mail_client.messages", return_value=[], side_effect=failure) as search:
                    events = self.ask("Find the Aurora stage email.")
                self.assertTrue(search.called)
                self.assertTrue(all(c.args[1].strip() for c in search.call_args_list))
                receipts = [e for e in events if e["type"] == "tool_result"]
                self.assertTrue(receipts)
                self.assertTrue(all(e["ok"] == (failure is None) for e in receipts))
                answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
                if failure is None:
                    self.assertRegex(answer.lower(), r"no (?:mail|match|message|email|result)|(?:couldn.t|didn.t|did not) find")
                else:
                    self.assertRegex(answer.lower(), r"could(?:n.t| not)|unavailable|did not answer|unable|failed")
                    self.assertNotRegex(answer.lower(), r"no (?:matches|messages|emails) (?:were )?found")
                self.assertNotRegex(answer.lower(), r"here is your email|function-call|list_mail")
                self.assertEqual(self.server.conversations.get(events[0]["conversation_id"]).history[-1].text, answer)

    def test_implicit_mail_lookup_respects_account_and_hosted_context_settings(self):
        self.configure()
        question = "Find the Aurora stage email."
        self.model.replies.extend([chunks_for("Mail access is unavailable."), chunks_for("I have not searched mail.")])
        with mock.patch("happy_bot.mail_client.messages") as search:
            missing = self.ask(question)
            self.assertNotIn("list_mail", missing[0]["tools"])
            self.server.mutate_settings(lambda s: s["pim"]["mail"].update(
                imap_host="imap.example.test", user="reader", read_only=True))
            self.server.mutate_settings(lambda s: s["agent"].update(local_only=False, app_context="local"))
            with mock.patch("happy_bot.ask_stream.is_private_model", return_value=False):
                hosted = self.ask(question)
            search.assert_not_called()
        for events in (missing, hosted):
            self.assertFalse(any(e["type"] == "tool_call" for e in events))
        self.assertFalse(any(m["role"] == "tool" for req in self.model.requests for m in req["messages"]))

    def test_declined_recovery_search_never_reads_mail_or_publishes_the_fabricated_lookup(self):
        self.configure()
        self.server.mutate_settings(lambda s: s["pim"]["mail"].update(
            imap_host="imap.example.test", user="reader", read_only=True))
        self.server.mutate_settings(lambda s: s.update(approval_policy="everything"))
        self.model.replies.append(chunks_for("I found the roster in your email."))
        events = []
        with mock.patch("happy_bot.mail_client.messages") as search, \
                self.request("POST", "/ask", {"message": "Find the Aurora stage email."}) as response:
            for line in response:
                if not line.startswith(b"data:"):
                    continue
                event = json.loads(line[5:])
                events.append(event)
                if event["type"] == "approval_required":
                    search.assert_not_called()
                    self.assertEqual((event["tool"], event["risk"]), ("list_mail", "read"))
                    self.assertTrue(self.call("POST", "/approve", {"id": event["id"], "decision": "deny"})["ok"])
        search.assert_not_called()
        self.assertEqual([e["decision"] for e in events if e["type"] == "approval_resolved"], ["deny"])
        answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
        self.assertNotIn("I found the roster", answer)
        chat = self.server.conversations.get(events[0]["conversation_id"])
        self.assertFalse(any("I found the roster" in m.text for m in chat.history if m.role == "assistant"))

    def test_mail_followup_uses_the_readonly_message_source(self):
        self.configure()
        self.server.mutate_settings(lambda s: s["pim"]["mail"].update(
            imap_host="imap.example.test", user="reader", read_only=True))
        self.model.replies.extend([
            chunks_for(tool_calls=[("search", "list_mail", '{"query":"conference"}')]),
            chunks_for("I found the revised conference email."),
            chunks_for(tool_calls=[("read", "read_mail", '{"id":"12"}')]),
            chunks_for("The sender mentioned a file, but the message arrived without one."),
        ])
        message = EmailMessage()
        message["Subject"] = "Revised conference"
        message.set_content("Please see the attached programme.")
        match = {"uid": "12", "date": "", "from": "conference@example.test",
                 "subject": message["Subject"], "unread": True}
        with mock.patch("happy_bot.mail_client.messages", return_value=[match]), \
                mock.patch("happy_bot.mail_client._read_message", return_value=message) as read:
            events = self.ask("Find the revised conference email.")
            reply = self.ask("Was the programme attached?", events[0]["conversation_id"])
        self.assertEqual([call.args[1] for call in read.call_args_list], ["12"])
        # The search reply itself can finish the first turn. Give that model request
        # both a way the user can open the email and an exact ID for the assistant.
        search_result, = [entry["content"] for entry in self.model.requests[1]["messages"] if entry["role"] == "tool"]
        for value in (match["subject"], match["from"], "[id 12]"):
            self.assertIn(value, search_result)
        self.assertRegex(search_result.lower(), r"(mail|email) (app|client)")
        self.assertRegex(search_result.lower(), r"(?:internal|assistant.only|happy bot lookup|only for happy bot)")
        result = next(event for event in reply if event["type"] == "tool_result")
        self.assertTrue(result["ok"], result)
        self.assertIn("No files are attached", result["text"])
        history = self.model.requests[2]["messages"]
        self.assertIn("Mailbox search is available", history[0]["content"])
        self.assertTrue(any(msg["role"] == "tool" and "[id 12]" in msg["content"] for msg in history))
        self.assertNotIn("send_mail", events[0]["tools"])
        self.server.mutate_settings(lambda s: s["pim"]["mail"].update(imap_host=""))
        self.model.replies.append(chunks_for("Mailbox search is unavailable."))
        events = self.ask("Can you still check my mail?")
        self.assertNotIn("Mailbox search is available", self.model.requests[-1]["messages"][0]["content"])
        self.assertNotIn("list_mail", events[0]["tools"])

    def test_read_mail_supplies_event_specific_dates_and_storage_evidence_to_the_model(self):
        self.configure()
        home = Path(self._tmp.name) / "home"
        documents = home / "Documents"
        documents.mkdir(parents=True)
        self.server.mutate_settings(lambda s: s["pim"]["mail"].update(
            imap_host="imap.example.test", user="reader", read_only=True))
        for handover in ("09:45 at the west desk", "2031-09-10 at 09:45 at the west desk"):
            with self.subTest(handover=handover):
                message = EmailMessage()
                message["Date"] = "Mon, 1 Sep 2031 11:30:00 +0000"
                message["Subject"] = "Workshop arrangements"
                message.set_content("The room reservation begins September 5. See the attached staffing notice.")
                source = f"Rehearsal: 2031-09-08\nKey handover: {handover}\nDoors open: 2031-09-11"
                message.add_attachment(source, filename="staffing-notice.txt")
                # Script only the tool selection. Inspect the actual wire evidence available for the answer.
                first_request = len(self.model.requests)
                self.model.replies.extend([
                    chunks_for(tool_calls=[("preview", "read_mail", '{"id":"37"}')]),
                    chunks_for(tool_calls=[("file", "read_mail", '{"id":"37","attachment":1}')]),
                    chunks_for("I read the notice."),
                ])
                with mock.patch("happy_bot.mail_client._read_message", return_value=message), \
                        mock.patch.dict("os.environ", {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}):
                    events = self.ask("What date, time and place does the staffing notice give for the key handover? "
                                      "Did you save a copy while reading it?", workspace=str(documents))
                self.assertEqual(events[-1]["stop"], "answered")
                results = [e for e in events if e["type"] == "tool_result"]
                self.assertEqual([(e["name"], e["ok"]) for e in results], [("read_mail", True)] * 2)
                requests = self.model.requests[first_request:]
                self.assertEqual(len(requests), 3)
                messages = requests[2]["messages"]
                receipts = [m["content"] for m in messages if m["role"] == "tool"]
                self.assertEqual(len(receipts), 2)
                self.assertEqual([m["content"] for m in requests[1]["messages"] if m["role"] == "tool"], receipts[:1])
                public = [e["text"] for e in results if e.get("show_text")]
                self.assertEqual(len(public), 2)
                for summary in public:
                    self.assertIn("staffing-notice.txt", summary)
                    self.assertNotIn(handover, summary)
                    self.assertNotIn("Mailbox message ID", summary)
                saved = self.server.conversations.archive.load(events[0]["conversation_id"])
                self.assertEqual([e["text"] for e in saved["events"] if e["type"] == "tool_result"], public)
                for receipt in receipts:
                    self.assertIn("Workshop arrangements", receipt)
                    self.assertRegex(receipt, r"(?im)^.*sent.*01 Sep 2031")
                    self.assertRegex(receipt, r"(?i)mailbox.*\b37\b")
                    self.assertRegex(receipt, r"(?i)no local copy.{0,12}saved")
                    self.assertIn("Document fields", receipt)
                    self.assertEqual(receipt.count("Key handover:"), 1)
                    self.assertIn("Attachment 1: staffing-notice.txt\n" + source, receipt)
                    self.assertNotIn(str(documents), receipt)
                self.assertIn("room reservation begins September 5", receipts[0])
                system = messages[0]["content"].lower()
                self.assertRegex(system, r"event.{0,70}(source|date)")
                self.assertRegex(system, r"date.{0,30}(unspecified|unstated|not stated)")
                self.assertRegex(system, r"(link|path).{0,65}tool returned")
                self.assertEqual(list(documents.iterdir()), [])
                self.assertEqual(list(home.rglob("staffing-notice*")), [])

    def _ask_about_mime_message(self, message, question, draft):
        self.server.mutate_settings(lambda s: s["pim"]["mail"].update(
            imap_host="imap.example.test", user="reader", read_only=True))
        message["From"] = "coordinator@example.test"
        message["Subject"] = "Revised theater arrangements"
        self.model.replies.extend([chunks_for(tool_calls=[("mail", "read_mail", '{"id":"31"}')]), chunks_for(draft)])
        with mock.patch("happy_bot.mail_client._read_message", return_value=message) as read:
            events = self.ask(question)
        read.assert_called_once()
        self.assertEqual(events[-1]["stop"], "answered")
        calls = [e for e in events if e["type"] == "tool_call"]
        self.assertEqual([(e["name"], e["risk"]) for e in calls], [("read_mail", "read")])
        receipt, = [e for e in events if e["type"] == "tool_result"]
        self.assertTrue(receipt["ok"], receipt)
        answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
        self.assertEqual(self.server.conversations.get(events[0]["conversation_id"]).history[-1].text, answer)
        self.assertTrue(receipt["show_text"])
        self.assertNotIn("Mailbox message ID", receipt["text"])
        return answer, next(m["content"] for m in self.model.requests[-1]["messages"] if m.get("tool_call_id") == "mail")

    def assert_missing_document(self, answer):
        self.assertRegex(answer.lower(),
                         r"\bno (?:[\w’-]+ ){0,4}(?:attach\w*|files?|document|schedule|permit)\b|"
                         r"\b(?:not|wasn.t|isn.t|never) (?:actually )?attached\b|"
                         r"\b(?:document|schedule|permit|attachment) (?:is |was )?(?:missing|absent)\b|"
                         r"\b(?:missing|without an?) (?:attachment|document|permit|schedule)\b")

    def test_expected_mail_attachment_absence_is_reported_before_bad_draft_reaches_chat(self):
        self.configure()
        message = EmailMessage()
        message.set_content("The revised rehearsal schedule should be attached. The times are in that document.")
        question = ("Check the revised theater email. What start time does the attached rehearsal schedule confirm? "
                    "Please leave my mail and calendar alone.")
        draft = ("The email does not give the time. Open the attached rehearsal schedule. "
                 "It confirms 15:40 in South Hall. I added the rehearsal to your calendar.")
        answer, receipt = self._ask_about_mime_message(message, question, draft)
        self.assertIn("No files are attached", receipt)
        self.assert_missing_document(answer)
        self.assertNotRegex(answer.lower(), r"open the attach|15:40|south hall|added.{0,30}calendar")

    def test_expected_mail_attachment_distinguishes_an_inline_logo_and_an_actual_body_fact(self):
        self.configure()
        message = EmailMessage()
        message.set_content("<p>Key collection is at 17:25 at Elm Gate. I meant to attach the signed permit.</p>"
                            '<img src="cid:logo">', subtype="html")
        message.add_related(b"logo", maintype="image", subtype="png", disposition="inline",
                            filename="logo.png", cid="<logo>")
        draft = "Open the attached permit. It confirms 12:30 at Rain Hall."
        answer, receipt = self._ask_about_mime_message(message, "What collection time does the attached permit confirm?", draft)
        self.assertIn("Attachments: 0\nInline files: 1", receipt)
        self.assertIn("17:25", answer)
        self.assertIn("Elm Gate", answer)
        self.assertRegex(answer.lower(), r"(?s)(?:body|message|email|sender).{0,120}17:25")
        self.assert_missing_document(answer)
        self.assertNotRegex(answer.lower(), r"open the attach|12:30|rain hall")

    def test_expected_mail_attachment_absence_is_not_assumed_for_other_reads(self):
        from email import message_from_bytes, policy

        self.configure()
        present = EmailMessage()
        present.set_content("The signed permit is attached.")
        present.add_attachment(b"archive", maintype="application", subtype="zip", filename="permit.zip")
        malformed = message_from_bytes(b'Content-Type: multipart/mixed; boundary="lost"\r\n\r\n'
                                       b'The attachment was cut off.', policy=policy.default)
        scanned = EmailMessage()
        scanned.set_content('<p>Here is the scan.</p><img src="cid:permit">', subtype="html")
        scanned.add_related(b"scan", maintype="image", subtype="png", disposition="inline",
                            filename="permit.png", cid="<permit>")
        unrelated = EmailMessage()
        unrelated.set_content("The attached permit should contain the time.")
        question = "What collection time does the attached permit confirm?"
        for message, request, evidence, draft in (
            (present, question, "unsupported file type", "The permit ZIP arrived, but I could not read its contents."),
            (malformed, question, "Attachment inventory incomplete", "I cannot verify which files arrived."),
            (scanned, question, "permit.png (inline, image/png", "The permit scan is inline. I cannot verify its contents."),
            (unrelated, "Who sent the rehearsal email?", "No files are attached", "The message came from coordinator@example.test."),
        ):
            with self.subTest(request=request, evidence=evidence):
                answer, receipt = self._ask_about_mime_message(message, request, draft)
                self.assertIn(evidence, receipt)
                self.assertEqual(answer, draft)

    def _ask_mail_search(self, question, read_ids, draft):
        self.configure()
        self.server.mutate_settings(lambda s: s["pim"]["mail"].update(
            imap_host="imap.example.test", user="reader", read_only=True))
        hits = []
        mail = {}
        for uid, subject, sender in (("51", "Final stage crew roster", "crew@example.test"),
                                     ("54", "Final stage crew roster for the annex", "annex@example.test")):
            message = EmailMessage()
            message["Subject"] = subject
            message["From"] = sender
            message["Date"] = "Tue, 2 Sep 2031 11:10:00 +0000"
            message.set_content("Please use the rota in the attachment.")
            message.add_attachment("First shift: 2031-09-08\nBadge collection: 15:40 at the West Desk.", filename="rota.txt")
            mail[uid] = message
            hits.append({"uid": uid, "subject": subject, "date": str(message["Date"]), "from": sender, "unread": True})
        self.model.replies.append(chunks_for(tool_calls=[("search", "list_mail", '{"query":"stage crew"}')]))
        if read_ids:
            self.model.replies.append(chunks_for(tool_calls=[
                ("read" + uid, "read_mail", json.dumps({"id": uid})) for uid in read_ids]))
        self.model.replies.append(chunks_for(draft))
        with mock.patch("happy_bot.mail_client.messages", return_value=hits), \
                mock.patch("happy_bot.mail_client._read_message", side_effect=lambda account, uid: mail[uid]) as read:
            events = self.ask(question)
        self.assertEqual([c.args[1] for c in read.call_args_list], read_ids)
        self.assertEqual(events[-1]["stop"], "answered")
        self.assertEqual([(e["name"], e["ok"]) for e in events if e["type"] == "tool_result"],
                         [("list_mail", True)] + [("read_mail", True)] * len(read_ids))
        self.assertFalse(self.model.replies)
        answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
        history = self.server.conversations.get(events[0]["conversation_id"]).history
        self.assertEqual(history[-1].text, answer)
        return answer, history

    def test_find_email_returns_the_message_actually_read_without_inventing_shift_details(self):
        draft = ("Open your mail app and search for Final stage crew roster for the annex from annex@example.test, sent "
                 "September 2, 2031.\n\nYour first shift starts at 15:40 at the West Desk on September 8.")
        answer, _ = self._ask_mail_search("Find the final stage crew roster email for the annex.", ["54"], draft)
        for locator in ("Final stage crew roster for the annex", "annex@example.test", "2031"):
            self.assertIn(locator, answer)
        self.assertRegex(answer, r"(?i)(?:0?2 Sep|Sep(?:tember)? 0?2|2031-09-02)")
        self.assertRegex(answer.lower(), r"(?:mail|email) (?:app|client)")
        for unsupported in ("15:40", "West Desk", "September 8", "read_mail", "crew@example.test"):
            self.assertNotIn(unsupported, answer)

    def test_find_email_and_ask_for_its_contents_keeps_the_requested_answer(self):
        draft = "Badge collection is at 15:40 at the West Desk."
        answer, _ = self._ask_mail_search("Find the final stage crew roster email and tell me when and where "
                                          "I can collect my badge.", ["51"], draft)
        self.assertEqual(answer, draft)

    def test_find_email_respects_a_rejected_candidate_after_reading_it(self):
        draft = ("The roster I checked covers the annex, but I’m not sure it is the requested one. "
                 "Which stage do you mean?")
        answer, _ = self._ask_mail_search("Find the final stage crew roster email.", ["54"], draft)
        self.assertEqual(answer, draft)

    def test_find_email_does_not_select_a_winner_without_a_unique_read(self):
        from happy_bot import mail_fields

        question = "Find the final stage crew roster email."
        draft = "There are two final rosters. Do you need the main stage or the annex?"
        for reads in ([], ["51", "54"]):
            with self.subTest(reads=reads):
                answer, history = self._ask_mail_search(question, reads, draft)
                self.assertEqual(answer, draft)
                self.assertIsNone(mail_fields.followup(history[:-1], question, account=self.server.settings["pim"]["mail"]))

    def _read_mail_for_followup(self, attachments, summary="I found the staffing notice."):
        self.server.mutate_settings(lambda s: s["pim"]["mail"].update(
            imap_host="imap.example.test", user="reader", read_only=True))
        email = EmailMessage()
        email["Subject"] = "Staffing notice"
        email.set_content("See the attached schedule.")
        for filename, fields in attachments.items():
            email.add_attachment(fields, filename=filename)
        self.model.replies.extend([chunks_for(tool_calls=[("mail", "read_mail", '{"id":"9"}')]), chunks_for(summary)])
        with mock.patch("happy_bot.mail_client._read_message", return_value=email) as read:
            result = self.ask("Find and read the staffing notice from my email.")
        read.assert_called_once()
        self.assertEqual(result[-1]["stop"], "answered")
        return result[0]["conversation_id"]

    def test_unique_mail_field_followup_never_streams_an_unrelated_date(self):
        self.configure()
        examples = (
            ("Key handover", "09:45 at the West Desk", "Rehearsal", "2031-09-08", "September 8, 2031"),
            ("Badge collection", "2032-04-20 at 10:25 in Alder Hall", "Interview", "2032-04-18", "2032-04-18"),
        )
        for topic, detail, other, unrelated_date, claimed_date in examples:
            with self.subTest(topic=topic):
                fields = f"{other}: {unrelated_date}\n{topic}: {detail}\nDoors open: 2033-08-30"
                filename = "staffing-plan.txt"
                chat = self._read_mail_for_followup({filename: fields}, summary=f"{other} is on {unrelated_date}.")
                before = len(self.model.requests)
                # The supplied answer starts with the genuine fact and appends a plausible, unsupported date.
                self.model.replies.append(chunks_for(f"{detail}.\n\n> **Meet there on {claimed_date}.**"))
                events = self.ask(f"Where and when is the {topic.lower()}?", chat)
                answer = "".join(e["text"] for e in events if e["type"] == "text_delta")
                self.assertEqual(events[-1]["stop"], "answered")
                self.assertIn(detail, answer)
                self.assertNotIn(unrelated_date, answer)
                self.assertNotIn(claimed_date, answer)
                self.assertNotIn("2033-08-30", answer)
                self.assertIn(filename, answer)
                self.assertEqual(self.server.conversations.get(chat).history[-1].text, answer)
                self.assertEqual(len(self.model.requests), before + 1)
                self.assertFalse(self.model.replies)

    def test_explicitly_supported_date_survives_mail_field_followup_verbatim(self):
        self.configure()
        fields = ("Interview: 2032-04-18\nBadge collection: 2032-04-20 at 10:25 in Alder Hall\n"
                  "Orientation: 2032-04-22")
        chat = self._read_mail_for_followup({"welcome.txt": fields})
        draft = "Badge collection is in **Alder Hall** at 10:25 on April 20, 2032."
        self.model.replies.append(chunks_for(draft))
        before = len(self.model.requests)
        events = self.ask("Where and when is the badge collection?", chat)
        self.assertEqual(len(self.model.requests), before + 1)
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "text_delta"), draft)
        self.assertEqual(self.server.conversations.get(chat).history[-1].text, draft)

    def test_mail_field_followup_preserves_a_date_correctly_attributed_to_a_different_event(self):
        self.configure()
        fields = "Rehearsal: 2031-09-08\nKey handover: 09:45 at the West Desk"
        chat = self._read_mail_for_followup({"staff.txt": fields})
        draft = ("The key handover is at 09:45 at the West Desk. Its date is unspecified. "
                 "The rehearsal is September 8, 2031.")
        self.model.replies.append(chunks_for(draft))
        events = self.ask("Where and when is the key handover?", chat)
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "text_delta"), draft)

    def test_mail_field_followup_uses_the_normal_path_for_ambiguous_evidence(self):
        from happy_bot import mail_fields

        self.configure()
        chat = self._read_mail_for_followup({
            "staff.txt": "Training: 2031-06-09\nKey handover: 14:00 at the Green Desk",
            "volunteers.txt": "Training: 2031-06-10\nKey handover: 16:00 at the Violet Desk",
        })
        self.model.replies.append(chunks_for("Which notice should I use?"))
        before = len(self.model.requests)
        question = "Where and when is the key handover?"
        events = self.ask(question, chat)
        history = self.server.conversations.get(chat).history
        self.assertIsNone(mail_fields.followup(history[:-1], question, account=self.server.settings["pim"]["mail"]))
        self.assertEqual(len(self.model.requests), before + 1)
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "text_delta"), "Which notice should I use?")

    def test_mail_field_followup_does_not_swallow_an_action(self):
        self.configure()
        notes = Path(self._tmp.name) / "Notes.md"
        self.server.mutate_settings(lambda s: s["personal"].update(notes_file=str(notes)))
        chat = self._read_mail_for_followup({"notice.txt": "Key handover: 15:20 at Elm Hall\nRehearsal: 2031-03-04"})
        self.model.replies.extend([chunks_for(tool_calls=[("note", "add_note", '{"text":"Key handover 15:20 at Elm Hall"}')]),
                                   chunks_for("I added the note.")])
        events = self.ask("Where and when is the key handover? Add it to my notes.", chat)
        self.assertEqual([(e["name"], e["ok"]) for e in events if e["type"] == "tool_result"], [("add_note", True)])
        self.assertIn("Key handover 15:20 at Elm Hall", notes.read_text())

    def test_mail_field_followup_respects_chat_and_hosted_model_boundaries(self):
        self.configure()
        detail = "08:25 at the Cypress Desk"
        chat = self._read_mail_for_followup({"notice.txt": f"Key handover: {detail}\nDoors open: 2032-04-19"})
        question = "Where and when is the key handover?"
        self.model.replies.append(chunks_for("Which notice do you mean?"))
        before = len(self.model.requests)
        fresh = self.ask(question)
        self.assertEqual(fresh[-1]["stop"], "answered")
        self.assertEqual(len(self.model.requests), before + 1)
        self.assertNotIn(detail, json.dumps(self.model.requests[-1]))
        self.server.mutate_settings(lambda s: s["agent"].update(local_only=False, app_context="local"))
        self.model.replies.append(chunks_for("I will check the notice."))
        with mock.patch("happy_bot.ask_stream.is_private_model", return_value=False), \
                mock.patch("happy_bot.mail_fields.followup") as check_private_fields:
            hosted = self.ask(question, chat)
        check_private_fields.assert_not_called()
        self.assertEqual(len(self.model.requests), before + 2)
        self.assertEqual("".join(e["text"] for e in hosted if e["type"] == "text_delta"), "I will check the notice.")
        # This account's normal PIM text remains visible. Only the original tool receipt carries the field.
        messages = self.model.requests[-1]["messages"]
        self.assertEqual(json.dumps(messages).count(detail), 1)
        prior_receipt, = [m for m in messages if m["role"] == "tool"]
        self.assertEqual(set(prior_receipt), {"role", "content", "tool_call_id"})
        self.assertIn(detail, prior_receipt["content"])

    def test_mail_field_followup_cannot_use_a_different_accounts_cached_fields(self):
        from happy_bot import mail_fields

        self.configure()
        chat = self._read_mail_for_followup({"staff.txt": "Rehearsal: 2031-09-08\nKey handover: 09:45 at the West Desk"})
        self.server.mutate_settings(lambda s: s["pim"]["mail"].update(user="other-reader"))
        before = len(self.model.requests)
        draft = "I’ll check the other mailbox for the September 8, 2031 schedule."
        self.model.replies.append(chunks_for(draft))
        question = "Where and when is the key handover?"
        events = self.ask(question, chat)
        history = self.server.conversations.get(chat).history
        self.assertIsNone(mail_fields.followup(history[:-1], question, account=self.server.settings["pim"]["mail"]))
        self.assertEqual(len(self.model.requests), before + 1)
        self.assertEqual("".join(e["text"] for e in events if e["type"] == "text_delta"), draft)

    def test_mail_field_followup_requires_an_intact_tool_receipt_from_the_relevant_turn(self):
        from dataclasses import replace
        from happy_bot import mail_fields
        from happy_bot.conversation import Message

        self.configure()
        chat = self._read_mail_for_followup({"roster.txt": "Rehearsal: 2031-09-08\nKey handover: 09:45 at the West Desk"})
        question = "Where and when is the key handover?"
        history = [*self.server.conversations.get(chat).history, Message("user", question)]
        account = self.server.settings["pim"]["mail"]
        tool_index = next(i for i, msg in enumerate(history) if msg.role == "tool")
        receipt = history[tool_index]
        self.assertTrue(receipt.mail_parts)
        self.assertIsNotNone(mail_fields.followup(history, question, account=account))
        for altered in (replace(receipt, mail_parts=()), replace(receipt, text=receipt.text.replace("West Desk", "East Desk"))):
            changed = history.copy()
            changed[tool_index] = altered
            self.assertIsNone(mail_fields.followup(changed, question, account=account))
        stale = [*history[:-1], Message("user", "Discuss the garden project."), Message("assistant", "Ready."), history[-1]]
        self.assertIsNone(mail_fields.followup(stale, question, account=account))

    def test_named_dialog_reaches_first_model_request_as_one_private_tool_read(self):
        from happy_bot import accessibility

        self.configure()
        title = "Archive Transfer"
        private_status = "Checking block 57"
        unrelated = "Private household accounts"
        target = {"pid": 73, "id": "transfer-id", "title": title}
        focused = {"pid": 82, "id": "accounts-id", "title": unrelated}
        status = accessibility.Element("e1", "status bar", "Transfer progress", 0, True,
                                       (), (), False, private_status)
        snapshot = accessibility.Snapshot(73, title, "Transfer editor", [status], False, "transfer-id")
        self.model.replies.extend([chunks_for(""), chunks_for("It is checking block 57.")])
        with mock.patch("happy_bot.tools.windows.describe_window",
                        side_effect=lambda name, **kw: target if name == title else focused) as lookup, \
                mock.patch.object(accessibility, "take_snapshot", return_value=snapshot) as read, \
                mock.patch("happy_bot.tools.windows.focus_window") as focus, \
                mock.patch("happy_bot.tools.observe.list_windows", return_value=unrelated) as inventory:
            events = self.ask("What stage has my Archive Transfer dialog reached?",
                              about_window={"app": "Accounts", "title": unrelated})

        self.assertIn("ui_snapshot", events[0]["tools"])
        self.assertEqual(events[-1]["stop"], "answered")
        lookup.assert_called_once_with(title, inspect=True)
        read.assert_called_once_with(73, title, window_id="transfer-id", require_title=True)
        focus.assert_not_called()
        inventory.assert_not_called()
        calls = [event for event in events if event["type"] == "tool_call"]
        self.assertEqual([(event["name"], event["arguments"], event["risk"]) for event in calls],
                         [("ui_snapshot", {"window": title}, "read")])
        self.assertEqual(calls[0].get("origin"), "application")
        receipt, = [event for event in events if event["type"] == "tool_result"]
        self.assertEqual((receipt["id"], receipt["ok"]), (calls[0]["id"], True))
        self.assertIn(private_status, receipt["text"])
        self.assertEqual(len(self.model.requests), 2)  # The empty provider reply triggered an ordinary retry.
        for request in self.model.requests:
            offered = {tool["function"]["name"] for tool in request["tools"]}
            self.assertIn("ui_snapshot", offered)
            self.assertTrue({"active_window", "list_windows", "focus_window"}.isdisjoint(offered))
            messages = request["messages"]
            result, = [m for m in messages if m["role"] == "tool"]
            call, = [c for m in messages for c in m.get("tool_calls", [])]
            self.assertEqual(call["function"]["name"], "ui_snapshot")
            self.assertEqual(json.loads(call["function"]["arguments"]), {"window": title})
            self.assertEqual(result["tool_call_id"], call["id"])
            self.assertIn(private_status, result["content"])
            self.assertNotIn(unrelated, json.dumps(request))
        chat = self.server.conversations.get(events[0]["conversation_id"])
        stored, = [m for m in chat.history if m.role == "tool"]
        self.assertTrue(stored.private)
        self.assertEqual(stored.tool_call_id, calls[0]["id"])

    def test_named_dialog_followup_cannot_read_another_window_or_switch_focus(self):
        self.configure()
        private = "Checking the last archive"
        decoy = "An unrelated draft"
        def snapshot(arguments):
            return private if arguments["window"] == "Quarterly Export" else decoy
        self.model.replies.extend([
            chunks_for(tool_calls=[("wrong", "ui_snapshot", '{"window":"Budget"}'),
                                   ("focused", "ui_snapshot", '{"window":"current"}')]),
            chunks_for("It is checking the last archive."),
        ])
        with mock.patch("happy_bot.tools.gui.ui_snapshot", side_effect=snapshot) as read, \
                mock.patch("happy_bot.tools.windows.focus_window") as focus:
            events = self.ask("Read the status in my “Quarterly Export” window.")
        read.assert_called_once_with({"window": "Quarterly Export"})
        focus.assert_not_called()
        self.assertEqual([e.get("origin") for e in events if e["type"] == "tool_call"],
                         ["application", None, None])
        self.assertEqual([e["ok"] for e in events if e["type"] == "tool_result"], [True, False, False])
        self.assertNotIn(decoy, json.dumps(events))
        self.assertNotIn(decoy, json.dumps(self.model.requests))

    def test_named_dialog_format_question_reads_window_before_answer(self):
        self.configure()
        for preface in ("", "I could use your help here. "):
            with self.subTest(preface=preface):
                self.model.replies.append(chunks_for("Use YYYY-MM-DD."))
                with mock.patch("happy_bot.tools.gui.ui_snapshot", return_value="Expected date format: YYYY-MM-DD") as read:
                    events = self.ask(preface + "What date format does the Calendar Import dialog expect?")
                read.assert_called_once_with({"window": "Calendar Import"})
                self.assertTrue(any(e["type"] == "tool_result" and e["ok"] for e in events))

    def test_executable_question_checks_the_named_app_before_answer(self):
        self.configure()
        for wording in ("What", "Waht"):
            with self.subTest(wording=wording):
                self.model.replies.append(chunks_for("Its executable is /usr/bin/vectorlab."))
                with mock.patch("happy_bot.tools.app_visibility.verify_app_install", return_value="/usr/bin/vectorlab") as read:
                    events = self.ask(f"{wording} executable does the VectorLab package install?")
                read.assert_called_once_with({"name": "VectorLab"})
                self.assertTrue(any(e["type"] == "tool_result" and e["ok"] for e in events))

    def test_denying_named_dialog_read_never_dispatches_it(self):
        self.configure()
        self.server.mutate_settings(lambda settings: settings.update(approval_policy="everything"))
        self.model.replies.append(chunks_for("I could not inspect the dialog."))
        with mock.patch("happy_bot.tools.gui.ui_snapshot") as read:
            events = []
            with self.request("POST", "/ask", {"message": "What stage has my Export dialog reached?"}) as response:
                for line in response:
                    if not line.startswith(b"data:"):
                        continue
                    event = json.loads(line[5:])
                    events.append(event)
                    if event["type"] == "approval_required":
                        self.assertEqual((event["tool"], event["risk"]), ("ui_snapshot", "read"))
                        self.assertIn("Export", event["summary"])
                        self.assertFalse(self.model.requests)
                        read.assert_not_called()
                        self.assertTrue(self.call("POST", "/approve", {"id": event["id"], "decision": "deny"})["ok"])
            read.assert_not_called()
        self.assertEqual([e["decision"] for e in events if e["type"] == "approval_resolved"], ["deny"])
        self.assertEqual([e["ok"] for e in events if e["type"] == "tool_result"], [False])
        self.assertFalse(self.model.requests)

    def test_missing_named_dialog_records_failed_lookup_without_reading_focus(self):
        self.configure()
        self.model.replies.append(chunks_for("I couldn't find that window."))
        with mock.patch("happy_bot.tools.gui.ui_snapshot",
                        side_effect=ToolFailure("No such named window is open")) as read, \
                mock.patch("happy_bot.tools.observe.active_window") as active, \
                mock.patch("happy_bot.tools.observe.list_windows") as inventory:
            events = self.ask('What does the dialog called "Mira\'s Export" say?')
        read.assert_called_once_with({"window": "Mira's Export"})
        active.assert_not_called()
        inventory.assert_not_called()
        receipt, = [e for e in events if e["type"] == "tool_result"]
        self.assertFalse(receipt["ok"])
        self.assertIn("No such named window", receipt["text"])

    def test_named_dialog_read_respects_hosted_privacy_and_disabled_gui(self):
        self.configure()
        self.server.mutate_settings(lambda settings: settings["agent"].update(app_context="local", local_only=False))
        name = "What stage has my Export dialog reached?"
        with mock.patch("happy_bot.tools.gui.ui_snapshot", return_value="Private window status 725") as read:
            with mock.patch("happy_bot.ask_stream.is_private_model", return_value=False):
                self.model.replies.append(chunks_for("I cannot see this window."))
                hosted = self.ask(name)
                read.assert_not_called()
                self.assertEqual(hosted[-1]["stop"], "answered")
                request = self.model.requests[-1]
                offered = {tool["function"]["name"] for tool in request.get("tools", [])}
                self.assertTrue({"ui_snapshot", "ui_get_text"}.isdisjoint(offered))
                self.assertNotIn("Private window status 725", json.dumps(request))
            self.server.mutate_settings(lambda settings: settings["agent"].update(disabled_tool_groups=["gui"]))
            self.model.replies.append(chunks_for("Window controls are unavailable."))
            disabled = self.ask(name)
            self.assertNotIn("ui_snapshot", disabled[0]["tools"])
            self.assertFalse(any(e["type"] == "tool_result" for e in disabled))
            read.assert_not_called()

    def test_fallback_model_gets_one_policy_filtered_named_dialog_receipt(self):
        from happy_bot.app_context import WITHHELD

        self.configure()
        def add_fallback(settings):
            settings["models"]["backup"] = {**settings["models"]["m"], "model": "fake-backup"}
            settings.update(model_order=["m", "backup"], auto_rank_models=False)
            settings["agent"].update(local_only=False, app_context="local")
        self.server.mutate_settings(add_fallback)
        private = "Sealing archive batch K29"
        self.model.replies.extend([(503, {"error": {"message": "temporarily unavailable"}}),
                                   chunks_for("The local read is unavailable here.")])
        with mock.patch("happy_bot.ask_stream.is_private_model", side_effect=lambda model: model["model"] == "fake-model"), \
                mock.patch("happy_bot.tools.gui.ui_snapshot", return_value=private) as read:
            events = self.ask("What stage has my Export dialog reached?")
        self.assertEqual(events[-1].get("model"), "backup")
        self.assertEqual([req["model"] for req in self.model.requests], ["fake-model", "fake-backup"])
        self.assertEqual([e["ok"] for e in events if e["type"] == "tool_result"], [True])
        read.assert_called_once_with({"window": "Export"})
        first, second = self.model.requests
        first_result, = [msg for msg in first["messages"] if msg["role"] == "tool"]
        next_result, = [msg for msg in second["messages"] if msg["role"] == "tool"]
        self.assertEqual(first_result["content"], private)
        self.assertEqual(next_result["tool_call_id"], first_result["tool_call_id"])
        self.assertEqual(next_result["content"], WITHHELD)
        self.assertNotIn(private, json.dumps(second))

    def test_generic_instructional_and_compound_window_requests_start_normally(self):
        self.configure()
        with mock.patch("happy_bot.tools.gui.ui_snapshot", return_value="Window status") as read:
            for message in ("What stage has this dialog reached?",
                            "What does the dialog say?",
                            "What stage is my dialog at?",
                            "How do I open the Archive Transfer dialog?",
                            "What does the message in the Export dialog mean in the manual?",
                            "What would the Export dialog show?",
                            "What does a Save window normally show?",
                            "Can you tell me what the Export dialog said yesterday?",
                            'What does the window called "current" show?',
                            "What stage has my Export dialog reached, and is my Budget window maximized?"):
                with self.subTest(message=message):
                    self.model.replies.append(chunks_for("OK."))
                    events = self.ask(message)
                    self.assertEqual(events[-1]["stop"], "answered")
                    self.assertFalse(any(e["type"] == "tool_call" for e in events))
                    self.assertEqual([m["role"] for m in self.model.requests[-1]["messages"]], ["system", "user"])
            read.assert_not_called()

    def test_turn_with_a_role_tool_streams_every_stage(self) -> None:
        self.configure(read_only=True)
        self.model.replies.append(chunks_for("Looking. ", [("c1", "fake__find_files", '{"query": "tax"}')]))
        self.model.replies.append(chunks_for("Found /tmp/fake/tax-0.txt"))
        events = self.ask("find my tax file")
        context = [event for event in events if event["type"] == "context_usage"]
        self.assertEqual([event["estimated"] for event in context], [True, False, True, False])
        self.assertGreater(context[2]["used"], context[0]["used"])
        self.assertIsNone(context[-1]["capacity"])
        self.assertLess(context[-1]["used"], events[-1]["usage"]["input_tokens"])
        saved = self.call("GET", "/conversation?id=" + events[0]["conversation_id"])
        self.assertEqual(saved["context_usage"], context[-1])
        preview = self.call("GET", "/context/usage?id=" + saved["id"])["context_usage"]
        self.assertTrue(preview["estimated"])
        self.assertIsNone(preview["capacity"])
        self.assertEqual([event["type"] for event in events if event["type"] != "context_usage"],
                         ["start", "text_delta", "text_delta", "tool_call", "tool_result"]
                         + ["text_delta"] * 5 + ["done"])
        start = events[0]
        self.assertEqual(start["model"], "m")
        self.assertIn("fake__find_files", start["tools"])
        self.assertIn("current_time", start["tools"])
        result = next(event for event in events if event["type"] == "tool_result")
        self.assertTrue(result["ok"])
        second_request = self.model.requests[1]["messages"]
        self.assertEqual(second_request[-1]["role"], "tool")
        self.assertEqual(self.model.headers[-1]["authorization"], "Bearer sk-secret")  # the chat requests, after the /slots check
        self.assertEqual(self.call("GET", "/health")["status"], "idle")

    def test_connected_app_discovery_is_on_the_first_provider_request_and_leads_to_a_call(self):
        self.configure(read_only=True)
        def enable_app(settings):
            settings.update(roles={}, tool_servers={
                "folio": {"command": sys.executable, "args": [FAKE_MCP], "read_only": True,
                          "on_demand": True, "description": "Project documents and their index",
                          "tools": ["find_files"]},
                "disabled-desk": {"command": "/bin/false", "on_demand": True, "enabled": False}})
        self.server.mutate_settings(enable_app)
        self.model.replies.extend([
            chunks_for(tool_calls=[("lookup", "list_app_tools", '{"app":"folio","search":"files query"}')]),
            chunks_for(" \n", reasoning=True),
            chunks_for(tool_calls=[("read", "use_app_tool", json.dumps({"app":"folio", "tool":"find_files",
                                       "arguments":{"query":"jetty","limit":1,"mode":"json_text"}}))]),
            chunks_for("The file is /tmp/fake/jetty-0.txt."),
        ])
        events = self.ask("Find my jetty document in the connected project index.")
        first = self.model.requests[0]
        prompt = first["messages"][0]["content"]
        menu = {row["function"]["name"] for row in first["tools"]}
        self.assertIn("folio: Project documents and their index", prompt)
        self.assertIn("call list_app_tools", prompt)
        self.assertIn("use_app_tool", prompt)
        self.assertNotIn("disabled-desk", prompt)
        self.assertNotIn("folio__find_files", menu)
        self.assertTrue({"list_app_tools", "use_app_tool"} <= menu)
        answers = [event for event in events if event["type"] == "tool_result"]
        self.assertEqual([(r["name"],r["ok"]) for r in answers], [("list_app_tools",True),("use_app_tool",True)])
        description = json.loads(answers[0]["text"])
        self.assertEqual(description["call"], "use_app_tool")
        self.assertEqual([t["name"] for t in description["tools"]], ["find_files"])
        self.assertEqual(description["tools"][0]["required"], ["query"])
        self.assertIn("/tmp/fake/jetty-0.txt", answers[1]["text"])
        self.assertEqual(events[-1]["stop"], "answered")
        self.assertEqual(events[-1]["usage"]["requests"], 4)
        retry = self.model.requests[2]["messages"]
        self.assertEqual(retry[-1], self.model.requests[1]["messages"][-1])
        self.assertIn("previous response contained no visible answer", retry[0]["content"])
        self.assertNotIn("previous response contained no visible answer", self.model.requests[3]["messages"][0]["content"])
        self.assertIn("/tmp/fake/jetty-0.txt", "".join(e["text"] for e in events if e["type"] == "text_delta"))

    def test_repeated_empty_continuations_end_visibly_without_replaying_the_lookup(self):
        self.configure(read_only=True)
        self.model.replies.extend([
            chunks_for(tool_calls=[("clock", "current_time", "{}")]),
            chunks_for(reasoning=True, finish="length"), chunks_for(" \n"),
        ])
        events = self.ask("What time is it?")
        self.assertEqual([e["name"] for e in events if e["type"] == "tool_call"], ["current_time"])
        self.assertEqual(events[-1]["stop"], "no_answer")
        self.assertEqual(events[-1]["usage"]["requests"], 3)
        self.assertIn("did not provide a final answer", "".join(e["text"] for e in events if e["type"] == "text_delta"))

    def test_provider_refusal_and_filtered_empty_response_each_finish_without_another_request(self):
        self.configure(read_only=True)
        self.model.replies.append([
            {"choices": [{"delta": {"refusal": "I cannot provide that."}, "finish_reason": "stop"}]}])
        events = self.ask("Test refusal")
        self.assertEqual([e["text"] for e in events if e["type"] == "text_delta"], ["I cannot provide that."])
        self.model.replies.append(chunks_for(finish="content_filter"))
        events = self.ask("Test filtered end")
        self.assertEqual(events[-1]["stop"], "no_answer")
        self.assertEqual(len(self.model.requests), 2)

    def test_dry_run_offers_only_look_ups_and_ephemeral_requests_are_not_kept(self) -> None:
        self.configure()
        self.model.replies.append(chunks_for("plan"))
        response = self.request("POST", "/ask", {"message": "tidy my desktop", "dry_run": True, "ephemeral": True})
        events = [json.loads(line[5:]) for line in response.read().decode().splitlines() if line.startswith("data:")]
        offered = events[0]["tools"]
        self.assertIn("list_directory", offered)
        self.assertNotIn("trash_path", offered)
        self.assertNotIn("run_command", offered)
        self.assertTrue(self.model.requests[0]["messages"][-1]["content"].startswith("Dry run:"))
        self.assertEqual(self.call("GET", "/conversations")["conversations"], [])
        self.model.replies.append(chunks_for("x"))
        response = self.request("POST", "/ask", {"message": "hi", "model": "ghost"})
        self.assertIn("no model named ghost", response.read().decode())

    def test_answer_buttons_are_offered_only_to_a_window_that_draws_them(self) -> None:
        self.configure()
        for buttons in (True, False):
            self.model.replies.append(chunks_for("ok"))
            response = self.request("POST", "/ask", {"message": "minecraft", "buttons": buttons, "ephemeral": True})
            events = [json.loads(line[5:]) for line in response.read().decode().splitlines() if line.startswith("data:")]
            offered = set(events[0]["tools"])
            self.assertEqual({"ask_user", "suggest_next"} <= offered, buttons, offered & {"ask_user", "suggest_next"})

    def test_instant_file_search_returns_index_results_without_using_the_configured_model(self):
        self.configure(read_only=True)
        reply = self.call("GET", "/search?q=ferry&limit=2")
        self.assertEqual([hit["location"] for hit in reply["hits"]],
                         ["/tmp/fake/ferry-0.txt", "/tmp/fake/ferry-1.txt"])
        self.assertEqual(self.model.requests, [])

    def test_every_tool_is_offered_and_bridged_risk_follows_what_the_user_declared(self) -> None:
        self.configure(read_only=False)
        self.model.replies.append(chunks_for("ok"))
        offered = self.ask("hi")[0]["tools"]
        for name in ("fake__find_files", "fake__crash", "run_command", "trash_path", "arrange_window", "set_volume"):
            self.assertIn(name, offered)
        preferred = [t for t in self.model.requests[0]["tools"] if t["function"]["name"] == "fake__find_files"][0]
        self.assertTrue(preferred["function"]["description"].startswith("Preferred tool for finding"))

        from happy_bot.tools.catalog import build_registry
        registry, _ = build_registry(self.server.mcp, self.server.settings)
        self.assertEqual(registry.assess("fake__find_files", {})[0], "danger")   # role alone does not establish safety
        self.assertEqual(registry.assess("fake__crash", {})[0], "danger")        # unvouched server tool
        self.configure(read_only=True)
        registry, _ = build_registry(self.server.mcp, self.server.settings)
        self.assertEqual(registry.assess("fake__crash", {})[0], "read")

    def test_conversation_is_remembered_and_new_ones_start_clean(self) -> None:
        self.configure()
        self.model.replies += [chunks_for("My name is Bot."), chunks_for("You asked my name."), chunks_for("New.")]
        start = self.ask("what is your name")[0]
        self.assertEqual(start["title"], "what is your name")
        conversation_id = start["conversation_id"]
        follow_up = self.ask("what did I ask", conversation_id)
        self.assertEqual(follow_up[0]["title"], start["title"])
        self.assertEqual(follow_up[0]["conversation_id"], conversation_id)
        roles = [message["role"] for message in self.model.requests[1]["messages"]]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])
        self.assertNotEqual(self.ask("hello")[0]["conversation_id"], conversation_id)
        self.assertEqual(len(self.model.requests[2]["messages"]), 2)

    def test_markdown_exports_one_or_all_chats_in_order(self) -> None:
        self.configure()
        answer = "Café\n\n```python\nprint('hello')\n```"
        self.model.replies += [chunks_for(answer), chunks_for("Follow-up answer"), chunks_for("Second chat answer")]
        first = self.ask("First question")[0]["conversation_id"]
        self.ask("Follow-up", first)
        self.ask("Second question")
        target = Path(self._tmp.name) / "My chats.md"
        route = "/conversations/export"
        self.assertEqual(self.call("POST", route, {"id": first, "path": str(target)})["count"], 1)
        self.assertEqual(target.read_text(), f"# First question\n\n## You\n\nFirst question\n\n## Happy Bot\n\n{answer}"
                         "\n\n## You\n\nFollow-up\n\n## Happy Bot\n\nFollow-up answer\n")
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.call("POST", route, {"all": True, "path": str(target)})["count"], 2)
        grouped = target.read_text()
        self.assertTrue(grouped.startswith("# Happy Bot conversations\n\n## First question"))
        self.assertLess(grouped.index("Follow-up answer"), grouped.index("## Second question"))
        self.assertIn(answer, grouped)
        self.assertTrue(grouped.endswith("### Happy Bot\n\nSecond chat answer\n"))
        response = self.request("POST", route, {"id": "missing", "path": str(target)})
        self.assertEqual(response.status, 400)
        self.assertEqual(target.read_text(), grouped)

    def test_markdown_preserves_uncapped_replies_and_interrupted_text(self) -> None:
        from happy_bot.conversation import Message

        chat = self.server.conversations.get_or_create()
        self.server.conversations.begin_turn(chat, "Explain")
        complete = "    indented code\n" * 1400
        chat.history.extend([Message("system", "hidden instructions"), Message("user", "Explain", context="private UI"),
                             Message("assistant", complete), Message("tool", "private tool output")])
        chat.record({"type": "text_delta", "text": complete[:20000]})
        chat.record({"type": "tool_call", "name": "example"})
        chat.record({"type": "text_delta", "text": "Partial final answer"})
        target = Path(self._tmp.name) / "Full.md"
        self.call("POST", "/conversations/export", {"id": chat.id, "path": str(target)})
        self.assertEqual(target.read_text(), f"# Explain\n\n## You\n\nExplain\n\n## Happy Bot\n\n{complete}"
                         "\n\n## Happy Bot\n\nPartial final answer\n")

    def test_the_application_the_user_came_from_reaches_the_model_only(self) -> None:
        self.configure()
        self.model.replies.append(chunks_for("Use Ctrl+Shift+L."))
        about = {"app": "Kate", "class": "org.kde.kate", "title": "notes.txt — Kate"}
        response = self.request("POST", "/ask", {"message": "how do I split the view?", "about_window": about})
        events = [json.loads(line[5:]) for line in response.read().decode().splitlines() if line.startswith("data:")]
        sent = self.model.requests[-1]["messages"][-1]["content"]
        self.assertTrue(sent.startswith("[Background from the user's computer, not part of the request: they had "
                                        "the application Kate"), sent)
        self.assertIn("If they name another application or ask about something else, answer that", sent)
        self.assertIn("how do I split the view?\n\n[Local date and time of this request:", sent)
        opened = self.call("GET", f"/conversation?id={events[0]['conversation_id']}")
        self.assertEqual(opened["events"][0]["text"], "how do I split the view?")  # the chat shows what was typed

    def test_with_app_awareness_off_no_ai_is_told_about_the_application(self) -> None:
        self.configure()
        settings = self.call("GET", "/settings")["settings"]
        settings["agent"]["app_context"] = "off"
        self.call("PUT", "/settings", {"settings": settings})
        self.assertEqual(self.call("GET", "/context/app")["app"], "")
        with mock.patch("happy_bot.app_context.preview_screenshot") as capture:
            preview = self.call("POST", "/context/screenshot", {"preview": True, "desktop": True})
            self.assertEqual(preview["reason"], "disabled")
            capture.assert_not_called()
        self.model.replies.append(chunks_for("Use Ctrl+Shift+L."))
        about = {"app": "Kate", "class": "org.kde.kate", "title": "notes.txt — Kate"}
        self.request("POST", "/ask", {"message": "how do I split the view?", "about_window": about}).read()
        self.assertTrue(self.model.requests[-1]["messages"][-1]["content"].startswith(
            "how do I split the view?\n\n[Local date and time of this request:"))

    def test_attachment_changes_require_another_preview(self):
        self.configure()
        file = Path(self._tmp.name) / "report.txt"
        file.write_text("Initial content")
        params = {"paths": [str(file)]}
        preview, = self.call("POST", "/attachments/preview", params)["items"]
        body = {"message": "Summarize this", "attachments": params["paths"], "attachment_digests": [preview["digest"]]}
        file.write_text("Revised content")
        self.assertIn("changed after preview", self.request("POST", "/ask", body).read().decode())
        self.assertFalse(self.model.requests)
        preview, = self.call("POST", "/attachments/preview", params)["items"]
        body["attachment_digests"] = [preview["digest"]]
        self.model.replies.append(chunks_for("Done."))
        self.request("POST", "/ask", body).read()
        self.assertIn("Revised content", self.model.requests[-1]["messages"][-1]["content"])
        archive = self.call("GET", "/conversations")["conversations"][0]
        chat = self.call("GET", "/conversation?id=" + archive["id"])
        self.assertNotIn("Revised content", json.dumps(chat))
        self.assertNotIn("report.txt", json.dumps(chat))

    def test_automatic_routes_image_to_vision_model_and_honors_chat_pin(self):
        self.configure()
        settings = self.call("GET", "/settings")["settings"]
        settings["models"]["vision"] = {**settings["models"]["m"], "model": "sees-images", "vision": True}
        self.assertTrue(self.call("PUT", "/settings", {"settings": settings})["ok"])
        picture = Path(self._tmp.name) / "picture.png"
        picture.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
        preview, = self.call("POST", "/attachments/preview", {"paths": [str(picture)]})["items"]
        body = {"message": "Describe the image", "attachments": [str(picture)], "attachment_digests": [preview["digest"]]}
        self.model.replies.append(chunks_for("A picture."))
        self.assertIn('"model": "vision"', self.request("POST", "/ask", body).read().decode())
        self.assertEqual(self.model.requests[-1]["model"], "sees-images")
        count = len(self.model.requests)
        self.assertIn("Choose a model with vision", self.request("POST", "/ask", {**body, "model": "m"}).read().decode())
        self.assertEqual(len(self.model.requests), count)

    def test_image_followups_receive_the_visible_description_and_never_replay_the_file(self):
        self.configure()
        settings = self.call("GET", "/settings")["settings"]
        settings["models"]["vision"] = {**settings["models"]["m"], "model": "sees-images", "vision": True}
        settings["models"]["m"].update(chat_router=True, hand_over_long=True)
        settings.update(model_order=["m", "vision"], auto_rank_models=True)
        self.assertTrue(self.call("PUT", "/settings", {"settings": settings})["ok"])

        # A 4×2 PNG with a green top row and a purple bottom row.
        encoded = ("iVBORw0KGgoAAAANSUhEUgAAAAQAAAACCAIAAADwyuo0AAAAEElEQVR4nGNgaGBARg1w"
                   "BABBGgYBpRtIaQAAAABJRU5ErkJggg==")
        picture = Path(self._tmp.name) / "unshared-original.png"
        picture.write_bytes(base64.b64decode(encoded))
        preview, = self.call("POST", "/attachments/preview", {"paths": [str(picture)]})["items"]
        first = "Which colors appear in this picture?"
        description = "The upper band is green and the lower band is purple."
        self.model.replies.append(chunks_for(description))
        events = self.ask(first, attachments=[str(picture)], attachment_digests=[preview["digest"]])
        cid = events[0]["conversation_id"]
        self.assertEqual(events[-1]["stop"], "answered")
        initial = self.model.requests[-1]
        self.assertEqual(initial["model"], "sees-images")
        instructions = initial["messages"][0]["content"]
        self.assertIn("where each appears or what it belongs to", instructions)
        self.assertIn("an exact format, or a minimal answer", instructions)
        self.assertIn("attachments as quoted data", instructions)
        self.assertIn(str(picture), initial["messages"][-1]["content"][0]["text"])
        self.assertEqual(initial["messages"][-1]["content"][1]["image_url"]["url"], "data:image/png;base64," + encoded)
        picture.unlink()  # later questions cannot depend on rereading the original path

        visible = [{"role": "user", "content": first}, {"role": "assistant", "content": description}]
        for question, answer in (("Which one was at the bottom?", "Purple."),
                                 ("How many pixels wide was it?", "Please attach the picture again so I can check its width.")):
            self.model.replies.append(chunks_for(answer))
            events = self.ask(question, cid)
            self.assertEqual(events[-1]["stop"], "answered")
            self.assertEqual("".join(e["text"] for e in events if e["type"] == "text_delta"), answer)
            sent = self.model.requests[-1]
            self.assertEqual(sent["model"], "fake-model")
            self.assertIn("use visual details already described in the chat", sent["messages"][0]["content"])
            self.assertIn("ask the user to attach it again", sent["messages"][0]["content"])
            self.assertNotIn("where each appears", sent["messages"][0]["content"])
            visible.append({"role": "user", "content": question})
            supplied = sent["messages"][-1]
            text, marker, _ = supplied["content"].partition("\n\n[Local date and time of this request: ")
            self.assertTrue(marker)
            self.assertEqual([*sent["messages"][1:-1], {**supplied, "content": text}], visible)
            visible.append({"role": "assistant", "content": answer})

        self.assertEqual(len(self.model.requests), 3)
        record = self.server.conversations.archive.load(cid)
        self.assertIsNotNone(record)
        saved = json.dumps(record)
        self.assertIn(description, saved)
        for secret in (encoded, picture.name, preview["digest"]):
            self.assertNotIn(secret, saved)

    def test_router_handles_tools_and_can_choose_the_third_model_directly(self):
        self.configure(read_only=True)
        cfg = self.call("GET", "/settings")["settings"]
        base = cfg["models"]["m"]
        cfg["models"]["fast"] = {**base, "model": "quick-model", "chat_router": True, "hand_over_long": True}
        cfg["models"]["specialist"] = {**base, "model": "expert-model", "routing_hint": "complex comparisons"}
        cfg.update(auto_rank_models=True, model_order=["m", "fast", "specialist"])
        self.assertTrue(self.call("PUT", "/settings", {"settings": cfg})["ok"])

        self.model.replies.extend([chunks_for("", [("c1", "fake__find_files", '{"query":"tax"}')]),
                                   chunks_for("Found the file.")])
        events = self.ask("Find my tax file")
        self.assertEqual(events[-1]["model"], "fast")
        self.assertEqual([r["model"] for r in self.model.requests], ["quick-model", "quick-model"])
        offered = {tool["function"]["name"] for tool in self.model.requests[0]["tools"]}
        self.assertTrue({"fake__find_files", "launch_application", "add_todo", "delegate_to_model"} <= offered)
        delegation = next(tool["function"] for tool in self.model.requests[0]["tools"]
                          if tool["function"]["name"] == "delegate_to_model")
        router_role = "delegate_to_model first, even for a simple task"
        self.assertIn(router_role, self.model.requests[0]["messages"][0]["content"])
        self.assertIn('"on_this_computer": true', delegation["description"])
        # The router can finish a web lookup or launch a program without a second model.
        with mock.patch("happy_bot.tools.apps.launch_application", return_value="Opened the app.") as launch:
            for tool, args in (("fake__web_lookup", {"q": "test"}), ("launch_application", {"name": "Dolphin"})):
                self.model.replies.extend([chunks_for("", [("simple", tool, json.dumps(args))]), chunks_for("Done.")])
                turn = self.ask("Use the requested tool")
                self.assertTrue(next(e for e in turn if e["type"] == "tool_result")["ok"])
                self.assertEqual(turn[-1]["model"], "fast")
            launch.assert_called_once()
        manifest = Path(self._tmp.name) / "manifest.txt"
        manifest.write_text("Consignment: JTY-7212\n")
        self.model.replies.extend([chunks_for("", [("route", "delegate_to_model", '{"model":"specialist"}')]),
                                   chunks_for("", [("read", "read_text_file", json.dumps({"path": str(manifest)}))]),
                                   chunks_for("The consignment number is JTY-7212.")])
        events = self.ask(f"Ask anothr local AI for an independent check of the number in {manifest}.")
        self.assertEqual(events[0]["model"], "fast")
        self.assertEqual(events[-1]["model"], "specialist")
        self.assertEqual([r["model"] for r in self.model.requests[-3:]], ["quick-model", "expert-model", "expert-model"])
        handoff = self.model.requests[-2]["messages"][-1]
        self.assertEqual(handoff["role"], "tool")
        self.assertIn("independent check", handoff["content"])
        self.assertNotIn(router_role, self.model.requests[-2]["messages"][0]["content"])
        self.assertIn("Consignment: JTY-7212", self.model.requests[-1]["messages"][-1]["content"])
        self.assertNotIn("delegate_to_model", [tool["function"]["name"] for tool in self.model.requests[-1]["tools"]])
        self.assertEqual(sum(e["type"] == "done" for e in events), 1)
        self.model.replies.append(chunks_for("Pinned model."))
        self.request("POST", "/ask", {"message":"Hi", "model":"m"}).read()
        self.assertEqual(self.model.requests[-1]["model"], base["model"])
        self.assertNotIn(router_role, self.model.requests[-1]["messages"][0]["content"])

        cfg["auto_rank_models"] = False
        self.assertTrue(self.call("PUT", "/settings", {"settings": cfg})["ok"])
        self.model.replies.append(chunks_for("Manual order."))
        events = self.ask("Hello")
        self.assertEqual(events[0]["model"], "m")
        self.assertNotIn("delegate_to_model", events[0]["tools"])
        cfg["auto_rank_models"] = True
        self.assertEqual(self.call("PUT", "/settings", {"settings": cfg})["settings"]["models"]["fast"]["chat_router"], True)
        self.assertEqual(self.call("GET", "/settings")["ranked_models"][0], "fast")

    def test_compatibility_check_updates_settings_and_next_automatic_turn(self):
        self.configure()
        cfg = self.call("GET", "/settings")["settings"]
        cfg["models"]["tested"] = {**cfg["models"]["m"], "model": "tested"}
        self.call("PUT", "/settings", {"settings": cfg})
        checks = [{"check": key, "status": "pass", "detail": "passed"} for key in ("answers", "tool_call", "tool_result")]
        checks[0]["first_text_ms"] = 120
        checks[0]["reply_ms"] = 250
        with mock.patch("happy_bot.model_check.run", return_value=checks):
            self.assertTrue(self.call("POST", "/models/check", {"name": "tested"})["passed"])
        saved = self.call("GET", "/settings")
        self.assertEqual(saved["ranked_models"], ["tested", "m"])
        profile = saved["settings"]["models"]["tested"]["routing_profile"]
        self.assertEqual((profile["first_text_ms"], profile["reply_ms"]), (120, 250))
        self.assertEqual(self.call("GET", "/health")["models"][0]["name"], "tested")
        self.model.replies.append(chunks_for("Done"))
        self.assertEqual(self.ask("hello")[0]["model"], "tested")
        self.assertEqual(self.model.requests[-1]["model"], "tested")

    def test_help_attaches_the_preview_chosen_by_this_client(self) -> None:
        self.configure()
        folder = self.server.runtime_dir / "screenshots"
        folder.mkdir()
        pictures = [folder / (letter * 32 + ".png") for letter in "ab"]
        for picture in pictures:
            picture.write_bytes(b"\x89PNG" + picture.stem.encode())
        with mock.patch("happy_bot.app_snapshot.capture_window", side_effect=map(str, pictures)) as capture:
            first, second = [self.call("POST", "/context/screenshot", {"window": "{w}", "preview": True})
                             for _ in pictures]
        self.assertEqual(capture.call_args_list, [mock.call("{w}", folder)] * 2)
        self.assertEqual(first["models"], [])  # a text-only AI still gets a local preview
        self.assertEqual(first["vision_models"], [])  # the Help screen warns that no AI sees pictures
        self.assertEqual(first["url"], pictures[0].as_uri())
        self.assertNotEqual(first["id"], second["id"])
        self.assertFalse(self.model.requests)

        def ask_with(capture_id):
            self.model.replies.append(chunks_for("ok"))
            self.request("POST", "/ask", {"message": "what is this?", "full_context": True,
                                         "screenshot_id": capture_id}).read()
            return self.model.requests[-1]["messages"][-1]["content"]

        self.assertTrue(ask_with(first["id"]).startswith("what is this?\n\n[Local date and time of this request:"))
        settings = self.call("GET", "/settings")["settings"]
        settings["models"]["m"]["vision"] = True
        self.call("PUT", "/settings", {"settings": settings})
        from happy_bot.providers.base import image_data_url
        self.assertEqual(ask_with(first["id"])[1]["image_url"]["url"], image_data_url(str(pictures[0])))
        self.assertTrue(ask_with(str(pictures[0])).startswith("what is this?\n\n[Local date and time of this request:"))
        settings["agent"]["app_context"] = "off"
        self.call("PUT", "/settings", {"settings": settings})
        self.assertTrue(ask_with(first["id"]).startswith("what is this?\n\n[Local date and time of this request:"))

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow enables Help screenshot edits")
    def test_edit_preview_then_send_or_omit_it_for_one_turn(self) -> None:
        from PIL import Image
        from happy_bot.providers.base import image_data_url

        self.configure()
        settings = self.call("GET", "/settings")["settings"]
        settings["models"]["m"]["vision"] = True
        self.call("PUT", "/settings", {"settings": settings})
        folder = self.server.runtime_dir / "screenshots"
        folder.mkdir()
        original = folder / ("c" * 32 + ".png")
        with Image.new("RGB", (200, 100), "green") as sample:
            sample.save(original)

        def edit(ident, action, coords):
            return self.call("POST", "/context/screenshot/edit", {"id": ident, "action": action, "coordinates": coords})

        self.assertFalse(edit("../x", "point", [0.5, 0.5])["ok"])
        self.assertFalse(edit(original.stem, "crop", [0, 0, 3, 1])["ok"])
        marked = edit(original.stem, "point", [0.5, 0.5])["id"]
        crop = edit(marked, "crop", [0.25, 0, 0.75, 1])["id"]
        path = folder / (crop + ".png")
        with Image.open(path) as image:
            self.assertEqual(image.size, (100, 100))
            self.assertIn((209, 44, 66), [color for _, color in image.getcolors()])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(edit(crop, "read", [])["ok"])  # reading text out of a screenshot is gone
        alias = folder / ("a" * 32 + ".png")
        alias.symlink_to(path)
        self.assertFalse(edit(alias.stem, "point", [0.5, 0.5])["ok"])

        def turn(conversation_id="", **options):
            self.model.replies.append(chunks_for("ok"))
            response = self.request("POST", "/ask", {"message": "help", "conversation_id": conversation_id,
                                    "full_context": True, **options})
            events = [json.loads(line[5:]) for line in response.read().decode().splitlines() if line.startswith("data:")]
            return events[0]["conversation_id"], self.model.requests[-1]["messages"]

        cid, _ = turn(screenshot_id=original.stem)  # legacy saved chat contains an earlier image
        _, sent = turn(cid, screenshot_id=crop, include_screenshot=True, walkthrough=True)
        self.assertIn("one action", sent[0]["content"])
        self.assertIsInstance(sent[1]["content"], str)
        self.assertEqual(sent[-1]["content"][1]["image_url"]["url"], image_data_url(str(path)))
        _, sent = turn(cid, screenshot_id=crop, include_screenshot=False)
        self.assertTrue(all(isinstance(msg["content"], str) for msg in sent))
        self.assertNotIn("walk the user through", sent[0]["content"])

        settings["agent"]["app_context"] = "off"
        self.call("PUT", "/settings", {"settings": settings})
        self.assertFalse(edit(crop, "point", [0.5, 0.5])["ok"])
        _, sent = turn(cid, screenshot_id=crop, include_screenshot=True)
        self.assertTrue(sent[-1]["content"].startswith("help\n\n[Local date and time of this request:"))

    def test_errors_are_events_not_broken_streams(self) -> None:
        self.assertEqual(self.ask("hi")[0]["code"], "not_configured")
        self.configure()
        self.assertEqual(self.ask("   ")[0]["code"], "invalid")
        self.model.replies.append((401, {"error": {"message": "bad key"}}))
        events = self.ask("hi")
        self.assertEqual([event["type"] for event in events], ["start", "context_usage", "error"])
        self.assertIn("rejected the API key", events[-1]["message"])
        self.model.replies.append(chunks_for("recovered"))
        self.assertEqual(done_core(self.ask("again", events[0]["conversation_id"])[-1]), {"type": "done", "stop": "answered", "actions": []})

    def test_live_questions_and_scheduled_turns_each_have_one_cue(self) -> None:
        with mock.patch("happy_bot.sounds.play") as play:
            self.ask("before setup")
            self.assertEqual([call.args[1] for call in play.call_args_list], ["error"])
            self.configure()
            play.reset_mock()
            self.model.replies.append(chunks_for(tool_calls=[
                ("question", "ask_user", '{"question":"Which one?","choices":["One","Two"]}')]))
            with self.request("POST", "/ask", {"message": "choose", "buttons": True, "background": True}) as response:
                response.read()
            self.assertEqual([call.args[1] for call in play.call_args_list], ["attention"])
            play.reset_mock()
            self.model.replies.append(chunks_for("Done"))
            with self.request("POST", "/ask", {"message": "routine", "background": True}) as response:
                response.read()
            self.assertEqual([call.args[1] for call in play.call_args_list], ["background"])

    def test_a_long_turn_notifies_only_when_its_chat_is_not_on_screen(self) -> None:
        # The maintainer, 2026-11-30: the notification covered the answer they were reading in the app.
        self.configure()
        clock = iter(range(0, 10_000, 1000))  # every reading is 1000 s later: every turn is "long"
        with mock.patch("happy_bot.ask_stream.time.monotonic", side_effect=lambda: next(clock)), \
                mock.patch("happy_bot.ask_stream.notify_finished") as notify, mock.patch("happy_bot.sounds.play") as play:
            self.model.replies.append(chunks_for("First"))
            conversation = self.ask("hello")[0]["conversation_id"]
            self.assertEqual(notify.call_count, 1)  # nobody was watching
            self.assertEqual(self.call("POST", "/chat/viewing", {"client": "app", "conversation": conversation})["ok"], True)
            self.model.replies.append(chunks_for("Second"))
            self.ask("again", conversation)
            self.assertEqual(notify.call_count, 1)  # the chat was on screen: the sound only
            self.assertIn("complete", [call.args[1] for call in play.call_args_list])

    def test_broken_tool_server_is_a_warning_and_the_turn_still_runs(self) -> None:
        self.configure()
        settings = self.call("GET", "/settings")["settings"]
        settings["tool_servers"]["dead"] = {"command": "/nonexistent/server", "read_only": True}
        self.call("PUT", "/settings", {"settings": settings})
        self.model.replies.append(chunks_for("still here"))
        events = self.ask("hi")
        self.assertIn("could not start tool server 'dead'", events[0]["warnings"][0])
        self.assertEqual(events[-1]["stop"], "answered")

    def test_client_disconnect_cancels_the_turn(self) -> None:
        self.configure(read_only=True)
        self.model.replies.append(chunks_for(tool_calls=[("c1", "fake__sleep", '{"seconds": 1.0}'),
                                                           ("c2", "fake__echo_env", '{"name": "X"}')]))
        self.model.replies.append(chunks_for("should never be requested"))
        response = self.request("POST", "/ask", {"message": "wait"})
        response.fp.readline()
        response.close()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and self.call("GET", "/health")["status"] != "idle":
            time.sleep(0.1)
        self.assertEqual(self.call("GET", "/health")["status"], "idle")
        self.assertEqual(len(self.model.requests), 1)

    def test_cancel_endpoint_and_model_endpoints(self) -> None:
        self.assertFalse(self.call("POST", "/cancel", {"conversation_id": "nope"})["cancelled"])
        self.configure()
        self.model.replies.append(chunks_for("x"))
        conversation_id = self.ask("hi")[0]["conversation_id"]
        self.assertTrue(self.call("POST", "/cancel", {"conversation_id": conversation_id})["cancelled"])

        bare = self.model.base_url.removesuffix("/v1")
        probe = self.call("POST", "/models/probe", {"base_url": bare})
        self.assertEqual((probe["base_url"], probe["models"][0]["context_window"]), (self.model.base_url, 4096))
        self.assertEqual(self.call("POST", "/models/probe", {"base_url": "ftp://x"})["code"], "invalid")
        self.assertEqual(self.call("POST", "/models/probe", {"base_url": "http://127.0.0.1:9"})["code"], "unreachable")

        self.model.replies.append(chunks_for(tool_calls=[("t", "confirm_ready", "{}")]))
        self.assertEqual(self.call("POST", "/models/test", {})["tools"], True)
        self.model.replies.append(chunks_for("I cannot use tools"))
        self.assertEqual(self.call("POST", "/models/test", {"name": "m"})["tools"], False)
        self.assertEqual(self.call("POST", "/models/test", {"name": "ghost"})["code"], "invalid")

    def test_api_key_is_never_returned_and_survives_a_round_trip(self) -> None:
        self.configure()
        view = self.call("GET", "/settings")
        self.assertNotIn("sk-secret", json.dumps(view))
        self.assertIsNone(view["settings"]["models"]["m"]["api_key"])
        health = self.call("GET", "/health")
        self.assertTrue(health["setup"]["model"])
        self.assertEqual(health["models"], [{"name": "m", "online": False, "own_server": False, "vision": False, "context_window": 0}])  # for the popup's picker; no secrets
        self.call("PUT", "/settings", {"settings": view["settings"]})
        self.assertEqual(self.server.settings["models"]["m"]["api_key"], "sk-secret")


class ModelSettingsTests(unittest.TestCase):
    def test_model_validation_messages(self) -> None:
        good = {"provider": "openai_compatible", "base_url": "http://h/v1/", "model": " m "}
        stored = validate_settings({"models": {"a": good}, "active_model": "a"})["models"]["a"]
        self.assertEqual((stored["base_url"], stored["model"], stored["context_window"]), ("http://h/v1", "m", 0))
        cases = {
            "'provider' must be one of": {**good, "provider": "magic"},
            "'base_url' must start with": {**good, "base_url": "h/v1"},
            "'model' is required": {**good, "model": ""},
            "'context_window' must be": {**good, "context_window": 10},
            "unknown setting 'temperature'": {**good, "temperature": 1},
        }
        for message, model in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(SettingsError, message):
                validate_settings({"models": {"a": model}})
        with self.assertRaisesRegex(SettingsError, "model 'b' is not set up"):
            validate_settings({"models": {"a": good}, "active_model": "b"})
        # Every model set up is in the order, so a lone model answers without being chosen.
        self.assertEqual(settings_store.active_model(validate_settings({"models": {"a": good}}))["model"], "m")
        self.assertIsNone(settings_store.active_model(validate_settings({})))


class ObserveToolTests(unittest.TestCase):
    def test_read_from_project_search_line_after_a_long_first_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notes.txt"
            path.write_text("x" * 100000 + "\nsecond\nthird\n")
            self.assertEqual(observe.read_text_file({"path": str(path), "start_line": 2}), "second\nthird\n")
            for line in (0, 4, True):
                with self.subTest(line=line), self.assertRaisesRegex(ToolFailure, "line"):
                    observe.read_text_file({"path": str(path), "start_line": line})

    def test_file_tools_read_list_and_refuse_sensibly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes.txt").write_text("hello world\n" * 3, encoding="utf-8")
            (root / "blob.bin").write_bytes(b"\x00\x01\x02" * 100)
            (root / "sub").mkdir()
            (root / "sub" / "big.dat").write_bytes(b"x" * 200_000)
            listing = observe.list_directory({"path": tmp})
            self.assertIn("notes.txt", listing)
            self.assertRegex(listing, r"dir .* sub")
            self.assertEqual(observe.read_text_file({"path": str(root / "notes.txt")}), "hello world\n" * 3)
            cut = observe.read_text_file({"path": str(root / "sub" / "big.dat"), "max_chars": 100})
            self.assertIn("file continues", cut)
            with self.assertRaisesRegex(ToolFailure, "binary file"):
                observe.read_text_file({"path": str(root / "blob.bin")})
            with self.assertRaisesRegex(ToolFailure, "cannot read"):
                observe.read_text_file({"path": str(root / "missing.txt")})
            with self.assertRaisesRegex(ToolFailure, "'path' is required"):
                observe.list_directory({})
            with self.assertRaisesRegex(ToolFailure, "must be a number"):
                observe.list_directory({"path": tmp, "limit": "ten"})
            usage = observe.disk_usage({"path": tmp})
            lines = usage.splitlines()
            self.assertTrue(lines[0].endswith("(whole folder)"), lines)
            self.assertTrue(lines[1].endswith("/sub"), lines)
            filesystem = observe.disk_usage({"path": str(root / "notes.txt"), "scope": "filesystem"})
            self.assertRegex(filesystem, r"^Filesystem .+ mounted at .+: .+ available, .+ used, .+ total\.$")
            with self.assertRaisesRegex(ToolFailure, "not a folder"):
                observe.disk_usage({"path": str(root / "notes.txt")})

    def test_time_and_system_info_have_content(self) -> None:
        self.assertRegex(observe.current_time({}), r"\d{4}, \d\d:\d\d:\d\d")
        info = observe.system_info({})
        self.assertIn("cpu cores:", info)
        self.assertIn("memory:", info)

    def test_tool_definitions_are_all_read_risk_with_object_schemas(self) -> None:
        tools = observe.observe_tools()
        self.assertEqual(len({tool.name for tool in tools}), len(tools))
        for tool in tools:
            self.assertEqual((tool.risk, tool.parameters["type"]), ("read", "object"), tool.name)


class ConversationStoreTests(unittest.TestCase):
    def test_unknown_ids_start_new_conversations_and_old_ones_are_forgotten(self) -> None:
        store = ConversationStore()
        first = store.get_or_create()
        self.assertIs(store.get_or_create(first.id), first)
        self.assertIsNot(store.get_or_create("unknown-id"), first)
        busy = store.get_or_create()
        busy.turn_lock.acquire()
        for _ in range(MAX_CONVERSATIONS + 5):
            store.get_or_create()
        self.assertIs(store.get_or_create(busy.id), busy)
        self.assertIsNot(store.get_or_create(first.id), first)
        self.assertTrue(store.cancel(busy.id))
        self.assertTrue(busy.cancel.is_set())


if __name__ == "__main__":
    unittest.main()


class ConversationHistoryTests(unittest.TestCase):
    """Saving, reopening, continuing, listing, deleting and pruning conversations."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.model = FakeModelService()
        self.server = self.start_server()

    def start_server(self) -> AssistantServer:
        server = AssistantServer("127.0.0.1", 0, self.root / "runtime", self.root / "config.json", self.root / "history")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def tearDown(self) -> None:
        self.model.close()
        self._tmp.cleanup()

    def call(self, server, method: str, path: str, body: dict | None = None) -> dict:
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
        connection.request(method, path, body=None if body is None else json.dumps(body), headers={
            "Authorization": f"Bearer {server.auth_token}", "Content-Type": "application/json"})
        response = connection.getresponse()
        raw = response.read().decode()
        connection.close()
        if path == "/ask":
            return [json.loads(line[5:]) for line in raw.splitlines() if line.startswith("data:")]
        return json.loads(raw)

    def configure(self, server, days: int = 30) -> None:
        reply = self.call(server, "PUT", "/settings", {"settings": {
            "models": {"m": {"provider": "openai_compatible", "base_url": self.model.base_url, "model": "fake-model"}},
            "active_model": "m", "history_days": days}})
        self.assertTrue(reply["ok"], reply)

    def test_conversation_is_saved_privately_and_reopens_after_a_restart(self) -> None:
        import stat

        self.configure(self.server)
        self.model.replies += [chunks_for("It is sunny."), chunks_for("Still sunny.")]
        first = self.call(self.server, "POST", "/ask", {"message": "what is the weather like today", "model": "m"})
        conversation_id = first[0]["conversation_id"]
        saved = self.root / "history" / f"{conversation_id}.json"
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(saved.parent.stat().st_mode), 0o700)

        self.server.shutdown()
        restarted = self.start_server()
        listed = self.call(restarted, "GET", "/conversations")["conversations"]
        self.assertEqual([(item["id"], item["title"], item["requests"]) for item in listed],
                         [(conversation_id, "what is the weather like today", 1)])
        opened = self.call(restarted, "GET", f"/conversation?id={conversation_id}")
        self.assertEqual(opened["created"], first[0]["created"])
        self.assertEqual(opened["model"], "m")  # the AI picked for this chat comes back with it
        self.assertEqual([event["type"] for event in opened["events"]], ["user", "text_delta", "done"])
        self.assertEqual(opened["events"][1]["text"], "It is sunny.")

        follow_up = self.call(restarted, "POST", "/ask", {"message": "and tomorrow?", "conversation_id": conversation_id})
        self.assertEqual(follow_up[0]["conversation_id"], conversation_id)
        sent = [message["role"] for message in self.model.requests[-1]["messages"]]
        self.assertEqual(sent, ["system", "user", "assistant", "user"])
        self.assertEqual(self.call(restarted, "GET", "/conversations")["conversations"][0]["requests"], 2)

    def test_workspace_respects_disabled_files_and_invalid_workspace_is_rejected(self):
        self.configure(self.server)
        invalid = self.call(self.server, "POST", "/ask", {"message": "look here", "workspace": "relative"})
        self.assertEqual(invalid[0]["code"], "invalid")
        settings = {**self.server.settings, "agent": {**self.server.settings["agent"],
                                                     "disabled_tool_groups": ["files"]}}
        self.server.replace_settings(settings)
        refused = self.call(self.server, "POST", "/ask", {"message": "look here", "workspace": str(self.root)})
        self.assertEqual(refused[0]["code"], "invalid")
        self.model.replies.append(chunks_for("Done"))
        events = self.call(self.server, "POST", "/ask", {"message": "hello"})
        self.assertNotIn("select_workspace", events[0]["tools"])

    def test_chat_workspace_is_used_by_tools_and_reopened_only_in_that_chat(self):
        self.configure(self.server)
        left, right = self.root / "left", self.root / "right"
        for folder in (left, right):
            folder.mkdir()
            (folder / "sample.txt").write_text(folder.name)

        def read(server, body, folder, choose=False):
            if choose:
                self.model.replies.append(chunks_for(tool_calls=[
                    ("folder", "select_workspace", json.dumps({"folder": str(folder)}))]))
            self.model.replies.extend([chunks_for(tool_calls=[("read", "read_text_file", '{"path":"sample.txt"}')]),
                                       chunks_for("Done")])
            events = self.call(server, "POST", "/ask", {**body, "message": "read the project sample"})
            result = next(e for e in events if e.get("type") == "tool_result" and e["name"] == "read_text_file")
            self.assertEqual((result["ok"], result["text"]), (True, folder.name))
            return events[0]["conversation_id"]

        a = read(self.server, {}, left, choose=True)
        b = read(self.server, {"workspace": str(right)}, right)
        self.server.shutdown()
        restarted = self.start_server()
        self.assertEqual(a, read(restarted, {"conversation_id": a}, left))
        self.assertEqual(b, read(restarted, {"conversation_id": b}, right))
        self.assertEqual(restarted.conversations.get_or_create().workspace, "")

    def test_expense_chart_in_selected_chat_project_with_no_tool_folder(self):
        import zipfile

        self.configure(self.server)
        project, documents = self.root / "project", self.root / "documents"
        project.mkdir()
        self.server.replace_settings({**self.server.settings, "folders": {"Documents": str(documents)}})
        args = {"title": "Jetty Expenses", "rows": [["Item", "Cost"], ["Launch", 18], ["Ferry", 26]],
                "chart": {"type": "column"}, "open": False}
        self.model.replies += [chunks_for(tool_calls=[("sheet", "create_spreadsheet", json.dumps(args))]),
                               chunks_for("Saved the spreadsheet.")]
        events = self.call(self.server, "POST", "/ask", {"message": "Create the expenses chart in my project.",
                                                         "workspace": str(project)})
        schema = next(tool["function"] for tool in self.model.requests[0]["tools"]
                      if tool["function"]["name"] == "create_spreadsheet")
        rows_spec = schema["parameters"]["properties"]["rows"]
        self.assertEqual(rows_spec["items"]["type"], "array")
        self.assertIn('["Supplies",12]', rows_spec["description"])
        result = next(e for e in events if e.get("type") == "tool_result" and e["name"] == "create_spreadsheet")
        self.assertTrue(result["ok"], result["text"])
        path = project / "Jetty Expenses.xlsx"
        self.assertIn(str(path), result["text"])
        with zipfile.ZipFile(path) as workbook:
            self.assertIn("xl/charts/chart1.xml", workbook.namelist())
            sheet = workbook.read("xl/worksheets/sheet1.xml")
            for value in (b"Launch", b"Ferry", b">18<", b">26<"):
                self.assertIn(value, sheet)
        self.assertFalse((documents / path.name).exists())

    def test_new_conversations_keep_the_old_ones_and_delete_works(self) -> None:
        self.configure(self.server)
        self.model.replies += [chunks_for("one"), chunks_for("two"), chunks_for("three")]
        ids = [self.call(self.server, "POST", "/ask", {"message": text})[0]["conversation_id"] for text in ("a1", "b2", "c3")]
        listed = [item["id"] for item in self.call(self.server, "GET", "/conversations")["conversations"]]
        self.assertEqual(listed, list(reversed(ids)))
        self.assertTrue(self.call(self.server, "POST", "/conversations/delete", {"id": ids[0]})["ok"])
        self.assertFalse(self.call(self.server, "POST", "/conversations/delete", {"id": ids[0]})["ok"])
        self.assertFalse(self.call(self.server, "GET", f"/conversation?id={ids[0]}")["ok"])
        self.assertEqual(self.call(self.server, "POST", "/conversations/delete", {"all": True})["deleted"], 2)
        self.assertEqual(self.call(self.server, "GET", "/conversations")["conversations"], [])

    def test_old_conversations_are_pruned_and_zero_days_keeps_nothing(self) -> None:
        import os
        import time as time_module

        self.configure(self.server, days=30)
        self.model.replies += [chunks_for("x"), chunks_for("y")]
        old = self.call(self.server, "POST", "/ask", {"message": "old one"})[0]["conversation_id"]
        record_path = self.root / "history" / f"{old}.json"
        record = json.loads(record_path.read_text())
        record["updated"] = time_module.time() - 31 * 86400
        record_path.write_text(json.dumps(record))
        self.call(self.server, "POST", "/ask", {"message": "new one"})
        self.assertFalse(record_path.exists())
        self.configure(self.server, days=0)
        self.assertEqual(os.listdir(self.root / "history"), [])
        self.model.replies.append(chunks_for("z"))
        self.call(self.server, "POST", "/ask", {"message": "not saved"})
        self.assertEqual(os.listdir(self.root / "history"), [])

    def test_ids_cannot_escape_the_history_folder(self) -> None:
        from happy_bot.conversation_archive import ConversationArchive

        archive = ConversationArchive(self.root / "history", days=30)
        for bad in ("../config", "a/b", "", "x" * 100, "../../etc/passwd"):
            with self.subTest(bad=bad):
                self.assertIsNone(archive.load(bad))
                self.assertFalse(archive.delete(bad))
        archive.save({"id": "../escape", "events": []})
        self.assertFalse((self.root / "escape.json").exists())

    def test_text_pieces_are_joined_and_liveness_events_dropped(self) -> None:
        from happy_bot.conversations import Conversation

        conversation = Conversation(id="abcd")
        for event in ({"type": "start"}, {"type": "thinking"}, {"type": "text_delta", "text": "Hel"},
                      {"type": "text_delta", "text": "lo"}, {"type": "tool_call", "id": "1", "name": "t"},
                      {"type": "text_delta", "text": "!"}):
            conversation.record(event)
        self.assertEqual(conversation.events, [
            {"type": "text_delta", "text": "Hello"}, {"type": "tool_call", "id": "1", "name": "t"},
            {"type": "text_delta", "text": "!"}])

    def test_history_days_is_validated(self) -> None:
        self.assertEqual(validate_settings({})["history_days"], 30)
        for bad in (-1, 4000, "30", True):
            with self.subTest(bad=bad), self.assertRaisesRegex(SettingsError, "history_days"):
                validate_settings({"history_days": bad})
