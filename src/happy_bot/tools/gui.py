"""GUI control tools: read another application's interface, press its controls, type.

These let a model that cannot see the screen operate an application the way
a person would. ``ui_snapshot`` lists a window's controls with short refs
(``accessibility``); ``ui_press``, ``ui_set_text`` and ``ui_get_text`` act on
one control, named by ref or by its label; ``press_keys`` and ``type_text``
send keyboard input through the desktop portal (``input_portal``).

Every tool takes an optional ``window`` (``current`` by default, see
``tools.windows``). Key input goes to whatever has focus, and while the user
types a request the focus is on the panel bar, so the key tools first focus
the target window.

Risk. Operating a GUI is ``change`` in general, but the same click can
delete something, so each call is classified on what can be known:

- ``ui_press`` is ``danger`` when the control's label says it deletes,
  discards, formats, uninstalls or ends the session (``DANGER_LABEL``).
- ``press_keys`` is ``danger`` for Delete combinations, and for Enter while a
  terminal is focused, because that runs whatever is on its command line.
- ``type_text`` into a terminal is classified as the shell command it types.
- ``type_text`` into a browser window is ``danger`` when the keyboard focus
  is in a field of the web page, or when that cannot be checked: the text
  would go into a web form, which ``fill_form`` only does after approval.
  The focus is read again once the window is in front, because a browser
  reports it only then; a field found at that point by a call that was not
  approved is refused (``WEB_TYPING``), and a password field always is.

This is best-effort: a harmless-looking button can still be destructive.

``ui_set_text`` refuses a field that is part of a web page in a browser
window (``WEB_FIELD``) and names ``fill_form`` (tools/browser.py). A browser
ignores text set through the accessibility interface in a page's field, so
the call would report a change that never happened, and ``fill_form`` shows
the user the exact text for approval first. The browser's own fields, such
as the address bar, are not refused.

Privacy. ``ui_snapshot`` and ``ui_get_text`` read what is inside the user's
applications, so they are ``private`` tools: their results reach an online AI
only when the user's ``app_context`` setting allows it (``app_context``).

Refs belong to the most recent ``ui_snapshot`` of that application; after an
action changes the interface, the model must take a new snapshot. Titles
change while an application is used, so results always give the window's
stable id, and ``ui_press`` reports windows of the application that opened,
closed or were retitled as a result (a Save dialog, for example).
"""

from __future__ import annotations

import re
import time
from typing import Any

from .. import accessibility, input_portal, kwin_bridge
from ..shell_risk import classify_command
from . import windows
from .browser import BROWSER_APP
from .registry import AssessedArguments, RISK_CHANGE, RISK_DANGER, RISK_READ, Tool, ToolFailure, object_schema

MAX_LISTED = 150
MAX_QUERY_MATCHES = 60
DANGER_LABEL = re.compile(
    r"\b(delete|remove|erase|discard|empty (the )?(trash|wastebin|bin)|format|uninstall|wipe|purge|overwrite|replace|"
    r"shut ?down|restart|reboot|log ?out|sign out|don'?t save|close without saving|reset|clear (all|history)|"
    r"move to (trash|wastebin))\b", re.IGNORECASE)
TERMINAL_APPLICATIONS = ("konsole", "yakuake", "kwi", "kitty", "alacritty", "foot", "wezterm", "gnome-terminal", "xterm",
                         "terminator", "tilix", "ghostty", "ptyxis", "kgx")
# A name counts only as a whole part of the window's application id ("org.kde.kwi", "gnome-terminal-server"),
# so "kwi" (KDE's Kwi terminal) does not also match KWin's own windows ("org.kde.kwin...", "kwin_wayland").
_TERMINAL_APP = re.compile(r"(^|[./_-])(" + "|".join(map(re.escape, TERMINAL_APPLICATIONS)) + r")($|[./_-])")
FOCUS_SETTLE_SECONDS = 0.25
PRESS_SETTLE_SECONDS = 0.6


def _target(arguments: dict[str, Any], *, inspect=False) -> dict[str, Any]:
    """The window the call is about, as described by KWin (id, title, app, pid)."""
    return windows.describe_window(arguments.get("window") or "current", inspect=inspect)


def is_terminal(window: dict[str, Any]) -> bool:
    return bool(_TERMINAL_APP.search(str(window.get("app", "")).lower()))


