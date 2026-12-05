"""The simulated KWin window inventory and each window's accessible controls share one identity."""

from dataclasses import dataclass
from happy_bot.tools.windows import FOCUSED_WINDOW_HINT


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
    Window(101, "Budget", "LibreOffice Calc", (("e1", "dialog", "Save a copy", ""),)),
    Window(102, "Sketch plan", "Kate"),
    Window(103, "Music queue", "Elisa"),
    Window(104, "Preview", "Okular"),
    Window(105, "Scratchpad", "KWrite"),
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
    Window(109, "Registration", "Firefox", process=109),
    Window(110, "Harbor Manual", "Firefox", process=109),
)


def opened(state):
    kept = state.get("windows.keep")
    return [
        w for w in WINDOWS if state.get(f"windows.{w.title}.open", True) and (kept is None or w.title in kept)
    ]


def current(state):
    candidates = opened(state)
    if not candidates:
        raise ValueError("No active window")
    return next((w for w in candidates if w.title == state.get("focus", "Budget")), candidates[0])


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


def describe(window, state):
    prefix = f"windows.{window.title}."
    flags = []
    if window == current(state):
        flags.append("active")
    if state.get(prefix + "minimized", window.title == "Music queue"):
        flags.append("minimized")
    if state.get(prefix + "fullscreen"):
        flags.append("fullscreen")
    return (
        f'id {window.id}  {window.application}  "{displayed_title(window, state)}"  '
        f"{state.get(prefix + 'width', 900)}x{state.get(prefix + 'height', 600)} "
        f"at {state.get(prefix + 'x', 0)},{state.get(prefix + 'y', 0)} on {state.get(prefix + 'screen', 'eDP-1')} "
        f"desktop {state.get(prefix + 'desktop', 1)}" + (f"  [{', '.join(flags)}]" if flags else "")
    )


def controls(window, state):
    return [
        (ref, role, label, state.get(f"ui.{window.title}.{ref}", value))
        for ref, role, label, value in window.controls
    ]


def element(window, state, selector):
    query = selector.strip().casefold()
    found = [row for row in controls(window, state) if query in (row[0].casefold(), row[2].casefold())]
    if len(found) != 1:
        raise ValueError(f"No unique control {selector!r} in {window.title}. Read its ui_snapshot.")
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
    if tool not in targets and not (tool == "fill_form" and "window" in arguments):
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
