"""The managed starter uses a disposable user unit in these tests."""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import isolation
from happy_bot import local_chat, local_engine


class LocalChatTests(unittest.TestCase):
    def test_port_and_model_store_survive_retry_and_last_removal_stops_engine(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            units = root / "units"
            with (
                patch.object(local_chat, "_systemctl") as ctl,
                patch.object(local_chat, "urlopen", side_effect=lambda *a, **kw: BytesIO(b'{"version":"1"}')),
            ):
                url = local_chat.engine_service(units, "/opt/model engine/ollama", root / "data")
                unit = units / local_chat.UNIT
                content = unit.read_text()
                self.assertIn('ExecStart="/opt/model engine/ollama" serve', content)
                self.assertIn("Environment=OLLAMA_NO_CLOUD=1", content)
                self.assertIn("Environment=OLLAMA_CONTEXT_LENGTH=24576", content)
                self.assertIn("Environment=OLLAMA_NUM_PARALLEL=1", content)
                self.assertIn(url.removeprefix("http://"), content)
                self.assertEqual(local_chat.engine_service(units, "/opt/model engine/ollama", root / "data"), url)
                models = {"chat": {"base_url": url + "/v1"}}
                ctl.reset_mock()
                local_chat.stop_if_unused(units, models, models)
                ctl.assert_not_called()
                local_chat.stop_if_unused(units, models, {})
                ctl.assert_called_once_with("disable", "--now", local_chat.UNIT)
                unit.write_text("[Unit]\nDescription=Other\n")
                with self.assertRaisesRegex(local_chat.SetupError, "different service"):
                    local_chat.engine_service(units, "/another/ollama", root / "data")

    def test_pull_needs_explicit_success_and_honors_stop(self):
        for body, cancelled, reason in (
            (b'{"status":"pulling"}\n', False, "ended early"),
            (b'{"error":"offline"}\n', False, "offline"),
            (b'{"status":"success"}\n', True, "stopped"),
        ):
            with (
                patch.object(local_chat, "urlopen", return_value=BytesIO(body)),
                self.assertRaisesRegex(local_chat.SetupError, reason),
            ):
                local_chat.pull("http://127.0.0.1:80", "demo", lambda *args: None, lambda: cancelled)

    def test_alternative_must_still_fit_when_download_is_requested(self):
        job = local_chat.StarterJob()
        server = SimpleNamespace(settings={"agent": {"local_only": False}}, runtime_dir=None, manage_units=True)
        choices = [{"model": "recommended"}, {"model": "alternative"}]
        with patch.object(local_chat.setup_options, "options", return_value={"fitting_models": choices}), \
                patch.object(local_chat.threading.Thread, "start") as start:
            self.assertEqual(job.start(server, "alternative")["model"], "alternative")
            start.assert_called_once()
            choices.pop()
            with self.assertRaisesRegex(local_chat.SetupError, "no longer suggested"):
                job.start(server, "alternative")

    def test_stop_or_privacy_prevents_model_save(self):
        job = local_chat.StarterJob()
        with TemporaryDirectory() as tmp:
            srv = SimpleNamespace(unit_dir=Path(tmp), settings={"agent": {"local_only": False}})

            def use(server, body, before_save, runtime_context):
                self.assertEqual(runtime_context, local_chat.CONTEXT_WINDOW)
                server.settings["agent"]["local_only"] = True
                before_save()
                self.fail("A cancelled setup tried to save the model")

            with (
                patch.object(local_chat.user_timers, "systemctl", return_value=(False, "")),
                patch.object(local_chat, "prepare_engine", return_value="/ollama"),
                patch.object(local_chat, "engine_service", return_value="http://127.0.0.1:80"),
                patch.object(local_chat, "pull"),
                # The engine is not asked for a context size: there is no engine (local_engine.py is tested apart).
                patch("happy_bot.local_engine.plan", side_effect=local_engine.EngineError("no engine")),
                patch.object(local_chat.model_setup, "use", side_effect=use),
                patch.object(local_chat, "_systemctl") as enable,
            ):
                job._run(srv, {"model": "example"}, {"amd_engine": False})
                self.assertEqual(job.status()["state"], "failed")
                enable.assert_not_called()
