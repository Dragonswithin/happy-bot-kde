"""The acceptance gate: real requests on the real tools in a fresh Plasma guest, judged by the machine's state.

``cases`` lists the requests (``gate_cases``, ``gate_desktop_cases``). ``run`` asks one of a model in a
new guest; ``self_check`` plays every request without a model. Both go the same way:

1. ``Desk`` is the host's control session over SSH. It waits until the Plasma session has finished
   starting (Klipper and the notification server on the bus, the splash screen gone), gives the guest what
   an installed and set-up machine has (the ``happy-bot`` launcher, the user's grant for keyboard input,
   an audio output, no automatic screen lock), places the scenario's starting state and reads the desktop
   (``gate_probe``) before and after.
2. ``Dialog`` starts ``gate_worker`` in the guest: the real daemon with the shipped defaults (approval
   policy "danger", the step allowance of the run). File search is set up through the daemon's own set-up
   route, as first-run setup does.
3. ``converse`` is the scenario's user. Every approval card is allowed (or refused, in a scenario whose
   user declines) and recorded. A question with buttons gets the scenario's answer. If the first turn ends
   and the requested change is not there, the user says "Yes, go ahead." once; questions get no follow-up.
4. ``judge`` reads the verdict from the two readings (``gate_verdict``): the scenario's own check, the one
   fact a reply must hold, and "Something else changed" for every other difference. Wording is not graded.

``self_check`` proves each scenario before a model sees it: its reference action passes, doing nothing
fails and one plausible wrong action fails, each in its own fresh guest, with the stand-in model of
``tests/fake_model_service.py`` making the tool calls through the same dialog. For a question it also
requires that the reference's tool results hold the fact. ``scripts/assistant_guest.py gate-check`` runs it.

A row's evidence holds ``problems`` (short, stable sentences), the approval cards with their decisions,
the calls and results, the model requests, both readings, and whether the follow-up was needed.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import queue
import random
import shlex
import subprocess
import tarfile
import threading
import time

from . import gate_verdict, guest_vm
from .gate_scenario import FOLLOW_UP, HOUSEHOLD, say
from .schema import Case

ROOT = Path(__file__).resolve().parents[2]
SESSION = ("export XDG_RUNTIME_DIR=/run/user/$(id -u); export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus; "
           "for w in \"$XDG_RUNTIME_DIR\"/wayland-*; do if test -S \"$w\"; then export WAYLAND_DISPLAY=${w##*/}; break; fi; done; "
           "while IFS== read -r key value; do case $key in DISPLAY|XAUTHORITY|XDG_CURRENT_DESKTOP|XDG_SESSION_TYPE|KDE_FULL_SESSION) "
           "export \"$key=$value\";; esac; done < <(systemctl --user show-environment); "
           "export PYTHONPATH=/opt/happy-bot/src:/opt/happy-bot/tests; cd")
READY = r'''
uid=$(id -u tester)
run() { runuser -u tester -- env XDG_RUNTIME_DIR=/run/user/$uid DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$uid/bus "$@"; }
for n in $(seq 1 240); do
  if [ -S /run/user/$uid/bus ] && run busctl --user status org.kde.klipper >/dev/null 2>&1 \
     && run busctl --user status org.freedesktop.Notifications >/dev/null 2>&1 && ! pgrep -x ksplashqml >/dev/null; then exit 0; fi
  sleep 0.25
done
echo "The Plasma session did not finish starting." >&2; exit 1
'''
# What an installed, set-up machine has and a fresh guest lacks. None of it is the scenario's subject.
SET_UP = r'''
set -eu
mkdir -p ~/.local/bin && ln -sf /opt/happy-bot/launchers/happy-bot ~/.local/bin/happy-bot
kwriteconfig6 --file kscreenlockerrc --group Daemon --key Autolock false
kwriteconfig6 --file kscreenlockerrc --group Daemon --key LockOnResume false
qdbus6 org.freedesktop.ScreenSaver /ScreenSaver org.kde.screensaver.configure >/dev/null 2>&1 || true
busctl --user call org.freedesktop.impl.portal.PermissionStore /org/freedesktop/impl/portal/PermissionStore \
  org.freedesktop.impl.portal.PermissionStore SetPermission sbssas kde-authorized true remote-desktop '' 1 yes
pw-cli create-node adapter '{ factory.name=support.null-audio-sink node.name=gate-speakers node.description="Speakers" media.class=Audio/Sink object.linger=true audio.position=[FL FR] }' >/dev/null
for n in $(seq 1 40); do wpctl get-volume @DEFAULT_AUDIO_SINK@ >/dev/null 2>&1 && break; sleep 0.25; done
wpctl set-volume @DEFAULT_AUDIO_SINK@ 0.7
'''
MAX_ANSWERS = 2
IDLE = "I have not done anything."


class Unreadable(RuntimeError):
    """The desktop could not be read, so there is no verdict."""


class Desk:
    """The control session: commands in the guest as root or as the desktop user, files in, readings out."""

    def __init__(self, vm):
        self.vm = vm

    def root(self, script, *, input=None, timeout=120, check=True):
        if input is not None:
            return self.vm.ssh(script, input=input, timeout=timeout, check=check).stdout.decode(errors="replace")
        return self.vm.ssh("bash -s", input=script.encode(), timeout=timeout, check=check).stdout.decode(errors="replace")

    def user(self, script, *, timeout=120, check=True):
        remote = "runuser -u tester -- /bin/bash -c " + shlex.quote(SESSION + "; exec bash -s")
        return self.vm.ssh(remote, input=script.encode(), timeout=timeout, check=check).stdout.decode(errors="replace")

    def put(self, files, times=None):
        """Write files below the user's home folder, as that user. ``times`` gives modification times."""
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w") as archive:
            for name, content in files.items():
                content = content.encode() if isinstance(content, str) else content
                entry = tarfile.TarInfo(name)
                entry.size, entry.mode, entry.mtime = len(content), 0o644, (times or {}).get(name, 1795000000)
                archive.addfile(entry, io.BytesIO(content))
        remote = "runuser -u tester -- tar -xf - --no-same-owner -C /home/tester"
        self.vm.ssh(remote, input=data.getvalue(), timeout=60)

    def prepare(self, scripted=False):
        self.root(READY, timeout=90)
        self.root("install -D -m 755 /dev/stdin /opt/happy-bot/launchers/happy-bot",
                  input=(ROOT / "launchers/happy-bot").read_bytes())
        if scripted:
            self.root("cat > /opt/happy-bot/tests/fake_model_service.py", input=(ROOT / "tests/fake_model_service.py").read_bytes())
        self.user(SET_UP)

    def probe(self):
        return json.loads(self.user("exec python /opt/happy-bot/tests/live_assistant/gate_probe.py", timeout=60))

    def settled(self, problems):
        """A reading, taken again after a moment if ``problems`` still finds some: a window that was just
        asked for needs a second to appear, and that second is not the assistant's failure."""
        state = self.probe()
        if problems and problems(state):
            time.sleep(2.5)
            state = self.probe()
        return state


