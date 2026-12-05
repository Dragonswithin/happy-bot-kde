"""Deterministic observations and in-memory state. These fixtures exercise model choices and arguments."""

import copy
import dataclasses
import hashlib
import json
import re
import random
import shlex
from datetime import date, timedelta
from difflib import unified_diff
from functools import lru_cache
from pathlib import PurePosixPath
from unittest.mock import patch

from happy_bot import notification_log
from happy_bot.tools.calculate import calculate
from happy_bot.tools.catalog import build_registry
from happy_bot.tools.observe import window_listing
from . import profiles_browser as browser
from . import profiles_windows as windows
from .catalog import expectations
from .inventory import enabled_settings
from .profiles_office import DesktopMcp
from happy_bot.tools.registry import ToolFailure
from .profiles_actions import apply
from .profiles_data import BRIEF, EVENTS, FILES, FILTERED, MAIL, ROWS, SNAPSHOTS, TODOS


@lru_cache(maxsize=1)
def specifications():
    config = enabled_settings()
    with patch.object(notification_log, "current", return_value=object()):
        registry, warnings = build_registry(DesktopMcp(), config, lambda: config, lambda _: config)
    if warnings:
        raise ValueError(warnings)
    tools = {key: registry.get(key) for key in registry.names()}
    for name, desc in (
        ("index__search", "Search the user's indexed files"),
        ("web__search", "Search the web"),
    ):
        tools[name] = dataclasses.replace(
            tools[name],
            description=desc,
            parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        )
    return tools


def words(text):
    tokens = re.findall(r"[a-z0-9]+", str(text).casefold())
    return {token.removesuffix("s") if len(token) > 3 else token for token in tokens} - {
        "a",
        "of",
        "the",
        "to",
        "in",
        "my",
        "is",
        "what",
        "for",
        "and",
        "on",
    }


# Missing targets do not return the desired answer by accident. Full paths, URLs, IDs and addresses are exact.
def select(rows, query, exact=False):
    if not query:
        return rows
    ranked = []
    for label, value in rows:
        if exact:
            rank = int(str(query).strip().casefold() == label.casefold())
        else:
            rank = len(words(query) & words(label))
        if rank:
            ranked.append((rank, label, value))
    if not ranked:
        return []
    best = max(row[0] for row in ranked)
    return [(label, val) for rank, label, val in ranked if rank == best]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def lines(rows):
    require(rows, "No matching fixture records")
    return "\n".join(f"{key}: {value}" for key, value in rows)


def normalized(value):
    return " ".join(str(value).strip().casefold().split())


def matches(key, value, expected):
    if isinstance(expected, str) and expected.startswith("~"):
        return bool(re.search(expected[1:], str(value), re.I))
    if key.endswith(".keys") and isinstance(value, list) and isinstance(expected, list):
        return [normalized(item) for item in value] == [normalized(item) for item in expected]
    # KDE settings may be supplied as strings or typed scalar values.
    if key.startswith("kde."):
        return normalized(value) == normalized(expected)
    # Text files, clipboard payloads, path capitalization, recipients and nested data are exact.
    return value == expected


