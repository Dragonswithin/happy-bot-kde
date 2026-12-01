"""Tests for src/happy_bot/chat_view.py and its use by ``ask_stream``: no "finished" notification for a chat a
Happy Bot window shows (the maintainer, 2026-11-30: it covered the answer). A fake clock stands in for time."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from happy_bot import chat_view


class ChatViewTests(unittest.TestCase):
    def test_a_shown_chat_counts_until_it_closes_or_goes_stale(self) -> None:
        now = [100.0]
        view = chat_view.ChatView(clock=lambda: now[0])
        self.assertFalse(view.watching("abc"))
        view.report("app", "abc")
        self.assertTrue(view.watching("abc"))
        self.assertFalse(view.watching("other"))
        self.assertFalse(view.watching(""))
        view.report("panel", "")  # the panel shows nothing; the app still shows abc
        self.assertTrue(view.watching("abc"))
        now[0] += chat_view.FRESH_SECONDS + 1  # the app vanished without saying so
        self.assertFalse(view.watching("abc"))
        view.report("app", "abc")
        view.report("app", "")  # closed
        self.assertFalse(view.watching("abc"))

    def test_the_route_checks_what_it_is_told(self) -> None:
        server = SimpleNamespace(chat_view=chat_view.ChatView())
        self.assertEqual(chat_view.viewing(server, {}, {"client": "app", "conversation": "Ab3_x-9"})[0], 200)
        self.assertTrue(server.chat_view.watching("Ab3_x-9"))
        self.assertEqual(chat_view.viewing(server, {}, {"client": "phone", "conversation": "x"})[0], 400)
        self.assertEqual(chat_view.viewing(server, {}, {"client": "app", "conversation": "../x"})[0], 400)


if __name__ == "__main__":
    unittest.main()
