"""Behavioral cases for the simulated desktop. Fixture observations live separately in profiles_data.py.

Each row in the domain tables has an id, tool names, a user request and its independently checked
outcome. A read outcome is a regex (separate required expressions with &&). A change outcome is a
JSON object containing the expected changes to desktop state. A slash separates alternative valid tool paths. Unmentioned state must be preserved.

Every case is asked three ways: as written, with one typo (misspell), and as a conversation. The
conversation is the row's own turns when it has several (>>), else the hand-written turns in
catalog_conversations.py, else the request reworded as one polite turn (conversational).
"""

import json
import re
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from .schema import Case
from .catalog_conversations import DIALOGUES
from . import catalog_desktop, catalog_personal, catalog_work


@dataclass(frozen=True)
class Expectation:
    patterns: tuple
    changes: dict
    routes: tuple[tuple[str, ...], ...]


def _date_pattern(match):
    """Allow the ways a date is written in English while checking any year the answer supplies.

    Either order of day and month, the month in full or as its first three letters, the day with or without
    its ordinal ending ("18th") and "of" ("18th of May"), and the ISO form.
    """
    value = date.fromisoformat(match[1])
    full = value.strftime("%B")
    month = full if len(full) == 3 else rf"(?:{full}|{full[:3]}\.?)"
    day = rf"0?{value.day}(?:st|nd|rd|th)?(?!\d)"
    year = rf"(?:,?\s+{value.year}\b|(?!,?\s+\d{{4}}\b))"
    return rf"\b(?:{value.isoformat()}\b|(?:{month}\s+{day}|{day}(?:\s+of)?\s+{month})(?!\w){year})"


def misspell(text):
    replacements = {
        "calendar": "calender",
        "screen": "scren",
        "window": "widnow",
        "What": "Waht",
        "Which": "Wich",
        "desktop": "destkop",
        "folder": "floder",
        "Open": "Opne",
        "image": "imgae",
        "Please": "Plase",
        "the": "teh",
        "files": "fiels",
        "Show": "Shwo",
        "does": "dose",
        "Find": "Fidn",
    }
    for original, typo in replacements.items():
        if re.search(r"\b" + original + r"\b", text):
            return re.sub(r"\b" + original + r"\b", typo, text, count=1)
    # Transpose adjacent letters of a word, preserving paths, numbers, units and quoted values.
    for match in re.finditer(r"[A-Za-z]{3,}", text):
        word = match[0]
        for i in range(1, len(word) - 1):
            if word[i] != word[i + 1]:
                return (
                    text[: match.start()]
                    + word[:i]
                    + word[i + 1]
                    + word[i]
                    + word[i + 2 :]
                    + text[match.end() :]
                )
    raise ValueError(text)


def conversational(prompt, area):
    # Give imperative requests a conversational form; handle questions grammatically.
    if prompt.endswith("?"):
        return ("I could use your help here. " + prompt,)
    # A request is never split into a bare reason and a command here: "I need this so I can find it." as an
    # opening turn names nothing, and a model then acts on a guess. Two-turn conversations are written by
    # hand in catalog_conversations.py, where the first turn can say what the second one refers to.
    first = prompt[0].lower() + prompt[1:].rstrip(".")
    if first.split()[0] in {
        "bring",
        "close",
        "tile",
        "put",
        "place",
        "set",
        "turn",
        "open",
        "move",
        "rename",
        "enable",
        "find",
        "create",
        "mute",
        "switch",
        "copy",
        "make",
        "remove",
        "show",
        "read",
        "give",
        "compare",
        "delete",
        "save",
        "run",
    }:
        return ("Could you " + first + " for me?",)
    return ("Here’s what I’d like help with. " + prompt,)


def _records():
    for module in (catalog_desktop, catalog_personal, catalog_work):
        for area, rows in module.TABLES.items():
            for line in rows.strip().splitlines():
                if not line.strip():
                    continue
                ident, tools, request, outcome = (field.strip() for field in line.split(" | "))
                turns = tuple(request.split(" >> "))
                prompt = " ".join(turns)
                changes = json.loads(outcome) if outcome.startswith("{") else {}
                terms = () if changes else tuple(re.sub(r"@date\((\d{4}-\d{2}-\d{2})\)", _date_pattern, term)
                                                 for term in outcome.split(" && "))
                key = area + "." + ident
                routes = tuple(tuple(route.split()) for route in tools.split(" / "))
                case = Case(
                    id=key,
                    area=area,
                    prompt=prompt,
                    typo=misspell(prompt),
                    conversation=DIALOGUES.get(
                        key, turns if len(turns) > 1 else conversational(prompt, area)
                    ),
                    tools=tuple(dict.fromkeys(name for route in routes for name in route)),
                    oracle=key,
                    profile="desktop",
                    workspace="/fixture/project" if key.startswith("shell.git-") or key == "shell.cwd" else "",
                    quick=key
                    in {
                        "windows.desktop-name",
                        "apps.autostart-list",
                        "system.thermal-drive",
                        "home.humidity",
                        "shell.git-staged",
                        "files.edit",
                        "phone.notice-code",
                        "notifications.file",
                        "schedule.todo-regroup",
                        "observe.math-percent",
                        "gui.progress-dialog",
                        "browser.tab-active",
                        "connected.read-cell",
                        "research.web-compare",
                    },
                )
                yield case, Expectation(terms, changes, routes)


def cases():
    return [case for case, _ in _records()]


@lru_cache(maxsize=1)
def expectations():
    return {case.id: expect for case, expect in _records()}
