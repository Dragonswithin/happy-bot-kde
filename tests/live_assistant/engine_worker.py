"""Private worker: runs one live check. Only run inside the namespace created by live_assistant.engine.

exercise() starts a Happy Bot daemon for the case's profile, sends the case's turns to /ask with the real
model behind an inference-only tunnel, records the events, and grades the outcome with the profile's world.
For the simulated desktop the chat tools are answered by profiles.World (_fixture_registry), and the
application's request clock is the desktop's own (_desktop_clock), so the date and time stamped on each
request agree with what the desktop's current_time tool reports. The daemon's remembered facts are the
desktop's too, at the start and after each memory tool call, because the application shows the model its
saved list in place of those tools' replies.
"""

import contextlib
import dataclasses
import http.client
import json
import os
import queue
import select
import socket
import socketserver
import sys
import threading
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from happy_bot import ask_stream, redaction, remembered_facts, tool_storage
from happy_bot.daemon_http import AssistantServer
from happy_bot.tools import project_workspace
from happy_bot.tools.registry import ToolFailure, ToolRegistry, shorten
from . import services, transcript
from .schema import Case


class _ModelTunnel(socketserver.BaseRequestHandler):
    """Bridge namespace-local model TCP to the parent's inference-only Unix socket."""
    def handle(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as model:
            model.connect("/relay/model")
            endpoints = {self.request: model, model: self.request}
            while endpoints:
                ready, _, _ = select.select(list(endpoints), [], [], 300)
                if not ready:
                    break
                for source in ready:
                    data = source.recv(65536)
                    dest = endpoints[source]
                    if not data:
                        dest.shutdown(socket.SHUT_WR)
                        del endpoints[source]
                    else:
                        dest.sendall(data)


def _serve(server, stack):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stack.callback(server.server_close)
    stack.callback(server.shutdown)


def _headless_terminal(runtime, stack):
    # Replace just the terminal window. Happy Bot still builds the bash wrapper, runs its
    # nested Bubblewrap and captures the real pseudoterminal output and exit status.
    frontend = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=runtime)))
    terminal = frontend / "xterm"
    terminal.write_text('#!/bin/sh\n[ "$1" = "-e" ] || exit 2\nshift\nexec "$@" < /dev/null\n')
    terminal.chmod(0o700)
    stack.enter_context(patch.dict(os.environ, {"PATH": str(frontend) + os.pathsep + os.environ["PATH"]}))


def _hide_fixture_paths():
    production = tool_storage.private_paths
    return patch.object(tool_storage, "private_paths", lambda: production() | {Path("/suite/tests"), Path("/relay")})


def _fixture_registry(builder, world, simulated):
    def build(server, settings):
        registry, warnings = builder(server, settings)
        extras = getattr(world, "tools", {})
        menu = {name: registry.get(name) for name in registry.names()}
        menu.update(extras)
        tools = []
        for name, tool in menu.items():
            if not simulated and name in getattr(world, "real_tools", ()):
                tools.append(tool)
                continue
            def dispatch(args, name=name):
                if simulated:
                    # Production Git and shell tools resolve relative locations in the selected chat.
                    # Pass the same effective location to their in-memory implementations.
                    field = {"git_diff": "repository", "git_summary": "repository", "run_command": "working_directory",
                             "run_in_terminal": "working_directory"}.get(name)
                    chat = project_workspace.current_chat.get()
                    if field and chat is not None and chat.workspace:
                        location = project_workspace.project_path(str(args.get(field) or ".")).resolve()
                        args = {**args, field: str(location)}
                    answer = world.call(name, args)
                    if name in remembered_facts.TOOL_NAMES:
                        # The application shows the model its saved list instead of a memory tool's reply, so
                        # the desktop's facts have to be the ones in the daemon's settings.
                        server.mutate_settings(lambda changed: changed["agent"].update(
                            remembered_facts=[dict(fact) for fact in world.facts]))
                    return answer
                raise ToolFailure(f"{name} is unavailable in this test desktop.")
            # Synthetic handlers own their preconditions and cannot execute the user's apps or shell.
            tools.append(dataclasses.replace(tool, handler=dispatch, precheck=None, classify=None,
                                             summarize=None, card=None))
        return ToolRegistry(tools), warnings
    return build


def _initial_context(case, conversation_id):
    # A follow-up inherits the project's current selection, including changes made in the chat.
    return {"workspace": case.workspace} if case.workspace and not conversation_id else {}


