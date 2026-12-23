"""
Offline tests of the QE platform overrides (qe_common.apply_overrides):
constants of local_Agent.py, locator_agent.py and robot_generator.py are
replaced only when QE_AGENT_OVERRIDES names a file, only by values of the
same type, and before anything is built from them.

    python -m unittest discover -s agent\\tests -p "test_agent_overrides.py"
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from qe_common import OVERRIDES_ENV, apply_overrides, overrides_for  # noqa: E402


def run_script(code, overrides=None):
    """Import the scripts in a fresh interpreter (module constants are set at import)."""
    env = {k: v for k, v in os.environ.items() if k != OVERRIDES_ENV}
    env["PYTHONIOENCODING"] = "utf-8"
    tmp = None
    if overrides is not None:
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(overrides, tmp)
        tmp.close()
        env[OVERRIDES_ENV] = tmp.name
    try:
        res = subprocess.run([sys.executable, "-c", code], cwd=_SRC, env=env,
                             capture_output=True, text=True, timeout=120)
    finally:
        if tmp:
            os.unlink(tmp.name)
    if res.returncode != 0:
        raise AssertionError(res.stderr)
    return res.stdout


class ApplyOverridesTests(unittest.TestCase):
    def setUp(self):
        self.saved = os.environ.pop(OVERRIDES_ENV, None)
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        os.environ.pop(OVERRIDES_ENV, None)
        if self.saved is not None:
            os.environ[OVERRIDES_ENV] = self.saved
        self.tmp.cleanup()

    def write(self, data):
        path = os.path.join(self.tmp.name, "o.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        os.environ[OVERRIDES_ENV] = path

    def test_nothing_without_the_variable(self):
        ns = {"MODEL": "a"}
        self.assertEqual(apply_overrides(ns, "x.py"), {})
        self.assertEqual(ns["MODEL"], "a")

    def test_same_type_only_and_known_names_only(self):
        self.write({"x.py": {"MODEL": "b", "NUM_CTX": "big", "RATE": 1, "NEW": 5, "FLAG": 0}})
        ns = {"MODEL": "a", "NUM_CTX": 8192, "RATE": 0.5, "FLAG": False}
        changed = apply_overrides(ns, "x.py")
        self.assertEqual(changed, {"MODEL": "b", "RATE": 1.0})
        self.assertEqual(ns, {"MODEL": "b", "NUM_CTX": 8192, "RATE": 1.0, "FLAG": False})
        self.assertIsInstance(ns["RATE"], float)
        self.assertNotIn("NEW", ns)

    def test_other_files_and_bad_files_change_nothing(self):
        self.write({"other.py": {"MODEL": "b"}})
        ns = {"MODEL": "a"}
        self.assertEqual(apply_overrides(ns, "x.py"), {})
        self.write("{not json")
        self.assertEqual(apply_overrides(ns, "x.py"), {})
        os.environ[OVERRIDES_ENV] = os.path.join(self.tmp.name, "missing.json")
        self.assertEqual(apply_overrides(ns, "x.py"), {})
        self.assertEqual(ns["MODEL"], "a")


class ScriptOverrideTests(unittest.TestCase):
    CODE = ("import local_Agent as p, locator_agent as l, robot_generator as g; "
            "print(repr((p.MODEL, p.BATCH_STEPS, l.MODEL, l.KEEP_PER_BATCH, None, "
            "l.NAMED_COVERAGE, g.COVER_CHECKS, any('IN RANGE    7' in line for line in g.CLICK_AS_USER))))")

    def test_scripts_unchanged_without_overrides(self):
        out = run_script(self.CODE).strip().splitlines()[-1]
        values = eval(out)
        self.assertEqual(values[0], "qwen2.5-coder:3b")
        self.assertEqual(values[1], 6)
        self.assertEqual(values[3], 3)
        self.assertFalse(values[7])

    def test_scripts_take_platform_values_before_building_from_them(self):
        out = run_script(self.CODE, {
            "local_Agent.py": {"MODEL": "qwen2.5:7b", "BATCH_STEPS": 4},
            "locator_agent.py": {"MODEL": "qwen2.5:7b", "KEEP_PER_BATCH": 4, "NAMED_COVERAGE": 0.7},
            "robot_generator.py": {"COVER_CHECKS": 7}})
        lines = out.strip().splitlines()
        values = eval(lines[-1])
        self.assertEqual(values[0], "qwen2.5:7b")
        self.assertEqual(values[1], 4)
        self.assertEqual(values[2], "qwen2.5:7b")
        self.assertEqual(values[3], 4)
        self.assertEqual(values[5], 0.7, "constants defined late in the file are overridden too")
        self.assertEqual(values[6], 7)
        self.assertTrue(values[7], "CLICK_AS_USER is built with the overridden COVER_CHECKS")
        self.assertTrue(any(l.startswith("overrides: locator_agent.py") for l in lines))

    def test_filter_schema_uses_the_overridden_keep_per_batch(self):
        out = run_script("import json, locator_agent as l; print(json.dumps(l.FILTER_SCHEMA))",
                         {"locator_agent.py": {"KEEP_PER_BATCH": 4}})
        self.assertIn('"maxItems": 4', out.strip().splitlines()[-1])


class OverridesForTests(unittest.TestCase):
    """ARC-61: the scripts read their settings from overrides_for's result; no script's globals() are rewritten."""

    def with_file(self, data):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(data, handle)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        old = os.environ.get(OVERRIDES_ENV)
        os.environ[OVERRIDES_ENV] = handle.name
        self.addCleanup(lambda: os.environ.pop(OVERRIDES_ENV, None) if old is None
                        else os.environ.__setitem__(OVERRIDES_ENV, old))

    def test_nothing_changes_without_the_variable(self):
        os.environ.pop(OVERRIDES_ENV, None)
        self.assertEqual(overrides_for("x.py", {"A": 1}), {"A": 1})

    def test_only_listed_names_of_the_same_type_are_replaced_and_the_input_is_not_touched(self):
        self.with_file({"x.py": {"A": 5, "B": 2, "C": "no", "D": 9}, "y.py": {"A": 7}})
        current = {"A": 1, "B": 1.5, "C": 3}
        got = overrides_for("x.py", current)
        self.assertEqual(got, {"A": 5, "B": 2.0, "C": 3})        # D is not a setting; C's type differs
        self.assertIsInstance(got["B"], float)
        self.assertEqual(current, {"A": 1, "B": 1.5, "C": 3}, "the defaults passed in are left as they were")

    def test_a_later_file_name_wins(self):
        self.with_file({"old.py": {"A": 2}, "new.py": {"A": 3}})
        self.assertEqual(overrides_for(("old.py", "new.py"), {"A": 1})["A"], 3)

    def test_no_script_rewrites_its_globals_for_overrides(self):
        for name in sorted(os.listdir(_SRC)):
            if name.endswith(".py"):
                with open(os.path.join(_SRC, name), encoding="utf-8") as file:
                    self.assertNotIn("apply_overrides(globals()", file.read(), name)

    def test_a_supervisor_and_a_late_runtime_setting_still_come_through_the_variable(self):
        out = run_script("import supervisor as s, runtime_scripts as r, concrete_steps as c, learning_store as l, "
                         "keyword_groups as k; print(s.MAX_FIX_ROUNDS, r.COVER_PAUSE, c.CONVERT_IN_BUILD, "
                         "l.MAX_EXAMPLES, k.NUM_CTX)",
                         {"supervisor.py": {"MAX_FIX_ROUNDS": 9}, "robot_generator.py": {"COVER_PAUSE": "2s"},
                          "concrete_steps.py": {"CONVERT_IN_BUILD": True}, "learning_store.py": {"MAX_EXAMPLES": 5},
                          "keyword_groups.py": {"NUM_CTX": 4096}})
        self.assertEqual(out.strip().splitlines()[-1], "9 2s True 5 4096")


if __name__ == "__main__":
    unittest.main()
