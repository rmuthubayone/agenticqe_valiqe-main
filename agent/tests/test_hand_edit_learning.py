"""
NEW-62: a person's hand edit of a generated file is learned from, for every framework, through the publish engine:
recorded once per distinct edit as a provisional correction (stage "publish", by "person") in the learning store,
a change of whitespace is not an edit, a secret value is hidden. Temp folders only; no model is called.

    python -m unittest agent.tests.test_hand_edit_learning -v
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import learning_store  # noqa: E402
import publish_engine  # noqa: E402
import secret_values  # noqa: E402

sys.path.insert(0, os.path.dirname(__file__))

APP = "Shop"         # the application the files are published for (Apps/<APP>/): the edits are learned in it
ROBOT = "*** Test Cases ***\nOpen the account\n    # Click the Save button\n    Click    ${SAVE}\n    # Type the name\n    Fill Text    ${NAME}    ${name}\n"
TS = ("test('open', async () => {\n  // Click the Save button\n  await page.save();\n"
      "  // Type the name\n  await page.fill(name);\n});\n")
CASES = {"robot": ("Tests/generated/open.robot", ROBOT, "    Click    ${SAVE}", "    Click    ${SAVE_BUTTON}"),
         "playwright-ts": ("tests/open.spec.ts", TS, "  await page.save();", "  await page.saveAll();")}


class Publishing(unittest.TestCase):
    """Publishes a generated file over what a person left, learning from the edit (no tests of its own)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.store = self.tmp / "learning"
        self._env = dict(os.environ)
        os.environ[learning_store.DIR_ENV] = str(self.store)
        os.environ.pop(learning_store.TEST_ENV, None)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self._env)))

    def publish(self, framework, relative, generated, person, warned=True):
        """Publishes generated over the file as the person left it (the manifest says what was written)."""
        root = self.tmp / framework
        path = root / relative
        if not path.exists():
            publish_engine.write_files(root, {path: generated}, {}, [])
        if person is not None:
            path.write_text(person, encoding="utf-8", newline="")
        warnings = []
        learn = publish_engine.hand_edit_learner([framework], "open_account", APP)
        publish_engine.write_files(root, {path: generated}, {}, warnings, learn=learn)
        self.assertTrue(any("kept as you edited them" in w or "edited by hand" in w for w in warnings) or person is None
                        or not warned)
        return path


class HandEditLearning(Publishing):

    def test_an_edit_is_recorded_once_and_the_file_is_untouched(self):
        for framework, (relative, text, old, new) in CASES.items():
            with self.subTest(framework):
                edited = text.replace(old, new)
                path = self.publish(framework, relative, text, edited)
                self.publish(framework, relative, text, None)      # the next build: the same edit
                self.assertEqual(path.read_text(encoding="utf-8"), edited)
                found = [r for r in learning_store.records().values() if r["situation"]["file"] == relative]
                self.assertEqual(len(found), 1)
                record = found[0]
                self.assertEqual((record["stage"], record["by"], record["status"]), ("publish", "person", "provisional"))
                self.assertEqual(record["situation"]["step"], "Click the Save button")
                self.assertEqual((record["answer"], record["corrected"]), (old.strip(), new.strip()))

    def test_whitespace_only_is_not_an_edit(self):
        for framework, (relative, text, old, new) in CASES.items():
            with self.subTest(framework):
                self.publish(framework, relative, text, text.replace(old, old.replace("    ", "  ", 1) + "  ") + "\n\n",
                             warned=False)
                self.assertEqual(learning_store.records(), {})

    def test_a_secret_value_is_masked(self):
        secret = "S3cretValue42"
        secret_values.remember("T", secret)
        self.addCleanup(secret_values.SECRETS.clear)
        for framework, (relative, text, old, new) in CASES.items():
            with self.subTest(framework):
                self.publish(framework, relative, text, text.replace(old, new + " " + secret))
        raw = (self.store / learning_store.FILE).read_text(encoding="utf-8")
        self.assertNotIn(secret, raw)
        self.assertEqual(len(learning_store.records()), 2)

    def test_no_test_no_record(self):
        relative, text, old, new = CASES["robot"]
        root = self.tmp / "r"
        path = root / relative
        publish_engine.write_files(root, {path: text}, {}, [])
        path.write_text(text.replace(old, new), encoding="utf-8")
        publish_engine.write_files(root, {path: text}, {}, [], learn=publish_engine.hand_edit_learner(["robot"]))
        self.assertEqual(learning_store.records(), {})


