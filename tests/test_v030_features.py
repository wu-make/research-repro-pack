from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from researchpack.config import load_project_config
from researchpack.environment import DEPENDENCY_HASH_MAX_BYTES, _package_managers, collect_dependency_files, resolve_command_executable
from researchpack.exporter import _copy_project_files
from researchpack.models import RunConfig
from researchpack.recorder import RunRecorder
from researchpack.utils import redact_command, redact_environment, redact_text


class V030FeatureTests(unittest.TestCase):
    def test_sensitive_command_and_environment_values_are_redacted(self):
        command = [sys.executable, "train.py", "--api-key=abc123", "--password", "secret-value", "--epochs", "3"]
        safe = redact_command(command)
        self.assertNotIn("abc123", safe)
        self.assertNotIn("secret-value", safe)
        self.assertEqual(safe[-1], "3")
        custom = redact_command(["train.py", "--projectcode", "custom-secret"], ("projectcode",))
        self.assertNotIn("custom-secret", custom)
        self.assertEqual(redact_command(["train.py", "--token", "--epochs", "3"]), ["train.py", "--token", "--epochs", "3"])
        env = redact_environment({"SAFE_VALUE": "visible", "MY_TOKEN": "hidden"})
        self.assertEqual(env["SAFE_VALUE"], "visible")
        self.assertEqual(env["MY_TOKEN"], "<redacted>")
        self.assertEqual(
            redact_text('API_TOKEN=abc123 password=\'raw secret\' "token": "json-secret" https://user:pass@example.invalid/org/path'),
            'API_TOKEN=<redacted> password=<redacted> "token": <redacted> https://<redacted>@example.invalid/org/path',
        )
        escaped = json.dumps({"api_token": 'raw"secret'})
        safe_escaped = redact_text(escaped)
        self.assertEqual(safe_escaped, '{"api_token": <redacted>}')
        self.assertNotIn("raw", safe_escaped)
        self.assertNotIn("secret", safe_escaped)

    def test_include_data_copies_data_directories_only_when_requested(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "project"
            project.mkdir()
            (project / "data").mkdir()
            (project / "data" / "sample.csv").write_text("x\n1\n", encoding="utf-8")
            (project / "script.py").write_text("print('ok')\n", encoding="utf-8")
            without_data = Path(directory) / "without-data"
            with_data = Path(directory) / "with-data"
            _copy_project_files(project, without_data, include_data=False, max_hash_bytes=1024)
            _copy_project_files(project, with_data, include_data=True, max_hash_bytes=1024)
            self.assertFalse((without_data / "data" / "sample.csv").exists())
            self.assertTrue((with_data / "data" / "sample.csv").exists())

    def test_dependency_files_redact_credentials_and_include_project_config(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "researchpack.toml").write_text("[run]\nstore = '.researchpack'\n", encoding="utf-8")
            (project / "requirements.txt").write_text(
                "private @ https://user:raw-password@example.invalid/pkg\nAPI_TOKEN=raw-token\n",
                encoding="utf-8",
            )
            (project / "Cargo.lock").write_text("name = 'example'\n", encoding="utf-8")
            (project / "go.sum").write_text("example.invalid/module v1.0.0 h1:abc\n", encoding="utf-8")
            (project / "node_modules").mkdir()
            (project / "node_modules" / "package-lock.json").write_text('"token": "should-not-be-scanned"', encoding="utf-8")
            (project / "build").mkdir()
            (project / "build" / "requirements.txt").write_text("hidden-package==1.0\n", encoding="utf-8")
            files = {item["path"]: item["content"] for item in collect_dependency_files(project)}
            self.assertIn("researchpack.toml", files)
            self.assertIn("Cargo.lock", files)
            self.assertIn("go.sum", files)
            self.assertNotIn("node_modules/package-lock.json", files)
            self.assertNotIn("build/requirements.txt", files)
            self.assertNotIn("raw-password", files["requirements.txt"])
            self.assertNotIn("raw-token", files["requirements.txt"])

    def test_binary_lockfiles_are_audited_without_decoding_content(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "bun.lockb").write_bytes(b"BUN\x00raw-secret")
            files = {item["path"]: item for item in collect_dependency_files(project)}
            self.assertTrue(files["bun.lockb"]["binary"])
            self.assertNotIn("raw-secret", json.dumps(files["bun.lockb"]))

    def test_binary_dependency_hash_uses_bounded_read_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "bun.lockb").write_bytes(b"BUN\x00raw-secret")
            with patch("researchpack.environment.sha256_file", return_value=("digest", "full", 14)) as hasher:
                files = collect_dependency_files(project)
            hasher.assert_called_once_with(project / "bun.lockb", max_bytes=DEPENDENCY_HASH_MAX_BYTES)
            self.assertEqual(files[0]["hash_max_bytes"], DEPENDENCY_HASH_MAX_BYTES)

    def test_dependency_scan_bounds_aggregate_sample_memory(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "Cargo.lock").write_text("x" * 256, encoding="utf-8")
            (project / "requirements.txt").write_text("y" * 256, encoding="utf-8")
            records = collect_dependency_files(project, max_total_bytes=128)
            cargo = next(item for item in records if item["path"] == "Cargo.lock")
            summary = next(item for item in records if item.get("skipped"))
            self.assertEqual(cargo["sampled_bytes"], 128)
            self.assertTrue(cargo["content_truncated"])
            self.assertEqual(summary["reason"], "dependency_scan_size_cap")
            self.assertEqual(summary["sampled_bytes"], 128)

    def test_dependency_scan_bounds_file_count(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "a.txt").write_text("ignore", encoding="utf-8")
            (project / "requirements.txt").write_text("a==1\n", encoding="utf-8")
            (project / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
            records = collect_dependency_files(project, max_files=1)
            self.assertEqual([item["path"] for item in records if not item.get("skipped")], ["pyproject.toml"])
            summary = next(item for item in records if item.get("skipped"))
            self.assertEqual(summary["reason"], "dependency_scan_file_cap")
            self.assertEqual(summary["scanned_files"], 1)
            self.assertEqual(summary["max_files"], 1)

    def test_runtime_executable_resolution_uses_command_and_path(self):
        self.assertEqual(resolve_command_executable([sys.executable], dict()), sys.executable)
        self.assertEqual(
            os.path.normcase(resolve_command_executable(["python"], {"PATH": str(Path(sys.executable).parent)})),
            os.path.normcase(sys.executable),
        )

    def test_environment_does_not_probe_arbitrary_experiment_executables(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            with patch("researchpack.environment.resolve_command_executable", return_value=str(project / "experiment")), patch(
                "researchpack.environment.run_capture"
            ) as run_capture:
                packages = _package_managers(project, ["experiment"], {"PATH": ""}, (), ())
            self.assertEqual(packages["command_executable"], str(project / "experiment"))
            self.assertNotIn("runtime_version", packages)
            run_capture.assert_not_called()

    def test_project_config_loads_run_table(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "researchpack.toml").write_text(
                "[run]\nstore = 'records'\nmax_hash_mb = 8\ndependency_scan_max_mb = 2\ndependency_scan_max_files = 7\nsource_inventory_max_files = 3\ntimeout_seconds = 12\nredact_names = ['wandb']\n",
                encoding="utf-8",
            )
            config = load_project_config(project)
            self.assertEqual(config["store"], "records")
            self.assertEqual(config["max_hash_mb"], 8)
            self.assertEqual(config["dependency_scan_max_mb"], 2)
            self.assertEqual(config["dependency_scan_max_files"], 7)
            self.assertEqual(config["source_inventory_max_files"], 3)
            self.assertEqual(config["timeout_seconds"], 12)
            self.assertEqual(config["redact_names"], ["wandb"])

    def test_cli_uses_configured_store(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "project"
            project.mkdir()
            (project / "researchpack.toml").write_text("[run]\nstore = 'records'\ndependency_scan_max_files = 7\n", encoding="utf-8")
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
            run_dir = Path(run_line.split(":", 1)[1].strip())
            environment = json.loads((run_dir / "environment.json").read_text(encoding="utf-8"))
            run_config = json.loads((run_dir / "run_config.json").read_text(encoding="utf-8"))
            self.assertEqual(run_config["dependency_scan_max_files"], 7)
            self.assertEqual(environment["researchpack"]["dependency_scan_max_files"], 7)
            self.assertEqual(os.path.normcase(environment["runtime"]["python_executable"]), os.path.normcase(sys.executable))
            self.assertIn("runtime_version", environment["packages"])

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
            self.assertEqual(run["schema_version"], "0.2")
            self.assertTrue(run["termination"]["attempted"])
            self.assertTrue(run["termination"]["succeeded"])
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