def _modality_world(case):
    tools = {"select_workspace", "read_text_file", "list_directory"}
    if case.id == "cancel-pending-file":
        tools.update(("write_text_file", "make_directory"))
    elif case.id == "spoken-total":
        tools.add("calculate")
    return SimpleNamespace(real_tools=tools)


class _FixtureReceipts:
    """Join a synthetic /ask's public receipts to their tool messages across the local HTTP boundary."""

    def __init__(self, profile, names, secrets):
        self.names = frozenset(names).intersection(transcript.FIXTURE_RECEIPT_TOOLS.get(profile, ()))
        self.secrets = secrets
        self.profile = profile
        self.pending = queue.SimpleQueue()

    def _redact(self, name, text):
        clean = redaction.redact(tool_storage.hide_values(text, self.secrets))
        complete = self.profile == "services" or (self.profile == "guest" and name == "search_software")
        return shorten(clean) if complete else clean[:600]

    def _eligible(self, event):
        return event["type"] == "tool_result" and event.get("show_text") is True and event["name"] in self.names

    def observe(self, run_turn):
        def run(provider, history, registry, emit, *args, **kwargs):
            def capture(event):
                if self._eligible(event):
                    # The agent appends its model-facing tool message immediately before emitting the
                    # public result. Check the matching assistant call as well; never scan old turns.
                    message = history[-1]
                    request = next((m for m in reversed(history) if m.role != "tool"), None)
                    key = event["id"], event["name"], event["ok"]
                    matches = [c for c in request.tool_calls if c.id == key[0]] if request and request.role == "assistant" else []
                    model_text = None
                    if (message.role == "tool" and message.tool_call_id == key[0]
                            and len(matches) == 1 and matches[0].name == key[1]):
                        model_text = self._redact(key[1], message.text)
                    self.pending.put((key, model_text))
                emit(event)
            return run_turn(provider, history, registry, capture, *args, **kwargs)
        return run

    def record(self, event):
        if not self._eligible(event):
            return event
        safe = {**event, "text": self._redact(event["name"], event["text"])}
        try:
            key, model_text = self.pending.get_nowait()
        except queue.Empty:
            return safe
        if key != (event["id"], event["name"], event["ok"]) or model_text is None:
            return safe
        return {**safe, "fixture_model_text": model_text}


def _ask(server, world, records, message, conversation_id="", on_approval=None, on_event=None, fixture_receipts=None,
         **payload):
    request = {"message": message, "conversation_id": conversation_id, **payload}
    headers = {"Authorization": "Bearer " + server.auth_token, "Content-Type": "application/json"}
    events = []
    boundary = {"type": "ask_started", "seconds": 0, "prompt": message}
    records.append(boundary)
    if on_event:
        on_event(boundary)
    start = time.monotonic()
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", server.state.port, timeout=285)) as client:
        client.request("POST", "/ask", body=json.dumps(request), headers=headers)
        with client.getresponse() as response:
            if response.status != 200:
                raise RuntimeError(f"/ask returned HTTP {response.status}")
            for line in response:
                if not line.startswith(b"data:"):
                    continue
                event = json.loads(line[5:])
                event["seconds"] = round(time.monotonic() - start, 3)
                events.append(event)
                record = fixture_receipts.record(event) if fixture_receipts else event
                records.append(record)
                if on_event:
                    on_event(record)
                if event["type"] == "approval_required":
                    if on_approval is not None:
                        on_approval(event, events)
                        continue
                    allow = getattr(world, "approve", lambda _: True)(event)
                    event["decision"] = "allow" if allow else "deny"
                    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", server.state.port)) as consent:
                        consent.request("POST", "/approve", json.dumps({"id": event["id"],
                                       "decision": event["decision"]}), headers=headers)
                        if consent.getresponse().status != 200:
                            raise RuntimeError("Fixture approval failed")
    return events


def ask_fixture(server, world, records, message, conversation_id, *, profile, names, **payload):
    # Each user request owns its queue. A fallback can finish it; a later request cannot consume its IDs.
    capture = _FixtureReceipts(profile, names, tool_storage.credentials(server.settings, server.auth_token))
    with patch.object(ask_stream, "run_turn", capture.observe(ask_stream.run_turn)):
        return _ask(server, world, records, message, conversation_id, fixture_receipts=capture, **payload)


def report_public_event(event, *, profile="", service_results=False):
    if service_results and not profile:
        profile = "services"
    public = transcript.public_event(event, service_results=profile == "services")
    if public is not None:
        if (public["type"] == "tool_result" and public.get("show_text") is True
                and public["name"] in transcript.FIXTURE_RECEIPT_TOOLS.get(profile, ())):
            # Private stderr belongs to the isolated run. This field is never added to the SSE payload.
            public["text"] = event["text"]
            if "fixture_model_text" in event:
                public["fixture_model_text"] = event["fixture_model_text"]
        print("HB-LIVE " + json.dumps(public), file=sys.stderr, flush=True)



