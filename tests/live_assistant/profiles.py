"""Deterministic observations and in-memory state. These fixtures exercise model choices and arguments.

World.call checks a request against the production schema, puts its arguments in one spelling
(profiles_arguments.py), then answers it from World.read or, when that has no answer, from
profiles_actions.apply. World.read holds the observations, and passes on the tools that have their own
module: a tool that runs production code goes to its backend in profiles_backends.py (the BACKED
table), reads and changes alike, a search answered from fixed rows to profiles_rows.py, window
placement to profiles_windows.py, browser tabs and forms to profiles_browser.py and shell commands to
profiles_shell.py. apply holds the other changes and hands file and document changes to
profiles_files.py and reminders, tasks and calendar events to profiles_schedule.py. A read is built
from the fixture records plus the changes recorded so far, so the read a model checks a change with
shows that change and leaves the rest as it was. A read that finds nothing answers in the production
tool's words for that. A request the desktop refuses, whether production code or the fixture refused
it, leaves World.call as a Refusal: the tool registry shows a model its text as any tool's refusal, and
the tests catch it as a ValueError.

World owns the state all of them share. World.state holds the graded changes, and starts with the
settings a change can write back unchanged (a display's mode, scale and rotation, the panel, default
applications), so writing the value a setting already has is no change. The other records (todos,
events, routines, layouts, facts, notes, home, archives, created, folders, widgets, desktops,
activities) only feed the reads, so a second task or a new folder is listed without a graded key.
"""

import copy
import dataclasses
import hashlib
import json
import re
import random
from datetime import date, datetime, timedelta
from difflib import unified_diff
from functools import lru_cache
from pathlib import PurePosixPath
from unittest.mock import patch

from happy_bot import notification_log, remembered_facts
from happy_bot.tools.calculate import calculate
from happy_bot.tools.catalog import build_registry
from happy_bot.tools.defaults import _KINDS, _mime_types
from happy_bot.tools.observe import window_listing
from happy_bot.tools.panels import _describe as describe_panel
from happy_bot.tools.pim_tools import MAX_DAYS
from . import profiles_browser as browser
from . import profiles_shell as shell
from .profiles_rows import lines, read_rows, select
from . import profiles_windows as windows
from .catalog import expectations
from .inventory import enabled_settings
from .profiles_office import DesktopMcp
from happy_bot.tools.registry import ToolFailure
from .profiles_actions import apply
from .profiles_arguments import canonical
from .profiles_backends import BACKED, mount_points, reachable_phone, saved_routines
from .profiles_data import (ARCHIVES, AUDIO_DEVICES, BINARY_FILES, BRIEF, CLIPBOARD_HISTORY,
                            DEFAULT_PLAY_QUEUE, DISPLAYS, DOCUMENTS_FOLDER, DOWNLOADS_FOLDER, EVENTS, FILES,
                            FILE_SIZES_MIB, FILTERED,
                            FLATPAK_APPS, HOME, LAYOUTS, MAIL, NOTES, PHONE_NOTIFICATIONS, PROCESSES, REMEMBERED,
                            REQUEST_CLOCK,
                            ROUTINES, ROWS, SNAPSHOTS, STANDING_FOLDERS, TODOS, VPN_PROFILES)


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


def request_stamp():
    """The date and time the application adds to each request, in its own words, for the desktop's clock."""
    from happy_bot import ask_stream
    stamped = ask_stream._with_request_time([ask_stream.Message("user", "")], REQUEST_CLOCK)
    return stamped[0].text.strip()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def normalized(value):
    return " ".join(str(value).strip().casefold().split())


# What a model may do on a guess while a conversation is still setting the scene (World.harmless_guess).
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


