"""Browser tools: the web browser's tabs, the page the user is on, and filling a form after approval.

They work on the browser windows KWin lists (``BROWSER_APP``: Firefox, Chromium, Chrome, Brave, Vivaldi
and their relatives), through the accessibility interface every one of them publishes (accessibility.py;
the web page itself through _atspi_web.py), so no browser extension is needed. Plasma Browser
Integration can list and switch tabs too, but not close them, read a page or fill a form, so the one
route that does all four is used for all of them.

- ``browser_tabs`` (``read``): each browser window's tabs, by title, the selected one marked.
- ``switch_tab`` and ``close_tabs`` (``change``): the tabs whose titles contain the words; a closed tab
  comes back with the browser's own "reopen closed tab" (Ctrl+Shift+T). Closing more than one needs
  ``all_matching``, so "close my YouTube tabs" is said on purpose.
- ``read_page`` (``read``): the selected tab's title, address and text, and the names of its form
  fields, for "summarise this page". The page is read as the user sees it, logged in.
- ``fill_form`` (``danger``, always: the approval card is the preview, listing every field and the
  text going into it): focuses each field by its label and types the text (input_portal.py, which asks
  the user once to allow typing). Password fields are never filled and nothing is submitted: the user
  checks the form and sends it.

``browser_tabs`` and ``read_page`` read inside the user's applications, so they are ``private`` (their
results reach an online AI only when the user's ``app_context`` setting allows it).
"""

from __future__ import annotations

import re
import time
from typing import Any

from .. import accessibility, input_portal, kwin_bridge
from . import windows
from .registry import RISK_CHANGE, RISK_DANGER, RISK_READ, Tool, ToolFailure, object_schema

BROWSER_APP = re.compile(r"firefox|librewolf|floorp|zen|waterfox|chromium|chrome|brave|vivaldi|opera|edge|epiphany",
                         re.IGNORECASE)
PAGE_CHARS = 20000
MAX_FIELDS = 30
CLOSE_LABEL = re.compile(r"^close( tab)?$", re.IGNORECASE)
MEMORY_NOTE = re.compile(r" - Memory usage - [\d.]+ ?[KMGT]?B$")
TYPE_SETTLE_SECONDS = 0.15


def browser_windows() -> list[dict[str, Any]]:
    """The browser windows KWin lists, the one used most recently last."""
    try:
        listed = kwin_bridge.shared().run(kwin_bridge.LIST_WINDOWS_JS)
    except (kwin_bridge.KWinUnavailable, kwin_bridge.KWinScriptError) as error:
        raise ToolFailure(f"the windows could not be listed: {error}") from error
    found = [window for window in listed if BROWSER_APP.search(str(window.get("app", "")))]
    return sorted(found, key=lambda window: bool(window.get("active")))


def _window(arguments: dict[str, Any]) -> dict[str, Any]:
    """The browser window a call is about: ``window`` (its id, or part of its title), else the latest."""
    found = browser_windows()
    if not found:
        raise ToolFailure("no web browser window is open")
    wanted = str(arguments.get("window") or "").strip().lower()
    if wanted:
        chosen = [window for window in found
                  if wanted == str(window["id"]).lower() or wanted in str(window["title"]).lower()]
        if not chosen:
            raise ToolFailure(f"no browser window matches '{wanted}'")
        return chosen[-1]
    return found[-1]


def _snapshot(window: dict[str, Any]) -> accessibility.Snapshot:
    try:
        return accessibility.take_snapshot(int(window["pid"]), window["title"])
    except accessibility.AccessibilityUnavailable as error:
        raise ToolFailure(str(error)) from error


def tabs_of(snapshot: accessibility.Snapshot) -> list[tuple[accessibility.Element, accessibility.Element | None]]:
    """``(tab, its close button or None)`` for every tab in a browser window's snapshot, in order.

    Firefox puts a tab's "Close tab" button inside the tab; Chromium puts its "Close" button beside it,
    before the next tab. Either way it is the first close button after the tab and before the next one.
    """
    elements = snapshot.elements
    found = []
    for index, element in enumerate(elements):
        if element.role != "page tab":
            continue
        close = None
        for later in elements[index + 1:]:
            if later.role == "page tab" or later.depth < element.depth:
                break
            if later.role in ("button", "push button") and CLOSE_LABEL.match(later.name):
                close = later
                break
        found.append((element, close))
    return found


