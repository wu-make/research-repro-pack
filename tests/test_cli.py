from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class CliExitCodeTests(unittest.TestCase):
    def test_module_cli_propagates_experiment_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "project"
            project.mkdir()
            store = Path(directory) / "store"
            repo = Path(__file__).resolve().parents[1]
            completed = subprocess.run(
                [sys.executable, "-m", "researchpack", "run", "--project", str(project), "--store", str(store), "--", sys.executable, "-c", "import sys; sys.exit(7)"],
                cwd=repo,
                text=True,
                capture_output=True,
                timeout=60,
            )
            self.assertEqual(completed.returncode, 7, completed.stderr)
            run_line = next(line for line in completed.stdout.splitlines() if line.startswith("run_dir:"))
            run_dir = Path(run_line.split(":", 1)[1].strip())
            run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(run["status"], "failed")
            self.assertEqual(run["returncode"], 7)


if __name__ == "__main__":
    unittest.main()
