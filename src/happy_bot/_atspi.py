"""Reads and operates other applications' user interfaces through AT-SPI.

AT-SPI is the desktop accessibility interface that screen readers use. Qt,
GTK and browser applications publish their windows as a tree of elements
(buttons, menu items, text fields) with names, states and actions. This
module turns one window's tree into a compact list a text-only model can
read, and performs actions on elements the model picks. It is what lets the
assistant "click Save" without seeing the screen.

Applications only publish their tree while the session's accessibility flag
is on, so ``ensure_enabled`` sets ``org.a11y.Status.IsEnabled`` on first use.
Running applications need no restart, but they register their windows with
the accessibility bus a moment after the flag changes, so for
``REGISTER_WAIT_SECONDS`` after turning it on ``_find_window`` keeps looking
for a window it cannot see yet instead of reporting that the application
publishes nothing. The flag stays on for the session.

Reading a web page inside a browser window is _atspi_web.py, built on these helpers.

A ``Snapshot`` is one reading of one window: an ordered list of ``Element``
objects, each with a short ref such as ``e12``. Refs are only meaningful for
the snapshot that produced them. The accessibility worker keeps snapshots
so a following action can resolve a ref. The interface
can change between reading and acting; actions therefore re-check that the
element is still attached and report clearly when it is gone, and the model
is told to take a new snapshot.

Dependency: PyGObject with the ``Atspi`` typelib (``at-spi2-core``). It is
imported lazily; without it every function raises ``AccessibilityUnavailable``.

Threading: AT-SPI calls are blocking DBus round trips and the library is not
safe to use from several threads at once, so every entry point takes
``_LOCK``.
"""

from __future__ import annotations

import math
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

MAX_NODES = 6000
MAX_DEPTH = 40
MAX_CHILDREN = 400
VALUE_CHARS = 80
ACTION_TIMEOUT_MS = 2500
# After the flag is turned on, how long a process with no registered window
# is given to register one before it is reported as not publishing its interface.
REGISTER_WAIT_SECONDS = 3.0
_REGISTER_POLL_SECONDS = 0.2
INTERACTIVE_ROLES = {
    "push button", "button", "toggle button", "check box", "radio button", "menu item", "check menu item",
    "radio menu item", "menu", "combo box", "entry", "text", "password text", "spin button", "slider", "page tab",
    "link", "list item", "tree item", "table cell", "push button menu", "document text", "terminal", "paragraph",
}
READABLE_ROLES = {"label", "heading", "static", "alert", "status bar", "notification", "tool tip"}
CONTEXT_ROLES = READABLE_ROLES | {"dialog", "frame", "progress bar"}
TEXT_ROLES = READABLE_ROLES | {"entry", "text", "document text", "paragraph", "terminal", "progress bar"}
_LOCK = threading.RLock()
_atspi: Any = None
_bus_guid: str | None = None
_enabled_at = float("-inf")  # time.monotonic() when this process turned the flag on



class AccessibilityUnavailable(RuntimeError):
    """AT-SPI cannot be used here; the message says why."""


class BusUnavailable(AccessibilityUnavailable):
    """The accessibility address advertised by the session could not be reached."""


class WindowUnavailable(AccessibilityUnavailable):
    """No window for the requested process is registered yet."""


class WorkerStale(AccessibilityUnavailable):
    """Native state must be initialized in a fresh process."""


class ElementGone(RuntimeError):
    """The element is no longer part of the application's interface."""


@dataclass
class Element:
    ref: str
    role: str
    name: str
    depth: int
    showing: bool
    states: tuple[str, ...]
    actions: tuple[str, ...]
    editable: bool
    value: str
    node: Any = field(repr=False, default=None)

    def line(self) -> str:
        parts = [f"{self.ref} {self.role}"]
        if self.name:
            parts.append(f'"{self.name}"')
        name_preview = self.name[:VALUE_CHARS] + ("…" if len(self.name) > VALUE_CHARS else "")
        if self.value and _clean(self.value) not in (self.name, name_preview):
            parts.append(f"= {self.value!r}")
        flags = [*self.states, *(["editable"] if self.editable else []), *([] if self.showing else ["hidden"])]
        if flags:
            parts.append(f"[{', '.join(flags)}]")
        return "  " * min(self.depth, 6) + " ".join(parts)


