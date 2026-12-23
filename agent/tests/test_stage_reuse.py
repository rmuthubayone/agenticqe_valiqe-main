"""
Tests of when the orchestrator's model stages are reused (orchestrator.py):
the plan's code input is only the locator code the plan uses, and a stage
that runs again says why.

    python -m unittest discover -s agent\\tests -p "test_stage_reuse.py"
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import orchestrator  # noqa: E402


LOCATOR = '''"""The locator."""
import re

WORDS = re.compile(r"\\w+")


def words(text):
    return WORDS.findall(text)


def used(step):
    # Used by the plan.
    return words(step)


def not_used(step):
    return step.upper()
'''

PLANNER = '''from locator import (
    used,
)


def plan(step):
    return used(step)
'''


class UsedCodeHashTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.dir = Path(self._dir.name)
        (self.dir / "planner.py").write_text(PLANNER, encoding="utf-8")

    def tearDown(self):
        self._dir.cleanup()

    def digest(self, locator):
        (self.dir / "locator.py").write_text(locator, encoding="utf-8")
        return orchestrator.used_code_hash(self.dir / "locator.py", self.dir / "planner.py")

    def test_only_the_code_the_planner_reaches_counts(self):
        before = self.digest(LOCATOR)

        self.assertEqual(self.digest(LOCATOR.replace("step.upper()", "step.lower()")), before,
                         "a function the planner never reaches")
        self.assertEqual(self.digest(LOCATOR.replace("# Used by the plan.", "# Changed comment.")), before)
        self.assertEqual(self.digest("\n\n" + LOCATOR), before, "line numbers")

        self.assertNotEqual(self.digest(LOCATOR.replace("return words(step)", "return words(step)[:3]")), before,
                            "the imported function")
        self.assertNotEqual(self.digest(LOCATOR.replace("findall(text)", "findall(text.lower())")), before,
                            "a function it calls")
        self.assertNotEqual(self.digest(LOCATOR.replace('r"\\w+"', 'r"\\S+"')), before,
                            "a constant it reads")
        self.assertNotEqual(self.digest(LOCATOR.replace("import re", "import re\nimport json")), before,
                            "module setup runs for every caller")


class LineEndingHashTests(unittest.TestCase):
    """ARC-65: a file written with Windows line endings hashes as the same file with Unix ones."""

    def test_line_endings_do_not_change_the_hash(self):
        import hashlib
        from build_common import file_hash
        with tempfile.TemporaryDirectory() as tmp:
            unix, windows, other = (Path(tmp) / n for n in ("a.txt", "b.txt", "c.txt"))
            unix.write_bytes(b"one\ntwo\n")
            windows.write_bytes(b"one\r\ntwo\r\n")
            other.write_bytes(b"one\ntwo changed\n")
            self.assertEqual(file_hash(unix), file_hash(windows))
            self.assertEqual(file_hash(unix), hashlib.sha256(b"one\ntwo\n").hexdigest())   # Unix files: as before
            self.assertNotEqual(file_hash(unix), file_hash(other))


class ChangedInputsTests(unittest.TestCase):
    def test_a_stage_that_runs_again_says_why(self):
        inputs = {"test_case_sha256": "t", "element_names_sha256": "n",
                  "code_sha256": {"qe_common.py": orchestrator.file_hash(orchestrator.CODE_DIR / "qe_common.py")}}

        self.assertEqual(orchestrator.changed_inputs(dict(inputs), inputs), [])
        self.assertEqual(orchestrator.changed_inputs(None, inputs), ["no earlier result"])
        self.assertEqual(orchestrator.changed_inputs(dict(inputs, test_case_sha256="old"), inputs),
                         ["the test case changed"])
        self.assertEqual(orchestrator.changed_inputs({k: v for k, v in inputs.items() if k != "element_names_sha256"}, inputs),
                         ["the crawl route's element names changed"])
        self.assertEqual(orchestrator.changed_inputs(dict(inputs, code_sha256={"qe_common.py": "old"}), inputs),
                         ["code changed: qe_common.py"])

    def test_a_plan_made_before_the_narrow_hash_is_still_reused(self):
        inputs = {"test_case_sha256": "t", "code_sha256": orchestrator.plan_code_hashes()}
        self.assertIn("locator_agent.py#plan", inputs["code_sha256"])
        self.assertNotIn("locator_agent.py", inputs["code_sha256"])

        before = {"test_case_sha256": "t", "code_sha256": orchestrator.code_hashes()}
        self.assertEqual(orchestrator.changed_inputs(before, inputs), [], "the whole locator file is unchanged")

        before["code_sha256"]["locator_agent.py"] = "an older locator"
        self.assertEqual(orchestrator.changed_inputs(before, inputs), ["code changed: locator_agent.py"])

    def test_another_prompt_version_or_model_runs_a_stage_again_but_a_build_without_them_is_reused(self):
        import prompts
        base = {"test_case_sha256": "t"}
        now = {**base, **orchestrator.prompt_model_input(orchestrator.LOCATE_PROMPTS, "model-a")}
        self.assertEqual(orchestrator.changed_inputs(dict(now), now), [])
        self.assertEqual(orchestrator.changed_inputs(dict(base), now), [], "a build recorded before: reused")
        other_model = {**base, **orchestrator.prompt_model_input(orchestrator.LOCATE_PROMPTS, "model-b")}
        self.assertEqual(orchestrator.changed_inputs(other_model, now), ["the local model changed (model-b -> model-a)"])
        for prompt_id in orchestrator.LOCATE_PROMPTS:
            self.assertEqual(orchestrator.prompt_model_input([prompt_id], "m")["prompt_model"]["prompts"][prompt_id][:2],
                             f"{prompts.version(prompt_id)}:")
        older = {**base, "prompt_model": {"prompts": {"locator_decide": "0:abc"}, "model": "model-a"}}
        self.assertEqual(orchestrator.changed_inputs(older, now), ["the prompt locator_decide changed (version or text)"])
        # the plan's prompt is not the locator's: a locator prompt change leaves a plan alone
        plan = {**base, **orchestrator.prompt_model_input(orchestrator.PLAN_PROMPTS, "model-a")}
        self.assertEqual(orchestrator.changed_inputs(older, plan), [])


if __name__ == "__main__":
    unittest.main()


class DerivedCodeList(unittest.TestCase):
    """ARC-56: the code a stage's reuse key covers is read from the imports of the model stages' modules."""

    def write(self, folder, name, text):
        (Path(folder) / name).write_text(text, encoding="utf-8")

    def test_a_new_imported_module_changes_the_key(self):
        import stage_reuse
        with tempfile.TemporaryDirectory() as tmp:
            self.write(tmp, "stage.py", "import helper\n\ndef run():\n    return helper.go()\n")
            self.write(tmp, "helper.py", "def go():\n    return 1\n")
            self.write(tmp, "other.py", "VALUE = 1\n")
            before = stage_reuse.import_closure(["stage.py"], tmp)
            self.assertEqual(before, ["stage.py", "helper.py"], "a module nothing imports is not in the key")
            # The stage starts using another module, in a function (a lazy import counts) and a package-style form.
            self.write(tmp, "stage.py", "import helper\n\ndef run():\n    from other import VALUE\n    return VALUE\n")
            after = stage_reuse.import_closure(["stage.py"], tmp)
            self.assertEqual(after, ["stage.py", "helper.py", "other.py"])
            self.assertNotEqual({n: stage_reuse.file_hash(Path(tmp) / n) for n in before},
                                {n: stage_reuse.file_hash(Path(tmp) / n) for n in after})
            # Transitive, cycles safe, a stop module is listed but not followed, a standard module is not a file.
            self.write(tmp, "other.py", "import helper\nimport os\nimport stage\n")
            self.write(tmp, "helper.py", "import deep\n")
            self.write(tmp, "deep.py", "VALUE = 2\n")
            self.assertEqual(sorted(stage_reuse.import_closure(["stage.py"], tmp)),
                             ["deep.py", "helper.py", "other.py", "stage.py"])
            self.assertEqual(sorted(stage_reuse.import_closure(["stage.py"], tmp, stop=("helper.py",))),
                             ["helper.py", "other.py", "stage.py"])

    def test_the_lists_cover_the_stage_modules_and_what_they_import(self):
        import stage_reuse
        code = set(stage_reuse.MODEL_STAGE_CODE)
        self.assertTrue(set(stage_reuse.MODEL_STAGE_ROOTS) <= code)
        self.assertIn("action_catalog.json", code)
        self.assertIn("model_backend.py", code, "an import of an import (local_Agent -> ... -> model_backend)")
        self.assertTrue(set(stage_reuse.PLAN_CODE) <= code)
        self.assertNotIn("locator_run.py", stage_reuse.PLAN_CODE, "the plan keeps only its part of the locator")
        self.assertIn("locator_run.py", code)

    def test_a_table_the_locator_reads_is_keyed_without_the_runs_code(self):
        # The locator's diagnoses take their next step from the run outcome table (NEW-129): the table's module and
        # data are in the key, the run's and the crawl's code that module gathers a run's facts with is not.
        import stage_reuse
        code = set(stage_reuse.MODEL_STAGE_CODE)
        self.assertTrue({"run_outcome.py", "run_outcomes.json", "record_ids.py"} <= code)
        self.assertFalse({"crawler.py", "crawl_scans.py", "discovery_rounds.py", "run_repair.py"} & code, sorted(code))
