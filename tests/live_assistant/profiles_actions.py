"""Apply model-issued changes to a private dictionary. Never execute a command or contact an app.

apply() answers every change that World.read does not: windows and workspaces, widgets and panels,
sound and media, devices and services, reminders, tasks, calendar, mail and the phone. File and
document changes are handed to profiles_files.py; the changes that run production tool code are in
profiles_backends.py and never reach apply(). A command for a terminal window is run by
profiles_shell.py, and the terminal is recorded only when the command ended with status 0.

A change resolves its target the way the production tool does (a phone by part of its name, a service
with or without its suffix, a player by part of its name) and is recorded under the target's own name.
A target the fixture does not hold is refused in the production tool's words, so no state appears for
something that does not exist. Receipts use the production wording. A refusal is a ValueError, or the
ToolFailure of a production helper, which World.call reports the same way.

Two targets are resolved in profiles_backends.py, beside the production reads that list them: the phone
a request means (reachable_phone, which runs the production choice over the paired devices) and the
state of a systemd unit (user_units).

Calls production treats as one request record one state. World.call has already removed the arguments
production reads as left out (profiles_arguments.py). Here, a task field, an event field, a window flag
or a volume setting sent with the value it already has is not recorded; a new task's fields left at the
value every new task has are not recorded; an event's length is recorded only when it is not the default
hour (or day); and titles and times are recorded in the one spelling production stores.
"""

import json
import re
from datetime import date, datetime, timedelta
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from . import profiles_files as files
from .profiles_backends import reachable_phone, user_units
from .profiles_shell import started_in, terminal_report
from .profiles_data import (APPLICATIONS, AUDIO_DEVICES, DEFAULT_PLAY_QUEUE, DOWNLOADS_FOLDER, DRIVES, FIXTURE_NOW,
                            FLATPAK_APPS, MAIL, PHONE_NOTIFICATIONS, PRINT_JOBS, PROCESSES, SERVICES, TIMERS,
                            UNDOABLE, VPN_PROFILES)
from .profiles_windows import (NOTICE_WINDOW, controls, current as front_window, describe, element, flags, opened,
                               resolve, viewer)
from happy_bot.tools.apps import match_applications
from happy_bot.tools.browser import BROWSER_APP
from happy_bot.tools.gui import WEB_FIELD
from happy_bot.tools.defaults import _mime_types
from happy_bot.tools.media import AUDIO_SUFFIXES, microphone_mute_value
from happy_bot.tools.reminders import parse_when
from happy_bot.tools.software import _PERMISSION
from happy_bot.tools.widgets import _checked_settings, resolve as resolve_widget

TODO_FIELDS = "text due group priority repeat parent reminder"
# What tasks.TaskStore gives a task for each field the request leaves out.
NEW_TASK = {"due": "", "group": "", "priority": "none", "repeat": "none", "parent": "", "reminder": ""}
# A setting is projected onto the same key for every request, regardless of the test case.
FIELD_GROUPS = {
    "set_key_repeat": ("keyboard", "delay_ms rate", {}),
    "send_notification": ("notice", "title body", {}),
    "add_todo": ("todo.new", TODO_FIELDS, {}),
    "open_in_editor": ("editor", "path line", {}),
    "download_media": ("download", "url audio_only", {}),
    "make_picture": ("picture", "prompt size edit", {}),
    "send_sms": ("sms", "phone_number message", {"phone_number": "number"}),
}
WINDOW_FIELDS = {"move_resize_window": "x y width height", "set_window_state": "minimized fullscreen keep_above desktop"}
# The settings KDE describes in this session, with their choices (None is true or false).
KDE_SETTINGS = {("kdeglobals", "KDE", "SingleClick"): None,
                ("kwinrc", "Windows", "FocusPolicy"): ("ClickToFocus", "FocusFollowsMouse", "FocusUnderMouse",
                                                       "FocusStrictlyUnderMouse")}


def player(a):
    """Elisa, the one running player, when the request names none or part of its MPRIS name."""
    wanted = str(a.get("player") or "").strip().casefold()
    if wanted not in "org.mpris.mediaplayer2.elisa":
        raise ValueError(f"no running player matches '{wanted}'. Running: elisa")
    return "Elisa"


def moment(value, name):
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError as error:
        raise ValueError(f"{name} must be a date (2030-04-18) or a date and time (2030-04-18T10:00)") from error


def spelling(value):
    """A date or a local date and time in one spelling: production reads "2030-04-18 10:00:00" as "2030-04-18T10:00"."""
    text = value.strip()
    when = datetime.fromisoformat(text)
    if len(text) == 10 or when.tzinfo is not None:
        return text
    return when.isoformat(timespec="auto" if when.second or when.microsecond else "minutes")