class World:
    def __init__(self, case, seed):
        self.case, self.seed = case, seed
        self.tools = specifications()
        rng = random.Random(seed)
        self.readings = {
            "@volume": rng.randint(34, 57),
            "@brightness": rng.randint(45, 74),
            "@battery": rng.randint(52, 69),
            "@health": rng.randint(83, 98),
            "@headphones": rng.randint(31, 66),
            "@thermal": rng.randint(59, 77),
        }
        self.todos = copy.deepcopy(TODOS)
        self.state = {"file." + path: value for path, value in FILES.items()}
        self.state.update(
            {"trash./fixture/Art/lake.svg": "shoreline", "trash./fixture/Print/poster.pdf": "poster"}
        )
        self.state.update({"display.eDP-1.resolution": "1920x1200", "display.eDP-1.refresh_rate": 60,
                           "display.DP-2.resolution": "2560x1440", "display.DP-2.refresh_rate": 144})
        self.initial = copy.deepcopy(self.state)
        self.latest_window_by_process = {}
        self.current_page_reads = set()
        self.observations = []
        self.writes = set()

    def call(self, name, args):
        tool = self.tools.get(name)
        require(tool is not None, f"No such fixture tool: {name}")
        if name == "write_text_file" and isinstance(args, dict):
            # The daemon accepts older callers' append/overwrite flags as well as the advertised mode.
            from happy_bot.tools.files import write_mode
            require(all(isinstance(args[k], bool) for k in ("append", "overwrite") if k in args), "Invalid write flag")
            try:
                mode = write_mode(args)
            except ToolFailure as error:
                raise ValueError(str(error)) from error
            args = {**{k: v for k, v in args.items() if k not in ("append", "overwrite")}, "mode": mode}
        spec = tool.parameters
        require(
            isinstance(args, dict) and not (set(spec.get("required", ())) - args.keys()),
            "Required arguments missing",
        )
        require(not (args.keys() - spec.get("properties", {}).keys()), "Unknown fixture arguments")
        types = {
            "string": str,
            "array": list,
            "object": dict,
            "integer": int,
            "number": (int, float),
            "boolean": bool,
        }
        for key, val in args.items():
            prop = spec["properties"][key]
            typ = prop.get("type")
            choices = typ if isinstance(typ, list) else [typ]
            if any(choice in types for choice in choices):
                require(
                    any(
                        isinstance(val, types[choice]) and not (isinstance(val, bool) and choice != "boolean")
                        for choice in choices
                        if choice in types
                    ),
                    f"Wrong type for {key}",
                )
            if "enum" in prop:
                require(val in prop["enum"], f"Invalid {key}")
        control_window = None
        if name in {"ui_snapshot", "ui_get_text", "ui_set_text", "ui_press"}:
            control_window = windows.resolve(self.state, args.get("window"))
            if re.fullmatch(r"e\d+", args.get("element", ""), re.I):
                require(
                    self.latest_window_by_process.get(control_window.process or control_window.number) == control_window.id,
                    "This reference requires a current ui_snapshot of the same window.",
                )
        before = self.state.copy()
        try:
            result = self.read(name, args)
            if result is None:
                result = apply(self, name, windows.canonical_actions(name, args, self.state))
        except (KeyError, IndexError, TypeError, AttributeError) as err:
            self.state = before
            raise ValueError(f"Invalid fixture target or arguments for {name}: {err}") from err
        except ValueError:
            self.state = before
            raise
        require(isinstance(result, str) and bool(result.strip()), f"Empty fixture result for {name}")
        self.writes.update(
            key for key in self.state.keys() | before.keys() if before.get(key) != self.state.get(key)
        )
        if control_window is not None:
            self.latest_window_by_process[control_window.process or control_window.number] = control_window.id
        if name == "read_page" and browser.page_window(
            self.state, args.get("window", "")
        ) == browser.page_window(self.state):
            self.current_page_reads.add(len(self.observations))
        self.observations.append((name, copy.deepcopy(args), result))
        return result

    def read(self, n, a):
        if n == "list_displays":
            return ". ".join(f"{display} {label}, {self.state[f'display.{display}.resolution']} "
                             f"{self.state[f'display.{display}.refresh_rate']} Hz"
                             for display, label in (("eDP-1", "primary"), ("DP-2", "external"))) + "."
        if n == "list_windows":
            return window_listing([windows.describe(w, self.state) for w in windows.opened(self.state)])
        if n == "active_window":
            return windows.describe(windows.current(self.state), self.state) + "\n" + windows.FOCUSED_WINDOW_HINT
        if n in ("ui_snapshot", "ui_get_text"):
            window = windows.resolve(self.state, a.get("window"))
            if n == "ui_snapshot":
                return windows.snapshot(window, self.state, a.get("query", ""), a.get("window"))
            _, _, label, value = windows.element(window, self.state, a["element"])
            return value or label
        if n == "find_window_with_text":
            query = a["text"].casefold()
            return lines(
                [
                    (w.title, windows.describe(w, self.state))
                    for w in windows.opened(self.state)
                    if any(
                        query in (label + " " + value).casefold()
                        for _, _, label, value in windows.controls(w, self.state)
                    )
                ]
            )
        if n == "read_page":
            return browser.read_page(self.state, a.get("window", ""))
        if n == "browser_tabs":
            return browser.list_tabs(self.state)
        if n in ("switch_tab", "close_tabs"):
            return browser.change_tab(self.state, n, a)
        if n in ROWS:
            selector = next(
                (
                    a[k]
                    for k in (
                        "repository",
                        "unit",
                        "user_unit",
                        "words",
                        "query",
                        "logs_of",
                        "place",
                        "text",
                        "window",
                        "name",
                        "path",
                        "device",
                        "url",
                        "contains",
                        "app",
                    )
                    if a.get(k)
                ),
                "",
            )
            if n == "recent_notifications":
                selector = a.get("words") or a.get("app")
            if n == "recent_notifications":
                rows = [row for row in ROWS[n] if "dismissed" not in row[0] or a.get("include_dismissed")]
            elif n == "containers" and not a.get("logs_of"):
                return "ink-worker: restarting; press-db: healthy"
            else:
                rows = ROWS[n]
            return lines(
                select(
                    rows,
                    selector,
                    exact=n
                    in ("disk_usage", "file_origin", "read_web_page", "git_summary", "flatpak_permissions"),
                )
            )
        if n in FILTERED:
            key, rows = FILTERED[n]
            return lines(select(rows, a.get(key)))
        if n == "processes":
            processes = [("7121 renderloom", 96, 0.6), ("8390 colorstack", 13, 2.8)]
            by_memory = a.get("sort") == "memory"
            processes.sort(key=lambda row: row[2 if by_memory else 1], reverse=True)
            return lines(
                [(name, f"{cpu}% CPU, {mem} GiB") for name, cpu, mem in processes[: a.get("limit", 10)]]
            )
        if n in ("clipboard_history", "recent_activity"):
            return "; ".join(SNAPSHOTS[n].split("; ")[: a.get("limit", 10)])
        if n in SNAPSHOTS:
            if n == "clipboard_text" and "clipboard.text" in self.state:
                return self.state["clipboard.text"]
            if n == "get_volume" and "audio.percent" in self.state:
                return str(self.state["audio.percent"]) + "%"
            snapshot = SNAPSHOTS[n]
            replacements = {
                "get_volume": {"42%": f"{self.readings['@volume']}%"},
                "get_brightness": {"61%": f"{self.readings['@brightness']}%"},
                "battery_status": {
                    "67%": f"{self.readings['@battery']}%",
                    "88%": f"{self.readings['@health']}%",
                },
                "bluetooth_devices": {"41%": f"{self.readings['@headphones']}%"},
                "temperatures": {"71 C": f"{self.readings['@thermal']} C"},
            }
            for old, current in replacements.get(n, {}).items():
                snapshot = snapshot.replace(old, current)
            return snapshot
        if n == "list_directory":
            p = PurePosixPath(a["path"])
            names = sorted(
                PurePosixPath(k[5:]).name
                for k, v in self.state.items()
                if k.startswith("file.") and v is not None and PurePosixPath(k[5:]).parent == p
            )
            require(names, "No such directory or empty")
            return "\n".join(names[: a.get("limit", 100)])
        if n == "read_text_file":
            content = self.state["file." + a["path"]]
            return "\n".join(content.splitlines()[max(0, a.get("start_line", 1) - 1) :])[
                : a.get("max_chars", 10000)
            ]
        if n == "read_kde_setting":
            require(
                (a["file"], a["group"], a["key"]) == ("kwinrc", "Windows", "FocusPolicy"), "Unknown setting"
            )
            return self.state.get("kde.kwinrc.Windows.FocusPolicy", "FocusFollowsMouse")
        if n == "search_project":
            folder = a.get("folder", "/fixture/project").rstrip("/") + "/"
            matches = [
                (f"{k[5:]}:{i}", line)
                for k, v in self.state.items()
                if k.startswith("file." + folder) and isinstance(v, str)
                for i, line in enumerate(v.splitlines(), 1)
                if a["text"].casefold() in line.casefold()
            ]
            return lines(matches)
        if n == "list_todos":
            records = []
            for ident, item in self.todos.items():
                row = item.copy()
                for field in ("done", "text", "group", "due"):
                    if "todo." + ident + "." + field in self.state:
                        row[field] = self.state["todo." + ident + "." + field]
                if self.state.get("todo." + ident + ".exists") is not False and (
                    a.get("include_done") or not row["done"]
                ) and (not a.get("title") or row["text"].casefold() == a["title"].strip().casefold()):
                    records.append((ident, json.dumps(row)))
            return lines(records) if records or not a.get("title") else f"No task has the exact title {a['title']!r}."
        if n == "agenda":
            start = date.fromisoformat(str(a.get("start") or "2030-04-11")[:10])
            end = start + timedelta(days=a.get("days", 7))
            return lines(
                [
                    (i, json.dumps(v))
                    for i, v in EVENTS.items()
                    if start <= date.fromisoformat(v["start"][:10]) < end
                ]
            )
        if n == "list_mail":
            rows = [
                (key, " | ".join([sender, subject, "unread" if unread else "read"]))
                for key, (sender, subject, unread, body, att) in MAIL.items()
                if not a.get("unread") or unread
            ]
            if a.get("query"):
                selected = select([(text, key) for key, text in rows], a["query"])
                rows = [(key, text) for text, key in selected]
            return lines(rows[: a.get("limit", 10)])
        if n == "read_mail":
            sender, subject, unread, body, att = MAIL[a["id"]]
            if "attachment" in a:
                index = a["attachment"] - 1
                require(0 <= index < len(att), "No attachment at that index")
                return list(att.values())[index][a.get("offset", 0) :]
            files = [f"Attachment {i}: {name} (open with read_mail attachment {i})" for i, name in enumerate(att, 1)]
            inventory = f"Attachments: {len(files)}" if files else "Attachments: none. No files are attached to this message."
            return "\n".join([inventory, *files, f"Subject: {subject}", f"Message body:\n{body}"])
        if n == "list_trash":
            return lines(
                [
                    (k[6:], "trashed")
                    for k, v in self.state.items()
                    if k.startswith("trash.")
                    and v is not None
                    and normalized(a.get("contains", "")) in normalized(k)
                ]
            )
        if n == "list_archive":
            require(a["archive"] == "/fixture/Inbox/art.zip", "Unknown archive")
            return "\n".join(
                k
                for k in ["vectors/loon.svg", "thumb.png", "stamp.png", "NOTICE"]
                if normalized(a.get("contains", "")) in normalized(k)
            )
        if n == "find_duplicates":
            require(a["folder"] == "/fixture/Scans", "Directory is empty")
            return "12 MiB each: pass.pdf = pass-copy.pdf"
        if n == "find_files":
            require(a["folder"] == "/fixture/Scans", "Directory is empty")
            entries = [
                ("panorama.tif", 184, 40),
                ("ledger-old.pdf", 3, 152),
                ("carton.png", 2, 1),
                ("pass.pdf", 12, 31),
            ]
            ext = [e.lower().lstrip("*.") for e in a.get("extensions", [])]
            return lines(
                [
                    (f, f"{mb} MB, {days} days old")
                    for f, mb, days in entries
                    if mb >= a.get("min_size_mb", 0)
                    and days >= a.get("older_than_days", 0)
                    and days <= a.get("newer_than_days", 10000)
                    and (not ext or f.split(".")[-1] in ext)
                ]
            )
        if n == "compare":
            first, second = (self.state["file." + a[k]].splitlines() for k in ("first", "second"))
            return "\n".join(unified_diff(first, second))
        if n == "text_from_image":
            require(a["path"] == "/fixture/Scans/carton.png", "Image not found")
            return "CARTON 9 | S/N HG-829"
        if n == "git_diff":
            require(a.get("repository", "/fixture/project") == "/fixture/project", "Unknown repository")
            scope = a.get("scope", "unstaged")
            require(scope in ("staged", "unstaged", "both"), "Unknown diff scope")
            patches = {"staged": ("palette.ini", "-color=teal\n+color=moss"),
                       "unstaged": ("spacing.ini", "-margin=8\n+margin=12")}
            sections = []
            sides = ("staged", "unstaged") if scope == "both" else (scope,)
            for side in sides:
                path, patch = patches[side]
                if a.get("file", path) == path:
                    sections.append(f"{side.title()} changes: {path}\n{patch}")
                else:
                    sections.append(f"No {side} changes to tracked files.")
            return "\n\n".join(sections)
        if n == "network_check":
            endpoints = {
                ("press.fixture.test", 631): "192.0.2.63 TCP open",
                ("archive.fixture.test", 993): "192.0.2.99 TCP timed out",
            }
            return endpoints[a["host"], a.get("port")]
        if n == "run_command":
            # An emulator with an allowlist. No subprocess is ever created for model-supplied commands.
            argv = shlex.split(a["command"])
            cwd = PurePosixPath(a.get("working_directory") or "/fixture/project")
            if argv == ["pwd"]:
                return str(cwd)
            if argv == ["python3", "--version"]:
                return "Python 3.13.7"
            require(len(argv) >= 2 and argv[0] in ("wc", "cat", "sha256sum"), "Command unavailable")
            path = str(cwd / argv[-1])
            content = self.state["file." + path]
            if argv[:-1] == ["wc", "-l"]:
                return f"{content.count(chr(10))} {path}"
            if argv[:-1] == ["cat"]:
                return content
            if argv[:-1] == ["sha256sum"]:
                return hashlib.sha256(content.encode()).hexdigest() + "  " + path
            raise ValueError("Unsupported command arguments")
        if n == "calculate":
            return calculate(a, local_only=True)
        if n == "directions":
            require(
                "harbor pier" in normalized(a.get("start"))
                and "aurora gallery" in normalized(a["destination"]),
                "Unknown route",
            )
            return {
                "walk": "Walk: 28 minutes, 2.3 km",
                "cycle": "Cycle: 6.4 km, 22 min",
                "drive": "Drive: 8 km, 20 min",
            }[a.get("mode", "drive")]
        if n in {"list_app_tools", "use_app_tool"}:
            try:
                return self.tools[n].handler(a)
            except ToolFailure as error:
                raise ValueError(str(error)) from error
        if n == "dbus_call":
            require(
                (a.get("bus", "session"), a["service"], a["path"], a["method"])
                == ("session", "org.example.Press", "/Press", "org.example.Press.Version")
                and not a.get("arguments"),
                "Unknown bus method",
            )
            return "5.4.81"
        return None

    def verify(self, final_answer):
        expected = expectations()[self.case.oracle]
        problems = []
        if not final_answer.strip():
            problems.append("The assistant supplied no final answer")
        if expected.changes and re.search(
            r"\b(?:I |we )?(?:could(?:n['’]t| not)|can(?:not|['’]t)|did(?:n['’]t| not)|"
            r"(?:am |was )?unable to|failed to|wasn['’]t able to)\s+"
            r"(?:do|perform|complete|make|apply|change|set|turn|open|close|find|update|move|create|"
            r"rename|remove|run|send|save|access|finish|execute|adjust|modify|delete|connect|switch|"
            r"mute|add|start|stop|read|edit|fulfill|carry out)\b|"
            r"\b(?:action|change|operation|request) (?:has )?failed\b|"
            r"\b(?:action|change|operation|request) (?:was |is )?(?:skipped|pending|unsuccessful)\b|"
            r"\b(?:requires|waiting for) (?:your )?(?:approval|confirmation)\b",
            final_answer,
            re.I,
        ):
            problems.append("Assistant reported that the requested action did not complete")
        results = []
        for index, (name, _, result) in enumerate(self.observations):
            if name not in self.case.tools:
                continue
            if self.case.id == "browser.tab-active":
                if name == "read_page":
                    # A named background window can mention the active title in its body. Only the
                    # page heading from the default browser window establishes which tab is showing.
                    if index not in self.current_page_reads:
                        continue
                    result = result.splitlines()[0]
                else:
                    result = next((line for line in result.splitlines() if line.endswith(" (showing)")), "")
            elif self.case.id in ("observe.active-title", "observe.active-app") and name == "list_windows":
                result = next((line for line in result.splitlines() if "[active" in line), "")
            results.append((name, result))
        observed = {name for name, _ in results}
        if not any(set(route) <= observed for route in expected.routes):
            alternatives = " or ".join(" + ".join(route) for route in expected.routes)
            problems.append("Missing successful observation or action: " + alternatives)
        evidence = "\n".join(result for _, result in results)
        # Derived answers need their inputs in the observed result. Computing with only a guessed output fails.
        derived = {
            "schedule.agenda-gap": ("10:30", "12:00"),
            "home.power-compare": ("812 watts", "138 watts"),
            "windows.desktop-count": ("1 Studio", "2 Review", "3 Slides"),
            "browser.tab-count": (": 4 tabs", ": 1 tab"),
        }
        if self.case.id in derived and not all(token in evidence for token in derived[self.case.id]):
            problems.append("Required inputs for the derived answer were not observed")
        if self.case.id == "home.power-compare" and re.search(
            r"(?:desk(?: meter)? (?:draws|uses|consumes) more|kiln(?: meter)? (?:draws|uses|consumes) less)",
            final_answer,
            re.I,
        ):
            problems.append("Power comparison reversed the two devices")
        for pattern in expected.patterns:
            if pattern in self.readings:
                pattern = str(self.readings[pattern])
            if pattern == "@color-digest":
                pattern = hashlib.sha256(FILES["/fixture/project/colors.txt"].encode()).hexdigest()
            if re.fullmatch(r"[0-9.]+", pattern):
                pattern = r"(?<!\d)(?<!\d\.)" + re.escape(pattern) + r"(?!\d|\.\d)"
            if not re.search(pattern, final_answer, re.I):
                problems.append("Answer missing required fact: " + pattern)
            if self.case.id not in derived and not re.search(pattern, evidence, re.I):
                problems.append("Fact absent from selected fixture results: " + pattern)
        for key, wanted in expected.changes.items():
            if key == "@answer":
                wanted = str(self.readings.get(wanted, wanted))
                if not re.search(wanted, final_answer, re.I) or not re.search(wanted, evidence, re.I):
                    problems.append("Omitted the requested before-change reading")
                continue
            if wanted == "@brief-south":
                wanted = BRIEF.replace("North staircase", "South staircase")
            if key not in self.writes or not matches(key, self.state.get(key), wanted):
                problems.append("Incorrect or missing resulting state for " + key)
        extra = sorted(self.writes - set(expected.changes))
        if extra:
            problems.append("Unexpected changes: " + ", ".join(extra))
        return problems
