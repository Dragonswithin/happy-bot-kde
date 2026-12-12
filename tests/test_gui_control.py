"""Tests for GUI control: element matching, key parsing and risk classification.

The accessibility tree and the portal belong to a live desktop session, so
these tests cover the logic around them with stand-ins: ``Snapshot`` objects
built by hand for matching and formatting, the key-combination parser, and
the GUI tools' classifiers with the window and element lookups patched,
``ui_set_text`` sending a web page's field to ``fill_form``, and ``type_text``
asking first when the keyboard focus is in a web page's field.
Native progress, status and password controls are also checked on a private
Wayland display with its own D-Bus and accessibility registry.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import accessibility, input_portal  # noqa: E402
from happy_bot.accessibility import Element, Snapshot  # noqa: E402
from happy_bot.input_portal import InputUnavailable, keysym_for_character, parse_combination  # noqa: E402
from happy_bot.tools import gui  # noqa: E402
from happy_bot.tools.registry import AssessedArguments, ToolFailure  # noqa: E402


def element(ref: str, role: str, name: str, showing: bool = True, actions: tuple = ("Press",), editable: bool = False,
            states: tuple = (), value: str = "", depth: int = 1) -> Element:
    return Element(ref, role, name, depth, showing, states, actions, editable, value)


def snapshot(*elements: Element) -> Snapshot:
    return Snapshot(pid=42, title="Doc — Editor", application="editor", elements=list(elements), truncated=False)


class ElementTests(unittest.TestCase):
    def test_lines_show_ref_role_label_value_and_flags(self) -> None:
        self.assertEqual(element("e1", "button", "Save", depth=0).line(), 'e1 button "Save"')
        field = element("e2", "text", "", editable=True, states=("focused",), value="hello", depth=2)
        self.assertEqual(field.line(), "    e2 text = 'hello' [focused, editable]")
        self.assertEqual(element("e3", "menu item", "Quit", showing=False, depth=9).line(),
                         "            e3 menu item \"Quit\" [hidden]")

    def test_matching_prefers_exact_then_prefix_then_substring_and_visible_controls(self) -> None:
        snap = snapshot(
            element("e1", "button", "Save"), element("e2", "menu item", "Save", showing=False),
            element("e3", "menu item", "Save As...", showing=False), element("e4", "button", "Don't Save"),
            element("e5", "label", "Unsaved changes", actions=()), element("e6", "text", "File name", actions=(), editable=True),
        )
        find = lambda text, actionable=False: [e.ref for e in accessibility.find_elements(snap, text, actionable)]  # noqa: E731
        self.assertEqual(find("save"), ["e1"])                       # exact, visible wins over hidden twin
        self.assertEqual(find("Save As"), ["e3"])                    # trailing dots ignored
        self.assertEqual(find("don't"), ["e4"])
        self.assertEqual(find("changes"), ["e5"])
        self.assertEqual(find("changes", True), [])                  # a label cannot be pressed
        self.assertEqual(find("file name", True), ["e6"])            # editable counts as actionable
        self.assertEqual(find("nothing like this"), [])
        self.assertEqual(snap.by_ref("e3").name, "Save As...")
        self.assertIsNone(snap.by_ref("e99"))

    def test_ref_pattern(self) -> None:
        self.assertTrue(accessibility.REF_PATTERN.match("e12"))
        for text in ("e", "12", "Edit", "e12b", "save"):
            self.assertFalse(accessibility.REF_PATTERN.match(text), text)

    def test_read_only_query_finds_visible_roles_and_values_while_action_lookup_stays_label_based(self):
        snap = snapshot(element("e1", "status bar", "Export stage", value="Writing graphics", actions=()),
                        element("e2", "progress bar", "", value="51%", actions=()),
                        element("e3", "text", "Other", value="writing draft", showing=False))
        with mock.patch.object(gui, "_target", return_value={"id": "w"}), mock.patch.object(gui, "_snapshot", return_value=snap):
            for query, ref in (("status", "e1"), ("writing", "e1"), ("51%", "e2"), ("progress bar", "e2")):
                answer = gui.ui_snapshot({"query": query})
                self.assertIn(ref, answer)
                self.assertNotIn("e3 text", answer)
                self.assertFalse(accessibility.find_elements(snap, query))
            self.assertIn("nothing to list", gui.ui_snapshot({"query": "draft"}))

    def test_progress_text_indeterminate_state_and_invalid_ranges(self):
        from happy_bot import _atspi
        node = mock.Mock()
        node.get_state_set().contains.return_value = False
        with mock.patch.object(_atspi, "_load") as load:
            value = load.return_value.Value
            value.get_text.return_value = "Page 2 of 4"
            self.assertEqual(_atspi._value(node, False, "progress bar"), "Page 2 of 4")
            value.get_text.return_value = None
            node.get_state_set().contains.return_value = True
            self.assertEqual(_atspi._value(node, False, "progress bar"), "indeterminate")
            value.get_current_value.assert_not_called()
            node.get_state_set().contains.return_value = False
            value.get_minimum_value.return_value = 0
            value.get_maximum_value.return_value = 100
            for unsupported in (-1, float("nan"), float("inf")):
                value.get_current_value.return_value = unsupported
                self.assertEqual(_atspi._value(node, False, "progress bar"), "")
            node.get_value_iface.return_value = None
            with mock.patch.object(_atspi, "_read_text", return_value=("Scanning", 8)):
                self.assertEqual(_atspi._value(node, False, "progress bar"), "Scanning")
        with mock.patch.object(_atspi, "_read_text", return_value=("Writing graphics", 16)) as read:
            self.assertEqual(_atspi._value(node, False, "status bar"), "Writing graphics")
            self.assertEqual(_atspi._value(node, True, "password text"), "")
            read.assert_called_once()


class WindowTargetTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "requires a JavaScript engine to run KWin's selection script")
    def test_named_native_dialog_can_be_read_while_another_app_has_focus(self):
        from happy_bot.tools import observe
        # KWin marks a native dialog independently of normalWindow. A normal window's similar
        # title should not outrank the requested dialog's exact caption.
        preamble = """
        const make = (id, title, app, dialog) => ({internalId:id, caption:title, resourceClass:app,
            pid:42, normalWindow:!dialog, dialog, frameGeometry:{width:10,height:10,x:0,y:0}, desktops:[]});
        const active = make('a', 'Receipts', 'Accounts', false), named = make('b', 'Synchronize', 'Editor', true);
        const windows = [active, named, make('c', 'Synchronize notes', 'Editor', false)];
        const workspace = {activeWindow:active, windowList:() => windows};
        """
        def evaluate(script):
            js = preamble + "console.log(JSON.stringify((function(){" + script + "})()))"
            return json.loads(subprocess.check_output(["node", "-e", js], text=True))
        bridge = mock.Mock()
        bridge.run.side_effect = evaluate
        def read(pid, title, *, window_id, require_title):
            return Snapshot(pid, title, "Synthetic app", [element("e1", "label", title + " content")], False, window_id)
        with mock.patch.object(gui.kwin_bridge, "shared", return_value=bridge), \
                mock.patch.object(accessibility, "take_snapshot", side_effect=read) as capture:
            self.assertIn('id b  Editor  "Synchronize"', observe.list_windows({}))
            self.assertIn("Synchronize content", gui.ui_snapshot({"window": "Synchronize"}))
            capture.assert_called_once_with(42, "Synchronize", window_id="b", require_title=True)
            self.assertIn("Synchronize content", gui.ui_snapshot({"window": "b"}))
            self.assertIn("Receipts content", gui.ui_snapshot({}))
            self.assertIn("focused window", gui.ui_snapshot({"window": "current"}))
            prior = capture.call_count
            with self.assertRaisesRegex(ToolFailure, "2 windows match") as ambiguous:
                gui.ui_snapshot({"window": "Sync"})
            self.assertIn("Ask which window to read", str(ambiguous.exception))
            self.assertIn("Synchronize notes", str(ambiguous.exception))
            self.assertNotIn("Receipts", str(ambiguous.exception))
            with self.assertRaisesRegex(ToolFailure, "no window matches 'Missing target'") as missing:
                gui.ui_snapshot({"window": "Missing target"})
            self.assertNotIn("Receipts", str(missing.exception))
            self.assertNotIn("Synchronize", str(missing.exception))
            self.assertEqual(capture.call_count, prior)

    def test_named_accessibility_lookup_refuses_an_unmatched_or_ambiguous_sibling(self):
        from happy_bot import _atspi
        app, desktop, atspi = mock.Mock(), mock.Mock(), mock.Mock()
        first, other = mock.Mock(), mock.Mock()
        app.get_name.return_value = "Editor"
        app.get_process_id.return_value = 42
        first.get_name.return_value, other.get_name.return_value = "Document", "Transfer"
        first.get_state_set.return_value.contains.return_value = True
        desktop.get_child_count.return_value = 1
        desktop.get_child_at_index.return_value = app
        atspi.get_desktop.return_value = desktop
        app.get_child_count.return_value = 2
        app.get_child_at_index.side_effect = [first, other] * 5
        self.assertEqual(_atspi._find_window(atspi, 42, "Transfer", True)[1], other)
        self.assertEqual(_atspi._find_window(atspi, 42, "Transfer — Editor", True)[1], other)
        with self.assertRaises(_atspi.WindowUnavailable):
            _atspi._find_window(atspi, 42, "Transfer - Yesterday", True)
        self.assertEqual(_atspi._find_window(atspi, 42, "")[1], first)
        first.get_name.return_value = "Transfer"
        with self.assertRaises(_atspi.WindowUnavailable):
            _atspi._find_window(atspi, 42, "Transfer", True)

    def test_lookup_waits_for_a_window_to_register_just_after_the_flag_is_turned_on(self):
        from happy_bot import _atspi
        app, desktop, atspi, window = mock.Mock(), mock.Mock(), mock.Mock(), mock.Mock()
        app.get_process_id.return_value = 42
        app.get_child_count.return_value = 1
        app.get_child_at_index.return_value = window
        window.get_name.return_value = "Save report"
        desktop.get_child_at_index.return_value = app
        desktop.get_child_count.side_effect = [0, 0, 1]
        atspi.get_desktop.return_value = desktop
        with mock.patch.object(_atspi, "_enabled_at", _atspi.time.monotonic()), \
                mock.patch.object(_atspi, "_REGISTER_POLL_SECONDS", 0):
            self.assertIs(_atspi._find_window(atspi, 42, "Save report")[1], window)
        self.assertEqual(desktop.clear_cache.call_count, 2)
        desktop.get_child_count.side_effect = None
        desktop.get_child_count.return_value = 0
        with mock.patch.object(_atspi, "REGISTER_WAIT_SECONDS", 0.05), \
                mock.patch.object(_atspi, "_enabled_at", _atspi.time.monotonic()), \
                mock.patch.object(_atspi, "_REGISTER_POLL_SECONDS", 0.01):
            with self.assertRaisesRegex(_atspi.WindowUnavailable, "does not publish"):
                _atspi._find_window(atspi, 42, "Save report")
        with self.assertRaises(_atspi.WindowUnavailable):  # long after the flag was turned on: no wait
            _atspi._find_window(atspi, 42, "Save report")

    def test_control_refs_must_belong_to_the_selected_window_of_the_process(self):
        snapshot = Snapshot(42, "Other", "Editor", [element("e1", "entry", "Label")], False, "b")
        args = {"window": "a", "element": "e1"}
        with mock.patch.object(gui, "_target", return_value={"id": "a", "pid": 42, "title": "First"}), \
                mock.patch.object(accessibility, "last_snapshot", return_value=snapshot), \
                mock.patch.object(accessibility, "get_text", return_value="correct value") as read, \
                mock.patch.object(accessibility, "set_text") as write:
            with self.assertRaisesRegex(ToolFailure, "Call ui_snapshot again"):
                gui.ui_get_text(args)
            with self.assertRaisesRegex(ToolFailure, "Call ui_snapshot again"):
                gui.ui_set_text({**args, "text": "change"})
            read.assert_not_called()
            write.assert_not_called()
            snapshot.window_id = "a"
            self.assertEqual(gui.ui_get_text(args), "correct value")


def _show_native_window(toolkit):
    if toolkit == "gtk":
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        window = Gtk.Window(title="Export")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        window.add(box)
        status = Gtk.Statusbar()
        status.push(status.get_context_id("export"), "Writing graphics")
        box.add(status)
        label = Gtk.Label(label="Checking colors")
        label.get_accessible().set_name("Current stage")
        box.add(label)
        box.add(Gtk.Label(label="Output folder"))
        window.show_all()
        Gtk.main()
    else:
        from PySide6.QtWidgets import QApplication, QLineEdit, QProgressBar, QVBoxLayout, QWidget
        app = QApplication([])
        window = QWidget()
        window.setWindowTitle("Export")
        layout = QVBoxLayout(window)
        for name, maximum, current in (("", 30, 15), ("Reading pages", 30, 16), ("Waiting", 0, 0)):
            bar = QProgressBar()
            bar.setAccessibleName(name)
            bar.setRange(10 if maximum else 0, maximum)
            bar.setValue(current)
            layout.addWidget(bar)
        password = QLineEdit()
        password.setAccessibleName("Access code")
        password.setEchoMode(QLineEdit.Password)
        password.setText("synthetic-password")
        layout.addWidget(password)
        window.show()
        sys.exit(app.exec())


def _read_native_snapshots(registry):
    from happy_bot import _atspi
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        directory = runtime / key
        directory.mkdir(mode=0o700)
        os.environ[key] = str(directory)
    os.environ.update(GSETTINGS_BACKEND="memory", KWIN_COMPOSE="Q", QT_LINUX_ACCESSIBILITY_ALWAYS_ON="1")
    _atspi.ensure_enabled()
    with ExitStack() as stack:
        def start(command):
            process = stack.enter_context(subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            stack.callback(process.terminate)
            return process

        start([registry])
        start(["kwin_wayland", "--virtual", "--socket", "test-wayland", "--no-lockscreen"])
        for _ in range(100):
            if (runtime / "test-wayland").exists():
                break
            time.sleep(.05)
        os.environ.update(WAYLAND_DISPLAY="test-wayland", QT_QPA_PLATFORM="wayland", GDK_BACKEND="wayland")
        findings = {}
        for toolkit in ("gtk", "qt"):
            process = start([sys.executable, __file__, "--show-native", toolkit])
            for _ in range(100):
                try:
                    snap = _atspi.take_snapshot(process.pid, "Export")
                    if any(e.role in ("progress bar", "status bar") for e in snap.elements):
                        break
                except _atspi.WindowUnavailable:
                    pass
                time.sleep(.05)
            else:
                raise AssertionError(f"{toolkit} window did not publish its controls")
            findings[toolkit] = [e.line().strip() for e in snap.elements]
            if toolkit == "qt":
                field = next(e for e in snap.elements if e.role == "password text")
                try:
                    _atspi.get_text(field, 200)
                except _atspi.AccessibilityUnavailable as error:
                    findings["password_read"] = str(error)
        print(json.dumps(findings))


class NativeAccessibilityTests(unittest.TestCase):
    def test_read_status_progress_and_password_from_real_gtk_and_qt_windows(self):
        registry = next((p for p in (Path("/usr/libexec/at-spi2-registryd"), Path("/usr/lib/at-spi2-registryd"))
                         if p.exists()), None)
        if not registry or not shutil.which("kwin_wayland"):
            self.skipTest("requires KWin and the AT-SPI registry")
        try:
            import gi
            gi.require_version("Gtk", "3.0")
            gi.require_version("Atspi", "2.0")
            from PySide6 import QtWidgets  # noqa: F401
        except (ImportError, ValueError) as error:
            self.skipTest(str(error))
        session = Path(__file__).resolve().parents[1] / "scripts/test_session.sh"
        result = subprocess.run([session, sys.executable, __file__, "--read-native", registry], timeout=40,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        findings = json.loads(result.stdout)
        gtk = "\n".join(findings["gtk"])
        self.assertIn('status bar "Writing graphics"', gtk)
        self.assertIn('label "Current stage" = \'Checking colors\'', gtk)
        self.assertEqual(gtk.count("Output folder"), 1)
        qt = "\n".join(findings["qt"])
        self.assertIn("progress bar = '25%'", qt)
        self.assertIn('progress bar "Reading pages" = \'30%\'', qt)
        self.assertIn('progress bar "Waiting" = \'indeterminate\'', qt)
        self.assertIn('password text "Access code"', qt)
        self.assertNotIn("synthetic-password", qt)
        self.assertNotIn("●", qt)
        self.assertEqual(findings["password_read"], "Password contents are private.")

class AccessibilityWorkerTests(unittest.TestCase):
    def test_worker_loss_invalidates_cached_refs_and_next_request_starts_a_new_worker(self):
        self.assertIsNone(accessibility.last_snapshot(0))
        accessibility._process.kill()
        accessibility._process.join()
        self.assertIsNone(accessibility.last_snapshot(0))
        self.assertIsNone(accessibility.last_snapshot(0))

    def test_failed_init_never_calls_native_methods(self):
        from happy_bot import _atspi
        try:
            import gi
            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi
        except (ImportError, ValueError):
            self.skipTest("AT-SPI bindings unavailable")
        with mock.patch.object(_atspi, "_atspi", None), mock.patch.object(Atspi, "init", return_value=2), \
                mock.patch.object(Atspi, "get_desktop") as desktop:
            with self.assertRaisesRegex(_atspi.WorkerStale, "code 2"):
                _atspi.take_snapshot(1, "")
            desktop.assert_not_called()

    def test_reconnect_retries_snapshot_restarting_only_a_confirmed_broken_bus(self):
        a = accessibility
        down = a._atspi.BusUnavailable("refused")
        for probe_failed in (True, False):
            sequence = [down] + ([down] if probe_failed else []) + [None, snapshot()]
            with mock.patch.object(a, "_exchange", side_effect=sequence) as exchange, \
                    mock.patch.object(a, "_reset_worker"), mock.patch.object(a, "_last_restart", float("-inf")), \
                    mock.patch.object(a.subprocess, "run") as systemctl:
                self.assertEqual(a.take_snapshot(42, "test").pid, 42)
                self.assertEqual(exchange.call_args_list[-1], mock.call("snapshot", 42, "test", "", False))
                self.assertEqual(systemctl.call_count, int(probe_failed))
                if probe_failed:
                    self.assertEqual(systemctl.call_args.args[0], ["systemctl", "--user", "restart", "at-spi-dbus-bus.service"])

    def test_persistent_failure_is_rate_limited_and_app_errors_do_not_restart_bus(self):
        a = accessibility
        with mock.patch.object(a, "_exchange", side_effect=a._atspi.BusUnavailable("refused")), \
                mock.patch.object(a, "_reset_worker"), mock.patch.object(a, "_last_restart", a.time.monotonic()), \
                mock.patch.object(a.subprocess, "run") as systemctl:
            with self.assertRaisesRegex(a.AccessibilityUnavailable, "recent restart"):
                a.take_snapshot(1, "test")
            systemctl.assert_not_called()
        with mock.patch.object(a, "_exchange", side_effect=a._atspi.WindowUnavailable("no window")), \
                mock.patch.object(a, "_recover") as recover:
            with self.assertRaisesRegex(a.AccessibilityUnavailable, "no window"):
                a.take_snapshot(1, "test")
            recover.assert_not_called()

    def test_lost_action_reply_recovers_connection_without_repeating_action(self):
        a = accessibility
        with mock.patch.object(a, "_exchange", side_effect=[a._atspi.WorkerStale("EOF"), None]) as exchange, \
                mock.patch.object(a, "_reset_worker"), mock.patch.object(a.subprocess, "run") as systemctl:
            with self.assertRaisesRegex(a.AccessibilityUnavailable, "fresh snapshot"):
                a.press(element("e1", "button", "OK"))
            self.assertEqual([c.args[0] for c in exchange.call_args_list], ["press", "probe"])
            systemctl.assert_not_called()


class KeyParsingTests(unittest.TestCase):
    def test_combinations(self) -> None:
        ctrl, shift, alt = 0xFFE3, 0xFFE1, 0xFFE9
        cases = {
            "ctrl+s": ([ctrl], ord("s")), "Ctrl+S": ([ctrl], ord("s")), "ctrl + shift + s": ([ctrl, shift], ord("s")),
            "Return": ([], 0xFF0D), "enter": ([], 0xFF0D), "alt+F4": ([alt], 0xFFC1), "F1": ([], 0xFFBE),
            "shift+Tab": ([shift], 0xFF09), "Escape": ([], 0xFF1B), "ctrl++": ([ctrl], ord("+")), "+": ([], ord("+")),
            "a": ([], ord("a")), "A": ([], ord("A")), "ctrl+Delete": ([ctrl], 0xFFFF), "space": ([], 0x20),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_combination(text), expected)

    def test_bad_combinations(self) -> None:
        for text in ("", "hyper+s", "ctrl+nosuchkey", "   "):
            with self.subTest(text=text), self.assertRaises(InputUnavailable):
                parse_combination(text)

    def test_characters_map_to_keysyms(self) -> None:
        self.assertEqual([keysym_for_character(c) for c in "aZ ~é"], [0x61, 0x5A, 0x20, 0x7E, 0xE9])
        self.assertEqual(keysym_for_character("€"), 0x010020AC)
        self.assertEqual(keysym_for_character("\n"), 0xFF0D)
        self.assertEqual(keysym_for_character("\t"), 0xFF09)

    def test_declined_consent_is_reported(self) -> None:
        portal = input_portal.KeyboardPortal(Path("/nonexistent/token"))
        with mock.patch.object(portal, "start", side_effect=InputUnavailable("you declined")):
            with self.assertRaisesRegex(InputUnavailable, "declined"):
                portal.press_keys("Return")


class WebPageFieldTests(unittest.TestCase):
    def set_text(self, app: str, in_page: bool):
        field = element("e4", "entry", "Name", editable=True)
        with mock.patch.object(gui, "_resolve", return_value=({"id": "w9", "app": app}, field)), \
                mock.patch.object(accessibility, "in_web_page", return_value=in_page) as asked, \
                mock.patch.object(accessibility, "set_text") as write:
            try:
                reply = gui.ui_set_text({"element": "e4", "text": "Mira"})
            except ToolFailure as refusal:
                reply = f"refused: {refusal}"
        return reply, asked.called, write.called

    def test_a_page_field_in_a_browser_is_sent_to_fill_form_and_nothing_is_set(self) -> None:
        for app in ("firefox", "org.mozilla.firefox", "chromium-browser", "brave-browser"):
            with self.subTest(app=app):
                reply, _, wrote = self.set_text(app, in_page=True)
                self.assertEqual(reply, "refused: " + gui.WEB_FIELD.format(ref="e4"))
                self.assertIn("fill_form", reply)
                self.assertFalse(wrote)

    def test_the_browsers_own_fields_and_other_applications_are_set_as_before(self) -> None:
        reply, _, wrote = self.set_text("firefox", in_page=False)  # the address bar
        self.assertEqual((reply, wrote), ("Set e4 (entry) in window id w9 to 4 characters of text.", True))
        # Another application's window is never asked about pages, even one built on a web view.
        reply, asked, wrote = self.set_text("org.kde.kate", in_page=True)
        self.assertEqual((reply, asked, wrote), ("Set e4 (entry) in window id w9 to 4 characters of text.", False, True))

    def test_the_description_names_fill_form_for_web_forms(self) -> None:
        tool = next(tool for tool in gui.gui_tools() if tool.name == "ui_set_text")
        self.assertIn("fill_form", tool.description)


class WebTypingTests(unittest.TestCase):
    BROWSER = {"id": "w3", "app": "org.mozilla.firefox", "pid": 77, "title": "Registration", "active": True}
    EDITOR = {"id": "w4", "app": "org.kde.kwrite", "pid": 78, "title": "Notes", "active": True}
    NAME = {"label": "Name", "role": "entry"}

    def classify(self, window, **focused):
        arguments = AssessedArguments(text="Mira", window=window["title"])
        with mock.patch.object(gui, "_target", return_value=window), \
                mock.patch.object(accessibility, "focused_page_field", **focused) as asked:
            risk, reason = gui.classify_type(arguments)
        return risk, reason, arguments.web_typing_approved, asked.called

    def type(self, window, arguments, **focused):
        typed = []
        portal = mock.Mock(type_text=typed.append)
        with mock.patch.object(gui, "_focus_target", return_value=window), \
                mock.patch.object(gui.input_portal, "shared", return_value=portal), \
                mock.patch.object(accessibility, "focused_page_field", **focused):
            try:
                reply = gui.type_text(arguments)
            except ToolFailure as refusal:
                reply = f"refused: {refusal}"
        return reply, typed

    def test_typing_into_a_page_field_asks_the_user_and_shows_the_text(self) -> None:
        risk, reason, approved, _ = self.classify(self.BROWSER, return_value=self.NAME)
        self.assertEqual((risk, approved), ("danger", True))
        self.assertIn('the field "Name" of the web page in "Registration"', reason)
        self.assertIn("Mira", reason)
        # The address bar, or anywhere else that is not a field of the page, is typed into as before.
        self.assertEqual(self.classify(self.BROWSER, return_value=None)[::2], ("change", False))
        # Another application is not asked about pages at all.
        self.assertEqual(self.classify(self.EDITOR, return_value=self.NAME), ("change", "", False, False))
        # When the focus cannot be read, the effect cannot be established, so the user is asked.
        risk, reason, approved, _ = self.classify(
            self.BROWSER, side_effect=accessibility.AccessibilityUnavailable("the bus is gone"))
        self.assertEqual((risk, approved), ("danger", True))
        self.assertIn("could not be checked", reason)

    def test_a_field_found_once_the_window_is_in_front_is_not_typed_into_unapproved(self) -> None:
        plain = AssessedArguments(text="Mira", window="Registration")
        reply, typed = self.type(self.BROWSER, plain, return_value=self.NAME)
        self.assertEqual(typed, [])
        self.assertEqual(reply, "refused: " + gui.WEB_TYPING.format(title="Registration", label="Name"))
        approved = AssessedArguments(text="Mira", window="Registration")
        approved.web_typing_approved = True
        self.assertEqual(self.type(self.BROWSER, approved, return_value=self.NAME),
                         ('Typed 4 characters into "Registration".', ["Mira"]))
        # No field in focus, or another application: typed as before.
        self.assertEqual(self.type(self.BROWSER, plain, return_value=None)[1], ["Mira"])
        self.assertEqual(self.type(self.EDITOR, plain, return_value=self.NAME)[1], ["Mira"])

    def test_a_password_field_is_never_typed_into(self) -> None:
        approved = AssessedArguments(text="hunter2", window="Registration")
        approved.web_typing_approved = True
        reply, typed = self.type(self.BROWSER, approved, return_value={"label": "Password", "role": "password text"})
        self.assertEqual(typed, [])
        self.assertIn("is a password field, which is left to the user", reply)

    def test_a_focus_that_cannot_be_read_stops_an_unapproved_call(self) -> None:
        failure = {"side_effect": accessibility.AccessibilityUnavailable("the bus is gone")}
        plain = AssessedArguments(text="Mira", window="Registration")
        reply, typed = self.type(self.BROWSER, plain, **failure)
        self.assertEqual(typed, [])
        self.assertIn("could not check where the text would go", reply)
        approved = AssessedArguments(text="Mira", window="Registration")
        approved.web_typing_approved = True
        self.assertEqual(self.type(self.BROWSER, approved, **failure)[1], ["Mira"])


class GuiRiskTests(unittest.TestCase):
    def classify_press(self, label: str) -> str:
        with mock.patch.object(gui, "_resolve", return_value=({"id": "w"}, element("e1", "button", label))):
            return gui.classify_press({"element": "e1"})[0]

    def test_destructive_labels_need_approval(self) -> None:
        for label in ("Delete", "Delete Permanently", "Remove Account", "Empty Trash", "Empty the Wastebin",
                      "Discard", "Don't Save", "Dont Save", "Close Without Saving", "Format Disk", "Uninstall",
                      "Overwrite", "Replace", "Shut Down", "Shutdown", "Restart", "Log Out", "Reset", "Clear History",
                      "Move to Trash", "Erase"):
            with self.subTest(label=label):
                self.assertEqual(self.classify_press(label), "danger")

    def test_ordinary_labels_do_not(self) -> None:
        for label in ("Save", "OK", "Cancel", "Open", "New File", "Apply", "Next", "Close", "Print", "Copy",
                      "Undelete", "Information", "Clear Search", "Back"):
            with self.subTest(label=label):
                self.assertEqual(self.classify_press(label), "change")

    def test_an_unresolvable_press_is_not_classified_as_danger(self) -> None:
        with mock.patch.object(gui, "_resolve", side_effect=ToolFailure("no such control")):
            self.assertEqual(gui.classify_press({"element": "Delete"}), ("change", ""))

    def test_keys_and_typing_depend_on_the_target_window(self) -> None:
        editor, terminal = {"app": "org.kde.kwrite", "title": "x"}, {"app": "org.kde.konsole", "title": "y"}
        with mock.patch.object(gui, "_target", return_value=editor):
            self.assertEqual(gui.classify_keys({"keys": ["ctrl+s", "Return"]})[0], "change")
            self.assertEqual(gui.classify_keys({"keys": "Delete"})[0], "change")
            self.assertEqual(gui.classify_keys({"keys": ["shift+Delete"]})[0], "danger")
            self.assertEqual(gui.classify_type({"text": "rm -rf everything\n"})[0], "change")
        with mock.patch.object(gui, "_target", return_value=terminal):
            self.assertEqual(gui.classify_keys({"keys": ["Return"]})[0], "danger")
            self.assertEqual(gui.classify_keys({"keys": ["ctrl+shift+t"]})[0], "change")
            self.assertEqual(gui.classify_type({"text": "ls -la"})[0], "change")
            self.assertEqual(gui.classify_type({"text": "rm notes.txt"})[0], "danger")
            self.assertEqual(gui.classify_type({"text": "ls\n"})[0], "danger")

    def test_window_change_notes(self) -> None:
        before = [{"id": "{a}", "title": "Untitled — KWrite"}]
        after = [{"id": "{a}", "title": "Untitled * — KWrite"}, {"id": "{b}", "title": "Save File — KWrite"}]
        with mock.patch.object(gui.windows, "windows_of_process", return_value=after):
            note = gui._window_changes(1, before)
        self.assertIn('Opened window "Save File — KWrite", id {b}.', note)
        self.assertIn('Window id {a} is now titled "Untitled * — KWrite".', note)
        with mock.patch.object(gui.windows, "windows_of_process", return_value=[]):
            self.assertEqual(gui._window_changes(1, before), 'Closed window "Untitled — KWrite".')
        with mock.patch.object(gui.windows, "windows_of_process", return_value=before):
            self.assertEqual(gui._window_changes(1, before), "")

    def test_argument_validation(self) -> None:
        with mock.patch.object(gui, "_target", return_value={"pid": 1, "id": "w", "title": "t"}):
            with self.assertRaisesRegex(ToolFailure, "'element' is required"):
                gui.ui_press({})
            with mock.patch.object(accessibility, "last_snapshot", return_value=None):
                with self.assertRaisesRegex(ToolFailure, "not from a current snapshot"):
                    gui.ui_press({"element": "e5"})
            with self.assertRaisesRegex(ToolFailure, "'text' is required"):
                gui.ui_set_text({"element": "e1"})
            with self.assertRaisesRegex(ToolFailure, "'keys' is required"):
                gui.press_keys({})
            with self.assertRaisesRegex(ToolFailure, "too much to type"):
                gui.type_text({"text": "x" * 6000})


if __name__ == "__main__":
    if sys.argv[1:2] == ["--show-native"]:
        _show_native_window(sys.argv[2])
    elif sys.argv[1:2] == ["--read-native"]:
        _read_native_snapshots(sys.argv[2])
    else:
        unittest.main()