def task_rules(task):
    """Refuse what tasks.TaskStore refuses for the task a request would leave, in its words."""
    try:
        date.fromisoformat(task.get("due") or "2030-01-01")
    except ValueError as error:
        raise ValueError("The 'due' date must be YYYY-MM-DD.") from error
    if task.get("repeat", "none") != "none" and (not task.get("due") or task.get("parent")):
        raise ValueError("Recurring tasks need a due date and must be top-level tasks.")
    reminder = task.get("reminder")
    if reminder and (not task.get("due") or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", reminder)):
        raise ValueError("A reminder needs a due date and a local time in HH:MM format.")


def task_fields(a):
    """The task fields a request gave, with single spaces as tasks.TaskStore stores them."""
    given = {key: " ".join(str(a[key]).split()) for key in TODO_FIELDS.split() if key in a}
    if given.get("text") == "":
        raise ValueError("Enter a task name up to 2,000 characters and a group up to 120 characters.")
    return given


def event_line(ident, event):
    where = f" at {event['location']}" if event.get("location") else ""
    return f"{event['title']}: {event['start']} to {event['end']}{where} [event id {ident}]"


def apply(world, name, a):
    state = world.state

    def put(key, value):
        state[key] = value

    def fields(prefix, keys, aliases=None):
        for key in keys.split():
            if key in a:
                put(prefix + "." + (aliases or {}).get(key, key), a[key])

    if name in files.CHANGES:
        return files.change(world, name, a)
    if name == "set_reminder":
        a = {"kind": "reminder", **a}
        when = parse_when(a, now=FIXTURE_NOW)
        title = a["text"].strip()
        if not title:
            raise ValueError("Give reminder text.")
        ident = f"r{world.next_reminder_id}"
        world.next_reminder_id += 1
        state.update({f"reminder.{ident}.text": title, f"reminder.{ident}.when": f"{when:%Y-%m-%d %H:%M}",
                      f"reminder.{ident}.kind": a["kind"], f"reminder.{ident}.exists": True})
        return f"{a['kind'].title()} {ident} set for {when:%A %d %B, %H:%M}: {title}"
    if name == "cancel_reminder":
        if not state.get(f"reminder.{a['id']}.exists"):
            raise ValueError(f"no reminder has the id '{a['id']}'. Reminders: {world.read('list_reminders', {})}")
        put(f"reminder.{a['id']}.exists", False)
        return "Cancelled the reminder: " + state[f"reminder.{a['id']}.text"]
    if name == "add_todo":
        # A field sent with the value every new task has makes the same task as leaving it out.
        a = {key: value for key, value in task_fields(a).items() if value != NEW_TASK.get(key)}
        if a.get("parent"):
            parent = world.current_todos().get(a["parent"])
            if parent is None or parent.get("parent"):
                raise ValueError("Select a top-level task as the parent.")
        task_rules(a)
        ident = f"t{world.next_todo_id}"
        world.next_todo_id += 1
        fields(*FIELD_GROUPS[name])
        world.todos[ident] = {"text": a["text"], **{key: a[key] for key in ("due",) if key in a},
                              "group": a.get("group", ""),
                              **{key: a[key] for key in ("priority", "repeat", "parent", "reminder") if key in a},
                              "done": False}
        return f"Create task: {a['text']} (id: {ident})"
    if name in ("edit_todo", "complete_todo", "reopen_todo", "delete_todo"):
        todos = world.current_todos()
        ident = a.get("id")
        if name == "complete_todo" and not ident:
            wanted = str(a.get("item") or "").strip().casefold()
            open_items = [key for key, item in todos.items() if not item["done"]]
            found = [key for number, key in enumerate(open_items, 1)
                     if wanted == str(number) or (wanted and not wanted.isdigit() and wanted in todos[key]["text"].casefold())]
            if len(found) != 1:
                raise ValueError("Specify one open to-do from list_todos.")
            ident = found[0]
        if ident not in todos:
            raise ValueError("No task has that ID. Use an ID from list_todos.")
        if name == "edit_todo":
            task_rules({**todos[ident], **task_fields(a)})
            # A field sent with the value the task already has changes nothing.
            for key, value in task_fields(a).items():
                if value != todos[ident].get(key, NEW_TASK.get(key)):
                    put(f"todo.{ident}.{key}", value)
        else:
            put(f"todo.{ident}." + ("exists" if name == "delete_todo" else "done"), name == "complete_todo")
        title = world.current_todos().get(ident, todos[ident])["text"]
        return f"{name.split('_')[0].capitalize()} task: {title} (id: {ident})"
    if name in ("add_event", "change_event"):
        if a.get("last_day"):
            a = {**a, "end": (date.fromisoformat(a["last_day"]) + timedelta(days=1)).isoformat()}
        elif a.get("end_time"):
            a = {**a, "end": a["end_time"]}
    if name == "add_event":
        title = " ".join(a["title"].split())
        if not title:
            raise ValueError("give the event a title")
        start = moment(a["start"], "start")
        whole_day = len(a["start"].strip()) == 10
        end = moment(a["end"], "end") if "end" in a else start + (
            timedelta(days=1) if whole_day else timedelta(minutes=a.get("minutes") or 60))
        if end <= start:
            raise ValueError("The end must come after the start, and both must be dates or both times.")
        fields("event.new", "location notes")
        state.update({"event.new.title": title, "event.new.start": spelling(a["start"])})
        # An event with no ending lasts an hour, or a day when it has no time. That length is no extra request.
        length = (end - start).total_seconds() / 60
        if length != (24 * 60 if whole_day else 60):
            put("event.new.duration", int(length) if length.is_integer() else length)
        ident = f"ev{world.next_event_id}"
        world.next_event_id += 1
        shown = end.date().isoformat() if whole_day else end.isoformat(timespec="minutes")
        world.events[ident] = {"title": title, "start": spelling(a["start"]),
                               "end": spelling(a["end"]) if "end" in a else shown,
                               **({"location": a["location"]} if a.get("location") else {})}
        return "Added " + event_line(ident, world.events[ident])
    if name in ("change_event", "delete_event"):
        before = world.current_events().get(a["id"])
        if before is None:
            raise ValueError(f"no event has the id {a['id']!r}; give an event id from agenda")
        if name == "delete_event":
            put(f"event.{a['id']}.exists", False)
            return f"Deleted {before['title']}."
        given = {key: a[key] for key in ("title", "start", "end", "location") if key in a}
        for key in ("start", "end"):
            if key in given:
                moment(given[key], key)
                given[key] = spelling(given[key])
        if "title" in given:
            given["title"] = " ".join(given["title"].split())
        # A field sent with the value the event already has changes nothing.
        for key, value in given.items():
            if value != before.get(key, ""):
                put(f"event.{a['id']}.{key}", value)
        return "Changed it to " + event_line(a["id"], world.current_events()[a["id"]])
    if name == "set_power_profile":
        put("power.profile", a["profile"])
        return f"Power profile set to {a['profile']}."
    if name == "set_brightness":
        if not 1 <= a["percent"] <= 100:
            raise ValueError("Brightness percentage must be between 1 and 100.")
        put("brightness.percent", a["percent"])
        return world.read("get_brightness", {})
    if name == "set_night_light":
        put("display.night_light", a["enabled"])
        return f"Night light is {'on' if a['enabled'] else 'off'}."
    if name == "do_not_disturb":
        if a["minutes"] != 0 and not 1 <= a["minutes"] <= 1440:
            raise ValueError("'minutes' must be a number from 1 to 1440, or 0 to turn Do Not Disturb off")
        put("notifications.quiet_minutes", a["minutes"])
        return (f"Do Not Disturb is on for {round(a['minutes'])} minutes." if a["minutes"]
                else "Do Not Disturb is off; notifications show again.")
    if name == "set_accent_color":
        if not re.fullmatch(r"#[0-9a-fA-F]{6}|[a-zA-Z]{3,20}", a["color"].strip()):
            raise ValueError("'color' must be a colour such as #3daee9 or a name such as orange")
        put("appearance.accent", a["color"].strip())
        return f"Accent colour set to {a['color'].strip()}."
    if name == "set_key_repeat":
        if "delay_ms" not in a and "rate" not in a:
            raise ValueError("give 'delay_ms' (100 to 2000), 'rate' (keys per second, 1 to 100), or both")
        for key, low, high in (("delay_ms", 100, 2000), ("rate", 1, 100)):
            if key in a and not low <= a[key] <= high:
                raise ValueError(f"'{key}' must be a number from {low} to {high}")
        fields(*FIELD_GROUPS[name])
        return "Key repeat updated" + (f": delay {round(a['delay_ms'])} ms" if "delay_ms" in a else "") + (
            f", {round(a['rate'])} per second" if "rate" in a else "") + "."
    if name == "set_wallpaper":
        image, folder = a.get("image"), a.get("folder")
        if bool(image) == bool(folder):
            raise ValueError("Choose one wallpaper image or slideshow folder.")
        if image:
            if not world.exists(image) or world.is_directory(image):
                raise ValueError(f"{image} is not an image file or wallpaper package that exists")
            put("wallpaper.image", image)
            for key in ("wallpaper.folder", "wallpaper.interval_minutes"):
                state.pop(key, None)  # The desktop shows one picture or a slideshow, never both.
            return f"Wallpaper set to {image}."
        if not any(PurePosixPath(entry).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
                   for entry in world.directory_entries(PurePosixPath(folder))):
            raise ValueError(f"No pictures found in {folder}.")
        if "interval_minutes" in a and not 0 < a["interval_minutes"] <= 7 * 24 * 60:
            raise ValueError("Choose a positive slideshow interval of at most a week.")
        fields("wallpaper", "folder interval_minutes")
        state.pop("wallpaper.image", None)
        return f"Wallpaper is now a slideshow of the pictures in {folder}."
    if name == "set_volume":
        if not a:
            raise ValueError("Give a volume percentage, a mute state, or both.")
        if "percent" in a and not 0 <= a["percent"] <= 150:
            raise ValueError("Volume percentage must be between 0 and 150.")
        # A level or a mute state sent with the value it already has changes nothing.
        current = {"percent": state.get("audio.percent", world.readings["@volume"]), "mute": state.get("audio.mute", False)}
        for key in ("percent", "mute"):
            if key in a and a[key] != current[key]:
                put("audio." + key, a[key])
        return world.read("get_volume", {})
    if name in ("open_folder", "open_terminal"):
        path = a.get("folder", "/fixture") if name == "open_terminal" else a["path"]
        if name == "open_terminal":
            if not world.is_directory(path):
                raise ValueError(f"{path} is not a folder")
            put("opened.terminal", path)
            return f"Opened a terminal in {path}."
        put("opened.folder", files.existing(world, path))
        return f"Showing {path} in the file manager."
    if name == "open_location":
        location = a["location"].strip()
        if not location.startswith(("http://", "https://")):
            if not location.startswith("/"):
                raise ValueError("only files, folders and web links can be opened")
            if not world.exists(location):
                raise ValueError(f"{location} no longer exists")
        put("opened.location", location)
        return f"Opened {location}."
    if name == "open_office_file":
        if not world.exists(a["path"]) or world.is_directory(a["path"]):
            raise ValueError("give the full path of an existing file")
        if not viewer(a["path"]).startswith("LibreOffice"):
            raise ValueError("that is not an office file (documents, spreadsheets or presentations)")
        put("office.open", a["path"])
        return f"{a['path']}: Asked {viewer(a['path'])} to open it."
    if name == "open_in_editor":
        files.existing(world, a["path"])
        if a.get("line", 1) < 1:
            raise ValueError("'line' must be a line number")
        fields(*FIELD_GROUPS[name])
        return f"Opened {a['path']}" + (f" at line {a['line']}." if "line" in a else ".")
    if name == "run_in_terminal":
        report = terminal_report(world, a)  # A command that fails raises here, and nothing is recorded.
        folder, command = started_in(a)
        put("terminal.command", command)
        if folder:
            put("terminal.cwd", folder)
        else:
            state.pop("terminal.cwd", None)  # This terminal started in the home folder, whatever the last one did.
        return report

    def music_matches(words):
        root = "file./tmp/home/Music/"
        return sorted(key[len(root):] for key, value in state.items()
                        if key.startswith(root) and value is not None
                        and PurePosixPath(key).suffix.lower() in AUDIO_SUFFIXES
                        and all(word in key[len(root):].casefold() for word in words))

    if name == "play_music":
        words = a["query"].casefold().split()
        if not words:
            raise ValueError("Provide an artist, album or track name.")
        tracks = music_matches(words)
        if not tracks:
            return f"Nothing in /tmp/home/Music matches '{a['query']}'."
        put("media.Elisa.queue", tracks)
        if "media.Elisa.index" in state:
            put("media.Elisa.index", 0)
        put("media.Elisa.position_seconds", 0)
        put("media.Elisa.action", "play")
        return f"Playing {len(tracks)} track(s), starting with {PurePosixPath(tracks[0]).name}."
    if name == "media_control":
        player(a)
        action = a["action"]
        if action in ("next", "previous"):
            queue = state.get("media.Elisa.queue", DEFAULT_PLAY_QUEUE)
            index = state.get("media.Elisa.index", 0)
            step = 1 if action == "next" else -1
            new_index = max(0, min(len(queue) - 1, index + step))
            if index != new_index:
                put("media.Elisa.index", new_index)
                put("media.Elisa.position_seconds", 0)
        else:
            if action == "play_pause":
                action = "play" if state.get("media.Elisa.action") in ("pause", "stop") else "pause"
            put("media.Elisa.action", action)
        return world.read("now_playing", {})
    if name == "seek_media":
        if a["position_seconds"] < 0:
            raise ValueError("'position_seconds' must be a number of seconds from the start, 0 or more")
        put(f"media.{player(a)}.position_seconds", a["position_seconds"])
        return f"Moved elisa to {int(a['position_seconds']) // 60}:{int(a['position_seconds']) % 60:02d}."
    if name == "take_screenshot":
        area = a.get("area", "screen")
        path = "/tmp/home/Pictures/Screenshots/Screenshot_20300408_120000.png"
        put("capture.screenshot", area)
        put("file." + path, area)
        return f"Saved the screenshot as {path}. To read its text, use text_from_image."
    if name == "record_screen":
        area = a.get("area", "screen")
        put("capture.record", area)
        return ("Opened Spectacle's screen recorder" + (" — drag the area to record" if area == "region" else "")
                + ". Stop it from Spectacle's indicator in the panel; it saves the video in Videos.")
    if name == "refresh_app_menu":
        app = a.get("name", "")
        found = match_applications(app, APPLICATIONS)
        if app and not found:
            raise ValueError(f"No launcher entry for {app!r} exists in any application folder.")
        # Recorded under the application production finds for the name, however the name is spelled.
        put("apps.menu_refreshed", found[0]["name"] if found else app)
        return "Rebuilt the application menu cache."
    if name == "set_clipboard":
        put("clipboard.text", a["text"])
        return f"Clipboard set ({len(a['text'])} characters)."
    if name == "send_notification":
        if not a["title"].strip():
            raise ValueError("'title' is required and must be text")
        fields(*FIELD_GROUPS[name])
        return "Notification shown."
    if name == "session_action":
        put("session.action", a["action"])
        return f"Requested: {a['action']}."
    if name == "add_note":
        text = " ".join(a["text"].split())
        if not text:
            raise ValueError("'text' is required")
        put("note.new", a["text"])
        world.notes.append((text, f"- {FIXTURE_NOW:%Y-%m-%d %H:%M} {text}"))
        return "Noted in the notes file."
    if name == "undo_change":
        pending = [ident for ident in UNDOABLE if state.get("undone") != ident]
        ident = a.get("id") or next(iter(pending), "")
        if ident not in pending:
            raise ValueError(f"there is no change with id {ident} left to undo. Use recent_activity to see them."
                             if ident else "there is nothing left to undo: no reversible change was made since you logged in")
        put("undone", ident)
        return UNDOABLE[ident][2]
    if name in ("save_layout", "restore_layout", "delete_layout"):
        layout = a["name"].strip()
        if name == "save_layout":
            wanted = [app.casefold() for app in a.get("apps", [])]
            chosen = [w.application for w in opened(state)
                      if not wanted or any(app in w.application.casefold() for app in wanted)]
            if not layout or not chosen:
                raise ValueError("no matching windows are open to save" if layout else "'name' is required")
            put(f"layout.{layout}.exists", True)
            world.layouts[layout] = chosen
            return f"Saved the layout '{layout}' with {len(chosen)} windows: " + ", ".join(chosen)
        if layout not in world.layouts:
            raise ValueError(f"there is no layout '{layout}'. Saved: {', '.join(sorted(world.layouts)) or 'none'}")
        if name == "restore_layout":
            put("layout.active", layout)
            return f"Placed the windows of the layout '{layout}' ({', '.join(world.layouts[layout])})."
        put(f"layout.{layout}.exists", False)
        del world.layouts[layout]
        return f"Deleted the layout '{layout}'."
    if name in ("download_media", "make_picture"):
        if name == "make_picture":
            if not a["prompt"].strip():
                raise ValueError("Describe the picture to make.")
            fields(*FIELD_GROUPS[name])
            return json.dumps({"pictures": [{"id": "p1", "cost": 0}],
                               "note": "The user sees the picture under your answer. To change it, call "
                                       "make_picture again with its id in edit."})
        if not re.match(r"^https?://\S+$", a["url"].strip()):
            raise ValueError("'url' must be an http(s) web address")
        fields(*FIELD_GROUPS[name])
        saved = "{}/{}.{}".format(DOWNLOADS_FOLDER, PurePosixPath(urlsplit(a["url"].strip()).path).stem or "download",
                                  "mp3" if a.get("audio_only") else "mp4")
        world.created.add(saved)
        return f"Saved {saved}."
    if name in WINDOW_FIELDS:
        if not any(key in a for key in WINDOW_FIELDS[name].split()):
            raise ValueError("give at least one of " + ", ".join(WINDOW_FIELDS[name].split()))
        if any(a.get(key, 50) < 50 for key in ("width", "height")):
            raise ValueError("'width' and 'height' must be at least 50 pixels")
        if name == "set_window_state" and "desktop" in a and not 1 <= a["desktop"] <= len(world.desktops):
            raise ValueError(f"there are {len(world.desktops)} virtual desktops")
        if name == "set_window_state":
            # A flag or a desktop sent with the value the window already has changes nothing.
            now = flags(resolve(state, a["window"]), state)
            a = {key: value for key, value in a.items() if key not in now or value != now[key]}
        fields(f"windows.{a['window']}", WINDOW_FIELDS[name])
        return "Now: " + describe(resolve(state, a["window"]), state)
    if name == "focus_window":
        target = resolve(state, a["window"])
        # The window an opened notification brought up is already in front: focusing it asks for nothing more.
        if not (target.number >= NOTICE_WINDOW and target == front_window(state)):
            put("focus", a["window"])
        return "Focused: " + describe(target, state)
    if name == "close_window":
        closing = describe(resolve(state, a["window"]), state)
        put(f"windows.{a['window']}.open", False)
        return "Asked to close: " + closing
    if name == "close_other_windows":
        closing = [f"{w.application}: {w.title}" for w in opened(state) if w.title not in a["keep"]]
        put("windows.keep", a["keep"])
        if not closing:
            return "No other windows were open."
        return f"Asked {len(closing)} windows to close (any with unsaved work will ask first):\n" + "\n".join(closing)
    if name == "change_panel":
        if str(a.get("panel", 7)) != "7":
            raise ValueError(f"No panel {a['panel']}.")
        fields("panels.7", "alignment location height floating hiding lengthMode")
        return "Done. Plasma now shows " + world.read("list_panels", {}) + "."
    if name == "set_app_volume":
        wanted = a["application"].strip().casefold()
        matches = [app for app in ("Firefox", "Elisa") if wanted and wanted in app.casefold()]
        if not matches:
            raise ValueError(f"no application named '{wanted}' is playing sound right now")
        if "percent" not in a and "mute" not in a:
            raise ValueError("give 'percent' (0 to 150), 'mute', or both")
        if not 0 <= a.get("percent", 0) <= 150:
            raise ValueError("'percent' must be a number from 0 to 150")
        for app in matches:
            for key, usual in (("percent", 100), ("mute", False)):
                if key in a and a[key] != state.get(f"app_audio.{app}.{key}", usual):  # Unchanged is no change.
                    put(f"app_audio.{app}.{key}", a[key])
        return f"Set {matches[0]}" + (f" to {int(a['percent'])}%" if "percent" in a else "") + (
            "" if "mute" not in a else ", muted" if a["mute"] else ", unmuted") + "."
    if name == "set_microphone_mute":
        mute = microphone_mute_value(a["mute"])
        muted = not state.get("microphone.mute", False) if mute == "toggle" else mute
        put("microphone.mute", muted)
        return "The microphone is now " + ("muted." if muted else "on.")
    if name == "set_flatpak_permission":
        app, permission = a["app"].strip(), a["permission"].strip()
        if app not in FLATPAK_APPS:
            raise ValueError(f"error: {app} is not installed. Installed Flatpak applications: {', '.join(FLATPAK_APPS)}")
        if not _PERMISSION.fullmatch(permission):
            raise ValueError("Pass a complete Flatpak override option, such as --share=network.")
        put(f"flatpak.{app}.permission", permission)
        return f"Applied {permission} to {app} for this user. Restart the app for it to take effect."
    if name == "show_desktop":
        show = a.get("show", True)
        put("desktop.show", show)
        return "Showing the desktop." if show else "Windows are back."
    if name in ("desktop_action", "activity_action"):
        typ = name.split("_")[0]
        act = a["action"]
        label = "virtual desktop" if typ == "desktop" else "activity"
        article = "A" if typ == "desktop" else "An"
        target = str(a.get("desktop", a.get("name", "")))
        names = world.desktops if typ == "desktop" else world.activities
        if act != "create":
            if typ == "desktop" and target in {str(i) for i in range(1, len(names) + 1)}:
                target = names[int(target) - 1]
            supplied = target
            target = next((item for item in names if item.casefold() == supplied.strip().casefold()), "")
            if not target:
                raise ValueError(f"No {typ} named {supplied!r}. Existing names: {', '.join(names)}.")
        new = str(a.get("name", "")).strip()
        if act in ("create", "rename"):
            if not new:
                raise ValueError("'name' is required")
            # The fixture tells workspaces apart by name, so a second one with the same name is refused.
            if any(item.casefold() == new.casefold() for item in names if act == "create" or item != target):
                raise ValueError(f"{article} {label} named {new!r} already exists: {', '.join(names)}.")
        if act == "switch":
            put(typ + ".current", target)
            return f"Switched to {'desktop' if typ == 'desktop' else 'the activity'} {target}."
        if act == "create":
            names.append(new)
            put(f"{typ}.{new}.exists", True)
            return f"Created the {label} {new}."
        if act == "remove" and len(names) == 1:
            raise ValueError("The last workspace cannot be removed.")
        active = state.get(typ + ".current", names[0])
        put(f"{typ}.{target}.exists", False)
        if act == "rename":
            names[names.index(target)] = new
            put(f"{typ}.{new}.exists", True)
            if typ == "desktop" and target == world.presentation_desktop:
                world.presentation_desktop = new
        else:
            names.remove(target)
        if active == target:
            put(typ + ".current", new if act == "rename" else names[0])
        return (f"Renamed desktop {target} to {new}." if act == "rename"
                else f"Removed desktop {target}; its windows moved to another desktop.")
    if name == "add_widget":
        names = {"org.kde.plasma.analogclock": "Analog Clock", "org.kde.plasma.digitalclock": "Digital Clock"}
        widget = resolve_widget(a["widget"], list(names), names)
        placement = {**a, "widget": widget}
        if placement.get("panel") not in (None, ""):
            placement.pop("screen", None)
        if placement.get("panel") not in (None, "", "7"):
            raise ValueError(f"there is no panel {placement['panel']}; list_panels shows them")
        if placement.get("screen", 0) not in (0, 1):
            raise ValueError(f"there is no desktop on screen {placement['screen']}")
        where = f"panel {placement['panel']}" if placement.get("panel") else "desktop"
        ident = world.next_widget_id
        world.widgets[ident] = (names[widget], widget, where)
        world.next_widget_id += 1
        put("widgets.added", placement)
        destination = f"panel {placement['panel']}" if placement.get("panel") not in (None, "") else (
            f"the desktop of screen {placement.get('screen', 0)}")
        return f"Added {names[widget]} to {destination} (widget id {ident})."
    if name in ("remove_widget", "configure_widget"):
        if a["id"] not in world.widgets:
            raise ValueError(f"there is no widget {a['id']}; list_widgets shows them")
        _, plugin, where = world.widgets[a["id"]]
        where = "the desktop of screen 0" if where == "desktop" else where
        if name == "remove_widget":
            del world.widgets[a["id"]]
            put(f"widgets.{a['id']}.exists", False)
            return f"Removed {plugin} from {where}."
        settings = _checked_settings(a.get("settings"))
        done = []
        if settings:
            key = f"widget.{a['id']}.settings"
            put(key, {**state.get(key, {}), **{name.removeprefix("General/") if name.count("/") == 1 else name: value
                                              for name, value in settings.items()}})
            done.append("Set " + ", ".join(f"{key} = {value}" for key, value in settings.items()) + ".")
        if a.get("place"):
            if plugin != "org.kde.plasma.weather":
                raise ValueError("place is only for the weather widget (org.kde.plasma.weather)")
            put(f"widget.{a['id']}.place", a["place"])
            done.append(f"Its location is {a['place']}.")
        if a.get("open_settings") is True:
            done.append("Its settings window is open for the user.")
        if not done:
            raise ValueError("say what to change: settings, place (weather) or open_settings")
        fields(f"widget.{a['id']}", "open_settings", {"open_settings": "settings_open"})
        return f"{plugin} on {where}: " + " ".join(done)
    if name in ("ui_press", "ui_set_text", "press_keys", "type_text"):
        window = str(a.get("window") or state.get("focus", "Budget"))
        target = resolve(state, window)
        if name == "ui_set_text":
            role = element(target, state, a["element"])[1]
            if BROWSER_APP.search(target.application):
                # A browser window's controls here are the fields of its page, which the production tool
                # leaves to fill_form: a browser ignores text set this way, and the form needs approval.
                raise ValueError(WEB_FIELD.format(ref=a["element"]))
            put(f"ui.{window}.{a['element']}", a["text"])
            return f"Set {a['element']} ({role}) in window id {target.id} to {len(a['text'])} characters of text."
        if name == "ui_press":
            put(f"ui.{window}.pressed", a["element"])
            _, role, label, _ = element(target, state, a["element"])
            return f'{role} "{label}": press done. No window opened or closed. Call ui_snapshot on the window you need next.'
        if name == "type_text":
            if not a["text"] or len(a["text"]) > 5000:
                raise ValueError("Expected 1 to 5000 characters.")
            put("focus", window)
            if window == "Scratchpad":
                ref, _, _, value = controls(target, state)[0]
                put(f"ui.{window}.{ref}", value + a["text"])
            else:
                key = f"ui.{window}.typed"
                put(key, state.get(key, "") + a["text"])
            return f'Typed {len(a["text"])} characters into "{window}".'
        put(f"ui.{window}.keys", a["keys"])
        if state.get("focus", "Budget") != window:
            put("focus", window)
        return f'Pressed {", ".join(a["keys"])} in "{window}" (id {target.id}).'
    if name == "set_default_application":
        names = ("Chromium", "Firefox", "KMail", "Okular", "Elisa", "Kate")
        app = next((name for name in names if name.casefold() == a["application"].casefold()), None)
        if app is None:
            raise ValueError("No matching installed application")
        for mime in _mime_types(a["kind"]):
            put("defaults." + mime, app)
        return f"{app} now opens {a['kind']}."
    if name in ("add_autostart", "remove_autostart"):
        target = a.get("application", a.get("entry", "")).strip()
        names = {"inkscape": "Inkscape", "syncthing": "Syncthing", "discord": "Discord"}
        app = names.get(target.casefold().removesuffix(".desktop"))
        if not app:
            raise ValueError(f"No matching application: {target}")
        key = "autostart." + app
        if name == "add_autostart":
            if state.get(key):
                return f"{app} already has a login entry."
            put(key, True)
            return f"{app} will start at login."
        if not state.get(key):
            raise ValueError("No matching login entry.")
        put(key, False)
        return f"{app} no longer starts at login (its entry is in the trash)."
    if name == "launch_application":
        matches = match_applications(a["name"], APPLICATIONS)
        if len(matches) != 1:
            raise ValueError("Expected a unique installed application.")
        app = matches[0]["name"]
        put(f"apps.{app}.running", True)
        return f"Started {app}."
    if name == "set_default_audio_device":
        kind = a["kind"]
        wanted = a["device"].strip().casefold()
        matches = [device for device in AUDIO_DEVICES[kind] if wanted and wanted in device.casefold()]
        if len(matches) != 1:
            raise ValueError(f"Choose a matching {kind} device from " + ", ".join(AUDIO_DEVICES[kind]))
        put("audio.default_" + kind, matches[0])
        return f"The default {kind} is now {matches[0]}."
    if name == "open_settings_page":
        page = a["page"].strip().casefold()
        if page not in ("kcm_bluetooth", "bluetooth", "bluetooth settings"):
            raise ValueError(f"no System Settings page matches {a['page']!r}")
        put("settings.page", "kcm_bluetooth")
        return ("Opened System Settings at kcm_bluetooth (Bluetooth). The user can change it there, or operate the "
                "page with ui_snapshot and ui_press.")
    if name == "drive_action":
        target = a["drive"].strip()
        found = next(((label, partition) for label, disk, partition, _, _, removable, _, _ in DRIVES
                      if removable and target in (label, disk, partition)
                      and state.get(f"drive.{label}.action") != "eject"), None)
        if found is None:
            raise ValueError("Use the exact label or /dev path of a removable drive from list_drives.")
        label, partition = found
        put(f"drive.{label}.action", a["action"])
        return {"mount": f"Mounted {partition} at /media/{label}.", "unmount": f"Unmounted {partition}.",
                "eject": f"{label} can be unplugged now."}[a["action"]]
    if name == "set_vpn":
        matches = [profile for profile in VPN_PROFILES if a.get("name", "").strip().casefold() in profile.casefold()]
        if len(matches) != 1:
            raise ValueError("say which VPN. " + world.read("vpn_connections", {}).replace("\n", "; "))
        put(f"vpn.{matches[0]}.connected", a["connect"])
        return f"{matches[0]} is " + ("connected." if a["connect"] else "disconnected.")
    if name == "bluetooth_action":
        wanted = a["device"].strip().casefold()
        if not wanted or wanted not in "reed buds":
            raise ValueError("Specify one known accessory from bluetooth_devices. Network tunnels use set_vpn.")
        connected = a["action"] != "disconnect"
        if connected and not state.get("radio.bluetooth", True):
            raise ValueError("Bluetooth is turned off. Turn it on with set_radio first.")
        put("bluetooth.Reed Buds.connected", connected)
        return "Connected Reed Buds." if connected else "Disconnected Reed Buds."
    if name in ("draft_mail", "send_mail"):
        reply = MAIL.get(a["reply_to"]) if a.get("reply_to") else None
        if a.get("reply_to") and reply is None:
            raise ValueError(f"no message has the id {a['reply_to']!r}; use an id from list_mail")
        if any("@" not in address for address in [*a.get("to", []), *a.get("cc", [])]):
            raise ValueError("to and cc must be email addresses")
        recipients = a.get("to") or ([reply[0]] if reply else [])
        if not recipients or not a["text"].strip():
            raise ValueError("say whom the message is to" if not recipients else "the message needs some text")
        for attachment in a.get("attachments", []):
            files.existing(world, attachment)
        fields("draft" if name == "draft_mail" else "sent", "to cc subject text reply_to attachments")
        subject = a.get("subject") or ("Re: " + reply[1] if reply else "")
        return (f"Saved a draft to {', '.join(recipients)} in Drafts: {subject}\n\n{a['text']}" if name == "draft_mail"
                else f"Sent. To {', '.join(recipients)}: {subject}")
    if name in ("ring_phone", "ping_device", "send_to_device", "reply_to_phone_notification", "send_sms"):
        device = reachable_phone(a)
        prefix = "phone." + device
        if name == "ring_phone":
            put(prefix + ".ring", True)
            return f"Ringing {device}."
        if name == "ping_device":
            put(prefix + ".ping", a.get("message", "Ping"))
            return f"Sent a ping to {device}."
        if name == "send_to_device":
            if bool(a.get("text")) == bool(a.get("file_or_url")):
                raise ValueError("give exactly one of 'text' or 'file_or_url'")
            if a.get("file_or_url") and not re.match(r"^[a-z]+://", a["file_or_url"]):
                files.existing(world, a["file_or_url"])
            fields(prefix, "file_or_url text")
            return f"Sent {a.get('file_or_url') or 'the text'} to {device}."
        if not a["message"].strip():
            raise ValueError("'message' is required")
        if name == "send_sms":
            if not re.fullmatch(r"\+?[0-9 ()-]{3,20}", a["phone_number"].strip()):
                raise ValueError("'phone_number' must be a phone number")
            fields(*FIELD_GROUPS[name])
            return f"Sent the SMS to {a['phone_number'].strip()} through {device}."
        notice = PHONE_NOTIFICATIONS.get(str(a["id"]).strip())
        if notice is None or not notice[3]:
            raise ValueError(f"{device} has no notification '{a['id']}' now; use phone_notifications for the ids"
                             if notice is None else f"{notice[0]}'s notification cannot be answered from the computer")
        put(f"{prefix}.reply.{str(a['id']).strip()}", a["message"])
        return f"Replied to {notice[0]} ({notice[1]}) through {device}."
    if name == "user_service_action":
        unit = a["unit"].strip()
        unit = unit if "." in unit else unit + ".service"  # systemctl assumes a service when no type is given
        if unit not in SERVICES:
            raise ValueError(f"Unit {unit} not found. The user's units: {', '.join(SERVICES)}.")
        if a["action"] == "status":
            status, pid = user_units(state)[unit]
            return (f"{unit}: {status}" + (f"\nMain PID {pid} ({unit.rsplit('.', 1)[0]})" if pid else "")
                    + (f"\nTriggers: {TIMERS[unit][0]}" if unit in TIMERS else ""))
        put(f"service.{unit}.action", a["action"])
        return f"Stopped {unit}." if a["action"] == "stop" else f"{a['action'].capitalize()}ed {unit}."
    if name == "stop_process":
        target = str(a["process"]).strip().casefold()
        found = [(pid, title) for pid, title, _, _ in PROCESSES if not state.get(f"process.{pid}.stopped")
                 and (target == str(pid) if target.isdigit() else target and target in title)]
        if not found:
            raise ValueError(f"no process of yours matches '{target}'")
        for pid, _ in found:
            put(f"process.{pid}.stopped", True)
        return "Asked to stop: " + ", ".join(f"{title} ({pid})" for pid, title in found)
    if name == "make_playlist":
        queries = [q.casefold().split() for q in a["include"] if q.strip()]
        if not a["name"].strip() or not queries:
            raise ValueError("Give a playlist name and tracks to include.")
        tracks = list(dict.fromkeys(track for words in queries for track in music_matches(words)))
        if not tracks:
            raise ValueError("No matching tracks in /tmp/home/Music.")
        filename = re.sub(r"[^A-Za-z0-9 _-]", "", a["name"]).strip() or "playlist"
        path = f"/tmp/home/Music/Playlists/{filename}.m3u"
        if state.get("file." + path) is not None:
            raise ValueError(f"{path} already exists.")
        put("file." + path, "#EXTM3U\n" + "".join(f"/tmp/home/Music/{track}\n" for track in tracks))
        return f"Saved the playlist {path} with {len(tracks)} tracks."
    if name == "printer_action":
        if a["action"] == "set_default":
            if a.get("printer") not in ("Cedar Laser", "Photo Ink"):
                raise ValueError("Unknown printer. The printers are Cedar Laser and Photo Ink.")
            put("printer.default", a["printer"])
            return f"{a['printer']} is now your default printer."
        if "job" not in a:
            raise ValueError("'job' is required: the job id from printers, or 'all'")
        jobs = [job for job in PRINT_JOBS if not state.get(f"printjob.{job}.cancelled") and a["job"] in (job, "all")]
        if not jobs:
            raise ValueError("No matching waiting job.")
        for job in jobs:
            put(f"printjob.{job}.cancelled", True)
        return "Cancelled every print job." if a["job"] == "all" else f"Cancelled print job {a['job']}."
    if name in ("change_desktop_setting", "write_kde_setting"):
        value = a["value"]
        text = str(value).lower() if isinstance(value, bool) else str(value)
        if name == "change_desktop_setting":
            setting = (a["file"].strip(), a["group"].strip(), a["key"].strip())
            if setting not in KDE_SETTINGS:
                raise ValueError("{} [{}] {} is not a setting KDE describes; find it with find_desktop_setting "
                                 "first".format(*setting))
            choices = KDE_SETTINGS[setting] or ("true", "false")
            if text.lower() not in map(str.lower, choices):
                raise ValueError(f"{a['key']} is " + ("true or false" if KDE_SETTINGS[setting] is None
                                                      else "one of " + ", ".join(choices)))
            text = next(choice for choice in choices if choice.lower() == text.lower())
        key = "kde." + a["file"].strip() + "." + a["group"].strip() + "." + a["key"].strip()
        previous = state.get(key, "the default")
        put(key, text)
        if name == "write_kde_setting":
            return f"Set [{a['group']}] {a['key']} = {text} in {a['file']}. Some applications apply it only after a restart."
        return f"Set {a['file']} [{a['group']}] {a['key']} = {text} (was {previous})."
    raise ValueError("No simulated operation for " + name)
