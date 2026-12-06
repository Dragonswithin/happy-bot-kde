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

    def test_managed_upgrade_preserves_unit_and_stages_only_the_reviewed_binary(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            old = folder / "ollama-0.1.0-rocm/bin/ollama"
            new = local_chat.runtime_path(True, folder) / "bin/ollama"
            for binary in (old, new):
                binary.parent.mkdir(parents=True)
                binary.touch()
            original = local_chat._unit_text(32123, str(old), folder, {"context": 65536, "backend": "vulkan"})
            unit = folder / local_chat.UNIT
            unit.write_text(original)
            job = local_chat.StarterJob()
            server = SimpleNamespace(manage_units=True, settings={"agent": {"local_only": True}},
                                     local_chat_setup=job, unit_dir=folder)
            with patch.object(local_chat, "root", return_value=folder), patch.object(local_chat, "_systemctl") as ctl:
                self.assertFalse(local_chat.stage_engine_update(server, job.stop))
                server.settings["agent"]["local_only"] = False
                self.assertTrue(local_chat.stage_engine_update(server, job.stop))
                self.assertEqual(unit.read_text(), original.replace(str(old), str(new)))
                self.assertFalse(local_chat.stage_engine_update(server, job.stop))
                ctl.assert_called_once_with("daemon-reload")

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


class SetupSequenceTests(unittest.TestCase):
    """What a setup writes for the engine: on a new engine the suggested context and keep-loaded time, on an
    existing one the user's own keep-loaded choice; and the engine is tuned last (engine_tuning.py)."""

    def run_setup(self, existing_unit: bool, *, specialist=False, cached=False) -> tuple[list, SimpleNamespace, dict]:
        job = local_chat.StarterJob()
        calls: list = []
        with TemporaryDirectory() as tmp:
            units = Path(tmp)
            if existing_unit:
                (units / local_chat.UNIT).write_text("[Unit]\nX-HappyBot=yes\n")
            tuning = SimpleNamespace(run=lambda server: calls.append("tuned") or {
                "backend": "vulkan", "threads": 1, "cpu_threads": 32,
                "results": [{"backend": "", "threads": 16, "read_per_second": 400, "write_per_second": 11.5, "cpu_percent": 700},
                            {"backend": "vulkan", "threads": 1, "read_per_second": 405, "write_per_second": 12.2, "cpu_percent": 25}]})
            srv = SimpleNamespace(unit_dir=units, settings={"agent": {"local_only": False}}, engine_tuning=tuning)
            planned = {"recommended": 65536, "suggested_keep_alive": "1h"}

            def service(unit_dir, binary, location, context=None, keep_alive=None):
                calls.append(("service", context, keep_alive))
                return "http://127.0.0.1:80"

            def use(server, body, before_save, runtime_context):
                self.assertEqual(body["job"], "none" if specialist else "main")
                calls.append("tested")
                before_save()
                return {"ok": True, "message": "Ready."}

            with (
                patch.object(local_chat.user_timers, "systemctl", return_value=(False, "")),
                patch.object(local_chat, "prepare_engine", return_value="/ollama"),
                patch.object(local_chat, "engine_service", side_effect=service),
                patch.object(local_chat, "pull"),
                patch.object(local_chat, "acceleration", return_value=""),
                patch.object(local_chat, "engine_settings", return_value={"context": 24576, "keep_alive": "5m"}),
                patch.object(local_chat, "unit_context", return_value=24576),
                patch("happy_bot.local_engine.plan", return_value=planned),
                patch.object(local_chat.model_setup, "use", side_effect=use),
                patch.object(local_chat, "_systemctl"),
            ):
                with patch.object(local_chat, "pull") as pull:
                    job._run(srv, {"model": "qwen3.8:27b", "downloaded": cached}, {"amd_engine": True}, specialist=specialist)
                    self.assertEqual(pull.call_count, 0 if cached else 1)
        return calls, srv, job.status()

    def test_cached_specialist_uses_existing_engine_settings(self):
        calls, _, status = self.run_setup(existing_unit=True, specialist=True, cached=True)
        self.assertEqual(calls, [("service", None, None), "tested"])
        self.assertEqual(status["state"], "done")

    def test_a_new_engine_gets_the_suggestions_and_is_tuned_last(self):
        calls, _, status = self.run_setup(existing_unit=False)
        self.assertEqual(calls[1], ("service", 65536, "1h"))
        self.assertEqual(calls[-2:], ["tested", "tuned"])
        self.assertEqual(status["state"], "done")
        self.assertIn("Vulkan with 1 of this computer's 32 CPU threads", status["message"])

    def test_an_existing_engine_keeps_the_users_keep_loaded_choice(self):
        calls, _, _ = self.run_setup(existing_unit=True)
        self.assertEqual(calls[1], ("service", 65536, None))