FILES_WITH_METHODS = {
    "robot": ("Pages/Resources/Home.resource", "Save the form", "Submit the form",
              "*** Keywords ***\nSave the form\n    # Click the Save button\n    Click    ${SAVE}\n\n"
              "Finish up\n    # Save everything\n    Save the form\n"),
    "playwright-ts": ("pages/methods/Home.ts", "saveForm", "submitForm",
                      "export class Home {\n  async saveForm() {\n    // Click the Save button\n    await this.page.click(x);\n  }\n\n"
                      "  async finishUp() {\n    // Save everything\n    await this.saveForm();\n  }\n}\n"),
    "playwright-js": ("pages/methods/Home.js", "saveForm", "submitForm",
                      "export class Home {\n  async saveForm() {\n    // Click the Save button\n    await this.page.click(x);\n  }\n\n"
                      "  async finishUp() {\n    // Save everything\n    await this.saveForm();\n  }\n}\n"),
    "playwright-py": ("pages/methods/home.py", "save_form", "submit_form",
                      "class Home:\n    def save_form(self):\n        # Click the Save button\n        self.page.click(x)\n\n"
                      "    def finish_up(self):\n        # Save everything\n        self.save_form()\n"),
}


class RenamesAreLearned(Publishing):
    """ARC-54 (1): a hand edit that renames a method, flow or keyword (the same body, its calls renamed with it) is
    kept as a rename correction by the one writer, for every framework from its map's declaration; the next build's
    naming stage is shown the person's name once the correction is verified."""

    def setUp(self):
        super().setUp()
        self._meaning = learning_store.MEANING
        learning_store.MEANING = "off"
        self.addCleanup(setattr, learning_store, "MEANING", self._meaning)

    def renamed(self, framework):
        relative, was, now, text = FILES_WITH_METHODS[framework]
        self.publish(framework, relative, text, text.replace(was, now))
        self.publish(framework, relative, text, None)           # the next build: the same edit
        return relative, was, now, list(learning_store.records().values())

    def test_a_rename_is_one_plan_correction_not_a_text_edit(self):
        for framework in FILES_WITH_METHODS:
            with self.subTest(framework):
                for stale in self.store.glob("*"):
                    stale.unlink()
                relative, was, now, found = self.renamed(framework)
                self.assertEqual(len(found), 1, found)
                record = found[0]
                self.assertEqual((record["stage"], record["by"], record["status"]), ("plan", "person", "provisional"))
                self.assertEqual(record["situation"]["action"], "rename")
                self.assertEqual(record["situation"]["step"], "Click the Save button")
                self.assertEqual((record["answer"], record["corrected"]),
                                 ({"name": learning_store.name_words(was)}, {"name": learning_store.name_words(now)}))

    def test_other_edits_beside_a_rename_are_still_edits(self):
        relative, was, now, text = FILES_WITH_METHODS["playwright-ts"]
        self.publish("playwright-ts", relative, text, text.replace(was, now).replace("this.%s();" % now, "this.%s(); await extra();" % now))
        stages = sorted(r["stage"] for r in learning_store.records().values())
        self.assertEqual(stages, ["plan", "publish"])

    def test_a_name_still_called_or_a_changed_body_or_a_rewrite_is_not_a_rename(self):
        relative, was, now, text = FILES_WITH_METHODS["playwright-ts"]
        declaration = publish_engine.framework_map("playwright-ts")["declaration"] \
            if hasattr(publish_engine, "framework_map") else None
        from publish_paths import framework_map
        declaration = framework_map("playwright-ts")["declaration"]
        no_call_renamed = text.replace("async saveForm", "async submitForm")
        self.assertEqual(learning_store.renames(text, no_call_renamed, declaration, "// "), [])
        body_changed = text.replace(was, now).replace("click(x)", "dblclick(x)")
        self.assertEqual(learning_store.renames(text, body_changed, declaration, "// "), [])
        rewrite = "export class Home {\n  async brandNew() {\n    await other();\n  }\n}\n"
        self.assertEqual(learning_store.renames(text, rewrite, declaration, "// "), [])
        self.assertEqual(len(learning_store.renames(text, text.replace(was, now), declaration, "// ")), 1)

    def test_two_bodies_alike_make_the_rename_ambiguous(self):
        from publish_paths import framework_map
        declaration = framework_map("playwright-ts")["declaration"]
        text = ("class A {\n  async one() {\n    await x();\n  }\n  async two() {\n    await x();\n  }\n"
                "  async three() {\n    await y();\n  }\n}\n")
        edited = text.replace("one", "uno").replace("two", "dos")
        self.assertEqual(learning_store.renames(text, edited, declaration, "// "), [])

    def test_a_verified_rename_is_shown_to_the_naming_stage(self):
        relative, was, now, found = self.renamed("playwright-ts")
        self.assertEqual(learning_store.prompt_block("plan", [{"description": "Click the Save button"}], app=APP), "")
        learning_store.verify([found[0]["id"]], {"build": "b", "run": "live"}, app=APP)     # a run of APP
        block = learning_store.prompt_block("plan", [{"description": "Click the Save button"}], app=APP)
        self.assertEqual(learning_store.prompt_block("plan", [{"description": "Click the Save button"}], app="Bank"), "",
                         "NEW-322: learned in the application the file is published for, shown to it only")
        self.assertIn("Submit Form", block)
        self.assertIn("Save Form", block)

    def test_a_rename_is_in_place_while_the_build_names_it_so(self):
        relative, was, now, found = self.renamed("robot")
        record = found[0]
        self.assertTrue(learning_store.in_place(record, {"keywords": [{"name": "Submit the form"}]}))
        self.assertFalse(learning_store.in_place(record, {"keywords": [{"name": "Save the form"}]}))

    def test_a_secret_in_a_renamed_step_is_hidden(self):
        secret_values.remember("T", "S3cretValue42")
        self.addCleanup(secret_values.SECRETS.clear)
        relative, was, now, text = FILES_WITH_METHODS["playwright-ts"]
        text = text.replace("Click the Save button", "Click S3cretValue42")
        self.publish("playwright-ts", relative, text, text.replace(was, now))
        self.assertNotIn("S3cretValue42", (self.store / learning_store.FILE).read_text(encoding="utf-8"))