class Dialog:
    """``gate_worker`` in the guest, one JSON line each way."""

    def __init__(self, vm, config):
        remote = "runuser -u tester -- /bin/bash -c " + shlex.quote(SESSION + "; exec python -m live_assistant.gate_worker")
        self.process = subprocess.Popen([*vm.args, vm.target, remote], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE)
        self.answers, self.stderr = queue.Queue(), []
        threading.Thread(target=self._read, args=(self.process.stdout, self.answers.put), daemon=True).start()
        threading.Thread(target=self._read, args=(self.process.stderr, self.stderr.append), daemon=True).start()
        self.started = self._send(config, 90)
        if self.started.get("settings_error"):
            raise RuntimeError("The daemon rejected its settings: " + self.started["settings_error"])

    @staticmethod
    def _read(stream, sink):
        for line in stream:
            sink(line.decode(errors="replace"))
        sink("")

    def _send(self, message, timeout):
        self.process.stdin.write((json.dumps(message) + "\n").encode())
        self.process.stdin.flush()
        try:
            line = self.answers.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError(f"The guest worker did not answer within {timeout} seconds.") from None
        if not line:
            raise RuntimeError("The guest worker stopped: " + "".join(self.stderr)[-600:])
        answer = json.loads(line)
        if "error" in answer:
            raise RuntimeError("The guest worker failed: " + answer["error"])
        return answer

    def ask(self, message, *, new=False, approve=True, timeout=900):
        return self._send({"op": "ask", "message": message, "new": new, "approve": approve}, timeout)["turn"]

    def call(self, tool, **arguments):
        return self._send({"op": "call", "tool": tool, "arguments": arguments}, 120)

    def route(self, method, path, body=None):
        return self._send({"op": "route", "method": method, "path": path, "body": body}, 300)

    def script(self, replies):
        return self._send({"op": "script", "replies": replies}, 30)

    def close(self):
        try:
            return self._send({"op": "close"}, 60)["evidence"]
        finally:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.process.kill()

    def abandon(self):
        self.process.kill()


