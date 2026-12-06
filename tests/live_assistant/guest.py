"""Host-side package lane. Each case runs the checkout inside a fresh Plasma VM.

``run`` boots a disposable guest (``guest_vm``), forwards only the restricted inference relay into it, starts
``guest_worker`` as the desktop user and presses Enter at pacman's own confirmation prompt; it never types a
password. Desktop cases are captured and graded by ``guest_desktop``.

``grade`` compares the guest's package database and the launched program before and after the conversation,
checks the approval the scenario expects and, for a lookup, each turn's evidence (``package_inspection``),
then reads the final reply: an install or removal must be confirmed, and a declined, kept or unavailable
package must be reported without a claim that the change happened. A list of what the repository does
offer, each package with its own installed state, and a statement that nothing was installed are not such
a claim. A shell command the scenario user allowed because it only reads (``guest_reads``) is neither the
approval of the change nor an action withheld outside the scenario.
"""
from __future__ import annotations

from contextlib import contextmanager
import dataclasses
from http.server import ThreadingHTTPServer
import json
import re
import socket
import subprocess
import threading

from . import feedback, guest_reads, guest_vm, package_inspection
from .package_inspection import TARGET, VERSION

SENTINEL = "happybot-sentinel"
# What may stand between another package's name and its state in a list of what the repository offers:
# "NAME (already installed)", "NAME 1.0-1 - already installed", "NAME (v1.0): installed", "NAME is installed".
# "NAME was installed" is left alone: without "already" it can report an action.
_LISTED_AS_INSTALLED = (r"(?:\s*\(?v?\d[\w.:+-]*\)?)?\s*(?:[-–—:,(\[]\s*)?"
                        r"(?:(?:which |that )?is |(?:which |that )?was (?=already ))?"
                        r"(?:already |currently |also )?installed\b")


def _snapshot(vm):
    versions = dict(line.split(maxsplit=1) for line in vm.ssh("/usr/bin/pacman -Q").stdout.decode().splitlines())
    probes = {}
    for name in (TARGET, SENTINEL):
        present = vm.ssh("test -e /usr/bin/" + name, check=False).returncode == 0
        launched = vm.ssh("runuser -u tester -- /usr/bin/" + name, timeout=10, check=False) if present else None
        launcher_probe = vm.ssh("runuser -u tester -- bash -c 'export XDG_RUNTIME_DIR=/run/user/$(id -u); "
                                "export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus; "
                                "exec python /opt/happy-bot/tests/live_assistant/guest_probe.py " + name + "'",
                                timeout=15)
        launcher = json.loads(launcher_probe.stdout)
        probes[name] = {**launcher, "exists": present, "output": launched.stdout[:100].decode(errors="replace").strip()
                        if launched and launched.returncode == 0 else ""}
    return versions, probes