LOCATORS = {"$page": {}, "saveButton": {"name": "Save button", "primary": "css=#save", "fallbacks": ["text=Save"]},
            "nameField": {"name": "Name field", "primary": "css=#name", "fallbacks": []}}


class ElementChoicesAreLearned(Publishing):
    """ARC-54 (2b): a hand edit that only changes the selector of an element in a page's elements file is kept as a
    person's choice of another element (learning_store.record_chosen_element, via "hand edit"), not as a text edit."""

    relative = "Pages/locators/Home.locators.json"

    def edited(self, change):
        generated = json.dumps(LOCATORS, indent=2) + "\n"
        edited = json.dumps(change, indent=2) + "\n"
        return generated, edited

    def test_a_changed_selector_is_a_chosen_element_and_not_a_text_edit(self):
        generated, edited = self.edited({**LOCATORS, "saveButton": {**LOCATORS["saveButton"], "primary": "css=#save-all"}})
        self.publish("robot", self.relative, generated, edited)
        self.publish("robot", self.relative, generated, None)       # the next build: the same choice
        found = list(learning_store.records().values())
        self.assertEqual(len(found), 1, found)
        record = found[0]
        self.assertEqual((record["stage"], record["by"], record["status"]), ("locate", "person", "provisional"))
        self.assertEqual((record["answer"], record["corrected"]),
                         ({"locator": "css=#save"}, {"locator": "css=#save-all"}))
        self.assertEqual(record["situation"]["step"], "Save button")
        self.assertIn("by hand", record["reason"])

    def test_every_framework_records_it_the_same_way(self):
        generated, edited = self.edited({**LOCATORS, "nameField": {**LOCATORS["nameField"], "primary": "css=#full-name"}})
        for framework in ("robot", "playwright-ts", "playwright-py"):
            with self.subTest(framework):
                for stale in self.store.glob("*"):
                    stale.unlink()
                self.publish(framework, self.relative, generated, edited)
                self.assertEqual([r["stage"] for r in learning_store.records().values()], ["locate"])

    def test_a_selector_edit_beside_another_change_keeps_the_other_as_an_edit(self):
        change = {**LOCATORS, "saveButton": {**LOCATORS["saveButton"], "primary": "css=#save-all", "fallbacks": []}}
        generated, edited = self.edited(change)
        self.publish("robot", self.relative, generated, edited)
        self.assertEqual(sorted(r["stage"] for r in learning_store.records().values()), ["locate", "publish"])

    def test_a_secret_in_a_selector_is_hidden(self):
        secret_values.remember("T", "S3cretValue42")
        self.addCleanup(secret_values.SECRETS.clear)
        generated, edited = self.edited({**LOCATORS, "saveButton": {**LOCATORS["saveButton"],
                                                                   "primary": "css=[data-k=S3cretValue42]"}})
        self.publish("robot", self.relative, generated, edited)
        self.assertNotIn("S3cretValue42", (self.store / learning_store.FILE).read_text(encoding="utf-8"))

    def test_it_is_verified_by_the_whole_run_passing_and_then_retrieved_for_locating(self):
        generated, edited = self.edited({**LOCATORS, "saveButton": {**LOCATORS["saveButton"], "primary": "css=#save-all"}})
        self.publish("robot", self.relative, generated, edited)
        record = list(learning_store.records().values())[0]
        self.assertTrue(learning_store.in_place(record, {}))
        proof = {"build": "b", "run": "live"}
        self.assertEqual(learning_store.verify_run({record["id"]: None}, {"a": "PASS", "b": "FAIL"}, proof, app=APP)[0],
                         [])
        self.assertEqual(learning_store.verify_run({record["id"]: None}, {"a": "PASS", "b": "PASS"}, proof, app="Bank")[0],
                         [], "a run of another application proves nothing of it")
        self.assertEqual(learning_store.verify_run({record["id"]: None}, {"a": "PASS", "b": "PASS"}, proof, app=APP)[0],
                         [record["id"]])
        self.assertIn("css=#save-all", learning_store.prompt_block("locate", [{"description": "Click the Save button"}],
                                                                   app=APP))
        self.assertEqual(record["app"], APP, "NEW-322: an element chosen by hand keeps the file's application")

    def test_a_file_that_is_not_json_or_not_a_locators_file_is_an_ordinary_edit(self):
        generated, edited = self.edited(LOCATORS)
        self.assertEqual(learning_store.locator_changes("not json", edited), [])
        self.assertEqual(learning_store.locator_changes("[]", "[]"), [])
        self.assertEqual(learning_store.locator_changes(generated, edited), [])


