"""
The build coordinator split into modules (ARC-12): the reuse of earlier model answers decides as before.

The keys that decide whether a stage's earlier answer is reused - the model stages' code hashes (MODEL_STAGE_CODE,
the plan's part of the locator), the route's and the merge's inputs - were recorded from the single-file
orchestrator on a fixed set of code files and a fixed test. The same files must give the same keys, and a build
recorded then must still be reused.

    python -m unittest agent.tests.test_unit_build_split -v
"""

import builtins
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import orchestrator  # noqa: E402
import stage_reuse  # noqa: E402


# The code files of the fixture: each holds fixed text, so its hash is fixed. The planner imports two of the
# locator's functions: only those (and what they use) are the plan's part of the locator.
CODE = {
    "local_Agent.py": "from locator_agent import classify, keyword_of\nVALUE = 1\n",
    "locator_agent.py": ("import re\n\nLIMIT = 3\n\n\ndef helper(text):\n    return text.strip()\n\n\n"
                         "def classify(text):\n    return helper(text)[:LIMIT]\n\n\n"
                         "def keyword_of(text):\n    return text.title()\n\n\n"
                         "def unused(text):\n    return text\n"),
    "qe_common.py": "# common\nVALUE = 2\n",
    "action_catalog.json": '{"actions": ["click", "type"]}\n',
    "framework_index.py": "# framework index\nKEYWORDS_FILE = 'k.json'\n",
    "script_index.py": "# script index\n",
    "crawl_scans.py": "# route\n",
    "app_index.py": "# index\n",
    "test_data.py": "# data\n",
    "test_case_format.py": "# format\n",
    "dom_pruner.py": "# pruner\n",
    "stable_selectors.py": "# selectors\n",
    "scan_merger.py": "# merger\n",
}
TEST_CASE = {"objective": "Save a form", "steps": [{"step": 1, "action": "Click the Save button"}]}
PLAN = {"test_mapping": [{"step": 1, "capability": "click save"}]}
MERGED = {"elements": [{"key": "save", "role": "button"}]}
PRUNED = {"elements": [{"key": "save"}], "metadata": {"scan_meta": {"page": "home"}}}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode("utf-8")).hexdigest()


# Recorded from the single-file orchestrator (before the split) on the fixture above; script_index.py joined the
# model stages' code (RUL-06), so the code hashes and what holds them were recorded again with it.
RECORDED = {
    "model_stage_code": ["local_Agent.py", "locator_agent.py", "qe_common.py", "action_catalog.json",
                         "framework_index.py", "script_index.py"],
    "route_code": ["crawl_scans.py", "app_index.py", "test_data.py", "test_case_format.py", "locator_agent.py",
                   "dom_pruner.py", "stable_selectors.py", "framework_index.py", "script_index.py"],
    "code_hashes": "7615223190c930fe30e07dba76f2cb91558c751b09e3620d5db992a65b93f4a9",
    "plan_code_hashes": "0ea67dd5c1b75bedafb580c9b7311f7c46875577621a21ec89a83ae46b1bc797",
    "route_inputs": "8865202ab08bcc0d41e78179e52280cb1b61043e323df8ab2916f83e85c7cdfe",
    "merge_inputs": "70e657931c53a404f1f41bb20603e8d4353068de642fd2a0b4bb3865cc1fe0bc",
    "locate_inputs": {
        "test_case_sha256": "295fed5bca6b88c08e0e8476ec874f3dedd33eb01e35fda064818295fbd9ab54",
        "mapping_sha256": "009141b9b82d7ecc9caf9db72b67b80d06082b4b58e83f5e694212452dfc4c22",
        "merged_sha256": "046b7dd7632e168a5d38dc996728de10edcebddad77caa8a440cf67c0fb0b879",
        "code_sha256": {
            "local_Agent.py": "542df951852f4bdfb19c3e2fb01bb2408feab145837f42d219cc8f8ae8118e9c",
            "locator_agent.py": "4f14b6170758529d60de8a501bcc3a9c1fb0ef912098337ddfeb5d1244e4a4b9",
            "qe_common.py": "bc94ba866d5968cbe5316dab1ed689cb7c05bda149279f46f0a7317403694b66",
            "action_catalog.json": "089227dd778af58e3d01924f6270ccba5691b7f162929d0a8902dbd65a00f7a9",
            "framework_index.py": "7faea4313474ca0b86390faa6c54e8cf8af6fad2063ffbbd2fe051fe39f0eeae",
            "script_index.py": "4a784f21ef237daa4ad646682397efe4678241504f45b846590a4058a36801d1",
        },
    },
}


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Bytes: the same on every system (text mode would write Windows line ends there, other hashes).
    path.write_bytes((data if isinstance(data, str) else json.dumps(data, indent=2)).encode("utf-8"))


