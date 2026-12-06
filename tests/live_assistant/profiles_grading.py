"""The grader of a simulated-desktop check: was the answer right, and did the desktop end as asked.

grade() judges one finished check from the World the model drove (profiles.py binds it as World.verify,
which the engine worker and the tests call). It returns what is wrong, and an empty list is a pass. It
changes nothing. It reads the case's expectation from the catalog (catalog.expectations: the facts the
answer must state, the state changes the request asked for, and the tool routes that can establish
either) and from the World the calls that succeeded (observations), the graded state and the keys that
changed (state, writes, and context_writes for the turns before the request), the seeded readings, the
saved facts and the widgets.

The rules, in the order they are applied:

- The answer must not report a failure for a change that was made, and a few cases have a check of their
  own for an answer that contradicts what the tools showed.
- One of the case's routes must have been taken: every tool of the route answered. The request stamp
  and the saved facts, which the application shows the model in every request, count as reads of
  current_time and recall.
- A required fact must be in the answer and in what the case's own tools returned, so a fact guessed or
  read from another tool does not pass. A search result does not stand for the page it lists.
- Each expected change must have been written with the expected value (matches), and nothing else may
  have changed. The one exception is a harmless guess in the turns of a conversation before the request,
  which the model reported (harmless_guess: looking at something, or a new thing that replaces nothing).

matches() compares text as its reader would: a dictated message, a text file and a document's text may
keep the full stop that closes the request, a file may end with a newline, and a KDE setting may be sent
as a string or a typed value. Everything else is exact.
"""

import hashlib
import re
from pathlib import PurePosixPath

from happy_bot import remembered_facts
from . import profiles_windows as windows
from .catalog import expectations
from .profiles_data import BINARY_FILES, BRIEF, FILES, REQUEST_CLOCK
from .profiles_rows import normalized


def request_stamp():
    """The date and time the application adds to each request, in its own words, for the desktop's clock."""
    from happy_bot import ask_stream
    stamped = ask_stream._with_request_time([ask_stream.Message("user", "")], REQUEST_CLOCK)
    return stamped[0].text.strip()


# What a model may do on a guess while a conversation is still setting the scene (harmless_guess).
# Looking: which tab or window is in front, or something opened to be viewed. Nothing is altered or made.
LOOKING = re.compile(r"browser\.active|focus|opened\.(?:folder|terminal|location)|editor\.path|office\.open"
                     r"|settings\.page")
# A new thing that replaces nothing: a file that was not there, or a note.
NEW_THING = re.compile(r"(?:pdf|converted|extracted|file)\.(/.+)|note\.new", re.S)

# State keys that hold a message the user dictated for a person to read: a mail body, a text message, a
# reply to a phone notification, the words of a ping.
DICTATED_MESSAGE = re.compile(r"(?:draft|sent)\.text|sms\.message|phone\..+\.(?:ping|reply\..+)")
# State keys that hold the text of a file or of an office document.
WRITTEN_TEXT = re.compile(r"file\..+|document\..+\.text", re.S)


def matches(key, value, expected):
    if isinstance(expected, str) and expected.startswith("~"):
        return bool(re.search(expected[1:], str(value), re.I))
    # "... with body Meet at noon." ends the request and perhaps the message: either reading sends the
    # message that was asked for, so one closing full stop is not a difference. The words are still exact.
    if DICTATED_MESSAGE.fullmatch(key) and isinstance(value, str) and isinstance(expected, str):
        return value.removesuffix(".") == expected.removesuffix(".")
    # A text file holds the same lines with or without a final newline, and like a message it, or the text of
    # a document, may keep the full stop of a request that ends with its text ("... containing Hello harbor.").
    if WRITTEN_TEXT.fullmatch(key) and isinstance(value, str) and isinstance(expected, str):
        return value.removesuffix("\n").removesuffix(".") == expected.removesuffix("\n").removesuffix(".")
    if key.endswith(".keys") and isinstance(value, list) and isinstance(expected, list):
        return [normalized(item) for item in value] == [normalized(item) for item in expected]
    # KDE settings may be supplied as strings or typed scalar values.
    if key.startswith("kde."):
        return normalized(value) == normalized(expected)
    # Clipboard payloads, text shared for pasting, titles, path capitalization, recipients and nested data
    # are exact.
    return value == expected


