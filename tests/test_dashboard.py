from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import urlopen

from researchpack.dashboard import DashboardServer
from researchpack.language_hooks import prepare_language_hooks


class DashboardAndLanguageTests(unittest.TestCase):
    def test_dashboard_serves_run_list_and_detail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-1"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({
                "run_id": "run-1", "status": "succeeded", "language": "python",
                "started_at": "2026-01-01T00:00:00Z", "command": ["python", "train.py"],
                "duration_seconds": 1.2, "data_candidate_count": 2, "warnings": [],
            }), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {"system": "test"}, "packages": []}), encoding="utf-8")
            (run_dir / "data_usage.json").write_text(json.dumps([{"path": "data/train.csv", "role_hint": "training_candidate"}]), encoding="utf-8")
            (run_dir / "artifacts.json").write_text("[]", encoding="utf-8")
            (run_dir / "parameters.json").write_text("[]", encoding="utf-8")
            (run_dir / "metrics.json").write_text("[]", encoding="utf-8")
            server = DashboardServer(root, store).make_server(port=0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_address[1]}"
            try:
                page = urlopen(base + "/", timeout=3).read().decode("utf-8")
                runs = json.loads(urlopen(base + "/api/runs", timeout=3).read().decode("utf-8"))
                detail = json.loads(urlopen(base + "/api/runs/run-1", timeout=3).read().decode("utf-8"))
                paged = json.loads(urlopen(base + "/api/runs?limit=1&offset=0", timeout=3).read().decode("utf-8"))
                detail_page = json.loads(urlopen(base + "/api/runs/run-1?limit=1&offset=0", timeout=3).read().decode("utf-8"))
            finally:
                server.shutdown()
                server.server_close()
            self.assertIn("Research Repro Pack Dashboard", page)
            self.assertEqual(runs[0]["run_id"], "run-1")
            self.assertEqual(detail["data_usage"][0]["role_hint"], "training_candidate")
            self.assertEqual(paged["total"], 1)
            self.assertEqual(len(paged["items"]), 1)
            self.assertEqual(detail_page["pagination"]["data_usage"]["total"], 1)

    def test_language_hooks_are_generated_for_r_and_matlab(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory)
            r = prepare_language_hooks(run_dir, ["Rscript", "analysis.R"])
            self.assertEqual(r["language"], "r")
            self.assertTrue((run_dir / "researchpack_profile.R").exists())
            self.assertIn("read.csv", (run_dir / "researchpack_profile.R").read_text(encoding="utf-8"))
            self.assertIn('"reads":%s', (run_dir / "researchpack_profile.R").read_text(encoding="utf-8"))
            matlab = prepare_language_hooks(run_dir, ["matlab", "-batch", "run('analysis.m')"])
            self.assertEqual(matlab["language"], "matlab")
            self.assertTrue((run_dir / "startup.m").exists())
            self.assertTrue((run_dir / "fopen.m").exists())
            self.assertIn('"reads":%s', (run_dir / "researchpack_log_file.m").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