def tab_title(tab: accessibility.Element) -> str:
    """A tab's title without what Chromium adds to it ("- Memory usage - 24.3 MB")."""
    return MEMORY_NOTE.sub("", tab.name)


def _matching(snapshot: accessibility.Snapshot, words: str):
    wanted = words.lower().split()
    if not wanted:
        raise ToolFailure("'title' is required: words from the tab's title")
    return [pair for pair in tabs_of(snapshot) if all(word in tab_title(pair[0]).lower() for word in wanted)]


def browser_tabs(arguments: dict[str, Any]) -> str:
    found = browser_windows()
    if not found:
        return "No web browser window is open."
    lines = []
    for window in reversed(found):
        tabs = tabs_of(_snapshot(window))
        lines.append(f"{window['app']} window (id {window['id']}): {len(tabs)} tab{'s' if len(tabs) != 1 else ''}")
        lines += [f"  - {tab_title(tab)}" + (" (showing)" if "selected" in tab.states else "") for tab, _close in tabs]
    return "\n".join(lines)


def _press(element: accessibility.Element) -> None:
    try:
        accessibility.press(element)
    except accessibility.ElementGone as error:
        raise ToolFailure("the browser changed meanwhile; list the tabs again") from error
    except accessibility.AccessibilityUnavailable as error:
        raise ToolFailure(str(error)) from error


def switch_tab(arguments: dict[str, Any]) -> str:
    words = str(arguments.get("title") or "")
    for window in reversed(browser_windows()):
        matches = _matching(_snapshot(window), words)
        if len(matches) > 1:
            raise ToolFailure("several tabs match: " + "; ".join(tab_title(tab) for tab, _close in matches[:10]))
        if matches:
            _press(matches[0][0])
            windows.focus_window({"window": window["id"]})
            return f"Switched to the tab \"{tab_title(matches[0][0])}\"."
    raise ToolFailure(f"no open tab's title contains '{words}'; use browser_tabs to see them")


def close_tabs(arguments: dict[str, Any]) -> str:
    words = str(arguments.get("title") or "")
    every = arguments.get("all_matching") is True
    closed: list[str] = []
    for window in reversed(browser_windows()):
        matches = _matching(_snapshot(window), words)
        if len(matches) > 1 and not every:
            raise ToolFailure(f"{len(matches)} tabs match; pass all_matching to close them all: "
                              + "; ".join(tab_title(tab) for tab, _close in matches[:10]))
        while matches:
            tab, close = matches[0]
            if close is None:
                raise ToolFailure(f"the tab \"{tab_title(tab)}\" has no close button to press")
            _press(close)
            closed.append(tab_title(tab))
            time.sleep(0.3)
            matches = _matching(_snapshot(window), words) if every else []
            if len(closed) > 100:
                break
        if closed and not every:
            break
    if not closed:
        raise ToolFailure(f"no open tab's title contains '{words}'; use browser_tabs to see them")
    return (f"Closed {len(closed)} tab{'s' if len(closed) != 1 else ''}: " + "; ".join(closed)
            + ". The browser's reopen-closed-tab (Ctrl+Shift+T) brings one back.")


def read_page(arguments: dict[str, Any]) -> str:
    window = _window(arguments)
    try:
        page = accessibility.page_text(int(window["pid"]), window["title"], PAGE_CHARS)
        fields = accessibility.page_fields(int(window["pid"]), window["title"])
    except accessibility.AccessibilityUnavailable as error:
        raise ToolFailure(str(error)) from error
    lines = [f"Page: {page['title']}", f"Address: {page['url'] or 'unknown'}", "", page["text"] or "(no text)"]
    if page["truncated"]:
        lines.append(f"[the page is longer; only the first {PAGE_CHARS} characters were read]")
    if fields:
        names = [field["label"] or "(unlabelled)" for field in fields[:MAX_FIELDS]]
        lines += ["", "Form fields: " + ", ".join(names)
                  + (" (password fields are left to the user)" if any(f["role"] == "password text" for f in fields) else "")]
    return "\n".join(lines)


