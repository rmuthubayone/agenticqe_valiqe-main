"""
Tests of regenerating a file without discarding what a person changed (DEC-25): method_merge.py, the one piece the UI
publish and the API test generator share, through the publish engine's write_files - for each framework map's files.

    python -m unittest agent.tests.test_method_merge
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import method_merge  # noqa: E402
import publish_engine  # noqa: E402


def braces(imports, open_body, sign_body, extra=""):
    """A TypeScript / JavaScript page class (braces end a method)."""
    return (f"{imports}\n\nexport class LoginPage extends BasePage {{\n"
            f"  async openLogin(url) {{\n{open_body}  }}\n\n"
            f"  async signIn(user) {{\n{sign_body}  }}\n{extra}}}\n")


def indented(imports, open_body, sign_body, extra=""):
    """A Python page class (indentation ends a method)."""
    return (f"{imports}\n\n\nclass LoginPage(BasePage):\n"
            f"    def open_login(self, url):\n{open_body}\n"
            f"    def sign_in(self, user):\n{sign_body}{extra}")


def keywords(imports, open_body, sign_body, extra=""):
    """A Robot resource (keywords at the left edge, steps indented)."""
    return (f"*** Settings ***\n{imports}\n\n*** Keywords ***\n"
            f"Open Login\n{open_body}\n"
            f"Sign In\n{sign_body}{extra}")


def steps(indent, comment, lines):
    return "".join(f"{indent}{comment} Step {n}\n{indent}{line}\n" for n, line in lines)


# framework map -> (a file this map reads, the text maker, the comment, the indent of a step, the import line,
# two methods' names, a method of the person's own, the person's line to add inside a method)
FRAMEWORKS = {
    "playwright-ts": ("pages/methods/LoginPage.ts", braces, "//", "    ", 'import { BasePage } from "./base";',
                      ("openLogin", "signIn"), "\n  async mine() {\n    await this.page.pause();\n  }\n"),
    "playwright-js": ("pages/methods/LoginPage.js", braces, "//", "    ", 'const { BasePage } = require("./base");',
                      ("openLogin", "signIn"), "\n  async mine() {\n    await this.page.pause();\n  }\n"),
    "playwright-py": ("pages/login_page.py", indented, "#", "        ", "from pages.base import BasePage",
                      ("open_login", "sign_in"), "\n    def mine(self):\n        self.page.pause()\n"),
    "pytest": ("tests/login_api.py", indented, "#", "        ", "import pytest",
               ("open_login", "sign_in"), "\n    def mine(self):\n        self.page.pause()\n"),
    "robot": ("Pages/Resources/Login.resource", keywords, "#", "    ", "Resource    ../Shop.resource",
              ("Open Login", "Sign In"), "\nMine\n    Sleep    1s\n"),
    "robot-web": ("Pages/Resources/Web.resource", keywords, "#", "    ", "Library    Browser",
                  ("Open Login", "Sign In"), "\nMine\n    Sleep    1s\n"),
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(lambda: self.tmp.cleanup())
        self.root = Path(self.tmp.name) / "work" / "x" / "app"
        self.root.mkdir(parents=True)

    def text(self, key, imports=None, open_line="open", sign_line="fill", extra=""):
        relative, make, comment, indent, header, names, mine = FRAMEWORKS[key]
        call = "await this.act" if make is braces else ("self.act" if make is indented else "Act")
        end = ";" if make is braces else ""
        return make(imports or header,
                    steps(indent, comment, [(1, f"{call}('{open_line}'){end}")]),
                    steps(indent, comment, [(2, f"{call}('{sign_line}'){end}")]), extra)

    def publish(self, key, text, discard=False, removed=None):
        relative = FRAMEWORKS[key][0]
        warnings = []
        publish_engine.write_files(self.root, {self.root / relative: text}, {}, warnings, discard_edits=discard,
                                   removed_dir=removed or self.root.parent / "removed")
        return warnings

    def path(self, key):
        return self.root / FRAMEWORKS[key][0]

    def each(self):
        for key in FRAMEWORKS:
            with self.subTest(framework=key):
                self.tmp.cleanup()
                self.tmp = tempfile.TemporaryDirectory()
                self.root = Path(self.tmp.name) / "work" / "x" / "app"
                self.root.mkdir(parents=True)
                yield key


class PerMethod(Base):
    def test_every_framework_map_says_where_a_method_starts_and_ends(self):
        for key, (relative, *_rest) in FRAMEWORKS.items():
            with self.subTest(framework=key):
                spec = method_merge.spec_for(relative)
                self.assertIsNotNone(spec, "the map has a method block for the file")
                parsed = method_merge.parse(self.text(key), spec)
                self.assertEqual(parsed["order"], list(FRAMEWORKS[key][5]))

    def test_a_method_the_person_edited_is_kept_the_others_are_updated(self):
        for key in self.each():
            self.publish(key, self.text(key))
            path = self.path(key)
            # a line the language reads (the publish checks each script it writes parses, NEW-274)
            mine = path.read_text(encoding="utf-8").replace("Step 2\n", f"Step 2\n{FRAMEWORKS[key][3]}PERSON-LINE\n", 1)
            path.write_text(mine, encoding="utf-8")
            warnings = self.publish(key, self.text(key, open_line="open-new", sign_line="fill-new"))
            written = path.read_text(encoding="utf-8")
            self.assertIn("PERSON-LINE", written)                   # kept exactly as written
            self.assertIn("fill'", written)                         # the edited method is not regenerated
            self.assertNotIn("fill-new", written)
            self.assertIn("open-new", written)                      # the other method is updated
            names = FRAMEWORKS[key][5]
            self.assertTrue(any(f"kept as you edited them: {names[1]}" in w for w in warnings), warnings)
            self.assertTrue(any(f"updated: {names[0]}" in w for w in warnings), warnings)

    def test_a_method_the_person_added_is_kept(self):
        for key in self.each():
            self.publish(key, self.text(key))
            path = self.path(key)
            mine = FRAMEWORKS[key][6]
            body = path.read_text(encoding="utf-8")
            body = body.rstrip("\n")
            if body.endswith("}"):                                  # braces: before the class's closing brace
                body = body[:-1].rstrip("\n") + "\n" + mine + "}"
            else:
                body += "\n" + mine
            path.write_text(body + "\n", encoding="utf-8")
            warnings = self.publish(key, self.text(key, open_line="open-new"))
            written = path.read_text(encoding="utf-8")
            self.assertIn("mine", written.lower())
            self.assertIn("open-new", written)
            self.assertTrue(any("kept, added by you" in w for w in warnings), warnings)
            # and again with no change: still there, nothing said twice over
            self.publish(key, self.text(key, open_line="open-new"))
            self.assertIn("mine", path.read_text(encoding="utf-8").lower())

    def test_a_kept_method_the_new_generation_no_longer_has_is_kept_and_flagged(self):
        for key in self.each():
            self.publish(key, self.text(key))
            path = self.path(key)
            names = FRAMEWORKS[key][5]
            path.write_text(path.read_text(encoding="utf-8").replace("Step 2\n", "Step 2\nPERSON-LINE\n", 1),
                            encoding="utf-8")
            # the new generation has only the first method
            spec = method_merge.spec_for(FRAMEWORKS[key][0])
            parsed = method_merge.parse(self.text(key), spec)
            new = "\n".join(parsed["gaps"][""] + parsed["methods"][names[0]] + parsed["gaps"][method_merge.TAIL])
            warnings = self.publish(key, new)
            written = path.read_text(encoding="utf-8")
            self.assertIn("PERSON-LINE", written)
            self.assertTrue(any(f"{names[1]} is no longer generated; your edited version is kept" in w
                                for w in warnings), warnings)

    def test_a_method_the_person_renamed_is_kept_and_the_generated_one_is_written_under_the_old_name(self):
        """Generated flows and tests still call the old name, so both exist (a rename is not a deletion)."""
        for key in self.each():
            self.publish(key, self.text(key))
            path = self.path(key)
            names = FRAMEWORKS[key][5]
            path.write_text(path.read_text(encoding="utf-8").replace(names[1], names[1] + "Mine"), encoding="utf-8")
            warnings = self.publish(key, self.text(key, open_line="open-new"))
            written = path.read_text(encoding="utf-8")
            self.assertEqual((written.count(names[1] + "Mine"), written.count(names[1])), (1, 2), written)
            self.assertIn("open-new", written)
            self.assertTrue(any(f"{names[1]}Mine is your rename of {names[1]}: both are kept, because generated steps "
                                f"still call {names[1]}" in w for w in warnings), warnings)
            self.assertFalse(any("new: " in w and names[1] in w for w in warnings), warnings)
            self.publish(key, self.text(key, open_line="open-new"))           # the next build: the same
            self.assertEqual(path.read_text(encoding="utf-8").count(names[1]), 2)

    def test_a_method_the_person_deleted_is_written_again_and_said(self):
        for key in self.each():
            self.publish(key, self.text(key))
            path = self.path(key)
            spec = method_merge.spec_for(FRAMEWORKS[key][0])
            names = FRAMEWORKS[key][5]
            parsed = method_merge.parse(path.read_text(encoding="utf-8"), spec)
            path.write_text("\n".join(parsed["gaps"][""] + parsed["methods"][names[0]] + parsed["gaps"][method_merge.TAIL]),
                            encoding="utf-8")
            warnings = self.publish(key, self.text(key))
            self.assertIn(names[1], path.read_text(encoding="utf-8"))
            self.assertTrue(any(f"{names[1]} was removed by you and is written again" in w for w in warnings), warnings)

    def test_a_method_no_longer_generated_that_nobody_edited_goes(self):
        for key in self.each():
            self.publish(key, self.text(key))
            spec = method_merge.spec_for(FRAMEWORKS[key][0])
            parsed = method_merge.parse(self.text(key), spec)
            names = FRAMEWORKS[key][5]
            new = "\n".join(parsed["gaps"][""] + parsed["methods"][names[0]] + parsed["gaps"][method_merge.TAIL])
            self.publish(key, new)
            self.assertNotIn(names[1], self.path(key).read_text(encoding="utf-8"))

    def test_an_edit_outside_the_methods_is_kept_and_a_clash_is_flagged(self):
        for key in self.each():
            header = FRAMEWORKS[key][4]
            self.publish(key, self.text(key))
            path = self.path(key)
            path.write_text(path.read_text(encoding="utf-8").replace(header, header + "\nPERSON-IMPORT", 1),
                            encoding="utf-8")
            # the new generation changes a method, not the header: the import stays
            warnings = self.publish(key, self.text(key, open_line="open-new"))
            written = path.read_text(encoding="utf-8")
            self.assertIn("PERSON-IMPORT", written)
            self.assertIn("open-new", written)
            self.assertTrue(any("your changes outside the methods" in w for w in warnings), warnings)
            self.assertFalse(any("changed them too" in w for w in warnings), warnings)
            # the new generation changes the same lines (the header): the person's lines are kept and it is flagged
            warnings = self.publish(key, self.text(key, imports=header + "\nGENERATED-IMPORT", open_line="open-new"))
            written = path.read_text(encoding="utf-8")
            self.assertIn("PERSON-IMPORT", written)
            self.assertNotIn("GENERATED-IMPORT", written)
            self.assertTrue(any("changed them too; yours are kept" in w for w in warnings), warnings)

    def test_discard_edits_writes_everything_again_and_keeps_the_persons_file_aside(self):
        for key in self.each():
            self.publish(key, self.text(key))
            path = self.path(key)
            mine = path.read_text(encoding="utf-8").replace("Step 2\n", "Step 2\nPERSON-LINE\n", 1)
            path.write_text(mine, encoding="utf-8")
            removed = self.root.parent / "aside"
            self.publish(key, self.text(key, sign_line="fill-new"), discard=True, removed=removed)
            self.assertEqual(path.read_text(encoding="utf-8"), self.text(key, sign_line="fill-new"))
            self.assertEqual((removed / FRAMEWORKS[key][0]).read_text(encoding="utf-8"), mine)

    def test_a_file_this_publisher_never_wrote_is_left_alone(self):
        for key in self.each():
            path = self.path(key)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("their own file\n", encoding="utf-8")
            warnings = self.publish(key, self.text(key))
            self.assertEqual(path.read_text(encoding="utf-8"), "their own file\n")
            self.assertTrue(any("was not written by this publisher" in w for w in warnings), warnings)

    def test_a_change_of_spacing_only_is_not_an_edit(self):
        for key in self.each():
            self.publish(key, self.text(key))
            path = self.path(key)
            # trailing spaces and blank lines only
            spaced = path.read_text(encoding="utf-8").replace("\n", "   \n").replace("\n\n", "\n\n\n")
            path.write_text(spaced, encoding="utf-8")
            self.assertEqual(publish_engine.edited_methods(self.root, FRAMEWORKS[key][0], outside=True), set())
            warnings = self.publish(key, self.text(key, sign_line="fill-new"))
            self.assertIn("fill-new", path.read_text(encoding="utf-8"))
            self.assertFalse(any("kept as you edited" in w for w in warnings), warnings)

    def test_a_change_of_spacing_inside_a_line_is_an_edit(self):
        """A selector or a string with another spacing is the person's: never written over."""
        for key in self.each():
            self.publish(key, self.text(key, sign_line="a  b"))
            path = self.path(key)
            path.write_text(path.read_text(encoding="utf-8").replace("a  b", "a b"), encoding="utf-8")
            self.assertEqual(len(publish_engine.edited_methods(self.root, FRAMEWORKS[key][0])), 1)
            self.publish(key, self.text(key, sign_line="fill-new"))
            self.assertIn("a b", path.read_text(encoding="utf-8"))
            self.assertNotIn("fill-new", path.read_text(encoding="utf-8"))

    def test_a_file_edited_only_outside_its_methods_still_counts_as_edited_for_the_build(self):
        """build_library's kept tests and the heals' whole-test question (edited_tests) see an import edit."""
        for key in self.each():
            header = FRAMEWORKS[key][4]
            self.publish(key, self.text(key))
            path = self.path(key)
            path.write_text(path.read_text(encoding="utf-8").replace(header, header + "\nPERSON-IMPORT", 1),
                            encoding="utf-8")
            self.assertEqual(publish_engine.edited_methods(self.root, FRAMEWORKS[key][0]), set())      # no method
            self.assertEqual(publish_engine.edited_methods(self.root, FRAMEWORKS[key][0], outside=True), {None})

    def test_a_file_written_before_the_methods_were_recorded_keeps_the_whole_file_rule(self):
        key = "playwright-ts"
        self.publish(key, self.text(key))
        manifest = self.root / publish_engine.MANIFEST
        recorded = json.loads(manifest.read_text(encoding="utf-8"))
        recorded.pop(method_merge.KEY)                          # an older record: digests only
        manifest.write_text(json.dumps(recorded), encoding="utf-8")
        path = self.path(key)
        path.write_text(path.read_text(encoding="utf-8") + "// mine\n", encoding="utf-8")
        warnings = self.publish(key, self.text(key, open_line="open-new"))
        self.assertNotIn("open-new", path.read_text(encoding="utf-8"))
        self.assertTrue(any("edited by hand: kept as it is" in w for w in warnings), warnings)

    def test_a_tool_edit_recorded_by_the_publish_is_not_taken_for_a_person_edit(self):
        key = "playwright-ts"
        self.publish(key, self.text(key))
        path = self.path(key)
        publish_engine.record_edit(self.root, path, lambda: path.write_text(
            path.read_text(encoding="utf-8").replace("'fill'", "'tool'"), encoding="utf-8"))
        self.assertEqual(publish_engine.edited_methods(self.root, FRAMEWORKS[key][0]), set())
        self.publish(key, self.text(key, sign_line="fill-new"))
        self.assertIn("fill-new", path.read_text(encoding="utf-8"))

    def test_the_record_sits_in_the_one_manifest_and_listings_ignore_it(self):
        key = "playwright-py"
        self.publish(key, self.text(key))
        recorded = json.loads((self.root / publish_engine.MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(set(recorded[method_merge.KEY][FRAMEWORKS[key][0]]["methods"]), set(FRAMEWORKS[key][5]))
        self.assertEqual(publish_engine.listed_files(self.root), [FRAMEWORKS[key][0]])

    def test_which_step_a_kept_method_implements(self):
        """The per-step question (NEW-73): only a step in a method a person edited."""
        key = "playwright-ts"
        self.publish(key, self.text(key))
        path = self.path(key)
        path.write_text(path.read_text(encoding="utf-8").replace("Step 2\n", "Step 2\nPERSON-LINE\n", 1),
                        encoding="utf-8")
        model = {"steps": [{"step": n, "keyword": kw, "ops": [{"op": "comment", "args": [{"text": f"Step {n}"}]}]}
                           for n, kw in ((1, "Open Login"), (2, "Sign In"))]}
        asked = lambda n: publish_engine.edited_by_hand("app", "t", self.root.parent, ["playwright-ts"],
                                                        step=str(n), model=model)
        self.assertEqual((asked(1), asked(2)), (False, True))       # the step that calls the edited method only

    def test_two_tests_sharing_an_edited_page_method_are_held_on_the_steps_that_call_it(self):
        key = "playwright-ts"
        self.publish(key, self.text(key))
        path = self.path(key)
        path.write_text(path.read_text(encoding="utf-8").replace("Step 2\n", "Step 2\nPERSON-LINE\n", 1),
                        encoding="utf-8")
        calls_sign_in = {"steps": [{"step": 3, "keyword": "Sign In"}]}
        calls_open = {"steps": [{"step": 3, "keyword": "Open Login"}]}
        check = lambda model, label: publish_engine.edited_step_checker(
            "app", "t", self.root.parent, ["playwright-ts"], model)(label)
        self.assertTrue(check(calls_sign_in, "3"))       # a test that calls the edited page method: held
        self.assertFalse(check(calls_open, "3"))         # another test's step 3 calls another method: applied
        self.assertTrue(check({"steps": [{"step": 9, "keyword": "Sign In"}]}, "9"))   # a second test sharing it: held too


class ReadingTheLanguage(unittest.TestCase):
    """A brace or an indent inside a string, a comment, a regex or brackets is not structure; and a merge whose result
    would not read back is not written."""

    TS = ("import x from 'x';\n\nexport class P {\n  async a() {\n    const r = /[{]/;\n    // one\n"
          "    /* a { in a comment */\n    const t = `line {\n   more {`;\n    await go();\n  }\n\n"
          "  async b() {\n    await b1();\n  }\n}\n")
    PY = ('import x\n\n\nclass P:\n    def a(\n        self,\n        extra,\n    ):\n        """Doc\n'
          'at column zero\n"""\n        def inner():\n            return 1\n        return inner()\n\n'
          '    def b(self):\n        return 2\n')

    def spec(self, relative):
        return method_merge.spec_for(relative)

    def test_typescript_regex_block_comment_and_multiline_template_do_not_move_the_boundaries(self):
        parsed = method_merge.parse(self.TS, self.spec("p.ts"))
        self.assertEqual(parsed["order"], ["a", "b"])
        self.assertEqual(len(parsed["methods"]["a"]), 8)                       # a holds its tail line, whole
        self.assertEqual(method_merge.balance(self.TS, self.spec("p.ts")), 0)

    def test_python_multiline_signature_docstring_at_column_zero_and_nested_def(self):
        parsed = method_merge.parse(self.PY, self.spec("p.py"))
        self.assertEqual(parsed["order"], ["a", "b"])                          # inner is not a method
        self.assertEqual(parsed["methods"]["a"][-1], "        return inner()")
        self.assertEqual(parsed["methods"]["a"][0], "    def a(")

    def test_the_tail_line_of_a_method_the_new_generation_dropped_is_never_orphaned(self):
        for text, relative in ((self.TS, "p.ts"), (self.PY, "p.py")):
            with self.subTest(relative):
                spec = self.spec(relative)
                record = method_merge.record(text, spec)
                mine = text.replace("await go();", "await go();\n    await tail();") if relative == "p.ts" \
                    else text.replace("return inner()", "return inner() + 1")
                parsed = method_merge.parse(text, spec)
                new = "\n".join(parsed["gaps"][""] + parsed["methods"]["b"] + parsed["gaps"][method_merge.TAIL])
                merged = method_merge.merge(new, mine, spec, record)
                self.assertNotIn("problem", merged)
                again = method_merge.parse(merged["text"], spec)
                self.assertEqual(again["order"], ["a", "b"])
                self.assertIn("tail()" if relative == "p.ts" else "inner() + 1", "\n".join(again["methods"]["a"]))
                self.assertEqual(merged["removed"], ["a"])

    def published(self, text):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        path = root / "app" / "p.ts"
        publish_engine.write_files(root / "app", {path: text}, {}, [])
        return root / "app", path

    def test_a_result_that_would_not_read_back_is_not_written_and_the_report_says_why(self):
        app, path = self.published(self.TS)
        mine = self.TS.replace("import x from 'x';", "import x from 'x';\nconst y = {")      # leaves a brace open
        path.write_text(mine, encoding="utf-8")
        warnings = []
        publish_engine.write_files(app, {path: self.TS.replace("b1()", "b2()")}, {}, warnings)
        self.assertEqual(path.read_text(encoding="utf-8"), mine)                 # kept as it was, whole
        self.assertTrue(any("merging method by method was not safe" in w for w in warnings), warnings)

    def test_a_kept_header_and_a_new_method_flag_a_possible_missing_import(self):
        app, path = self.published(self.TS)
        path.write_text(self.TS.replace("import x from 'x';", "import y from 'y';"), encoding="utf-8")
        newer = self.TS.replace("  async b()", "  async c() {\n    await c1();\n  }\n\n  async b()")
        warnings = []
        publish_engine.write_files(app, {path: newer}, {}, warnings)
        self.assertTrue(any("a new method may need an import your header does not have" in w for w in warnings), warnings)


EDIT_WORDS = ("edited by hand", "kept as you edited", "outside the methods", "removed by you", "could not be merged")


class WhatWasLastWritten(Base):
    """NEW-274: the record is what the engine last wrote; a merge never writes a file that is not whole."""

    def recorded(self, key):
        return json.loads((self.root / publish_engine.MANIFEST).read_text(encoding="utf-8"))[FRAMEWORKS[key][0]]

    def on_disk(self, key):
        return publish_engine.digest(self.path(key).read_text(encoding="utf-8"))

    def test_a_rebuild_of_an_untouched_file_is_never_taken_for_an_edit_and_the_file_stays_whole(self):
        for key in self.each():
            self.publish(key, self.text(key))
            for sign in ("fill", "fill-new", "fill-new"):          # changed, then unchanged (the skip path)
                warnings = self.publish(key, self.text(key, sign_line=sign))
                self.assertFalse([w for w in warnings if any(e in w for e in EDIT_WORDS)], warnings)
                self.assertEqual(self.path(key).read_text(encoding="utf-8"), self.text(key, sign_line=sign))
                self.assertEqual(self.recorded(key), self.on_disk(key))

    def test_a_merged_file_is_recorded_as_written_and_a_later_rebuild_still_keeps_the_persons_method(self):
        for key in self.each():
            self.publish(key, self.text(key))
            path = self.path(key)
            person = f"Step 2\n{FRAMEWORKS[key][3]}PERSON-LINE\n"
            path.write_text(path.read_text(encoding="utf-8").replace("Step 2\n", person, 1), encoding="utf-8")
            self.publish(key, self.text(key, open_line="open-new"))
            self.assertEqual(self.recorded(key), self.on_disk(key))          # what the file holds, not the generation
            name = FRAMEWORKS[key][5][1]
            self.assertEqual(publish_engine.edited_methods(self.root, FRAMEWORKS[key][0]), {name})
            # untouched since that merge: the person's method is still theirs, the rest still the generation's
            warnings = self.publish(key, self.text(key, open_line="open-newer"))
            written = path.read_text(encoding="utf-8")
            self.assertIn("PERSON-LINE", written)
            self.assertIn("open-newer", written)
            self.assertIn(FRAMEWORKS[key][4], written)
            self.assertTrue(any(f"kept as you edited them: {name}" in w for w in warnings), warnings)
            self.assertFalse(any("kept as it is" in w for w in warnings), warnings)
            # a tool's edit of such a file does not make it the engine's own (the person's method stays known)
            publish_engine.record_edit(self.root, path, lambda: None)
            self.assertEqual(publish_engine.edited_methods(self.root, FRAMEWORKS[key][0]), {name})

    def test_a_merged_file_no_longer_published_is_kept_not_deleted(self):
        key = "playwright-ts"
        self.publish(key, self.text(key))
        path = self.path(key)
        path.write_text(path.read_text(encoding="utf-8").replace("Step 2\n", "Step 2\nPERSON-LINE\n", 1),
                        encoding="utf-8")
        self.publish(key, self.text(key, open_line="open-new"))
        warnings = []
        publish_engine.write_files(self.root, {}, {}, warnings, removed_dir=self.root.parent / "removed")
        self.assertIn("PERSON-LINE", path.read_text(encoding="utf-8"))
        self.assertTrue(any("no longer published but was edited by hand: kept" in w for w in warnings), warnings)

    def test_an_older_record_of_a_merged_file_the_generations_digest_is_read_as_before(self):
        key = "playwright-ts"
        self.publish(key, self.text(key))
        path = self.path(key)
        path.write_text(path.read_text(encoding="utf-8").replace("Step 2\n", "Step 2\nPERSON-LINE\n", 1),
                        encoding="utf-8")
        self.publish(key, self.text(key, open_line="open-new"))
        manifest = self.root / publish_engine.MANIFEST
        body = json.loads(manifest.read_text(encoding="utf-8"))
        body[FRAMEWORKS[key][0]] = publish_engine.digest(self.text(key, open_line="open-new"))   # as recorded before
        manifest.write_text(json.dumps(body), encoding="utf-8")
        self.publish(key, self.text(key, open_line="open-newer"))
        self.assertIn("PERSON-LINE", path.read_text(encoding="utf-8"))
        self.assertIn("open-newer", path.read_text(encoding="utf-8"))
        self.assertEqual(self.recorded(key), self.on_disk(key))

    def test_an_emptied_file_is_written_whole_again_never_merged_into_a_file_without_its_header(self):
        for key in self.each():
            self.publish(key, self.text(key))
            self.path(key).write_text("", encoding="utf-8")
            warnings = self.publish(key, self.text(key, sign_line="fill-new"))
            self.assertEqual(self.path(key).read_text(encoding="utf-8"), self.text(key, sign_line="fill-new"))
            self.assertTrue(any("was empty: written whole from this build" in w for w in warnings), warnings)
            self.assertFalse(any("outside the methods" in w or "removed by you" in w for w in warnings), warnings)
            self.assertEqual(self.recorded(key), self.on_disk(key))

    def test_a_merge_that_would_leave_no_import_line_writes_the_whole_file_and_keeps_the_persons_aside(self):
        for key in self.each():
            header = FRAMEWORKS[key][4]
            self.publish(key, self.text(key))
            path = self.path(key)
            mine = path.read_text(encoding="utf-8").replace(header, "", 1).replace(
                "Step 2\n", f"Step 2\n{FRAMEWORKS[key][3]}PERSON\n", 1)
            path.write_text(mine, encoding="utf-8")
            removed = self.root.parent / "aside"
            warnings = self.publish(key, self.text(key, open_line="open-new"), removed=removed)
            self.assertEqual(path.read_text(encoding="utf-8"), self.text(key, open_line="open-new"))
            self.assertEqual((removed / FRAMEWORKS[key][0]).read_text(encoding="utf-8"), mine)
            self.assertTrue(any("could not be merged (the merged file: it holds no import line)" in w
                                for w in warnings), warnings)

    def test_a_real_edit_outside_the_methods_is_kept_with_the_header_and_imports(self):
        for key in self.each():
            header = FRAMEWORKS[key][4]
            self.publish(key, self.text(key))
            path = self.path(key)
            path.write_text(path.read_text(encoding="utf-8").replace(header, header + "\n# PERSON-NOTE", 1),
                            encoding="utf-8")
            self.publish(key, self.text(key, open_line="open-new"))
            written = path.read_text(encoding="utf-8")
            self.assertIn("# PERSON-NOTE", written)
            self.assertIn(header, written)
            self.assertIn("open-new", written)
            self.assertIsNone(__import__("script_check").problem(FRAMEWORKS[key][0], written, self.text(key)))


if __name__ == "__main__":
    unittest.main()