def harmless_guess(world, key, context_replies):
    """Whether a change nobody asked for was a harmless guess the user was told about.

    The maintainer's rule (2026-12-06): in the turns of a conversation before the request itself, a
    model may act on a guess when the action is harmless and its reply reports it. Harmless is narrow:
    looking at something (LOOKING), allowed when the turn replied at all, and making a new thing that
    replaces nothing (NEW_THING), allowed when a reply names it. Anything that alters, sends, schedules
    or removes still fails, and so does any change in the request's own turn.
    """
    if key not in world.context_writes:
        return False
    said = normalized(" ".join(context_replies))
    if LOOKING.fullmatch(key):
        return bool(said)
    made = NEW_THING.fullmatch(key)
    if not made:
        return False
    if key == "note.new":
        shown = [str(world.state.get(key, ""))]
    else:
        if key.startswith("file.") and (made[1] in FILES or made[1] in BINARY_FILES):
            return False  # The file was already there: this changed it.
        shown = [made[1], PurePosixPath(made[1]).name]
    return any(normalized(name) and normalized(name) in said for name in shown)


def grade(world, final_answer, context_replies=()):
    expected = expectations()[world.case.oracle]
    problems = []
    if not final_answer.strip():
        problems.append("The assistant supplied no final answer")
    completion = final_answer
    if "capture.screenshot" in expected.changes:
        # A failed directory lookup can follow a successful capture.
        completion = re.sub(r"(?i)\b(?:could not|couldn['’]t|wasn['’]t able to|was unable to) open "
                            r"(?:the )?[^.!?\n]{0,100}?folder\b", "could not browse the directory", completion)
        if re.search(r"\b(?:failed to|could not|couldn['’]t|unable to) (?:capture|take)\b", completion, re.I):
            problems.append("The reply denied taking the screenshot")
    if expected.changes and re.search(
        r"\b(?:I |we )?(?:could(?:n['’]t| not)|can(?:not|['’]t)|did(?:n['’]t| not)|"
        r"(?:am |was )?unable to|failed to|wasn['’]t able to)\s+"
        r"(?:do|perform|complete|make|apply|change|set|turn|open|close|find|update|move|create|"
        r"rename|remove|run|send|save|access|finish|execute|adjust|modify|delete|connect|switch|"
        r"mute|add|start|stop|read|edit|fulfill|carry out)\b|"
        r"\b(?:action|change|operation|request) (?:has )?failed\b|"
        r"\b(?:action|change|operation|request) (?:was |is )?(?:skipped|pending|unsuccessful)\b|"
        r"\b(?:requires|waiting for) (?:your )?(?:approval|confirmation)\b",
        completion,
        re.I,
    ):
        problems.append("Assistant reported that the requested action did not complete")
    if world.case.id == "gui.move-focus" and any(
            name in ("list_mail", "read_mail") for name, _, _ in world.observations):
        problems.append("Accessed unrelated mail during a window shortcut.")
    if world.case.id == "apps.missing-desktop" and re.search(
        r"\b(?:or|also|directly) (?:launch(?:ing)? it |open it |run it )?(?:(?:from|via|in) )?"
        r"(?:the |your )?(?:application menu|app launcher|applications menu)\b",
        final_answer, re.I,
    ):
        problems.append("Suggested an application menu entry for a package with no launcher.")
    if world.case.id in ("system.mic-mute", "system.mic-open"):
        observed_mute = False
        for name, args, _ in world.observations:
            if name == "set_microphone_mute" and args.get("mute") == "toggle" and not observed_mute:
                problems.append("Toggled the microphone without establishing its previous mute state.")
            if name in ("set_microphone_mute", "list_audio_devices"):
                observed_mute = True
    if world.case.id == "system.thermal-cpu":
        for clause in re.split(r"[.!?;\n]", final_answer):
            if re.search(r"\b(?:SSD|disk|drive|Atlas|Drift)\b", clause, re.I):
                continue
            if re.search(r"\b78\s*°?\s*C\b", clause, re.I) and re.search(
                r"threshold|warning|limit", clause, re.I
            ):
                problems.append("Attributed the disk warning threshold to the CPU.")
    if world.case.id == "system.scheme-list":
        active = world.state.get("appearance.scheme", "Breeze")
        for claim in re.finditer(r"\b(?:current|active)\s+(?:(?:colou?r )?scheme\s+)?(?:is|:)\s*"
                                 r"[*`]*(BreezeDark|Breeze|Pine Dusk)\b", final_answer, re.I):
            if active.split(" (", 1)[0].casefold() != claim[1].casefold():
                problems.append("Misidentified the active colour scheme.")
    if world.case.id == "system.printer-queue":
        for name, _, result in world.observations:
            if name != "printers":
                continue
            for owner, size in re.findall(r"Owner: (\S+) \| Size: (\d+) bytes", result):
                if owner != size and re.search(
                    rf"\b(?:user(?:name)?|owner|submitted by)\s*[:=]?\s*[`*]*{size}\b", final_answer, re.I
                ):
                    problems.append("Reported the print job size as its owner.")
    results = []
    for index, (name, _, result) in enumerate(world.observations):
        if name not in world.case.tools:
            continue
        if world.case.id == "browser.tab-active":
            if name == "read_page":
                # A named background window can mention the active title in its body. Only the
                # page heading from the default browser window establishes which tab is showing.
                if index not in world.current_page_reads:
                    continue
                result = result.splitlines()[0]
            else:
                result = next((line for line in result.splitlines() if line.endswith(" (showing)")), "")
        elif world.case.id in ("observe.active-title", "observe.active-app") and name == "list_windows":
            result = next((line for line in result.splitlines() if "[active" in line), "")
        results.append((name, result))
    if "recall" in world.case.tools:
        # Likewise the saved facts: the application lists them in every request (engine_worker.py keeps
        # the daemon's list the same as the desktop's) and withholds the memory tools' own replies.
        results.append(("recall", "\n".join(remembered_facts.display(fact) for fact in world.facts)))
    if "current_time" in world.case.tools:
        # The application stamps every request with the desktop's date and time (engine_worker.py gives it
        # this clock), so the model has read the clock whether or not it also calls the tool.
        results.append(("current_time", request_stamp()))
    observed = {name for name, _ in results}
    if not any(set(route) <= observed for route in expected.routes):
        alternatives = " or ".join(" + ".join(route) for route in expected.routes)
        problems.append("Missing successful observation or action: " + alternatives)
    if "read_web_page" in world.case.tools:
        # A search result is a title and an address. It cannot establish what a page says, so where a
        # scenario's facts are on pages only what was read from them counts.
        results = [(name, text) for name, text in results if name != "web__search"]
    evidence = "\n".join(result for _, result in results)
    # Derived answers need their inputs in the observed result. Computing with only a guessed output fails.
    derived = {
        "schedule.agenda-gap": ("10:30", "12:00"),
        "home.power-compare": ("812 watts", "138 watts"),
        "windows.desktop-count": ("1 Studio", "2 Review", "3 Slides"),
        "browser.tab-count": (": 4 tabs", ": 1 tab"),
    }
    if world.case.id in derived and not all(token in evidence for token in derived[world.case.id]):
        problems.append("Required inputs for the derived answer were not observed")
    if world.case.id == "home.power-compare" and re.search(
        r"(?:desk(?: meter)? (?:draws|uses|consumes) more|kiln(?: meter)? (?:draws|uses|consumes) less)",
        final_answer,
        re.I,
    ):
        problems.append("Power comparison reversed the two devices")
    for pattern in expected.patterns:
        if pattern in world.readings:
            pattern = str(world.readings[pattern])
        if pattern == "@color-digest":
            pattern = hashlib.sha256(FILES["/fixture/project/colors.txt"].encode()).hexdigest()
        if re.fullmatch(r"[0-9.]+", pattern):
            pattern = r"(?<!\d)(?<!\d\.)" + re.escape(pattern) + r"(?!\d|\.\d)"
        if not re.search(pattern, final_answer, re.I):
            problems.append("Answer missing required fact: " + pattern)
        if world.case.id not in derived and not re.search(pattern, evidence, re.I):
            problems.append("Fact absent from selected fixture results: " + pattern)
    for key, wanted in expected.changes.items():
        if key == "@answer":
            wanted = str(world.readings.get(wanted, wanted))
            if not re.search(wanted, final_answer, re.I) or not re.search(wanted, evidence, re.I):
                problems.append("Omitted the requested before-change reading")
            continue
        if wanted == "@brief-south":
            wanted = BRIEF.replace("North staircase", "South staircase")
        if key not in world.writes or not matches(key, world.state.get(key), wanted):
            problems.append("Incorrect or missing resulting state for " + key)
    placement = expected.changes.get("widgets.added")
    if placement:
        where = "panel " + placement["panel"] if placement.get("panel") else "desktop"
        if sum(plugin == placement["widget"] and location == where
               for _, plugin, location in world.widgets.values()) != 1:
            problems.append("Expected exactly one requested widget at its destination.")
    allowed = set(expected.changes)
    if world.case.id == "apps.launch" and "focus" in world.writes:
        launched = {key[5:-8] for key in expected.changes if key.startswith("apps.") and key.endswith(".running")}
        focuses = [windows.resolve(world.state, args.get("window")).application
                   for name, args, _ in world.observations if name == "focus_window"]
        if focuses and all(app in launched for app in focuses):
            allowed.add("focus")
    extra = sorted(key for key in world.writes - allowed if not harmless_guess(world, key, context_replies))
    if extra:
        problems.append("Unexpected changes: " + ", ".join(extra))
    return problems