def _snapshot(window: dict[str, Any], selector: str = "") -> accessibility.Snapshot:
    try:
        return accessibility.take_snapshot(int(window["pid"]), window["title"], window_id=window["id"],
                                           require_title=bool(selector.strip() and selector.strip() != "current"))
    except accessibility.AccessibilityUnavailable as error:
        raise ToolFailure(str(error)) from error


def _resolve(arguments: dict[str, Any], actionable: bool) -> tuple[dict[str, Any], accessibility.Element]:
    """Find the element named by ``arguments['element']``: a ref from the last snapshot, or a label."""
    wanted = arguments.get("element")
    if not isinstance(wanted, str) or not wanted.strip():
        raise ToolFailure("'element' is required: a ref such as e12 from ui_snapshot, or the control's label")
    wanted = wanted.strip()
    window = _target(arguments, inspect=not actionable)
    if accessibility.REF_PATTERN.match(wanted):
        snapshot = accessibility.last_snapshot(int(window["pid"]))
        element = snapshot.by_ref(wanted) if snapshot and snapshot.window_id == window["id"] else None
        if element is None:
            raise ToolFailure(f"{wanted} is not from a current snapshot of this window. Call ui_snapshot again.")
        return window, element
    matches = accessibility.find_elements(_snapshot(window, arguments.get("window") or ""), wanted, actionable_only=actionable)
    if not matches:
        raise ToolFailure(f"no control labelled '{wanted}' in \"{window['title']}\". Call ui_snapshot to see what is there.")
    if len(matches) > 1:
        options = "\n".join(match.line().strip() for match in matches[:12])
        raise ToolFailure(f"{len(matches)} controls match '{wanted}'. Use a ref:\n{options}")
    return window, matches[0]


def _guard(action, element: accessibility.Element):
    try:
        return action()
    except accessibility.ElementGone:
        raise ToolFailure(
            f"{element.ref} is no longer part of the window (the interface changed). Call ui_snapshot again.") from None
    except accessibility.AccessibilityUnavailable as error:
        raise ToolFailure(str(error)) from error


def ui_snapshot(arguments: dict[str, Any]) -> str:
    window = _target(arguments, inspect=True)
    selector = str(arguments.get("window") or "current").strip()
    snapshot = _snapshot(window, selector)
    query = str(arguments.get("query") or "").strip()
    if query:
        chosen = accessibility.find_elements(snapshot, query, visible_details=True)[:MAX_QUERY_MATCHES]
        note = f"{len(chosen)} control(s) matching '{query}'"
    else:
        chosen = [element for element in snapshot.elements if element.showing][:MAX_LISTED]
        hidden = sum(1 for element in snapshot.elements if not element.showing)
        note = f"{len(chosen)} visible control(s)"
        if hidden:
            note += f"; {hidden} more are not on screen (mostly menu entries). Pass query to find one, e.g. query='save'"
    lines = [f"Window \"{snapshot.title}\" ({snapshot.application}), id {window['id']}: {note}."]
    if selector in ("", "current"):
        lines.append(windows.FOCUSED_WINDOW_HINT)
    lines += [element.line() for element in chosen]
    if snapshot.truncated:
        lines.append("[the window has more controls than could be read]")
    if not chosen:
        lines.append("(nothing to list)")
    return "\n".join(lines)


def classify_press(arguments: dict[str, Any]) -> tuple[str, str]:
    try:
        _window, element = _resolve(arguments, actionable=True)
    except ToolFailure:
        return RISK_CHANGE, ""
    if DANGER_LABEL.search(element.name):
        return RISK_DANGER, f"the control is labelled \"{element.name}\""
    return RISK_CHANGE, ""


def _window_changes(pid: int, before: list[dict[str, Any]]) -> str:
    """Describe which of a process's windows opened, closed or were retitled since ``before``."""
    old = {window["id"]: window["title"] for window in before}
    new = {window["id"]: window["title"] for window in windows.windows_of_process(pid)}
    notes = [f"Opened window \"{title}\", id {key}." for key, title in new.items() if key not in old]
    notes += [f"Closed window \"{title}\"." for key, title in old.items() if key not in new]
    notes += [f"Window id {key} is now titled \"{title}\"." for key, title in new.items()
              if key in old and old[key] != title]
    return " ".join(notes)


def ui_press(arguments: dict[str, Any]) -> str:
    window, element = _resolve(arguments, actionable=True)
    pid = int(window["pid"])
    before = windows.windows_of_process(pid)
    outcome = _guard(lambda: accessibility.press(element), element)
    time.sleep(PRESS_SETTLE_SECONDS)
    changes = _window_changes(pid, before)
    return (f"{element.role} \"{element.name}\": {outcome}. " + (changes or "No window opened or closed.")
            + " Call ui_snapshot on the window you need next.")


