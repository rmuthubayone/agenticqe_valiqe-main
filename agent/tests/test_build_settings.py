"""
ARC-61: a build's switches (GAP_PAGES, RUN_HEAL, DISCOVER_DENY) are read once into its settings and travel with its
arguments; the module names are only the defaults.

    python -m unittest agent.tests.test_build_settings
"""

import ast
import os
import sys
import unittest
from argparse import Namespace
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import build_common  # noqa: E402
import orchestrator  # noqa: E402


class BuildSettingsTests(unittest.TestCase):
    def test_the_module_names_are_the_defaults(self):
        with mock.patch.object(orchestrator, "GAP_PAGES", True), mock.patch.object(orchestrator, "RUN_HEAL", True):
            made = build_common.build_settings(Namespace())
            self.assertTrue(made.gap_pages and made.run_heal and made.discover_deny)
        made = build_common.build_settings(None)
        self.assertEqual((made.gap_pages, made.run_heal, made.discover_deny), (False, False, True))

    def test_allow_denied_turns_the_deny_check_off(self):
        self.assertFalse(build_common.build_settings(Namespace(discover_allow_denied=True)).discover_deny)
        self.assertTrue(build_common.build_settings(Namespace(discover_allow_denied=False)).discover_deny)

    def test_the_settings_a_build_carries_win_over_the_module_names_and_do_not_leak_to_another_build(self):
        mine = Namespace(build_settings=build_common.BuildSettings(True, True, False))
        other = Namespace()
        with mock.patch.object(orchestrator, "GAP_PAGES", False):
            self.assertTrue(build_common.build_settings(mine).gap_pages)
            self.assertFalse(build_common.build_settings(other).gap_pages)
        self.assertFalse(build_common.build_settings(mine).discover_deny)
        self.assertTrue(build_common.build_settings(other).discover_deny)

    def test_a_part_reads_the_carried_settings(self):
        import run_stage
        ctx = {"args": Namespace(discover=1, run="live", build_settings=build_common.BuildSettings(False, False, True)),
               "out": None}
        self.assertEqual(run_stage.script_heal_env(ctx, "playwright-ts"), {})

    def test_the_parts_do_not_read_the_switches_by_module_name(self):
        for name in ("stages_identify", "run_stage", "discovery_rounds"):
            with open(os.path.join(_SRC, name + ".py"), encoding="utf-8") as file:
                tree = ast.parse(file.read())
            used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)
                    and n.id in ("GAP_PAGES", "RUN_HEAL", "DISCOVER_DENY")}
            self.assertEqual(used, set(), name)


if __name__ == "__main__":
    unittest.main()
