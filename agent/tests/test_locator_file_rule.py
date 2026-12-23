"""NEW-303: a page class's locator file is resolved by ONE rule (learning_store.locator_file)."""
import re
import sys
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import learning_store  # noqa: E402


class LocatorFileRule(unittest.TestCase):
    def test_new_project_uses_the_locators_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(learning_store.locator_file(tmp, "HomePage"),
                             Path(tmp) / "Pages" / "locators" / "HomePage.locators.json")

    def test_older_file_stays_where_it_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            older = Path(tmp) / "Pages" / "HomePage.locators.json"
            older.parent.mkdir(parents=True)
            older.write_text("{}", encoding="utf-8")
            self.assertEqual(learning_store.locator_file(tmp, "HomePage"), older)
            self.assertEqual(learning_store.locator_file(tmp, "Other"),
                             Path(tmp) / "Pages" / "locators" / "Other.locators.json")

    def test_no_other_module_builds_the_path(self):
        """Guard: no module in agent/src builds a Pages/.../<class>.locators.json path by itself."""
        pattern = re.compile(r'f"[^"]*\{[^}]*\}\.locators\.json"|f"\{[^}]*\}\.locators\.json"|"locators"\s*/')
        # web_common ships alone into a generated framework (no learning_store there): its copy is the one
        # justified exception, and test_shipped_runtime_agrees_with_the_rule proves it picks the same file.
        allowed = {"learning_store.py", "web_common.py"}
        for file in sorted(SRC.rglob("*.py")):
            if file.name in allowed:
                continue
            for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
                self.assertIsNone(pattern.search(line), f"{file.name}:{number} builds a locator path: {line.strip()}")

    def test_shipped_runtime_agrees_with_the_rule(self):
        """The runtime's locator_entry (script_support/web_common.py) picks the file learning_store names, also when
        a class has both the older and the new file."""
        sys.path.insert(0, str(SRC / "script_support"))
        import web_common
        for both in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                for sub, mark in (("locators", "new"), ("", "older")):
                    folder = Path(tmp) / "Pages" / sub
                    folder.mkdir(parents=True, exist_ok=True)
                    if sub == "" and not both:
                        continue
                    (folder / "P.locators.json").write_text('{"k": {"v": "%s"}}' % mark, encoding="utf-8")
                saved, web_common.APP_DIR = web_common.APP_DIR, Path(tmp)
                web_common._PAGES.clear()
                try:
                    chosen = learning_store.locator_file(tmp, "P")
                    expected = "older" if both else "new"
                    self.assertEqual(chosen.parent.name, "Pages" if both else "locators")
                    self.assertEqual(web_common.locator_entry("P", "k"), {"v": expected})
                finally:
                    web_common.APP_DIR = saved
                    web_common._PAGES.clear()


if __name__ == "__main__":
    unittest.main()
