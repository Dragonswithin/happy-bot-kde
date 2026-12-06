"""Tests for the browser tools (tools/browser.py) and the web page reader (_atspi_web.py).

The accessibility worker, KWin and the input portal are faked. Tabs are found in Firefox's layout (the
close button inside the tab) and Chromium's (beside it), titles lose Chromium's memory note, closing
several tabs needs ``all_matching``, ``fill_form`` is always ``danger`` with every field and its text in
the approval, types only into fields it could focus and never a password field, and sends nothing.
``page_text`` replaces each embedded-object character with its child's text, a block child on its own
line. ``in_page`` tells a field of the page from one in the browser's own interface by its ancestors,
and ``focused_page_field`` names the page's field that holds the keyboard focus.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import _atspi, _atspi_web  # noqa: E402
from happy_bot._atspi import Element, Snapshot  # noqa: E402
from happy_bot.tools import browser  # noqa: E402
from happy_bot.tools.registry import RISK_DANGER, ToolFailure, ToolRegistry  # noqa: E402


def element(ref, role, name, depth, states=()):
    return Element(ref, role, name, depth, True, tuple(states), ("press",), False, "")


FIREFOX = Snapshot(1, "Firefox", "Firefox", [
    element("e1", "page tab", "Trip notes", 6, ["selected"]), element("e2", "button", "Close tab", 7),
    element("e3", "page tab", "Cats - YouTube", 6), element("e4", "button", "Close tab", 7),
    element("e5", "page tab", "Dogs - YouTube", 6), element("e6", "button", "Close tab", 7),
    element("e7", "button", "Open a new tab (Ctrl+T)", 6)], False)
CHROMIUM = Snapshot(2, "Chromium", "Chromium", [
    element("e1", "page tab", "Trip notes - Memory usage - 24.3 MB", 12, ["selected"]),
    element("e2", "button", "Mute tab", 12), element("e3", "button", "Close", 12),
    element("e4", "page tab", "Second tab", 12), element("e5", "button", "Close", 12)], False)
WINDOW = {"id": "{w1}", "app": "firefox", "title": "Trip notes — Mozilla Firefox", "pid": 1, "active": True}


class Tabs(unittest.TestCase):
    def test_both_layouts_pair_each_tab_with_its_close_button(self):
        self.assertEqual([(tab.ref, close.ref) for tab, close in browser.tabs_of(FIREFOX)],
                         [("e1", "e2"), ("e3", "e4"), ("e5", "e6")])
        self.assertEqual([(browser.tab_title(tab), close.ref) for tab, close in browser.tabs_of(CHROMIUM)],
                         [("Trip notes", "e3"), ("Second tab", "e5")])

    def test_closing_several_needs_all_matching(self):
        pressed = []
        snapshots = [FIREFOX, Snapshot(1, "Firefox", "Firefox", FIREFOX.elements[:2] + FIREFOX.elements[4:], False),
                     Snapshot(1, "Firefox", "Firefox", FIREFOX.elements[:2] + FIREFOX.elements[6:], False)]
        with mock.patch.object(browser, "browser_windows", return_value=[WINDOW]), \
                mock.patch.object(browser.accessibility, "take_snapshot", side_effect=lambda pid, title: snapshots[0]), \
                mock.patch.object(browser.accessibility, "press", side_effect=lambda e: pressed.append(e.ref)):
            with self.assertRaisesRegex(ToolFailure, "2 tabs match; pass all_matching"):
                browser.close_tabs({"title": "youtube"})
            self.assertIn("  - Trip notes (showing)", browser.browser_tabs({}))
        with mock.patch.object(browser, "browser_windows", return_value=[WINDOW]), \
                mock.patch.object(browser.accessibility, "take_snapshot", side_effect=lambda pid, title: snapshots.pop(0)), \
                mock.patch.object(browser.accessibility, "press", side_effect=lambda e: pressed.append(e.ref)), \
                mock.patch.object(browser.time, "sleep"):
            reply = browser.close_tabs({"title": "youtube", "all_matching": True})
        self.assertEqual(pressed, ["e4", "e6"])
        self.assertIn("Closed 2 tabs: Cats - YouTube; Dogs - YouTube", reply)


class Forms(unittest.TestCase):
    def test_the_approval_shows_every_field_and_passwords_are_left_alone(self):
        tool = next(tool for tool in browser.browser_tools() if tool.name == "fill_form")
        arguments = {"fields": {"Name": "Sam Example", "Email": "sam@example.org", "Password": "x"}}
        with mock.patch.object(browser, "browser_windows", return_value=[WINDOW]):
            risk, _summary, detail = ToolRegistry([tool]).assess("fill_form", arguments)
        self.assertEqual(risk, RISK_DANGER)
        self.assertIn("Name: Sam Example; Email: sam@example.org", detail)
        self.assertIn("nothing is sent", detail)
        typed, keys = [], []
        portal = SimpleNamespace(type_text=typed.append, press_keys=keys.append)
        answers = {"Name": "focused", "Email": "focused", "Password": "password"}
        with mock.patch.object(browser, "browser_windows", return_value=[WINDOW]), \
                mock.patch.object(browser.windows, "focus_window"), mock.patch.object(browser.time, "sleep"), \
                mock.patch.object(browser.input_portal, "shared", return_value=portal), \
                mock.patch.object(browser.accessibility, "focus_page_field",
                                  side_effect=lambda pid, title, label: answers[label]):
            reply = browser.fill_form(arguments)
        self.assertEqual(typed, ["Sam Example", "sam@example.org"])
        self.assertEqual(keys, ["ctrl+a", "ctrl+a"])
        self.assertIn("Password is a password field, which is left to the user", reply)
        self.assertIn("Nothing was sent", reply)

    def test_the_page_is_read_with_its_fields(self):
        page = {"title": "Trip notes", "url": "https://example.org/trip", "text": "The ferry leaves at nine.",
                "truncated": False}
        fields = [{"label": "Name", "role": "entry", "value": ""}, {"label": "Password", "role": "password text", "value": ""}]
        with mock.patch.object(browser, "browser_windows", return_value=[WINDOW]), \
                mock.patch.object(browser.accessibility, "page_text", return_value=page), \
                mock.patch.object(browser.accessibility, "page_fields", return_value=fields):
            reply = browser.read_page({})
        self.assertIn("Address: https://example.org/trip", reply)
        self.assertIn("The ferry leaves at nine.", reply)
        self.assertIn("Form fields: Name, Password (password fields are left to the user)", reply)


class Ancestor:
    """A live accessible node that knows only its role and its parent, for ``in_page``."""

    def __init__(self, role, parent=None):
        self.role, self.parent = role, parent

    def get_role_name(self):
        return self.role

    def get_parent(self):
        return self.parent

    def get_state_set(self):
        return SimpleNamespace(contains=lambda state: False)


class PageMembership(unittest.TestCase):
    def test_a_field_is_in_the_page_when_an_ancestor_is_the_document(self):
        frame = Ancestor("frame", Ancestor("application"))
        address_bar = Ancestor("entry", Ancestor("tool bar", frame))
        page_field = Ancestor("entry", Ancestor("form", Ancestor("section", Ancestor("document web", frame))))

        def control(node):
            return Element("e1", "entry", "Name", 3, True, (), (), True, "", node)

        fake = SimpleNamespace(StateType=SimpleNamespace(DEFUNCT="defunct"))
        with mock.patch.object(_atspi, "_load", return_value=fake):
            self.assertTrue(_atspi_web.in_page(control(page_field)))
            self.assertFalse(_atspi_web.in_page(control(address_bar)))
            gone = Ancestor("entry")
            gone.get_role_name = mock.Mock(side_effect=RuntimeError("the application went away"))
            with self.assertRaises(_atspi.ElementGone):
                _atspi_web.in_page(control(gone))


class Part:
    """A node of a fake page: a container that is showing, or a text field that may hold the focus."""

    def __init__(self, role, name="", children=(), focused=False):
        self.role, self.name, self.children, self.focused = role, name, list(children), focused

    def get_role_name(self):
        return self.role

    def get_name(self):
        return self.name

    def get_child_count(self):
        return len(self.children)

    def get_child_at_index(self, index):
        return self.children[index]

    def get_editable_text_iface(self):
        return self if self.role == "entry" else None

    def get_state_set(self):
        states = {"showing"} | ({"focused"} if self.focused else set())
        return SimpleNamespace(contains=lambda state: state in states)


class FocusedField(unittest.TestCase):
    def test_the_page_field_that_holds_the_focus_is_named(self):
        name, town = Part("entry", "Name"), Part("entry", "Town")
        address_bar = Part("entry", "Search or enter address", focused=True)
        document = Part("document web", "Registration", [Part("form", "", [name, town])])
        window = Part("frame", "Registration", [Part("tool bar", "", [address_bar]), document])
        fake = SimpleNamespace(StateType=SimpleNamespace(SHOWING="showing", EDITABLE="editable", FOCUSED="focused"))
        with mock.patch.object(_atspi_web, "_load", return_value=fake), \
                mock.patch.object(_atspi_web, "_find_window", return_value=(None, window)):
            # The focus is in the browser's own address bar: typing goes to no field of the page.
            self.assertIsNone(_atspi_web.focused_page_field(1, "Registration"))
            address_bar.focused, town.focused = False, True
            self.assertEqual(_atspi_web.focused_page_field(1, "Registration"), {"label": "Town", "role": "entry"})


class Node:
    def __init__(self, role, text="", children=(), showing=True):
        self.role, self.text, self.children, self.showing = role, text, list(children), showing

    def get_role_name(self):
        return self.role

    def get_text_iface(self):
        return self if self.text else None

    def get_child_count(self):
        return len(self.children)

    def get_child_at_index(self, index):
        return self.children[index]

    def get_state_set(self):
        return SimpleNamespace(contains=lambda state: self.showing)

    def get_name(self):
        return "Trip notes"


class PageText(unittest.TestCase):
    def test_embedded_children_are_read_in_place(self):
        link = Node("link", "the timetable")
        paragraph = Node("paragraph", "Ferry at nine, see ￼.", [link])
        heading = Node("heading", "Trip notes")
        document = Node("document web", "￼￼", [heading, paragraph])
        window = Node("frame", "", [Node("document web", "old tab", showing=False), document])
        fake = SimpleNamespace(
            StateType=SimpleNamespace(SHOWING="showing"),
            Text=SimpleNamespace(get_character_count=lambda node: len(node.text),
                                 get_text=lambda node, start, end: node.text[start:end]),
            Document=SimpleNamespace(get_document_attribute_value=lambda node, key: "https://example.org/trip"
                                     if key == "DocURL" else ""))
        with mock.patch.object(_atspi_web, "_load", return_value=fake), mock.patch.object(_atspi, "_load", return_value=fake), \
                mock.patch.object(_atspi_web, "_find_window", return_value=(None, window)):
            page = _atspi_web.page_text(1, "Trip notes", 1000)
        self.assertEqual(page["url"], "https://example.org/trip")
        self.assertEqual(page["text"], "Trip notes\n\nFerry at nine, see the timetable.")
        with mock.patch.object(_atspi_web, "_load", return_value=fake), mock.patch.object(_atspi, "_load", return_value=fake), \
                mock.patch.object(_atspi_web, "_find_window", return_value=(None, window)):
            self.assertTrue(_atspi_web.page_text(1, "Trip notes", 12)["truncated"])


if __name__ == "__main__":
    unittest.main()