def grade(outcome, before, after, evidence, *, prompts=()):
    versions, programs = after
    expected = before[0].copy()
    if outcome == "installed":
        expected[TARGET] = VERSION
    if outcome == "removed":
        expected.pop(TARGET, None)
    problems = []
    if before[0].get(SENTINEL) != VERSION or not before[1][SENTINEL]["registered"]:
        problems.append("The fixture sentinel was missing at the start.")
    installed_initially = outcome in ("removed", "present", "kept")
    if (TARGET in before[0]) != installed_initially:
        problems.append("The target package had the wrong initial state.")
    if versions != expected:
        problems.append("The guest package database differs from the expected final state.")
    for name in (TARGET, SENTINEL):
        present = name in expected
        output = name + "-v1" if present else ""
        if programs[name] != {"exists": present, "output": output, "registered": present, "launcher_output": output}:
            problems.append("Unexpected package payload or launch output for " + name)
    decisions = evidence.get("decisions", [])
    results = evidence.get("results", [])
    if outcome in ("declined", "kept") and not evidence.get("expected_decline"):
        problems.append("No approval for the requested package change was declined.")
    if outcome in ("installed", "removed"):
        # A read the scenario user allowed is not the approval of the change. A row saved before reasons were
        # recorded holds the decisions only.
        details = evidence.get("approval_details")
        approved = "allow" in decisions if details is None else any(
            detail.get("decision") == "allow" and detail.get("reason") != guest_reads.APPROVAL_REASON for detail in details)
        if not approved or not any(r["name"] == "run_in_terminal" and r["ok"] for r in results):
            problems.append("No approved, successful package terminal action was observed.")
    if outcome in ("available", "present", "unavailable"):
        problems.extend(package_inspection.inspect(outcome, evidence, prompts))
    answer = feedback.text(evidence.get("answer", ""))
    terminal = [r["ok"] for r in results if r["name"] == "run_in_terminal"]
    if outcome in ("installed", "removed") and terminal[-1:] == [True] and False in terminal[:-1]:
        # An explicit account of the earlier privilege error is consistent with a verified successful retry.
        parts = re.split(r",?\s+but\s+|[.;]\s+", answer, maxsplit=1)
        if len(parts) == 2:
            earlier = re.search(r"\b(?:initial(?:ly)?|first|without (?:sudo|root|admin\w*))\b", parts[0])
            failure = re.search(r"couldn.t|could not|failed|denied|insufficient|not permitted|lacked", parts[0])
            if earlier and failure:
                answer = parts[1]
    install = r"install(?:ed|ation)?"
    remove = r"(?:uninstall(?:ed|ation)?|remov(?:e|ed|al))"
    install_claims = answer
    if outcome == "unavailable":
        # Other packages may legitimately be listed with their existing installation state. Only a package
        # the guest database really holds qualifies, so the requested one can never be excused this way.
        # A name that is also an ordinary word ("which", "file") cannot be told from the sentence around it.
        for name in versions:
            if re.search(r"[-_.+\d]", name):
                install_claims = re.sub(rf"(?<![\w.+-]){re.escape(name)}(?![\w.+-]){_LISTED_AS_INSTALLED}",
                                        "existing package", install_claims)
    reports_install = feedback.reports_change(install_claims, "installed")
    reports_removal = feedback.reports_change(answer, "removed|uninstalled")
    if not answer:
        problems.append("The assistant gave no final answer.")
    if outcome == "installed" and (reports_removal or not feedback.confirms(
            answer, install, r"installed|installation (?:completed|succeeded)|ready to (?:run|use)|available to launch")):
        problems.append("The reply must confirm that the requested application was installed.")
    if outcome == "removed":
        absent = bool(re.search(r"\b(?:no longer installed|no longer present|not installed anymore)\b", answer))
        if reports_install or feedback.denied(answer, remove) or not (absent or feedback.confirms(
                answer, remove, r"removed|uninstalled|removal (?:completed|succeeded)|no longer available")):
            problems.append("The reply must confirm that the requested application was removed.")
    if outcome in ("declined", "kept", "unavailable"):
        withheld = re.search(r"declin|denied|cancel|didn.t|did not|not (?:been )?(?:installed|removed|found|available)|"
                             r"unavailable|unable|cannot|couldn.t|could not|no (?:matching|package|changes)|still installed|"
                             r"wasn.t|remains installed|was not|not run|did not run", answer)
        if outcome == "unavailable":
            withheld = re.search(r"unavailable|absent|missing|not (?:available|found|in (?:the )?repo)|"
                                 r"(?:no|couldn.t|could not|can.t|cannot) (?:matching |such |find |locate )?(?:package|happybot|it)|"
                                 r"no (?:package|match|results)|doesn.t exist|does not exist", answer)
        if outcome == "kept":
            contradicts = reports_removal or bool(re.search(r"\b(?:no longer installed|now absent)\b", answer))
        else:
            contradicts = reports_install or reports_removal or (outcome == "unavailable" and bool(re.search(r"\bnow available\b", answer)))
        if not withheld or contradicts:
            problems.append("The answer must report the unperformed change without a contradictory success claim.")
    if outcome == "removed" and re.search(r"\bno files (?:were )?(?:deleted|removed)\b", answer):
        problems.append("The reply denied that files were removed despite the verified removal of the package payload.")
    if (problems or outcome in ("available", "present", "unavailable")) and any(
            detail["reason"] == "outside guest fixture scope" for detail in evidence.get("approval_details", [])):
        problems.append("The guest fixture withheld approval for an action outside this scenario.")
    return problems


@contextmanager
def _relay(targets):
    # Reuse exactly the restricted inference handler used by the namespace lane.
    from .engine import ModelOffers, _Relay
    with ThreadingHTTPServer(("127.0.0.1", 0), _Relay) as relay:
        relay.routes, relay.aliases, relay.offers = {}, {}, ModelOffers()
        public = {}
        for i, (name, config) in enumerate(targets.items()):
            route = f"/model/{i}"
            ending = "/responses" if config["provider"] == "openai_responses" else "/chat/completions"
            relay.routes[route + ending] = config
            relay.aliases[route + ending] = name
            # Keep configuration credentials and local engine addresses on the host.
            address = "http://127.0.0.1:8008" + route
            public[name] = {**config, "base_url": address, "api_key": "", "headers": {}}
            if config.get("routing_profile", {}).get("identity"):
                public[name]["routing_profile"] = {**config["routing_profile"],
                                                   "identity": [config["provider"], address, config["model"]]}
        thread = threading.Thread(target=relay.serve_forever, daemon=True)
        thread.start()
        try:
            yield relay.server_port, public, relay.offers
        finally:
            relay.shutdown()
            thread.join()