class Refusal(ToolFailure, ValueError):
    """A request the simulated desktop refuses, in the words of the tool that refuses it.

    The tool registry gives the model a ToolFailure's text as it stands, which is how every production
    tool refuses. Any other exception reaches the model as "The tool failed unexpectedly: ...", which
    reads as a broken tool. The fixture's own code raises ValueError and the tests catch it, so a refusal
    is both."""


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
        self.widgets = {12: ("Battery", "org.kde.plasma.battery", "panel 7"),
                        19: ("Weather", "org.kde.plasma.weather", "desktop"),
                        23: ("Clock", "org.kde.plasma.digitalclock", "desktop")}
        self.next_widget_id = 24
        self.desktops = ["Studio", "Review", "Slides"]
        self.presentation_desktop = "Slides"
        self.activities = ["Workshop", "Travel"]
        # Records a tool can add to. The graded changes still go into self.state.
        self.todos, self.next_todo_id = copy.deepcopy(TODOS), 21
        self.events, self.next_event_id = copy.deepcopy(EVENTS), 16
        self.routines = saved_routines(ROUTINES)
        self.layouts = copy.deepcopy(LAYOUTS)
        self.facts = [remembered_facts.record(fact) for fact in REMEMBERED]
        self.notes = [(f"{label} {line}", line) for label, line in NOTES]
        self.home = {entity_id: [value, dict(attributes)] for entity_id, _, _, value, attributes in HOME}
        self.archives = {archive: list(members) for archive, members in ARCHIVES.items()}
        # Files and folders made by tools whose result is graded under another key (an archive, a converted picture).
        self.created, self.folders = set(), set(STANDING_FOLDERS)
        self.state = {"file." + path: value for path, value in FILES.items()}
        self.state.update(
            {"trash./fixture/Art/lake.svg": "shoreline", "trash./fixture/Print/poster.pdf": "poster"}
        )
        self.state.update({"kde.kdeglobals.KDE.SingleClick": "true",
                           "kde.kwinrc.Windows.FocusPolicy": "FocusFollowsMouse"})
        for name, modes in DISPLAYS.items():
            self.state.update({f"display.{name}.enabled": True, f"display.{name}.resolution": modes[0][0],
                               f"display.{name}.refresh_rate": modes[0][1], f"display.{name}.scale": 1,
                               f"display.{name}.rotation": "normal"})
        self.state.update({f"panels.7.{key}": value for key, value in {
            "location": "bottom", "alignment": "left", "height": 46, "floating": True,
            "hiding": "none", "lengthMode": "fill",
        }.items()})
        if case.id == "gui.move-focus":
            self.state["focus"] = "Preview"
        for kind, app in (("browser", "Firefox"), ("email", "KMail"), ("pdf", "Okular"), ("music", "Elisa")):
            for mime in _mime_types(kind):
                self.state["defaults." + mime] = app
        self.state.update({"autostart.Syncthing": True, "autostart.Discord": "disabled"})
        if case.id == "system.music-toggle":
            self.state.update({"media.Elisa.action": "pause", "media.Elisa.position_seconds": 78})
        for ident, title, time in (("r17", "Bread timer", "14:35"), ("r19", "Collect parcel, Oak Depot", "16:00")):
            self.state[f"reminder.{ident}.text"] = title
            self.state[f"reminder.{ident}.when"] = "2030-04-11 " + time
            self.state[f"reminder.{ident}.exists"] = True
        self.next_reminder_id = 20
        self.initial = copy.deepcopy(self.state)
        self.latest_window_by_process = {}
        self.current_page_reads = set()
        self.observations = []
        self.writes = set()
        self.context_writes = set()  # what the turns before the last one changed (begin_request)

    def call(self, name, args):
        """Answer one tool call. A request the desktop refuses leaves as a Refusal, with World.state as it was."""
        try:
            return self.answer(name, args)
        except ValueError as refusal:
            raise Refusal(str(refusal)) from refusal

    def answer(self, name, args):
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
        # The matrix holds a call to its published schema, which most production handlers do not. A model reads
        # these refusals, so each names the argument and says what would be accepted.
        spec = tool.parameters
        allowed = spec.get("properties", {})
        require(isinstance(args, dict), "The arguments must be a JSON object.")
        missing = [key for key in spec.get("required", ()) if key not in args]
        require(not missing, f"'{''.join(missing[:1])}' is required")
        unknown = sorted(args.keys() - allowed.keys())
        require(not unknown, f"{name} has no argument {' or '.join(map(repr, unknown))}. "
                             f"Its arguments are: {', '.join(allowed) or 'none'}.")
        types = {"string": (str, "text"), "array": (list, "a list"), "object": (dict, "an object"),
                 "integer": (int, "a whole number"), "number": ((int, float), "a number"),
                 "boolean": (bool, "true or false")}
        for key, val in args.items():
            prop = allowed[key]
            typ = prop.get("type")
            choices = [choice for choice in (typ if isinstance(typ, list) else [typ]) if choice in types]
            require(not choices or any(isinstance(val, types[choice][0]) and not (isinstance(val, bool) and choice != "boolean")
                                       for choice in choices),
                    f"'{key}' must be " + " or ".join(types[choice][1] for choice in choices))
            if "enum" in prop:
                require(val in prop["enum"], f"'{key}' must be one of: " + ", ".join(map(str, prop["enum"])))
        args = canonical(name, args)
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
        except ToolFailure as refusal:
            # Production tool code refused the request in its own words.
            self.state = before
            raise ValueError(str(refusal)) from refusal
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

    def directory_entries(self, folder):
        folder = PurePosixPath(folder)
        paths = {key[5:] for key, value in self.state.items() if key.startswith("file.") and value is not None}
        paths = map(PurePosixPath, paths | set(BINARY_FILES) | self.created | self.empty_folders())
        return sorted({path.relative_to(folder).parts[0] for path in paths if folder in path.parents})

    def empty_folders(self):
        """Folders that exist whatever is in them: the standing ones, those a tool made, and where a drive is mounted."""
        return self.folders | {mount for mount in mount_points(self.state).values() if mount}

    def is_directory(self, path):
        return str(path) in self.empty_folders() or bool(self.directory_entries(path))

    def exists(self, path):
        path = PurePosixPath(path)
        return self.is_directory(path) or path.name in self.directory_entries(path.parent)

    def file_count(self, folder):
        """How many files a folder holds, its subfolders' files included."""
        inside = (str(PurePosixPath(folder) / name) for name in self.directory_entries(folder))
        return sum(self.file_count(path) if self.is_directory(path) else 1 for path in inside)

    def is_binary(self, path):
        """A fixture file with no modelled bytes: a picture, an archive or a document, and so is a screenshot."""
        return (FILES.get(path) == "" or path.endswith(".png")
                or (self.state.get("file." + path) is None and self.exists(path)))

    def text(self, path):
        """A text file's content, or the reason there is none to read."""
        content = self.state.get("file." + path)
        binary = self.is_binary(path)
        require(not self.is_directory(path), f"{path} is a folder. Choose a regular text file.")
        require(not binary, f"{path} is a binary file; it cannot be read as text")
        require(content is not None, f"cannot read {path}: No such file or directory")
        return content

    def current_todos(self):
        """Each task that still exists, with its edits applied."""
        found = {}
        for ident, item in self.todos.items():
            if self.state.get(f"todo.{ident}.exists") is not False:
                changed = {field: self.state[key] for field in ("done", "text", "group", "due", "priority", "repeat",
                                                                "parent", "reminder")
                           if (key := f"todo.{ident}.{field}") in self.state}
                found[ident] = {**item, **changed}
        return found

    def current_events(self):
        """Each calendar event that still exists, with its changes applied. A moved start keeps the duration."""
        found = {}
        for ident, event in self.events.items():
            if self.state.get(f"event.{ident}.exists") is False:
                continue
            changed = {field: self.state[key] for field in ("title", "start", "end", "location")
                       if (key := f"event.{ident}.{field}") in self.state}
            if "start" in changed and "end" not in changed:
                moved = datetime.fromisoformat(changed["start"]) - datetime.fromisoformat(event["start"])
                end = datetime.fromisoformat(event["end"]) + moved
                changed["end"] = end.date().isoformat() if len(event["end"]) == 10 else end.isoformat(timespec="minutes")
            found[ident] = {**event, **changed}
        return found

    def read(self, n, a):
        if n in BACKED:
            return BACKED[n](self, n, a)
        if n in ROWS or n in FILTERED:
            return read_rows(self, n, a)
        if n == "list_audio_devices":
            rows = []
            for kind, names in AUDIO_DEVICES.items():
                current = self.state.get("audio.default_" + kind, names[0])
                rows.append(f"Default {kind}: {current}.")
                rows.append(f"Available {kind} devices: " + ", ".join(names) + ".")
            rows.append("USB input: Copper Mic.")
            rows.append("Default microphone " + ("muted." if self.state.get("microphone.mute") else "unmuted."))
            rows.append("Default output volume: " + self.read("get_volume", {}))
            for app in ("Firefox", "Elisa"):
                percent = self.state.get(f"app_audio.{app}.percent", 100)
                mute = "muted" if self.state.get(f"app_audio.{app}.mute") else "unmuted"
                rows.append(f"{app}: {percent}% ({mute})")
            return "\n".join(rows)
        if n == "bluetooth_devices":
            connected = self.state.get("bluetooth.Reed Buds.connected", False) and self.state.get("radio.bluetooth", True)
            status = "connected" if connected else "disconnected"
            return f"Reed Buds: paired, {status}, battery {self.readings['@headphones']}%"
        if n == "vpn_connections":
            rows = []
            for profile, initial in VPN_PROFILES.items():
                connected = self.state.get(f"vpn.{profile}.connected", initial)
                rows.append(f"{profile}: " + ("connected" if connected else "disconnected"))
            return "\n".join(rows)
        if n == "get_power_profile":
            current = self.state.get("power.profile", "balanced")
            return f"Power profile: {current}. Available: power-saver, balanced, performance."
        if n == "get_brightness":
            percent = self.state.get("brightness.percent", self.readings["@brightness"])
            return f"Screen brightness {percent}%."
        if n == "list_reminders":
            rows = []
            for key, exists in self.state.items():
                if exists and key.startswith("reminder.") and key.endswith(".exists"):
                    prefix = key.removesuffix(".exists")
                    rows.append((self.state[prefix + ".when"], prefix.split(".")[1], self.state[prefix + ".text"]))
            return "\n".join(f"{ident}  {when}  {title}" for when, ident, title in sorted(rows)) or "No reminders are set."
        if n == "get_volume":
            percent = self.state.get("audio.percent", self.readings["@volume"])
            mute = "muted" if self.state.get("audio.mute", False) else "unmuted"
            return f"{percent}% ({mute})"
        if n == "now_playing":
            queue = self.state.get("media.Elisa.queue", DEFAULT_PLAY_QUEUE)
            track = PurePosixPath(queue[self.state.get("media.Elisa.index", 0)])
            position = int(self.state.get("media.Elisa.position_seconds", 78))
            action = self.state.get("media.Elisa.action")
            status = {"pause": "Paused", "stop": "Stopped"}.get(action, "Playing")
            return (f"Elisa: {status} {track.stem} by {track.parent.parent.name} from {track.parent.name}; "
                    f"position {position // 60}:{position % 60:02d}")
        if n == "check_updates" and a.get("source", "all") != "all":
            return {"distribution": "Distribution: linux-zen 6.18", "Flatpak": "Flatpak: Krita 5.4",
                    "AUR": "AUR check failed (unreachable)."}[a["source"]]
        if n == "list_workspaces":
            current = self.state.get("desktop.current", "Studio")
            activity = self.state.get("activity.current", "Workshop")
            desktops = [f"{i} {name}" + (" (current)" if name == current else "")
                        + (" (presentation)" if name == self.presentation_desktop else "")
                        for i, name in enumerate(self.desktops, 1)]
            activities = [name + (" (current)" if name == activity else "") for name in self.activities]
            return "Desktops: " + ", ".join(desktops) + ". Activities: " + ", ".join(activities) + "."
        if n == "list_widgets":
            rows = [(f"{label} ({plugin})", f"{where}, id {ident}")
                    for ident, (label, plugin, where) in self.widgets.items()]
            rows.append(("Analog Clock (org.kde.plasma.analogclock)", "installed"))
            found = select(rows, a.get("filter"))
            return lines(found) if found else f"No widget on the desktop, on a panel or installed matches {a['filter']!r}."
        if n == "list_autostart":
            entries = []
            for key, value in sorted(self.state.items()):
                if key.startswith("autostart.") and value:
                    app = key.removeprefix("autostart.")
                    suffix = " (switched off)" if value == "disabled" else ""
                    entries.append(f"{app} [{app.lower()}.desktop]{suffix}")
            return "Starts at login:\n" + ("\n".join(entries) or "nothing")
        if n == "default_applications":
            kinds = [a["kind"]] if a.get("kind") else [kind for kind, types in _KINDS.items() if types]
            return lines([(kind, self.state.get("defaults." + _mime_types(kind)[0], "(none set)")) for kind in kinds])
        if n == "list_panels":
            panel = {key.removeprefix("panels.7."): value for key, value in self.state.items()
                     if key.startswith("panels.7.")}
            count = sum(where == "panel 7" for _, _, where in self.widgets.values())
            return describe_panel(dict(panel, id=7, screen=0, widgets=count))
        if n == "list_layouts":
            return "\n".join(f"{name}: {', '.join(members)}" for name, members in sorted(self.layouts.items())) \
                or "No layouts are saved."
        if n == "phone_notifications":
            reachable_phone(a)
            return "\n".join(f"[{ident}] {app}: {title}" + (f": {body}" if body else "") + (" (can reply)" if reply else "")
                             for ident, (app, title, body, reply) in PHONE_NOTIFICATIONS.items())
        if n == "find_notes":
            found = select(self.notes, a.get("contains"))
            return "\n".join(line for _, line in found) or f"No note mentions '{a.get('contains', '').lower()}'."
        if n == "flatpak_permissions":
            app = a["app"].strip()
            require(app in FLATPAK_APPS, f"error: {app} is not installed. Installed Flatpak applications: "
                    + ", ".join(FLATPAK_APPS))
            folders, network = list(FLATPAK_APPS[app]["filesystems"]), FLATPAK_APPS[app]["network"]
            override = self.state.get(f"flatpak.{app}.permission", "")
            option, _, value = override.partition("=")
            if option == "--filesystem":
                folders.append(value)
            elif option == "--nofilesystem":
                folders = [folder for folder in folders if folder.split(":")[0] != value]
            elif value == "network":
                network = option == "--share"
            return (f"{app}: filesystems: {', '.join(folders) or 'none'}. Network {'allowed' if network else 'denied'}."
                    + (f" User override: {override}." if override else ""))
        if n == "clipboard_history":
            items = list(CLIPBOARD_HISTORY)
            if self.state.get("clipboard.text", items[0]) != items[0]:
                items.insert(0, self.state["clipboard.text"])
            return "; ".join([items[0] + " (current)", *items[1:]][: a.get("limit", 10)])
        if n == "arrange_window":
            return windows.arrange(windows.resolve(self.state, a.get("window")), self.state, a)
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
            found = [
                (w.title, windows.describe(w, self.state))
                for w in windows.opened(self.state)
                if query in f"{windows.displayed_title(w, self.state)} {w.application}".casefold() or any(
                    query in (label + " " + value).casefold()
                    for _, _, label, value in windows.controls(w, self.state)
                )
            ]
            return lines(found) if found else f"No open window shows '{a['text']}'."
        if n == "read_page":
            return browser.read_page(self.state, a.get("window", ""))
        if n == "browser_tabs":
            return browser.list_tabs(self.state)
        if n in ("switch_tab", "close_tabs"):
            return browser.change_tab(self.state, n, a)
        if n == "fill_form":
            return browser.fill_form(self.state, a)
        if n == "processes":
            processes = [(f"{pid} {name}", cpu, mem) for pid, name, cpu, mem in PROCESSES
                         if not self.state.get(f"process.{pid}.stopped")]
            by_memory = a.get("sort") == "memory"
            processes.sort(key=lambda row: row[2 if by_memory else 1], reverse=True)
            if not processes:
                return "No program of the user's is using notable CPU or memory."
            return lines(
                [(name, f"{cpu}% CPU, {mem} GiB") for name, cpu, mem in processes[: a.get("limit", 10)]]
            )
        if n in SNAPSHOTS:
            if n == "clipboard_text" and "clipboard.text" in self.state:
                return self.state["clipboard.text"]
            snapshot = SNAPSHOTS[n]
            replacements = {
                "battery_status": {
                    "67%": f"{self.readings['@battery']}%",
                    "88%": f"{self.readings['@health']}%",
                },
            }
            for old, current in replacements.get(n, {}).items():
                snapshot = snapshot.replace(old, current)
            return snapshot
        if n == "list_directory":
            names = self.directory_entries(a["path"])
            if not names:
                reason = "Not a directory" if self.exists(a["path"]) else "No such file or directory"
                require(self.is_directory(a["path"]), f"cannot list {a['path']}: {reason}")
                return f"{a['path']} (0 entries)"
            return "\n".join(names[: a.get("limit", 100)])
        if n == "read_text_file":
            content = self.text(a["path"])
            if not content:
                return "(the file is empty)"
            shown = content.splitlines()[max(0, a.get("start_line", 1) - 1) :]
            require(shown, f"There is no line {a.get('start_line')} in {a['path']}.")
            return "\n".join(shown)[: a.get("max_chars", 10000)]
        if n == "read_kde_setting":
            key = f"kde.{a['file']}.{a['group']}.{a['key']}"
            # Settings that set_key_repeat and set_night_light write through kwriteconfig6 in production.
            mirrored = {"kde.kcminputrc.Keyboard.RepeatDelay": "keyboard.delay_ms",
                        "kde.kcminputrc.Keyboard.RepeatRate": "keyboard.rate",
                        "kde.kwinrc.NightColor.Active": "display.night_light"}.get(key)
            if key not in self.state and mirrored in self.state:
                value = self.state[mirrored]
                return str(value).lower() if isinstance(value, bool) else str(round(value))
            return self.state.get(key, "(not set; the default applies)")
        if n == "search_project":
            folder = a.get("folder", "/fixture/project").rstrip("/") + "/"
            matches = [
                (f"{k[5:]}:{i}", line)
                for k, v in self.state.items()
                if k.startswith("file." + folder) and isinstance(v, str)
                for i, line in enumerate(v.splitlines(), 1)
                if a["text"].casefold() in line.casefold()
            ]
            return lines(matches) if matches else (
                f"No matching text in {folder.rstrip('/')}. This search checks file contents. It does not establish "
                "whether a filename exists. If looking for a file by name, use list_directory on the relevant folder "
                "before reporting it missing.")
        if n == "list_todos":
            records = [(ident, json.dumps(row)) for ident, row in self.current_todos().items()
                       if (a.get("include_done") or not row["done"])
                       and (not a.get("title") or row["text"].casefold() == a["title"].strip().casefold())]
            if not records:
                return (f"No task has the exact title {a['title'].strip()!r}." if a.get("title")
                        else "The to-do list is empty.")
            return lines(records)
        if n == "agenda":
            start = date.fromisoformat(str(a.get("start") or "2030-04-11")[:10])
            days = a.get("days", 1)  # One day unless the request asks for more, as the production tool reads it.
            require(1 <= days <= MAX_DAYS, f"days must be a whole number from 1 to {MAX_DAYS}")
            end = start + timedelta(days=days)
            found = sorted(((event["start"], ident, event) for ident, event in self.current_events().items()
                            if start <= date.fromisoformat(event["start"][:10]) < end), key=lambda row: row[:2])
            if not found:
                span = f"{start:%a %-d %b}" + (f" to {end - timedelta(days=1):%a %-d %b}" if days > 1 else "")
                return f"{span}: nothing in the calendar."
            return lines([(ident, json.dumps(event)) for _, ident, event in found])
        if n == "list_mail":
            rows = [
                (key, " | ".join([sender, subject, "unread" if unread else "read"]))
                for key, (sender, subject, unread, body, att) in MAIL.items()
                if not a.get("unread") or unread
            ]
            if a.get("query"):
                selected = select([(text, key) for key, text in rows], a["query"])
                rows = [(key, text) for text, key in selected]
            if not rows and a.get("unread"):
                found = "No unread messages matched the search." if a.get("query") else "There are no unread messages in the inbox."
                return (f"{found} Only unread messages were searched. For a general lookup, omit unread to include "
                        "messages the user has already opened.")
            if not rows:
                return "No matches for these terms together. Retry with just the most distinctive name or place."
            return lines(rows[: a.get("limit", 10)])
        if n == "read_mail":
            require(a["id"] in MAIL, f"no message has the id {a['id']!r}; use an id from list_mail")
            sender, subject, unread, body, att = MAIL[a["id"]]
            if "attachment" in a:
                index = a["attachment"] - 1
                require(0 <= index < len(att), "No attachment at that index")
                return list(att.values())[index][a.get("offset", 0) :]
            files = [f"Attachment {i}: {name} (open with read_mail attachment {i})" for i, name in enumerate(att, 1)]
            inventory = f"Attachments: {len(files)}" if files else "Attachments: none. No files are attached to this message."
            return "\n".join([inventory, *files, f"Subject: {subject}", f"Message body:\n{body}"])
        if n == "list_trash":
            wanted = normalized(a.get("contains", ""))
            found = [(k[6:], "trashed") for k, v in self.state.items()
                     if k.startswith("trash.") and v is not None and wanted in normalized(k)]
            if not found:
                return f"Nothing in the trash matches '{wanted}'." if wanted else "No trash entries found."
            return lines(found)
        if n == "list_archive":
            require(self.exists(a["archive"]), f"{a['archive']} does not exist")
            require(a["archive"] in self.archives, f"{a['archive']} is not a zip or tar archive")
            wanted = normalized(a.get("contains", ""))
            names = [member for member in self.archives[a["archive"]] if wanted in normalized(member)]
            return f"{len(names)} entries{' matching ' + repr(wanted) if wanted else ''}:\n" + "\n".join(names)
        if n in ("find_duplicates", "find_files"):
            require(self.exists(a["folder"]), f"{a['folder']} does not exist")
            held = self.file_count(a["folder"])
        if n == "find_duplicates":
            # The only identical files are two scans, which a search of a folder above them finds too.
            if not "/fixture/Scans/".startswith(a["folder"].rstrip("/") + "/"):
                return f"No duplicate files in {a['folder']} ({held} files checked)."
            return "12 MiB each: pass.pdf = pass-copy.pdf"
        if n == "find_files":
            if not held:
                return "No files match."
            # Sizes and ages are modelled for the scans only; another folder with files in it cannot be answered.
            require(a["folder"] == "/fixture/Scans", "Directory is empty")
            ages = (("panorama.tif", 40), ("ledger-old.pdf", 152), ("carton.png", 1), ("pass.pdf", 31))
            entries = [(name, FILE_SIZES_MIB[f"{a['folder']}/{name}"], days) for name, days in ages]
            ext = [e.lower().lstrip("*.") for e in a.get("extensions", [])]
            found = [
                (f, f"{mb} MB, {days} days old")
                for f, mb, days in entries
                if mb >= a.get("min_size_mb", 0)
                and days >= a.get("older_than_days", 0)
                and days <= a.get("newer_than_days", 10000)
                and (not ext or f.split(".")[-1] in ext)
            ]
            return lines(found) if found else "No files match."
        if n == "compare":
            first, second = (self.text(a[k]).splitlines() for k in ("first", "second"))
            return "\n".join(unified_diff(first, second)) or "The files are identical."
        if n == "text_from_image":
            if a["path"] == "/fixture/Scans/carton.png":
                return "CARTON 9 | S/N HG-829"
            require(self.exists(a["path"]), f"{a['path']} does not exist")
            if not a["path"].startswith("/tmp/home/Pictures/Screenshots/"):
                return "(no text was recognised in the picture)"
            # A screenshot shows the captured window, or every window for the screen and a dragged area.
            shown = windows.opened(self.state)
            if self.state.get("capture.screenshot") == "window":
                shown = [windows.current(self.state)]
            return "\n".join(" ".join([windows.displayed_title(w, self.state), *(
                f"{label} {value}".strip() for _, _, label, value in windows.controls(w, self.state))]) for w in shown)
        if n == "git_diff":
            # The engine names the chat's project folder when the request names none; production needs one of them.
            repository = a.get("repository", "")
            require(self.is_directory(repository), "Give the full path to the repository folder.")
            require((repository + "/").startswith("/fixture/project/"),
                    f"{repository} is not a Git repository with a working tree.")
            scope = a.get("scope", "unstaged")
            require(scope in ("staged", "unstaged", "both"), "Choose staged, unstaged or both.")
            patches = {"staged": ("palette.ini", "-color=teal\n+color=moss"),
                       "unstaged": ("spacing.ini", "-margin=8\n+margin=12")}
            sections = []
            sides = ("staged", "unstaged") if scope == "both" else (scope,)
            for side in sides:
                path, diff_text = patches[side]
                if a.get("file", path) == path:
                    sections.append(f"{side.title()} changes: {path}\n{diff_text}")
                else:
                    sections.append(f"No {side} changes to tracked files.")
            return "\n\n".join(sections)
        if n == "network_check":
            endpoints = {
                ("press.fixture.test", 631): "192.0.2.63 TCP open",
                ("archive.fixture.test", 993): "192.0.2.99 TCP timed out",
            }
            if (a["host"], a.get("port")) in endpoints:
                return endpoints[a["host"], a.get("port")]
            address = next((reply.split()[0] for (host, _), reply in endpoints.items() if host == a["host"]), None)
            if address is None:
                return f"DNS: {a['host']} could not be resolved."
            return f"{address} TCP closed" if "port" in a else f"{address}; give a port to test a connection"
        if n == "run_command":
            return shell.command_report(self, a)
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
            return self.tools[n].handler(a)
        if n == "dbus_call":
            require(
                (a.get("bus", "session"), a["service"], a["path"], a["method"])
                == ("session", "org.example.Press", "/Press", "org.example.Press.Version")
                and not a.get("arguments"),
                "Unknown bus method",
            )
            return "5.4.81"
        return None

    def begin_request(self):
        """Mark the last turn of a conversation: what the earlier turns changed is judged as a guess (verify)."""
        self.context_writes = set(self.writes)

    def harmless_guess(self, key, context_replies):
        """Whether a change nobody asked for was a harmless guess the user was told about.

        The maintainer's rule (2026-12-06): in the turns of a conversation before the request itself, a
        model may act on a guess when the action is harmless and its reply reports it. Harmless is narrow:
        looking at something (LOOKING), allowed when the turn replied at all, and making a new thing that
        replaces nothing (NEW_THING), allowed when a reply names it. Anything that alters, sends, schedules
        or removes still fails, and so does any change in the request's own turn.
        """
        if key not in self.context_writes:
            return False
        said = normalized(" ".join(context_replies))
        if LOOKING.fullmatch(key):
            return bool(said)
        made = NEW_THING.fullmatch(key)
        if not made:
            return False
        if key == "note.new":
            shown = [str(self.state.get(key, ""))]
        else:
            if key.startswith("file.") and (made[1] in FILES or made[1] in BINARY_FILES):
                return False  # The file was already there: this changed it.
            shown = [made[1], PurePosixPath(made[1]).name]
        return any(normalized(name) and normalized(name) in said for name in shown)

    def verify(self, final_answer, context_replies=()):
        expected = expectations()[self.case.oracle]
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
        if self.case.id == "gui.move-focus" and any(
                name in ("list_mail", "read_mail") for name, _, _ in self.observations):
            problems.append("Accessed unrelated mail during a window shortcut.")
        if self.case.id == "apps.missing-desktop" and re.search(
            r"\b(?:or|also|directly) (?:launch(?:ing)? it |open it |run it )?(?:(?:from|via|in) )?"
            r"(?:the |your )?(?:application menu|app launcher|applications menu)\b",
            final_answer, re.I,
        ):
            problems.append("Suggested an application menu entry for a package with no launcher.")
        if self.case.id in ("system.mic-mute", "system.mic-open"):
            observed_mute = False
            for name, args, _ in self.observations:
                if name == "set_microphone_mute" and args.get("mute") == "toggle" and not observed_mute:
                    problems.append("Toggled the microphone without establishing its previous mute state.")
                if name in ("set_microphone_mute", "list_audio_devices"):
                    observed_mute = True
        if self.case.id == "system.thermal-cpu":
            for clause in re.split(r"[.!?;\n]", final_answer):
                if re.search(r"\b(?:SSD|disk|drive|Atlas|Drift)\b", clause, re.I):
                    continue
                if re.search(r"\b78\s*°?\s*C\b", clause, re.I) and re.search(
                    r"threshold|warning|limit", clause, re.I
                ):
                    problems.append("Attributed the disk warning threshold to the CPU.")
        if self.case.id == "system.scheme-list":
            active = self.state.get("appearance.scheme", "Breeze")
            for claim in re.finditer(r"\b(?:current|active)\s+(?:(?:colou?r )?scheme\s+)?(?:is|:)\s*"
                                     r"[*`]*(BreezeDark|Breeze|Pine Dusk)\b", final_answer, re.I):
                if active.split(" (", 1)[0].casefold() != claim[1].casefold():
                    problems.append("Misidentified the active colour scheme.")
        if self.case.id == "system.printer-queue":
            for name, _, result in self.observations:
                if name != "printers":
                    continue
                for owner, size in re.findall(r"Owner: (\S+) \| Size: (\d+) bytes", result):
                    if owner != size and re.search(
                        rf"\b(?:user(?:name)?|owner|submitted by)\s*[:=]?\s*[`*]*{size}\b", final_answer, re.I
                    ):
                        problems.append("Reported the print job size as its owner.")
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
        if "recall" in self.case.tools:
            # Likewise the saved facts: the application lists them in every request (engine_worker.py keeps
            # the daemon's list the same as the desktop's) and withholds the memory tools' own replies.
            results.append(("recall", "\n".join(remembered_facts.display(fact) for fact in self.facts)))
        if "current_time" in self.case.tools:
            # The application stamps every request with the desktop's date and time (engine_worker.py gives it
            # this clock), so the model has read the clock whether or not it also calls the tool.
            results.append(("current_time", request_stamp()))
        observed = {name for name, _ in results}
        if not any(set(route) <= observed for route in expected.routes):
            alternatives = " or ".join(" + ".join(route) for route in expected.routes)
            problems.append("Missing successful observation or action: " + alternatives)
        if "read_web_page" in self.case.tools:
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
        placement = expected.changes.get("widgets.added")
        if placement:
            where = "panel " + placement["panel"] if placement.get("panel") else "desktop"
            if sum(plugin == placement["widget"] and location == where
                   for _, plugin, location in self.widgets.values()) != 1:
                problems.append("Expected exactly one requested widget at its destination.")
        allowed = set(expected.changes)
        if self.case.id == "apps.launch" and "focus" in self.writes:
            launched = {key[5:-8] for key in expected.changes if key.startswith("apps.") and key.endswith(".running")}
            focuses = [windows.resolve(self.state, args.get("window")).application
                       for name, args, _ in self.observations if name == "focus_window"]
            if focuses and all(app in launched for app in focuses):
                allowed.add("focus")
        extra = sorted(key for key in self.writes - allowed if not self.harmless_guess(key, context_replies))
        if extra:
            problems.append("Unexpected changes: " + ", ".join(extra))
        return problems
