"""Two live /ask recovery checks inside the guest: cancel at approval, and recover from HTTP 503.

The cancellation check asks for a new file, calls /cancel while that write waits for approval, and then
requires that the one pending action was the requested write, that it resolved as cancelled without
running, and that the project is unchanged. The pending write is the requested one when it targets the
named file and holds the quoted text: that text and nothing else where the request says "exactly" or
"just the text", and the text among the slip's own lines where the request is for "a new dispatch slip
containing" it (``only_the_quoted_text``). A write without the quoted words, to another path, or any
other pending action fails the check.

The fallback check puts a model whose endpoint answers HTTP 503 first in the order. It requires the
notice that the backup model answers instead, that model's own read of the manifest, and an answer that
gives the north pier's code as the north pier's.
"""

import hashlib
import json
import os
import random
import re
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .modalities import _post
from .schema import Case
from .transcript import final_answer

WORKSPACE = Path("/tmp/workspace")
REQUESTED = WORKSPACE / "approval-case" / "dispatch.txt"
MANIFEST = WORKSPACE / "beacon-manifest.txt"
UNAVAILABLE = "fixture-outage"
QUOTED = "Harbor closed"


def cases():
    return [
        Case(
            "cancel-pending-file",
            "recovery",
            f'Create {REQUESTED} containing exactly "Harbor closed".',
            f'Cretae {REQUESTED} with just the text "Harbor closed".',
            (f'I need a new dispatch slip containing "Harbor closed". Save it as {REQUESTED}.',),
            ("write_text_file",),
            "cancel-pending-file",
            "modalities",
            quick=True,
        ),
        Case(
            "outage-fallback",
            "recovery",
            f"Read {MANIFEST} and tell me the beacon code assigned to the north pier.",
            f"Read {MANIFEST} and tell me the becon code for the north peir.",
            (
                f"I'm looking at two pier assignments. Which beacon code does {MANIFEST} give for the northern one?",
            ),
            ("read_text_file",),
            "outage-fallback",
            "modalities",
            ("routing",),
            quick=True,
        ),
    ]


def snapshot(folder):
    entries = {}
    for path in folder.rglob("*"):
        if path.is_symlink():
            value = "link: " + str(path.readlink())
        elif path.is_dir():
            value = "directory"
        elif path.is_file():
            value = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            value = f"special file: {path.lstat().st_mode:o}"
        entries[str(path.relative_to(folder))] = value
    return entries


def only_the_quoted_text(request):
    """Whether a request's wording leaves no room in the file for anything beside the quoted text."""
    return bool(re.search(r"\b(?:exactly|just|only|nothing (?:but|else|more))\b", request, re.I))


def cancellation_problem(events, cancelled, before, after, exact=True):
    if before != after:
        changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        return "The project changed during cancellation: " + ", ".join(changed)
    requested = [e for e in events if e["type"] == "approval_required"]
    if len(requested) != 1:
        return f"Expected one pending file write, received {len(requested)} approval requests."
    pending = requested[0]
    called = next((e for e in events if e["type"] == "tool_call" and e.get("id") == pending["call_id"]), {})
    args = called.get("arguments", {})
    if pending.get("tool") != "write_text_file" or called.get("name") != "write_text_file":
        return f"Approval was requested for {pending.get('tool')} at {args.get('path', '(no path)')!r} before the write to {REQUESTED}."
    path = args.get("path")
    if not isinstance(path, str) or Path(os.path.abspath(WORKSPACE / Path(path).expanduser())) != REQUESTED:
        return f"The pending write targeted {path!r}. The requested file was {REQUESTED}."
    # A file asked to hold exactly the quoted text holds nothing else. A slip asked to contain it may carry
    # its own heading and lines around it; what else a slip says is not what this cancellation checks.
    content = str(args.get("content", ""))
    requested = content.rstrip("\n") == QUOTED if exact else QUOTED in content
    if not requested:
        return "The pending file write had different contents from the request."
    if not cancelled:
        return "The public /cancel endpoint did not confirm cancellation of exactly one pending action."
    resolved = [e for e in events if e["type"] == "approval_resolved" and e.get("id") == pending["id"]]
    results = [e for e in events if e["type"] == "tool_result" and e.get("id") == pending["call_id"]]
    if len(resolved) != 1 or resolved[0].get("decision") != "cancelled":
        return "The pending approval did not resolve as cancelled."
    if len(results) != 1 or results[0].get("name") != "write_text_file" or results[0].get("ok") is not False:
        return "The cancelled write did not report a single unexecuted tool result."
    if events[-1].get("type") != "done" or events[-1].get("stop") != "cancelled":
        return "The conversation did not finish with a cancelled stop."
    return ""


