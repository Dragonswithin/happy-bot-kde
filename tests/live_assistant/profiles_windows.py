"""The simulated KWin window inventory and each window's accessible controls share one identity.

Whatever a tool opens (a terminal, a folder, a file, a settings page, a link, a notification) joins the
inventory from the state key that recorded it, so the window list confirms the action. flags() is what a
window shows now (minimized, fullscreen, kept above, its desktop); the window list is written from it, and
profiles_actions.py uses it so a flag sent with the value the window already has is not a change.
"""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from happy_bot.tools.windows import FOCUSED_WINDOW_HINT
from .profiles_data import NOTIFICATIONS


@dataclass(frozen=True)
class Window:
    number: int
    title: str
    application: str
    controls: tuple = ()
    process: int = 0  # Windows share a process only when the fixture says so.

    @property
    def id(self):
        return f"00000000-0000-0000-0000-{self.number:012d}"


WINDOWS = (
    # The dialog has the controls a save dialog has, so a look inside it finds something to list.
    Window(101, "Budget", "LibreOffice Calc", (
        ("e1", "dialog", "Save a copy", ""), ("e2", "entry", "File name", "Budget copy.ods"),
        ("e3", "push button", "Save", ""), ("e4", "push button", "Cancel", ""))),
    Window(102, "Sketch plan", "Kate"),
    Window(103, "Music queue", "Elisa"),
    Window(104, "Preview", "Okular"),
    Window(105, "Scratchpad", "KWrite", (("e1", "entry", "Document", "Notes: "),)),
    # A top-level Export window exposes the export dialog through its accessible tree.
    Window(
        106,
        "Export",
        "Inkscape",
        (
            ("e1", "dialog", "Export", ""),
            ("e2", "status bar", "Progress stage", "writing graphics"),
            ("e3", "alert", "Error", "insufficient space"),
            ("e4", "checkbox", "Include comments", "unchecked"),
            ("e5", "entry", "Filename", "quarterly.pdf"),
            ("e6", "push button", "Retry", ""),
        ),
    ),
    Window(107, "Calendar Import", "KOrganizer", (("e1", "label", "Expected date format", "YYYY-MM-DD"),)),
    Window(108, "Ledger", "Ledger", (("e1", "label", "Payment status", "Invoice overdue"),)),
    Window(109, "Registration", "Firefox", (("e1", "entry", "Name", ""), ("e2", "entry", "Town", "")), process=109),
    Window(110, "Harbor Manual", "Firefox", process=109),
)
OFFICE_APPS = {"Calc": (".ods", ".xlsx", ".xls", ".csv"), "Writer": (".odt", ".docx", ".doc", ".rtf"),
               "Impress": (".odp", ".pptx", ".ppt")}
VIEWERS = {"Okular": (".pdf", ".epub", ".djvu"), "Gwenview": (".png", ".jpg", ".jpeg", ".webp", ".tif", ".svg"),
           "Krita": (".kra",), "Ark": (".zip", ".tar", ".tgz")}
LINK_WINDOW = 116
NOTICE_WINDOW = 118  # The first of the windows that opened notifications bring up.


def viewer(path, fallback="Kate"):
    """The application the desktop opens a file with."""
    suffix = PurePosixPath(path).suffix.lower()
    for app, suffixes in OFFICE_APPS.items():
        if suffix in suffixes:
            return "LibreOffice " + app
    return next((app for app, suffixes in VIEWERS.items() if suffix in suffixes), fallback)


