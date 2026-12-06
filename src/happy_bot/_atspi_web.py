"""Reads the web page a browser window shows, through AT-SPI, for the browser tools (tools/browser.py).

A browser publishes each tab's page as a ``document web`` element; the selected tab's is the one that
is showing (``_showing_document``). On it:

- ``page_text``: the page's title, address (the document's ``DocURL`` or ``URI`` attribute) and text. A
  browser gives a page's text with one object character (U+FFFC) where each child element sits; each
  is replaced by that child's own text, a block child on a new line, up to a character limit.
- ``page_fields`` and ``focus_page_field``: the text fields inside the page only, never the browser's
  own address bar, and putting the keyboard focus in one by its label, never in a password field.
  Firefox ignores text set through the accessibility interface in a page's fields, so the caller types
  into the focused field (input_portal.py).
- ``in_page``: whether a control from a snapshot lies inside a page rather than in the browser's own
  interface, so the GUI tools can refuse to set a page field's text and name ``fill_form`` (tools/gui.py).
- ``focused_page_field``: the page's field that holds the keyboard focus, which is where typed text
  would go, so typing into it can ask the user first (tools/gui.py ``classify_type``).

Built on _atspi.py's helpers and lock, and called in its accessibility worker (accessibility.py), like
every other AT-SPI call; failures raise _atspi.py's exceptions.
"""

from __future__ import annotations

import re
from typing import Any

from ._atspi import (_LOCK, MAX_CHILDREN, MAX_DEPTH, MAX_NODES, Element, WindowUnavailable, _alive, _clean,
                     _find_window, _label_of, _load, _read_text, _value)

# Children that start a new line when a page's text is read (``page_text``).
BLOCK_ROLES = {"paragraph", "heading", "section", "list", "list item", "table", "table row", "block quote",
               "article", "form", "landmark", "separator", "caption", "description list", "footer", "header"}
EMBEDDED = "\ufffc"


def _showing_document(atspi: Any, window: Any) -> Any:
    """The web page a browser window shows: its showing ``document web`` (the selected tab's)."""
    stack = [(window, 0)]
    visited = 0
    while stack and visited < MAX_NODES:
        node, depth = stack.pop()
        visited += 1
        try:
            if node.get_role_name() == "document web" and node.get_state_set().contains(atspi.StateType.SHOWING):
                return node
            if depth < MAX_DEPTH:
                count = min(node.get_child_count(), MAX_CHILDREN)
                stack.extend((node.get_child_at_index(i), depth + 1) for i in reversed(range(count)))
        except Exception:  # noqa: BLE001 - nodes disappear while a page loads
            continue
    raise WindowUnavailable("no web page is showing in that window")


def page_text(pid: int, title: str, limit: int) -> dict[str, Any]:
    """The text and address of the page shown in a browser window: ``{"title", "url", "text", "truncated"}``.

    The page is the window's showing ``document web`` (the selected tab). A browser publishes a page's
    text with one object character (U+FFFC) where each child element sits; each is replaced by that
    child's own text, a block child on a new line, until ``limit`` characters or ``MAX_NODES`` nodes.
    """
    with _LOCK:
        atspi = _load()
        _application, window = _find_window(atspi, pid, title)
        document = _showing_document(atspi, window)
        url = ""
        for key in ("DocURL", "URI"):
            try:
                url = atspi.Document.get_document_attribute_value(document, key) or ""
            except Exception:  # noqa: BLE001 - browsers name the attribute differently
                url = ""
            if url:
                break
        parts: list[str] = []
        size = 0
        nodes = 0

        def add(text: str) -> None:
            nonlocal size
            if size < limit:
                parts.append(text[:limit - size])
                size += len(parts[-1])

        def walk(node: Any, depth: int) -> None:
            nonlocal nodes
            nodes += 1
            if size >= limit or nodes > MAX_NODES or depth > MAX_DEPTH:
                return
            try:
                text = _read_text(node, 1_000_000)[0] if node.get_text_iface() is not None else ""
                children = [node.get_child_at_index(i) for i in range(min(node.get_child_count(), MAX_CHILDREN))]
            except Exception:  # noqa: BLE001 - a node that vanished has no text
                return
            if not text:
                for child in children:
                    if child is not None:
                        walk(child, depth + 1)
                return
            embedded = iter(children)
            for piece in re.split(f"({EMBEDDED})", text):
                if piece != EMBEDDED:
                    add(piece)
                    continue
                child = next(embedded, None)
                if child is None:
                    continue
                try:
                    block = child.get_role_name() in BLOCK_ROLES
                except Exception:  # noqa: BLE001
                    block = False
                if block:
                    add("\n")
                walk(child, depth + 1)
                if block:
                    add("\n")

        walk(document, 0)
        text = re.sub(r"[ \t]+", " ", "".join(parts))
        text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
        return {"title": _clean(document.get_name()), "url": url, "text": text, "truncated": size >= limit}


