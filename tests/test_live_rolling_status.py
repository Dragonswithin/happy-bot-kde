"""Read-only views of original and repaired acceptance attempts."""

import contextlib
import io
import unittest

from live_assistant import rolling_status


class RollingStatusTests(unittest.TestCase):
    def setUp(self):
        source = {"revision": "a" * 40, "source_digest": "1" * 64}
        fix = {"revision": "a" * 40, "source_digest": "2" * 64}
        self.view = {
            "original": "test-run", "original_source": source, "planned": 3, "active": False, "seed": 19,
            "segments": [{"id": "s1", "source": fix, "schedule_count": 3}],
            "counts": {"passed": 1, "blocked": 1, "unsupported": 1}, "next_position": 2,
            "jobs": [
                {"position": 1, "job": ["mail-test", "clear", "@routed"], "status": "passed", "attempts": [
                    {"source": source, "segment": "original", "row": "/original/1", "status": "failed",
                     "reason": "Wrong file", "seed": 4387},
                    {"source": fix, "segment": "s1", "row": "/retake/1", "status": "passed", "seed": 4387}]},
                {"position": 2, "job": ["work-test", "typo", "@routed"], "status": "blocked",
                 "recheck_reason": "State readback was missing", "attempts": [
                     {"source": source, "segment": "original", "row": "/original/2", "status": "passed"},
                     {"source": fix, "segment": "s1", "row": "/retake/2", "status": "blocked", "reason": "Guest offline"}]},
                {"position": 3, "job": ["vision-test", "clear", "text-only"], "status": "unsupported", "attempts": []},
            ],
        }

    def shown(self, position=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rolling_status.display(self.view, position)
        return out.getvalue()

    def test_status_shows_cursor_settled_counts_and_prior_evidence(self):
        status = self.shown()
        self.assertIn("1 passed across recorded builds, 1 unsupported, 1 remaining of 3", status)
        self.assertIn("Runner idle.", status)
        self.assertIn("Next check  #2  work-test / typo / @routed  [blocked]", status)
        self.assertIn("State readback was missing", status)
        self.assertIn("Guest offline", status)
        self.assertIn("/original/2", status)
        self.assertIn("/retake/2", status)
        self.assertIn("failed → passed", status)
        self.assertIn("continue-matrix test-run --status-row N", status)

    def test_row_keeps_each_full_build_digest_even_when_revisions_match(self):
        status = self.shown(1)
        self.assertIn("1" * 64, status)
        self.assertIn("2" * 64, status)
        self.assertIn("Matrix seed 19", status)
        self.assertEqual(status.count("fixture seed 4387"), 2)
        self.assertLess(status.index("/original/1"), status.index("/retake/1"))
        self.assertNotIn("/original/2", status)
        with self.assertRaisesRegex(ValueError, "1 to 3"):
            self.shown(4)

    def test_running_and_unstarted_positions_are_distinct(self):
        self.view.update(active=True, next_position=3)
        self.view["jobs"][2]["status"] = "running"
        self.view["counts"] = {"passed": 1, "blocked": 1, "running": 1}
        self.assertIn("In progress  #3", self.shown())
        self.view["next_position"] = 2
        self.assertIn("In progress  #3", self.shown())
        self.assertIn("Continuation cursor  #2", self.shown())
        self.view["jobs"][2]["status"] = "pending"
        self.assertIn("No recorded attempt", self.shown(3))