class TheBuildsOwnEntry(unittest.TestCase):
    """The publish step of a build runs framework_publisher.py with --test (stages_publish.stage_publish): a hand
    edit is learned from there, with no environment variable set, for a Robot and a Playwright TypeScript project."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self._env = dict(os.environ)
        os.environ[learning_store.DIR_ENV] = str(self.tmp / "learning")
        os.environ.pop(learning_store.TEST_ENV, None)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self._env)))
        import test_publish_engine as tpe
        self.generated = self.tmp / "generated"
        (self.generated / "a").mkdir(parents=True)
        (self.generated / "a" / "generated_test.parts.json").write_text(json.dumps(tpe.sign_in_model("a")),
                                                                        encoding="utf-8")

    def build(self, framework):
        import framework_publisher as fp
        with contextlib.redirect_stdout(io.StringIO()):
            fp.main(["--app", "shop", "--generated", str(self.generated), "--apps", str(self.tmp / "Apps"),
                     "--suite", "generated_test", "--targets", framework, "--test", "a"])

    def test_an_edit_is_learned_from_in_a_real_build_and_once(self):
        files = {"robot": ("Pages/Resources/ShopLoginPage.resource", "Web Fill    ShopLoginPage.user",
                           "Web Fill    ShopLoginPage.username"),
                 "playwright-ts": ("playwright-ts/pages/methods/ShopLoginPage.ts", "async clickSignIn()",
                                   "async clickSignInNow()")}
        for framework, (relative, old, new) in files.items():
            with self.subTest(framework):
                self.build(framework)
                path = self.tmp / "Apps" / "shop" / relative
                text = path.read_text(encoding="utf-8")
                self.assertIn(old, text)
                path.write_text(text.replace(old, new), encoding="utf-8")
                for _ in range(3):
                    self.build(framework)
                found = [r for r in learning_store.records().values() if r["situation"]["file"] == relative]
                self.assertEqual(len(found), 1)
                self.assertIn(new, path.read_text(encoding="utf-8"))


class NoiseIsNotLearned(unittest.TestCase):

    def test_reordered_lines_and_changed_comments_are_not_edits(self):
        nl = chr(10)
        self.assertEqual(learning_store.hand_edits(nl.join(["a()", "b()", "c()"]), nl.join(["c()", "a()", "b()"]), "// "), [])
        self.assertEqual(learning_store.hand_edits(nl.join(["// Click", "a()"]), nl.join(["// Press", "a()"]), "// "), [])
        self.assertEqual(len(learning_store.hand_edits(nl.join(["// Click", "a()"]), nl.join(["// Click", "z()"]), "// ")), 1)

    def test_a_rewrite_is_capped_per_file(self):
        nl = chr(10)
        generated = nl.join(f"line{i}(){nl}keep{i}()" for i in range(100))
        edited = nl.join(f"other{i}(){nl}keep{i}()" for i in range(100))
        self.assertEqual(len(learning_store.hand_edits(generated, edited, "// ")), learning_store.MAX_EDITS_PER_FILE)

    def test_every_framework_map_has_the_one_step_comment_field(self):
        import action_map
        for framework in ("robot", "robot-web", "playwright-ts", "playwright-js", "playwright-py", "pytest"):
            amap = action_map.load(framework)
            self.assertIn(amap.get("step_comment"), ("# ", "// "), framework)
            language = amap.get("language")
            if isinstance(language, dict):
                self.assertTrue(language["comment"].startswith(amap["step_comment"]), framework)


if __name__ == "__main__":
    unittest.main()
