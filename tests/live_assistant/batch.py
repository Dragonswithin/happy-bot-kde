"""Execute the saved matrix from its private source snapshot while the launcher holds the run lock."""

import os
import sys
from pathlib import Path

from . import engine, runner


def main(run_dir):
    folder = Path(run_dir)
    if runner.ROOT != folder / "checkout" or not runner._run_active(folder):
        raise ValueError("Start the saved run through scripts/test_assistant.py")
    manifest = runner.load(folder / "manifest.json")
    if engine.config_signature() != manifest["configuration"]:
        raise ValueError("Local model configuration changed while starting this run.")
    launcher = os.environ.get("HAPPY_BOT_ACCEPTANCE_LAUNCHER_PID") if manifest.get("stop_on_issue") else None
    from . import gate  # the gate's requests are not in the matrix's catalog
    cases = [*runner.all_cases(), *gate.cases()]
    return runner.perform(folder, manifest, {c.id: c for c in cases}, engine.models(),
                          parent_pid=int(launcher) if launcher else None)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
