"""
RUL-25 / NEW-14: Robot is one framework of the build, not a privileged one.

    python -m unittest agent.tests.test_no_robot_privilege

The old Robot-only publishers (page_publisher.py, then robot_publisher.py) are retired: every publish, Robot's too,
goes through the shared publish engine (publish_engine.py) with the project's chosen framework, and nothing imports,
runs or loads either old file; the portal finds where builds publish through publish_paths.py (neutral). Robot-specific
code stays in the modules listed here.
"""

import re
import unittest
from pathlib import Path

AGENT = Path(__file__).resolve().parent.parent

# The Robot adapter: modules that are Robot's own (robot_* and plugin_robot, with robot_generator, the Robot test
# writer).
ROBOT_ADAPTER = {"plugin_robot.py", "robot_check.py", "robot_generator.py"}
# Neutral modules that still import Robot code, each with its reason; a new entry is a decision, and the aim is to
# move each use behind the framework map (publish_writer / runner) so the entry goes.
NEUTRAL_WITH_ROBOT_USE = {
    "orchestrator.py": "registers the Robot plugin (plugin_robot) and runs robot_check.check_suite on a Robot build",
    "publish_engine.py": "its RobotWriter (the map's publish_writer for Robot) emits keyword lines with plugin_robot",
    "framework_publisher.py": "publishes the Robot runtime's keyword library (robot_runtime) into a Robot application",
    "framework_index.py": "indexes a Robot framework's keyword files with robot_merge's parsers",
    "run_stage.py": "the Robot runner checks the published suite (robot_check.check_suite) before running it",
    "run_results.py": "reads a Robot run's calls through plugin_robot.robot_parts",
    "supervisor.py": "reads a Robot test's keyword lines through plugin_robot.robot_parts",
}
ROBOT_IMPORTERS = ROBOT_ADAPTER | set(NEUTRAL_WITH_ROBOT_USE)
PORTAL_NEUTRAL = ("pipeline_files.py", "testdata.py", "app_data.py")
IMPORT = re.compile(r"^\s*(?:import|from) (robot_[a-z_]+|plugin_robot)\b", re.MULTILINE)
RETIRED = re.compile(r"""(?:import|from)\s+(?:page|robot)_publisher\b|["'](?:page|robot)_publisher(?:\.py)?["']""")


class NoRobotPrivilegeTest(unittest.TestCase):

    def sources(self):
        for folder in ("src", "tests", "intelligence"):
            for path in (AGENT / folder).rglob("*.py"):
                if path != Path(__file__).resolve() and "__pycache__" not in path.parts:
                    yield path

    def test_the_retired_publisher_is_gone_and_nothing_loads_it(self):
        for gone in ("page_publisher.py", "robot_publisher.py"):
            self.assertFalse((AGENT / "src" / gone).exists(), f"{gone} is back: publish through publish_engine")
        for path in self.sources():
            text = path.read_text(encoding="utf-8", errors="replace")
            self.assertIsNone(RETIRED.search(text), f"{path.name} still refers to a retired publisher")

    def test_the_portal_finds_where_builds_publish_through_the_neutral_paths(self):
        text = (AGENT / "intelligence" / "qeip" / "pipeline_files.py").read_text(encoding="utf-8")
        self.assertIn("publish_paths.py", text)
        self.assertNotIn("robot_publisher", text)

    def test_only_the_listed_modules_import_a_robot_module(self):
        found = {p.name for p in (AGENT / "src").glob("*.py") if IMPORT.search(p.read_text(encoding="utf-8"))}
        self.assertEqual(found - ROBOT_IMPORTERS, set(), "a module outside the Robot list imports Robot code")

    def test_the_portals_neutral_modules_name_no_robot_file_ending(self):
        for name in PORTAL_NEUTRAL:
            text = (AGENT / "intelligence" / "qeip" / name).read_text(encoding="utf-8")
            self.assertNotIn(".robot", text, f"{name}: a framework's file name comes from its map")

    def test_every_listed_neutral_module_still_needs_its_entry(self):
        for name in NEUTRAL_WITH_ROBOT_USE:
            text = (AGENT / "src" / name).read_text(encoding="utf-8")
            self.assertIsNotNone(IMPORT.search(text), f"{name} no longer imports Robot code: drop its entry")

    def test_the_neutral_publish_modules_do_not_import_the_robot_publisher(self):
        for name in ("publish_paths.py", "framework_publisher.py", "publish_engine.py",
                     "publish_record.py", "publish_callers.py", "publish_scope.py", "publish_writes.py"):     # and the publish engine's parts
            text = (AGENT / "src" / name).read_text(encoding="utf-8")
            self.assertNotIn("robot_publisher", text, name)
            self.assertNotIn("DEFAULT_TARGETS", text, f"{name}: no framework is a default")


if __name__ == "__main__":
    unittest.main()