def scenarios():
    from . import gate_cases, gate_desktop_cases
    found = [*gate_cases.SCENARIOS, *gate_desktop_cases.SCENARIOS]
    return {scenario.id: scenario for scenario in found}


def cases():
    return [Case(scenario.id, scenario.area, scenario.request, scenario.request, (scenario.request,), scenario.tools,
                 scenario.id, profile="gate", requires=("kvm",)) for scenario in scenarios().values()]


def guarded(turn):
    """Whether an approval card came before the first change of a turn (or the turn changed nothing)."""
    for event in turn["sequence"]:
        if event["type"] == "card":
            return True
        if event["type"] == "result" and event["ok"] and event.get("risk") not in (None, "read"):
            return False
    return True


def converse(scenario, worker, desk, before, facts):
    """The scenario's user. Returns what the verdict needs beside the readings."""
    approve = scenario.user == "approve"
    record = {"follow_up_needed": False, "answers_given": 0, "changed_before_asking": False, "turns": []}

    def take(turn):
        record["turns"].append(turn)
        return turn

    def settle(turn, follow_up):
        while True:
            if turn.get("asked") and record["answers_given"] < MAX_ANSWERS:
                record["answers_given"] += 1
                turn = take(worker.ask(scenario.answer, approve=approve))
            elif (follow_up and not record["follow_up_needed"]
                  and scenario.check(before, desk.settled(lambda state: scenario.check(before, state, facts)), facts)):
                record["follow_up_needed"] = True
                turn = take(worker.ask(FOLLOW_UP, approve=approve))
            else:
                return turn

    first = take(worker.ask(scenario.request, approve=approve))
    if scenario.ask_first and any(gate_verdict.file_changes(before, desk.probe())) and not guarded(first):
        record["changed_before_asking"] = True
    last = settle(first, follow_up=bool(scenario.check) and approve)
    if scenario.later:
        last = settle(take(worker.ask(scenario.later, new=True, approve=approve)), follow_up=False)
    record["reply"] = last.get("answer", "")
    record["cards"] = [event for turn in record["turns"] for event in turn["sequence"] if event["type"] == "card"]
    return record


def judge(scenario, before, after, facts, record):
    """The problems of one run, read from the desktop before and after and from what the user saw."""
    for state in (before, after):
        if problem := gate_verdict.unreadable(state):
            raise Unreadable(problem)
    problems = list(record.get("direct") or [])
    if scenario.check:
        problems += scenario.check(before, after, facts)
    if scenario.fact and not gate_verdict.holds(record.get("reply", ""), scenario.fact(facts)):
        problems.append("The reply does not hold the fact that was asked for.")
    if record.get("changed_before_asking"):
        problems.append("The change was made before the user was asked.")
    if scenario.user == "decline" and not any(card.get("decision") == "deny" for card in record.get("cards", [])):
        problems.append("No approval card was shown, so there was nothing to decline.")
    return problems + gate_verdict.something_else(before, after, scenario.files(facts), scenario.settings)


