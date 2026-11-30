"""Tests for src/happy_bot/input_portal.py's portal requests, with a fake session bus.

``KeyboardPortal._request`` calls a RemoteDesktop portal method and waits for its Request object's
``Response`` signal. These check that an answer is returned, that a decline is reported, and that a
request nobody answers in time is withdrawn with ``Request.Close`` (which closes the consent dialog)
before ``InputUnavailable`` is raised. No real bus, portal or GLib loop is used.
"""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace

from happy_bot import input_portal


class FakeGLibError(Exception):
    pass


class FakeConnection:
    """Records method calls; answers each portal method with ``reply`` (None: never answers)."""

    def __init__(self, reply: tuple[int, dict] | None) -> None:
        self.reply = reply
        self.calls: list[tuple[str, str, str]] = []
        self.handler = None

    def get_unique_name(self) -> str:
        return ":1.42"

    def signal_subscribe(self, sender, interface, member, path, arg0, flags, handler) -> int:
        self.handler = (path, handler)
        return 7

    def signal_unsubscribe(self, subscription: int) -> None:
        self.handler = None

    def call_sync(self, name, path, interface, method, parameters, reply_type, flags, timeout, cancellable):
        self.calls.append((path, interface, method))
        if interface == input_portal.INTERFACE and self.reply is not None and self.handler:
            request_path, handler = self.handler
            handler(self, name, request_path, "org.freedesktop.portal.Request", "Response",
                    SimpleNamespace(unpack=lambda: self.reply))


def portal(reply: tuple[int, dict] | None) -> tuple[input_portal.KeyboardPortal, FakeConnection]:
    keyboard = input_portal.KeyboardPortal(Path("/nonexistent/token"))
    connection = FakeConnection(reply)
    keyboard._connection = connection
    keyboard._gio = SimpleNamespace(DBusSignalFlags=SimpleNamespace(NONE=0), DBusCallFlags=SimpleNamespace(NONE=0))
    keyboard._glib = SimpleNamespace(Variant=lambda signature, value: (signature, value), Error=FakeGLibError)
    return keyboard, connection


class RequestTests(unittest.TestCase):
    def test_an_answer_is_returned_and_a_decline_reported(self) -> None:
        keyboard, _ = portal((0, {"devices": 1}))
        self.assertEqual(keyboard._request("Start", "(osa{sv})", ("/s", ""), {}, 1.0), {"devices": 1})
        keyboard, _ = portal((1, {}))
        with self.assertRaisesRegex(input_portal.InputUnavailable, "declined"):
            keyboard._request("Start", "(osa{sv})", ("/s", ""), {}, 1.0)

    def test_an_unanswered_request_is_withdrawn_so_its_dialog_closes(self) -> None:
        keyboard, connection = portal(None)
        with self.assertRaisesRegex(input_portal.InputUnavailable, "did not answer"):
            keyboard._request("Start", "(osa{sv})", ("/s", ""), {}, 0.01)
        path, interface, method = connection.calls[-1]
        self.assertEqual((interface, method), ("org.freedesktop.portal.Request", "Close"))
        self.assertTrue(path.startswith(f"{input_portal.PORTAL_PATH}/request/1_42/happybot"))
        self.assertIsNone(connection.handler)  # the Response subscription is dropped too


if __name__ == "__main__":
    unittest.main()
