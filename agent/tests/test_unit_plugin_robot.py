"""
Unit tests of the Robot plug-in (plugin_robot.py): cell escaping, operands as cells, template
placeholders, locator-file elements, keyword lines (arguments, comments, calls under a switch,
disabled and unmapped actions, assignments) and the model's Robot parts. A small action map of
the test's own is used where the shipped map's wording does not matter.

    python -m unittest agent.tests.test_unit_plugin_robot -v
"""

import os
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import action_map  # noqa: E402
import plugin_robot as pr  # noqa: E402
import test_model as m  # noqa: E402

AMAP = {
    "actions": {
        "click_as_user": {"*": "Click    {0}", "checkbox": "Check    {0}"},
        "fill": {"*": "Fill    {0}    {1}"},
        "select_option": {"*": "Select By    {0}    {by}    {1}"},
        "get_text": {"*": "Get Text    {0}"},
        "set": {"*": "{assign}=    Set Variable    {0}"},
        "wait_for_load": {"*": "Wait For Load    {0}"},
        "press": {"*": "Press    {0}    {1}{by:value}"},
        "reveal_for": {"*": ["Line One    {0}", "Line Two    {1}"]},
        "resolve": {"*": "Resolve    {0}"},
        "open": {"*": "Open    {0}"},
    },
    "params": {"open": ["${app}=${NONE}"]},
}
FILES_MAP = dict(AMAP, elements="locator-file")


class Cells(unittest.TestCase):
    def test_escape(self):
        self.assertEqual(pr.escape("${x}"), "\\${x}")
        self.assertEqual(pr.escape("#top"), "\\#top")
        self.assertEqual(pr.escape("a   b"), "a \\ \\ b")
        self.assertEqual(pr.escape("a\\b"), "a\\\\b")

    def test_bug102_every_text_reads_back_as_itself_in_robot(self):
        # A newline, a tab, an empty text and edge spaces: each written as one cell Robot reads as the text.
        import robot_runtime
        texts = ["line one\nline two", "a\tb", "", " lead", "trail ", "  both  ", "#hash", "x\r\ny", "\\n kept",
                 "${NAME}", "a  b", " ", "\t"]
        self.assertTrue(all(pr.escape(t) == robot_runtime.robot_escape(t) for t in texts), "one shared escaping")
        for text in texts:
            self.assertNotIn("\n", pr.escape(text))
            self.assertNotIn("\t", pr.escape(text))
        try:
            import robot
        except ImportError:
            self.skipTest("Robot Framework is not installed")
        import io
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "expected.py").write_text(
                "".join(f"EXPECTED_{n} = {t!r}\n" for n, t in enumerate(texts)), encoding="utf-8")
            lines = ["*** Variables ***"] + [f"${{V_{n}}}    {pr.escape(t)}" for n, t in enumerate(texts)]
            lines += ["", "*** Test Cases ***", "Cells"]
            for n, text in enumerate(texts):
                lines.append(f"    Should Be Equal    ${{EXPECTED_{n}}}    {pr.escape(text)}")
                lines.append(f"    Should Be Equal    ${{EXPECTED_{n}}}    ${{V_{n}}}")
            (folder / "cells.robot").write_text("\n".join(lines) + "\n", encoding="utf-8")
            code = robot.run(str(folder / "cells.robot"), variablefile=[str(folder / "expected.py")], output=None,
                             report=None, log=None, stdout=io.StringIO(), stderr=io.StringIO())
        self.assertEqual(code, 0, "every text reads back as itself")

    def test_operands(self):
        self.assertEqual(pr.cell(m.loc("SAVE")), "${SAVE}")
        self.assertEqual(pr.cell(m.var("email")), "${email}")
        self.assertEqual(pr.cell(m.var("email"), "bare"), "$email")
        self.assertEqual(pr.cell(m.special("EMPTY")), "${EMPTY}")
        self.assertEqual(pr.cell(m.text("a  b")), "a \\ b")
        self.assertEqual(pr.cell(m.raw(m.text("text="), m.var("v"))), "text=${v}")
        with self.assertRaises(ValueError):
            pr.cell({"value": 1})

    def test_named_safe(self):
        self.assertEqual(pr.named_safe("a=b"), "a\\=b")
        self.assertEqual(pr.named_safe("a\\=b"), "a\\=b", "an escaped = stays")
        self.assertEqual(pr.named_safe("ab"), "ab")


