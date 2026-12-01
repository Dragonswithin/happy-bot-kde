"""local_engine.py: Happy Bot's own local chat engine's settings and a model's thinking levels. What each
context size needs in memory, the one suggested, the memory saver's effect, keeping a model loaded, and
changing them in the engine's unit (a new size also for every model it serves). The engine's answers
and systemctl are faked; a temporary unit folder stands in for the user's."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot import local_chat, local_engine  # noqa: E402
from happy_bot.settings import validate_settings  # noqa: E402
from test_model_setup import FakeDaemon  # noqa: E402

GIB = 1024 ** 3
# Qwen 3.5 27B as Ollama describes it: a full attention cache on every 4th of its 65 layers.
HYBRID = {"general.architecture": "qwen35", "qwen35.block_count": 65, "qwen35.attention.head_count": 24,
          "qwen35.attention.head_count_kv": 4, "qwen35.attention.key_length": 256, "qwen35.attention.value_length": 256,
          "qwen35.context_length": 262144, "qwen35.full_attention_interval": 4}


ENGINE = {"context": 24576, "keep_alive": "5m", "memory_saver": False}


def engine(info, size=int(16.5 * GIB), name="qwen3.8:27b"):
    def ask(endpoint, path, body=None):
        return {"model_info": info} if path == "/api/show" else {"models": [{"name": name, "size": size}]}
    return mock.patch.object(local_engine, "_ask", side_effect=ask)


class SizeTest(unittest.TestCase):
    def test_the_cache_counts_only_layers_that_keep_the_whole_conversation(self):
        self.assertEqual(local_engine.cache_bytes_per_token(HYBRID), 17 * 4 * 512 * 2)
        plain = {"general.architecture": "llama", "llama.block_count": 32, "llama.attention.head_count": 32,
                 "llama.attention.head_count_kv": 8, "llama.embedding_length": 4096}
        self.assertEqual(local_engine.cache_bytes_per_token(plain), 32 * 8 * 256 * 2)
        self.assertEqual(local_engine.cache_bytes_per_token({}), 0)

    def test_sizes_up_to_the_models_limit_with_what_fits_and_a_suggestion(self):
        with engine(HYBRID):
            roomy = local_engine.plan("http://127.0.0.1:1", "qwen3.8:27b", ENGINE, memory=80 * GIB)
        self.assertEqual(roomy["max"], 262144)
        self.assertEqual(roomy["choices"][-1]["tokens"], 262144)
        self.assertTrue(all(choice["fits"] for choice in roomy["choices"]))
        self.assertEqual(roomy["recommended"], local_engine.SPEED_CAP)  # room for more, but longer is slower
        self.assertEqual(roomy["suggested_keep_alive"], "1h")  # plenty of memory: keep it loaded
        with engine(HYBRID):
            tight = local_engine.plan("http://127.0.0.1:1", "qwen3.8:27b", ENGINE, memory=23 * GIB)
        fitting = [choice["tokens"] for choice in tight["choices"] if choice["fits"]]
        self.assertEqual(tight["recommended"], max(fitting))
        self.assertLess(tight["recommended"], local_engine.SPEED_CAP)
        self.assertFalse(tight["choices"][-1]["fits"])
        self.assertEqual(tight["suggested_keep_alive"], "5m")  # memory is short: free it after a while
        with engine(HYBRID):  # the memory saver's half-size cache lets a bigger size fit in the same memory
            saver = local_engine.plan("http://127.0.0.1:1", "qwen3.8:27b", {**ENGINE, "memory_saver": True}, memory=23 * GIB)
        self.assertGreater(saver["recommended"], tight["recommended"])
        self.assertTrue(saver["memory_saver"])

    def test_an_unknown_layout_keeps_the_size_in_use(self):
        with engine({}):
            unknown = local_engine.plan("http://127.0.0.1:1", "other", ENGINE, memory=8 * GIB)
        self.assertEqual(unknown["recommended"], 24576)
        self.assertIsNone(unknown["choices"][0]["memory_gib"])


class ApplyTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.units = Path(folder.name)
        patcher = mock.patch.object(local_chat, "_systemctl")
        self.systemctl = patcher.start()
        self.addCleanup(patcher.stop)
        (self.units / local_chat.UNIT).write_text(local_chat._unit_text(43210, "/engine/bin/ollama", Path("/data/local-chat")))

    def test_a_new_size_goes_into_the_unit_and_every_model_on_the_engine(self):
        self.assertEqual(local_chat.unit_context(self.units), local_chat.CONTEXT_WINDOW)
        daemon = FakeDaemon({"models": {
            "local": {"provider": "openai_compatible", "base_url": "http://127.0.0.1:43210/v1", "model": "q", "context_window": 24576},
            "online": {"provider": "openai_compatible", "base_url": "https://api.example.com/v1", "model": "o", "context_window": 200000}}})
        daemon.unit_dir = self.units
        with mock.patch.object(local_chat.user_timers, "systemctl", return_value=(True, "")), \
                mock.patch.object(local_chat, "answering", return_value=True) as answering:
            result = local_engine.apply(daemon, 65536)
            kept = local_engine.apply(daemon, keep_alive="1h", memory_saver=True)
        answering.assert_called_with("http://127.0.0.1:43210", local_engine.RESTART_SECONDS)  # waited for it
        self.assertTrue(result["restarted"])
        self.assertEqual(local_chat.engine_settings(self.units), {"context": 65536, "keep_alive": "1h", "memory_saver": True,
                                                                  "threads": 0, "backend": ""})
        self.assertIn("stay loaded for an hour", kept["message"])
        unit = (self.units / local_chat.UNIT).read_text()
        self.assertIn("Environment=OLLAMA_FLASH_ATTENTION=1\nEnvironment=OLLAMA_KV_CACHE_TYPE=q8_0\n", unit)
        self.assertEqual(unit.count("OLLAMA_CONTEXT_LENGTH"), 1)
        self.assertTrue(unit.startswith("[Unit]") and "Environment=OLLAMA_HOST=127.0.0.1:43210" in unit)
        self.assertIn("Environment=OLLAMA_CONTEXT_LENGTH=65536\n", (self.units / local_chat.UNIT).read_text())
        self.assertEqual(daemon.settings["models"]["local"]["context_window"], 65536)
        self.assertEqual(daemon.settings["models"]["online"]["context_window"], 200000)  # not on the engine
        self.systemctl.assert_any_call("start", local_chat.UNIT)
        for bad in (100, 65537, "65536", True):
            with self.assertRaises(local_engine.EngineError):
                local_engine.apply(daemon, bad)
        for bad in ({"keep_alive": "2h"}, {"memory_saver": "yes"}, {}):
            with self.assertRaises(local_engine.EngineError):
                local_engine.apply(daemon, **bad)
        with self.assertRaises(local_engine.EngineError):  # another model has no engine size to change
            local_engine.for_model(daemon, "online")

    def test_a_change_the_engine_does_not_start_with_is_put_back(self):
        daemon = FakeDaemon({"models": {"local": {"provider": "openai_compatible", "base_url": "http://127.0.0.1:43210/v1",
                                                  "model": "q", "context_window": 24576}}})
        daemon.unit_dir = self.units
        before = local_chat.engine_settings(self.units)
        with mock.patch.object(local_chat.user_timers, "systemctl", return_value=(True, "")), \
                mock.patch.object(local_chat, "answering", side_effect=[False, True]):
            with self.assertRaisesRegex(local_engine.EngineError, "previous settings were put back"):
                local_engine.apply(daemon, 1_048_576, memory_saver=True)
        self.assertEqual(local_chat.engine_settings(self.units), before)
        self.assertEqual(daemon.settings["models"]["local"]["context_window"], 24576)  # not changed either

    def test_moving_the_engine_keeps_its_size(self):
        local_chat.write_engine(self.units, False, context=98304, keep_alive="-1")
        location = self.units / "moved"
        (location / f"ollama-{local_chat.VERSION}/bin").mkdir(parents=True)
        (location / f"ollama-{local_chat.VERSION}/bin/ollama").write_text("")
        local_chat.relocate(self.units, location, restart=False)
        self.assertEqual(local_chat.engine_settings(self.units)["context"], 98304)
        self.assertEqual(local_chat.engine_settings(self.units)["keep_alive"], "-1")
        self.assertIn(str(location / "models"), (self.units / local_chat.UNIT).read_text())


class ThinkingTest(unittest.TestCase):
    def test_a_models_own_levels_or_the_usual_ones(self):
        own = {"base_url": "http://127.0.0.1:43210/v1", "model": "qwen3.8:27b"}
        shown = {"thinking": {"values": [False, "low", "medium", "xhigh"], "default": "medium"}}
        with mock.patch.object(local_engine, "_ask", return_value=shown) as asked:
            self.assertEqual(local_engine.thinking_levels(own),
                             {"levels": ["off", "low", "medium", "xhigh"], "default": "medium", "known": True})
            online = local_engine.thinking_levels({"base_url": "https://api.example.com/v1", "model": "m"})
        self.assertEqual(asked.call_count, 1)  # an online service is not asked
        self.assertEqual((online["levels"], online["known"]), (local_engine.GENERIC_LEVELS, False))


if __name__ == "__main__":
    unittest.main()