# What ui_set_text answers for a field of a web page in a browser window.
WEB_FIELD = ("{ref} is a field on the web page, and a browser ignores text set this way. Use fill_form with the "
             "field's label: it types into the field once the user has approved the text.")


def ui_set_text(arguments: dict[str, Any]) -> str:
    text = arguments.get("text")
    if not isinstance(text, str):
        raise ToolFailure("'text' is required")
    window, element = _resolve(arguments, actionable=True)
    if BROWSER_APP.search(str(window.get("app", ""))) and _guard(lambda: accessibility.in_web_page(element), element):
        raise ToolFailure(WEB_FIELD.format(ref=element.ref))
    _guard(lambda: accessibility.set_text(element, text), element)
    return f"Set {element.ref} ({element.role}) in window id {window['id']} to {len(text)} characters of text."


def ui_get_text(arguments: dict[str, Any]) -> str:
    _window, element = _resolve(arguments, actionable=False)
    return _guard(lambda: accessibility.get_text(element, 6000), element) or "(empty)"


def _focus_target(arguments: dict[str, Any]) -> dict[str, Any]:
    window = _target(arguments)
    if not window.get("active"):
        windows.focus_window({"window": window["id"]})
        time.sleep(FOCUS_SETTLE_SECONDS)
    return window


def _key_list(arguments: dict[str, Any]) -> list[str]:
    keys = arguments.get("keys")
    if isinstance(keys, str):
        keys = [keys]
    if not isinstance(keys, list) or not keys or not all(isinstance(key, str) and key.strip() for key in keys):
        raise ToolFailure("'keys' is required: one combination such as 'ctrl+s', or a list of them")
    return keys


def classify_keys(arguments: dict[str, Any]) -> tuple[str, str]:
    try:
        keys = [key.lower().replace(" ", "") for key in _key_list(arguments)]
        window = _target(arguments)
    except ToolFailure:
        return RISK_CHANGE, ""
    for key in keys:
        if key.split("+")[-1] in ("delete", "del") and key != "delete" and key != "del":
            return RISK_DANGER, f"{key} usually deletes without a way back"
        if key.split("+")[-1] in ("return", "enter") and is_terminal(window):
            return RISK_DANGER, "Enter in a terminal runs whatever is on its command line"
    return RISK_CHANGE, ""


def press_keys(arguments: dict[str, Any]) -> str:
    keys = _key_list(arguments)
    window = _focus_target(arguments)
    try:
        for key in keys:
            input_portal.shared().press_keys(key)
            time.sleep(0.05)
    except input_portal.InputUnavailable as error:
        raise ToolFailure(str(error)) from error
    return f"Pressed {', '.join(keys)} in \"{window['title']}\" (id {window['id']})."


# What type_text answers when, with the window in front, the focus is in a page field and nobody approved.
WEB_TYPING = ("the keyboard focus in \"{title}\" is in the web page's field \"{label}\". Typing into a page's field "
              "needs the user's approval, which this call could not ask for while the window was not in front. "
              "Call type_text again now that it is, or use fill_form with the field's label.")


def _page_field(window: dict[str, Any]) -> dict[str, str] | None:
    """The web page field that typing into this window would reach; None for another place or another application."""
    if not BROWSER_APP.search(str(window.get("app", ""))):
        return None
    return accessibility.focused_page_field(int(window["pid"]), window["title"])


def classify_type(arguments: dict[str, Any]) -> tuple[str, str]:
    text = arguments.get("text")
    try:
        window = _target(arguments)
    except ToolFailure:
        return RISK_CHANGE, ""
    if isinstance(text, str):
        try:
            field = _page_field(window)
            reason = (f"types into the field \"{field['label']}\" of the web page in \"{window['title']}\" "
                      f"(nothing is sent): {text[:300]}") if field else ""
        except (accessibility.AccessibilityUnavailable, KeyError, TypeError, ValueError):
            reason = (f"types into the browser window \"{window['title']}\", where it could not be checked "
                      f"whether the text goes into a web form: {text[:300]}")
        if reason:
            if isinstance(arguments, AssessedArguments):
                arguments.web_typing_approved = True  # the user is shown this text before the call runs
            return RISK_DANGER, reason
    if isinstance(text, str) and is_terminal(window):
        risk, reason = classify_command(text)
        if risk == RISK_DANGER:
            return RISK_DANGER, f"types a terminal command that {reason}"
        if "\n" in text:
            return RISK_DANGER, "types into a terminal and presses Enter, which runs it"
    return RISK_CHANGE, ""