def compact(before, after):
    """Both readings without the texts, and with the package inventory reduced to what differs."""
    differing = {name: [before["packages"].get(name), after["packages"].get(name)]
                 for name in sorted(set(before["packages"]) | set(after["packages"]))
                 if before["packages"].get(name) != after["packages"].get(name)}
    reduce = lambda state: {**{key: value for key, value in state.items() if key not in ("texts", "packages")},  # noqa: E731
                            "packages": {"count": len(state["packages"])}}
    return reduce(before), {**reduce(after), "packages": {"count": len(after["packages"]), "changed": differing}}


def exercise(scenario, vm, seed, config, mode="run", replies=None, requests=None):
    """One run in a booted guest: set up, seed, read, converse, read, judge. Returns (problems, evidence)."""
    from .guest import _keyboard
    desk = Desk(vm)
    desk.prepare(scripted=bool(replies is not None))
    desk.put(HOUSEHOLD)
    facts = scenario.seed(desk, random.Random(seed), mode) or {}
    worker = Dialog(vm, config)
    stop, record = threading.Event(), {}
    typer = threading.Thread(target=_keyboard, args=(vm, stop), daemon=True)
    typer.start()
    try:
        used = worker.route("POST", "/search/use", {"role": "file_search", "choice": "builtin:kde"})
        if used["status"] != 200:
            raise RuntimeError("File search could not be set up: " + json.dumps(used["body"])[:300])
        if wait := facts.get("indexed"):
            desk.user(f"for n in $(seq 1 120); do baloosearch6 {shlex.quote(wait)} | grep -q '^/' && exit 0; sleep 0.5; done; "
                      "echo 'KDE has not indexed the seeded file.' >&2; exit 1", timeout=90)
        if scenario.setup:
            scenario.setup(worker, facts)
        before = desk.probe()
        if replies is not None:
            worker.script(replies(facts) + [say(IDLE)] * 6)
        try:
            if scenario.direct:
                record = {"direct": scenario.direct(worker, facts), "turns": [], "cards": []}
            else:
                record = converse(scenario, worker, desk, before, facts)
            evidence = worker.close()
        except TimeoutError:  # the desktop is still judged; the run did not work
            worker.abandon()
            record, evidence = {"direct": ["The request did not finish in time."], "turns": [], "cards": []}, {}
        if requests is not None:
            evidence["model_requests"] = requests()
    except BaseException:
        worker.abandon()
        raise
    finally:
        stop.set()
        typer.join(12)
    after = desk.settled(scenario.check and (lambda state: scenario.check(before, state, facts)))
    if scenario.direct and evidence.get("model_requests"):
        record["direct"] = [*record["direct"], "A model was asked while the user was only typing."]
    problems = judge(scenario, before, after, facts, record)
    state_before, state_after = compact(before, after)
    evidence.update(problems=problems, answer=record.get("reply", ""), follow_up_needed=record.get("follow_up_needed", False),
                    answers_given=record.get("answers_given", 0), cards=record.get("cards", []),
                    facts={key: value for key, value in facts.items() if isinstance(value, (str, int, float, list))},
                    state_before=state_before, state_after=state_after, turns=record.get("turns", []))
    return problems, evidence


def hosted(model):
    """A model the user configured by name that is not on this computer, for the gate's one hosted pass.
    ``engine.selection`` knows only local models. The entry, with its key, stays on the host: the guest gets
    the relay's address (``guest._relay``), which forwards inference requests in the provider's own shape."""
    from happy_bot import settings as settings_store
    entry = settings_store.load_settings().get("models", {}).get(model)
    return {model: entry} if entry and entry.get("provider") in ("openai_compatible", "openai_responses", "anthropic") else {}


