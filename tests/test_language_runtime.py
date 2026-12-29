from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from researchpack.models import RunConfig
from researchpack.recorder import RunRecorder


class LanguageRuntimeTests(unittest.TestCase):
    def test_real_r_hook_when_rscript_is_available(self):
        rscript = shutil.which("Rscript")
        if not rscript:
            self.skipTest("Rscript is not installed")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            (root / "input.csv").write_text("value\n1\n", encoding="utf-8")
            (root / "analysis.R").write_text("x <- read.csv('input.csv')\nwrite.csv(x, 'output.csv', row.names=FALSE)\n", encoding="utf-8")
            result = RunRecorder(RunConfig(root, root / ".researchpack", (rscript, "analysis.R"))).run()
            self.assertEqual(result["status"], "succeeded")
            events = [json.loads(line) for line in (Path(result["run_dir"]) / "runtime_events.jsonl").read_text(encoding="utf-8").splitlines()]
            reads = [event for event in events if event.get("api") == "R:read.csv"]
            self.assertTrue(reads)
            self.assertTrue(reads[0]["reads"])
            self.assertFalse(reads[0]["writes"])

    def test_octave_matlab_compatible_hook_when_available(self):
        octave = shutil.which("octave") or shutil.which("octave-cli")
        if not octave:
            self.skipTest("Octave is not installed")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            (root / "input.txt").write_text("ok\n", encoding="utf-8")
            command = (octave, "--quiet", "--eval", "run(fullfile(getenv('RESEARCHPACK_RUN_DIR'),'startup.m')); fid=fopen('input.txt','r'); fclose(fid);")
            result = RunRecorder(RunConfig(root, root / ".researchpack", command)).run()
            self.assertEqual(result["status"], "succeeded")
            events = [json.loads(line) for line in (Path(result["run_dir"]) / "runtime_events.jsonl").read_text(encoding="utf-8").splitlines()]
            reads = [event for event in events if event.get("api") == "MATLAB:fopen"]
            self.assertTrue(reads)
            self.assertTrue(reads[0]["reads"])
            self.assertFalse(reads[0]["writes"])
