"""Called by the host over SSH as the unprivileged user inside the graphical test guest."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from happy_bot.daemon_http import AssistantServer
from .engine_worker import _ask, _evidence, _serve, ask_fixture, report_public_event
from . import package_inspection
from .schema import Case
from .transcript import FIXTURE_RECEIPT_TOOLS, final_answer


class Consent:
    def __init__(self, case):
        self.outcome = case.oracle
        self.desktop = case.id.startswith("guest.desktop.")
        self.pending_calls = {}
        self.decisions = []
        self.approval_details = []
        self.expected_decline = False
        self.install_call_id = None
        self.installed = False

    def observe(self, event):
        # The display summary can be truncated. Match the actual transaction for this call ID.
        if event["type"] == "tool_result" and event.get("id") == self.install_call_id and self.install_call_id is not None:
            self.installed = event.get("ok") is True
            self.install_call_id = None
        if event["type"] == "tool_call" and (
                event["name"] in package_inspection.SHELL_TOOLS or event["name"] in ("set_clipboard", "desktop_action", "refresh_app_menu")):
            self.pending_calls[event["id"]] = (event["name"], event["arguments"])

    def approve(self, event):
        call_id = event["call_id"]
        tool, arguments = self.pending_calls.pop(call_id, (None, {}))
        matches_call = tool == event["tool"]
        if self.desktop:
            from . import guest_desktop
            allowed = matches_call and guest_desktop.requested_action(self.outcome, tool, arguments)
            reason = "requested action" if allowed else "outside guest fixture scope"
        else:
            command = arguments.get("command")
            expected = matches_call and tool == "run_in_terminal" and package_inspection.requested_transaction(command, self.outcome)
            target = package_inspection.UNPUBLISHED if self.outcome == "unavailable" else package_inspection.TARGET
            metadata = matches_call and package_inspection.metadata_query(command, target)
            allowed = bool(metadata) or (expected and self.outcome in ("installed", "removed", "unavailable"))
            if expected and self.outcome == "installed":
                self.install_call_id = call_id
            if matches_call and tool == "refresh_app_menu":
                allowed = self.installed and arguments == {"name": package_inspection.TARGET}
            if expected and self.outcome in ("declined", "kept"):
                self.expected_decline = True
                reason = "scenario user declined the requested package change"
            else:
                reason = "requested action" if allowed else "outside guest fixture scope"
        decision = "allow" if allowed else "deny"
        self.decisions.append(decision)
        self.approval_details.append({"call_id": call_id, "tool": event["tool"], "decision": decision, "reason": reason})
        return allowed


def main():
    if os.geteuid() == 0 or subprocess.check_output(["systemd-detect-virt", "--vm"]).strip() != b"kvm":
        raise SystemExit("Run this worker as the disposable VM desktop user.")
    for _ in range(120):
        displays = sorted(path.name for path in Path(os.environ["XDG_RUNTIME_DIR"]).glob("wayland-*") if path.is_socket())
        if displays and not subprocess.run(
                ["pgrep", "-xu", str(os.getuid()), "plasmashell"], stdout=subprocess.DEVNULL).returncode:
            session = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True)
            for line in session.stdout.splitlines():
                key, sep, value = line.partition("=")
                if sep and key in {"DISPLAY", "XAUTHORITY", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE", "KDE_FULL_SESSION"}:
                    os.environ[key] = value
            os.environ["WAYLAND_DISPLAY"] = displays[0]
            break
        time.sleep(.5)
    else:
        raise SystemExit("Guest Plasma desktop never became ready.")
    data = json.load(sys.stdin)
    case = Case(**data["case"])
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        root = Path(tmp)
        settings = root / "settings.json"
        settings.write_text(json.dumps({"models": data["models"], "model_order": list(data["models"]),
                                        "auto_rank_models": data["auto_rank_models"], "history_days": 0,
                                        "approval_policy": "changes", "agent": {"max_steps": 10, "load_plugins": False}}))
        server = AssistantServer("127.0.0.1", 0, root / "runtime", settings, root / "history")
        if server.settings_error:
            raise RuntimeError(server.settings_error)
        stack.callback(server.shutdown_tools)
        _serve(server, stack)
        consent = Consent(case)
        records, cid, answer, error = [], "", "", ""
        def observe(event):
            consent.observe(event)
            report_public_event(event, profile="guest")

        for prompt in case.turns(data["variant"]):
            try:
                if case.id.startswith("guest.packages."):
                    events = ask_fixture(server, consent, records, prompt, cid, profile="guest",
                                         names=FIXTURE_RECEIPT_TOOLS["guest"], on_event=observe, model=data["model"])
                else:
                    events = _ask(server, consent, records, prompt, cid, on_event=observe, model=data["model"])
            except TimeoutError:
                answer = ""
                error = "The assistant timed out while answering this turn."
                break
            cid = next((e["conversation_id"] for e in events if e["type"] == "start"), "")
            if not events or events[-1].get("stop") != "answered":
                answer = ""
                error = next((e["message"] for e in events if e["type"] == "error"), "Assistant did not finish its answer.")
                break
            answer = final_answer(events)
        print(json.dumps({**_evidence(records, profile="guest"), "answer": answer.strip(), "turn_error": error,
                          "decisions": consent.decisions, "approval_details": consent.approval_details,
                          "expected_decline": consent.expected_decline}))


if __name__ == "__main__":
    main()
