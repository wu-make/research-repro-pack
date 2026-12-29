from __future__ import annotations

import unittest
from pathlib import Path

import researchpack

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 uses the declared dependency
    import tomli as tomllib


class PackagingMetadataTests(unittest.TestCase):
    def test_import_version_matches_project_metadata(self):
        project = Path(__file__).resolve().parents[1]
        metadata = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(researchpack.__version__, metadata["project"]["version"])

    def test_publish_workflow_closes_python_heredocs(self):
        project = Path(__file__).resolve().parents[1]
        workflow = (project / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8")
        starts = sum(line.strip() == "python - <<'PY'" for line in workflow.splitlines())
        ends = sum(line.strip() == "PY" for line in workflow.splitlines())
        self.assertGreater(starts, 0)
        self.assertEqual(starts, ends)
        self.assertIn("- name: Install the published package from public PyPI", workflow)
        self.assertIn("error.code == 429", workflow)
        self.assertIn("500 <= error.code < 600", workflow)
        self.assertIn("urllib.error.URLError", workflow)

    def test_native_macos_workflow_uses_real_install(self):
        project = Path(__file__).resolve().parents[1]
        workflow = (project / ".github" / "workflows" / "macos-native.yml").read_text(encoding="utf-8")
        self.assertIn("runs-on: macos-15-intel", workflow)
        self.assertIn('python-version: ["3.11"]', workflow)
        self.assertIn("python -m pip install --disable-pip-version-check .", workflow)
        self.assertIn("python -m researchpack --version", workflow)
        self.assertNotIn("pip install --editable", workflow)


if __name__ == "__main__":
    unittest.main()
