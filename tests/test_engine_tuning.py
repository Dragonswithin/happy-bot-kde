"""Tests for src/happy_bot/engine_tuning.py: which backends and thread counts are compared, which one is kept,
what is said, and the job's run against a stand-in engine (no model is loaded and no service is restarted:
the measurement, the engine's unit and its restarts are replaced). The figures in ``MEASURED`` are the ones
measured on the maintainer's computer on 2026-11-30. The drafting part (draft_tuning.py) is replaced by
``self.draft``; its own tests are in test_draft_tuning.py. Also the hourly check that measures the drafting
again after the engine changed version (``retune_after_update``)."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from happy_bot import engine_tuning, local_chat


def result(threads: int, read: float, write: float, cpu: int | None, backend: str = "") -> dict:
    return {"backend": backend, "threads": threads, "read_per_second": read, "write_per_second": write,
            "cpu_percent": cpu}


# (backend, threads) -> (read, write, cpu): the maintainer's computer, 2026-11-30.
MEASURED = {("", 16): (407, 11.66, 715), ("", 8): (403, 11.59, 425), ("", 4): (411, 11.74, 308),
            ("", 2): (369, 10.92, 206), ("", 1): (356, 10.80, 167),
            ("vulkan", 16): (405, 11.9, 700), ("vulkan", 8): (410, 12.0, 300), ("vulkan", 4): (415, 12.41, 137),
            ("vulkan", 2): (411, 12.2, 60), ("vulkan", 1): (410, 11.71, 29)}


class ChoiceTests(unittest.TestCase):
    def test_candidates_halve_from_llamas_default_to_one(self) -> None:
        self.assertEqual(engine_tuning.candidates(32), [16, 8, 4, 2, 1])
        self.assertEqual(engine_tuning.candidates(12), [6, 3, 1])
        self.assertEqual(engine_tuning.candidates(2), [1])

    def test_the_maintainers_measurements_pick_vulkan_with_one_thread(self) -> None:
        measured = [result(threads, *MEASURED[(backend, threads)], backend) for backend, threads in MEASURED]
        chosen = engine_tuning.choose(measured)
        self.assertEqual((chosen["backend"], chosen["threads"]), ("vulkan", 1))
        found = {"backend": "vulkan", "threads": 1, "cpu_threads": 32, "results": measured}
        self.assertEqual(engine_tuning.summary(found),
                         "The engine runs on Vulkan with 1 of this computer's 32 CPU threads: about as fast as before "
                         "tuning, with 96% less CPU.")

    def test_on_its_own_backend_the_fewest_fast_threads_win(self) -> None:
        own = [result(threads, *MEASURED[("", threads)]) for threads in (16, 8, 4, 2, 1)]
        self.assertEqual(engine_tuning.choose(own)["threads"], 4)  # 2 and 1 are too slow

    def test_a_model_partly_on_the_cpu_keeps_its_threads(self) -> None:
        measured = [result(8, 120, 6.0, 780), result(4, 70, 3.4, 395), result(2, 40, 1.9, 200)]
        self.assertEqual(engine_tuning.choose(measured)["threads"], 8)
        summary = engine_tuning.summary({"backend": "", "threads": 8, "cpu_threads": 16, "results": measured})
        self.assertIn("the graphics driver it came with", summary)
        self.assertIn("the best it measured", summary)

    def test_unmeasured_cpu_falls_back_to_fewer_threads(self) -> None:
        self.assertEqual(engine_tuning.choose([result(8, 400, 11.6, None), result(4, 400, 11.6, None)])["threads"], 4)


class MeasureTests(unittest.TestCase):
    def test_each_run_is_new_to_the_cache_and_the_faster_run_counts(self) -> None:
        prompts: list[str] = []
        replies = iter([{}, {"prompt_eval_count": 2000, "prompt_eval_duration": 5e9, "eval_count": 96, "eval_duration": 9.6e9},
                        {"prompt_eval_count": 2000, "prompt_eval_duration": 4e9, "eval_count": 96, "eval_duration": 8e9}])
        cpu = iter([10.0, 40.0, 40.0, 70.0])

        def generate(endpoint, model, threads, prompt, tokens):
            prompts.append(prompt)
            return next(replies)

        with mock.patch.object(engine_tuning, "_generate", side_effect=generate), \
                mock.patch.object(engine_tuning, "_server_pid", return_value=123), \
                mock.patch.object(engine_tuning, "_cpu_seconds", side_effect=lambda pid: next(cpu)):
            found = engine_tuning.measure("http://127.0.0.1:1", "m", 8, Path("/x"), lambda: None)
        self.assertEqual(prompts[0], "hi")  # loads the model with 8 threads first
        self.assertNotEqual(prompts[1], prompts[2])  # nothing reused from the engine's cache
        self.assertEqual((found["read_per_second"], found["write_per_second"]), (500.0, 12.0))
        self.assertIsNotNone(found["cpu_percent"])

    def test_another_backend_counts_only_with_the_whole_model_on_the_gpu(self) -> None:
        with mock.patch.object(engine_tuning, "_generate", return_value={}), \
                mock.patch.object(engine_tuning, "fully_on_gpu", return_value=False):
            self.assertIsNone(engine_tuning.measure("http://127.0.0.1:1", "m", 8, Path("/x"), lambda: None, "vulkan"))


class JobTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.server = SimpleNamespace(
            unit_dir=self.tmp / "units", state=SimpleNamespace(status="idle"),
            settings={"model_order": ["cloud", "local"],
                      "models": {"cloud": {"base_url": "https://api.example.com/v1", "model": "c"},
                                 "local": {"base_url": "http://127.0.0.1:5000/v1", "model": "qwen:27b"}}},
            engine_warmup=SimpleNamespace(last="x", request=mock.Mock()), engine_tuning=engine_tuning.TuneJob())
        self.engine = {"context": 65536, "keep_alive": "1h", "memory_saver": True, "threads": 0, "backend": ""}
        self.measured: list[tuple[str, int]] = []
        self.vulkan_on_gpu = True
        self.draft = mock.Mock(return_value=None)  # draft_tuning.tune: the model does not draft
        self.version = "0.40.21"

        def fake_measure(endpoint, model, threads, location, check, backend=""):
            check()
            self.measured.append((backend, threads))
            if backend and not self.vulkan_on_gpu:
                return None
            return result(threads, *MEASURED[(backend, threads)], backend)

        def write_engine(unit_dir, restart, **changes):
            self.engine = {**self.engine, **{key: value for key, value in changes.items() if value is not None}}

        patches = [mock.patch.object(engine_tuning, "measure", side_effect=fake_measure),
                   mock.patch.object(engine_tuning.os, "cpu_count", return_value=32),
                   mock.patch.object(local_chat, "endpoint", return_value="http://127.0.0.1:5000"),
                   mock.patch.object(local_chat, "root", return_value=self.tmp),
                   mock.patch.object(local_chat, "backends", return_value=["", "vulkan"]),
                   mock.patch.object(local_chat, "engine_settings", side_effect=lambda unit_dir: dict(self.engine)),
                   mock.patch.object(local_chat, "pause", return_value=True),
                   mock.patch.object(local_chat, "write_engine", side_effect=write_engine),
                   mock.patch.object(local_chat, "answering", return_value=True),
                   mock.patch.object(engine_tuning.draft_tuning, "tune",
                                     side_effect=lambda *args, **kwargs: self.draft(*args, **kwargs)),
                   mock.patch.object(engine_tuning, "engine_version", side_effect=lambda endpoint: self.version)]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_measures_both_backends_writes_the_choice_and_warms_again(self) -> None:
        found = self.server.engine_tuning.run(self.server)
        self.assertEqual(self.measured, [(backend, threads) for backend in ("", "vulkan") for threads in (16, 8, 4, 2, 1)])
        self.assertEqual((found["backend"], found["threads"], found["model"]), ("vulkan", 1, "local"))
        self.assertEqual((self.engine["backend"], self.engine["threads"]), ("vulkan", 1))
        self.assertEqual(self.engine["context"], 65536)  # the other settings stay
        self.assertEqual(json.loads((self.tmp / engine_tuning.RECORD_FILE).read_text())["backend"], "vulkan")
        self.assertEqual(engine_tuning.record({})["threads"], 1)
        self.server.engine_warmup.request.assert_called_once()
        status = self.server.engine_tuning.status()
        self.assertEqual(status["state"], "done")
        self.assertIn("Vulkan with 1 of this computer's 32", status["message"])
        self.assertFalse(self.server.engine_tuning.running())

    def test_vulkan_not_wholly_on_the_gpu_is_skipped(self) -> None:
        self.vulkan_on_gpu = False
        found = self.server.engine_tuning.run(self.server)
        self.assertEqual(found["skipped"], ["vulkan"])
        self.assertEqual(self.measured[-1], ("vulkan", 16))  # gave up on it after the first load
        self.assertEqual((self.engine["backend"], self.engine["threads"]), ("", 4))

    def test_a_chat_meanwhile_stops_it_and_puts_the_settings_back(self) -> None:
        original = engine_tuning.measure.side_effect

        def busy_on_vulkan(*args):
            outcome = original(*args)
            if args[-1] == "vulkan":
                self.server.state.status = "thinking"
            return outcome

        engine_tuning.measure.side_effect = busy_on_vulkan
        self.assertIsNone(self.server.engine_tuning.run(self.server))
        self.assertEqual(self.engine["backend"], "")  # it had switched to Vulkan to measure; restored
        self.assertEqual(self.engine["threads"], 0)
        self.assertIn("was asked something", self.server.engine_tuning.status()["message"])

    def test_the_start_reply_already_says_it_is_working(self) -> None:
        release = threading.Event()
        engine_tuning.measure.side_effect = lambda *args: release.wait(5) and result(args[2], 400, 11.0, 300, args[-1])
        reply = self.server.engine_tuning.start(self.server)
        self.assertEqual(reply["state"], "working")
        self.assertTrue(self.server.engine_tuning.running())
        with self.assertRaises(engine_tuning.Stopped):
            self.server.engine_tuning.start(self.server)  # one at a time
        self.assertIsNone(self.server.engine_tuning.run(self.server))  # setup's run leaves it to the button's
        release.set()
        self.server.engine_tuning.worker.join(10)
        self.assertFalse(self.server.engine_tuning.running())

    def test_the_routes_refuse_while_busy_and_report_the_last_tuning(self) -> None:
        self.server.state.status = "thinking"
        self.assertEqual(engine_tuning.tune(self.server, {}, {})[0], 409)
        self.server.state.status = "idle"
        self.server.engine_tuning.run(self.server)
        status, reply = engine_tuning.tune_status(self.server, {}, {})
        self.assertEqual((status, reply["tuning"]["backend"]), (200, "vulkan"))
        self.assertIn("96% less CPU", reply["summary"])

    def test_the_drafting_is_measured_on_the_tuned_engine_and_kept_with_it(self) -> None:
        draft = {"length": 2, "previous": 4, "results": [{"length": 4, "write_per_second": 55.0},
                                                         {"length": 2, "write_per_second": 70.0}]}
        self.draft.side_effect = lambda *args, **kwargs: (self.measured.append(("draft", 0)), draft)[1]
        found = self.server.engine_tuning.run(self.server)
        self.assertEqual(self.measured[-1], ("draft", 0))  # after every backend and thread count
        self.assertEqual(self.draft.call_args.args[:2], ("http://127.0.0.1:5000", "qwen:27b"))
        self.assertEqual((found["draft"]["length"], found["engine_version"]), (2, "0.40.21"))
        self.assertEqual(engine_tuning.record({})["draft"]["length"], 2)
        self.assertIn("It drafts 2 tokens ahead (70 tokens a second), 27% faster than the model's own setting of 4.",
                      self.server.engine_tuning.status()["message"])

    def test_a_chat_during_the_drafting_keeps_the_engines_new_settings(self) -> None:
        def busy(*args, **kwargs):
            raise engine_tuning.Stopped("Tuning stopped because Happy Bot was asked something.")

        self.draft.side_effect = busy
        self.assertIsNone(self.server.engine_tuning.run(self.server))
        self.assertEqual((self.engine["backend"], self.engine["threads"]), ("vulkan", 1))  # not put back
        kept = engine_tuning.record({})
        self.assertEqual((kept["threads"], "draft" in kept), (1, False))
        self.assertIn("was asked something", self.server.engine_tuning.status()["message"])

    def test_after_an_engine_update_only_the_drafting_is_measured_again(self) -> None:
        self.assertFalse(engine_tuning.retune_after_update(self.server), "never tuned: nothing to redo")
        self.server.engine_tuning.run(self.server)
        self.measured.clear()
        self.draft.reset_mock()
        self.assertFalse(engine_tuning.retune_after_update(self.server), "same engine")
        self.version = "0.41.0"
        self.server.state.status = "thinking"
        self.assertFalse(engine_tuning.retune_after_update(self.server), "waits until Happy Bot is idle")
        self.server.state.status = "idle"
        self.engine["context"] = 1234
        self.draft.return_value = {"length": 1, "previous": 2, "results": [{"length": 1, "write_per_second": 60.0}]}
        self.assertTrue(engine_tuning.retune_after_update(self.server))
        self.server.engine_tuning.worker.join(10)
        self.assertEqual(self.measured, [])  # no backend or thread count: those would restart the engine
        self.draft.assert_called_once()
        again = engine_tuning.record({})
        self.assertEqual((again["engine_version"], again["draft"]["length"], again["threads"]), ("0.41.0", 1, 1))
        self.assertEqual(len(again["results"]), 10, "the engine's last measurement is kept")
        self.assertEqual(self.engine["context"], 1234, "the engine's settings were not written")
        self.assertFalse(engine_tuning.retune_after_update(self.server), "done for this version")


if __name__ == "__main__":
    unittest.main()
