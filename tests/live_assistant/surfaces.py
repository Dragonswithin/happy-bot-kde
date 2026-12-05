"""Run the app's ordinary tests in a separate session and report individual outcomes."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
QUICK_PYTHON = (
    "test_ask_endpoint.AskEndpointTests.test_instant_file_search_returns_index_results_without_using_the_configured_model",
    "test_system_sensors", "test_mascot_nudges", "test_notifications", "test_voice", "test_routine_events",
)
QUICK_QML = ("SetupOverview", "RewriteShortcut", "StartTiles", "Notifications")


class Records(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.rows = []

    def _record(self, test, status, detail=""):
        self.rows.append({"test": test.id(), "status": status, "detail": detail})

    def addSuccess(self, test):
        super().addSuccess(test)
        self._record(test, "passed")

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self._record(test, "unsupported", reason)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._record(test, "failed", self.failures[-1][1][-2400:])

    def addError(self, test, err):
        super().addError(test, err)
        self._record(test, "failed", self.errors[-1][1][-2400:])

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self._record(subtest, "failed", str(err[1]))

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self._record(test, "failed", "unexpected success")

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self._record(test, "unsupported", "known failure: " + str(err[1]))


def python_cases(mode, output):
    sys.path.insert(0, str(ROOT / "tests"))
    loader = unittest.defaultTestLoader
    suite = loader.discover(str(ROOT / "tests")) if mode == "full" else loader.loadTestsFromNames(QUICK_PYTHON)
    records = Records()
    suite.run(records)
    Path(output).write_text(json.dumps(records.rows))
    return int(not records.wasSuccessful())


def _qml_results(path):
    rows = []
    for test in ET.parse(path).iter("TestFunction"):
        name = test.get("name", "")
        by_tag = {}
        for record in test:
            kind = record.get("type")
            if record.tag not in ("Incident", "Message") or kind not in ("pass", "fail", "fatal", "xpass", "skip", "xfail"):
                continue
            by_tag.setdefault(record.findtext("DataTag", ""), []).append(record)
        for tag, events in by_tag.items():
            failed = next((e for e in events if e.get("type") in ("fail", "fatal", "xpass")), None)
            skipped = next((e for e in events if e.get("type") in ("skip", "xfail")), None)
            if name.split("::")[-1] in {"initTestCase", "cleanupTestCase"} and failed is None:
                continue
            detail = failed if failed is not None else skipped
            status = "failed" if failed is not None else "unsupported" if skipped is not None else "passed"
            rows.append({"test": f"{name}[{tag}]" if tag else name, "status": status,
                         "detail": detail.findtext("Description", "") if detail is not None else "",
                         "line": detail.get("line", "") if detail is not None else ""})
    return rows


def run(kind, mode):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
               PYTHONPATH=os.pathsep.join(str(ROOT / d) for d in ("src", "tests")))
    with tempfile.TemporaryDirectory(prefix="hb-surfaces-") as temp:
        if kind == "python":
            output = Path(temp) / "python.json"
            commands = [([sys.executable, str(Path(__file__).resolve()), mode, str(output)], output)]
        else:
            runner = shutil.which("qmltestrunner6") or "/usr/lib/qt6/bin/qmltestrunner"
            if not Path(runner).is_file():
                return {"status": "blocked", "reason": "Qt 6 qmltestrunner is unavailable"}
            inputs = [ROOT / "tests"] if mode == "full" else [ROOT / "tests" / f"tst_{name}.qml" for name in QUICK_QML]
            commands = []
            for index, source in enumerate(inputs):
                output = Path(temp) / f"qml-{index}.xml"
                commands.append(([runner, "-input", str(source), "-o", f"{output},xml"], output))
        rows = []
        for command, output in commands:
            completed = subprocess.run([str(ROOT / "scripts/test_session.sh"), *command], cwd=ROOT, env=env,
                                       capture_output=True, timeout=1200)
            try:
                named = json.loads(output.read_text()) if kind == "python" else _qml_results(output)
            except (ValueError, OSError, ET.ParseError) as exc:
                return {"status": "blocked", "reason": f"Missing test results ({exc})", "evidence": {
                    "tests": rows, "diagnostic": completed.stderr.decode(errors="replace")[-1600:]}}
            rows.extend(named)
            if not named or completed.returncode and not any(row["status"] == "failed" for row in named):
                return {"status": "blocked", "reason": f"The {kind} test process did not finish cleanly",
                        "evidence": {"tests": rows, "exit_code": completed.returncode}}
        failed = sum(row["status"] == "failed" for row in rows)
        status = "failed" if failed else "passed" if any(row["status"] == "passed" for row in rows) else "blocked"
        return {"status": status, "reason": f"{failed} failed" if failed else "", "stage": "app integration",
                "evidence": {"tests": rows, "lane": "Python integration" if kind == "python" else "offscreen Plasma UI"}}


if __name__ == "__main__":
    sys.exit(python_cases(*sys.argv[1:]))
