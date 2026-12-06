"""Exercise stop–repair–continue using an isolated matrix, sources, lock and fake workers."""

from collections import deque
from contextlib import redirect_stdout
import fcntl
import hashlib
import io
import json
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from live_assistant import engine, rolling, runner, snapshot
from live_assistant.schema import Case


launch_frozen_worker = rolling.launch


def stamp(label):
    # Different dirty snapshots from the same HEAD must still be distinguishable.
    return {"revision": "a" * 40, "source_digest": hashlib.sha256(label.encode()).hexdigest()}


def contents(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def case(name, requires=()):
    return Case(name, "test", "Do " + name, "Please do " + name, ("Can you do " + name + "?",),
                (), "fixture", requires=requires)


class MatrixContinuationTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_RUNTIME_DIR": self.sandbox}))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.folder = runner.runtime() / "original-20261204"
        (self.folder / "rows").mkdir(parents=True)
        self.baseline = stamp("initial")
        self.current = stamp("repair A")
        self.model = {"model": "test-model", "vision": False, "digest": "weights", "router": True, "available": True}
        self.models = {"local-test": self.model}
        self.configuration = "1" * 64
        self.cases = [case("alpha"), case("beta"), case("gamma"), case("delta"), case("epsilon"), case("zeta"),
                      case("pinned-image", ("vision",))]
        self.by_id = {c.id: c for c in self.cases}
        self.enterContext(patch.object(runner, "all_cases", return_value=self.cases))
        self.enterContext(patch.object(engine, "models", return_value=self.models))
        self.enterContext(patch.object(engine, "config_signature", side_effect=lambda: self.configuration))
        self.executions = []
        self.answers = deque()
        self.enterContext(patch.object(runner, "execute", side_effect=self.execute))

        self.enterContext(patch.object(rolling, "current_models", side_effect=lambda: (self.models, self.configuration)))
        self.enterContext(patch.object(runner, "stamp", side_effect=lambda *args: self.current.copy()))
        self.freeze = self.enterContext(patch.object(rolling, "make_snapshot", side_effect=self.freeze_snapshot))
        self.launch = self.enterContext(patch.object(rolling, "launch", side_effect=self.launch_worker))

    def freeze_snapshot(self, source, checkout, expected):
        self.assertEqual(expected, self.current)
        checkout = Path(checkout)
        checkout.mkdir(mode=0o700, parents=True, exist_ok=True)
        (checkout / "synthetic-source").write_text(expected["source_digest"])
        return checkout

    def launch_worker(self, segment, lock_fd):
        # A separately opened descriptor must not be able to take the lock while the worker runs.
        self.assertTrue(os.fstat(lock_fd))
        with (self.folder.parent / ".run.lock").open() as second:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(second, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return rolling.run_segment(segment, self.by_id, self.models, verify_source=False)

    def invoke(self, *options):
        return runner.main(["continue-matrix", self.folder.name, *options])

    def view(self):
        return rolling.view(self.folder)

    def executed(self):
        return [job[0] for job in self.executions]

    def attempts(self, name):
        return next(item["attempts"] for item in self.view()["jobs"] if item["job"][0] == name)

    def original(self, entries):
        jobs = []
        for name, status in entries:
            job = [name, "clear", "local-test" if name == "pinned-image" else runner.ROUTED]
            jobs.append(job)
            if status is None:
                continue
            row = {"case": name, "variant": job[1], "model": job[2], "profile": "desktop",
                   "seed": runner.elapsed_seed(1967, name), "status": status,
                   "stage": "model capability" if status == "unsupported" else "answer",
                   "reason": "This scenario requires a local vision model." if status == "unsupported" else "Original observation.",
                   "evidence": {"original": name}}
            runner.save(self.folder / "rows" / (runner._rowid(job) + ".json"), row)
        manifest = {"format": 2, "mode": "full", "scope": "full", "source": self.baseline,
                    "configuration": self.configuration, "models": self.models, "seed": 1967,
                    "inventory": {"tasks": len(jobs), "errors": [], "unmapped": []},
                    "parent": None, "jobs": jobs, "configured_connections": {}}
        runner.save(self.folder / "manifest.json", manifest)
        runner.save(self.folder / "summary.json", {"recorded": "Original historical report."})
        (self.folder / "report.md").write_text("Frozen original report.\n")
        self.frozen = contents(self.folder)
        return jobs

    def assert_original_untouched(self):
        for path, original in self.frozen.items():
            self.assertEqual((self.folder / path).read_bytes(), original, path)
        self.assertEqual(set((self.folder / "rows").glob("*.json")),
                         {self.folder / path for path in self.frozen if path.parent == Path("rows")})

    def execute(self, scenario, variant, model, seed, models):
        self.assertEqual(seed, runner.elapsed_seed(1967, scenario.id))
        self.assertEqual(models, self.models)
        self.executions.append((scenario.id, variant, model))
        if not self.answers:
            self.fail(f"Unexpected additional worker for {scenario.id}")
        outcome = self.answers.popleft()
        if callable(outcome):
            return outcome()
        return {"status": outcome, "stage": "answer", "reason": "Synthetic " + outcome,
                "evidence": {"receipt": scenario.id + "-" + outcome}}

    def test_historical_issues_precede_pending_holes_and_first_new_failure_stops(self):
        original = self.original([("alpha", None), ("beta", "passed"), ("gamma", "blocked"),
                                  ("delta", "running"), ("epsilon", "failed"), ("zeta", None)])
        self.answers.extend(("passed", "failed"))
        self.assertNotEqual(self.invoke(), 0)
        self.assertEqual(self.executed(), ["gamma", "epsilon"])
        self.assertEqual([j["job"] for j in self.view()["jobs"]], original)
        self.assertEqual(self.view()["counts"], {"pending": 2, "passed": 2, "interrupted": 1, "failed": 1})
        self.assertEqual([a["status"] for a in self.attempts("epsilon")], ["failed", "failed"])
        self.assertEqual([a["source"] for a in self.attempts("epsilon")], [self.baseline, self.current])
        self.assert_original_untouched()

        self.current = stamp("repair B")
        self.answers.extend(["passed"] * 4)
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.executed(), ["gamma", "epsilon", "epsilon", "alpha", "delta", "zeta"])
        self.assertEqual(self.view()["counts"], {"passed": 6})
        attempts = self.attempts("epsilon")
        self.assertEqual([a["source"] for a in attempts], [self.baseline, stamp("repair A"), stamp("repair B")])
        self.assertEqual(len({a["segment"] for a in attempts}), 3)
        # Each link still opens the corresponding immutable receipt, under that build's manifest.
        self.assertEqual([runner.load(Path(a["row"]))["status"] for a in attempts], ["failed", "failed", "passed"])
        self.assertEqual(runner.load(Path(attempts[1]["row"]))["evidence"], {"receipt": "epsilon-failed"})
        self.assertEqual(runner.load(Path(attempts[2]["row"]))["evidence"], {"receipt": "epsilon-passed"})
        for attempt in attempts[1:]:
            segment = Path(attempt["row"]).parent.parent
            self.assertEqual(runner.load(segment / "manifest.json")["source"], attempt["source"])
            self.assertEqual((segment / "checkout" / "synthetic-source").read_text(), attempt["source"]["source_digest"])
        with self.assertRaisesRegex(ValueError, "continuation"):
            runner.main(["full", "--resume", self.folder.name])
        self.assert_original_untouched()

    def test_blocker_halts_and_same_source_requires_an_explained_retry(self):
        self.original([("alpha", "failed"), ("beta", None), ("gamma", None)])
        self.answers.extend(["passed", "blocked"])
        self.assertNotEqual(self.invoke(), 0)
        self.assertEqual(self.executed(), ["alpha", "beta"])
        after_block = self.view()
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertEqual(self.view(), after_block)
        diagnosis = "The synthetic fixture was temporarily unavailable and is now ready."
        self.answers.extend(["passed", "passed"])
        self.assertEqual(self.invoke("--retry-same-build", diagnosis), 0)
        self.assertEqual(self.executed(), ["alpha", "beta", "beta", "gamma"])
        self.assertEqual([a["status"] for a in self.attempts("beta")], ["blocked", "passed"])
        self.assertIn(diagnosis, json.dumps(self.view()))
        self.assert_original_untouched()

    def test_same_build_environmental_override_applies_only_to_first_known_issue(self):
        self.original([("alpha", "blocked"), ("beta", "blocked"), ("gamma", None)])
        self.current = self.baseline
        self.answers.append("passed")
        self.assertNotEqual(self.invoke("--retry-same-build", "Restored Alpha's test prerequisite."), 0)
        self.assertEqual(self.executed(), ["alpha"])
        self.assertEqual(self.view()["next_position"], 2)
        with self.assertRaises(ValueError):
            self.invoke()
        self.answers.extend(("passed", "passed"))
        self.assertEqual(self.invoke("--retry-same-build", "Restored Beta's separate prerequisite."), 0)
        self.assertEqual(self.executed(), ["alpha", "beta", "gamma"])

    def test_original_row_and_manifest_integrity_are_checked_before_another_segment(self):
        jobs = self.original([("alpha", "failed"), ("beta", None)])
        self.answers.append("failed")
        self.assertNotEqual(self.invoke(), 0)
        self.current = stamp("another fix")
        row = self.folder / "rows" / (runner._rowid(jobs[0]) + ".json")
        manifest = self.folder / "manifest.json"
        for artifact in (row, manifest):
            with self.subTest(artifact=artifact.name):
                original_bytes = artifact.read_bytes()
                altered = runner.load(artifact)
                altered["test_tamper"] = True
                runner.save(artifact, altered)
                with self.assertRaisesRegex(ValueError, "original"):
                    self.invoke()
                self.assertEqual(self.executed(), ["alpha"])
                artifact.write_bytes(original_bytes)
        self.assert_original_untouched()

    def test_misfiled_original_and_segment_receipts_never_receive_credit(self):
        jobs = self.original([("alpha", "failed"), ("beta", None)])
        path = self.folder / "rows" / (runner._rowid(jobs[0]) + ".json")
        original = path.read_bytes()
        for key, value in (("case", "beta"), ("variant", "conversation"), ("model", "other-model"), ("seed", 1)):
            row = json.loads(original)
            row[key] = value
            runner.save(path, row)
            with self.assertRaisesRegex(ValueError, "identity|scheduled"):
                self.invoke()
        path.write_bytes(original)
        self.answers.append("failed")
        self.assertNotEqual(self.invoke(), 0)
        segment_row = Path(self.attempts("alpha")[-1]["row"])
        new = runner.load(segment_row)
        runner.save(segment_row, {**new, "case": "beta", "status": "passed"})
        with self.assertRaisesRegex(ValueError, "identity|scheduled"):
            self.view()
        self.assert_original_untouched()

    def test_invalidated_pass_needs_remediation_before_same_build_retry(self):
        self.original([("alpha", "passed"), ("beta", None)])
        self.current = self.baseline
        reason = "Historical verification accepted unrelated output."
        with self.assertRaises(ValueError):
            self.invoke("--recheck-row", "1", "--reason", reason)
        self.assertEqual(self.view()["counts"], {"needs_recheck": 1, "pending": 1})
        self.assertEqual(self.executed(), [])
        self.answers.extend(["passed", "passed"])
        self.assertEqual(self.invoke("--retry-same-build", "An external fixture was repaired."), 0)
        self.assertEqual(self.executed(), ["alpha", "beta"])
        self.assert_original_untouched()

    def test_source_edit_between_cases_keeps_results_on_their_actual_build(self):
        self.original([("alpha", None), ("beta", None)])
        first_source = self.current

        def corrected():
            self.current = stamp("edited after Alpha")
            return {"status": "passed", "evidence": {"receipt": "alpha-passed"}}

        self.launch.side_effect = lambda segment, lock_fd: rolling.run_segment(segment, self.by_id, self.models)
        self.answers.append(corrected)
        self.assertNotEqual(self.invoke(), 0)
        self.assertEqual(self.executed(), ["alpha"])
        self.assertEqual(self.view()["counts"], {"passed": 1, "pending": 1})
        self.answers.append("passed")
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.attempts("alpha")[0]["source"], first_source)
        self.assertEqual(self.attempts("beta")[0]["source"], self.current)

    def test_valid_pinned_capability_exclusion_and_unavailable_prerequisite_are_distinct(self):
        original = self.original([("pinned-image", "unsupported"), ("alpha", "blocked"), ("beta", None)])
        self.answers.append("blocked")
        self.assertNotEqual(self.invoke(), 0)
        self.assertEqual(self.executed(), ["alpha"])
        view = self.view()
        self.assertEqual([item["job"] for item in view["jobs"]], original)
        self.assertEqual(view["counts"], {"unsupported": 1, "blocked": 1, "pending": 1})
        self.assert_original_untouched()

    def test_supported_repair_cannot_be_closed_by_an_unsupported_verification(self):
        self.original([("alpha", "failed"), ("beta", None)])
        self.answers.append("unsupported")
        self.assertNotEqual(self.invoke(), 0)
        self.assertEqual(self.executed(), ["alpha"])
        self.assertEqual(self.view()["counts"], {"blocked": 1, "pending": 1})

    def test_new_valid_pinned_model_exclusion_does_not_hide_or_halt_supported_work(self):
        self.original([("pinned-image", None), ("beta", None)])
        self.answers.extend(["unsupported", "passed"])
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.executed(), ["pinned-image", "beta"])
        self.assertEqual(self.view()["counts"], {"unsupported": 1, "passed": 1})

    def test_deferred_rows_and_model_selections_wait_without_losing_their_place(self):
        self.model["vision"] = True  # the pinned image check is runnable in this lineup
        self.original([("alpha", "failed"), ("beta", None), ("pinned-image", None), ("gamma", None)])
        with self.assertRaisesRegex(ValueError, "not a model selection"):
            self.invoke("--defer-model", "missing-model")
        self.answers.extend(("passed", "passed"))
        self.assertEqual(self.invoke("--defer-input-row", "1", "--defer-model", "local-test"), 0)
        # The failed row awaiting a decision and the pinned selection were both left alone.
        self.assertEqual(self.executed(), ["beta", "gamma"])
        self.assertEqual(self.view()["counts"], {"failed": 1, "passed": 2, "pending": 1})
        segment = rolling._segment_dirs(rolling._chain(self.folder))[-1]
        saved = runner.load(segment / "manifest.json")
        self.assertEqual((saved["deferred_input_rows"], saved["deferred_models"]), ([1], ["local-test"]))
        self.assertEqual(self.invoke("--defer-input-row", "1", "--defer-model", "local-test"), 1)
        self.assertEqual(self.executed(), ["beta", "gamma"])
        # Omitting the flags returns both to the queue, repairs first.
        self.current = stamp("repair B")
        self.answers.extend(("passed", "passed"))
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.executed(), ["beta", "gamma", "alpha", "pinned-image"])
        self.assertEqual(self.view()["counts"], {"passed": 4})

    def test_an_unattended_segment_continues_past_a_bounded_number_of_failures(self):
        self.original([("alpha", None), ("beta", None), ("gamma", None), ("delta", None), ("epsilon", None)])
        # Two failures are allowed; the third stops the segment, leaving the rest pending.
        self.answers.extend(("failed", "passed", "failed", "failed"))
        self.assertEqual(self.invoke("--keep-going", "2"), 1)
        self.assertEqual(self.executed(), ["alpha", "beta", "gamma", "delta"])
        self.assertEqual(self.view()["counts"], {"failed": 3, "passed": 1, "pending": 1})
        segment = rolling._segment_dirs(rolling._chain(self.folder))[-1]
        self.assertEqual(runner.load(segment / "manifest.json")["failure_budget"], 2)
        # A blocked check stops at once whatever the budget, because the environment is wrong.
        self.current = stamp("repair B")
        self.answers.extend(("passed", "blocked"))
        self.assertEqual(self.invoke("--keep-going", "5"), 2)
        self.assertEqual(self.executed()[4:], ["alpha", "gamma"])
        with self.assertRaisesRegex(ValueError, "--keep-going"):
            self.invoke("--keep-going", "-1")

    def test_recheck_incorrect_historical_pass_with_stated_reason(self):
        self.original([("alpha", None), ("beta", "passed"), ("gamma", "failed")])
        self.answers.extend(["failed"])
        reason = "Historical gate accepted an unverified synthetic value."
        self.assertNotEqual(self.invoke("--recheck-row", "2", "--reason", reason), 0)
        self.assertEqual(self.executed(), ["beta"])
        self.assertIn(reason, json.dumps(self.view()))
        self.assertEqual([a["status"] for a in self.attempts("beta")], ["passed", "failed"])
        self.assert_original_untouched()

    def test_review_later_passing_receipt_after_interruption_and_recover_without_reregistering(self):
        self.original([("alpha", "passed"), ("beta", "passed"), ("gamma", None)])
        chain = self.folder.parent / ("continuation-" + self.folder.name)
        (chain / "segments").mkdir(parents=True)
        legacy_reason = "Original answer used the wrong source."
        legacy = rolling._baseline(self.folder)
        legacy["rechecks"] = {"2": legacy_reason}
        runner.save(chain / "manifest.json", legacy)
        saved_baseline = (chain / "manifest.json").read_bytes()
        self.answers.append("failed")
        self.assertEqual(self.invoke(), 1)
        self.current = stamp("first correction")

        def interrupt():
            raise KeyboardInterrupt

        self.answers.extend(["passed", interrupt])
        with self.assertRaises(KeyboardInterrupt):
            self.invoke()
        self.assertEqual(self.view()["next_position"], 3)
        reviewed_attempt = self.attempts("beta")[-1]
        rowpath = Path(reviewed_attempt["row"])
        receipt = rowpath.read_bytes()
        previous_segments = contents(chain / "segments")
        later_reason = "The answer still offered a command that the user could not run."
        options = ("--recheck-row", "2", "--reason", later_reason)
        self.current = stamp("second correction")
        # Simulate stopping after registration but before a new worker or snapshot exists.
        with patch.object(rolling, "make_snapshot", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.invoke(*options)
        self.assertEqual(contents(chain / "segments"), previous_segments)
        self.assertEqual(self.view()["counts"], {"passed": 1, "needs_recheck": 1, "interrupted": 1})
        self.assertEqual(self.view()["next_position"], 2)
        before = self.attempts("beta")
        self.assertEqual([a["status"] for a in before], ["passed", "failed", "passed"])
        self.assertEqual(before[0]["review"]["reason"], legacy_reason)
        self.assertEqual(before[-1]["review"]["reason"], later_reason)
        self.assertTrue(before[-1]["review"]["created_at"])
        self.assertEqual(before[-1]["review"]["sha256"], hashlib.sha256(receipt).hexdigest())
        review_files = contents(chain / "rechecks")
        self.assertEqual(len(review_files), 1)
        self.answers.extend(["passed", "passed"])
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.executed(), ["beta", "beta", "gamma", "beta", "gamma"])
        self.assertEqual(self.attempts("beta")[:-1], before)
        self.assertEqual(self.view()["counts"], {"passed": 3})
        # Retrying either old command, even on a now-complete matrix, is idempotent.
        self.assertEqual(self.invoke(*options), 0)
        self.assertEqual(self.invoke("--recheck-row", "2", "--reason", legacy_reason), 0)
        self.assertEqual(contents(chain / "rechecks"), review_files)
        self.assertEqual(rowpath.read_bytes(), receipt)
        self.assertEqual((chain / "manifest.json").read_bytes(), saved_baseline)
        self.assert_original_untouched()
        status = io.StringIO()
        with redirect_stdout(status):
            self.assertEqual(self.invoke("--status-row", "2"), 0)
        self.assertLess(status.getvalue().index(legacy_reason), status.getvalue().index(later_reason))
        self.assertIn(before[-1]["review"]["sha256"], status.getvalue())

    def test_missing_or_changed_reviewed_segment_receipt_cannot_be_skipped(self):
        self.original([("alpha", None), ("beta", None)])
        self.answers.extend(["passed", "failed"])
        self.assertEqual(self.invoke(), 1)
        path = Path(self.attempts("alpha")[-1]["row"])
        with self.assertRaisesRegex(ValueError, "corrected build"):
            self.invoke("--recheck-row", "1", "--reason", "The reported success lacks a matching receipt.")
        content = path.read_bytes()
        for replacement in (None, json.dumps({**json.loads(content), "reason": "Altered evidence."}).encode()):
            with self.subTest(deleted=replacement is None):
                if replacement is None:
                    path.unlink()
                else:
                    path.write_bytes(replacement)
                with self.assertRaisesRegex(ValueError, "reviewed passing evidence"):
                    self.invoke("--status")
                with self.assertRaisesRegex(ValueError, "reviewed passing evidence"):
                    self.invoke()
                path.write_bytes(content)
        self.assertEqual(self.view()["next_position"], 1)
        self.assertEqual(self.executed(), ["alpha", "beta"])

    def test_only_later_reviews_interrupt_initial_repair_order_until_resolved(self):
        self.original([("alpha", "failed"), ("beta", "passed"), ("gamma", "passed"), ("delta", None)])
        self.answers.append("failed")
        self.assertEqual(self.invoke("--recheck-row", "2", "--reason", "Original pass has weak evidence."), 1)
        self.assertEqual(self.executed(), ["alpha"])
        self.current = stamp("second build")
        self.answers.append("failed")
        self.assertEqual(self.invoke("--recheck-row", "3", "--reason", "Later inspection found a wrong answer."), 1)
        self.assertEqual(self.executed(), ["alpha", "gamma"])
        self.assertEqual(self.view()["next_position"], 3)
        self.current = stamp("third build")
        self.answers.extend(["passed"] * 4)
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.executed(), ["alpha", "gamma", "gamma", "alpha", "beta", "delta"])

    def test_invalid_recheck_registration_is_reversible_before_first_launch(self):
        self.original([("alpha", "passed"), ("beta", None)])
        for options in (("--recheck-row", "1"), ("--recheck-row", "9", "--reason", "Out of range."),
                        ("--recheck-row", "2", "--reason", "This case never ran.")):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.invoke(*options)
        self.launch.assert_not_called()
        self.answers.extend(["passed", "passed"])
        self.assertEqual(self.invoke("--recheck-row", "1", "--reason", "The recorded answer was not verified."), 0)
        self.assertEqual(self.executed(), ["alpha", "beta"])
        self.assert_original_untouched()

    def test_status_and_lock_contention_never_execute_or_modify_the_matrix(self):
        self.original([("alpha", None), ("beta", "failed")])
        original_tree = contents(self.folder.parent)
        self.assertEqual(self.invoke("--status"), 0)
        self.assertEqual(contents(self.folder.parent), original_tree)
        self.launch.assert_not_called()
        with (self.folder.parent / ".run.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock.write("another-test-run")
            lock.flush()
            busy_tree = contents(self.folder.parent)
            with self.assertRaises(ValueError):
                self.invoke()
            self.assertEqual(contents(self.folder.parent), busy_tree)
        self.launch.assert_not_called()
        self.assert_original_untouched()

    def test_concurrent_invocation_during_an_active_case_cannot_start_a_second_worker(self):
        self.original([("alpha", None), ("beta", None)])

        def already_running():
            info = self.view()
            self.assertTrue(info["active"])
            self.assertEqual(info["counts"], {"running": 1, "pending": 1})
            self.assertEqual(self.invoke("--status"), 0)
            with self.assertRaises(ValueError):
                self.invoke()
            self.assertEqual(self.executed(), ["alpha"])
            return {"status": "failed", "stage": "answer", "reason": "Stop here."}

        self.answers.append(already_running)
        self.assertNotEqual(self.invoke(), 0)
        self.assertEqual(self.executed(), ["alpha"])
        self.assertEqual(self.view()["counts"], {"failed": 1, "pending": 1})
        self.assert_original_untouched()

    def test_changed_model_configuration_cannot_be_confused_with_source_repair(self):
        self.original([("alpha", "failed"), ("beta", None)])
        self.configuration = "2" * 64
        with self.assertRaises(ValueError):
            self.invoke()
        self.launch.assert_not_called()
        self.assert_original_untouched()

    def test_crash_during_case_retains_interruption_and_recovers_on_same_source(self):
        self.original([("alpha", None), ("beta", None)])
        # A hard exit after the running row is persisted bypasses all Python finally blocks.
        def crash():
            os._exit(79)

        self.answers.append(crash)
        child = multiprocessing.get_context("fork").Process(target=self.invoke)
        child.start()
        self.addCleanup(child.close)
        child.join(5)
        if child.is_alive():
            child.kill()
            child.join()
            self.fail("Synthetic crash worker did not exit.")
        self.assertEqual(child.exitcode, 79)
        self.assertEqual(self.view()["counts"], {"interrupted": 1, "pending": 1})
        self.answers.clear()
        self.answers.extend(["passed", "passed"])
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.executed(), ["alpha", "beta"])
        attempts = self.attempts("alpha")
        self.assertEqual([a["status"] for a in attempts], ["interrupted", "passed"])
        self.assertEqual([a["source"] for a in attempts], [self.current, self.current])
        self.assertNotEqual(attempts[0]["segment"], attempts[1]["segment"])
        self.assert_original_untouched()

    def test_frozen_child_retains_gpu_lock_if_launcher_dies_mid_case(self):
        # Use the real subprocess launcher and a frozen module that only waits on a file.
        # A second exclusive lock must fail even after the original parent FD is gone.
        segment = self.folder.parent / "fake-segment"
        package = segment / "checkout" / "tests" / "live_assistant"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        (package / "rolling.py").write_text(textwrap.dedent("""\
            from pathlib import Path
            import sys, time
            folder = Path(sys.argv[1])
            (folder / "child-ready").touch()
            deadline = time.monotonic() + 8
            while not (folder / "child-release").exists() and time.monotonic() < deadline:
                time.sleep(.01)
            (folder / "child-finished").touch()
        """))
        lock_path = self.folder.parent / ".run.lock"

        def start():
            with lock_path.open("w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                launch_frozen_worker(segment, lock.fileno())

        def wait_for(name):
            deadline = time.monotonic() + 5
            while not (segment / name).exists() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue((segment / name).exists(), name)

        launcher = multiprocessing.get_context("fork").Process(target=start)
        launcher.start()
        try:
            wait_for("child-ready")
            launcher.kill()
            launcher.join(3)
            self.assertFalse(launcher.is_alive())
            with lock_path.open() as contender:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            (segment / "child-release").touch()
            if launcher.is_alive():
                launcher.kill()
                launcher.join(3)
            launcher.close()
        wait_for("child-finished")
        with lock_path.open() as contender:
            deadline = time.monotonic() + 3
            while True:
                try:
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        self.fail("The synthetic child kept the GPU lock after finishing.")
                    time.sleep(.01)

    def test_new_quick_runs_and_unfiltered_full_enable_stop_on_issue(self):
        with (patch.object(snapshot, "make_snapshot", side_effect=self.freeze_snapshot),
              patch.object(runner.inventory, "audit", return_value={"tasks": len(self.cases), "errors": [], "unmapped": []}),
              patch.object(runner.inventory, "external_coverage", return_value={}),
              patch.object(runner.subprocess, "call", return_value=0) as worker):
            for args, scope in ((["full"], "full"), (["quick"], "quick"), (["quick", "--case", "beta"], "filtered")):
                with self.subTest(args=args):
                    self.assertEqual(runner.main(args), 0)
                    folder = Path(worker.call_args.args[0][-1])
                    manifest = runner.load(folder / "manifest.json")
                    self.assertEqual(manifest["scope"], scope)
                    self.assertIs(manifest.get("stop_on_issue"), True)
                    self.assertEqual(rolling.view(folder)["jobs"][0]["status"], "pending")
                    ids = ["beta"] if scope == "filtered" else []
                    jobs = runner.schedule(self.cases, self.models, args[0], ids=ids)
                    self.assertEqual(manifest["jobs"], [list(job) for job in jobs])

    def test_bounded_quick_continuation_releases_gpu_after_repair_then_runs_next_check(self):
        self.original([("alpha", "passed"), ("beta", "failed"), ("gamma", None)])
        path = self.folder / "manifest.json"
        runner.save(path, {**runner.load(path), "mode": "quick", "scope": "filtered", "stop_on_issue": True})
        self.frozen = contents(self.folder)
        self.answers.append("passed")
        self.assertEqual(self.invoke("--max-checks", "1"), 0)
        self.assertEqual(self.executed(), ["beta"])
        self.assertEqual([item["status"] for item in self.view()["jobs"]], ["passed", "passed", "pending"])
        for args in (("--max-checks", "0"), ("--status", "--max-checks", "1")):
            with self.assertRaisesRegex(ValueError, "max-checks"):
                self.invoke(*args)
        self.answers.append("passed")
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.executed(), ["beta", "gamma"])
        self.assert_original_untouched()

    def test_new_full_manifest_stops_before_next_row_for_failure_or_blocked_prerequisite(self):
        jobs = self.original([("alpha", None), ("beta", None), ("gamma", None)])
        manifest = {**runner.load(self.folder / "manifest.json"), "stop_on_issue": True}
        path = self.folder / "rows" / (runner._rowid(jobs[0]) + ".json")
        for status in ("failed", "blocked"):
            with self.subTest(status=status):
                self.executions.clear()
                self.answers.append(status)
                self.assertNotEqual(runner.perform(self.folder, manifest, self.by_id, self.models), 0)
                self.assertEqual(self.executed(), ["alpha"])
                self.assertEqual(runner.load(path)["status"], status)
                self.assertEqual(list((self.folder / "rows").iterdir()), [path])
                path.unlink()

    def test_ordinary_resume_still_skips_existing_failures(self):
        jobs = self.original([("alpha", "failed"), ("beta", None)])
        manifest = runner.load(self.folder / "manifest.json")
        failed_path = self.folder / "rows" / (runner._rowid(jobs[0]) + ".json")
        original = failed_path.read_bytes()
        self.answers.append("passed")
        self.assertEqual(runner.perform(self.folder, manifest, self.by_id, self.models), 1)
        self.assertEqual(self.executed(), ["beta"])
        self.assertEqual(failed_path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
