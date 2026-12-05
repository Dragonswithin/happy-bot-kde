"""Warming the local chat engine (src/happy_bot/engine_warmup.py): the opening request is sent once with a one-token
reply, not again while it is unchanged (the minute-by-minute time does not count), again after a change that
matters, never while a chat runs, and an engine setting change asks for a fresh warm-up. The engine, the model
and the chat code are fakes; nothing reaches a real engine."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import ask_stream, engine_warmup, local_chat  # noqa: E402
from happy_bot.agent_loop import system_prompt  # noqa: E402
from happy_bot.conversation import Message  # noqa: E402

MODEL = {"provider": "openai_compatible", "base_url": "http://127.0.0.1:43210/v1", "model": "qwen", "thinking": "",
         "max_reply_tokens": 0, "context_window": 65536}


def opening(minute: str = "12:11", instructions: str = "Be brief.") -> tuple[list, list]:
    messages = [Message("system", system_prompt(instructions=instructions)), Message("user", "Hello")]
    now = datetime.fromisoformat(f"2026-11-29T{minute}:00+00:00")
    return ask_stream._with_request_time(messages, now), [{"name": "change_panel"}, {"name": "run_command"}]


class FakeProvider:
    sent: list = []

    def __init__(self, model):
        self.model = model

    def stream(self, messages, specs, cancel):
        FakeProvider.sent.append((self.model, messages, specs))
        yield SimpleNamespace(kind="done")


class WarmupTests(unittest.TestCase):
    def setUp(self):
        FakeProvider.sent = []
        self.busy = False
        self.server = SimpleNamespace(settings={"agent": {}, "models": {"local": MODEL}},
                                      conversations=SimpleNamespace(busy=lambda: self.busy))
        self.warmup = engine_warmup.Warmup(self.server)
        self.request = opening()
        for patcher in (mock.patch.object(engine_warmup.Warmup, "target", return_value=("local", MODEL, "http://127.0.0.1:43210")),
                        mock.patch.object(local_chat, "answering", return_value=True),
                        mock.patch("happy_bot.ask_stream.opening_request", side_effect=lambda server, name: self.request),
                        mock.patch("happy_bot.providers.create_provider", side_effect=FakeProvider)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_opening_is_sent_once_with_a_one_token_reply(self):
        self.assertIn("read Happy Bot's instructions and tools for local", self.warmup.warm_once())
        model, messages, specs = FakeProvider.sent[0]
        self.assertEqual(model["max_reply_tokens"], 1)
        self.assertEqual((messages, specs), self.request)
        self.request = opening(minute="12:14")  # only the time changed: the engine can still reuse what it read
        self.assertEqual(self.warmup.warm_once(), "")
        self.request = opening(instructions="Be very brief.")  # the instructions changed: read again
        self.assertTrue(self.warmup.warm_once())
        self.assertEqual(len(FakeProvider.sent), 2)

    def test_a_running_chat_is_never_delayed(self):
        self.busy = True
        self.assertEqual(self.warmup.warm_once(), "busy")
        self.assertEqual(FakeProvider.sent, [])

    def test_the_fingerprint_follows_what_the_engine_can_reuse(self):
        messages, specs = opening()
        base = engine_warmup.fingerprint("local", MODEL, messages, specs)
        self.assertEqual(engine_warmup.fingerprint("local", MODEL, opening(minute="23:59")[0], specs), base)
        self.assertNotEqual(engine_warmup.fingerprint("local", {**MODEL, "thinking": "none"}, messages, specs), base)
        self.assertNotEqual(engine_warmup.fingerprint("local", MODEL, messages, specs[:1]), base)

    def test_the_clock_changes_only_the_outgoing_request(self):
        earlier = Message("user", "Earlier question")
        latest = Message("user", "Is tomorrow a weekday?", context="Calendar")
        history = [Message("system", system_prompt()), earlier, Message("assistant", "Earlier reply"), latest]
        evening = ask_stream._with_request_time(history, datetime(2026, 11, 29, 23, 59, tzinfo=timezone.utc))
        morning = ask_stream._with_request_time(history, datetime(2026, 11, 30, 0, 1, tzinfo=timezone.utc))
        self.assertEqual(evening[:-1], morning[:-1])
        self.assertIn("Sunday, 29 November 2026, 23:59 UTC", evening[-1].text)
        self.assertIn("Monday, 30 November 2026, 00:01 UTC", morning[-1].text)
        self.assertTrue(morning[-1].text.startswith(latest.text + "\n\n"))
        self.assertEqual(morning[-1].context, latest.context)
        self.assertIs(history[-1], latest)

    def test_an_engine_setting_change_asks_for_a_fresh_warm_up(self):
        from happy_bot import local_engine
        warmup = SimpleNamespace(last="old", request=mock.Mock())
        daemon = SimpleNamespace(settings={"models": {}}, unit_dir=Path("/nowhere"), engine_warmup=warmup)
        with mock.patch.object(local_chat, "endpoint", return_value="http://127.0.0.1:43210"), \
                mock.patch.object(local_chat, "engine_settings", return_value={"context": 32768, "keep_alive": "5m", "memory_saver": False}), \
                mock.patch.object(local_chat, "pause", return_value=True), \
                mock.patch.object(local_chat, "write_engine"), \
                mock.patch.object(local_chat, "answering", return_value=True):
            local_engine.apply(daemon, keep_alive="1h")
        self.assertEqual(warmup.last, "")
        warmup.request.assert_called_once()


if __name__ == "__main__":
    unittest.main()