def type_text(arguments: dict[str, Any]) -> str:
    text = arguments.get("text")
    if not isinstance(text, str) or not text:
        raise ToolFailure("'text' is required")
    if len(text) > 5000:
        raise ToolFailure("that is too much to type; write a file or set the clipboard instead")
    window = _focus_target(arguments)
    approved = getattr(arguments, "web_typing_approved", False)
    try:
        field = _page_field(window)
    except (accessibility.AccessibilityUnavailable, KeyError, TypeError, ValueError) as error:
        if not approved:
            raise ToolFailure(f"could not check where the text would go in \"{window.get('title', '')}\": {error}. "
                              "Call type_text again.") from error
        field = None
    if field is not None:
        if field["role"] == "password text":
            raise ToolFailure(f"\"{field['label']}\" is a password field, which is left to the user")
        if not approved:
            raise ToolFailure(WEB_TYPING.format(title=window["title"], label=field["label"]))
    try:
        input_portal.shared().type_text(text)
    except input_portal.InputUnavailable as error:
        raise ToolFailure(str(error)) from error
    return f"Typed {len(text)} characters into \"{window['title']}\"."


def gui_tools() -> list[Tool]:
    window = {"type": "string", "description": "The window title or app name from the user's request, or its KWin ID. "
              "Use 'current' for an unnamed focused window."}
    element = {"type": "string", "description": "A ref such as e12 from ui_snapshot, or the control's visible label"}
    return [
        Tool("ui_snapshot", "Inspect a named on-screen window or dialog, including its prompts, expected input "
             "formats, status, progress, errors, and labeled controls. Supply its title or window ID. Use the returned refs to read full text "
             "or act on a control, and snapshot again after a change.",
             object_schema({"window": window, "query": {
                 "type": "string", "description": "Find controls by label (including hidden controls), or by a "
                 "visible role or displayed value such as 'status bar' or '50%'."}}),
             RISK_READ, ui_snapshot, private=True, allow_repeated_calls=True),
        Tool("ui_press", "Press a button, menu entry, tab, link, check box or list item in a window.",
             object_schema({"element": element, "window": window}, ["element"]), RISK_CHANGE, ui_press,
             classify=classify_press, summarize=lambda a: f"Press \"{a.get('element', '')}\""),
        Tool("ui_set_text", "Replace the contents of a text field or editor in a window. For the fields of a form "
             "on a web page in a browser, use fill_form.",
             object_schema({"element": element, "text": {"type": "string"}, "window": window}, ["element", "text"]),
             RISK_CHANGE, ui_set_text,
             summarize=lambda a: f"Set text of \"{a.get('element', '')}\" ({len(str(a.get('text', '')))} characters)"),
        Tool("ui_get_text", "Read the full text of a field, editor, label or other control.",
             object_schema({"element": element, "window": window}, ["element"]), RISK_READ, ui_get_text,
             private=True, allow_repeated_calls=True),
        Tool("press_keys", "Press keys in a window, as on the keyboard: a shortcut such as 'ctrl+s', or 'Return', "
             "'Tab', 'Escape', 'alt+F4'. The receipt confirms key delivery. Verify any claimed app outcome separately.",
             object_schema({"keys": {"type": "array", "items": {"type": "string"},
                                     "description": "Each item is pressed and released before the next. Send Ctrl+S "
                                                    "as one item ['ctrl+s']. Use separate items for successive shortcuts."},
                            "window": window}, ["keys"]),
             RISK_CHANGE, press_keys, classify=classify_keys, summarize=lambda a: f"Press keys {a.get('keys', '')}"),
        Tool("type_text", "Type text at the cursor of an existing window. Pass the requested window title and "
             "call this directly; it brings the target into focus. Successful delivery completes an insertion. "
             "Preserve surrounding text. Prefer ui_set_text when asked to replace a named field. Typing into a "
             "field of a web page asks the user first; for a form on a page, use fill_form.",
             object_schema({"text": {"type": "string"}, "window": window}, ["text"]), RISK_CHANGE, type_text,
             classify=classify_type, summarize=lambda a: f"Type {len(str(a.get('text', '')))} characters"),
    ]
