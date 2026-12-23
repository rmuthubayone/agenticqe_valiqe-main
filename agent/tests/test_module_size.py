"""
ARC-17 / ARC-60: no module in agent/src grows back into one giant file, and the build's reuse follows a split module.

    python -m unittest agent.tests.test_module_size

The crawler (crawler.py) and the locator (locator_agent.py) are split by responsibility into crawl_*.py and
locator_*.py parts; the two entry points only re-export their names and keep the command line.
"""

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

LIMIT = 1850                # lines (ARC-17: crawl_page.py is split, the largest module left is under it)
ENTRY_LIMIT = 600           # crawler.py and locator_agent.py: re-exports and the command line only

# Over the limit today, each with its reason (not part of the crawler / locator split; to be split on their own):
EXCEPTIONS = {
    "local_Agent.py": "the planner: one module, split not yet planned",
    "crawl_scans.py": "the scan reader and writer: one module, split not yet planned",
}


def _lines(name):
    with open(os.path.join(_SRC, name), encoding="utf-8") as file:
        return sum(1 for _ in file)


class ModuleSize(unittest.TestCase):
    def test_no_module_over_the_limit_except_the_listed(self):
        too_big = {}
        for name in sorted(os.listdir(_SRC)):
            if name.endswith(".py") and name not in EXCEPTIONS:
                count = _lines(name)
                if count > LIMIT:
                    too_big[name] = count
        self.assertEqual(too_big, {}, f"modules over {LIMIT} lines: split them by responsibility")

    def test_the_exceptions_are_still_needed(self):
        for name in EXCEPTIONS:
            self.assertGreater(_lines(name), LIMIT, f"{name} is now within the limit: remove it from EXCEPTIONS")

    def test_the_entry_points_stay_small(self):
        for name in ("crawler.py", "locator_agent.py"):
            self.assertLessEqual(_lines(name), ENTRY_LIMIT, f"{name} is an entry point: keep the code in its parts")


class PageCrawlHalves(unittest.TestCase):
    """ARC-17: a page crawl is one class over two halves - navigating (moving between pages and states, clicking,
    transitions, leaving the site) and reading the DOM (scanning elements and states) - neither importing the other."""

    def test_the_class_is_made_of_the_two_halves_and_they_do_not_import_each_other(self):
        import crawl_navigate
        import crawl_page
        import crawl_read_dom
        self.assertEqual(crawl_page.PageCrawl.__bases__, (crawl_navigate.PageNavigation, crawl_read_dom.PageDomReading))
        self.assertIs(crawl_page.PageCrawl.open_entry, crawl_navigate.PageNavigation.open_entry)
        self.assertIs(crawl_page.PageCrawl.scan, crawl_read_dom.PageDomReading.scan)
        for name, other in (("crawl_navigate.py", "crawl_read_dom"), ("crawl_read_dom.py", "crawl_navigate")):
            with open(os.path.join(_SRC, name), encoding="utf-8") as file:
                self.assertIsNone(re.search(rf"^(from|import) {other}\b", file.read(), re.M), name)


class SplitModulesInTheBuildsReuse(unittest.TestCase):
    """The locator is split into parts (ARC-60): the build's reuse keys follow every part."""

    RULES = "LIMIT = {limit}\n\n\ndef decide(text):\n    return text[:LIMIT]\n"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "locator_agent.py").write_text("from locator_rules import decide, LIMIT\n", encoding="utf-8")
        (self.dir / "locator_rules.py").write_text(self.RULES.format(limit=3), encoding="utf-8")
        (self.dir / "local_Agent.py").write_text("from locator_agent import decide, LIMIT\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_hash_of_the_locator_changes_with_any_part(self):
        from build_common import file_hash
        before = file_hash(self.dir / "locator_agent.py")
        (self.dir / "locator_rules.py").write_text(self.RULES.format(limit=4), encoding="utf-8")
        self.assertNotEqual(file_hash(self.dir / "locator_agent.py"), before)

    def test_a_file_without_parts_hashes_as_before(self):
        import hashlib
        from build_common import file_hash
        path = self.dir / "local_Agent.py"
        self.assertEqual(file_hash(path), hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest())

    def test_the_plan_finds_the_definitions_it_uses_in_the_parts(self):
        from stage_reuse import used_definitions
        found = used_definitions(self.dir / "locator_agent.py", self.dir / "local_Agent.py")
        self.assertEqual(sorted(found[0]), ["LIMIT", "decide"])


class NoDirectPatchOnTheEntryModules(unittest.TestCase):
    """A part holds its own binding of every name it imports, so a test that assigns or patches a name on crawler or
    locator_agent reaches only the entry module. Use crawl_patch.object (it patches the parts too)."""

    NAMES = r"(?:crawler|locator_agent|la|locator)"
    PATTERNS = (
        re.compile(r"^[ \t]*" + NAMES + r"\.\w+(?:[ \t]*,[ \t]*" + NAMES + r"\.\w+)*[ \t]*=(?!=)", re.M),  # crawler.name = x
        re.compile(r"setattr\(\s*" + NAMES + r"\s*,"),
        re.compile(r"patch\(\s*[\"'](?:crawler|locator_agent)\."),
        re.compile(r"(?<!crawl_)patch\.object\(\s*" + NAMES + r"\s*,"),
    )

    def test_no_test_patches_an_entry_module_directly(self):
        tests = Path(__file__).resolve().parent
        found = []
        for root in (tests, tests.parent / "intelligence" / "tests"):
            for path in sorted(root.glob("*.py")):
                if path.name in ("crawl_patch.py", Path(__file__).name):
                    continue
                text = path.read_text(encoding="utf-8")
                for pattern in self.PATTERNS:
                    for match in pattern.finditer(text):
                        line = text.count("\n", 0, match.start()) + 1
                        found.append(f"{path.name}:{line}: {match.group(0).strip()}")
        self.assertEqual(found, [], "assign or patch through crawl_patch.object(crawler | locator_agent, name, value)")


if __name__ == "__main__":
    unittest.main()
