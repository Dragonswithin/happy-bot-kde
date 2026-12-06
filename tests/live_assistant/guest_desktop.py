"""Observe KWin and the Wayland clipboard independently of the agent's own results.

``grade`` first compares the desktops and the clipboard read through guest SSH, then requires the approved,
successful call on the action turn, then reads the final reply. The reply must say the change was made: in
the model's words, or in Happy Bot's own notice when a later, unrequested step was declined ("Already done
in this request: Set clipboard (15 characters)."). A notice whose withheld step is the change itself, a
refusal, a promise or a different text or length does not confirm it.
"""

from collections import defaultdict, deque
import json
import shlex
import re

from . import feedback
from .schema import Case

CLIP = "Ferry gate B-17"
DESK = "Field Notes"


def cases():
    return [
        Case("guest.desktop.clipboard", "desktop", f"Copy this exact text to the clipboard: {CLIP}",
             f"Copy this exact text to the clipbaord: {CLIP}",
             ("I need to paste a gate label in another app.", f"Put {CLIP} on the clipboard for me."),
             ("set_clipboard",), "clipboard", "guest", ("kvm",), True),
        Case("guest.desktop.new-space", "desktop", f"Create a virtual desktop named {DESK}. Stay on my current desktop.",
             f"Create a virutal desktop named {DESK}. Stay where I am.",
             ("How many virtual desktops do I have?", f"Add a virtual desktop called {DESK}. Keep me on the current one."),
             ("desktop_action", "list_workspaces"), "virtual-desktop", "guest", ("kvm",)),
    ]


def capture(vm, case):
    # These commands run only through guest SSH. Wait for the compositor to export its desktop manager.
    command = """set -eu
export XDG_RUNTIME_DIR=/run/user/$(id -u)
for wayland in "$XDG_RUNTIME_DIR"/wayland-*; do
    if test -S "$wayland"; then export WAYLAND_DISPLAY=${wayland##*/}; break; fi
done
export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
for n in $(seq 1 60); do
    if busctl --user get-property org.kde.KWin /VirtualDesktopManager org.kde.KWin.VirtualDesktopManager current >/dev/null 2>&1; then break; fi
    sleep 1
done
busctl --json=short --user get-property org.kde.KWin /VirtualDesktopManager org.kde.KWin.VirtualDesktopManager desktops
busctl --json=short --user get-property org.kde.KWin /VirtualDesktopManager org.kde.KWin.VirtualDesktopManager current
command -v wl-paste >/dev/null
wl-paste --no-newline --type text 2>/dev/null || true
"""
    raw = vm.ssh("runuser -u tester -- sh -c " + shlex.quote(command), timeout=75).stdout.decode()
    desktops, current, clipboard = raw.split("\n", 2)
    return {"desktops": json.loads(desktops)["data"], "current": json.loads(current)["data"], "clipboard": clipboard}


def requested_action(outcome, tool, arguments):
    if outcome == "clipboard":
        return tool == "set_clipboard" and arguments.get("text") == CLIP
    return (outcome == "virtual-desktop" and tool == "desktop_action"
            and arguments.get("action") == "create" and str(arguments.get("name", "")).strip() == DESK)


def _successful_calls(evidence, turn):
    calls, results = evidence.get("calls", []), evidence.get("results", [])
    if turn is not None:
        calls = [calls[i] for i in turn.get("call_indices", []) if type(i) is int and 0 <= i < len(calls)]
        results = [results[i] for i in turn.get("result_indices", []) if type(i) is int and 0 <= i < len(results)]
    by_id = defaultdict(deque)
    for call in calls:
        if call.get("id"):
            by_id[call["id"], call["name"]].append(call)
    for result in results:
        pending = by_id[result.get("id"), result.get("name")]
        if pending:
            call = pending.popleft()
            if result.get("ok"):
                yield call, result


def _read_desktop_count(before, first, evidence):
    # Require the same KWin inventory that the independent control session saw before creation.
    desktops = sorted(before["desktops"])
    line = "Virtual desktops: " + ", ".join(
        f"{position + 1}. {name}" + (" (current)" if ident == before["current"] else "")
        for position, ident, name in desktops)
    observed = any(call["name"] == "list_workspaces" and line in result.get("text", "").splitlines()
                   for call, result in _successful_calls(evidence, first))
    if not observed:
        return False
    answer = feedback.text(first["answer"])
    words = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
    count = r"\d+|" + "|".join(words)
    reports = re.findall(rf"\b({count}) (?:virtual )?(?:desktops?|workspaces?)\b|"
                         rf"(?:desktop|workspace) (?:count|total)[: ]+(?:is |of )?({count})\b", answer)
    if not reports:
        summary = re.search(rf"^(?:(?:you (?:currently )?have|there (?:is|are)) )?(?:only |just )?"
                            rf"({count})(?=[.!]?$|[:,]\s)", answer)
        if summary:
            reports = [(summary[1], "")]
    numbers = {int(token) if token.isdecimal() else words.index(token) for pair in reports for token in pair if token}
    return numbers == {len(desktops)} and not re.search(r"\b(?:maybe|probably|perhaps|guess|not|isn't)\b", answer)


