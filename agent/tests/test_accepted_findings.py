"""SEC-107 / SEC-104: the accepted audit finding is written down for clients; pyproject.toml holds the floors."""

import json
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAPS = ROOT / "agent" / "src" / "framework_maps"


class TestAcceptedFindings(unittest.TestCase):

    def test_node_frameworks_say_why_the_uuid_finding_is_accepted(self):
        for name in ("playwright-ts", "playwright-js"):
            framework = json.loads((MAPS / f"{name}.json").read_text(encoding="utf-8"))
            found = framework["accepted_findings"][0]
            self.assertIn("uuid", found["package"])
            self.assertIn("v4", found["reason"])
            package = framework["runtime"]["json"]["package.json"]
            self.assertIn("Accepted audit finding", package["//"])
            self.assertEqual(package["devDependencies"]["exceljs"], "4.4.0", "re-check the note when this changes")

    def test_pyproject_has_the_floors_and_the_install_doc_names_them(self):
        deps = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
        self.assertIn("certifi>=2026.10.18", deps)
        self.assertIn("setuptools>=84.1.0", deps)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("certifi", readme)
        self.assertIn("SEC-104", readme)


if __name__ == "__main__":
    unittest.main()
