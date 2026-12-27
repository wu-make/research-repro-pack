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


if __name__ == "__main__":
    unittest.main()