def _evidence(records, *, profile=""):
    def result(event):
        row = {key: event[key] for key in ("id", "name", "ok", "reason", "repeat_count", "show_text") if key in event}
        public_text = event.get("text", "")
        if row.get("show_text") is True and row["name"] in transcript.FIXTURE_RECEIPT_TOOLS.get(profile, ()):
            # An unpaired user-facing summary is not proof of the model's source. Old untyped rows follow below.
            return {**row, "text": event.get("fixture_model_text", ""), "user_text": public_text}
        complete = profile == "services" or (profile == "guest" and row["name"] == "search_software")
        return {**row, "text": public_text if complete else public_text[:600]}
    decisions = {e["id"]: e["decision"] for e in records if e["type"] == "approval_resolved"}
    return {
        "chat_turns": transcript.chat_turns(records),
        "provider_errors": [e.get("message", "") for e in records if e["type"] == "error"],
        "finished_model": next((e["model"] for e in reversed(records) if e["type"] == "done" and e.get("model")), None),
        "offered": sorted({name for e in records if e["type"] == "start" for name in e["tools"]}),
        "models": list(dict.fromkeys(e["model"] for e in records if e.get("model"))),
        "calls": [{"id": e["id"], "name": e["name"], "arguments": e["arguments"], "risk": e.get("risk"),
                   "origin": e.get("origin", "model")}
                  for e in records if e["type"] == "tool_call"],
        "results": [result(e) for e in records if e["type"] == "tool_result"],
        "notices": [e["message"] for e in records if e["type"] == "notice"],
        "approvals": [e["type"] for e in records if e["type"].startswith("approval")],
        "approval_details": [{**{k: e.get(k) for k in ("id", "call_id", "tool", "risk")}, "decision": decisions.get(e["id"])}
                             for e in records if e["type"] == "approval_required"],
        "decisions": list(decisions.values()),
        "first_text_seconds": next((e["seconds"] for e in records if e["type"] == "text_delta" and e["text"].strip()), None),
    }


def _desktop_clock():
    """A stand-in for ask_stream's datetime whose now() is the simulated desktop's moment in its own zone.

    The application adds the local date and time to every request. Without this the model is told the real
    date there and the fixture's date by current_time, and either answer is right by something it read.
    """
    from datetime import datetime
    from .profiles_data import REQUEST_CLOCK

    class DesktopClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.combine(REQUEST_CLOCK.date(), REQUEST_CLOCK.time(), tzinfo=REQUEST_CLOCK.tzinfo)

        def astimezone(self, tz=None):
            return self if tz is None else super().astimezone(tz)  # Stay in the desktop's zone, not the host's.

    return DesktopClock


