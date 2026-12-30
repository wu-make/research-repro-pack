from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from researchpack.language_hooks import prepare_language_hooks
from researchpack.schema import is_valid_run_manifest, validate_run_manifest


class V040FeatureTests(unittest.TestCase):
    def test_schema_accepts_current_manifest_and_legacy_manifest(self):
        current = {
            "schema_version": "0.2",
            "run_id": "run-1",
            "status": "succeeded",
            "command": ["python", "train.py"],
            "timed_out": False,
            "termination": {"requested": False, "attempted": False, "succeeded": False, "method": None},
        }
        legacy = {"schema_version": "0.1", "run_id": "run-legacy", "status": "failed", "command": ["Rscript"], "timed_out": False}
        self.assertTrue(is_valid_run_manifest(current))
        self.assertTrue(is_valid_run_manifest(legacy))
        self.assertIn("unsupported schema_version", validate_run_manifest({"schema_version": "9.9"})[0])
        malformed = dict(current, duration_seconds=True)
        self.assertTrue(any("duration_seconds" in error for error in validate_run_manifest(malformed)))
        self.assertTrue(any("duration_seconds" in error for error in validate_run_manifest(dict(current, duration_seconds=float("nan")))))
        self.assertTrue(any("duration_seconds" in error for error in validate_run_manifest(dict(current, duration_seconds=float("inf")))))

    def test_validate_command_accepts_recorded_run(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "project"
            project.mkdir()
            (project / "script.py").write_text("print('ok')\n", encoding="utf-8")
            completed = subprocess.run(
                [sys.executable, "-m", "researchpack", "run", "--project", str(project), "--", sys.executable, "script.py"],
                cwd=Path(__file__).resolve().parents[1],
                text=True,
                capture_output=True,
                timeout=60,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            run_dir = Path(next(line for line in completed.stdout.splitlines() if line.startswith("run_dir:")).split(":", 1)[1].strip())
            run_id = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["run_id"]
            validated = subprocess.run(
                [sys.executable, "-m", "researchpack", "validate", "--project", str(project), "--run", run_id],
                cwd=Path(__file__).resolve().parents[1],
                text=True,
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(validated.returncode, 0, validated.stderr)
            self.assertTrue(json.loads(validated.stdout)["valid"])

    def test_language_hooks_escape_and_close_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory)
            prepare_language_hooks(run_dir, ["Rscript", "analysis.R"])
            profile = (run_dir / "researchpack_profile.R").read_text(encoding="utf-8")
            self.assertIn("tryCatch", profile)
            self.assertIn("gsub(\"\\\\n\"", profile)
            prepare_language_hooks(run_dir, ["matlab", "-batch", "run('analysis.m')"])
            logger = (run_dir / "researchpack_log_file.m").read_text(encoding="utf-8")
            self.assertIn("builtin('fclose', fid);", logger)
            self.assertIn("safe_mode", logger)


if __name__ == "__main__":
    unittest.main()
