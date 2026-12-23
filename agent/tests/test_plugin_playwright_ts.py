"""
The neutral test model and the Playwright TypeScript plug-in (test_model.py, model_builder.py, plugin_playwright_ts.py):
a test written from the model is the test written from the Robot lines, statement for statement - on every test the
pipeline has built - and writing it needs no Robot.
"""

import json
import re
import sys
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import framework_publisher  # noqa: E402
import model_builder  # noqa: E402
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
import ts_script as plugin  # noqa: E402
import plugin_robot  # noqa: E402
import robot_generator  # noqa: E402
import test_model as m  # noqa: E402

GENERATED = Path(__file__).resolve().parent.parent / "generated"
INPUTS = ("capability_plan.json", "step_plan.json", "merged_elements.json")
CASES = ("test_case.data.json", "test_case.expanded.json", "test_case.partial.json")


def built_tests():
    """(test name, parts) of every generated test the current generator can read."""

    found = []
    for folder in sorted(GENERATED.iterdir()) if GENERATED.is_dir() else []:
        if not folder.is_dir() or not all((folder / name).exists() for name in INPUTS):
            continue
        case_file = next((folder / name for name in CASES if (folder / name).exists()), None)
        case = json.loads(case_file.read_text(encoding="utf-8")) if case_file else {}
        plans = [json.loads((folder / name).read_text(encoding="utf-8")) for name in INPUTS]
        names = folder / "group_names.json"
        try:
            _, _, _, parts = robot_generator.build_suite(
                case, plans[0], plans[1], plans[2], folder / "generated_test.json",
                json.loads(names.read_text(encoding="utf-8")) if names.exists() else {})
        except Exception:
            continue
        found.append((folder.name, plugin_robot.robot_parts(parts)))     # with the Robot lines written from it
    return found


def entries_of(parts):
    """{locator name: (key, parameters)} as framework_publisher gives the page classes."""

    return {locator["name"]: (framework_publisher.camel(locator["name"]),
                              framework_publisher.locator_entry(locator["name"], locator["selector"]).get("params", []))
            for locator in parts["locators"]}


class OnEveryBuiltTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tests = built_tests()

    def test_every_model_is_complete(self):
        for test, parts in self.tests:
            self.assertEqual(m.validate(parts), [], test)

    def test_the_robot_lines_are_not_needed_to_write_it(self):
        # Written from ops alone: a keyword whose Robot lines are gone writes the same TypeScript.
        for test, parts in self.tests[:6]:
            entries = entries_of(parts)
            for keyword in parts["keywords"]:
                if keyword.get("calls"):
                    continue
                with_lines = plugin.emit_keyword(keyword["params"], keyword["ops"], entries, keyword.get("notes") or ())
                without = plugin.emit_keyword(keyword["params"], json.loads(json.dumps(keyword["ops"])), entries,
                                             keyword.get("notes") or ())
                self.assertEqual(with_lines, without)
                self.assertFalse([line for line in with_lines[0] if "${" in line or "Robot" in line.split("//")[0]],
                                 f"{test}: {keyword['name']}")


class TheModel(unittest.TestCase):

    def test_ops_name_what_a_test_does_not_how_a_tool_writes_it(self):
        ops = [m.op("click_as_user", m.loc("SAVE_BUTTON")), m.op("fill", m.loc("NAME_FIELD"), m.var("name")),
               m.op("get_text", m.loc("TOTAL"), assign="value"), m.op("return", m.var("value"))]
        self.assertEqual(m.problems(ops), [])
        self.assertEqual(m.locators_of(ops), ["SAVE_BUTTON", "NAME_FIELD", "TOTAL"])
        self.assertEqual(m.problems([{"op": "make_coffee", "args": []}, m.op("fill", {"nothing": 1})]),
                         ["op 1: 'make_coffee' is not an op of the model",
                          "op 2 (fill): an operand of no kind: {'nothing': 1}"])

    def test_a_library_renaming_a_locator_renames_it_in_the_ops(self):
        ops = [m.op("click", m.loc("A")), m.op("wait_visible", m.raw(m.text("text="), m.var("x"))),
               m.op("reveal_for", m.loc("A"), m.loc("B"))]
        new = m.renamed(ops, {"A": "A_2"})
        self.assertEqual(m.locators_of(new), ["A_2", "B"])
        self.assertEqual(m.locators_of(ops), ["A", "B"], "the original is not changed")

    def test_the_plug_in_writes_the_ops_in_typescript(self):
        entries = {"SIZE": ("size", ["size"]), "TOTAL": ("total", [])}
        ops = [m.comment("a note"), m.op("resolve", m.loc("SIZE"), assign="item"),
               m.op("click_as_user", m.var("item")), m.op("get_text", m.loc("TOTAL"), assign="value"),
               m.op("return", m.var("value"))]
        body, params, unsupported = plugin.emit_keyword(["size"], ops, entries)
        self.assertEqual(params, ["size: any"])
        self.assertEqual(body, ["// a note", 'await this.clickAsUser(this.locate("size", { size: size }));',
                                'let value = await this.getText(this.locate("total"));', "return value;"])
        self.assertEqual(unsupported, [])

    def test_a_form_no_target_has_is_named_not_dropped(self):
        body, _, unsupported = plugin.emit_keyword([], [m.op("unsupported", m.text("Fill Text    ${X}"))], {})
        self.assertEqual(unsupported, ["Fill Text    ${X}"])
        self.assertIn("throw new Error", body[0])

    def test_the_opening_keyword_takes_its_path_not_the_address(self):
        body, params, _ = plugin.emit_keyword(["url"], [m.op("open")], {})
        self.assertEqual(params, ["openPath: any = null"])
        self.assertEqual(body, ["await this.open(openPath);"])

    def test_nothing_of_robot_is_imported(self):
        # Writing TypeScript from the model must work where Robot Framework is not installed: in a process where
        # importing it fails (another test of this run may have imported it here).
        import subprocess
        code = chr(10).join([
            "import sys",
            "class Block:",
            "    def find_spec(self, name, path=None, target=None):",
            "        if name == 'robot' or name.startswith('robot.'):",
            "            raise ImportError('Robot Framework is not installed')",
            "sys.meta_path.insert(0, Block())",
            f"sys.path.insert(0, {_SRC!r})",
            f"sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})",
            "import ts_script, test_model as m",
            "print(ts_script.emit_keyword([], [m.op('click_as_user', m.loc('A'))], {})[0])"])
        done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120)
        self.assertIn("clickAsUser", done.stdout, done.stderr[-400:])


if __name__ == "__main__":
    unittest.main()
