"""When Happy Bot's own local engine gets stuck, the chat says so and the user can restart it.

The maintainer's choice (2026-12-06): explain and offer a restart, never restart by itself. Covers
``local_chat.serves``, ``stuck`` and ``restart``, the chat stream's explanation (``ask_stream.STUCK_ENGINE``,
code ``local_engine_stuck``, the engine's own words in ``detail``) for a model on that engine only, and
``POST /models/local-engine/restart`` (``model_routes.restart_local_engine``). The engine is
``tests/fake_model_service.py`` behind a unit file written the way ``local_chat.engine_service`` writes it;
systemd is never called. The panel's card is ``tests/tst_StuckEngine.qml``.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).resolve().parent)]
import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)
from fake_model_service import FakeModelService, chunks_for  # noqa: E402

from happy_bot import ask_stream, local_chat, model_routes, user_timers  # noqa: E402
from happy_bot.daemon_http import AssistantServer  # noqa: E402

ABORTED = "prediction aborted, token repeat limit reached"
RAW = "The model service reported an error: " + ABORTED


def write_unit(unit_dir: Path, port: int, own: bool = True) -> None:
    unit_dir.mkdir(parents=True, exist_ok=True)
    (unit_dir / local_chat.UNIT).write_text(
        "[Unit]\nDescription=Happy Bot local chat\n" + ("X-HappyBot=yes\n" if own else "")
        + f"[Service]\nEnvironment=OLLAMA_HOST=127.0.0.1:{port}\nEnvironment=OLLAMA_NO_CLOUD=1\n")


class EngineTests(unittest.TestCase):
    def test_serves_only_models_on_its_own_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            units = Path(tmp)
            self.assertFalse(local_chat.serves(units, "http://127.0.0.1:5000/v1"))
            write_unit(units, 5000)
            for base in ("http://127.0.0.1:5000/v1", "http://127.0.0.1:5000/", "http://127.0.0.1:5000"):
                self.assertTrue(local_chat.serves(units, base), base)
            for base in ("http://127.0.0.1:5001/v1", "http://localhost:5000/v1", "https://model.example/v1"):
                self.assertFalse(local_chat.serves(units, base), base)
            write_unit(units, 5000, own=False)  # a unit of the same name Happy Bot did not write
            self.assertFalse(local_chat.serves(units, "http://127.0.0.1:5000/v1"))

    def test_stuck_is_the_engines_repeat_abort(self):
        self.assertTrue(local_chat.stuck(RAW))
        self.assertTrue(local_chat.stuck("Prediction aborted, Token Repeat Limit reached"))
        for other in ("The model service reported an error: out of memory", "HTTP 500", ""):
            self.assertFalse(local_chat.stuck(other), other)

    def test_restart_waits_for_the_engine_and_says_why_it_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            units = Path(tmp)
            with self.assertRaisesRegex(local_chat.SetupError, "not set up"):
                local_chat.restart(units)
            write_unit(units, 5000)
            with patch.object(user_timers, "systemctl", return_value=(True, "")) as ctl, \
                    patch.object(local_chat, "answering", return_value=True) as answering:
                local_chat.restart(units)
            ctl.assert_called_once_with("restart", local_chat.UNIT)
            answering.assert_called_once_with("http://127.0.0.1:5000", local_chat.RESTART_SECONDS)
            with patch.object(user_timers, "systemctl", return_value=(False, "Unit not loaded.")), \
                    self.assertRaisesRegex(local_chat.SetupError, "Could not restart the local chat engine. Unit not loaded."):
                local_chat.restart(units)
            with patch.object(user_timers, "systemctl", return_value=(True, "")), \
                    patch.object(local_chat, "answering", return_value=False), \
                    self.assertRaisesRegex(local_chat.SetupError, "did not answer after the restart"):
                local_chat.restart(units)


class ChatTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.engine = FakeModelService()
        self.server = AssistantServer("127.0.0.1", 0, root / "runtime", root / "config.json", root / "history")
        self.server.replace_settings({"models": {
            "local": {"provider": "openai_compatible", "base_url": self.engine.base_url, "model": "fake-model"}},
            "model_order": ["local"]})
        self.port = int(self.engine.base_url.rsplit(":", 1)[1].split("/")[0])

    def tearDown(self) -> None:
        self.server.server_close()
        self.server.shutdown_tools()
        self.engine.close()
        self._tmp.cleanup()

    def ask(self, reply) -> list[dict]:
        events: list[dict] = []
        self.engine.replies.append(reply)
        with patch.object(ask_stream.app_context, "background_note", return_value=""), \
                patch.object(ask_stream.sounds, "play"):
            ask_stream.stream_ask(self.server, {"message": "What is on my calendar?"}, events.append)
        return events

    def test_a_stuck_own_engine_is_explained_and_its_words_kept(self):
        write_unit(self.server.unit_dir, self.port)
        events = self.ask([{"error": {"message": ABORTED}}])
        error = next(event for event in events if event["type"] == "error")
        self.assertEqual(error, {"type": "error", "model": "local", "code": "local_engine_stuck",
                                 "message": ask_stream.STUCK_ENGINE, "detail": RAW})
        saved = self.server.conversations.get(events[0]["conversation_id"])
        self.assertIn(error, saved.events)  # a reopened chat shows the same card

    def test_another_service_or_another_error_keeps_the_engines_words(self):
        events = self.ask([{"error": {"message": ABORTED}}])  # no unit: a service the user runs
        self.assertEqual(next(event for event in events if event["type"] == "error"),
                         {"type": "error", "model": "local", "message": RAW})
        write_unit(self.server.unit_dir, self.port)
        events = self.ask([{"error": {"message": "out of memory"}}])
        self.assertEqual(next(event for event in events if event["type"] == "error"),
                         {"type": "error", "model": "local", "message": "The model service reported an error: out of memory"})
        self.assertEqual(self.ask(chunks_for("Nothing today."))[-1]["stop"], "answered")

    def test_the_restart_endpoint(self):
        reply = model_routes.ROUTES[("POST", "/models/local-engine/restart")]
        self.assertEqual(reply(self.server, {}, {}), (409, {"ok": False, "code": "not_set_up",
                                                            "error": "Happy Bot's local chat engine is not set up."}))
        write_unit(self.server.unit_dir, self.port)
        with patch.object(local_chat, "restart") as restart:
            self.assertEqual(reply(self.server, {}, {}), (200, {"ok": True}))
        restart.assert_called_once_with(self.server.unit_dir)
        with patch.object(local_chat, "restart", side_effect=local_chat.SetupError("It did not come back.")):
            self.assertEqual(reply(self.server, {}, {}), (502, {"ok": False, "code": "restart_failed",
                                                                "error": "It did not come back."}))


if __name__ == "__main__":
    unittest.main()
