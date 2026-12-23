"""RUL-23: the owner documents describe the framework-neutral product, with no client or application names, and the
handover of 7 Oct is archived."""

import json
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN = json.loads((Path(__file__).parent / "data" / "doc_forbidden_words.json").read_text(encoding="utf-8"))
DOCS = ("PRODUCT.md", "README.md", "agent/intelligence/README.md", "agent/intelligence/design/DESIGN.md")
FRAMEWORKS = ("Playwright TypeScript", "JavaScript", "Python", "Robot Framework")


class TestDocsNeutral(unittest.TestCase):

    def test_no_client_or_application_names_in_any_tracked_markdown_file(self):
        listed = subprocess.run(["git", "-c", "core.quotepath=off", "ls-files", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True)
        files = [f for f in listed.stdout.splitlines() if f and f not in FORBIDDEN["never_edit"]]
        self.assertGreater(len(files), 20, "the listing of tracked .md files works")
        words = re.compile("|".join(FORBIDDEN["words"]), re.I)
        for name in files:
            if (ROOT / name).is_file():
                found = words.search((ROOT / name).read_text(encoding="utf-8", errors="replace"))
                self.assertIsNone(found, f"{name}: {found and found.group(0)}")

    def test_product_and_readme_name_the_supported_frameworks(self):
        for name in ("PRODUCT.md", "README.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            for framework in FRAMEWORKS:
                self.assertIn(framework, text, f"{name}: {framework}")
        self.assertIn("API tests", (ROOT / "README.md").read_text(encoding="utf-8"))
        # the one current design document says so in its head (the work plan it replaced is archived)
        self.assertIn("framework-neutral", (ROOT / "agent/intelligence/design/DESIGN.md").read_text(encoding="utf-8")[:1500])
        self.assertFalse((ROOT / "agent/intelligence/WORKPLAN.md").exists())

    def test_handover_is_archived_with_its_date(self):
        self.assertFalse((ROOT / "HANDOVER.md").exists())
        head = (ROOT / "docs/archive/HANDOVER.md").read_text(encoding="utf-8")[:900]
        self.assertIn("7 Oct", head)


if __name__ == "__main__":
    unittest.main()
