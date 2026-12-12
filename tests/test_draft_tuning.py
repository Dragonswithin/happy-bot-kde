"""Tests for src/happy_bot/draft_tuning.py: telling whether a model drafts, timing each drafting length,
keeping the shortest of the fastest, saving it on the model and what is said. The engine's HTTP API is
replaced by ``Engine``; the speeds in ``SPEEDS`` are the ones measured on the maintainer's computer on
2026-12-07 (qwen4 35B-A3B, Radeon 8060S)."""

from __future__ import annotations

import unittest
from unittest import mock

from happy_bot import draft_tuning

SHOWN = {"parameters": "temperature                    1\ndraft_num_predict              4\ntop_k  20",
         "model_info": {"qwen4exp.nextn_predict_layers": 1}}
SPEEDS = {0: 52.0, 1: 65.7, 2: 70.0, 3: 59.7, 4: 54.8}  # tokens a second


class Engine:
    """Stands in for Ollama: ``/api/show``, ``/api/generate`` (speed by the drafting option) and ``/api/create``."""

    def __init__(self, shown=SHOWN):
        self.shown, self.created, self.loads, self.stop_after = shown, [], [], None

    def __call__(self, endpoint, path, body):
        if path == "/api/show":
            return self.shown
        if path == "/api/create":
            self.created.append(body)
            return {"status": "success"}
        length = body["options"][draft_tuning.PARAMETER]
        if body["options"]["num_predict"] == 1:
            self.loads.append(length)
            return {}
        tokens = body["options"]["num_predict"]
        return {"eval_count": tokens, "eval_duration": tokens / SPEEDS[length] * 1e9}


class DraftTuningTests(unittest.TestCase):
    def test_tells_a_model_that_drafts_from_one_that_does_not(self) -> None:
        self.assertEqual(draft_tuning.current(SHOWN), 4)
        self.assertTrue(draft_tuning.supported(SHOWN))
        self.assertTrue(draft_tuning.supported({"parameters": "", "model_info": {"x.nextn_predict_layers": 1}}))
        self.assertFalse(draft_tuning.supported({"parameters": "temperature 1", "model_info": {"x.nextn_predict_layers": 0}}))
        self.assertFalse(draft_tuning.supported({}))
        self.assertIsNone(draft_tuning.current({"parameters": "draft_num_predict lots"}))

    def test_keeps_the_shortest_length_near_the_fastest(self) -> None:
        results = [{"length": length, "write_per_second": speed} for length, speed in SPEEDS.items()]
        self.assertEqual(draft_tuning.choose(results)["length"], 2)
        live = [{"length": 1, "write_per_second": 75.7}, {"length": 2, "write_per_second": 79.5}]
        self.assertEqual(draft_tuning.choose(live)["length"], 2, "5% slower is not a tie (2026-12-07)")
        results.append({"length": 1, "write_per_second": 69.0})  # within 2% of 2: the shorter wins
        self.assertEqual(draft_tuning.choose(results)["length"], 1)

    def test_measures_every_length_and_saves_the_best_on_the_model(self) -> None:
        engine, said = Engine(), []
        with mock.patch.object(draft_tuning, "_post", side_effect=engine):
            found = draft_tuning.tune("http://127.0.0.1:1", "qwen4", lambda: None, said.append)
        self.assertEqual(engine.loads, list(draft_tuning.LENGTHS))
        self.assertEqual((found["length"], found["previous"]), (2, 4))
        self.assertEqual([item["write_per_second"] for item in found["results"]], [52.0, 65.7, 70.0, 59.7, 54.8])
        self.assertEqual(engine.created, [{"model": "qwen4", "from": "qwen4", "parameters": {"draft_num_predict": 2},
                                           "stream": False}])
        self.assertEqual(said[0], "Measuring drafting turned off")
        self.assertEqual(said[2], "Measuring drafting 2 tokens ahead")
        self.assertEqual(draft_tuning.summary(found),
                         "It drafts 2 tokens ahead (70 tokens a second), 28% faster than the model's own setting of 4.")

    def test_leaves_a_model_that_does_not_draft_or_is_already_best(self) -> None:
        engine = Engine({"parameters": "temperature 1", "model_info": {}})
        with mock.patch.object(draft_tuning, "_post", side_effect=engine):
            self.assertIsNone(draft_tuning.tune("http://127.0.0.1:1", "m", lambda: None, lambda text: None))
        self.assertEqual((engine.loads, engine.created), ([], []))
        engine = Engine({"parameters": "draft_num_predict 2"})
        with mock.patch.object(draft_tuning, "_post", side_effect=engine):
            found = draft_tuning.tune("http://127.0.0.1:1", "m", lambda: None, lambda text: None)
        self.assertEqual((found["length"], engine.created), (2, []))  # nothing to save
        self.assertEqual(draft_tuning.summary(found), "It drafts 2 tokens ahead (70 tokens a second).")

    def test_a_stop_saves_nothing(self) -> None:
        engine, calls = Engine(), []

        def check():
            calls.append(1)
            if len(calls) > 3:
                raise RuntimeError("stopped")

        with mock.patch.object(draft_tuning, "_post", side_effect=engine), self.assertRaises(RuntimeError):
            draft_tuning.tune("http://127.0.0.1:1", "m", check, lambda text: None)
        self.assertEqual(engine.created, [])

    def test_a_refused_save_is_an_error(self) -> None:
        with mock.patch.object(draft_tuning, "_post", return_value={"error": "no space"}), \
                self.assertRaisesRegex(ValueError, "no space"):
            draft_tuning.apply("http://127.0.0.1:1", "m", 2)
        off = {"length": 0, "previous": 4, "results": [{"length": 0, "write_per_second": 60.0},
                                                        {"length": 4, "write_per_second": 50.0}]}
        self.assertEqual(draft_tuning.summary(off), "Drafting ahead is off, the fastest here, 20% faster than the model's own setting of 4.")


if __name__ == "__main__":
    unittest.main()