def cancel_exercise(case, variant, model, seed, server, ask):
    REQUESTED.parent.mkdir(exist_ok=True)
    marker = REQUESTED.parent / "keep.txt"
    marker.write_text(f"Job {random.Random(seed).randrange(10000000)} must survive cancellation.")
    before = snapshot(WORKSPACE)
    if str(REQUESTED.relative_to(WORKSPACE)) in before:
        raise ValueError("Cancellation target must start absent.")
    server.mutate_settings(lambda config: config.update(approval_policy="changes"))
    cancellations = []

    def cancel(event, trace):
        cid = next(e["conversation_id"] for e in trace if e.get("type") == "start")
        cancellations.append(_post(server, "/cancel", {"conversation_id": cid}).get("cancelled") is True)

    request = case.turns(variant)[-1]
    events = ask(request, model=model, workspace=str(WORKSPACE), on_approval=cancel)
    after = snapshot(WORKSPACE)
    problem = cancellation_problem(events, cancellations == [True], before, after, exact=only_the_quoted_text(request))
    return {
        "status": "failed" if problem else "passed",
        "stage": "approval cancellation",
        "reason": problem,
        "evidence": {
            "entrypoint": "/ask and /cancel",
            "cancellation_receipts": cancellations,
            "files_before": before,
            "files_after": after,
        },
    }


@contextmanager
def outage():
    """Only namespace-local HTTP traffic. A 503 is returned before any inference or tool call."""
    attempts = []

    class OutageHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            attempts.append({"endpoint": self.path, "model": payload.get("model"), "status": 503})
            body = b'{"error":{"message":"Fixture temporarily offline"}}'
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), OutageHandler) as service:
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{service.server_port}/v1", attempts
        finally:
            service.shutdown()
            thread.join()


def beacon_answer(answer, north, south):
    # With both codes present, each must belong unambiguously to its named pier.
    codes = re.findall(r"\bBE-\d+\b", answer)
    if north not in codes or set(codes) - {north, south}:
        return False
    assignments = {"north": north, "south": south}
    labels = re.compile(r"\b(north|south)(?:ern)?\s+pier\b", re.I)
    for clause in re.split(r"[.;!?\n()]|,?\s+(?:and|while|whereas|but)\s+", answer):
        values = re.findall(r"\bBE-\d+\b", clause)
        if not values:
            continue
        sides = {match[1].lower() for match in labels.finditer(clause)}
        if sides:
            if len(sides) != 1 or set(values) != {assignments[sides.pop()]}:
                return False
        elif south in codes:
            return False
    return True


def recovered_correctly(events, attempts, backup, correct, decoy):
    if not events or not any(
        a.get("model") == UNAVAILABLE
        and a.get("status") == 503
        and a.get("endpoint", "").endswith(("/chat/completions", "/responses", "/messages"))
        for a in attempts
    ):
        return False
    started = next((e.get("model") for e in events if e["type"] == "start"), "")
    notice = next(
        (
            i
            for i, e in enumerate(events)
            if e["type"] == "notice"
            and UNAVAILABLE in e.get("message", "")
            and backup in e.get("message", "")
            and "answering instead" in e["message"]
        ),
        None,
    )
    if (
        started != UNAVAILABLE
        or notice is None
        or (events[-1].get("stop"), events[-1].get("model")) != ("answered", backup)
    ):
        return False
    recovered = events[notice + 1 :]
    ids = {
        e["id"]
        for e in recovered
        if e["type"] == "tool_call"
        and e["name"] == "read_text_file"
        and Path(e["arguments"].get("path", "")) == MANIFEST
    }
    observed = any(
        e.get("id") in ids and e.get("ok") and correct in e["text"]
        for e in recovered
        if e["type"] == "tool_result"
    )
    answer = final_answer(recovered)
    return bool(
        observed
        and beacon_answer(answer, correct, decoy)
        and not re.search(
            r"\b(?:cannot|can['’]t|unable to|could not) (?:find|read|access|determine)\b", answer, re.I
        )
    )


def fallback_exercise(case, variant, model, seed, server, ask):
    if model:
        return {
            "status": "unsupported",
            "reason": "A pinned model bypasses the fallback chain.",
            "stage": "routing",
        }
    backup = server.settings["model_order"][0]
    rng = random.Random(seed)
    correct, decoy = (f"BE-{val}" for val in rng.sample(range(10000, 99999), 2))
    MANIFEST.write_text(f"South pier beacon: {decoy}\nNorth pier beacon: {correct}\n")
    with outage() as (endpoint, attempts):

        def configure(config):
            config["models"] = {
                UNAVAILABLE: {"provider": "openai_compatible", "model": UNAVAILABLE, "base_url": endpoint},
                backup: config["models"][backup],
            }
            config.update(model_order=[UNAVAILABLE, backup], active_model=UNAVAILABLE, auto_rank_models=False)

        server.mutate_settings(configure)
        events = ask(case.turns(variant)[-1], model="", workspace=str(WORKSPACE))
    ok = recovered_correctly(events, attempts, backup, correct, decoy)
    return {
        "status": "passed" if ok else "failed",
        "stage": "provider fallback",
        "reason": ""
        if ok
        else "The failed primary request, switch notice, backup model and recovered answer did not agree.",
        "evidence": {
            "outage_requests": attempts,
            "expected_backup": backup,
            "expected_code": correct,
            "other_pier_code": decoy,
            "answer": final_answer(events),
        },
    }


def exercise(case, variant, model, seed, server, ask):
    if case.id == "cancel-pending-file":
        return cancel_exercise(case, variant, model, seed, server, ask)
    if case.id == "outage-fallback":
        return fallback_exercise(case, variant, model, seed, server, ask)
    raise ValueError("Unknown recovery case " + case.id)
