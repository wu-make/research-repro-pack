from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from researchpack.exporter import export_run
from researchpack.models import RunConfig
from researchpack.recorder import RunRecorder


class RuntimeCaptureTests(unittest.TestCase):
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
