from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from researchpack.exporter import _portable_command, _reproduce_scripts, _sanitize_path_value, _sanitize_text, export_run
from researchpack.environment import collect_dependency_files
from researchpack.inventory import snapshot_files, source_inventory
from researchpack.models import RunConfig
from researchpack.recorder import RunRecorder
from researchpack.report import build_report, write_report
from researchpack.utils import is_link_or_reparse_point


class RuntimeCaptureTests(unittest.TestCase):
    def test_report_survives_malformed_manifest_field_types(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory)
            (run_dir / "run.json").write_text(json.dumps({"command": "not-a-list", "warnings": "warning", "status": "failed"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": [], "git": []}), encoding="utf-8")
            (run_dir / "data_usage.json").write_text(json.dumps(["bad-entry"]), encoding="utf-8")
            (run_dir / "artifacts.json").write_text(json.dumps(["bad-entry"]), encoding="utf-8")
            report = build_report(run_dir)
            self.assertIn("Research Repro Pack", report)
            self.assertIn("warning", report)

    def test_windows_reparse_points_are_treated_as_links(self):
        path = Path("fixture")
        with patch("researchpack.utils.os.name", "nt"), patch.object(Path, "is_symlink", return_value=False), patch(
            "researchpack.utils.os.lstat", return_value=SimpleNamespace(st_file_attributes=0x0400)
        ):
            self.assertTrue(is_link_or_reparse_point(path))
        with patch("researchpack.utils.os.name", "nt"), patch.object(Path, "is_symlink", return_value=False), patch(
            "researchpack.utils.os.lstat", side_effect=FileNotFoundError
        ):
            self.assertFalse(is_link_or_reparse_point(path))

    def test_export_inside_project_does_not_recurse_or_replace_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            (root / "script.py").write_text("print('ok')\n", encoding="utf-8")
            result = RunRecorder(RunConfig(root, Path(directory) / "store", (sys.executable, "script.py"))).run()

            output = root / "exported"
            export_run(root, Path(result["run_dir"]), output)
            self.assertTrue((output / "source" / "script.py").exists())
            self.assertTrue((output / "reproduce.cmd").exists())
            self.assertFalse((output / "source" / "exported").exists())
            self.assertFalse(any(path.name == "exported" for path in output.rglob("exported")))

            with self.assertRaises(ValueError):
                export_run(root, Path(result["run_dir"]), root)

    def test_windows_paths_are_portable_when_exported_on_another_host(self):
        windows_root = Path(r"C:\research\project")
        self.assertEqual(
            _portable_command([r"C:\research\project\scripts\train.py"], windows_root),
            ["scripts/train.py"],
        )
        self.assertEqual(
            _portable_command([r"C:\Python313\python.exe", r"C:\research\project\train.py"], windows_root),
            ["python", "train.py"],
        )
        self.assertEqual(
            _sanitize_path_value(r"C:\research\project\data\train.csv", windows_root),
            "<project-root>/data/train.csv",
        )
        self.assertEqual(
            _sanitize_path_value(r"D:\private\secret.csv", windows_root),
            "<external-path>",
        )
        self.assertEqual(
            _sanitize_path_value("\\\\server\\share\\", windows_root),
            "<external-path>",
        )
        self.assertEqual(
            _sanitize_path_value("\\\\?\\UNC\\server\\share\\", windows_root),
            "<external-path>",
        )
        self.assertEqual(
            _sanitize_path_value("\\\\?\\C:\\", windows_root),
            "<external-path>",
        )
        sanitized_paths = _sanitize_text(
            r"C:/private/secret.csv C:\\private\\other.csv \\server\share\secret.csv https://example.invalid/a/b",
            Path("/home/research/project"),
            Path("/tmp/run"),
            Path("/tmp/store"),
            (),
        )
        self.assertNotIn("secret.csv", sanitized_paths)
        self.assertNotIn("other.csv", sanitized_paths)
        self.assertNotIn("\\server", sanitized_paths)
        self.assertIn("https://example.invalid/a/b", sanitized_paths)
        extended = _sanitize_text(
            r"\\?\UNC\server\share\secret\file.csv \\?\C:\secret\file.csv",
            Path("/home/research/project"),
            Path("/tmp/run"),
            Path("/tmp/store"),
            (),
        )
        self.assertNotIn("server", extended)
        self.assertNotIn("secret", extended)
        roots = _sanitize_text(
            "\\\\server\\share\\ \\\\?\\UNC\\server\\share\\ \\\\?\\C:\\",
            Path("/home/research/project"),
            Path("/tmp/run"),
            Path("/tmp/store"),
            (),
        )
        self.assertNotIn("server", roots)
        self.assertNotIn("UNC", roots)
        self.assertNotIn("C:\\", roots)
        self.assertEqual(
            _portable_command(["/opt/python/bin/python3", "/home/research/project/train.py"], Path("/home/research/project")),
            ["python3", "train.py"],
        )
        self.assertEqual(_portable_command(["/usr/bin/env", "python3", "train.py"], Path("/home/research/project")), ["env", "python3", "train.py"])

    def test_reproduction_scripts_quote_arguments_and_enable_posix_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            _reproduce_scripts(output, ["python", "train file.py", "--label", "O'Reilly", r"C:\data\input.csv"])
            shell = (output / "reproduce.sh").read_text(encoding="utf-8")
            powershell = (output / "reproduce.ps1").read_text(encoding="utf-8")
            command_prompt = (output / "reproduce.cmd").read_text(encoding="utf-8")
            self.assertIn("'train file.py'", shell)
            self.assertIn("'O'\\''Reilly'", shell)
            self.assertIn("'train file.py'", powershell)
            self.assertIn("'O''Reilly'", powershell)
            self.assertIn('"train file.py"', command_prompt)
            self.assertIn("@echo off", command_prompt)
            if os.name != "nt":
                self.assertTrue(os.stat(output / "reproduce.sh").st_mode & stat.S_IXUSR)

    @unittest.skipUnless(os.name != "nt" and shutil.which("bash"), "POSIX shell regression runs on Unix CI")
    def test_reproduction_script_executes_on_posix_shells(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            source = output / "source"
            source.mkdir()
            (source / "capture.py").write_text("import pathlib, sys\npathlib.Path('captured.txt').write_text('|'.join(sys.argv[1:]), encoding='utf-8')\n", encoding="utf-8")
            _reproduce_scripts(output, [sys.executable, "capture.py", "space value", "quote's value"])
            shells = [shell for shell in (shutil.which("bash"), shutil.which("zsh")) if shell]
            for shell in shells:
                completed = subprocess.run([shell, str(output / "reproduce.sh")], cwd=output, capture_output=True, timeout=30)
                self.assertEqual(completed.returncode, 0, completed.stderr.decode(errors="replace"))
                self.assertEqual((source / "captured.txt").read_text(encoding="utf-8"), "space value|quote's value")

    @unittest.skipUnless(os.name == "nt", "native Windows shell regression runs on Windows CI")
    def test_reproduction_scripts_execute_with_windows_shells(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            source = output / "source"
            source.mkdir()
            script = source / "capture_args.py"
            script.write_text(
                "import json, pathlib, sys\npathlib.Path('captured.json').write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n",
                encoding="utf-8",
            )
            command = [sys.executable, "capture_args.py", "train file.py", "O'Reilly", ""]
            expected = command[2:]
            _reproduce_scripts(output, command)
            for shell_command in (
                ["powershell.exe", "-NoProfile", "-File", str(output / "reproduce.ps1")],
                ["cmd.exe", "/d", "/c", str(output / "reproduce.cmd")],
            ):
                captured = source / "captured.json"
                captured.unlink(missing_ok=True)
                completed = subprocess.run(shell_command, cwd=output, capture_output=True, timeout=30)
                self.assertEqual(completed.returncode, 0, completed.stderr.decode(errors="replace"))
                self.assertEqual(json.loads(captured.read_text(encoding="utf-8")), expected)

    def test_export_copies_common_multilanguage_project_manifests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            (root / "script.py").write_text("print('ok')\n", encoding="utf-8")
            for name in ("CMakeLists.txt", "Cargo.lock", "go.sum", "pom.xml", "build.gradle", "renv.lock", "analysis.Rmd"):
                (root / name).write_text(f"manifest for {name}\n", encoding="utf-8")
            inventory = {item["path"] for item in source_inventory(root)}
            self.assertIn("Cargo.lock", inventory)
            self.assertIn("build.gradle", inventory)
            result = RunRecorder(RunConfig(root, Path(directory) / "store", (sys.executable, "script.py"))).run()
            output = Path(directory) / "package"
            export_run(root, Path(result["run_dir"]), output)
            for name in ("CMakeLists.txt", "Cargo.lock", "go.sum", "pom.xml", "build.gradle", "renv.lock", "analysis.Rmd"):
                self.assertTrue((output / "source" / name).exists(), name)

    def test_source_inventory_bounds_record_count(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a.py").write_text("print('a')\n", encoding="utf-8")
            (root / "b.py").write_text("print('b')\n", encoding="utf-8")
            records = source_inventory(root, max_files=1)
            summary = next(item for item in records if item.get("skipped"))
            self.assertEqual(summary["reason"], "source_inventory_file_cap")
            self.assertEqual(summary["max_files"], 1)
            retained = [item for item in records if not item.get("skipped")]
            self.assertEqual([item["path"] for item in retained], ["a.py"])

    def test_snapshot_files_bounds_record_count(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a.py").write_text("print('a')\n", encoding="utf-8")
            (root / "b.py").write_text("print('b')\n", encoding="utf-8")
            records = snapshot_files(root, max_files=1)
            self.assertEqual(set(records) - {"<snapshot>"}, {"a.py"})
            self.assertEqual(records["<snapshot>"]["reason"], "snapshot_file_cap")
            self.assertEqual(records["<snapshot>"]["scanned_files"], 1)

    def test_export_manifest_records_skipped_large_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            (root / "script.py").write_text("print('ok')\n", encoding="utf-8")
            with (root / "large.py").open("wb") as stream:
                stream.seek(25 * 1024 * 1024)
                stream.write(b"x")
            result = RunRecorder(RunConfig(root, Path(directory) / "store", (sys.executable, "script.py"))).run()
            output = Path(directory) / "package"
            export_run(root, Path(result["run_dir"]), output)
            manifest = json.loads((output / "source_manifest.json").read_text(encoding="utf-8"))
            skipped = {item["path"]: item["reason"] for item in manifest["skipped_files"]}
            self.assertEqual(skipped["large.py"], "source_file_too_large_without_include_data")

    def test_sanitized_export_redacts_paths_and_source_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            (root / "script.py").write_text("API_TOKEN = 'raw-source-secret'\nexternal_path = '/home/researcher/private/data.csv'\nwindows_path = 'C:/private/windows/data.csv'\nurl = 'https://example.invalid/org/path'\nprint('ok')\n", encoding="utf-8")
            (root / "Makefile").write_text("API_TOKEN=raw-make-secret\nall:\n\t@echo ok\n", encoding="utf-8")
            (root / "project.csproj").write_text("<Project><ApiToken>raw-xml-secret</ApiToken></Project>\n", encoding="utf-8")
            (root / "config.json").write_text(
                json.dumps({"api_key": "json-secret", "nested": {"password": "json-password"}, "argv": ["script.py", "--token", "argv-secret"]}),
                encoding="utf-8",
            )
            result = RunRecorder(RunConfig(root, Path(directory) / "store", (sys.executable, "script.py"))).run()
            output = Path(directory) / "package"
            export_run(root, Path(result["run_dir"]), output, sanitize=True)
            text = "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in output.rglob("*") if path.is_file())
            self.assertNotIn(str(root), text)
            self.assertNotIn("raw-source-secret", text)
            self.assertNotIn("raw-make-secret", text)
            self.assertNotIn("raw-xml-secret", text)
            self.assertNotIn("json-secret", text)
            self.assertNotIn("json-password", text)
            self.assertNotIn("argv-secret", text)
            self.assertNotIn("/home/researcher/private/data.csv", text)
            self.assertNotIn("C:/private/windows/data.csv", text)
            self.assertIn("https://example.invalid/org/path", text)
            self.assertIn("<project-root>", text)
            sanitization = json.loads((output / "sanitization_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(sanitization["schema_version"], "1")
            self.assertTrue(any(item["path"] == "run.json" for item in sanitization["sanitized_files"]))
            self.assertTrue(any(item["path"] == "source/project.csproj" for item in sanitization["sanitized_files"]))

    def test_sanitized_export_audits_binary_files_without_rewriting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            (root / "script.py").write_text("print('ok')\n", encoding="utf-8")
            original = b"\x80\x00binary-checkpoint\xffraw-binary-secret\x00"
            (root / "model.pt").write_bytes(original)
            live_script = b"PK\x03\x04\x00\x00MATLAB-live-script\xff"
            (root / "analysis.mlx").write_bytes(live_script)
            bun_lock = b"BUN_LOCK_BINARY\x00\xff"
            (root / "bun.lockb").write_bytes(bun_lock)
            result = RunRecorder(RunConfig(root, Path(directory) / "store", (sys.executable, "script.py"))).run()
            output = Path(directory) / "package"
            export_run(root, Path(result["run_dir"]), output, include_data=True, sanitize=True)

            exported = output / "source" / "model.pt"
            self.assertEqual(exported.read_bytes(), original)
            self.assertEqual((output / "source" / "analysis.mlx").read_bytes(), live_script)
            self.assertEqual((output / "source" / "bun.lockb").read_bytes(), bun_lock)
            manifest = json.loads((output / "sanitization_manifest.json").read_text(encoding="utf-8"))
            record = next(item for item in manifest["skipped_files"] if item["path"] == "source/model.pt")
            self.assertEqual(record["reason"], "binary_content_not_rewritten")
            self.assertEqual(record["action"], "unchanged")
            self.assertEqual(record["size"], len(original))
            self.assertEqual(len(record["sha256"]), 64)
            live_record = next(item for item in manifest["skipped_files"] if item["path"] == "source/analysis.mlx")
            self.assertEqual(live_record["reason"], "binary_content_not_rewritten")
            bun_record = next(item for item in manifest["skipped_files"] if item["path"] == "source/bun.lockb")
            self.assertEqual(bun_record["reason"], "binary_content_not_rewritten")
            self.assertNotIn("raw-binary-secret", (output / "sanitization_manifest.json").read_text(encoding="utf-8"))

    def test_symlinked_project_files_are_not_copied_or_read(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            outside = Path(directory) / "outside"
            outside.mkdir()
            (outside / "secret.py").write_text("api_key = 'should stay outside'\n", encoding="utf-8")
            (outside / "requirements.txt").write_text("private-package @ https://user:password@example.invalid/pkg\n", encoding="utf-8")
            try:
                (root / "linked.py").symlink_to(outside / "secret.py")
                (root / "requirements.txt").symlink_to(outside / "requirements.txt")
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symbolic links unavailable on this platform: {exc}")
            (root / "script.py").write_text("print('ok')\n", encoding="utf-8")
            inventory = source_inventory(root)
            self.assertNotIn("linked.py", {item["path"] for item in inventory})
            dependencies = collect_dependency_files(root)
            self.assertNotIn("requirements.txt", {item["path"] for item in dependencies})

            result = RunRecorder(RunConfig(root, Path(directory) / "store", (sys.executable, "script.py"))).run()
            output = Path(directory) / "package"
            export_run(root, Path(result["run_dir"]), output)
            self.assertFalse((output / "source" / "linked.py").exists())
            manifest = json.loads((output / "source_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(
                next(item["reason"] for item in manifest["skipped_files"] if item["path"] == "linked.py"),
                "symlink",
            )

    def test_export_rejects_symlinked_run_directory_and_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            store = Path(directory) / "store"
            result = RunRecorder(RunConfig(root, store, (sys.executable, "-c", "pass"))).run()
            run_dir = Path(result["run_dir"])
            outside_run = Path(directory) / "outside-run"
            outside_run.mkdir()
            (outside_run / "run.json").write_text("{}", encoding="utf-8")
            linked_run = Path(directory) / "linked-run"
            linked_output = Path(directory) / "linked-output"
            output_target = Path(directory) / "output-target"
            dangling_output = Path(directory) / "dangling-output"
            dangling_report = run_dir / "report.html"
            output_target.mkdir()
            try:
                linked_run.symlink_to(outside_run, target_is_directory=True)
                linked_output.symlink_to(output_target, target_is_directory=True)
                dangling_output.symlink_to(Path(directory) / "missing-output", target_is_directory=True)
                dangling_report.symlink_to(Path(directory) / "missing-report")
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symbolic links unavailable on this platform: {exc}")
            with self.assertRaises(ValueError):
                export_run(root, linked_run, Path(directory) / "package")
            with self.assertRaises(ValueError):
                export_run(root, run_dir, linked_output)
            with self.assertRaises(ValueError):
                export_run(root, run_dir, dangling_output)
            with self.assertRaises(ValueError):
                write_report(run_dir)

    def test_captures_actual_input_parameter_and_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            (root / "data").mkdir()
            (root / "data" / "train.csv").write_text("x,y\n1,2\n", encoding="utf-8")
            (root / "train.py").write_text(
                "import argparse, csv\n"
                "from pathlib import Path\n"
                "p=argparse.ArgumentParser(); p.add_argument('--epochs', type=int); a=p.parse_args()\n"
                "with open('data/train.csv', newline='') as f: rows=list(csv.DictReader(f))\n"
                "Path('results.txt').write_text(str(a.epochs) + ':' + str(len(rows)))\n",
                encoding="utf-8",
            )
            store = Path(directory) / "store"
            result = RunRecorder(RunConfig(root, store, (sys.executable, "train.py", "--epochs", "3"))).run()
            self.assertEqual(result["status"], "succeeded")
            usage = json.loads((Path(result["run_dir"]) / "data_usage.json").read_text(encoding="utf-8"))
            paths = {item["path"] for item in usage}
            self.assertIn("data/train.csv", paths)
            self.assertTrue(any(item.get("role_hint") == "training_candidate" for item in usage))
            parameters = json.loads((Path(result["run_dir"]) / "parameters.json").read_text(encoding="utf-8"))
            self.assertTrue(any(item.get("event") == "argparse" for item in parameters))
            artifacts = json.loads((Path(result["run_dir"]) / "artifacts.json").read_text(encoding="utf-8"))
            self.assertTrue(any(item["path"] == "results.txt" for item in artifacts))

    def test_export_does_not_copy_data_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            (root / "script.py").write_text("print('ok')\n", encoding="utf-8")
            (root / "private.csv").write_text("secret\n", encoding="utf-8")
            store = Path(directory) / "store"
            result = RunRecorder(RunConfig(root, store, (sys.executable, "script.py"))).run()
            output = Path(directory) / "package"
            export_run(root, Path(result["run_dir"]), output)
            self.assertTrue((output / "source" / "script.py").exists())
            self.assertFalse((output / "source" / "private.csv").exists())
            self.assertTrue((output / "language_hooks.json").exists())
            self.assertIn("语言", (output / "report.html").read_text(encoding="utf-8"))

    def test_export_keeps_generated_language_hook_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            store = Path(directory) / "store"
            result = RunRecorder(RunConfig(root, store, ("Rscript", "analysis.R"))).run()
            output = Path(directory) / "package"
            export_run(root, Path(result["run_dir"]), output)
            self.assertTrue((output / "researchpack_profile.R").exists())

    def test_os_open_and_explicit_artifact_are_classified_correctly(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            (root / "data").mkdir(parents=True)
            (root / "data" / "input.csv").write_text("x\n1\n", encoding="utf-8")
            (root / "run_capture.py").write_text(
                "import os\n"
                "from researchpack import record_artifact\n"
                "fd = os.open('data/input.csv', os.O_RDONLY)\n"
                "os.read(fd, 20); os.close(fd)\n"
                "open('result.txt', 'w').write('ok')\n"
                "record_artifact('result.txt', kind='text')\n",
                encoding="utf-8",
            )
            repo = Path(__file__).resolve().parents[1]
            result = RunRecorder(RunConfig(root, Path(directory) / "store", (sys.executable, "run_capture.py"), env_overrides={"PYTHONPATH": str(repo)})).run()
            usage = json.loads((Path(result["run_dir"]) / "data_usage.json").read_text(encoding="utf-8"))
            input_item = next(item for item in usage if item["path"] == "data/input.csv")
            self.assertTrue(input_item["reads"])
            artifacts = json.loads((Path(result["run_dir"]) / "artifacts.json").read_text(encoding="utf-8"))
            self.assertTrue(any(item["path"] == "result.txt" for item in artifacts))


if __name__ == "__main__":
    unittest.main()
