"""
Unit tests of the publish engine's own pieces (publish_engine.py), beside test_publish_engine.py
(which publishes whole models): method identity by body, locator and method name clashes on a
page, flow merging with switches and its argument limit, call arguments, and the data columns
helpers. In memory or a temporary folder only.

    python -m unittest agent.tests.test_unit_publish_engine -v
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

import publish_engine as pe  # noqa: E402
import test_model as m  # noqa: E402


def call(method, *args):
    return {"method": method, "args": list(args)}


class Identity(unittest.TestCase):
    def test_body_key_ignores_parameter_names(self):
        one = pe.body_key(["email"], [m.op("fill", m.loc("EMAIL"), m.var("email"))])
        two = pe.body_key(["address"], [m.op("fill", m.loc("EMAIL"), m.var("address"))])
        self.assertEqual(one, two)
        self.assertNotEqual(one, pe.body_key(["email"], [m.op("fill", m.loc("NAME"), m.var("email"))]))
        self.assertNotEqual(pe.body_key([], [m.op("fill", m.loc("A"), m.var("x"))]),
                            pe.body_key(["x"], [m.op("fill", m.loc("A"), m.var("x"))]),
                            "a local value is not a parameter")

    def test_snake_and_call_key(self):
        self.assertEqual(pe.snake("Click Save-Draft!"), "click_save_draft")
        self.assertEqual(pe.snake(""), "")
        self.assertEqual(pe.call_key(call("Click Save", "a")), json.dumps(["Click Save", ["a"]]))

    def test_name_words(self):
        self.assertEqual(pe.name_words("Order-Number 2"), {"order", "number", "2"})


class PageLevels(unittest.TestCase):
    def test_locator_clash_numbered_only_when_no_word_differs_same_selector_reused(self):
        page = pe.Page("Home")
        self.assertEqual(page.add_locator({"name": "SAVE", "selector": "#save"}), "SAVE")
        self.assertEqual(page.add_locator({"name": "OTHER", "selector": "#save"}), "SAVE")
        self.assertEqual(page.add_locator({"name": "SAVE", "selector": "#save2", "fallbacks": ["#s"]}), "SAVE_COPY",
                         "only a digit differs: a number")
        self.assertEqual(page.locators["SAVE_COPY"], {"selector": "#save2", "fallbacks": ["#s"], "kind": None})
        self.assertEqual(page.numbered, [("locator", "SAVE_COPY")])

    def test_locator_clash_gets_a_word_of_its_selector_else_its_kind(self):
        page = pe.Page("Home")
        page.add_locator({"name": "SAVE", "selector": "#save", "kind": "button"})
        self.assertEqual(page.add_locator({"name": "SAVE", "selector": "footer #save"}), "SAVE_FOOTER")
        self.assertEqual(page.add_locator({"name": "SAVE", "selector": "role=link[name='Save']", "kind": "link"}),
                         "SAVE_LINK")
        self.assertEqual(page.numbered, [])

    def test_method_merge_and_clash(self):
        page = pe.Page("Home")
        fill = [m.op("fill", m.loc("EMAIL"), m.var("email"))]
        self.assertEqual(page.add_method("Enter Email", ["email"], fill, [], "t1"), "Enter Email")
        same = [m.op("fill", m.loc("EMAIL"), m.var("mail"))]
        self.assertEqual(page.add_method("Type Mail", ["mail"], same, [], "t2"), "Enter Email")
        self.assertEqual(page.methods["Enter Email"]["tests"], {"t1", "t2"})
        other = [m.op("clear", m.loc("EMAIL"))]
        self.assertEqual(page.add_method("Enter Email", [], other, [], "t3"), "Enter Email Clear", "the action differs")
        page.add_locator({"name": "BILLING_EMAIL", "selector": "#billing-email"})
        billing = [m.op("fill", m.loc("BILLING_EMAIL"), m.var("email"))]
        self.assertEqual(page.add_method("Enter Email", ["email"], billing, [], "t4"), "Enter Email Billing",
                         "the element differs")
        self.assertEqual(page.numbered, [])

    def test_a_method_told_apart_by_nothing_but_a_value_is_numbered(self):
        page = pe.Page("Home")
        page.add_method("Wait", [], [m.op("wait_for_load", m.text("1000"))], [], "t1")
        self.assertEqual(page.add_method("Wait", [], [m.op("wait_for_load", m.text("2000"))], [], "t2"), "Wait Copy")
        self.assertEqual(page.numbered, [("method", "Wait Copy")])

    def test_a_method_never_takes_a_flows_name(self):
        page = pe.Page("Home")
        page.add_flow("Checkout", [], [call("A")], "t1")
        self.assertEqual(page.add_method("Checkout", [], [m.op("click", m.loc("PAY"))], [], "t1"), "Checkout Pay")
        self.assertEqual(page.add_flow("Checkout Pay", [], [call("Confirm Order")], "t2"), "Checkout Pay Confirm Order")


class Flows(unittest.TestCase):
    def test_same_calls_merge_params(self):
        flow = {"params": ["a"], "flags": [], "calls": [dict(call("M1", "a"), when=None)], "tests": {"t1"},
                "variants": {"t1": {"params": ["a"], "flags": []}}}
        merged = pe.merge_flow(flow, ["a", "b"], [call("M1", "a")], "t2")
        self.assertEqual(merged["params"], ["a", "b"])
        self.assertEqual(merged["tests"], {"t1", "t2"})
        self.assertEqual(flow["tests"], {"t1"}, "the flow given is not changed")

    def test_other_calls_run_under_switches(self):
        page = pe.Page("Form")
        page.add_flow("Fill Form", [], [call("Enter Name"), call("Save")], "t1")
        self.assertEqual(page.add_flow("Fill Form", [], [call("Enter Name"), call("Enter Phone"), call("Save")], "t2"),
                         "Fill Form")
        flow = page.flows["Fill Form"]
        self.assertEqual(flow["flags"], ["with_enter_phone"])
        self.assertEqual([c.get("when") for c in flow["calls"]], [None, "with_enter_phone", None])
        self.assertEqual(flow["variants"]["t1"]["flags"], [])
        self.assertEqual(flow["variants"]["t2"]["flags"], ["with_enter_phone"])

    def test_calls_only_the_earlier_test_makes_are_on_for_it(self):
        page = pe.Page("Form")
        page.add_flow("Fill", [], [call("A"), call("B")], "t1")
        page.add_flow("Fill", [], [call("A")], "t2")
        flow = page.flows["Fill"]
        self.assertEqual(flow["flags"], ["with_b"])
        self.assertEqual(flow["variants"]["t1"]["flags"], ["with_b"])
        self.assertEqual(flow["variants"]["t2"]["flags"], [])

    def test_switch_names_do_not_clash(self):
        page = pe.Page("Form")
        page.add_flow("Fill", ["with_b"], [call("A", "with_b")], "t1")
        page.add_flow("Fill", [], [call("A", "with_b"), call("B")], "t2")
        self.assertEqual(page.flows["Fill"]["flags"], ["with_b_copy"])
        # No word of the call (B, no value) tells the switch apart: the number is recorded, and the build warns.
        self.assertEqual(page.numbered, [("switch", "with_b_copy")])

    def test_a_switch_numbered_in_a_merge_given_up_is_not_recorded(self):
        params = [f"p{i}" for i in range(pe.MAX_FLOW_ARGS)]
        flow = {"params": params, "flags": [], "calls": [dict(call("A"), when=None)], "tests": {"t1"},
                "variants": {"t1": {"params": params, "flags": []}}}
        numbered = []
        self.assertIsNone(pe.merge_flow(flow, params + ["with_b"], [call("A"), call("B")], "t2", numbered))
        self.assertEqual(numbered, [], "the merged flow was not kept")

    def test_the_library_warns_of_each_switch_told_apart_by_a_clash_word(self):
        def model(calls):
            keywords = [{"name": "A", "page": "Form", "params": ["with_b"],
                         "ops": [m.op("fill", m.loc("FIELD"), m.var("with_b"))]},
                        {"name": "B", "page": "Form", "params": [], "ops": [m.op("click", m.loc("SAVE"))]},
                        {"name": "Fill", "page": "Form", "params": ["with_b"],
                         "ops": [m.op("call", m.text(c), *([m.var("with_b")] if c == "A" else [])) for c in calls]}]
            return {"locators": [{"name": "FIELD", "selector": "#f", "pages": ["Form"]},
                                 {"name": "SAVE", "selector": "#s", "pages": ["Form"]}],
                    "keywords": keywords,
                    "steps": [{"step": 1, "page": "Form", "keyword": "Fill", "args": ["${V}"], "ops": []}]}
        library = pe.build_library([("t1", model(["A"])), ("t2", model(["A", "B"]))])
        self.assertEqual(library.pages["Form"].flows["Fill"]["flags"], ["with_b_copy"])
        self.assertIn("page Form: switch 'with_b_copy' is told apart from another by a clash word: no word of what differs "
                      "(element, field, action) does", library.warnings)

    def test_past_the_argument_limit_the_flow_is_numbered(self):
        params = [f"p{i}" for i in range(pe.MAX_FLOW_ARGS)]
        page = pe.Page("Form")
        page.add_flow("Fill", params, [call("A", *params)], "t1")
        self.assertEqual(page.add_flow("Fill", params, [call("A", *params), call("Billing")], "t2"), "Fill Billing")
        flow = {"params": params, "flags": [], "calls": [dict(call("A"), when=None)], "tests": {"t1"},
                "variants": {"t1": {"params": params, "flags": []}}}
        self.assertIsNone(pe.merge_flow(flow, params, [call("A"), call("B")], "t2"))

    def test_flow_ops(self):
        ops = pe.flow_ops({"calls": [dict(call("Enter Name", "Name"), when=None), dict(call("Save"), when="with_save")]})
        self.assertEqual(ops[0], m.op("call", m.text("Enter Name"), m.var("name")))
        self.assertEqual(ops[1]["when"], "with_save")


class CallArgs(unittest.TestCase):
    def test_a_flows_values_and_switches(self):
        library = pe.Library()
        page = library.page("Form")
        page.add_flow("Fill", ["name"], [call("A", "name")], "t1")
        page.add_flow("Fill", ["phone"], [call("A", "name"), call("B", "phone")], "t2")
        flow_call = {"page": "Form", "name": "Fill", "args": ["${PHONE}"], "flow": True}
        self.assertEqual(library.call_args("t2", flow_call), [("empty", None), ("var", "${PHONE}"), ("bool", True)])
        self.assertEqual(library.call_args("t1", dict(flow_call, args=["${NAME}"])),
                         [("var", "${NAME}"), ("empty", None), ("bool", False)])
        self.assertEqual(library.call_args("t1", {"args": ["x"], "flow": False}), [("var", "x")])

    def test_unnamed_page(self):
        self.assertEqual(pe.Library().page(None).name, "Application")

    def test_a_flow_calling_another_pages_method_is_called_from_its_step(self):
        model = {"keywords": [
            {"name": "Click Save", "page": "Home", "params": [], "ops": [m.op("click", m.loc("SAVE"))]},
            {"name": "Go", "page": "Cart", "params": [], "ops": [m.op("call", m.text("Click Save"))]},
        ], "steps": [{"step": 1, "page": "Cart", "keyword": "Go", "args": [],
                      "ops": [m.comment("Step 1"), m.op("click", m.loc("MENU"))]}]}
        library = pe.build_library([("t1", model)])
        self.assertIn("the test step calls them one by one", library.warnings[0])
        calls = library.tests[0]["steps"][0]["calls"]
        self.assertEqual([(c["page"], c["name"]) for c in calls], [("Cart", "Reveal For Go"), ("Home", "Click Save")])
        self.assertEqual(library.tests[0]["steps"][0]["comments"], ["Step 1"])


class DataColumns(unittest.TestCase):
    def test_data_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(pe.data_format(tmp), "excel")
            (Path(tmp) / "config.json").write_text(json.dumps({"TEST_DATA_FORMAT": " JSON "}), encoding="utf-8")
            self.assertEqual(pe.data_format(tmp), "json")
            (Path(tmp) / "config.json").write_text("[1]", encoding="utf-8")
            self.assertEqual(pe.data_format(tmp), "excel")

    def test_load_data_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(pe.load_data_record(tmp), {})
            (Path(tmp) / pe.DATA_RECORD).write_text("[]", encoding="utf-8")
            self.assertEqual(pe.load_data_record(tmp), {})
            (Path(tmp) / pe.DATA_RECORD).write_text('{"a": {}}', encoding="utf-8")
            self.assertEqual(pe.load_data_record(tmp), {"a": {}})

    def test_stable_columns(self):
        headers = ["Environment", "Identifier", "Email", "Order Ref", "Customer Ref"]
        rows = [{"Email": "a@example.com", "Order Ref": "R1", "Customer Ref": "R1"}]
        stable = pe.stable_columns({"EMAIL": "Email", "REF": "Order Reference", "NEW": "New Field"},
                                   {"EMAIL": "x", "REF": "R1", "NEW": "n"}, headers, rows, {})
        self.assertEqual(stable, {"EMAIL": "Email", "REF": "Order Ref", "NEW": "New Field"})

    def test_leftover_columns(self):
        rows = [{"Email": "a", "Mail": "a", "Old": "w", "Mine": "m"}]
        removed, kept = pe.leftover_columns(["Environment", "Email", "Mail", "Old", "Mine"], rows, {"Email"},
                                            {"Old": "w", "Mine": "original"})
        self.assertEqual((removed, kept), (["Mail", "Old"], ["Mine"]))

    def test_update_a_json_data_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.json"
            path.write_text(json.dumps({"Data": [{"Environment": "QA", "Identifier": "DEFAULT", "Email": "kept",
                                                  "Old": "w"}]}), encoding="utf-8")
            added, removed, kept = pe.update_data_file(path, {"EMAIL": "Email", "NAME": "Name"},
                                                       {"EMAIL": "new", "NAME": "Jane"}, {"Old": "w"})
            self.assertEqual((added, removed, kept), (["Name"], ["Old"], []))
            row = json.loads(path.read_text(encoding="utf-8"))["Data"][0]
            self.assertEqual(row, {"Environment": "QA", "Identifier": "DEFAULT", "Email": "kept", "Name": "Jane"})
            path.write_text(json.dumps({"rows": []}), encoding="utf-8")
            with self.assertRaises(ValueError):
                pe.update_data_file(path, {}, {}, {})

    def test_a_workbook_is_saved_through_a_temporary_file_and_the_old_copy_kept(self):
        # BUG-115: a failure while saving must not damage the testers' workbook.
        from unittest import mock
        from openpyxl import Workbook, load_workbook

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Data" / "t.xlsx"
            path.parent.mkdir()
            book = Workbook()
            book.active.title = "Data"
            book.active.append(["Environment", "Identifier", "Email"])
            book.active.append(["QA", "DEFAULT", "kept"])
            book.save(path)
            before = path.read_bytes()
            with mock.patch("openpyxl.workbook.workbook.Workbook.save", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    pe.update_data_file(path, {"EMAIL": "Email", "NAME": "Name"}, {"NAME": "Jane"}, {})
            self.assertEqual(path.read_bytes(), before, "the workbook is as it was")
            self.assertEqual([f.name for f in path.parent.iterdir()], ["t.xlsx"], "no temporary file left")
            backup = Path(tmp) / "old" / "t.xlsx"
            pe.update_data_file(path, {"EMAIL": "Email", "NAME": "Name"}, {"NAME": "Jane"}, {}, backup=lambda: backup)
            self.assertEqual(backup.read_bytes(), before)
            self.assertEqual([c.value for c in load_workbook(path)["Data"][1]], ["Environment", "Identifier",
                                                                                  "Email", "Name"])
            self.assertEqual([f.name for f in path.parent.iterdir()], ["t.xlsx"])


class Parts(unittest.TestCase):
    def test_the_engines_parts_are_its_names_one_copy_each(self):
        """The engine is split by what it does (the record and its lock, the caller updates, one test's scope, the
        writes); each moved name is still the engine's own and the very same object - never a second copy."""
        import publish_callers
        import publish_paths
        import publish_record
        import publish_scope
        import publish_writes
        for part in (publish_record, publish_callers, publish_scope, publish_writes):
            for name in [n for n in vars(part) if not n.startswith("_") and getattr(getattr(part, n), "__module__",
                                                                                   None) == part.__name__]:
                self.assertIs(getattr(pe, name), getattr(part, name), f"publish_engine.{name}")
        for name in ("MANIFEST", "PUBLISH_LOCK_S", "CALLERS"):
            self.assertTrue(hasattr(pe, name), name)
        self.assertIs(pe.step_comment, publish_paths.step_comment)
        self.assertIs(pe.write_files, publish_writes.write_files)


if __name__ == "__main__":
    unittest.main()
