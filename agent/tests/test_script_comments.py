"""
Generated scripts stay readable (owner rule RUL-11): exactly one comment line per step in Robot, Playwright
TypeScript and Python; the build's notes (warnings, "not automated", unverified pre-actions, near misses) are the
build report's - the test model's step "notes" and the run report's - never the script's; a step that cannot be
automated fails in one line, an added check that cannot be built says so on its one line; hand edits are kept.
No browser, Robot run or network.

    python -m unittest agent.tests.test_script_comments -v
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import orchestrator  # noqa: E402
import plugin_robot  # noqa: E402
import publish_engine as pe  # noqa: E402
import robot_generator  # noqa: E402
import test_model as m  # noqa: E402


def pruned(key, text, tag="button", role="button"):
    return {"key": key, "tag": tag, "role": role, "text": text, "accessible_name": text, "placeholder": "",
            "title": "", "nearby_text": "", "type": "", "href": "", "attributes": {},
            "selectors": [{"selector": f"#{key}", "kind": "id", "unique": True}]}


def noted_model(test="a"):
    """A model as an older build left it: notes as further step comments and as the keyword's notes."""

    return {"test_name": test,
            "locators": [{"name": "SAVE", "selector": "#save", "pages": ["Form"], "kind": "button"}],
            "keywords": [{"name": "Click Save", "page": "Form", "params": [],
                          "notes": ["text check: no element was located for this value"],
                          "ops": [m.op("click_as_user", m.loc("SAVE"))]}],
            "steps": [{"step": 1, "keyword": "Click Save", "page": "Form", "args": [],
                       "ops": [m.comment("Step 1: Click Save"), m.comment("warning: the supervisor chose save"),
                               m.comment("not automated: NO_MATCH")]}],
            "data": {"APP_URL": "https://site.example/"}}


def comment_lines(text, prefix):
    return [line.strip() for line in text.splitlines() if line.strip().startswith(prefix)]


