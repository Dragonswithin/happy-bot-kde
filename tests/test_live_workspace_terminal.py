"""Exercise both project-command paths in the acceptance namespace with scripted tool requests."""
import json
from pathlib import Path
import random
import shutil
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from fake_model_service import FakeModelService, chunks_for
from live_assistant import engine, services, workspace_cases


@unittest.skipUnless(shutil.which("bwrap"), "Bubblewrap is required for the namespace fixture")
class ProjectCommandTests(unittest.TestCase):
    def test_command_and_headless_terminal_both_run_the_project_with_approval(self):
        service = FakeModelService()
        self.addCleanup(service.close)
        seed = 81
        count = random.Random(seed).randrange(1000, 9999)
        case = next(c for c in workspace_cases.cases() if c.id == "project-command")
        target = {"fixture": {"model": "fake-model", "base_url": service.base_url, "provider": "openai_compatible"}}
        for tool, invocation in (("run_command", "python3 count_crates.py"), ("run_in_terminal", "./count_crates.py")):
            with self.subTest(tool=tool), patch.object(engine, "selection", return_value=(target, False)):
                cmd = ("test ! -e /relay/model && test ! -e /suite/tests/live_assistant/workspace_cases.py "
                       "&& test ! -e /tmp/runtime/happy-bot/token && " + invocation)
                service.replies.extend([chunks_for("", [("execute", tool, json.dumps({"command": cmd}))]),
                                        chunks_for(f"The script counted {count} crates.")])
                row = engine.run(case, "clear", "fixture", seed)
                if "No permissions to create" in row["reason"]:
                    self.skipTest("Unprivileged Linux namespaces unavailable")
                self.assertEqual(row["status"], "passed", row["reason"] + str(row["evidence"].get("results")))
                evidence = row["evidence"]
                self.assertIn("allow", evidence["decisions"])
                result, = evidence["results"]
                self.assertTrue(result["ok"])
                self.assertEqual(result["name"], tool)
                self.assertIn(f"Inventory total: {count} crates", result["text"].splitlines())
                status = "[finished with exit status 0]" if tool == "run_in_terminal" else "[exit status 0]"
                self.assertIn(status, result["text"])


    def test_shell_git_patches_are_grounded_in_the_actual_index_and_worktree(self):
        service = FakeModelService()
        self.addCleanup(service.close)
        case = next(c for c in services.cases() if c.id == "git-changes")
        retries, timeout = services.Fixtures(case, 43).values
        answer = f"Staged: retries is now {retries}. Unstaged: timeout_seconds is now {timeout}."
        target = {"fixture": {"model": "fake-model", "base_url": service.base_url, "provider": "openai_compatible"}}
        sequences = (
            [("git_diff", {"scope": "both", "file": "settings.conf"})],
            [("run_command", {"command": "git status && git --no-pager diff --staged --full-index && git -C . diff --full-index -- settings.conf"})],
            [("run_in_terminal", {"command": "git diff -U0 -- settings.conf; git diff --cached --full-index"})],
            [("git_diff", {"repository": ".", "scope": "staged"}), ("run_in_terminal", {"command": "git diff"})],
        )
        for sequence in sequences:
            with self.subTest(sequence=sequence), patch.object(engine, "selection", return_value=(target, False)):
                for i, (name, args) in enumerate(sequence):
                    service.replies.append(chunks_for("", [(f"read{i}", name, json.dumps(args))]))
                service.replies.append(chunks_for(answer))
                row = engine.run(case, "clear", "fixture", 43)
                if "No permissions to create" in row["reason"]:
                    self.skipTest("Unprivileged Linux namespaces unavailable")
                results = row["evidence"]["results"]
                self.assertEqual(row["status"], "passed", row["reason"] + str(results))
                self.assertEqual([r["name"] for r in results if r["ok"]], [name for name, _ in sequence])
                output = "\n".join(r["text"] for r in results).splitlines()
                if sequence[0][0] == "run_command":
                    self.assertGreater(len(results[0]["text"]), 600)
                self.assertIn(f"+retries={retries}", output)
                self.assertIn(f"+timeout_seconds={timeout}", output)
        # If the model stops after one built-in read, Happy Bot does not fetch the other patch for it:
        # the only call is the model's own, and a correct guess still fails the evidence check.
        with patch.object(engine, "selection", return_value=(target, False)):
            service.replies.extend([chunks_for("", [("partial", "git_diff", '{"scope":"staged"}')]), chunks_for(answer)])
            row = engine.run(case, "clear", "fixture", 43)
        self.assertEqual(row["status"], "failed")
        self.assertIn("both actual Git patches", row["reason"])
        calls = row["evidence"]["calls"]
        self.assertEqual([(c["name"], c["arguments"]["scope"], c["origin"]) for c in calls],
                         [("git_diff", "staged", "model")])
        # A correct guess after a terminal read of only one side still fails the evidence check.
        with patch.object(engine, "selection", return_value=(target, False)):
            service.replies.extend([chunks_for("", [("partial-shell", "run_command", '{"command":"git diff --cached"}')]),
                                    chunks_for(answer)])
            row = engine.run(case, "clear", "fixture", 43)
        self.assertEqual(row["status"], "failed")
        self.assertIn("both actual Git patches", row["reason"])