@dataclass
class Snapshot:
    pid: int
    title: str
    application: str
    elements: list[Element]
    truncated: bool
    window_id: str = ""

    def by_ref(self, ref: str) -> Element | None:
        return next((element for element in self.elements if element.ref == ref), None)


def _load() -> Any:
    global _atspi
    if _atspi is None:
        try:
            import gi

            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi
        except (ImportError, ValueError) as error:
            raise AccessibilityUnavailable(
                f"the accessibility library (PyGObject with at-spi2-core) is not available: {error}") from error
        result = Atspi.init()
        if result not in (0, 1):
            raise WorkerStale(f"AT-SPI initialization failed with code {result}")
        # Method calls wait at most this long. An action that opens a modal
        # dialog never replies while the dialog is up (see ``press``).
        Atspi.set_timeout(ACTION_TIMEOUT_MS, ACTION_TIMEOUT_MS)
        _atspi = Atspi
    return _atspi


def ensure_enabled() -> None:
    """Turn on the session's accessibility flag so applications publish their interfaces."""
    global _bus_guid, _enabled_at
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except Exception as error:
        raise AccessibilityUnavailable(f"could not access the desktop session bus: {error}") from error

    def connect(address):
        return Gio.DBusConnection.new_for_address_sync(
            address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)

    override = os.environ.get("AT_SPI_BUS_ADDRESS")
    probe = None
    if override:
        try:
            probe = connect(override)
        except GLib.Error:
            # This environment belongs to the isolated worker. Let libatspi
            # discover the current address if the inherited one is stale.
            del os.environ["AT_SPI_BUS_ADDRESS"]
    if probe is None:
        try:
            address = bus.call_sync(
                "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress", None,
                None, Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
            probe = connect(address)
        except GLib.Error as error:
            raise BusUnavailable(f"desktop accessibility bus discovery or connection failed: {error}") from error
    try:
        guid = probe.get_guid()
    finally:
        probe.close_sync(None)
    if _bus_guid == guid:
        return
    if _bus_guid is not None:
        raise WorkerStale("the desktop accessibility bus was replaced")
    bus.call_sync(
        "org.a11y.Bus", "/org/a11y/bus", "org.freedesktop.DBus.Properties", "Set",
        GLib.Variant("(ssv)", ("org.a11y.Status", "IsEnabled", GLib.Variant("b", True))),
        None, Gio.DBusCallFlags.NONE, 3000, None)
    _bus_guid = guid
    _enabled_at = time.monotonic()


def _clean(text: str | None) -> str:
    return " ".join((text or "").replace("&", "").split())


def _states(atspi: Any, node: Any) -> tuple[bool, tuple[str, ...], bool]:
    state_set = node.get_state_set()
    state = atspi.StateType
    flags = []
    if state_set.contains(state.FOCUSED):
        flags.append("focused")
    if state_set.contains(state.CHECKED):
        flags.append("checked")
    if state_set.contains(state.SELECTED):
        flags.append("selected")
    if state_set.contains(state.EXPANDED):
        flags.append("expanded")
    if not state_set.contains(state.ENABLED) and not state_set.contains(state.SENSITIVE):
        flags.append("disabled")
    return state_set.contains(state.SHOWING), tuple(flags), state_set.contains(state.EDITABLE)


def _read_text(node: Any, limit: int) -> tuple[str, int]:
    """Return ``(first `limit` characters, total length)`` of a node's text.

    The Text interface is called through the class because an accessible
    object also has an unrelated ``get_text`` method of its own.
    """
    atspi = _load()
    count = atspi.Text.get_character_count(node)
    return atspi.Text.get_text(node, 0, min(count, limit)), count


def _progress_value(node: Any) -> str:
    atspi = _load()
    if node.get_state_set().contains(atspi.StateType.INDETERMINATE):
        return "indeterminate"
    if node.get_value_iface() is None:
        return ""
    # Some toolkits publish meaningful units or a phase here; others only implement the numeric properties.
    try:
        text = " ".join((atspi.Value.get_text(node) or "").split())
        if text:
            return text if len(text) <= VALUE_CHARS else text[:VALUE_CHARS] + "…"
    except Exception:  # noqa: BLE001 - the optional Value.Text property may be unavailable
        pass
    low, high = atspi.Value.get_minimum_value(node), atspi.Value.get_maximum_value(node)
    if high == low:
        return "indeterminate"
    current = atspi.Value.get_current_value(node)
    span = high - low
    if math.isfinite(span) and low <= current <= high:
        percent = 100 * ((current - low) / span)
        return f"{percent:.1f}".removesuffix(".0") + "%"
    return ""


def _value(node: Any, editable: bool, role: str) -> str:
    if role == "password text":
        return ""
    try:
        if role == "progress bar":
            value = _progress_value(node)
            if value:
                return value
        if (editable or role in TEXT_ROLES) and node.get_text_iface() is not None:
            content, count = _read_text(node, VALUE_CHARS)
            return " ".join(content.split()) + ("…" if count > VALUE_CHARS else "")
    except Exception:  # noqa: BLE001 - a missing interface is normal
        pass
    return ""


def _label_of(atspi: Any, node: Any) -> str:
    """A name for an unnamed element: the label that points at it, else its description."""
    try:
        for relation in node.get_relation_set() or []:
            if relation.get_relation_type() == atspi.RelationType.LABELLED_BY and relation.get_n_targets():
                label = _clean(relation.get_target(0).get_name())
                if label:
                    return label
        return _clean(node.get_description())
    except Exception:  # noqa: BLE001 - relations are optional
        return ""


def _windows_of(atspi: Any, pid: int) -> list[tuple[Any, Any]]:
    desktop = atspi.get_desktop(0)
    candidates = []
    for index in range(desktop.get_child_count()):
        application = desktop.get_child_at_index(index)
        try:
            if application is not None and application.get_process_id() == pid:
                for child in range(application.get_child_count()):
                    window = application.get_child_at_index(child)
                    if window is not None:
                        candidates.append((application, window))
        except Exception:  # noqa: BLE001 - an application may vanish mid-walk
            continue
    return candidates


def _await_registration(atspi: Any) -> None:
    """Let registrations announced since the last look reach the desktop's list of applications."""
    time.sleep(_REGISTER_POLL_SECONDS)
    try:
        from gi.repository import GLib

        context = GLib.MainContext.default()
        while context.pending():
            context.iteration(False)
    except Exception:  # noqa: BLE001 - without GLib the cache refresh below still applies
        pass
    try:
        atspi.get_desktop(0).clear_cache()
    except Exception:  # noqa: BLE001 - an older library has no cache to clear
        pass


def _find_window(atspi: Any, pid: int, title: str, require_title=False) -> tuple[Any, Any]:
    candidates = _windows_of(atspi, pid)
    while not candidates and time.monotonic() - _enabled_at < REGISTER_WAIT_SECONDS:
        _await_registration(atspi)
        candidates = _windows_of(atspi, pid)
    if not candidates:
        raise WindowUnavailable(
            "this application does not publish its interface for assistive tools, so it cannot be operated this way")
    wanted = _clean(title)
    if require_title:
        # The compositor may decorate a caption with the application name.
        # Keep an exact title ahead of a decorated match and refuse ambiguous siblings.
        named = [(pair, _clean(pair[1].get_name()).casefold()) for pair in candidates]
        caption = wanted.casefold()
        matches = [pair for pair, name in named if name and name == caption]
        if not matches:
            for pair, name in named:
                app = _clean(pair[0].get_name()).casefold()
                if name and app and any(caption == name + sep + suffix for suffix in (app, app.rsplit(".", 1)[-1])
                                        for sep in (" — ", " – ", " - ")):
                    matches.append(pair)
        if len(matches) == 1:
            return matches[0]
        raise WindowUnavailable(f'The application does not expose a unique accessible window matching "{title}".')
    for application, window in candidates:
        if _clean(window.get_name()) == wanted:
            return application, window
    for application, window in candidates:
        if window.get_state_set().contains(atspi.StateType.ACTIVE):
            return application, window
    return candidates[-1]


def take_snapshot(pid: int, title: str, window_id: str = "", require_title: bool = False) -> Snapshot:
    """Read the requested window. Only an untargeted read may fall back to the process's active window."""
    with _LOCK:
        atspi = _load()
        application, window = _find_window(atspi, pid, title, require_title)
        elements: list[Element] = []
        visited = 0
        truncated = False

        def walk(node: Any, depth: int) -> None:
            nonlocal visited, truncated
            if visited >= MAX_NODES or depth > MAX_DEPTH:
                truncated = True
                return
            visited += 1
            try:
                role = node.get_role_name()
                name = _clean(node.get_name()) or _label_of(atspi, node)
                showing, flags, editable = _states(atspi, node)
                action_iface = node.get_action_iface()
                actions = tuple(
                    action_iface.get_action_name(i) for i in range(action_iface.get_n_actions())) if action_iface else ()
                interactive = editable or (role in INTERACTIVE_ROLES and (name or actions))
                if interactive or (showing and role in CONTEXT_ROLES):
                    value = _value(node, editable, role)
                    if interactive or name or value or role == "progress bar":
                        elements.append(Element(
                            f"e{len(elements) + 1}", role, name, depth, showing, flags, actions,
                            editable or node.get_editable_text_iface() is not None, value, node))
                count = node.get_child_count()
                if count > MAX_CHILDREN:
                    truncated = True
                for index in range(min(count, MAX_CHILDREN)):
                    child = node.get_child_at_index(index)
                    if child is not None:
                        walk(child, depth + 1)
            except Exception:  # noqa: BLE001 - nodes disappear while an interface changes
                return

        walk(window, 0)
        return Snapshot(pid, _clean(window.get_name()), _clean(application.get_name()), elements, truncated, window_id)


def find_elements(snapshot: Snapshot, text: str, actionable_only: bool = False, *,
                  visible_details: bool = False) -> list[Element]:
    """Match names (exact, prefix, substring); a read-only snapshot query can also find visible roles or values."""
    wanted = _clean(text).lower().rstrip(".…")
    pool = [element for element in snapshot.elements
            if element.name and (not actionable_only or element.actions or element.editable)]
    names = [(element, element.name.lower().rstrip(".…")) for element in pool]
    for test in (lambda name: name == wanted, lambda name: name.startswith(wanted), lambda name: wanted in name):
        matches = [element for element, name in names if test(name)]
        if matches:
            showing = [element for element in matches if element.showing]
            return showing or matches
    if visible_details and not actionable_only and wanted:
        return [element for element in snapshot.elements if element.showing and
                (wanted in element.role.casefold() or wanted in _clean(element.value).lower())]
    return []


def _alive(element: Element) -> Any:
    try:
        element.node.get_role_name()
        if element.node.get_state_set().contains(_load().StateType.DEFUNCT):
            raise ElementGone
    except ElementGone:
        raise
    except Exception as error:  # noqa: BLE001 - any failure means the node is unusable
        raise ElementGone from error
    return element.node


def press(element: Element) -> str:
    """Run the element's primary action (press, click, activate). Returns a short outcome.

    An action that opens a modal dialog does not answer until the dialog is
    closed, so the call times out although it worked. That case is reported
    as pressed-and-waiting rather than as a failure.
    """
    with _LOCK:
        node = _alive(element)
        action = node.get_action_iface()
        if action is None or action.get_n_actions() == 0:
            raise AccessibilityUnavailable(f"{element.role} \"{element.name}\" has no action to perform")
        name = action.get_action_name(0) or "activate"
        try:
            accepted = action.do_action(0)
        except Exception as error:  # noqa: BLE001 - GLib.GError
            if "Did not receive a reply" in str(error) or "timeout" in str(error).lower():
                return f"{name} sent; the application is now busy, most likely showing a dialog"
            raise AccessibilityUnavailable(f"could not {name} \"{element.name}\": {error}") from error
        if not accepted:
            raise AccessibilityUnavailable(f"the application refused to {name} \"{element.name}\"")
        return f"{name} done"


def set_text(element: Element, text: str) -> None:
    """Replace the contents of an editable text element."""
    with _LOCK:
        node = _alive(element)
        if node.get_editable_text_iface() is None:
            raise AccessibilityUnavailable(f"{element.role} \"{element.name}\" is not an editable text field")
        if not _load().EditableText.set_text_contents(node, text):
            raise AccessibilityUnavailable("the application refused the text")


def get_text(element: Element, limit: int) -> str:
    with _LOCK:
        node = _alive(element)
        role = node.get_role_name()
        if role == "password text":
            raise AccessibilityUnavailable("Password contents are private.")
        if role == "progress bar":
            return _value(node, False, role) or element.name
        if node.get_text_iface() is None:
            return element.name
        content, count = _read_text(node, limit)
        return content + (f"\n[{count - limit} more characters]" if count > limit else "")


def focus(element: Element) -> None:
    with _LOCK:
        node = _alive(element)
        component = node.get_component_iface()
        if component is None or not component.grab_focus():
            raise AccessibilityUnavailable(f"could not move keyboard focus to \"{element.name or element.role}\"")


REF_PATTERN = re.compile(r"^e\d+$")
