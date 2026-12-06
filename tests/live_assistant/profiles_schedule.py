"""Changes to the user's reminders, task list and calendar in the simulated desktop.

change() answers the tools in CHANGES for profiles_actions.apply: setting and cancelling a reminder,
adding, editing, completing, reopening and deleting a task, and adding, changing and deleting a
calendar event. Nothing is contacted. The graded changes go to World.state (reminder.<id>.*,
todo.new.* and todo.<id>.*, event.new.* and event.<id>.*), and a new task or event is also added to
World.todos or World.events, which only feed list_todos and agenda, so a second one is listed without a
graded key. World hands out the next reminder, task and event id.

A request is refused where the production tools refuse it and in their words: a reminder with no text
or an id that is not there, the rules of tasks.TaskStore for a due date, a repeating subtask, a reminder
time and a parent (task_rules), an event whose end is not after its start. As in production, a task that
repeats and has no due date starts on the desktop's today (starts_today), and a task change answers with
the scheduling lines the production tools print (task_receipt). A refusal is a ValueError,
which World.call passes on.

Calls production treats as one request record one state. A task field or an event field sent with the
value it already has is not recorded; a new task's fields left at the value every new task has are not
recorded; an event's length is recorded only when it is not the default hour (or day); and titles and
times are recorded in the one spelling production stores (task_fields, spelling).
"""

import re
from datetime import date, datetime, timedelta

from happy_bot.tools.reminders import parse_when
from .profiles_data import FIXTURE_NOW

CHANGES = ("set_reminder", "cancel_reminder", "add_todo", "edit_todo", "complete_todo", "reopen_todo", "delete_todo",
           "add_event", "change_event", "delete_event")
TODO_FIELDS = "text due group priority repeat parent reminder"
# What tasks.TaskStore gives a task for each field the request leaves out.
NEW_TASK = {"due": "", "group": "", "priority": "none", "repeat": "none", "parent": "", "reminder": ""}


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
    if task.get("repeat", "none") != "none" and task.get("parent"):
        raise ValueError("A subtask cannot repeat. Recurring tasks must be top-level tasks.")
    reminder = task.get("reminder")
    if reminder and (not task.get("due") or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", reminder)):
        raise ValueError("A reminder needs a due date and a local time in HH:MM format.")


def starts_today(task):
    """Whether tasks.TaskStore gives this task today's date: it repeats and has no due date."""
    return task.get("repeat", "none") != "none" and not task.get("due")


def task_receipt(action, ident, task, given, defaulted):
    """What the production task tools answer for a change, with the scheduling lines a model checks."""
    receipt = f"{action.capitalize()} task: {task['text']} (id: {ident})"
    if action in ("create", "edit", "reopen"):
        if "group" in given:
            receipt += f"\nTask list: {task.get('group') or 'none'}."
        receipt += (f"\nDue date: {task.get('due') or 'none'}. Repeat: {task.get('repeat', 'none')}. "
                    f"Reminder time: {task.get('reminder') or 'none'}.")
        if defaulted:
            receipt += "\nNo due date was given, so the first one is today."
    return receipt


def task_fields(a):
    """The task fields a request gave, with single spaces as tasks.TaskStore stores them."""
    given = {key: " ".join(str(a[key]).split()) for key in TODO_FIELDS.split() if key in a}
    if given.get("text") == "":
        raise ValueError("Enter a task name up to 2,000 characters and a group up to 120 characters.")
    return given


def event_line(ident, event):
    where = f" at {event['location']}" if event.get("location") else ""
    return f"{event['title']}: {event['start']} to {event['end']}{where} [event id {ident}]"


def change(world, name, a):
    state = world.state

    def put(key, value):
        state[key] = value

    def fields(prefix, keys):
        for key in keys.split():
            if key in a:
                put(prefix + "." + key, a[key])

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
        defaulted = starts_today(a)
        if defaulted:
            a = {**a, "due": f"{FIXTURE_NOW:%Y-%m-%d}"}  # A repetition counts from a day: today, when none is named.
        ident = f"t{world.next_todo_id}"
        world.next_todo_id += 1
        fields("todo.new", TODO_FIELDS)
        world.todos[ident] = {"text": a["text"], **{key: a[key] for key in ("due",) if key in a},
                              "group": a.get("group", ""),
                              **{key: a[key] for key in ("priority", "repeat", "parent", "reminder") if key in a},
                              "done": False}
        return task_receipt("create", ident, world.todos[ident], a, defaulted)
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
        given, defaulted = {}, False
        if name == "edit_todo":
            given = task_fields(a)
            task_rules({**todos[ident], **given})
            defaulted = starts_today({**todos[ident], **given})
            if defaulted:
                given = {**given, "due": f"{FIXTURE_NOW:%Y-%m-%d}"}
            # A field sent with the value the task already has changes nothing.
            for key, value in given.items():
                if value != todos[ident].get(key, NEW_TASK.get(key)):
                    put(f"todo.{ident}.{key}", value)
        else:
            put(f"todo.{ident}." + ("exists" if name == "delete_todo" else "done"), name == "complete_todo")
        action = name.split("_")[0]
        return task_receipt(action, ident, world.current_todos().get(ident, todos[ident]), given, defaulted)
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