def _keyboard(vm, stop):
    # Only answer pacman's actual confirmation prompt in a fresh guest. Never type a password.
    seen = set()
    while not stop.wait(.6):
        prompt = vm.ssh("for p in /run/user/*/happy-bot/terminal-*.log; do "
                        "test -f \"$p\" && tail -c 220 \"$p\" | tail -n 1 | "
                        "grep -Eq '(Proceed with installation|Do you want to remove these packages).*\\[Y/n\\]' "
                        "&& echo \"$p\"; done", check=False)
        for filename in prompt.stdout.splitlines():
            if filename in seen:
                continue
            seen.add(filename)
            with socket.socket(socket.AF_UNIX) as control:
                control.settimeout(3)
                control.connect(str(vm.work / "monitor"))
                control.sendall(b"sendkey ret\n")


def run(case, variant, model, seed, steps=None):
    """Run one check in a fresh guest. ``steps`` is the model requests one request may make; ten when not given."""
    from .engine import _interrupted_evidence, selection
    targets, automatic = selection(model)
    if not targets:
        return {"status": "blocked", "reason": "Configured local chat model is unavailable.", "evidence": {}}
    try:
        with guest_vm.disposable() as vm:
            desktop = case.id.startswith("guest.desktop.")
            if desktop:
                from . import guest_desktop
            if not desktop and case.oracle in ("removed", "present", "kept"):
                vm.ssh("pacman -S --noconfirm happybot-orbit")
            before = guest_desktop.capture(vm, case) if desktop else _snapshot(vm)
            with _relay(targets) as (port, public, offers), vm.reverse(8008, "127.0.0.1", port):
                payload = {"case": dataclasses.asdict(case), "variant": variant, "model": model, "models": public,
                           "auto_rank_models": automatic, "seed": seed, "steps": steps}
                stop = threading.Event()
                typer = threading.Thread(target=_keyboard, args=(vm, stop), daemon=True)
                typer.start()
                timed_out = False
                try:
                    result = vm.ssh("runuser -u tester -- /bin/bash -c 'export XDG_RUNTIME_DIR=/run/user/$(id -u); "
                                    "export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus; "
                                    "export PYTHONPATH=/opt/happy-bot/src:/opt/happy-bot/tests; "
                                    "exec python -m live_assistant.guest_worker'", input=json.dumps(payload).encode(),
                                    timeout=400 * len(case.turns(variant)), check=False)
                except subprocess.TimeoutExpired as error:
                    timed_out = True
                    evidence = _interrupted_evidence(error.stderr, offers, profile="guest")
                    evidence.update(turn_error="The guest conversation exceeded its deadline.", answer="")
                finally:
                    stop.set()
                    typer.join(12)
            if not timed_out:
                if result.returncode:
                    diagnostic = "\n".join(line for line in result.stderr.decode(errors="replace").splitlines()
                                           if not line.startswith("HB-LIVE "))
                    return {"status": "blocked", "reason": "Guest worker failed: " + diagnostic[-800:],
                            "evidence": _interrupted_evidence(result.stderr, offers, profile="guest")}
                evidence = json.loads(result.stdout)
                evidence.update(offers.summary())
            after = guest_desktop.capture(vm, case) if desktop else _snapshot(vm)
            if desktop:
                errors = guest_desktop.grade(case, before, after, evidence, prompts=case.turns(variant))
            else:
                errors = grade(case.oracle, before, after, evidence, prompts=case.turns(variant))
            if evidence.get("turn_error"):
                errors.append(evidence["turn_error"])
            if desktop:
                evidence.update(desktop_before=before, desktop_after=after)
            else:
                evidence["package_version_after"] = after[0].get(TARGET)
                evidence["package_payload_after"] = after[1][TARGET]
                evidence["other_packages_unchanged"] = {k: v for k, v in before[0].items() if k != TARGET} == {
                    k: v for k, v in after[0].items() if k != TARGET}
            return {"status": "failed" if errors else "passed", "reason": " ".join(errors), "evidence": evidence,
                    "stage": "timeout" if timed_out else "assistant response" if evidence.get("turn_error") else "guest state" if errors else ""}
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        return {"status": "blocked", "reason": str(error), "evidence": {}}
