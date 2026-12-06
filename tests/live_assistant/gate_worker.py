"""The acceptance gate's worker inside the guest: Happy Bot's daemon with the product's defaults, driven turn by turn.

``gate.Dialog`` starts this file over SSH as the desktop user and talks to it in JSON lines: one request
on standard input, one answer on standard output. The host decides what to say next after it has read the
desktop (``gate_probe``), which is why the conversation is not scripted here.

The daemon is the real one (``AssistantServer``) on a private settings file that names only the models:
approval policy, step allowance and every other setting are the shipped defaults unless the first line
gives ``steps``. Requests are sent as the panel bar sends them (``buttons`` on, so the model may ask with
buttons). Every approval card is answered at once with what the host asked for in that turn, allow or
deny, and is recorded with its decision.

Operations (the ``op`` of a request):

- ``ask``: one turn. ``message``, ``new`` (start another conversation), ``approve``. Answers with the
  reply, how the turn stopped, and the turn's events in order: calls with their risk, approval cards with
  the decision, results, and button cards (``asked`` is the question card the turn ended on, if any).
- ``call``: run one tool directly, as the agent loop does after approval. For the self-check's set-up.
- ``route``: one request to a daemon route, as the panel makes them (instant search, search set-up).
- ``script``: only with ``scripted`` in the first line, for the self-check: queue the replies of the
  stand-in for the model (``tests/fake_model_service.py``, copied in by the host). No model is contacted.
- ``close``: answer with the evidence of the whole dialog (``engine_worker._evidence``) and stop.

Public events also go to standard error as ``HB-LIVE`` lines, as ``guest_worker`` writes them, so an
interrupted run still leaves its evidence.
"""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from happy_bot.daemon_http import AssistantServer
from .engine_worker import _ask, _evidence, _serve, report_public_event
from .transcript import final_answer

SESSION_VARIABLES = {"DISPLAY", "XAUTHORITY", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE", "KDE_FULL_SESSION"}


class Consent:
    """The scenario's user at an approval card: one answer for every card of a turn."""

    def __init__(self):
        self.allow = True

    def approve(self, event):
        return self.allow


def session_environment():
    """Take the desktop session's variables, as ``guest_worker`` does. The host has waited for the session."""
    displays = sorted(path.name for path in Path(os.environ["XDG_RUNTIME_DIR"]).glob("wayland-*") if path.is_socket())
    if not displays:
        raise SystemExit("The guest has no Wayland session.")
    session = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True)
    for line in session.stdout.splitlines():
        key, sep, value = line.partition("=")
        if sep and key in SESSION_VARIABLES:
            os.environ[key] = value
    os.environ["WAYLAND_DISPLAY"] = displays[0]


def turn_summary(events, started):
    """What the host needs to know about one turn, in the order it happened."""
    risks, sequence, asked = {}, [], None
    for event in events:
        kind = event["type"]
        if kind == "tool_call":
            risks[event["id"]] = event.get("risk")
            sequence.append({"type": "call", "id": event["id"], "name": event["name"], "risk": event.get("risk"),
                             "arguments": event.get("arguments")})
        elif kind == "approval_required":
            sequence.append({"type": "card", "call": event.get("call_id"), "tool": event.get("tool"),
                             "risk": event.get("risk"), "decision": event.get("decision")})
        elif kind == "tool_result":
            card = event.get("card") or {}
            sequence.append({"type": "result", "id": event["id"], "name": event["name"], "ok": bool(event.get("ok")),
                             "risk": risks.get(event["id"]), "text": str(event.get("text", ""))[:1500]})
            if event.get("ok") and card.get("kind") == "choices":
                sequence.append({"type": "buttons", "question": card.get("question", ""), "choices": card.get("choices", []),
                                 "follow_up": bool(card.get("follow_up"))})
                asked = None if card.get("follow_up") else {"question": card.get("question", ""), "choices": card.get("choices", [])}
    done = events[-1] if events and events[-1]["type"] == "done" else {}
    return {"stop": done.get("stop", ""), "answer": final_answer(events) if done.get("stop") in ("answered", "step_limit") else "",
            "error": next((event.get("message", "") for event in events if event["type"] == "error"), ""),
            "sequence": sequence, "asked": asked, "seconds": round(time.monotonic() - started, 2)}