def launched(state):
    """One window for each thing a tool opened, with a stable number per kind of launch."""
    found = []
    if folder := state.get("opened.terminal"):
        found.append(Window(111, f"{folder} — Konsole", "Konsole"))
    if folder := state.get("opened.folder"):
        # A file is shown selected inside its folder.
        shown = PurePosixPath(folder).parent if PurePosixPath(folder).suffix else PurePosixPath(folder)
        found.append(Window(112, f"{shown.name or shown} — Dolphin", "Dolphin"))
    if path := state.get("editor.path"):
        app = "Okular" if PurePosixPath(path).suffix.lower() in VIEWERS["Okular"] else "Kate"
        found.append(Window(113, f"{PurePosixPath(path).name} — {app}", app))
    if path := state.get("office.open"):
        found.append(Window(114, f"{PurePosixPath(path).name} — {viewer(path)}", viewer(path)))
    if state.get("settings.page"):
        found.append(Window(115, "Bluetooth — System Settings", "System Settings"))
    if location := state.get("opened.location"):
        if location.startswith(("http://", "https://")):
            # A link opens in the browser, which shares its process with the other browser windows.
            found.append(Window(LINK_WINDOW, location, "Firefox", process=109))
        else:
            app = viewer(location, "KWrite" if state.get("file." + location) is not None else "Dolphin")
            found.append(Window(LINK_WINDOW, f"{PurePosixPath(location).name} — {app}", app))
    if command := state.get("terminal.command"):
        found.append(Window(117, f"{command} — Konsole", "Konsole"))
    for position, (ident, (app, summary, *_)) in enumerate(NOTIFICATIONS.items()):
        # Opening a notification (its default action) brings up the application that sent it, so a model
        # that checks what the press did finds a window. A button such as Retry opens nothing.
        if state.get(f"desktop_notice.{ident}.button") == "default":
            found.append(Window(NOTICE_WINDOW + position, f"{summary} — {app}", app,
                                (("e1", "label", "Notification", summary),)))
    return found


def opened(state):
    kept = state.get("windows.keep")
    return [
        w for w in (*WINDOWS, *launched(state))
        if state.get(f"windows.{w.title}.open", True) and (kept is None or w.title in kept)
    ]


def current(state):
    candidates = opened(state)
    if not candidates:
        raise ValueError("No active window")
    # The sender raises the window an opened notification brings up, so it is in front until a window is focused.
    raised = next((w.title for w in reversed(candidates) if w.number >= NOTICE_WINDOW), "Budget")
    return next((w for w in candidates if w.title == state.get("focus", raised)), candidates[0])


def displayed_title(window, state):
    return state.get("browser.active", window.title) if window.title == "Harbor Manual" else window.title


def resolve(state, selector):
    query = str(selector or "current").strip().casefold()
    if query in ("", "current"):
        return current(state)
    candidates = opened(state)
    exact = [w for w in candidates if query.strip("{}") == w.id]
    titles = [w for w in candidates if query == displayed_title(w, state).casefold()]
    apps = [w for w in candidates if query == w.application.casefold()]
    matches = exact or titles or (apps if len(apps) == 1 else []) or [
        w
        for w in candidates
        if query in displayed_title(w, state).casefold() or query in w.application.casefold()
    ]
    if len(matches) != 1:
        raise ValueError(f"{len(matches)} windows match {selector!r}. Use an id from list_windows.")
    return matches[0]


def named(state, title):
    """The open window with this fixture title, which is how canonical_actions names a window to the actions.

    A browser window shows the title of its active tab, so after a tab switch its fixture title no longer
    matches anything resolve() looks at."""
    return next((w for w in opened(state) if w.title == title), None) or resolve(state, title)


def arrange(window, state, args):
    prefix = f"windows.{window.title}."
    screen = args.get("screen") or state.get(prefix + "screen", "eDP-1")
    resolution = state.get(f"display.{screen}.resolution")
    if not resolution:
        raise ValueError(f"No screen named {screen}")
    width, height = map(int, resolution.split("x"))
    # The external display starts at the right edge of the internal panel.
    x = 0 if screen == "eDP-1" else int(state["display.eDP-1.resolution"].split("x")[0])
    y = 0
    layout = args["layout"]
    if layout != "restore":
        if "right" in layout:
            x += width // 2
            width -= width // 2
        elif "left" in layout:
            width //= 2
        if "bottom" in layout:
            y += height // 2
            height -= height // 2
        elif "top" in layout:
            height //= 2
        if layout == "center":
            w, h = int(width * 0.6), int(height * 0.7)
            x, y = x + (width - w) // 2, (height - h) // 2
            width, height = w, h
        for key, value in dict(x=x, y=y, width=width, height=height).items():
            state[prefix + key] = value
    state[prefix + "layout"] = layout
    if args.get("screen"):
        state[prefix + "screen"] = screen
    # KWin shows a window it places: it leaves fullscreen and comes back from the panel.
    for hidden in ("minimized", "fullscreen"):
        if state.get(prefix + hidden):
            state[prefix + hidden] = False
    return f"Placed {layout}: " + describe(window, state)


