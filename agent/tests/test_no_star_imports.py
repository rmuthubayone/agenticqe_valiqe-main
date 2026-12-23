"""
ARC-61: the orchestrator, its parts and the Robot generator wire names with explicit imports, never `import *`.

    python -m unittest agent.tests.test_no_star_imports
"""

import ast
import os
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

MODULES = ("orchestrator", "build_common", "build_scans", "stage_reuse", "run_results", "build_report",
           "stages_identify", "stages_plan", "run_stage", "stages_publish", "build_supervision", "heal_writeback",
           "discovery_rounds", "batch_runs", "robot_generator")


class NoStarImports(unittest.TestCase):
    def test_no_star_import_remains(self):
        for name in MODULES:
            with open(os.path.join(_SRC, name + ".py"), encoding="utf-8") as file:
                tree = ast.parse(file.read())
            stars = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                     and any(alias.name == "*" for alias in node.names)]
            self.assertEqual(stars, [], f"{name}.py has `import *` at lines {stars}")

    def test_orchestrator_still_hands_over_the_part_names(self):
        import orchestrator
        import build_common
        import batch_runs
        for part in (build_common, batch_runs):
            for name in dir(part):
                if name.startswith("_") or name in part._ENTRY_NAMES or hasattr(orchestrator, name):
                    continue
                self.fail(f"orchestrator.{name} is missing (from {part.__name__})")


if __name__ == "__main__":
    unittest.main()