class LocatorFiles(unittest.TestCase):
    def test_where_writes_entries_and_their_values(self):
        where = pr.Where(FILES_MAP, {"page": "Shop", "app": "demo",
                                     "entries": {"PRODUCT": ("product_link", ["product"])}})
        self.assertTrue(where.files)
        self.assertEqual(pr.cell(m.loc("PRODUCT"), where=where), "Shop.product_link")
        self.assertEqual(pr.cell(m.loc("OTHER"), where=where), "Shop.OTHER")
        self.assertEqual(where.take_values(), "    product=${product}")
        self.assertEqual(where.take_values(), "")
        self.assertEqual(pr.cell(m.text("a=b"), where=where), "a\\=b")

    def test_no_files_without_a_page_or_the_map_saying_so(self):
        self.assertFalse(pr.Where(FILES_MAP, {}).files)
        self.assertFalse(pr.Where(AMAP, {"page": "Shop"}).files)

    def test_a_resolved_alias_is_its_entry(self):
        lines, _ = pr.emit_keyword([], [m.op("resolve", m.loc("PRODUCT"), assign="target"),
                                        m.op("click_as_user", m.var("target"))], {}, FILES_MAP,
                                   context={"page": "Shop", "entries": {"PRODUCT": ("product", ["name"])}})
        self.assertEqual(lines, ["    Click    Shop.product    name=${name}"])


class Fill(unittest.TestCase):
    def test_by_and_assign(self):
        self.assertEqual(pr.fill("Select By    {0}    {by}    {1}", m.op("select_option", m.loc("A"), m.var("v"))),
                         "Select By    ${A}    label    ${v}")
        self.assertEqual(pr.fill("Press    {0}{by:value}", m.op("press", m.loc("A"), by="value")),
                         "Press    ${A}    by=value")
        self.assertEqual(pr.fill("Press    {0}{by:value}", m.op("press", m.loc("A"), by="label")), "Press    ${A}")
        self.assertEqual(pr.fill("{assign}=    Get    {0}", m.op("get_text", m.loc("A"), assign="t")),
                         "${t}=    Get    ${A}")

    def test_a_missing_operand_drops_its_cell(self):
        self.assertEqual(pr.fill("Wait For Load    {0}", m.op("wait_for_load")), "Wait For Load")
        self.assertEqual(pr.fill("Do    {0}    {1}", m.op("x", m.loc("A"))), "Do    ${A}")

    def test_app_and_resource(self):
        where = pr.Where(AMAP, {"app": "demo", "resource": "pages/Home.resource"})
        self.assertEqual(pr.fill("Open    {app}    {resource}", m.op("open"), where), "Open    demo    pages/Home.resource")
        self.assertEqual(pr.fill("Open    {app}", m.op("open")), "Open    ")