class ReuseKeys(unittest.TestCase):
    """The keys deciding reuse are the same as the single-file orchestrator's, and its recorded build is reused."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.code = tmp / "code"
        for name, text in CODE.items():
            write(self.code / name, text)
        self.out = tmp / "out"
        (self.out / "logs").mkdir(parents=True)
        self.library = tmp / "crawl"
        self.library.mkdir()
        write(tmp / "case.json", TEST_CASE)
        write(self.out / "capability_plan.json", PLAN)
        write(self.out / "merged_elements.json", MERGED)
        write(self.out / "pages" / "1.pruned.json", PRUNED)
        self.paths = {"plan": self.out / "capability_plan.json", "merged": self.out / "merged_elements.json",
                      "step_plan": self.out / "step_plan.json", "bound": self.out / "test_case.bound.json",
                      "expanded": self.out / "test_case.expanded.json", "checks": self.out / "test_case.checks.json",
                      "pruned": [self.out / "pages" / "1.pruned.json"]}
        self.context = {"paths": self.paths, "test_case_file": tmp / "case.json", "data_test_case": None,
                        "test_case": TEST_CASE, "corrections_file": tmp / "data_decisions.json",
                        "data_config": {"marker": "||", "kinds": ["product"]}, "library": self.library,
                        "logs": self.out / "logs", "out": self.out, "report": {"stages": {}},
                        "args": SimpleNamespace(fresh=False)}
        self.model_runs = 0
        env = dict(os.environ)
        env.pop(orchestrator.OVERRIDES_ENV, None)
        # The recorded keys are of this fixed list of files (the list itself is derived from the imports, ARC-56,
        # and is tested in test_stage_reuse); the mechanics of the keys are what this checks.
        recorded = tuple(RECORDED["model_stage_code"])
        self._patches = [mock.patch.object(orchestrator, "CODE_DIR", self.code),
                         mock.patch.object(stage_reuse, "MODEL_STAGE_CODE", recorded),
                         mock.patch.object(stage_reuse, "PLAN_CODE", recorded),
                         mock.patch.object(orchestrator, "GAP_PAGES", False),
                         mock.patch.object(orchestrator, "model_stage", self.fake_model_stage),
                         mock.patch.dict(os.environ, env, clear=True)]
        for patch in self._patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self._patches):
            patch.stop()
        self._tmp.cleanup()

    def fake_model_stage(self, context, stage, command, **kwargs):
        self.model_runs += 1
        write(context["paths"]["step_plan"], {"steps": [{"step": 1, "status": "MATCH"}]})
        context["report"]["stages"].setdefault(stage, {})["status"] = "OK"
        return 0

    def locate(self):
        with redirect_stdout(io.StringIO()):
            orchestrator.stage_locate(self.context)
        return self.context["report"]["stages"]["locate"]

    def keys(self):
        """What decides reuse, on the fixture: each key as a digest (the code's file names in the clear)."""

        def merged(context, stage, command, **kwargs):
            write(self.paths["merged"], MERGED)
            return 0

        self.locate()                       # first: the merge records its inputs (temporary paths) in its file
        located = orchestrator.built_from(self.paths["step_plan"])
        with mock.patch.object(orchestrator, "run_command", merged), \
                mock.patch.object(orchestrator, "bind_crawled_elements", lambda context: None), \
                redirect_stdout(io.StringIO()):
            orchestrator.stage_merge(self.context)
        merge = dict(orchestrator.built_from(self.paths["merged"]))
        merge.pop("pruned")                 # the fixture's temporary paths
        return {
            "model_stage_code": list(stage_reuse.MODEL_STAGE_CODE),
            "route_code": list(orchestrator.ROUTE_CODE),
            "code_hashes": digest(orchestrator.code_hashes()),
            "plan_code_hashes": digest(orchestrator.plan_code_hashes()),
            "route_inputs": digest(orchestrator.route_inputs(self.context)),
            "merge_inputs": digest(merge),
            "locate_inputs": located,
        }

    def test_the_keys_are_the_ones_recorded_before_the_split(self):
        keys = self.keys()
        # ARC-52 adds the prompt and model the locate stage used; it is held only against builds that recorded it
        # (test_a_build_recorded_before_the_split_is_reused), so every key recorded before stays as it was.
        import stage_reuse
        located = dict(keys["locate_inputs"])
        self.assertIn(stage_reuse.PROMPT_MODEL_KEY, located)
        located.pop(stage_reuse.PROMPT_MODEL_KEY)
        keys = {**keys, "locate_inputs": located}
        for name, value in RECORDED.items():
            self.assertEqual(keys[name], value, name)

    def test_a_build_recorded_before_the_split_is_reused(self):
        write(self.paths["step_plan"], {"steps": [{"step": 1, "status": "MATCH"}],
                                        "metadata": {"built_from": RECORDED["locate_inputs"]}})
        entry = self.locate()
        self.assertEqual(self.model_runs, 0, "the model is not asked again")
        self.assertEqual(entry.get("note"), "reused")

    def test_a_changed_step_reading_file_finds_elements_again_for_a_build_that_recorded_it(self):
        """GAP-45: verify_checks.py, table_rows.py and paging_steps.py read steps; a build records them and runs the
        locate stage again when one changed. A build recorded before (without them) is still reused."""
        for name in orchestrator.STEP_READING_CODE:
            write(self.code / name, f"# {name}" + chr(10))
        self.locate()
        recorded = orchestrator.built_from(self.paths["step_plan"])
        self.assertEqual(sorted(recorded[orchestrator.FINDING_CODE_KEY]), sorted(orchestrator.STEP_READING_CODE))
        runs = self.model_runs
        self.locate()
        self.assertEqual(self.model_runs, runs, "unchanged: reused")
        write(self.code / "table_rows.py", "# table_rows.py changed" + chr(10))
        entry = self.locate()
        self.assertEqual(self.model_runs, runs + 1, "a changed step-reading file asks again")
        self.assertIn("table_rows.py", " ".join(entry["rerun"]))

    def test_a_build_recorded_without_the_step_reading_files_is_reused_when_they_change(self):
        write(self.paths["step_plan"], {"steps": [{"step": 1, "status": "MATCH"}],
                                        "metadata": {"built_from": RECORDED["locate_inputs"]}})
        for name in orchestrator.STEP_READING_CODE:
            write(self.code / name, f"# {name} newer" + chr(10))
        entry = self.locate()
        self.assertEqual(self.model_runs, 0)
        self.assertEqual(entry.get("note"), "reused")

    def test_a_changed_code_file_of_the_plans_part_of_the_locator_still_plans_again(self):
        before = orchestrator.plan_code_hashes()
        write(self.code / "locator_agent.py", CODE["locator_agent.py"].replace("unused(text)", "other(text)"))
        self.assertEqual(orchestrator.plan_code_hashes(), before, "a function the plan does not use")
        write(self.code / "locator_agent.py", CODE["locator_agent.py"].replace("LIMIT = 3", "LIMIT = 4"))
        self.assertNotEqual(orchestrator.plan_code_hashes(), before, "a value a used function reads")



def global_reads(path):
    """Names a module's functions and classes read as globals (symtable), and its top level's reads."""

    import symtable
    names = set()

    def walk(table):
        for child in table.get_children():
            for symbol in child.get_symbols():
                if symbol.is_global() or (child.get_type() == "class" and symbol.is_referenced()
                                          and not symbol.is_assigned()):
                    names.add(symbol.get_name())
            walk(child)

    top = symtable.symtable(Path(path).read_text(encoding="utf-8"), str(path), "exec")
    walk(top)
    return names | {symbol.get_name() for symbol in top.get_symbols() if symbol.is_referenced()}


class EntryPoint(unittest.TestCase):
    """orchestrator.py is the entry point of its parts: their names are its names, a name set on it reaches them."""

    def test_every_name_of_a_part_is_the_entry_points_own(self):
        self.assertTrue(orchestrator.PARTS)
        for part in orchestrator.PARTS:
            for name, value in vars(part).items():
                if not name.startswith("_"):
                    self.assertIs(getattr(orchestrator, name), value, f"{part.__name__}.{name}")

    def test_each_part_has_every_name_it_reads(self):
        known = set(dir(builtins))
        for part in orchestrator.PARTS:
            missing = sorted(global_reads(part.__file__) - set(vars(part)) - known)
            self.assertEqual(missing, [], f"{part.__name__} reads names it does not have")

    def test_the_settings_people_change_stay_in_the_entry_points_file(self):
        """The platform reads the defaults of these settings from orchestrator.py and sets them through it."""

        text = Path(orchestrator.__file__).read_text(encoding="utf-8")
        self.assertIn('overrides_for("orchestrator.py"', text)
        for name in ("MODEL_STAGE_TIMEOUT_S", "GAP_PAGES", "RUN_HEAL", "RUN_TIMEOUT_S", "DISCOVER_DENY"):
            self.assertRegex(text, rf"(?m)^{name} = ", name)

    def test_a_name_patched_on_the_entry_point_is_seen_by_the_parts_and_put_back(self):
        part = orchestrator.PARTS[0]
        original, timeout = orchestrator.run_process, orchestrator.MODEL_STAGE_TIMEOUT_S
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(orchestrator, "run_process", return_value=0) as run, \
                mock.patch.object(orchestrator, "MODEL_STAGE_TIMEOUT_S", 7):
            context = {"logs": Path(tmp), "report": {"stages": {}}, "build": "b"}
            with redirect_stdout(io.StringIO()):
                self.assertEqual(orchestrator.model_stage(context, "plan", ["tool"]), 0)
            self.assertEqual(run.call_count, 1, "the part's run_command ran the patched run_process")
            self.assertEqual(run.call_args.args[2], 7, "and read the patched setting")
        for module in (orchestrator, *orchestrator.PARTS):
            if "run_process" in vars(module):
                self.assertIs(vars(module)["run_process"], original, module.__name__)
            if "MODEL_STAGE_TIMEOUT_S" in vars(module):
                self.assertEqual(vars(module)["MODEL_STAGE_TIMEOUT_S"], timeout, module.__name__)

    def test_a_default_set_on_the_entry_point_reaches_the_parts(self):
        before = orchestrator.DISCOVER_DENY
        try:
            orchestrator.share("DISCOVER_DENY", not before)
            for part in orchestrator.PARTS:
                if "DISCOVER_DENY" in part._ENTRY_NAMES:
                    self.assertEqual(part.DISCOVER_DENY, not before, part.__name__)
            self.assertEqual(orchestrator.build_settings().discover_deny, not before)
        finally:
            orchestrator.share("DISCOVER_DENY", before)

    def test_a_copy_loaded_from_its_file_works(self):
        """The platform loads orchestrator.py from its file under a name of its own (qeip.commands)."""

        import importlib.util
        spec = importlib.util.spec_from_file_location("orchestrator_copy_for_a_test", orchestrator.__file__)
        copy = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(copy)
            self.assertTrue(callable(copy.find_test_cases))
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "t1").mkdir()
                (Path(tmp) / "t1" / "test_case.json").write_text('{"steps": [{"action": "Click Save"}]}',
                                                                 encoding="utf-8")
                found, errors = copy.find_test_cases(Path(tmp))
                self.assertEqual(([name for name, _ in found], errors), (["t1"], []))
        finally:
            orchestrator.wire_parts()          # the parts read this module's names again, not the copy's
        for part in orchestrator.PARTS:
            for name in part._ENTRY_NAMES:
                self.assertIs(vars(part)[name], getattr(orchestrator, name), f"{part.__name__}.{name}")


if __name__ == "__main__":
    unittest.main()
