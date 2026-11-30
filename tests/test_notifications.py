"""Tests for "what did I miss?": the notification record, its watcher and tools, and phone replies.

``NotificationLog`` (notification_log.py) keeps what Plasma's history would keep (hidden apps and services,
transient and low-priority notifications left out), updates a replaced notification in place, notes
dismissals and the screen's lock, and survives a restart through its 0600 runtime file. The watcher
(notification_watcher.py) takes calls only from the current notification server and refuses to press a
button whose notification is gone. The tools (tools/notifications.py) choose the away period, group by
app, press the default action or a named button (``danger`` for a risky label) and start the app when the
notification has gone. Phone notifications list their KDE Connect ids, and a reply is ``danger`` and goes
through ``sendReply``. No real bus is used: the D-Bus calls are faked.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import notification_log, notification_watcher  # noqa: E402
from happy_bot.notification_log import NotificationLog, history_rules, plain_text  # noqa: E402
from happy_bot.tools import catalog, notifications, phone  # noqa: E402
from happy_bot.tools.registry import RISK_CHANGE, RISK_DANGER, ToolFailure, ToolRegistry  # noqa: E402

NO_RULES = {"hidden": set(), "low_priority": False}


class Clock:
    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now


class LogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.clock = Clock()
        self.rules = dict(NO_RULES)
        self.log = NotificationLog(self.folder / "notifications.json", self.clock, lambda: self.rules)

    def test_plasma_history_rules_are_read_and_followed(self) -> None:
        rc = self.folder / "plasmanotifyrc"
        rc.write_text("[Applications][org.telegram.desktop]\nSeen=true\nShowInHistory=false\n\n"
                      "[Services][kdeconnect]\nShowInHistory=false\n\n[Notifications]\nLowPriorityHistory=true\n")
        rules = history_rules(rc)
        self.assertEqual(rules, {"hidden": {("Applications", "org.telegram.desktop"), ("Services", "kdeconnect")},
                                 "low_priority": True})
        self.rules = {**rules, "low_priority": False}
        self.log.received(":1.5", 1, "Telegram", "Sam", "hi", [], {"desktop-entry": "org.telegram.desktop"})
        self.log.received(":1.5", 2, "KDE Connect", "Pixel", "sms", [], {"x-kde-appname": "kdeconnect"})
        self.log.received(":1.5", 3, "Volume", "50%", "", [], {"transient": True})
        self.log.received(":1.5", 4, "Updates", "Quiet", "", [], {"urgency": 0})
        self.log.received(":1.5", 5, "Thunderbird", "New mail", "<b>Lunch</b> &amp; more<br/>Sam", [],
                          {"desktop-entry": "org.mozilla.Thunderbird"})
        kept = self.log.entries()
        self.assertEqual([entry["app"] for entry in kept], ["Thunderbird"])
        self.assertEqual(kept[0]["body"], "Lunch & more\nSam")
        self.assertEqual(kept[0]["desktop_entry"], "org.mozilla.Thunderbird")

    def test_replaced_closed_locked_and_kept_across_a_restart(self) -> None:
        self.log.received(":1.5", 7, "Dolphin", "Copying", "1 of 3", ["default", "Open", "cancel", "Cancel"], {})
        self.log.received(":1.5", 7, "Dolphin", "Copying", "3 of 3", ["default", "Open"], {})
        self.log.received(":1.9", 7, "Dolphin", "Other server", "", [], {})  # plasmashell restarted: a new entry
        self.log.closed(":1.5", 7)
        self.log.screen_locked(True)
        entries = self.log.entries()
        self.assertEqual([(entry["id"], entry["body"], entry["closed"]) for entry in entries],
                         [("n1", "3 of 3", True), ("n2", "", False)])
        self.assertEqual(entries[0]["actions"], [["default", "Open"]])
        self.assertEqual(os.stat(self.log.path).st_mode & 0o777, 0o600)
        again = NotificationLog(self.log.path, self.clock, lambda: self.rules)
        self.assertEqual(again.find("n2")["summary"], "Other server")
        self.assertEqual(again.away_period(), (self.clock.now, None))
        again.received(":1.9", 8, "Kate", "Saved", "", [], {})
        self.assertEqual(again.entries()[-1]["id"], "n3")

    def test_old_entries_are_dropped(self) -> None:
        self.log.received(":1.5", 1, "Old", "old", "", [], {})
        self.clock.now += notification_log.MAX_AGE_SECONDS + 10
        self.log.received(":1.5", 2, "New", "new", "", [], {})
        self.assertEqual([entry["app"] for entry in self.log.entries()], ["New"])

    def test_plain_text_keeps_lines(self) -> None:
        self.assertEqual(plain_text('<a href="x">Link</a><br>next &lt;3'), "Link\nnext <3")


class WatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.log = NotificationLog(Path(tempfile.mkdtemp()) / "n.json", rules=lambda: NO_RULES)
        self.watcher = notification_watcher.NotificationWatcher(self.log)
        self.watcher.owner = ":1.5"

    def call(self, sender: str, method: str, values: tuple) -> mock.Mock:
        invocation = mock.Mock()
        parameters = mock.Mock()
        parameters.unpack.return_value = values
        self.watcher._on_call(None, sender, "/NotificationWatcher", "org.kde.NotificationWatcher", method,
                              parameters, invocation)
        return invocation

    def test_only_the_notification_server_is_heard(self) -> None:
        refused = self.call(":1.66", "Notify", (1, "Spoof", 0, "", "fake", "", [], {}, -1))
        refused.return_dbus_error.assert_called_once()
        self.assertEqual(self.log.entries(), [])
        self.call(":1.5", "Notify", (3, "Kate", 0, "", "Saved", "", ["default", "Open"], {}, -1)).return_value.assert_called_once()
        self.call(":1.5", "CloseNotification", (3,))
        self.assertTrue(self.log.entries()[0]["closed"])

    def test_a_gone_notification_cannot_be_pressed(self) -> None:
        with self.assertRaisesRegex(notification_watcher.WatcherError, "no longer there"):
            self.watcher.press({"closed": True, "owner": ":1.5", "server_id": 1}, "default")
        with self.assertRaisesRegex(notification_watcher.WatcherError, "desktop restarted"):
            self.watcher.press({"closed": False, "owner": ":1.4", "server_id": 1}, "default")


class ToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = Clock()
        self.log = NotificationLog(Path(tempfile.mkdtemp()) / "n.json", self.clock, lambda: NO_RULES)
        notification_log.set_current(self.log)
        self.addCleanup(notification_log.set_current, None)
        self.pressed: list[tuple[str, str]] = []

        def press(entry, key):
            if entry["closed"]:
                raise notification_watcher.WatcherError("that notification is no longer there to press")
            self.pressed.append((entry["id"], key))

        patcher = mock.patch.object(notifications.notification_watcher, "press", side_effect=press)
        patcher.start()
        self.addCleanup(patcher.stop)

    def add(self, minutes_ago: float, app: str, summary: str, actions=(), closed=False, entry="") -> None:
        real = self.clock.now
        self.clock.now = real - minutes_ago * 60
        server_id = len(self.log.entries()) + 1
        self.log.received(":1.5", server_id, app, summary, "", list(actions), {"desktop-entry": entry} if entry else {})
        if closed:
            self.log.closed(":1.5", server_id)
        self.clock.now = real

    def test_what_did_i_miss_uses_the_last_lock_and_groups_by_app(self) -> None:
        self.add(90, "Kate", "Before the lock")
        self.clock.now -= 65 * 60
        self.log.screen_locked(True)
        self.clock.now += 65 * 60
        self.log.screen_locked(False)
        self.add(50, "Thunderbird", "Mail from Sam", ["default", "Open", "mark", "Mark as Read"])
        self.add(40, "Thunderbird", "Mail from Alex")
        self.add(30, "Discord", "Ping", closed=True)
        with mock.patch.object(notifications.time, "time", return_value=self.clock.now):
            answer = notifications.recent_notifications({})
        self.assertIn("Since the screen locked at", answer)
        self.assertIn("2 notifications from 1 app.", answer)
        self.assertIn("Thunderbird (2):", answer)
        self.assertIn("Mail from Sam (buttons: Mark as Read)", answer)
        self.assertNotIn("Before the lock", answer)
        self.assertIn("1 more were already dismissed", answer)
        with mock.patch.object(notifications.time, "time", return_value=self.clock.now):
            everything = notifications.recent_notifications({"hours": 2, "include_dismissed": True})
        self.assertIn("Before the lock", everything)
        self.assertIn("Ping (dismissed)", everything)

    def test_without_a_recent_lock_the_last_hour_is_used(self) -> None:
        self.add(70, "Kate", "Too old")
        self.add(10, "Kate", "Recent")
        with mock.patch.object(notifications.time, "time", return_value=self.clock.now):
            answer = notifications.recent_notifications({})
        self.assertIn("In the last 1 h", answer)
        self.assertIn("Recent", answer)
        self.assertNotIn("Too old", answer)
        with self.assertRaisesRegex(ToolFailure, "'hours'"):
            notifications.recent_notifications({"hours": 0})

    def test_opening_presses_the_default_or_a_named_button(self) -> None:
        self.add(5, "Thunderbird", "Mail", ["default", "Open", "mark", "Mark as Read", "delete", "Delete"])
        self.assertIn('Pressed "Open"', notifications.open_notification({"id": "n1"}))
        notifications.open_notification({"id": "n1", "button": "mark as read"})
        self.assertEqual(self.pressed, [("n1", "default"), ("n1", "mark")])
        with self.assertRaisesRegex(ToolFailure, "no button 'archive'"):
            notifications.open_notification({"id": "n1", "button": "archive"})
        tools = ToolRegistry(notifications.notification_tools())
        self.assertEqual(tools.assess("open_notification", {"id": "n1", "button": "Delete"})[0], RISK_DANGER)
        self.assertEqual(tools.assess("open_notification", {"id": "n1"})[0], RISK_CHANGE)
        self.assertEqual(tools.assess("open_notification", {"id": "n99"})[0], RISK_CHANGE)

    def test_a_gone_notification_opens_its_app(self) -> None:
        self.add(5, "Dolphin", "Copied", ["default", "Open"], closed=True, entry="org.kde.dolphin")
        with mock.patch.object(notifications, "launch_application", return_value="Started Dolphin.") as launch:
            self.assertIn("its app was started", notifications.open_notification({"id": "n1"}))
        launch.assert_called_once_with({"name": "org.kde.dolphin"})
        self.add(5, "Tool", "No app", closed=True)
        with self.assertRaisesRegex(ToolFailure, "nothing to open"):
            notifications.open_notification({"id": "n2"})

    def test_tools_only_while_following_and_switchable_off(self) -> None:
        names = {tool.name for tool in catalog.builtin_tools({})}
        self.assertLessEqual({"recent_notifications", "open_notification"}, names)
        off = {tool.name for tool in catalog.builtin_tools({"disabled_tool_groups": ["notifications"]})}
        self.assertNotIn("recent_notifications", off)
        notification_log.set_current(None)
        self.assertEqual(notifications.notification_tools(), [])


class PhoneReplyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.calls: list[tuple] = []
        base = "/modules/kdeconnect/devices/aaaa/notifications"
        items = {f"{base}/n1": {"appName": "Signal", "title": "Sam", "text": "Lunch?", "replyId": "r-1"},
                 f"{base}/n2": {"appName": "Weather", "title": "Rain", "text": "", "ticker": "Rain at 3", "replyId": ""}}

        def call(service, path, interface, method, signature="", arguments=()):
            self.calls.append((path, method, arguments))
            return (["n1", "n2"],) if method == "activeNotifications" else ()

        def properties(service, path, interface):
            return items[path]

        for patcher in (mock.patch.object(phone, "choose_device", return_value={"id": "aaaa", "name": "Pixel"}),
                        mock.patch.object(phone.session_dbus, "call", side_effect=call),
                        mock.patch.object(phone.session_dbus, "properties", side_effect=properties)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_notifications_list_ids_and_a_reply_is_sent_after_approval(self) -> None:
        listed = phone.phone_notifications({})
        self.assertIn("[n1] Signal: Sam: Lunch? (can reply)", listed)
        self.assertIn("[n2] Weather: Rain: Rain at 3", listed)
        tool = next(tool for tool in phone.phone_tools() if tool.name == "reply_to_phone_notification")
        risk, _summary, detail = ToolRegistry([tool]).assess(tool.name, {"id": "n1", "message": "Yes, noon"})
        self.assertEqual(risk, RISK_DANGER)
        self.assertIn("Yes, noon", detail)
        self.assertIn("Replied to Signal", phone.reply_to_phone_notification({"id": "n1", "message": "Yes, noon"}))
        self.assertEqual(self.calls[-1], ("/modules/kdeconnect/devices/aaaa/notifications", "sendReply", ("r-1", "Yes, noon")))
        with self.assertRaisesRegex(ToolFailure, "cannot be answered"):
            phone.reply_to_phone_notification({"id": "n2", "message": "ok"})
        with self.assertRaisesRegex(ToolFailure, "no notification 'n9'"):
            phone.reply_to_phone_notification({"id": "n9", "message": "ok"})


if __name__ == "__main__":
    unittest.main()