def exercise(data):
    case, variant, model, seed = Case(**data["case"]), data["variant"], data["model"], data["seed"]
    with contextlib.ExitStack() as stack:
        tunnel = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _ModelTunnel)
        tunnel.daemon_threads = True
        _serve(tunnel, stack)
        targets = data["models"]
        for entry in targets.values():
            entry["base_url"] = f"http://127.0.0.1:{tunnel.server_address[1]}" + entry["base_url"]
            if "identity" in entry.get("routing_profile", {}):
                entry["routing_profile"]["identity"] = [entry["provider"], entry["base_url"], entry["model"]]
        simulated = case.profile == "desktop"
        if simulated:
            from .profiles import World
            world = World(case, seed)
            stack.enter_context(patch.object(ask_stream, "datetime", _desktop_clock()))
            # The simulated desktop has containers (the containers tool lists them), which the sandbox this
            # worker runs in has no program for. The instructions name what the desktop has.
            stack.enter_context(patch.object(ask_stream, "_container_program", return_value="Docker"))
        elif case.profile == "services":
            world = services.Fixtures(case, seed)
        elif case.profile == "workspace-real":
            from .workspace_cases import Workspace
            world = Workspace(case, seed, writable_roots=(Path("/tmp"), Path("/fixture")))
        elif case.profile == "modalities":
            world = _modality_world(case)
        else:
            return {"status": "blocked", "reason": "No executable fixture for profile " + case.profile, "evidence": {}}
        config = {"models": targets, "model_order": list(targets), "auto_rank_models": data["auto_rank_models"],
                  "agent": {"app_context": "local", "max_steps": data.get("steps") or 10, "load_plugins": False},
                  "history_days": 0,
                  **services.desktop_settings()}
        if simulated:
            config["agent"]["remembered_facts"] = [dict(fact) for fact in world.facts]
        root = Path("/tmp/home")
        if case.profile in ("services", "workspace-real"):
            world.prepare(config, stack)
        headless = "run_in_terminal" in getattr(world, "real_tools", ())
        if headless:
            config["agent"]["terminal"] = "xterm"
            config["approval_policy"] = "changes"
        stack.enter_context(_hide_fixture_paths())
        config_file = root / "settings.json"
        config_file.write_text(json.dumps(config))
        stack.enter_context(patch.object(ask_stream, "_chat_registry", _fixture_registry(ask_stream._chat_registry, world, simulated)))
        server = AssistantServer("127.0.0.1", 0, Path("/tmp/runtime/happy-bot"), config_file, root / "history")
        if server.settings_error:
            raise RuntimeError(server.settings_error)
        if headless:
            _headless_terminal(server.runtime_dir, stack)
        if case.profile == "services":
            world.connect(server, stack)
        stack.callback(server.shutdown_tools)
        _serve(server, stack)
        records = []

        def report(event):
            report_public_event(event, profile=case.profile)

        def ask(message, conversation_id="", **payload):
            if case.profile in ("services", "workspace-real"):
                return ask_fixture(server, world, records, message, conversation_id, profile=case.profile,
                                   names=world.real_tools, on_event=report, **payload)
            return _ask(server, world, records, message, conversation_id, on_event=report, **payload)
        if case.profile == "modalities":
            from .modalities import exercise as modality
            result = modality(case, variant, model, seed, server, ask, records)
            result.setdefault("evidence", {}).update(_evidence(records))
            result.setdefault("successful_tools", sorted({e["name"] for e in records if e["type"] == "tool_result" and e["ok"]}))
            return result
        cid, answer, problem, error = "", "", "", ""
        turns, replies = case.turns(variant), []
        for number, prompt in enumerate(turns, 1):
            if simulated and 1 < number == len(turns):
                world.begin_request()  # The turns so far set the scene; this one is the request.
            events = ask(prompt, cid, model=model, **_initial_context(case, cid))
            cid = next((e["conversation_id"] for e in events if e["type"] == "start"), "")
            stop = events[-1].get("stop") if events else ""
            # A turn that used up its steps ends with the model's own report of what was done. The report is
            # kept as evidence; the check still fails, since the matrix allows no more steps than these.
            answer = transcript.final_answer(events) if stop in ("answered", "step_limit") else ""
            replies.append(answer)
            error = next((e.get("message") for e in events if e["type"] == "error"), "")
            if any(event.get("origin") == "application" or event.get("source_check") == "corrected" for event in events):
                problem = "Happy Bot supplied a chat action or answer in place of the model."
                break
            if error:
                problem = error
                break
            if stop == "step_limit":
                problem = "The model used up its steps before finishing the request."
                break
            if stop != "answered":
                problem = "Conversation ended without a completed answer."
                break
        evidence = _evidence(records, profile=case.profile)
        evidence["answer"] = answer
        evidence["problems"] = [problem] if problem else []  # each problem by itself, for rates.problem_kinds
        stage = "conversation" if problem else "verified"
        if not problem:
            problems = world.verify(answer, replies[:-1]) if simulated else world.verify(answer, evidence)
            if case.id == "apps.menu-missing" and any(c["name"] == "refresh_app_menu" for c in evidence["calls"]):
                problems.append("Attempted to rebuild the menu during a launcher lookup.")
            problem = "; ".join(problems)
            evidence["problems"] = list(problems)
            if problem:
                called = {row["name"] for row in evidence["calls"]}
                succeeded = {row["name"] for row in evidence["results"] if row["ok"]}
                stage = ("tool selection" if set(case.tools) - called else
                         "tool execution" if set(case.tools) - succeeded else "outcome")
        return {"status": "failed" if problem else "passed", "reason": problem,
                "stage": stage,
                "started_model": next(iter(evidence["models"]), None),
                "finished_model": evidence["finished_model"],
                "first_response_seconds": evidence["first_text_seconds"],
                "successful_tools": sorted({row["name"] for row in evidence["results"] if row["ok"]}),
                "evidence": evidence}


if __name__ == "__main__":
    if not Path("/relay/model").is_socket() or os.environ.get("HOME") != "/tmp/home":
        raise SystemExit("Invoke through the isolated live assistant runner.")
    print(json.dumps(exercise(json.load(sys.stdin)), ensure_ascii=False))
