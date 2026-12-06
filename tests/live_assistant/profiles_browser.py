"""The same selected page supplies the browser tab list and read_page's title, address and body.

A link opened by a tool is one more browser window showing that address, and a filled form field is
recorded under the page's own field label.
"""

from . import profiles_windows as windows

INITIAL_TABS = ("Harbor Manual", "Field Notes", "Museum calendar", "Field Notes")
PAGES = {
    "Harbor Manual": (
        "https://harbor.example/manual",
        "Visitor Desk, 82 Pier Lane. Saturdays close 14:30. Lost property ext 318.",
    ),
    "Field Notes": ("https://notes.example/field", "Sketches of the north breakwater."),
    "Museum calendar": ("https://museum.example/calendar", "Open studio, Wednesday at 18:00."),
    "Registration": (
        "https://harbor.example/register",
        "Register for a tour. See Harbor Manual for visitor policies.\nForm fields: Name, Town",
    ),
}


def caption(title):
    # This page includes its host in its HTML title. browser_tabs itself does not return addresses.
    return "Museum calendar — museum.example" if title == "Museum calendar" else title


def ordered_windows(state):
    opened = [w for w in windows.opened(state) if w.application == "Firefox"]
    return sorted(opened, key=lambda w: w.title == state.get("focus"))


def window_tabs(window, state):
    if window.title == "Registration" or window.number == windows.LINK_WINDOW:
        return [window.title], window.title
    return state.get("browser.tabs", INITIAL_TABS), state.get("browser.active", "Harbor Manual")


def page_window(state, selector=""):
    found = ordered_windows(state)
    if selector:
        query = selector.strip().casefold()
        found = [
            w
            for w in found
            if query.strip("{}") == w.id or query in caption(window_tabs(w, state)[1]).casefold()
        ]
    if not found:
        raise ValueError(f"no browser window matches '{selector.strip().lower()}'" if selector
                         else "no web browser window is open")
    return found[-1]


def read_page(state, selector):
    window = page_window(state, selector)
    _, title = window_tabs(window, state)
    # The fixture holds no copy of a page that a tool opened by its address.
    address, body = PAGES.get(title, (title, "(no text)"))
    return f"Page: {caption(title)}\nAddress: {address}\n\n{body}"


def fill_form(state, args):
    """Type into the form fields of the page a browser window shows; labels come from that page."""
    values = args["fields"]
    if not values:
        raise ValueError("'fields' must map field labels to the text for each")
    window = page_window(state, args.get("window", ""))
    labels = [label for _, role, label, _ in window.controls if role == "entry"]
    filled, missing, ambiguous = [], [], []
    for wanted, value in values.items():
        # As the browser tool does: the whole label in any case, else part of exactly one label.
        key = " ".join(wanted.split()).casefold()
        close = [label for label in labels if label.casefold() == key] or [
            label for label in labels if key and key in label.casefold()]
        if len(close) != 1:
            (ambiguous if close else missing).append(wanted)
            continue
        state[f"form.{window.title}.{close[0]}"] = value
        filled.append(close[0])
    parts = ["Filled " + ", ".join(filled) if filled else "Filled nothing"]
    if missing:
        parts.append("no field called " + ", ".join(missing))
    if ambiguous:
        parts.append(f"several fields match {', '.join(ambiguous)}; use their full labels")
    return "; ".join(parts) + ". Nothing was sent: the user checks the form and sends it."


def list_tabs(state):
    lines = []
    for window in reversed(ordered_windows(state)):
        tabs, showing = window_tabs(window, state)
        selected = True
        lines.append(f"Firefox window (id {window.id}): {len(tabs)} tab{'s' if len(tabs) != 1 else ''}")
        for tab in tabs:
            mark = selected and tab == showing
            if mark:
                selected = False
            lines.append(f"  - {caption(tab)}" + (" (showing)" if mark else ""))
    return "\n".join(lines) or "No web browser window is open."


def change_tab(state, name, args):
    # The fixture has one tabbed browser window and a separate registration form.
    tabs = list(state.get("browser.tabs", INITIAL_TABS))
    words = args["title"].casefold().split()
    matches = [
        i for i, t in enumerate(tabs) if words and all(word in caption(t).casefold() for word in words)
    ]
    if not words:
        raise ValueError("'title' is required: words from the tab's title")
    if not matches:
        raise ValueError(f"no open tab's title contains '{args['title']}'; use browser_tabs to see them")
    titles = "; ".join(caption(tabs[i]) for i in matches[:10])
    if len(matches) > 1 and name == "switch_tab":
        raise ValueError("several tabs match: " + titles)
    if len(matches) > 1 and not args.get("all_matching"):
        raise ValueError(f"{len(matches)} tabs match; pass all_matching to close them all: {titles}")
    if name == "switch_tab":
        state["browser.active"] = tabs[matches[0]]
    else:
        remaining = [tab for i, tab in enumerate(tabs) if i not in matches]
        if not remaining:
            raise ValueError("Closing the entire fixture browser window is unsupported")
        state["browser.tabs"] = remaining
        if state.get("browser.active", "Harbor Manual") not in remaining:
            state["browser.active"] = remaining[0]
    return "Switched browser tab." if name == "switch_tab" else f"Closed {len(matches)} tab(s)."