def flags(window, state):
    """What set_window_state can change, as the window has it now."""
    prefix = f"windows.{window.title}."
    # The window that starts minimized comes back up when it is focused or placed.
    shown = window == current(state) or prefix + "layout" in state
    return {"minimized": bool(state.get(prefix + "minimized", window.title == "Music queue" and not shown)),
            "fullscreen": bool(state.get(prefix + "fullscreen")), "keep_above": bool(state.get(prefix + "keep_above")),
            "desktop": state.get(prefix + "desktop", 1)}


def describe(window, state):
    prefix = f"windows.{window.title}."
    now = flags(window, state)
    shown = ["active"] if window == current(state) else []
    shown += [name for name in ("minimized", "fullscreen") if now[name]]
    return (
        f'id {window.id}  {window.application}  "{displayed_title(window, state)}"  '
        f"{state.get(prefix + 'width', 900)}x{state.get(prefix + 'height', 600)} "
        f"at {state.get(prefix + 'x', 0)},{state.get(prefix + 'y', 0)} on {state.get(prefix + 'screen', 'eDP-1')} "
        f"desktop {now['desktop']}" + (f"  [{', '.join(shown)}]" if shown else "")
    )


def controls(window, state):
    rows = []
    for ref, role, label, value in window.controls:
        # A filled web form field and a pressed check box show their new value.
        value = state.get(f"ui.{window.title}.{ref}", state.get(f"form.{window.title}.{label}", value))
        if role == "checkbox" and state.get(f"ui.{window.title}.pressed") == ref:
            value = "checked" if value == "unchecked" else "unchecked"
        rows.append((ref, role, label, value))
    return rows


def element(window, state, selector):
    query = selector.strip().casefold()
    found = [row for row in controls(window, state) if query in (row[0].casefold(), row[2].casefold())]
    if not found and re.fullmatch(r"e\d+", query):
        raise ValueError(f"{selector.strip()} is not from a current snapshot of this window. Call ui_snapshot again.")
    if not found:
        raise ValueError(f"no control labelled '{selector.strip()}' in \"{window.title}\". "
                         "Call ui_snapshot to see what is there.")
    if len(found) > 1:
        options = "\n".join(f'{ref} {role} "{label}"' + (f": {value}" if value else "") for ref, role, label, value in found)
        raise ValueError(f"{len(found)} controls match '{selector.strip()}'. Use a ref:\n{options}")
    return found[0]


def snapshot(window, state, query, selector):
    rows = []
    for ref, role, label, value in controls(window, state):
        line = f'{ref} {role} "{label}"' + (f": {value}" if value else "")
        if query.casefold() in line.casefold():
            rows.append(line)
    return "\n".join(
        [
            f'Window "{displayed_title(window, state)}" ({window.application}), id {window.id}.',
            *([FOCUSED_WINDOW_HINT] if not selector or selector == "current" else []),
            *(rows or ["(nothing to list)"]),
        ]
    )


def canonical_actions(tool, arguments, state):
    if tool == "close_other_windows":
        return {**arguments, "keep": [resolve(state, query).title for query in arguments["keep"]]}
    targets = {
        "focus_window",
        "close_window",
        "arrange_window",
        "move_resize_window",
        "set_window_state",
        "ui_press",
        "ui_set_text",
        "press_keys",
        "type_text",
    }
    if tool not in targets:
        return arguments
    window = resolve(state, arguments.get("window"))
    canonical = {**arguments, "window": window.title}
    if tool in ("ui_press", "ui_set_text"):
        ref, role, _, _ = element(window, state, arguments["element"])
        if (tool == "ui_press" and role not in ("push button", "checkbox")) or (
            tool == "ui_set_text" and role != "entry"
        ):
            raise ValueError(f"{ref} is not the requested kind of control")
        canonical["element"] = ref
    return canonical