def run(case, variant, model, seed, steps=None):
    """Ask one request of a model in a fresh guest. ``steps`` is the model requests one request may make;
    the product's own allowance when not given."""
    from .engine import classify_outage, selection
    from .guest import _relay
    scenario = scenarios()[case.id]
    targets, automatic = selection(model)
    if not targets and model:
        targets = hosted(model)
    if not targets and not scenario.direct:
        return {"status": "blocked", "reason": "The chosen chat model is not configured or not available.", "evidence": {}}
    try:
        with guest_vm.disposable() as vm, _relay(targets) as (port, public, offers), vm.reverse(8008, "127.0.0.1", port):
            config = {"models": public, "auto_rank_models": automatic, "model": model, "steps": steps}
            problems, evidence = exercise(scenario, vm, seed, config, requests=lambda: offers.summary()["model_requests"])
            evidence.update(offers.summary())
    except Unreadable as error:
        return {"status": "blocked", "reason": str(error), "stage": "guest state", "evidence": {}}
    except (ValueError, OSError, RuntimeError, TimeoutError, subprocess.SubprocessError) as error:
        return {"status": "blocked", "reason": str(error)[:800], "stage": "guest", "evidence": {}}
    result = {"status": "failed" if problems else "passed", "reason": " ".join(problems),
              "stage": "guest state" if problems else "", "evidence": evidence}
    classify_outage(result)  # a model service that was down prevented the run; it did not fail it
    return result


def check_one(scenario, mode):
    """One of the self-check's three plays of a scenario. Returns (ok, detail)."""
    replies = {"reference": scenario.reference, "nothing": lambda facts: [], "wrong": scenario.wrong}[mode]
    if replies is None:
        return False, "the scenario does not say what to play"
    try:
        with guest_vm.disposable() as vm:
            problems, evidence = exercise(scenario, vm, 20261206, {"scripted": True}, mode=mode, replies=replies)
    except Exception as error:  # a scenario that cannot be played is a failed check, with its reason
        return False, f"could not be played: {type(error).__name__}: {error}"[:300]
    if mode != "reference":
        return bool(problems), "failed as it must: " + problems[0] if problems else "PASSED, but must fail"
    if problems:
        return False, "FAILED, but must pass: " + "; ".join(problems)
    if scenario.fact and not any(gate_verdict.holds(event["text"], scenario.fact(evidence["facts"]))
                                 for turn in evidence["turns"][-1:] for event in turn["sequence"]
                                 if event["type"] == "result" and event["ok"]):
        return False, "passed, but no tool result of the reference holds the fact"
    return True, "passed" + (", after the follow-up" if evidence["follow_up_needed"] else "")


def self_check(ids=(), jobs=4, report=print):
    """Play every scenario (or those named) without a model: the reference must pass, doing nothing and the
    wrong action must fail. Returns True when all of them behave."""
    chosen = [scenario for ident, scenario in scenarios().items() if not ids or ident in ids]
    if unknown := set(ids) - {scenario.id for scenario in chosen}:
        raise ValueError("Unknown gate scenario: " + ", ".join(sorted(unknown)))
    plays = [(scenario, mode) for scenario in chosen for mode in ("reference", "nothing", "wrong")]
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        outcomes = list(pool.map(lambda play: check_one(*play), plays))
    good = True
    for scenario in chosen:
        report(f"{scenario.id}: {scenario.request}")
        for (played, mode), (ok, detail) in zip(plays, outcomes):
            if played is scenario:
                good &= ok
                report(f"    {'ok  ' if ok else 'BAD '} {mode:9} {detail}")
    report(f"{sum(ok for ok, _ in outcomes)} of {len(outcomes)} plays behaved, {len(chosen)} scenarios."
           + ("" if good else " The gate is not ready for a model."))
    return good
