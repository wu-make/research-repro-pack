from __future__ import annotations

import json
import os
import tempfile
import threading
import tracemalloc
import unittest
from pathlib import Path
from urllib.request import urlopen
from urllib.error import HTTPError

import researchpack.dashboard as dashboard_module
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

    def test_dashboard_streams_large_evidence_arrays(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-large"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-large", "status": "succeeded"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
            entries = [{"path": f"data/{index:05d}.csv", "role_hint": "input"} for index in range(5000)]
            (run_dir / "data_usage.json").write_text(json.dumps(entries), encoding="utf-8")
            for name in ("artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            detail = DashboardServer(root, store).detail("run-large", limit=3, offset=4990)
            self.assertIsNotNone(detail)
            self.assertEqual([item["path"] for item in detail["data_usage"]], [f"data/{index:05d}.csv" for index in range(4990, 4993)])
            self.assertEqual(detail["pagination"]["data_usage"]["total"], 5000)
            self.assertTrue(detail["pagination"]["data_usage"]["has_more"])

    def test_dashboard_large_page_keeps_memory_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-huge"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-huge", "status": "succeeded"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
            with (run_dir / "data_usage.json").open("w", encoding="utf-8") as stream:
                stream.write("[")
                for index in range(100_000):
                    if index:
                        stream.write(",")
                    stream.write(json.dumps({"path": f"data/{index:06d}.csv", "role_hint": "input"}))
                stream.write("]")
            for name in ("artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            tracemalloc.start()
            detail = DashboardServer(root, store).detail("run-huge", limit=5, offset=99_995)
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            self.assertEqual([item["path"] for item in detail["data_usage"]], [f"data/{index:06d}.csv" for index in range(99_995, 100_000)])
            self.assertEqual(detail["pagination"]["data_usage"]["total"], 100_000)
            self.assertLess(peak, 20 * 1024 * 1024)

    def test_dashboard_direct_pagination_clamps_invalid_bounds(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-1"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-1", "status": "succeeded"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
            (run_dir / "data_usage.json").write_text(json.dumps([{"path": "input.csv"}]), encoding="utf-8")
            for name in ("artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            server = DashboardServer(root, store)
            page = server.runs(limit=-3, offset=-2)
            detail = server.detail("run-1", limit=-3, offset=-2)
            self.assertEqual(page["limit"], 1)
            self.assertEqual(page["offset"], 0)
            self.assertEqual(detail["pagination"]["data_usage"]["limit"], 1)
            self.assertEqual(detail["pagination"]["data_usage"]["offset"], 0)

    def test_dashboard_reports_corrupted_evidence_without_partial_results(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-corrupt"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-corrupt", "status": "succeeded"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
            (run_dir / "data_usage.json").write_text('[{"path":"input.csv"},', encoding="utf-8")
            (run_dir / "artifacts.json").write_text("[]", encoding="utf-8")
            (run_dir / "parameters.json").write_text("[]", encoding="utf-8")
            (run_dir / "metrics.json").write_text("[]", encoding="utf-8")
            server = DashboardServer(root, store)
            paged = server.detail("run-corrupt", limit=10, offset=0)
            full = server.detail("run-corrupt")
            self.assertEqual(len(paged["data_usage"]), 0)
            self.assertFalse(paged["pagination"]["data_usage"]["complete"])
            self.assertEqual(paged["pagination"]["data_usage"]["error"], "invalid-evidence-json")
            self.assertEqual(len(full["data_usage"]), 0)
            self.assertEqual(full["evidence_errors"]["data_usage"], "invalid-evidence-json")

    def test_dashboard_rejects_nonstandard_constants_and_trailing_commas(self):
        for payload in ("[NaN]", "[1,]"):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "project"
                store = root / ".researchpack"
                run_dir = store / "runs" / "run-strict-json"
                run_dir.mkdir(parents=True)
                (run_dir / "run.json").write_text(json.dumps({"run_id": "run-strict-json", "status": "succeeded"}), encoding="utf-8")
                (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
                (run_dir / "data_usage.json").write_text(payload, encoding="utf-8")
                for name in ("artifacts", "parameters", "metrics"):
                    (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
                detail = DashboardServer(root, store).detail("run-strict-json", limit=5, offset=0)
                self.assertEqual(len(detail["data_usage"]), 0)
                self.assertFalse(detail["pagination"]["data_usage"]["complete"])
                self.assertEqual(detail["pagination"]["data_usage"]["error"], "invalid-evidence-json")

    def test_dashboard_bounds_memory_for_huge_corrupted_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-huge-corrupt"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-huge-corrupt", "status": "succeeded"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
            with (run_dir / "data_usage.json").open("w", encoding="utf-8") as stream:
                stream.write('[{"path":"')
                stream.write("x" * (8 * 1024 * 1024))
            for name in ("artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            tracemalloc.start()
            detail = DashboardServer(root, store).detail("run-huge-corrupt", limit=5, offset=0)
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            self.assertEqual(detail["data_usage"], [])
            self.assertFalse(detail["pagination"]["data_usage"]["complete"])
            self.assertEqual(detail["pagination"]["data_usage"]["error"], "invalid-evidence-json")
            self.assertLess(peak, 20 * 1024 * 1024)

    def test_dashboard_rejects_deep_and_oversized_json_values(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-unsupported-json"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-unsupported-json", "status": "succeeded"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
            (run_dir / "data_usage.json").write_text("[" + "[" * 3000 + "0" + "]" * 3000 + "]", encoding="utf-8")
            for name in ("artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            server = DashboardServer(root, store)
            paged = server.detail("run-unsupported-json", limit=5, offset=0)
            self.assertEqual(len(paged["data_usage"]), 0)
            self.assertFalse(paged["pagination"]["data_usage"]["complete"])
            full = server.detail("run-unsupported-json")
            self.assertEqual(len(full["data_usage"]), 0)
            self.assertEqual(full["evidence_errors"]["data_usage"], "invalid-evidence-json")

    def test_dashboard_rejects_a_single_valid_oversized_string_value(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-oversized-string"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-oversized-string", "status": "succeeded"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
            (run_dir / "data_usage.json").write_text(json.dumps([{"path": "x", "note": "x" * (2 * 1024 * 1024 + 1)}]), encoding="utf-8")
            for name in ("artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            detail = DashboardServer(root, store).detail("run-oversized-string", limit=5, offset=0)
            self.assertEqual(detail["data_usage"], [])
            self.assertEqual(detail["pagination"]["data_usage"]["error"], "invalid-evidence-json")

    def test_dashboard_bounds_unpaged_evidence_items(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-unpaged-limit"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-unpaged-limit", "status": "succeeded"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
            (run_dir / "data_usage.json").write_text(json.dumps([{"path": f"data/{index}.csv"} for index in range(10_001)]), encoding="utf-8")
            for name in ("artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            detail = DashboardServer(root, store).detail("run-unpaged-limit")
            self.assertEqual(detail["data_usage"], [])
            self.assertEqual(detail["evidence_errors"]["data_usage"], "invalid-evidence-json")

    def test_dashboard_bounds_paged_evidence_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-paged-bytes"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-paged-bytes", "status": "succeeded"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
            (run_dir / "data_usage.json").write_text(json.dumps([{"payload": "x" * 80}, {"payload": "y" * 80}]), encoding="utf-8")
            for name in ("artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            original = dashboard_module._MAX_PAGED_EVIDENCE_BYTES
            dashboard_module._MAX_PAGED_EVIDENCE_BYTES = 128
            try:
                detail = DashboardServer(root, store).detail("run-paged-bytes", limit=10, offset=0)
            finally:
                dashboard_module._MAX_PAGED_EVIDENCE_BYTES = original
            self.assertEqual(detail["data_usage"], [])
            self.assertEqual(detail["pagination"]["data_usage"]["error"], "evidence-page-too-large")

    def test_dashboard_rejects_oversized_api_response(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-api-limit"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({
                "run_id": "run-api-limit", "status": "succeeded", "command": ["x" * 256],
            }), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
            for name in ("data_usage", "artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            original = dashboard_module._MAX_DASHBOARD_API_RESPONSE_BYTES
            dashboard_module._MAX_DASHBOARD_API_RESPONSE_BYTES = 128
            httpd = DashboardServer(root, store).make_server(port=0)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                with self.assertRaises(HTTPError) as context:
                    urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/api/runs", timeout=3)
                self.assertEqual(context.exception.code, 413)
            finally:
                dashboard_module._MAX_DASHBOARD_API_RESPONSE_BYTES = original
                httpd.shutdown()
                httpd.server_close()

    def test_dashboard_rejects_unpaged_run_list_over_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-list-limit"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-list-limit", "status": "succeeded"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
            for name in ("data_usage", "artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            original = dashboard_module._MAX_UNPAGED_RUNS
            dashboard_module._MAX_UNPAGED_RUNS = 0
            httpd = DashboardServer(root, store).make_server(port=0)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                with self.assertRaises(HTTPError) as context:
                    urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/api/runs", timeout=3)
                self.assertEqual(context.exception.code, 413)
            finally:
                dashboard_module._MAX_UNPAGED_RUNS = original
                httpd.shutdown()
                httpd.server_close()

    def test_dashboard_bounds_unpaged_evidence_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-unpaged-bytes"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-unpaged-bytes", "status": "succeeded"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
            (run_dir / "data_usage.json").write_text(json.dumps([{"payload": "x" * 80}, {"payload": "y" * 80}]), encoding="utf-8")
            for name in ("artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            original = dashboard_module._MAX_UNPAGED_EVIDENCE_BYTES
            dashboard_module._MAX_UNPAGED_EVIDENCE_BYTES = 128
            try:
                detail = DashboardServer(root, store).detail("run-unpaged-bytes")
            finally:
                dashboard_module._MAX_UNPAGED_EVIDENCE_BYTES = original
            self.assertEqual(detail["data_usage"], [])
            self.assertEqual(detail["evidence_errors"]["data_usage"], "evidence-size-limit")

    def test_dashboard_rejects_run_symlink_outside_store(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            runs = store / "runs"
            runs.mkdir(parents=True)
            outside = Path(directory) / "outside-run"
            outside.mkdir()
            (outside / "run.json").write_text(json.dumps({"run_id": "outside-run", "status": "succeeded"}), encoding="utf-8")
            (outside / "report.html").write_text("outside", encoding="utf-8")
            try:
                os.symlink(outside, runs / "linked-run", target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symbolic links unavailable: {exc}")

            server = DashboardServer(root, store)
            self.assertEqual(server.runs(), [])
            self.assertIsNone(server.detail("linked-run"))
            httpd = server.make_server(port=0)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            try:
                response = urlopen(base + "/report/linked-run", timeout=3)
                self.fail(f"unexpected report response {response.status}")
            except Exception as exc:
                self.assertIn("HTTP Error 404", str(exc))
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_dashboard_rejects_evidence_and_report_symlinks_outside_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-file-links"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-file-links", "status": "succeeded"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": {}, "packages": []}), encoding="utf-8")
            for name in ("artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            outside = Path(directory) / "outside-evidence.json"
            outside.write_text('[{"path":"outside.csv"}]', encoding="utf-8")
            outside_report = Path(directory) / "outside-report.html"
            outside_report.write_text("outside", encoding="utf-8")
            try:
                os.symlink(outside, run_dir / "data_usage.json")
                os.symlink(outside_report, run_dir / "report.html")
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symbolic links unavailable: {exc}")

            server = DashboardServer(root, store)
            paged = server.detail("run-file-links", limit=5, offset=0)
            full = server.detail("run-file-links")
            self.assertEqual(paged["data_usage"], [])
            self.assertEqual(paged["pagination"]["data_usage"]["error"], "invalid-evidence-json")
            self.assertEqual(full["data_usage"], [])
            self.assertEqual(full["evidence_errors"]["data_usage"], "invalid-evidence-json")
            httpd = server.make_server(port=0)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            try:
                response = urlopen(base + "/report/run-file-links", timeout=3)
                self.fail(f"unexpected report response {response.status}")
            except Exception as exc:
                self.assertIn("HTTP Error 404", str(exc))
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_dashboard_rejects_external_runs_root_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            store.mkdir(parents=True)
            outside = Path(directory) / "outside-runs"
            run_dir = outside / "run-external-root"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-external-root", "status": "succeeded"}), encoding="utf-8")
            try:
                os.symlink(outside, store / "runs", target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symbolic links unavailable: {exc}")

            server = DashboardServer(root, store)
            self.assertEqual(server.runs(), [])
            self.assertIsNone(server.detail("run-external-root"))

    def test_dashboard_keeps_metadata_api_json_strict(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-invalid-metadata"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text('{"run_id":"run-invalid-metadata","status":"succeeded","duration_seconds":NaN}', encoding="utf-8")
            (run_dir / "environment.json").write_text('{"platform":{"python":Infinity}}', encoding="utf-8")
            (run_dir / "data_usage.json").write_text("[]", encoding="utf-8")
            for name in ("artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            server = DashboardServer(root, store)
            detail = server.detail("run-invalid-metadata", limit=5, offset=0)
            self.assertFalse(detail["schema_valid"])
            self.assertEqual(detail["run"], {})
            httpd = server.make_server(port=0)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                payload = urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/api/runs/run-invalid-metadata?limit=5", timeout=3).read().decode("utf-8")
                parsed = json.loads(payload, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_dashboard_handles_malformed_environment_and_manifest_shapes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-malformed-shapes"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-malformed-shapes", "status": "failed", "command": "bad", "warnings": "bad"}), encoding="utf-8")
            (run_dir / "environment.json").write_text(json.dumps({"platform": [], "git": "bad", "packages": []}), encoding="utf-8")
            for name in ("data_usage", "artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            server = DashboardServer(root, store)
            summary = server.runs(limit=1, offset=0)["items"][0]
            detail = server.detail("run-malformed-shapes", limit=1, offset=0)
            self.assertEqual(summary["command"], [])
            self.assertEqual(summary["warnings_count"], 0)
            self.assertEqual(detail["run"]["command"], [])
            self.assertEqual(detail["run"]["warnings"], [])
            self.assertIsNone(detail["environment"]["platform"])
            self.assertIsNone(detail["environment"]["git"])

    def test_dashboard_bounds_metadata_and_report_file_sizes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            store = root / ".researchpack"
            run_dir = store / "runs" / "run-large-files"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({"run_id": "run-large-files", "status": "succeeded"}), encoding="utf-8")
            (run_dir / "environment.json").write_text('{"platform":{"python":"' + ("x" * (2 * 1024 * 1024)) + '"}}', encoding="utf-8")
            for name in ("data_usage", "artifacts", "parameters", "metrics"):
                (run_dir / f"{name}.json").write_text("[]", encoding="utf-8")
            (run_dir / "report.html").write_bytes(b"x" * (8 * 1024 * 1024 + 1))

            server = DashboardServer(root, store)
            detail = server.detail("run-large-files", limit=5, offset=0)
            self.assertEqual(detail["environment"]["platform"], None)

            httpd = server.make_server(port=0)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/report/run-large-files", timeout=3)
                self.fail("unexpected large report response")
            except Exception as exc:
                self.assertIn("HTTP Error 413", str(exc))
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
