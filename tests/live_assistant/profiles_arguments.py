"""One spelling for the arguments of a tool call, before the simulated desktop acts on it.

Happy Bot's tools read many different calls as the same request: a path written with a tilde or a
trailing slash, and an optional argument sent with the value the tool uses anyway when the argument is
left out. The live matrix grades the state a call leaves behind, so two calls production treats as one
must leave the same state. World.call (profiles.py) passes each request it has checked against the
schema through canonical(); the reads and the changes then see one spelling.

canonical() does two things:

- A path argument (PATH_ARGUMENTS) is resolved the way the production tools resolve it (tidy).
- An argument listed in LEFT_OUT for the tool, holding one of the listed values, is removed. Every entry
  mirrors a production handler that reads that value exactly as it reads a missing argument; the comment
  beside the entry names the handler. A value that clears or changes something is a real request and is
  not listed: change_event with an empty location removes the place, and edit_todo with an empty due date
  removes the date.

Equivalences that depend on the desktop's state are settled where that state is known: a routine field
or a pointer setting sent with the value it already has and a cover turned "on" (routine_tool,
input_tool and home_tool in profiles_backends.py); an event of the default length and a task field or
an event field sent unchanged (profiles_schedule.py); a window flag or a volume setting sent unchanged
(profiles_actions.py); a display's scale or rotation sent unchanged (World.state starts with them,
profiles.py); a document saved in the Documents folder by name (profiles_files.py); a terminal command
that changes folder first (profiles_shell.py).
"""

import posixpath

# Arguments that name a file or folder. One spelling of a path is one fixture target.
PATH_ARGUMENTS = frozenset({"path", "paths", "source", "destination", "folder", "archive", "output", "original_path",
                            "image", "first", "second", "working_directory", "location", "file_or_url",
                            "repository", "attachments"})

# pim_tools._message, _addresses and _paths read each of these with "arguments.get(...) or" nothing.
_MAIL = {"cc": ([],), "attachments": ([],), "reply_to": ("",), "subject": ("",)}
# tool: {argument: the values its production handler reads as "not given"}
LEFT_OUT = {
    # pim_tools.add_event and _event_end: "arguments.get(key) or" the default. Zero minutes is the default hour too.
    "add_event": {"location": ("",), "notes": ("",), "last_day": ("",), "end_time": ("",), "minutes": (0, 60)},
    # pim_tools.change_event keeps the current title and times for an empty value.
    "change_event": {"title": ("",), "start": ("",), "last_day": ("",), "end_time": ("",)},
    "draft_mail": _MAIL,
    "send_mail": _MAIL,
    # phone.send_to_device tests bool(text) == bool(file_or_url).
    "send_to_device": {"text": ("",), "file_or_url": ("",)},
    # documents.edit_images: "if arguments.get('strip_metadata')".
    "edit_images": {"strip_metadata": (False,)},
    # office_tools._target and create_spreadsheet: "arguments.get(...) or" the default folder, sheet name and no chart.
    "create_document": {"folder": ("",)},
    "create_presentation": {"folder": ("",)},
    "create_spreadsheet": {"folder": ("",), "sheet": ("",), "chart": ({},)},
    # picture_tools.make: "arguments.get('edit') or []".
    "make_picture": {"edit": ([],)},
    # widgets.add_widget and configure_widget: no settings, "str(arguments.get('place') or '')", "open_settings is True".
    "add_widget": {"place": ("",), "settings": ({},)},
    "configure_widget": {"place": ("",), "settings": ({},), "open_settings": (False,)},
}


def tidy(value):
    """An absolute or home path the way the production tools resolve it. Other text is left alone."""
    if isinstance(value, list):
        return [tidy(item) for item in value]
    if not isinstance(value, str) or not value.strip().startswith(("/", "~")):
        return value
    text = value.strip()
    if text == "~" or text.startswith("~/"):
        text = "/tmp/home" + text[1:]
    return posixpath.normpath(text) if text.startswith("/") else value


def canonical(name, arguments):
    """The request in one spelling: path arguments resolved, and arguments production reads as left out removed."""
    left_out = LEFT_OUT.get(name, {})
    return {key: tidy(value) if key in PATH_ARGUMENTS else value for key, value in arguments.items()
            if value not in left_out.get(key, ())}
