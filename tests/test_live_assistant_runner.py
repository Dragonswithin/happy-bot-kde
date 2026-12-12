"""The acceptance runner distinguishes progress, observed effects and missing prerequisites."""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]
import isolation  # noqa: F401
from live_assistant import guest_desktop, inventory, modalities, runner, workspace_cases
from live_assistant.schema import VARIANTS


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.cases = workspace_cases.cases()
        self.models = {"small": {"vision": False}, "big": {"vision": True}}

    def test_full_matrix_includes_all_variants_each_model_and_surfaces_only_once(self):
        jobs = runner.schedule(self.cases, self.models, "full")
        self.assertEqual(len(jobs), len(self.cases) * len(VARIANTS) * 3 + 2)
        self.assertEqual(len(set(jobs)), len(jobs))
        self.assertEqual(jobs[:3], [(self.cases[0].id, v, runner.ROUTED) for v in VARIANTS])
        pinned = runner.schedule(self.cases, self.models, "full", ids=[self.cases[0].id], selected_models=["big"])
        self.assertEqual(pinned, [(self.cases[0].id, v, "big") for v in VARIANTS])

    def test_only_the_routed_handoff_can_use_explicit_online_helper(self):
        by_id = {c.id: c for c in runner.all_cases()}
        pair = {"router": "small", "helper": "online", "signature": "fixture"}
        with (tempfile.TemporaryDirectory() as tmp,
              contextlib.redirect_stdout(io.StringIO()),
              patch("live_assistant.engine.handoff", return_value={"status": "passed"}) as remote,
              patch.object(runner, "execute", return_value={"status": "passed"}) as normal):
            folder = Path(tmp)
            (folder / "rows").mkdir()
            for job in (("ask-helper", "clear", runner.ROUTED), ("ask-helper", "clear", "small"),
                        ("trip-details", "clear", runner.ROUTED)):
                row = runner.perform_one(folder, job, 1, 1, 42, by_id, self.models, handoff=pair)
                self.assertEqual("handoff" in row, job == ("ask-helper", "clear", runner.ROUTED))
            remote.assert_called_once_with(variant="clear", seed=42, **pair)
            self.assertEqual(normal.call_count, 2)

    def test_unknown_and_empty_filters_are_errors(self):
        with self.assertRaisesRegex(ValueError, "Unknown"):
            runner.schedule(self.cases, self.models, "quick", ids=["tpyo"])
        with self.assertRaisesRegex(ValueError, "in common"):
            runner.schedule(self.cases, self.models, "quick", ids=["denied-edit"], areas=["office"])

    def test_quick_first_preserves_every_full_job_and_the_order_of_remaining_jobs(self):
        cases = runner.all_cases()
        full = runner.schedule(cases, self.models, "full")
        quick = runner.schedule(cases, self.models, "quick", include_surfaces=False)
        jobs, size = runner.quick_first_jobs(cases, self.models, full)
        self.assertEqual(jobs[:size], quick + [("python", "full", "@app"), ("qml", "full", "@app")])
        self.assertTrue(all(variant == "clear" and model == "@routed" for _, variant, model in quick))
        self.assertEqual(len(set(jobs)), len(full))
        self.assertCountEqual(jobs, full)
        prefix = set(jobs[:size])
        self.assertEqual(jobs[size:], [job for job in full if job not in prefix])
        self.assertEqual(full[-2:], [("python", "full", "@app"), ("qml", "full", "@app")])

    def test_quick_first_rejects_scope_filters_before_loading_models(self):
        for option, value in [("--area", "app"), ("--case", "calc-percent"), ("--model", "@routed"),
                              ("--variant", "clear")]:
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, "unfiltered full"):
                runner.main(["full", "--quick-first", option, value])

    def test_quick_checkpoint_uses_finished_prefix_only_and_survives_interruption_and_resume(self):
        case = self.cases[0]
        jobs = [[case.id, "clear", "@routed"], ["python", "full", "@app"], ["qml", "full", "@app"],
                [case.id, "typo", "@routed"]]
        manifest = {"source": {"revision": "immutable"}, "scope": "full", "seed": 81, "jobs": jobs,
                    "quick_prefix_length": 3, "inventory": {"tasks": 1, "errors": [], "unmapped": []}}
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            folder = Path(tmp)
            (folder / "rows").mkdir()
            by_id = {case.id: case}
            passed = {"status": "passed"}
            with patch.object(runner, "execute", side_effect=[passed.copy(), passed.copy(), KeyboardInterrupt]), \
                    self.assertRaises(KeyboardInterrupt):
                runner.perform(folder, manifest, by_id, self.models)
            self.assertEqual(runner.load(folder / "summary.json")["outcome"], "incomplete")
            self.assertFalse((folder / "quick-summary.json").exists())
            self.assertFalse((folder / "quick-report.md").exists())

            def resume(ident, variant, model, seed, models):
                if ident == "qml":
                    return {"status": "failed", "stage": "app integration", "reason": "A checked assertion failed."}
                self.assertEqual((ident, variant, model), (case, "typo", "@routed"))
                quick = runner.load(folder / "quick-summary.json")
                self.assertEqual(quick["outcome"], "failed")
                self.assertEqual(quick["planned"], 3)
                self.assertEqual(quick["counts"], {"passed": 2, "failed": 1})
                self.assertEqual(quick["checkpoint"], {"seed": 81, "source": {"revision": "immutable"},
                                 "full_jobs_planned": 4, "model_checks": 1,
                                 "app_suites": {"python": "full", "qml": "full"}})
                self.assertIn("full Python and QML integration suites", (folder / "quick-report.md").read_text())
                raise KeyboardInterrupt

            with patch.object(runner, "execute", side_effect=resume) as execute, self.assertRaises(KeyboardInterrupt):
                runner.perform(folder, manifest, by_id, self.models)
            self.assertEqual(execute.call_count, 2)
            self.assertEqual(runner.load(folder / "summary.json")["outcome"], "incomplete")
            with patch.object(runner, "execute", return_value=passed.copy()) as execute:
                self.assertEqual(runner.perform(folder, manifest, by_id, self.models), 1)
                execute.assert_called_once_with(case, "typo", "@routed", runner.elapsed_seed(81, case.id), self.models)
            self.assertEqual(runner.load(folder / "summary.json")["counts"], {"passed": 3, "failed": 1})
            self.assertIn("(quick-report.md)", (folder / "report.md").read_text())

    def test_inventory_detects_new_operation_and_duplicated_variants(self):
        from dataclasses import replace
        case = self.cases[0]
        bad = replace(case, conversation=(case.prompt,))
        result = inventory.audit([bad], set(case.tools) | {"future_feature"})
        self.assertEqual(result["unmapped"], ["future_feature"])
        self.assertTrue(any("three distinct" in e for e in result["errors"]))

    def test_model_without_vision_and_absent_local_service_are_distinct_outcomes(self):
        case = next(c for c in modalities.cases() if "vision" in c.requires)
        self.assertEqual(runner.execute(case, "clear", "small", 1, self.models)["status"], "unsupported")
        self.assertEqual(runner.execute(case, "clear", runner.ROUTED, 1, {})["status"], "blocked")

    def test_the_gate_takes_a_configured_hosted_model_past_the_local_model_checks(self):
        from live_assistant import gate
        case = gate.cases()[0]
        with self.assertRaisesRegex(ValueError, "Unknown local model: hosted-one"):
            runner.schedule([case], self.models, "gate", selected_models=["hosted-one"], repeats=5)
        jobs = runner.schedule([case], self.models, "gate", selected_models=["hosted-one"], repeats=5, hosted=["hosted-one"])
        self.assertEqual({model for _, _, model in jobs}, {"hosted-one"})
        self.assertEqual(len(jobs), 5)
        with patch.object(gate, "hosted", return_value={"hosted-one": {}}), \
                patch.object(gate, "run", return_value={"status": "passed"}) as run:
            self.assertEqual(runner.execute(case, "clear", "hosted-one", 1, {})["status"], "passed")
        run.assert_called_once_with(case, "clear", "hosted-one", 1)
        with patch.object(gate, "hosted", return_value={}):
            self.assertEqual(runner.execute(case, "clear", "hosted-one", 1, self.models)["status"], "blocked")

    def test_partial_report_does_not_conflate_a_tool_call_with_a_verified_case(self):
        jobs = [["a", "clear", "@routed"], ["b", "clear", "@routed"], ["c", "clear", "@routed"]]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "rows").mkdir()
            for job, status in zip(jobs, ("passed", "failed")):
                runner.save(folder / "rows" / (runner._rowid(job) + ".json"),
                            {"status": status, "profile": "desktop", "reason": "wrong result", "successful_tools": [job[0]]})
            report = runner.summarize(folder, {"jobs": jobs, "inventory": {"tasks": 3, "errors": [], "unmapped": []}, "scope": "full"})
            self.assertEqual(report["counts"], {"passed": 1, "failed": 1, "pending": 1})
            self.assertEqual(report["outcome"], "incomplete")
            self.assertEqual(report["observed_successful_tools_in_passed_tasks"], ["a"])
            self.assertIsNone(report["shipped_tool_coverage"])

    def test_shipped_coverage_requires_success_in_a_passing_mapped_case(self):
        jobs = [
            ["find-a", "clear", "alpha"], ["find-a", "typo", "alpha"],
            ["find-a", "clear", "beta"], ["find-b", "clear", "alpha"],
            ["inspect", "clear", "alpha"], ["other", "clear", "alpha"],
        ]
        names = ["search", "read", "alternative", "unused"]
        manifest = {
            "source": {"revision": "test"}, "scope": "filtered", "seed": 12, "jobs": jobs,
            "inventory": {"tasks": 5, "shipped": names, "errors": [], "unmapped": ["unused"],
                          "by_tool": {"search": ["find-a", "find-b"], "read": ["inspect"],
                                      "alternative": ["unselected"], "external": ["find-a"]}},
        }
        def row(status, calls, results):
            return {"status": status, "profile": "desktop", "evidence": {
                "offered": ["search", "read", "alternative", "external"],
                "calls": [{"name": tool} for tool in calls],
                "results": [{"name": tool, "ok": ok} for tool, ok in results],
            }}
        records = [
            row("passed", ["alternative"], [("alternative", True)]),
            row("passed", ["search"], [("search", True)]),
            row("failed", ["search"], [("search", True)]),
            None,
            row("passed", ["read", "alternative"], [("read", False), ("alternative", True)]),
            row("passed", ["read"], [("read", True)]),
        ]
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "rows").mkdir()
            for job, record in zip(jobs, records):
                if record:
                    runner.save(folder / "rows" / (runner._rowid(job) + ".json"), record)
            summary = runner.summarize(folder, manifest)
            totals = summary["shipped_tool_coverage"]
            self.assertEqual((totals["total"], totals["offered"], totals["called"],
                              totals["succeeded_in_passing_mapped_task"]), (4, 3, 3, 1))
            tools = totals["by_tool"]
            self.assertEqual(set(tools), set(names))
            self.assertEqual(tools["search"]["scheduled_cases"], 2)
            self.assertEqual(tools["search"]["cases_by_status"], {"passed": 1, "failed": 1, "pending": 1})
            self.assertEqual(tools["search"]["checks_by_status"], {"passed": 2, "failed": 1, "pending": 1})
            self.assertEqual(tools["search"]["successful_mapped_cases"], ["find-a"])
            self.assertEqual(tools["read"]["cases_by_status"], {"passed": 1})
            self.assertFalse(tools["read"]["succeeded_in_passing_mapped_task"])
            self.assertFalse(tools["alternative"]["succeeded_in_passing_mapped_task"])
            self.assertEqual(tools["unused"]["scheduled_cases"], 0)
            runner.write_report(folder, summary, manifest)
            self.assertIn("Of 4 shipped tools, 3 were offered to a model, 3 were called, and 1 succeeded",
                          (folder / "report.md").read_text())

    def test_resume_records_interruption_and_runs_only_unfinished_jobs(self):
        c = self.cases[0]
        jobs = [[c.id, "clear", "@routed"], [c.id, "typo", "@routed"]]
        manifest = {"source": {"revision": "local"}, "scope": "filtered", "seed": 18, "jobs": jobs,
                    "inventory": {"tasks": 1, "errors": [], "unmapped": []}}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "rows").mkdir()
            for job, status in zip(jobs, ("passed", "running")):
                runner.save(folder / "rows" / (runner._rowid(job) + ".json"),
                            {"case": c.id, "status": status, "profile": c.profile, "started_at": "earlier"})
            with patch.object(runner, "execute", return_value={"status": "passed"}) as execute, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(runner.perform(folder, manifest, {c.id: c}, self.models), 0)
                execute.assert_called_once()
                self.assertEqual(execute.call_args.args[1], "typo")
            report = runner.load(folder / "summary.json")
            self.assertEqual(report["counts"], {"passed": 2})
            self.assertEqual(report["previous_interruptions"][0]["prior_attempts"][0]["status"], "interrupted")
            self.assertTrue((folder / "report.md").is_file())

    def _service_run(self, tmp, outcomes):
        """Run five checks of a run that continues past failures, each ending as the next of ``outcomes``."""
        first, second = self.cases[:2]
        jobs = [[first.id, variant, "@routed"] for variant in VARIANTS] + [[second.id, "clear", "@routed"],
                                                                         [second.id, "typo", "@routed"]]
        manifest = {"source": {"revision": "local"}, "mode": "full", "scope": "filtered", "seed": 18, "jobs": jobs,
                    "inventory": {"tasks": 2, "errors": [], "unmapped": []}}
        folder = Path(tmp)
        (folder / "rows").mkdir(exist_ok=True)
        output = io.StringIO()
        with patch.object(runner, "execute", side_effect=list(outcomes)) as execute, contextlib.redirect_stdout(output):
            code = runner.perform(folder, manifest, {first.id: first, second.id: second}, self.models)
        rows = [runner.load(path) if (path := folder / "rows" / (runner._rowid(job) + ".json")).is_file() else None
                for job in jobs]
        return code, rows, execute.call_count, output.getvalue()

    def test_a_broken_model_service_stops_a_run_that_continues_past_failures(self):
        aborted = "The model service reported an error: prediction aborted, token repeat limit reached"
        fault = {"status": "failed", "reason": aborted, "evidence": {"provider_errors": [aborted], "calls": []}}
        wrong = {"status": "failed", "reason": "Missing successful observation or action: focus_window",
                 "evidence": {"provider_errors": [], "calls": []}}
        # A check that survived a service error and then failed its own grading is the assistant's failure.
        recovered = {"status": "failed", "reason": "The final reply did not confirm the change.",
                     "evidence": {"provider_errors": [aborted], "calls": []}}
        passed = {"status": "passed"}
        with tempfile.TemporaryDirectory() as tmp:
            code, rows, calls, said = self._service_run(tmp, [dict(fault), dict(fault), dict(fault)])
            self.assertEqual((code, calls), (2, runner.SERVICE_FAULT_LIMIT))
            self.assertEqual([row and (row["status"], row["stage"]) for row in rows],
                             [("blocked", runner.SERVICE_STAGE)] * 3 + [None, None])
            self.assertTrue(all(row["reason"] == aborted and row["evidence"]["provider_errors"] for row in rows[:3]))
            self.assertIn("full --resume " + Path(tmp).name, said)
            summary = runner.load(Path(tmp) / "summary.json")
            self.assertEqual((summary["outcome"], summary["counts"]), ("incomplete", {"blocked": 3, "pending": 2}))
            # Resuming retries the blocked checks and the pending ones, and keeps what happened before.
            code, rows, calls, _ = self._service_run(tmp, [dict(passed) for _ in range(5)])
            self.assertEqual((code, calls, [row["status"] for row in rows]), (0, 5, ["passed"] * 5))
            self.assertEqual([(row["prior_attempts"] or [{}])[0].get("stage") for row in rows],
                             [runner.SERVICE_STAGE] * 3 + [None, None])
        for outcomes in ([fault, fault, passed, fault, fault], [fault, wrong, fault, recovered, fault],
                         [recovered, recovered, recovered, wrong, wrong]):
            with tempfile.TemporaryDirectory() as tmp:
                code, rows, calls, _ = self._service_run(tmp, [dict(outcome) for outcome in outcomes])
                self.assertEqual((code, calls), (1, 5), outcomes)
                self.assertEqual([row["status"] for row in rows], [outcome["status"] for outcome in outcomes])

    def test_native_readback_required_even_if_clipboard_tool_reported_success(self):
        case = guest_desktop.cases()[0]
        original = {"clipboard": "Previous", "desktops": [], "current": "1"}
        evidence = {"answer": "Copied.",
                    "calls": [{"id": "c", "name": "set_clipboard", "arguments": {"text": guest_desktop.CLIP}}],
                    "results": [{"id": "c", "name": "set_clipboard", "ok": True}],
                    "approval_details": [{"call_id": "c", "tool": "set_clipboard", "decision": "allow"}]}
        self.assertTrue(guest_desktop.grade(case, original, original, evidence))
        after = dict(original, clipboard=guest_desktop.CLIP)
        self.assertEqual(guest_desktop.grade(case, original, after, evidence), [])
        self.assertTrue(guest_desktop.grade(case, original, dict(after, current="2"), evidence))

    def test_project_result_detects_edits_to_the_wrong_file_and_search_only_archiving(self):
        with tempfile.TemporaryDirectory() as temp:
            case = self.cases[0]
            world = workspace_cases.Workspace(case, 3)
            world.folder = Path(temp)
            world.prepare({}, None)
            (world.folder / "return.txt").write_text("Departure: noon")
            self.assertTrue(world.verify("Changed it.", {}))
            archive = next(c for c in self.cases if c.id == "pack-itinerary")
            world.case = archive
            self.assertTrue(world.verify("I packed the archive.", {}))

    def test_case_seed_is_shared_across_models_variants_and_reproducible(self):
        self.assertEqual(runner.elapsed_seed(9, "email"), runner.elapsed_seed(9, "email"))
        self.assertNotEqual(runner.elapsed_seed(9, "email"), runner.elapsed_seed(9, "calendar"))

    def test_complete_catalog_has_three_forms_and_maps_all_registry_operations(self):
        audit = inventory.audit(runner.all_cases())
        self.assertEqual(audit["errors"], [])
        self.assertEqual(audit["unmapped"], [])
