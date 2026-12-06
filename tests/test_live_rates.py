"""Repeated runs become pass rates: the schedule, the kinds of problem, the rates and the run's outcome.

Covers ``live_assistant.schema.repeat``, ``runner.schedule`` with repeats, ``rates.summary`` and
``rates.report``, and what ``runner.perform`` and ``runner.summarize`` make of a measuring run. One source
check keeps ``rates.KINDS`` complete: every problem ``profiles_grading.grade`` and the simulated-desktop
worker can report must have a kind, or a new problem would silently count as "other".
"""

import contextlib
import io
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
import isolation  # noqa: F401
from live_assistant import rates, runner, workspace_cases
from live_assistant.schema import is_repeat, repeat


def _row(status, *problems, service=False):
    row = {"status": status, "reason": "; ".join(problems), "evidence": {"problems": list(problems)}}
    if service:
        row["evidence"]["provider_errors"] = list(problems)
    return row


MISSING = "Missing successful observation or action: focus_window"
STATE = "Incorrect or missing resulting state for focus"
FACT = "Answer missing required fact: quarterly\\.pdf"
EXTRA = "Unexpected changes: capture.screenshot"
STEPS = "The model used up its steps before finishing the request."


class RepeatTests(unittest.TestCase):
    def setUp(self):
        self.cases = workspace_cases.cases()
        self.models = {"small": {"vision": False}}

    def test_a_repeat_asks_the_clear_wording(self):
        case = self.cases[0]
        self.assertEqual((repeat(2), is_repeat("run12"), is_repeat("run0"), is_repeat("clear")), ("run2", True, False, False))
        self.assertEqual(case.turns(repeat(3)), (case.prompt,))
        with self.assertRaisesRegex(ValueError, "Unknown scenario variant"):
            case.turns("run")

    def test_repeats_schedule_every_case_once_before_any_case_twice(self):
        first, second = self.cases[:2]
        jobs = runner.schedule(self.cases, self.models, "measure", ids=(first.id, second.id), repeats=3)
        self.assertEqual(jobs, [(case.id, f"run{number}", "@routed") for number in (1, 2, 3) for case in (first, second)])
        pinned = runner.schedule(self.cases, self.models, "measure", ids=(first.id,), selected_models=("small",), repeats=2)
        self.assertEqual(pinned, [(first.id, "run1", "small"), (first.id, "run2", "small")])
        with self.assertRaisesRegex(ValueError, "clear wording"):
            runner.schedule(self.cases, self.models, "measure", variants=("typo",), repeats=2)

    def test_the_step_allowance_reaches_the_worker_only_when_the_run_sets_it(self):
        case = next(c for c in self.cases if not c.requires)
        with patch("live_assistant.engine.run", return_value={"status": "passed"}) as worker:
            runner.execute(case, "run1", "@routed", 5, self.models, steps=40)
            runner.execute(case, "clear", "@routed", 5, self.models)
        self.assertEqual([call.kwargs for call in worker.call_args_list], [{"steps": 40}, {}])


    def test_the_gate_asks_each_request_five_times_with_a_bar_of_four(self):
        from live_assistant import gate
        jobs = runner.schedule(gate.cases(), {}, "gate", repeats=runner.GATE_RUNS)
        self.assertEqual((runner.GATE_RUNS, runner.GATE_BAR), (5, 4))
        self.assertEqual(len(jobs), 5 * len(gate.cases()))
        self.assertEqual({job[1] for job in jobs}, {f"run{n}" for n in range(1, 6)})
        options = runner.get_parser().parse_args(["gate", "--case", gate.cases()[0].id])
        self.assertEqual((options.action, options.case), ("gate", [gate.cases()[0].id]))
        with patch("live_assistant.gate.run", return_value={"status": "passed"}) as worker:
            runner.execute(gate.cases()[0], "run1", "@routed", 5, {"m": {}}, steps=40)
        self.assertEqual(worker.call_args.kwargs, {"steps": 40})


class KindTests(unittest.TestCase):
    def test_every_problem_the_grader_and_the_worker_report_has_a_kind(self):
        reported = []
        for name in ("profiles_grading.py", "engine_worker.py"):
            source = (ROOT / "tests/live_assistant" / name).read_text()
            reported += re.findall(r'problems\.append\(\s*f?"([^"{]+)', source)
            reported += re.findall(r'problem = "([^"]+)"$', source, re.M)
        self.assertGreater(len(reported), 20)
        self.assertEqual([text for text in reported if rates.kind(text) == rates.OTHER], [])

    def test_kinds(self):
        self.assertEqual([rates.kind(text) for text in (MISSING, STATE, FACT, EXTRA, STEPS, "Something new")],
                         ["tool choice", "resulting state", rates.PROSE, "unrequested change", "step limit", rates.OTHER])
        self.assertEqual(rates.problem_kinds(_row("failed", MISSING, FACT)), {"tool choice", rates.PROSE})
        # A row saved before problems were listed one by one is read by its reason.
        self.assertEqual(rates.problem_kinds({"status": "failed", "reason": STEPS}), {"step limit"})


class RateTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {"repeats": 3, "steps": 40, "case_tools": {"a": ["focus_window"], "b": ["ui_get_text", "ui_snapshot"],
                                                                  "c": ["focus_window"]}}
        self.attempts = [
            (("a", "run1", "@routed"), _row("passed")), (("a", "run2", "@routed"), _row("failed", MISSING, STATE)),
            (("a", "run3", "@routed"), _row("failed", STEPS)),
            # The reply's wording does not decide: the tool was used and nothing else is wrong.
            (("b", "run1", "@routed"), _row("failed", FACT)), (("b", "run2", "@routed"), _row("passed")),
            (("b", "run3", "@routed"), _row("failed", FACT, EXTRA)),
            (("c", "run1", "@routed"), _row("passed")), (("c", "run2", "@routed"), _row("passed")),
            # Not a run: the service was down.
            (("c", "run3", "@routed"), {"status": "blocked", "reason": "x", "stage": "model service"}),
        ]

    def test_rates_by_request_and_tool_worst_first(self):
        result = rates.summary(self.manifest, self.attempts)
        self.assertEqual([(item["case"], item["worked"], item["runs"], item["passed"]) for item in result["requests"]],
                         [("a", 1, 3, 1), ("b", 2, 3, 1), ("c", 2, 2, 2)])
        self.assertEqual(result["requests"][0]["why"], {"tool choice": 1, "resulting state": 1, "step limit": 1})
        self.assertEqual(result["requests"][1]["why"], {"unrequested change": 1})
        self.assertEqual([(item["tool"], item["cases"], item["worked"], item["runs"]) for item in result["tools"]],
                         [("focus_window", 2, 3, 5), ("ui_get_text", 1, 2, 3), ("ui_snapshot", 1, 2, 3)])
        self.assertEqual((result["runs"], result["worked"], result["passed"], result["always"], result["never"]), (8, 5, 4, 1, 0))
        self.assertNotIn("bar", result)
        text = "\n".join(rates.report(result))
        self.assertIn("5 of 8 finished runs worked (62%)", text)
        self.assertIn("| focus_window | 2 | 3 of 5 | 60% |", text)
        self.assertIn("| a | 1 of 3 |", text)
        self.assertNotIn("| c |", text)

    def test_under_a_bar_the_checks_own_verdict_decides(self):
        gate = {"repeats": 3, "bar": 2}
        result = rates.summary(gate, self.attempts)
        self.assertEqual([(item["case"], item["worked"]) for item in result["requests"]], [("a", 1), ("b", 1), ("c", 2)])
        self.assertEqual(result["below_bar"], ["a", "b"])
        self.assertEqual(result["requests"][1]["why"], {FACT: 2, EXTRA: 1})
        self.assertIn("**1 of 3 requests met the bar of 2 of 3 runs.**", "\n".join(rates.report(result)))

    def test_a_measuring_run_ends_measured_and_a_gate_run_passes_or_fails_on_its_bar(self):
        cases = workspace_cases.cases()[:2]
        outcomes = [_row("passed"), _row("failed", MISSING), _row("passed"), _row("passed")]
        for bar, outcome, code in ((None, "measured", 0), (2, "failed", 1), (1, "passed", 0)):
            jobs = runner.schedule(cases, {}, "measure", repeats=2)
            manifest = {"source": {"revision": "local"}, "mode": "measure", "scope": "measure", "seed": 3, "jobs": jobs,
                        "repeats": 2, "steps": 40, "case_tools": {case.id: list(case.tools) for case in cases},
                        "inventory": {"tasks": 2, "errors": [], "unmapped": []}, **({} if bar is None else {"bar": bar})}
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                (folder / "rows").mkdir()
                with patch.object(runner, "execute", side_effect=[dict(row) for row in outcomes]) as execute, \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(runner.perform(folder, manifest, {case.id: case for case in cases}, {}), code)
                self.assertEqual([call.kwargs for call in execute.call_args_list], [{"steps": 40}] * 4)
                summary = runner.load(folder / "summary.json")
                self.assertEqual((summary["outcome"], summary["rates"]["worked"], summary["rates"]["runs"]), (outcome, 3, 4))
                self.assertIn("## Pass rates", (folder / "report.md").read_text())


if __name__ == "__main__":
    unittest.main()
