"""
Robot Framework pre-run modifier: leaves quarantined tests (4.5.5) out of a
framework suite run. The platform writes the framework's root (first
line, "#root=<folder>") and the tests' names (robot_results.test_id:
"<framework>:<suite file>::<test name>", one per line) to a file and passes it:

    python -m robot --prerunmodifier "<this file>;<names file>"   (";": a Windows path has a ":") ...

A test is removed when its suite file (relative to the root) and its name
match a line, whatever the framework prefix.
"""

from pathlib import Path

from robot.api import SuiteVisitor


class robot_quarantine(SuiteVisitor):       # the class has the module's name: Robot loads it by file
    def __init__(self, names_file):
        lines = [x.strip() for x in Path(names_file).read_text(encoding="utf-8").splitlines() if x.strip()]
        self.root = Path(lines[0][6:]) if lines and lines[0].startswith("#root=") else Path(".")
        self.keys = {x.split(":", 1)[1] if ":" in x.split("::")[0] else x for x in lines if not x.startswith("#")}
        self.removed = []

    def _held(self, test):
        try:
            rel = Path(test.source).resolve().relative_to(self.root.resolve()).as_posix()
        except (ValueError, TypeError):
            rel = Path(str(test.source or "")).name
        return f"{rel}::{test.name}" in self.keys

    def start_suite(self, suite):
        keep = []
        for t in suite.tests:
            if self._held(t):
                self.removed.append(t.longname)
            else:
                keep.append(t)
        suite.tests = keep

    def end_suite(self, suite):
        suite.suites = [s for s in suite.suites if s.test_count]

    def visit_test(self, test):
        pass
