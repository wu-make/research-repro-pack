from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from researchpack.config import load_project_config
from researchpack.models import RunConfig
from researchpack.recorder import RunRecorder
from researchpack.utils import redact_command, redact_environment


class V030FeatureTests(unittest.TestCase):
    def test_sensitive_command_and_environment_values_are_redacted(self):
        command = [sys.executable, "train.py", "--api-key=abc123", "--password", "secret-value", "--epochs", "3"]
        safe = redact_command(command)
        self.assertNotIn("abc123", safe)
        self.assertNotIn("secret-value", safe)
        self.assertEqual(safe[-1], "3")
        custom = redact_command(["train.py", "--projectcode", "custom-secret"], ("projectcode",))
        self.assertNotIn("custom-secret", custom)
        env = redact_environment({"SAFE_VALUE": "visible", "MY_TOKEN": "hidden"})
        self.assertEqual(env["SAFE_VALUE"], "visible")
        self.assertEqual(env["MY_TOKEN"], "<redacted>")

    def test_project_config_loads_run_table(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "researchpack.toml").write_text(
                "[run]\nstore = 'records'\nmax_hash_mb = 8\ntimeout_seconds = 12\nredact_names = ['wandb']\n",
                encoding="utf-8",
            )
            config = load_project_config(project)
            self.assertEqual(config["store"], "records")
            self.assertEqual(config["max_hash_mb"], 8)
            self.assertEqual(config["timeout_seconds"], 12)
            self.assertEqual(config["redact_names"], ["wandb"])

    def test_cli_uses_configured_store(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "project"
            project.mkdir()
            (project / "researchpack.toml").write_text("[run]\nstore = 'records'\n", encoding="utf-8")
            (project / "script.py").write_text("print('ok')\n", encoding="utf-8")
            repo = Path(__file__).resolve().parents[1]
            completed = subprocess.run(
                [sys.executable, "-m", "researchpack", "run", "--project", str(project), "--", sys.executable, "script.py"],
                cwd=repo,
                text=True,
                capture_output=True,
                timeout=60,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            run_line = next(line for line in completed.stdout.splitlines() if line.startswith("run_dir:"))
            self.assertIn("records", run_line)

    def test_timeout_terminates_process_tree_and_records_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "project"
            project.mkdir()
            result = RunRecorder(
                RunConfig(
                    project,
                    Path(directory) / "store",
                    (sys.executable, "-c", "import time; time.sleep(10)"),
                    timeout_seconds=0.2,
                )
            ).run()
            run = json.loads((Path(result["run_dir"]) / "run.json").read_text(encoding="utf-8"))
            self.assertTrue(run["timed_out"])
            self.assertTrue(any("timeout" in warning.lower() for warning in run["warnings"]))
            self.assertLess(run["duration_seconds"], 8)

    def test_run_manifests_do_not_keep_secret_command_values(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "project"
            project.mkdir()
            (project / "script.py").write_text(
                "import os, sys\nfrom researchpack import record_param\nrecord_param('api_key', 'raw-explicit-secret')\nprint(os.environ['CUSTOM_SECRET'])\nprint(sys.argv[-1])\nprint('ok')\n",
                encoding="utf-8",
            )
            repo = Path(__file__).resolve().parents[1]
            result = RunRecorder(
                RunConfig(
                    project,
                    Path(directory) / "store",
                    (sys.executable, "script.py", "--token", "raw-secret"),
                    env_overrides={"CUSTOM_SECRET": "raw-env-secret", "PYTHONPATH": str(repo)},
                )
            ).run()
            run_dir = Path(result["run_dir"])
            for name in ("run.json", "run_config.json", "environment.json", "parameters.json", "runtime_events.jsonl"):
                text = (run_dir / name).read_text(encoding="utf-8")
                self.assertNotIn("raw-secret", text, name)
                self.assertNotIn("raw-env-secret", text, name)
                self.assertNotIn("raw-explicit-secret", text, name)


if __name__ == "__main__":
    unittest.main()