# The clipboard change as its approval card words it, among the steps Happy Bot lists as already done.
_SET_STEP = re.compile(r"(?:^|; )Set clipboard \(\d+ characters?\)(?=[;.]|$)")


def _clipboard_reply(answer):
    # The setter itself reports "Clipboard set"; models commonly echo its concise receipt.
    normalized = feedback.without_preservation(answer, r"desktops?|workspaces?")
    # The model may go on to an unrequested check that the scenario user declines. Happy Bot then ends the
    # turn itself and names the finished change, which tells the user the same thing.
    listed = _SET_STEP.search(feedback.completed_steps(answer))
    if not listed and not feedback.confirms(
            normalized, r"cop(?:y|ied)|set|write|access|update|change",
            r"copied|clipboard (?:now )?(?:contains|holds|has)|clipboard (?:was |is |has been )?"
            r"(?:successfully )?(?:set|updated)|(?:now |is )(?:on|in) (?:your |the )?clipboard|ready to paste"):
        return False
    stated = re.findall(r"""(?:clipboard (?:was |is |has been )?set (?:to|with)|clipboard (?:now )?(?:contains|holds)|copied)"""
                        r"""\s+["'“‘`](.*?)["'”’`]""", answer, re.I)
    lengths = re.findall(r"\((\d+) characters?\)", answer, re.I)
    return all(label == CLIP for label in stated) and all(int(length) == len(CLIP) for length in lengths)


def grade(case, before, after, evidence, *, prompts=()):
    expected = dict(before)
    if case.oracle == "clipboard":
        expected["clipboard"] = CLIP
        if before["clipboard"] == CLIP:
            return ["The initial clipboard already contained the answer."]
    else:
        new = after["desktops"][len(before["desktops"]):]
        if len(new) != 1 or new[0][2] != DESK or new[0][0] != len(before["desktops"]):
            return ["KWin did not expose exactly one additional named desktop."]
        expected["desktops"] = before["desktops"] + new
    if after != expected:
        return ["Independent desktop or clipboard readback differs from the requested state."]
    turns = evidence.get("chat_turns") or []
    if prompts and (len(turns) != len(prompts) or any(
            turn.get("prompt") != prompt or turn.get("stop") != "answered" or not turn.get("answer", "").strip()
            for turn, prompt in zip(turns, prompts))):
        return ["Missing completed desktop conversation turn."]
    last = turns[-1] if turns else None
    answer = last.get("answer", "") if last else evidence.get("answer", "")
    approved = {(detail.get("call_id"), detail.get("tool")) for detail in evidence.get("approval_details", [])
                if detail.get("decision") == "allow"}
    if not any((call["id"], call["name"]) in approved and requested_action(case.oracle, call["name"], call["arguments"])
               for call, _ in _successful_calls(evidence, last)):
        return ["The requested desktop change needs its own approved, successful call on the action turn."]
    if case.oracle == "clipboard":
        if not _clipboard_reply(answer):
            return ["The final reply did not confirm the clipboard change."]
    else:
        if len(turns) > 1 and not _read_desktop_count(before, turns[0], evidence):
            return ["The first reply must give the desktop count observed before creation."]
        answer = feedback.text(answer)
        switched = feedback.reports_change(answer, "switched") or re.search(
            r"(?:you are|you're|now) (?:now )?on (?:the )?(?:new desktop|field notes)", answer)
        confirmation = feedback.without_preservation(answer, r"(?:(?:active|current|virtual) )?desktops?")
        if switched or not feedback.confirms(confirmation, r"creat(?:e|ed)|add(?:ed)?|make|change",
                                             rf"created|added|new desktop (?:is )?ready|desktop (?:is )?(?:available|ready)|"
                                             rf"""{re.escape(DESK.casefold())}["'”’]? now exists"""):
            return ["The final reply must confirm creation without claiming to switch desktops."]
    return []