class PublishedScripts(unittest.TestCase):

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.generated, self.apps = self.folder / "generated", self.folder / "Apps"
        (self.generated / "a").mkdir(parents=True)
        (self.generated / "a" / "generated_test.parts.json").write_text(json.dumps(noted_model()), encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_robot_and_typescript_tests_hold_one_comment_per_step_and_no_note(self):
        pe.publish("site", "Site", self.generated, self.apps, "generated_test", ["robot", "playwright-ts"])
        robot = (self.apps / "site" / "Tests" / "generated" / "a.robot").read_text(encoding="utf-8")
        body = robot.split("*** Test Cases ***")[1]
        self.assertEqual(comment_lines(body, "#"), ["# Step 1: Click Save"])
        spec = (self.apps / "site" / "playwright-ts" / "tests" / "a.spec.ts").read_text(encoding="utf-8")
        self.assertEqual(comment_lines(spec.split("test(")[1], "//"), ["// Step 1: Click Save"])
        for page in (self.apps / "site" / "Pages" / "Resources" / "SiteFormPage.resource",
                     self.apps / "site" / "playwright-ts" / "pages" / "methods" / "SiteFormPage.ts"):
            text = page.read_text(encoding="utf-8")
            self.assertNotIn("text check", text, f"a keyword's build note written into {page.name}")
            self.assertNotIn("warning:", text)

    def test_the_robot_suite_writes_one_comment_per_step_and_no_keyword_note(self):
        text = plugin_robot.suite_text(noted_model(), "a.json")
        self.assertEqual(comment_lines(text.split("*** Test Cases ***")[1].split("*** Keywords ***")[0], "#"),
                         ["# Step 1: Click Save"])
        self.assertNotIn("text check", text)


class Generator(unittest.TestCase):
    """robot_generator.build_suite: the model's steps carry their notes; the test lines do not."""

    def build(self, steps, elements=()):
        capabilities = [{"name": s["capability"], "arguments": []} for s in steps]
        plan = {"pages": [{"name": "Home", "components": [{"name": "Form", "capabilities": capabilities}]}],
                "test_mapping": [{"source_step": s["step"], "capability": s["capability"], "arguments": {}}
                                 for s in steps]}
        return robot_generator.build_suite({"name": "Home", "objective": "https://shop.example/"}, plan,
                                           {"steps": steps}, {"elements": list(elements)}, Path("home.json"))

    def test_an_unverified_pre_action_is_a_note_not_a_commented_out_call(self):
        save, menu = pruned("save", "Save"), pruned("menu", "Menu")
        steps = [{"step": 1, "label": "1", "action": "Click", "action_type": "CLICK", "description": "Click Save",
                  "capability": "Click Save", "status": robot_generator.LOCATED, "element": save,
                  "pre_actions": [{"key": "menu", "method": "model-guess"}]}]
        text, _, _, parts = self.build(steps, [save, menu])
        self.assertNotIn("#menu", text, "no locator, no line for a pre-action that is not run")
        self.assertNotIn("unverified", text)
        self.assertEqual(comment_lines(text.split("*** Test Cases ***")[1].split("*** Keywords ***")[0], "#"),
                         ["# Step 1: Click Save"])
        keyword = next(k for k in parts["keywords"] if k["name"] == "Click Save")
        notes = keyword["notes"] + parts["steps"][0]["notes"]
        self.assertTrue(any("unverified pre-action (model-guess)" in n and "menu" in n for n in notes), notes)

    def test_an_evidenced_pre_action_still_runs(self):
        save, menu = pruned("save", "Save"), pruned("menu", "Menu")
        steps = [{"step": 1, "label": "1", "action": "Click", "action_type": "CLICK", "description": "Click Save",
                  "capability": "Click Save", "status": robot_generator.LOCATED, "element": save,
                  "pre_actions": [{"key": "menu", "method": "aria-expanded"}]}]
        text, _, _, _ = self.build(steps, [save, menu])
        self.assertIn("Reveal For    ${MENU}", text)

    def test_an_added_check_not_built_says_so_on_its_one_line(self):
        steps = [{"step": 1, "label": "1", "action": "Click", "action_type": "CLICK", "description": "Click Save",
                  "capability": "Click Save", "status": robot_generator.LOCATED, "element": pruned("save", "Save")},
                 {"step": 2, "label": "1a", "action": "Verify", "action_type": "VERIFY",
                  "description": "Verify the order is saved", "capability": "Verify Saved", "status": "NO_MATCH",
                  "reason": "nothing on the page says it", "derived_from": {"step": 1, "placed": "order"}}]
        text, _, _, parts = self.build(steps)
        lines = comment_lines(text.split("*** Test Cases ***")[1].split("*** Keywords ***")[0], "#")
        self.assertEqual(lines, ["# Step 1: Click Save", "# Step 1a: Verify the order is saved - not automated: "
                                                         "NO_MATCH"])
        self.assertEqual(parts["steps"][1]["not_automated"], "NO_MATCH")
        self.assertTrue(any("nothing on the page says it" in n for n in parts["steps"][1]["notes"]))


class ReportNotes(unittest.TestCase):
    """The run report's steps carry the build's notes (where the portal shows a step's build)."""

    def test_each_step_gets_its_notes_and_its_keywords(self):
        with tempfile.TemporaryDirectory() as tmp:
            parts_file = Path(tmp) / "generated_test.parts.json"
            model = noted_model()
            model["steps"][0]["notes"] = ["unverified pre-action (model-guess): a click on menu may reveal it"]
            model["steps"][0]["not_automated"] = "NO_MATCH"
            parts_file.write_text(json.dumps(model), encoding="utf-8")
            report = {"steps": [{"step": 1, "label": "1"}, {"step": 2, "label": "2"}]}
            orchestrator.add_build_notes(report, parts_file)
        notes = report["steps"][0]["notes"]
        self.assertEqual(notes[0], "unverified pre-action (model-guess): a click on menu may reveal it")
        self.assertIn("warning: the supervisor chose save", notes, "an older model's further comments")
        self.assertIn("text check: no element was located for this value", notes, "its keyword's notes")
        self.assertEqual(report["steps"][0]["not_automated"], "NO_MATCH")
        self.assertNotIn("notes", report["steps"][1])

    def test_no_model_leaves_the_report_as_it_is(self):
        report = {"steps": [{"step": 1}]}
        orchestrator.add_build_notes(report, Path(tempfile.gettempdir()) / "no-such-model.parts.json")
        self.assertEqual(report, {"steps": [{"step": 1}]})


if __name__ == "__main__":
    unittest.main()
