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

    def test_chat_identifies_current_model_and_remembers_who_answered(self):
        self.configure()
        settings = self.server.settings
        self.server.mutate_settings(lambda s: s["models"].update(
            helper={**settings["models"]["m"], "model": "helper-runtime-id"}))
        self.model.replies.extend([chunks_for("First model reply."), chunks_for("Second model reply.")])
        events = self.ask("Which underlying model are you using right now?", model="helper")
        self.assertIn('"helper-runtime-id"', self.model.requests[0]["messages"][0]["content"])
        self.assertEqual(events[-1]["model_id"], "helper-runtime-id")
        self.server.mutate_settings(lambda s: s["models"]["helper"].update(model="renamed-runtime-id"))
        second = self.ask("Which model answered last?", events[0]["conversation_id"], model="m")
        self.assertEqual(second[-1]["model_id"], "fake-model")
        self.assertIn('Previous answer model ID: "helper-runtime-id"', self.model.requests[-1]["messages"][-1]["content"])

    def test_only_the_model_can_initiate_tools_from_free_text(self):
        self.configure()
        self.server.mutate_settings(lambda s: s["pim"]["mail"].update(imap_host="imap.example.test", user="reader", read_only=True))
        for request in ("Find my booking in email.", "Mrak the invoice as done.", "Read the Export window.",
                        "Uninstall example, but first ask me to approve the removal.", "Is elm installed or available?",
                        "Which value is staged in the selected project?"):
            with self.subTest(request=request):
                self.model.replies.append(chunks_for("Which one do you mean?"))
                events = self.ask(request)
                self.assertEqual([m["role"] for m in self.model.requests[-1]["messages"]], ["system", "user"])
                self.assertIn(request, self.model.requests[-1]["messages"][-1]["content"])
                self.assertFalse(any(e["type"] == "tool_call" for e in events))
                self.assertEqual("".join(e["text"] for e in events if e["type"] == "text_delta"), "Which one do you mean?")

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
        with mock.patch("happy_bot.ask_stream.is_private_model", return_value=False):
            hosted = self.ask(question, chat)
        self.assertEqual(len(self.model.requests), before + 2)
        self.assertEqual("".join(e["text"] for e in hosted if e["type"] == "text_delta"), "I will check the notice.")
        # This account's normal PIM text remains visible. Only the original tool receipt carries the field.
        messages = self.model.requests[-1]["messages"]
        self.assertEqual(json.dumps(messages).count(detail), 1)
        prior_receipt, = [m for m in messages if m["role"] == "tool"]
        self.assertEqual(set(prior_receipt), {"role", "content", "tool_call_id"})
        self.assertIn(detail, prior_receipt["content"])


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
            # Every user message carries the time it was sent; the rest of each message is unchanged.
            unstamped = []
            for message in sent["messages"][1:]:
                if message["role"] == "user":
                    text, marker, _ = message["content"].partition("\n\n[Local date and time of this request: ")
                    self.assertTrue(marker)
                    message = {**message, "content": text}
                unstamped.append(message)
            self.assertEqual(unstamped, visible)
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
        for request in self.model.requests[-2:]:
            self.assertIn('You are "specialist", the assistant receiving a successful handoff from "fast"',
                          request["messages"][0]["content"])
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
            self.assertRegex(filesystem, r"^Filesystem .+ \(\S+\) mounted at .+: .+ available, .+ used, .+ total\.$")
            tools = {tool.name: tool for tool in observe.observe_tools()}
            self.assertIn("device and type", tools["disk_usage"].description)
            self.assertIn("clipboard_history", tools["clipboard_text"].description)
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