FIELD_ROLES = {"entry", "text", "password text", "combo box", "spin button"}


def _page_fields(atspi: Any, document: Any) -> list[tuple[str, str, Any]]:
    """``(label, role, node)`` for each text field inside the page, in page order."""
    found = []
    stack = [(document, 0)]
    while stack and len(found) < MAX_CHILDREN:
        node, depth = stack.pop()
        try:
            role = node.get_role_name()
            # Firefox's fields offer the editable-text interface; Chromium's only the editable state.
            if role in FIELD_ROLES and (node.get_editable_text_iface() is not None
                                        or node.get_state_set().contains(atspi.StateType.EDITABLE)):
                found.append((_clean(node.get_name()) or _label_of(atspi, node), role, node))
            if depth < MAX_DEPTH:
                count = min(node.get_child_count(), MAX_CHILDREN)
                stack.extend((node.get_child_at_index(i), depth + 1) for i in reversed(range(count)))
        except Exception:  # noqa: BLE001
            continue
    return found


def in_page(element: Element) -> bool:
    """Whether a snapshot's control lies inside a web page: one of its ancestors is a ``document web``."""
    with _LOCK:
        node = _alive(element)
        # A snapshot reaches MAX_DEPTH levels below its window, so this many steps always pass the window.
        for _ in range(MAX_DEPTH + 2):
            node = node.get_parent()
            if node is None:
                return False
            if node.get_role_name() == "document web":
                return True
        return False


def page_fields(pid: int, title: str) -> list[dict[str, str]]:
    """The text fields of the page a browser window shows: ``[{"label", "role", "value"}]``."""
    with _LOCK:
        atspi = _load()
        _application, window = _find_window(atspi, pid, title)
        fields = _page_fields(atspi, _showing_document(atspi, window))
        return [{"label": label, "role": role, "value": "" if role == "password text" else _value(node, True, role)}
                for label, role, node in fields]


def focused_page_field(pid: int, title: str) -> dict[str, str] | None:
    """The field of the showing page that holds the keyboard focus, as ``{"label", "role"}``; else ``None``.

    ``None`` when the focus is somewhere else in the page or in the browser's own interface, such as the
    address bar. A browser reports the focused state only while its window is the active one.
    """
    with _LOCK:
        atspi = _load()
        _application, window = _find_window(atspi, pid, title)
        for label, role, node in _page_fields(atspi, _showing_document(atspi, window)):
            try:
                if node.get_state_set().contains(atspi.StateType.FOCUSED):
                    return {"label": label, "role": role}
            except Exception:  # noqa: BLE001 - a field that went away is not the focused one
                continue
        return None


def focus_page_field(pid: int, title: str, label: str) -> str:
    """Put the keyboard focus in the page's field labelled ``label``; what happened, as one word.

    The label matches a field's label exactly (case ignored), else as part of exactly one field's
    label. ``"focused"``, ``"missing"``, ``"ambiguous"`` or ``"password"`` (never focused: Happy Bot does
    not type passwords). Browsers do not take text set through the accessibility interface in a web
    page's fields, so the caller types into the focused field (input_portal.py).
    """
    with _LOCK:
        atspi = _load()
        _application, window = _find_window(atspi, pid, title)
        fields = _page_fields(atspi, _showing_document(atspi, window))
        key = _clean(label).lower()
        exact = [field for field in fields if field[0].lower() == key]
        close = exact or [field for field in fields if key and key in field[0].lower()]
        if not close:
            return "missing"
        if len(close) > 1:
            return "ambiguous"
        if close[0][1] == "password text":
            return "password"
        component = close[0][2].get_component_iface()
        if component is None or not atspi.Component.grab_focus(close[0][2]):
            return "missing"
        return "focused"