def _values(arguments: dict[str, Any]) -> dict[str, str]:
    values = arguments.get("fields")
    if not isinstance(values, dict) or not values or len(values) > MAX_FIELDS:
        raise ToolFailure(f"'fields' must map 1 to {MAX_FIELDS} field labels to the text for each")
    return {str(label): str(text) for label, text in values.items()}


def classify_fill(arguments: dict[str, Any]) -> tuple[str, str]:
    try:
        values = _values(arguments)
        title = _window(arguments)["title"]
    except ToolFailure:
        return RISK_DANGER, "fills in a web form"
    shown = "; ".join(f"{label}: {text[:300]}" for label, text in values.items())
    return RISK_DANGER, f"types into the form on \"{title}\" (nothing is sent): {shown}"


def fill_form(arguments: dict[str, Any]) -> str:
    values = _values(arguments)
    window = _window(arguments)
    windows.focus_window({"window": window["id"]})
    time.sleep(TYPE_SETTLE_SECONDS)
    outcome: dict[str, list[str]] = {"focused": [], "missing": [], "ambiguous": [], "password": []}
    try:
        for label, text in values.items():
            result = accessibility.focus_page_field(int(window["pid"]), window["title"], label)
            outcome.setdefault(result, []).append(label)
            if result != "focused":
                continue
            time.sleep(TYPE_SETTLE_SECONDS)
            input_portal.shared().press_keys("ctrl+a")
            input_portal.shared().type_text(text)
    except accessibility.AccessibilityUnavailable as error:
        raise ToolFailure(str(error)) from error
    except input_portal.InputUnavailable as error:
        raise ToolFailure(str(error)) from error
    parts = [f"Filled {', '.join(outcome['focused'])}" if outcome["focused"] else "Filled nothing"]
    if outcome["missing"]:
        parts.append(f"no field called {', '.join(outcome['missing'])}")
    if outcome["ambiguous"]:
        parts.append(f"several fields match {', '.join(outcome['ambiguous'])}; use their full labels")
    if outcome["password"]:
        parts.append(f"{', '.join(outcome['password'])} is a password field, which is left to the user")
    return "; ".join(parts) + ". Nothing was sent: the user checks the form and sends it."


def browser_tools() -> list[Tool]:
    window = {"type": "string", "description": "A browser window's id or part of its title; default the latest"}
    title = {"type": "string", "description": "Words from the tab's title"}
    return [
        Tool("browser_tabs", "The open web browser tabs in each browser window, by title, the showing one marked.",
             object_schema(), RISK_READ, browser_tabs, private=True, summarize=lambda a: "List the browser's tabs"),
        Tool("switch_tab", "Switch the browser to the tab whose title contains the words.",
             object_schema({"title": title}, ["title"]), RISK_CHANGE, switch_tab,
             summarize=lambda a: f"Switch to the tab \"{a.get('title', '')}\""),
        Tool("close_tabs", "Close the browser tab whose title contains the words; with all_matching, every such tab "
             "(for \"close my YouTube tabs\").",
             object_schema({"title": title, "all_matching": {"type": "boolean"}}, ["title"]), RISK_CHANGE, close_tabs,
             summarize=lambda a: f"Close the tabs \"{a.get('title', '')}\""),
        Tool("read_page", "The page showing in the web browser, as the user sees it: title, address, text and form "
             "fields. For \"summarise this page\" or questions about it.",
             object_schema({"window": window}), RISK_READ, read_page, private=True,
             summarize=lambda a: "Read the page in the browser"),
        Tool("fill_form", "Fill in fields of the form on the page showing in the browser, by their labels (from "
             "read_page). The user approves the exact text first; passwords are never filled and nothing is sent.",
             object_schema({"fields": {"type": "object", "description": "Field label -> text to type",
                                       "additionalProperties": {"type": "string"}}, "window": window}, ["fields"]),
             RISK_DANGER, fill_form, classify=classify_fill, summarize=lambda a: "Fill in a web form"),
    ]