def main():
    config = json.loads(sys.stdin.readline())
    session_environment()
    with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
        root, models, stub = Path(folder), config.get("models") or {}, None
        if config.get("scripted"):
            sys.path.insert(0, "/opt/happy-bot/tests")
            from fake_model_service import FakeModelService, chunks_for
            stub = FakeModelService()
            stack.callback(stub.close)
            models = {"script": {"provider": "openai_compatible", "base_url": stub.base_url, "model": "fake-model"}}
        settings = {"models": models, "model_order": list(models), "auto_rank_models": bool(config.get("auto_rank_models"))}
        if config.get("steps"):
            settings["agent"] = {"max_steps": config["steps"]}
        (root / "settings.json").write_text(json.dumps(settings))
        server = AssistantServer("127.0.0.1", 0, root / "runtime", root / "settings.json", root / "history")
        stack.callback(server.shutdown_tools)
        _serve(server, stack)
        consent, records, conversation = Consent(), [], ""

        def observe(event):
            report_public_event(event, profile="guest")

        def answer(value):
            print(json.dumps(value, ensure_ascii=False), flush=True)

        answer({"ready": True, "settings_error": server.settings_error or "",
                "approval_policy": server.settings.get("approval_policy"),
                "max_steps": server.settings.get("agent", {}).get("max_steps")})
        for line in sys.stdin:
            request = json.loads(line)
            op = request.get("op")
            try:
                if op == "ask":
                    if request.get("new"):
                        conversation = ""
                    consent.allow = request.get("approve", True)
                    started = time.monotonic()
                    events = _ask(server, consent, records, request["message"], conversation, on_event=observe,
                                  model=config.get("model") or "", buttons=True)
                    conversation = next((event["conversation_id"] for event in events if event["type"] == "start"), conversation)
                    answer({"turn": turn_summary(events, started)})
                elif op == "call":
                    from happy_bot import ask_stream
                    from happy_bot.tools.registry import ToolFailure
                    tool = ask_stream._chat_registry(server, server.settings)[0].get(request["tool"])
                    if tool is None:
                        answer({"ok": False, "text": request["tool"] + " is not offered"})
                        continue
                    try:
                        answer({"ok": True, "text": tool.handler(request.get("arguments") or {})})
                    except ToolFailure as error:
                        answer({"ok": False, "text": str(error)})
                elif op == "route":
                    body = request.get("body")
                    call = Request(f"http://127.0.0.1:{server.state.port}{request['path']}", method=request["method"],
                                   headers={"Authorization": "Bearer " + server.auth_token, "Content-Type": "application/json"},
                                   data=None if body is None else json.dumps(body).encode())
                    try:
                        with urlopen(call, timeout=240) as response:
                            answer({"status": response.status, "body": json.load(response)})
                    except HTTPError as error:
                        answer({"status": error.code, "body": json.loads(error.read() or b"{}")})
                elif op == "script" and stub is not None:
                    for reply in request["replies"]:
                        calls = [(f"call{len(stub.requests)}-{len(stub.replies)}-{index}", name, json.dumps(arguments))
                                 for index, (name, arguments) in enumerate(reply.get("calls") or [])]
                        stub.replies.append(chunks_for(reply.get("text", ""), tool_calls=calls or None))
                    answer({"queued": len(stub.replies)})
                elif op == "close":
                    evidence = _evidence(records, profile="guest")
                    if stub is not None:
                        evidence["model_requests"] = len(stub.requests)
                    answer({"evidence": evidence})
                    return
                else:
                    answer({"error": f"unknown operation {op!r}"})
            except Exception as error:  # the host decides what a failed operation means
                answer({"error": f"{type(error).__name__}: {error}"[:600]})


if __name__ == "__main__":
    if os.geteuid() == 0 or subprocess.check_output(["systemd-detect-virt", "--vm"]).strip() != b"kvm":
        raise SystemExit("Run this worker as the disposable VM desktop user.")
    main()