class EmitKeyword(unittest.TestCase):
    def test_arguments_notes_and_lines(self):
        ops = [m.comment("Step 1"), m.op("fill", m.loc("EMAIL"), m.var("email")),
               m.op("get_text", m.loc("TOTAL"), assign="total")]
        lines, unmapped = pr.emit_keyword(["email"], ops, {}, AMAP, notes=["built  from\nstep 1"])
        # The build's notes are the report's, never the keyword's lines (RUL-11).
        self.assertEqual(lines, ["    [Arguments]    ${email}", "    # Step 1",
                                 "    Fill    ${EMAIL}    ${email}", "    ${total}=    Get Text    ${TOTAL}"])
        self.assertEqual(unmapped, [])

    def test_the_elements_kind_picks_the_form(self):
        lines, _ = pr.emit_keyword([], [m.op("click_as_user", m.loc("AGREE"))], {"AGREE": "checkbox"}, AMAP)
        self.assertEqual(lines, ["    Check    ${AGREE}"])

    def test_an_assign_placeholder_is_not_doubled(self):
        lines, _ = pr.emit_keyword([], [m.op("set", m.text("x"), assign="v")], {}, AMAP)
        self.assertEqual(lines, ["    ${v}=    Set Variable    x"])

    def test_several_lines_disabled(self):
        lines, _ = pr.emit_keyword([], [m.op("reveal_for", m.loc("MENU"), m.loc("ITEM"), disabled=True)], {}, AMAP)
        self.assertEqual(lines, ["    # Line One    ${MENU}", "    # Line Two    ${ITEM}"])

    def test_unmapped_and_unsupported(self):
        lines, unmapped = pr.emit_keyword([], [m.op("hover", m.loc("A")), m.op("unsupported", m.text("Drag    x")),
                                               m.op("unsupported")], {}, AMAP)
        self.assertEqual(unmapped, ["hover", "Drag    x", "unsupported"])
        self.assertTrue(lines[0].startswith("    Fail    No Robot keyword for the action hover"))
        self.assertEqual(lines[1:], ["    Drag    x", "    Fail    unsupported"])

    def test_calls_and_switches(self):
        ops = [m.op("call", m.text("Enter Name"), m.var("name")),
               dict(m.op("call", m.text("Enter Phone"), m.var("phone")), when="with_enter_phone")]
        lines, _ = pr.emit_keyword(["name", "phone", "with_enter_phone"], ops, {}, AMAP)
        self.assertEqual(lines[1:], ["    Enter Name    ${name}",
                                     "    IF    ${with_enter_phone}    Enter Phone    ${phone}"])

    def test_open_takes_the_maps_own_arguments(self):
        lines, _ = pr.emit_keyword(["url", "user"], [m.op("open", m.var("url"))], {}, AMAP)
        self.assertEqual(lines[0], "    [Arguments]    ${user}    ${app}=${NONE}")

    def test_the_shipped_map_writes_every_op(self):
        amap = action_map.load(pr.TARGET)
        ops = [m.op(name) for name in sorted(m.OPS)]
        self.assertEqual(action_map.unmapped(amap, ops, pr.LANGUAGE_FORMS), [])


class StepsAndParts(unittest.TestCase):
    def test_step_lines(self):
        step = {"ops": [m.comment("Step 3"), m.op("click_as_user", m.loc("MENU"))], "keyword": "Home.Read Total",
                "assign": "READ_TOTAL", "soft": True, "args": ["value"]}
        self.assertEqual(pr.step_lines(step, {}, AMAP), [
            "    # Step 3", "    Click    ${MENU}",
            f"    ${{READ_TOTAL}}=    {pr.SOFT_CHECK}    Home.Read Total    ${{value}}"])
        self.assertEqual(pr.step_lines({}, {}, AMAP), [])

    def test_robot_parts(self):
        model = {
            "locators": [{"name": "ITEM", "selector": 'text="{{item}}"', "fallbacks": ['[data-x="{{item}}"]']}],
            "keywords": [{"name": "Click Item", "params": ["item"], "ops": [m.op("click_as_user", m.loc("ITEM"))]},
                         {"name": "Old", "lines": ["    Keep"]},
                         {"name": "Flow", "ops": [m.op("call", m.text("Click Item"), m.var("item"))]}],
            "steps": [{"step": 1, "keyword": "Click Item", "args": ["item"]}, {"step": 2, "lines": ["kept"]}],
        }
        parts = pr.robot_parts(model, AMAP)
        self.assertEqual(parts["locators"][0]["selector"], 'text="${item}"')
        self.assertEqual(parts["locators"][0]["fallbacks"], ['[data-x="${item}"]'])
        self.assertEqual(parts["keywords"][0]["lines"], ["    [Arguments]    ${item}", "    Click    ${ITEM}"])
        self.assertEqual(parts["keywords"][1]["lines"], ["    Keep"])
        self.assertEqual(parts["keywords"][2]["calls"], [{"keyword": "Click Item", "arguments": ["${item}"]}])
        self.assertEqual((parts["steps"][0]["lines"], parts["steps"][0]["arguments"]), ([], ["${item}"]))
        self.assertEqual(parts["steps"][1]["lines"], ["kept"])
        self.assertEqual(model["locators"][0]["selector"], 'text="{{item}}"', "the model is not changed")


if __name__ == "__main__":
    unittest.main()
