from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from researchpack.diagnostics import _fetch_text, _requirement_projects, _simple_versions, diagnose_pypi, normalize_index_url, pip_install_with_fallback
from researchpack.security import _marker_applies, audit_dependencies


class DiagnosticsTests(unittest.TestCase):
    def test_pip_install_falls_back_to_public_index_after_mirror_failure(self):
        calls = []

        class Result:
            def __init__(self, returncode):
                self.returncode = returncode

        def runner(command, **kwargs):
            calls.append(command)
            return Result(1 if len(calls) == 1 else 0)

        result = pip_install_with_fallback(
            ["example-package"],
            index_url="https://mirror.example/simple/",
            runner=runner,
            diagnose=lambda *args, **kwargs: {"status": "ok"},
        )
        self.assertTrue(result["fallback_attempted"])
        self.assertEqual(result["returncode"], 0)
        self.assertIn("https://mirror.example/simple/", calls[0])
        self.assertIn("https://pypi.org/simple/", calls[1])
        self.assertIn("--no-cache-dir", calls[0])
        self.assertIn("--no-cache-dir", calls[1])

    def test_requirement_preflight_skips_direct_url_dependencies(self):
        self.assertEqual(
            _requirement_projects([
                "package-one>=1",
                "package-two @ https://example.invalid/package-two.whl",
                "package-three@https://example.invalid/package-three.whl",
                "git+https://example.invalid/repository.git",
            ]),
            ["package-one"],
        )

    def test_pip_install_uses_public_when_mirror_is_stale(self):
        calls = []

        class Result:
            returncode = 0

        def runner(command, **kwargs):
            calls.append(command)
            return Result()

        result = pip_install_with_fallback(
            ["research-repro-pack"],
            index_url="https://mirror.example/simple/",
            runner=runner,
            diagnose=lambda *args, **kwargs: {
                "status": "stale",
                "selected_latest": "0.4.32",
                "public_latest": "0.4.33",
            },
        )
        self.assertTrue(result["preflight_forced_public"])
        self.assertTrue(result["fallback_attempted"])
        self.assertEqual(result["fallback_reason"], "stale-or-unreachable-index")
        self.assertEqual(len(calls), 1)
        self.assertIn("https://pypi.org/simple/", calls[0])

    def test_pip_install_uses_public_when_mirror_preflight_errors(self):
        calls = []

        class Result:
            returncode = 0

        def runner(command, **kwargs):
            calls.append(command)
            return Result()

        def failing_diagnose(*args, **kwargs):
            raise OSError("temporary PyPI metadata failure")

        result = pip_install_with_fallback(
            ["research-repro-pack"],
            index_url="https://mirror.example/simple/",
            runner=runner,
            diagnose=failing_diagnose,
        )
        self.assertTrue(result["preflight_forced_public"])
        self.assertTrue(result["fallback_attempted"])
        self.assertEqual(result["preflight"][0]["status"], "preflight-error")
        self.assertEqual(len(calls), 1)
        self.assertIn("https://pypi.org/simple/", calls[0])

    def test_pip_install_preflights_requirement_file(self):
        calls = []

        class Result:
            returncode = 0

        def runner(command, **kwargs):
            calls.append(command)
            return Result()

        with tempfile.TemporaryDirectory() as directory:
            requirements = Path(directory) / "requirements.txt"
            nested = Path(directory) / "nested.txt"
            constraints = Path(directory) / "constraints.txt"
            requirements.write_text("# pinned experiment tools\n-r nested.txt # nested include\n", encoding="utf-8")
            nested.write_text("research-repro-pack>=0.1\n-c constraints.txt\n", encoding="utf-8")
            constraints.write_text("example-package==2\n", encoding="utf-8")
            result = pip_install_with_fallback(
                ["-r", str(requirements)],
                index_url="https://mirror.example/simple/",
                runner=runner,
                diagnose=lambda *args, **kwargs: {"status": "stale", "selected_latest": "0.4.32", "public_latest": "0.4.34"},
            )
        self.assertTrue(result["preflight_forced_public"])
        self.assertEqual([item["project"] for item in result["preflight"]], ["research-repro-pack", "example-package"])
        self.assertEqual(len(calls), 1)
        self.assertIn("https://pypi.org/simple/", calls[0])

    def test_empty_environment_does_not_fall_back_to_process_environment(self):
        from researchpack.diagnostics import _pip_config_index

        with patch("researchpack.diagnostics.subprocess.run") as run:
            run.return_value.returncode = 1
            run.return_value.stdout = ""
            self.assertIsNone(_pip_config_index({}))
            run.assert_called_once()

    def test_fetch_text_retries_transient_failure(self):
        attempts = {"count": 0}

        def flaky(*args, **kwargs):
            attempts["count"] += 1
            if attempts["count"] < 3:
                raise OSError("temporary network failure")
            class Response:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def read(self):
                    return b"ok"

            return Response()

        with patch("researchpack.diagnostics.urllib.request.urlopen", side_effect=flaky):
            self.assertEqual(_fetch_text("https://example.invalid/", attempts=3, sleep_seconds=0), "ok")
        self.assertEqual(attempts["count"], 3)

    def test_fetch_text_adds_cache_busting_query(self):
        requests = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b"ok"

        def open_request(request, timeout):
            requests.append(request.full_url)
            return Response()

        with patch("researchpack.diagnostics.urllib.request.urlopen", side_effect=open_request):
            self.assertEqual(_fetch_text("https://example.invalid/simple/?existing=1", attempts=1), "ok")
        self.assertIn("existing=1", requests[0])
        self.assertIn("researchpack_cache=", requests[0])

    def test_index_normalization_removes_credentials(self):
        self.assertEqual(normalize_index_url("https://user:password@example.test/simple"), "https://example.test/simple/")

    def test_pypi_diagnostic_detects_stale_mirror(self):
        def fetch_json(url):
            return {"releases": {"0.4.4": [], "0.4.3": [], "0.4.2": []}}

        def fetch_text(url):
            if "pypi.org" in url:
                return '<a href="research_repro_pack-0.4.4-py3-none-any.whl">research_repro_pack-0.4.4-py3-none-any.whl</a>'
            return '<a href="research_repro_pack-0.4.2-py3-none-any.whl">research_repro_pack-0.4.2-py3-none-any.whl</a>'

        report = diagnose_pypi(
            index_url="https://mirror.example/simple/",
            fetch_json=fetch_json,
            fetch_text=fetch_text,
        )
        self.assertEqual(report["public_latest"], "0.4.4")
        self.assertEqual(report["selected_latest"], "0.4.2")
        self.assertTrue(report["mirror_stale"])
        self.assertEqual(report["status"], "stale")

    def test_pypi_version_sorting_preserves_prerelease_and_postrelease_order(self):
        html = (
            '<a href="pkg-1.0.0.dev1.tar.gz">dev</a>'
            '<a href="pkg-1.0.0rc1.tar.gz">rc</a>'
            '<a href="pkg-1.0.0.tar.gz">stable</a>'
            '<a href="pkg-1.0.0.post1.tar.gz">post</a>'
        )
        self.assertEqual(_simple_versions(html, "pkg"), ["1.0.0.post1", "1.0.0", "1.0.0rc1", "1.0.0.dev1"])

    def test_pypi_version_sorting_handles_long_release_and_local_segments(self):
        html = (
            '<a href="pkg-1.2.3.4.5.tar.gz">long</a>'
            '<a href="pkg-1.2.3.4.tar.gz">short</a>'
            '<a href="pkg-1.2.3+linux.x86_64-py3-none-any.whl">local</a>'
            '<a href="pkg-1.2.3+linux.x86_64.tar.gz">local-sdist</a>'
            '<a href="pkg-1.2.3.tar.gz">stable</a>'
        )
        self.assertEqual(_simple_versions(html, "pkg"), ["1.2.3.4.5", "1.2.3.4", "1.2.3+linux.x86_64", "1.2.3"])

    def test_pypi_version_sorting_preserves_pre_release_rank_for_dev_versions(self):
        html = (
            '<a href="pkg-1.0.dev1.tar.gz">dev</a>'
            '<a href="pkg-1.0a1.dev1.tar.gz">alpha-dev</a>'
            '<a href="pkg-1.0b1.dev1.tar.gz">beta-dev</a>'
            '<a href="pkg-1.0rc1.dev1.tar.gz">rc-dev</a>'
        )
        self.assertEqual(
            _simple_versions(html, "pkg"),
            ["1.0rc1.dev1", "1.0b1.dev1", "1.0a1.dev1", "1.0.dev1"],
        )

    def test_pypi_version_sorting_places_post_development_before_post_release(self):
        html = (
            '<a href="pkg-1.0.post1.dev1.tar.gz">post-dev</a>'
            '<a href="pkg-1.0.post1.tar.gz">post</a>'
            '<a href="pkg-1.0.tar.gz">stable</a>'
        )
        self.assertEqual(_simple_versions(html, "pkg"), ["1.0.post1", "1.0.post1.dev1", "1.0"])

    def test_pypi_simple_versions_ignore_yanked_files(self):
        html = (
            '<a href="pkg-2.0.tar.gz" data-yanked="broken release">yanked</a>'
            '<a href="pkg-1.9.tar.gz">usable</a>'
        )
        self.assertEqual(_simple_versions(html, "pkg"), ["1.9"])

    def test_pypi_json_versions_ignore_releases_with_only_yanked_files(self):
        def fetch_json(url):
            return {
                "releases": {
                    "2.0": [{"filename": "pkg-2.0.tar.gz", "yanked": True}],
                    "1.9": [{"filename": "pkg-1.9.tar.gz", "yanked": False}],
                }
            }

        def fetch_text(url):
            return '<a href="pkg-1.9.tar.gz">usable</a>'

        report = diagnose_pypi(index_url="https://pypi.org/simple", fetch_json=fetch_json, fetch_text=fetch_text)
        self.assertEqual(report["public_json_latest"], "1.9")
        self.assertEqual(report["public_latest"], "1.9")

    def test_pypi_diagnostic_distinguishes_public_propagation(self):
        def fetch_json(url):
            return {"releases": {"0.4.5": [], "0.4.4": []}}

        def fetch_text(url):
            return '<a href="research-repro-pack-0.4.4.tar.gz">research-repro-pack-0.4.4.tar.gz</a>'

        report = diagnose_pypi(index_url="https://pypi.org/simple", fetch_json=fetch_json, fetch_text=fetch_text)
        self.assertTrue(report["public_index_propagating"])
        self.assertFalse(report["mirror_stale"])
        self.assertEqual(report["status"], "public-index-propagating")

    def test_pypi_diagnostic_does_not_call_mirror_stale_during_public_propagation(self):
        def fetch_json(url):
            return {"releases": {"0.4.5": [], "0.4.4": []}}

        def fetch_text(url):
            if "pypi.org" in url:
                return '<a href="research-repro-pack-0.4.4.tar.gz">research-repro-pack-0.4.4.tar.gz</a>'
            return '<a href="research-repro-pack-0.4.4.tar.gz">research-repro-pack-0.4.4.tar.gz</a>'

        report = diagnose_pypi(index_url="https://mirror.example/simple", fetch_json=fetch_json, fetch_text=fetch_text)
        self.assertEqual(report["public_installable_latest"], "0.4.4")
        self.assertFalse(report["mirror_stale"])
        self.assertEqual(report["status"], "public-index-propagating")

    def test_pypi_diagnostic_detects_simple_index_ahead_of_json(self):
        def fetch_json(url):
            return {"releases": {"0.4.4": [], "0.4.3": []}}

        def fetch_text(url):
            return '<a href="research-repro-pack-0.4.5.tar.gz">research-repro-pack-0.4.5.tar.gz</a>'

        report = diagnose_pypi(index_url="https://mirror.example/simple", fetch_json=fetch_json, fetch_text=fetch_text)
        self.assertTrue(report["public_simple_newer_than_json"])
        self.assertTrue(report["public_index_propagating"])
        self.assertEqual(report["public_installable_latest"], "0.4.5")
        self.assertEqual(report["status"], "public-index-propagating")

    def test_requirement_preflight_supports_long_include_on_one_line(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            nested = root / "nested requirements.txt"
            requirements = root / "requirements.txt"
            nested.write_text("example-package>=2\n", encoding="utf-8")
            requirements.write_text("--requirement nested requirements.txt\n", encoding="utf-8")
            self.assertEqual(_requirement_projects(["-r", str(requirements)]), ["example-package"])

    def test_requirement_preflight_forces_public_when_nested_file_is_too_large(self):
        calls = []

        class Result:
            returncode = 0

        def runner(command, **kwargs):
            calls.append(command)
            return Result()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            requirements = root / "requirements.txt"
            requirements.write_text("x" * (2 * 1024 * 1024 + 1), encoding="utf-8")
            result = pip_install_with_fallback(
                ["-r", str(requirements)],
                index_url="https://mirror.example/simple/",
                runner=runner,
                diagnose=lambda *args, **kwargs: {"status": "ok"},
            )
        self.assertTrue(result["preflight_forced_public"])
        self.assertTrue(result["fallback_attempted"])
        self.assertTrue(result["preflight_warnings"])
        self.assertEqual(len(calls), 1)
        self.assertIn("https://pypi.org/simple/", calls[0])

    def test_requirement_preflight_bounds_warning_count(self):
        calls = []

        class Result:
            returncode = 0

        def runner(command, **kwargs):
            calls.append(command)
            return Result()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            requirements = root / "requirements.txt"
            requirements.write_text("".join(f"-r missing-{index}.txt\n" for index in range(1000)), encoding="utf-8")
            result = pip_install_with_fallback(
                ["-r", str(requirements)],
                index_url="https://mirror.example/simple/",
                runner=runner,
                diagnose=lambda *args, **kwargs: {"status": "ok"},
            )
        self.assertTrue(result["preflight_forced_public"])
        self.assertLessEqual(len(result["preflight_warnings"]), 129)
        self.assertIn("additional requirement preflight warnings omitted", result["preflight_warnings"])
        self.assertEqual(len(calls), 1)

    def test_requirement_preflight_forces_public_for_uninspectable_entries(self):
        calls = []

        class Result:
            returncode = 0

        def runner(command, **kwargs):
            calls.append(command)
            return Result()

        result = pip_install_with_fallback(
            ["git+https://example.invalid/research.git"],
            index_url="https://mirror.example/simple/",
            runner=runner,
            diagnose=lambda *args, **kwargs: {"status": "ok"},
        )
        self.assertTrue(result["preflight_forced_public"])
        self.assertTrue(result["preflight_warnings"])
        self.assertTrue(result["fallback_attempted"])
        self.assertEqual(len(calls), 1)
        self.assertIn("https://pypi.org/simple/", calls[0])

    def test_pypi_diagnostic_accepts_current_public_index(self):
        def fetch_json(url):
            return {"releases": {"0.4.4": [], "0.4.3": []}}

        def fetch_text(url):
            return '<a href="research-repro-pack-0.4.4.tar.gz">research-repro-pack-0.4.4.tar.gz</a>'

        report = diagnose_pypi(index_url="https://pypi.org/simple", fetch_json=fetch_json, fetch_text=fetch_text)
        self.assertEqual(report["selected_latest"], "0.4.4")
        self.assertFalse(report["mirror_stale"])
        self.assertTrue(report["using_public_index"])

    def test_pypi_diagnostic_reports_unreachable_mirror_with_public_fallback(self):
        def fetch_json(url):
            return {"releases": {"0.4.8": [], "0.4.7": []}}

        def fetch_text(url):
            if "pypi.org" in url:
                return '<a href="research-repro-pack-0.4.8.tar.gz">research-repro-pack-0.4.8.tar.gz</a>'
            raise OSError("mirror timeout")

        report = diagnose_pypi(index_url="https://mirror.example/simple", fetch_json=fetch_json, fetch_text=fetch_text)
        self.assertEqual(report["status"], "mirror-unreachable")
        self.assertEqual(report["selected_index_error"], "OSError")
        self.assertEqual(report["recommended_install"], "python -m pip install --index-url https://pypi.org/simple/ research-repro-pack")


class SecurityAuditTests(unittest.TestCase):
    def _project(self, dependencies: list[str]) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "pyproject.toml").write_text(
            "[project]\nname = 'fixture'\nversion = '1.0.0'\ndependencies = " + repr(dependencies).replace("'", '"') + "\n",
            encoding="utf-8",
        )
        return root

    def test_security_audit_passes_without_advisories(self):
        root = self._project(["tomli>=2.0"])
        with patch("researchpack.security._installed_version", return_value="2.5.0"):
            report = audit_dependencies(root, query=lambda name, version: {"vulns": []}, attempts=1)
        self.assertEqual(report["status"], "pass")
        self.assertEqual(report["dependencies"][0]["installed_version"], "2.5.0")

    def test_security_audit_fails_on_advisory(self):
        root = self._project(["tomli>=2.0"])
        with patch("researchpack.security._installed_version", return_value="2.0.1"):
            report = audit_dependencies(
                root,
                query=lambda name, version: {"vulns": [{"id": "OSV-TEST", "summary": "fixture advisory"}]},
                attempts=1,
            )
        self.assertEqual(report["status"], "fail")
        self.assertEqual(report["vulnerabilities"][0]["id"], "OSV-TEST")

    def test_security_audit_respects_python_version_markers(self):
        expected = sys.version_info[:2] < (3, 11)
        self.assertEqual(_marker_applies("tomli>=2.0; python_version < '3.11'"), expected)

    def test_security_audit_includes_optional_and_selected_requirement_files(self):
        root = self._project(["tomli>=2.0"])
        (root / "pyproject.toml").write_text(
            "[project]\nname = 'fixture'\nversion = '1.0.0'\ndependencies = ['tomli>=2.0']\n[project.optional-dependencies]\ndev = ['pytest>=8']\n",
            encoding="utf-8",
        )
        (root / "requirements-extra.txt").write_text("requests>=2\n# comment\n", encoding="utf-8")
        with patch("researchpack.security._installed_version", return_value="1.0.0"):
            report = audit_dependencies(
                root,
                dependency_files=["requirements-extra.txt"],
                query=lambda name, version: {"vulns": []},
                attempts=1,
            )
        names = {item["name"] for item in report["dependencies"]}
        self.assertEqual(names, {"tomli", "pytest", "requests"})
        self.assertTrue(any("optional-dependencies" in source for source in report["declaration_sources"]))
        requests = next(item for item in report["dependencies"] if item["name"] == "requests")
        self.assertEqual(requests["sources"], ["requirements-extra.txt"])

    def test_security_audit_can_include_installed_distributions(self):
        root = self._project([])
        with patch("researchpack.security._installed_distributions", return_value={"requests": "2.32.0"}):
            report = audit_dependencies(root, include_installed=True, query=lambda name, version: {"vulns": []}, attempts=1)
        self.assertEqual(report["status"], "pass")
        self.assertTrue(report["include_installed"])
        self.assertEqual(report["dependencies"][0]["sources"], ["installed-environment"])

    def test_security_audit_follows_requirement_includes_inside_project(self):
        root = self._project([])
        (root / "base.txt").write_text("requests>=2\n", encoding="utf-8")
        (root / "requirements-extra.txt").write_text("-r base.txt\n", encoding="utf-8")
        with patch("researchpack.security._installed_version", return_value="2.0.0"):
            report = audit_dependencies(root, dependency_files=["requirements-extra.txt"], query=lambda name, version: {"vulns": []}, attempts=1)
        self.assertEqual(report["dependencies"][0]["sources"], ["base.txt"])

    def test_security_audit_queries_dependencies_concurrently_with_stable_output(self):
        root = self._project([])
        (root / "pyproject.toml").write_text(
            "[project]\nname = 'fixture'\nversion = '1.0.0'\ndependencies = ['alpha>=1', 'beta>=1', 'gamma>=1', 'delta>=1']\n",
            encoding="utf-8",
        )
        active = 0
        peak = 0
        lock = threading.Lock()

        def query(name, version):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with lock:
                active -= 1
            return {"vulns": []}

        with patch("researchpack.security._installed_version", return_value="1.0.0"):
            report = audit_dependencies(root, query=query, attempts=1, max_workers=4)
        self.assertEqual(report["status"], "pass")
        self.assertEqual(report["query_count"], 4)
        self.assertGreaterEqual(peak, 2)
        self.assertEqual([item["name"] for item in report["dependencies"]], ["alpha", "beta", "gamma", "delta"])

    def test_security_audit_rejects_zero_workers(self):
        root = self._project([])
        with self.assertRaises(ValueError):
            audit_dependencies(root, max_workers=0)


if __name__ == "__main__":
    unittest.main()
