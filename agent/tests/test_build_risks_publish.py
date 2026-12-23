"""
Publish risks (TST-02): page names that clash get a word, never a number (product rule); page classes and method
names that clash with each other or with the runtime's names; data rows a tester deleted from a test's data file;
values with quotes, backslashes, ${...} and newlines written into Playwright TypeScript and Python. No browser,
Robot run or network.

    python -m unittest agent.tests.test_build_risks_publish -v
"""

import ast
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawl_scans  # noqa: E402
import page_names  # noqa: E402
import action_map  # noqa: E402
import publish_engine as pe  # noqa: E402
import robot_generator  # noqa: E402
import script_publisher as sp  # noqa: E402
import test_model as m  # noqa: E402

# Quotes, a backslash, a template placeholder, a Robot variable, two spaces and a newline.
TRICKY = 'He said "hi" \\ it\'s `${total}` @{list}  and %{HOME}\nsecond line'
STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"')


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def has_digit(text):
    return any(c.isdigit() for c in str(text))


def note_model(test, page="Notes", value="note text", data=None, keyword="Enter Note", op=None):
    """A one-step test model (test_model.py): the step fills (or does `op` on) one element of `page`."""

    op = op or m.op("fill", m.loc("NOTE"), m.text(value))
    return {"test_name": test,
            "locators": [{"name": "NOTE", "selector": "#note", "pages": [page], "kind": "textbox"}],
            "keywords": [{"name": keyword, "page": page, "params": [], "notes": [], "ops": [op]}],
            "steps": [{"step": 1, "keyword": keyword, "page": page, "args": [], "ops": [m.comment("Step 1: note")]}],
            "data": {"APP_URL": "https://site.example/", **(data or {})}}


class PublishCase(unittest.TestCase):

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.generated, self.apps = self.folder / "generated", self.folder / "Apps"

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def build(self, test, model):
        (self.generated / test).mkdir(parents=True, exist_ok=True)
        (self.generated / test / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")

    def publish(self, targets=("robot", "playwright-ts")):
        return pe.publish("site", "Site", self.generated, self.apps, "generated_test", list(targets))

    def text(self, relative):
        return (self.apps / "site" / relative).read_text(encoding="utf-8")


# ============================================================
# Page names: a clash gets a word, never a number
# ============================================================

class PageNameClashes(unittest.TestCase):

    def test_a_type_name_taken_gets_a_word_however_many_clash(self):
        taken = set()
        for _ in range(9):
            name = crawl_scans.distinct_name("Order Summary", taken, ["Gold"])
            self.assertNotIn(name, taken)
            self.assertFalse(has_digit(name), name)
            taken.add(name)
        self.assertIn("Order Summary Gold", taken, "a word of its URL path first")
        self.assertEqual(crawl_scans.distinct_name("Product Listing 2", set()), "Product Listing", "numbers left out")
        self.assertEqual(crawl_scans.distinct_name("Reports", {"Reports"}, ["2024"]), "Reports Other",
                         "a hint that is only a number is no word")

    def test_pages_of_one_title_are_told_apart_by_a_word(self):
        """DEFECT: page_names.plan_names numbers a repeated page name ("Reports (2)", page_names.py:360)."""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "site"
            entries = []
            for folder, path in (("a", "/reports/current"), ("b", "/reports/archive"), ("c", "/orders")):
                title = "Orders | Site" if folder == "c" else "Reports | Site"
                write_json(root / folder / "states.json", [{"n": 1, "scan": "scans/1.scan.json", "title": title,
                                                            "url": f"https://site.example{path}"}])
                write_json(root / folder / "scans" / "1.scan.json", {"meta": {"page": folder}, "elements": []})
                write_json(root / folder / "crawl_report.json", {"page": folder, "label": f"site_{folder}",
                                                                 "entry_url": f"https://site.example{path}"})
                entries.append({"url": f"https://site.example{path}", "name": folder, "folder": folder})
            write_json(root / "site.json", entries)
            names = [p["name"] for p in page_names.plan_names(root)["pages"]]
            self.assertEqual(len(set(names)), 3, names)
            self.assertFalse(any(has_digit(name) for name in names), names)

    def test_a_page_added_with_a_title_another_page_has_gets_a_word(self):
        """DEFECT: page_names.new_page_name names a captured page "Reports (2)" (page_names.py:572)."""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "site"
            (root / "reports").mkdir(parents=True)
            folder, name = page_names.new_page_name(root, "https://site.example/reports/archive",
                                                    "Reports | Site")
            self.assertNotEqual(folder, "reports")
            self.assertNotEqual(name, "Reports")
            self.assertFalse(has_digit(name), name)


# ============================================================
# Class and method names
# ============================================================

class ClassCollisions(PublishCase):

    def test_two_pages_whose_names_differ_only_in_case_are_not_one_class(self):
        """BUG-53: "Order Summary" and "Order summary" make one class (SiteOrderSummaryPage): they are published
        as one page holding both pages' methods, and the build says so - never one file replacing the other."""

        self.build("a", note_model("a", page="Order Summary", value="first page's note"))
        self.build("b", note_model("b", page="Order summary", value="second page's note"))
        written, warnings = self.publish()
        pages = "".join(p.read_text(encoding="utf-8")
                        for p in (self.apps / "site" / "playwright-ts" / "pages" / "methods").glob("*.ts"))
        both = "first page's note" in pages and "second page's note" in pages
        self.assertTrue(both or any("Account" in w for w in warnings),
                        f"one page's methods lost with no warning: {warnings}")

    def test_method_names_never_hide_the_base_page_or_a_reserved_word(self):
        keywords = ["Delete", "Return", "Constructor", "Locate", "Fill", "Go Back", "Open", "Raw", "Page"]
        model = note_model("a")
        model["keywords"] = [{"name": k, "page": "Notes", "params": [], "notes": [],
                              "ops": [m.op("fill", m.loc("NOTE"), m.text(k.lower()))]} for k in keywords]
        model["steps"] = [{"step": i, "keyword": k, "page": "Notes", "args": [], "ops": [m.comment(f"Step {i}")]}
                          for i, k in enumerate(keywords, 1)]
        self.build("a", model)
        self.publish(["playwright-ts"])
        page = self.text("playwright-ts/pages/methods/SiteNotesPage.ts")
        methods = re.findall(r"^  async (\w+)\(", page, re.M)
        self.assertEqual(len(methods), len(keywords))
        self.assertEqual(len(set(methods)), len(methods), methods)
        base_class = re.search(r"^(?:export )?class BasePage\b.*?$(.*?)(?=^\S|\Z)",
                               sp.support_files("playwright-ts")["support/basePage.ts"], re.M | re.S).group(1)
        base = set(re.findall(r"^  (?:(?:async|private|protected|public|readonly|static|get)\s+)*(\w+)\s*[(=:;]",
                              base_class, re.M)) | {"page", "locators", "constructor"}
        base |= set(re.findall(r"\bthis\.(\w+)\s*\(", json.dumps(pe.ScriptWriter(action_map.load("playwright-ts")).amap["actions"])))
        self.assertFalse(set(methods) & base, "a page method of a base method's name would call itself")
        self.assertFalse(set(methods) & sp.TS_RESERVED)
        spec = self.text("playwright-ts/tests/a.spec.ts")
        called = re.findall(r"siteNotesPage\.(\w+)\(", spec)
        self.assertEqual(called, methods, "the test calls each method by its published name")

    def test_a_data_field_named_like_a_helper_the_spec_imports_does_not_hide_it(self):
        """BUG-54: a data field STEP is not "const step" in the spec, which would hide the imported step() every
        call goes through: it gets a word ("stepValue")."""

        self.build("a", note_model("a", data={"STEP": "3", "SOFT": "on"}))
        self.publish(["playwright-ts"])
        spec = self.text("playwright-ts/tests/a.spec.ts")
        imported = {name.strip() for names in re.findall(r"^import \{([^}]*)\}", spec, re.M) for name in names.split(",")}
        declared = set(re.findall(r"^\s+(?:const|let) (\w+) =", spec, re.M))
        self.assertTrue({"step", "soft"} <= imported)
        self.assertFalse(declared & imported, f"declared over an import: {sorted(declared & imported)}")

    def test_a_data_field_renamed_for_a_clash_is_what_the_call_passes(self):
        model = note_model("a", data={"STEP": "3"})
        model["keywords"][0]["params"] = ["step"]
        model["keywords"][0]["ops"] = [m.op("fill", m.loc("NOTE"), m.var("step"))]
        model["steps"][0]["args"] = ["STEP"]
        self.build("a", model)
        self.publish(["playwright-ts"])
        spec = self.text("playwright-ts/tests/a.spec.ts")
        self.assertIn('const stepValue = values["Step"] ?? missingColumn("Step");', spec)
        self.assertRegex(spec, r"siteNotesPage\.\w+\(stepValue\)")
        self.assertIn("await step(page,", spec, "step() is still the imported helper")

    def test_a_python_data_field_named_like_an_imported_function_does_not_hide_it(self):
        """BUG-54: a data field SESSION is not "session" in the Python test, which would hide the imported session()
        the test opens its browser with."""

        self.build("a", note_model("a", data={"SESSION": "x", "SOFT": "on"}))
        self.publish(["playwright-py"])
        code = next((self.apps / "site" / "playwright-py" / "tests").glob("*a*.py")).read_text(encoding="utf-8")
        tree = ast.parse(code)
        imported = {alias.asname or alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                    for alias in node.names}
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef))
        assigned = {target.id for node in ast.walk(function) if isinstance(node, ast.Assign)
                    for target in node.targets if isinstance(target, ast.Name)}
        self.assertTrue({"session", "soft"} <= imported)
        self.assertFalse(assigned & imported, f"assigned over an import: {sorted(assigned & imported)}")


class MethodNameClashes(PublishCase):

    def test_two_tests_methods_of_one_name_and_other_bodies_both_stay_and_each_test_calls_its_own(self):
        self.build("a", note_model("a", value="from a"))
        self.build("b", note_model("b", op=m.op("click_as_user", m.loc("NOTE"))))
        _, warnings = self.publish()
        library = pe.build_library([("a", note_model("a", value="from a")),
                                    ("b", note_model("b", op=m.op("click_as_user", m.loc("NOTE"))))])
        methods = library.pages["Notes"].methods
        self.assertEqual(len(methods), 2, "the same name with another body is another method")
        first, second = [t["steps"][0]["calls"][0]["name"] for t in library.tests]
        self.assertNotEqual(first, second)
        self.assertEqual(methods[first]["ops"][0]["op"], "fill")
        self.assertEqual(methods[second]["ops"][0]["op"], "click_as_user")
        page = self.text("playwright-ts/pages/methods/SiteNotesPage.ts")
        ts_methods = re.findall(r"^  async (\w+)\(", page, re.M)
        self.assertEqual(len(set(ts_methods)), 2)
        spec_a, spec_b = self.text("playwright-ts/tests/a.spec.ts"), self.text("playwright-ts/tests/b.spec.ts")
        call_a = re.search(r"siteNotesPage\.(\w+)\(", spec_a).group(1)
        call_b = re.search(r"siteNotesPage\.(\w+)\(", spec_b).group(1)
        self.assertNotEqual(call_a, call_b)
        body_a = page.split(f"async {call_a}(")[1].split("\n  }")[0]
        self.assertIn('"from a"', body_a)
        robot_b = self.text("Tests/generated/b.robot")
        self.assertIn(f"SiteNotesPage.{second}", robot_b)

    def test_a_locator_name_another_selector_has_is_renamed_and_each_method_keeps_its_element(self):
        other = note_model("b")
        other["locators"][0]["selector"] = "#other-note"
        library = pe.build_library([("a", note_model("a")), ("b", other)])
        page = library.pages["Notes"]
        self.assertEqual(sorted(loc["selector"] for loc in page.locators.values()), ["#note", "#other-note"])
        selectors = {page.locators[method["ops"][0]["args"][0]["loc"]]["selector"]
                     for method in page.methods.values()}
        self.assertEqual(selectors, {"#note", "#other-note"})


# ============================================================
# Data rows a tester deleted
# ============================================================

def multi_row_model(test="a", extra=None):
    model = note_model(test, data={"USER": "ann", **(extra or {})})
    model["keywords"][0]["params"] = ["user"]
    model["keywords"][0]["ops"] = [m.op("fill", m.loc("NOTE"), m.var("user"))]
    model["steps"][0]["args"] = ["USER"]
    return model


ROWS = [{"Environment": "QA", "Identifier": "DEFAULT", "User": "ann"},
        {"Environment": "QA", "Identifier": "SECOND", "User": "bob"},
        {"Environment": "QA", "Identifier": "THIRD", "User": "cy"}]


class DeletedDataRows(PublishCase):
    """A tester's data sets: the rows left after one is deleted stay, and the file stays one the framework reads."""

    def rows_json(self):
        return json.loads(self.text("Data/a.json"))["Data"]

    def test_a_json_row_deleted_stays_deleted_and_the_others_get_a_new_column(self):
        (self.folder / "config.json").write_text('{"TEST_DATA_FORMAT": "json"}', encoding="utf-8")
        self.build("a", multi_row_model())
        self.publish(["robot"])
        path = self.apps / "site" / "Data" / "a.json"
        path.write_text(json.dumps({"Data": ROWS}, indent=2), encoding="utf-8")
        self.publish(["robot"])
        self.assertEqual(self.rows_json(), ROWS, "the testers' rows kept as they are")
        path.write_text(json.dumps({"Data": [ROWS[0], ROWS[2]]}, indent=2), encoding="utf-8")
        self.build("a", multi_row_model(extra={"OTP": "000000"}))
        _, warnings = self.publish(["robot"])
        rows = self.rows_json()
        self.assertEqual([r["Identifier"] for r in rows], ["DEFAULT", "THIRD"])
        self.assertEqual([r["User"] for r in rows], ["ann", "cy"])
        self.assertEqual([r["Otp"] for r in rows], ["", ""], "a new field: a column in every row - a secret one "
                         "empty (NEW-320: its value is never written where git commits it)")
        self.assertEqual(pe.read_data_table(path)[1], rows)
        self.assertEqual(len([w for w in warnings if "no secret value of Otp is kept for it" in w and "QE_SECRET_OTP" in w
                              and w.startswith(("Data/a.json: row 1 ", "Data/a.json: row 2 "))]), 2,
                         "the report says which rows a run gives no value: the test's one value is no tester row's")

    def make_workbook(self, path):
        from openpyxl import Workbook
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Data"
        sheet.append(list(ROWS[0]))
        for row in ROWS:
            sheet.append(list(row.values()))
        workbook.save(path)

    def test_an_excel_row_deleted_stays_deleted_and_the_others_get_a_new_column(self):
        self.build("a", multi_row_model())
        self.publish(["robot"])
        path = self.apps / "site" / "Data" / "a.xlsx"
        self.make_workbook(path)
        from openpyxl import load_workbook
        workbook = load_workbook(path)
        workbook["Data"].delete_rows(3)
        workbook.save(path)
        self.build("a", multi_row_model(extra={"OTP": "000000"}))
        self.publish(["robot"])
        headers, rows = pe.read_data_table(path)
        self.assertEqual(headers, ["Environment", "Identifier", "User", "Otp"])
        self.assertEqual([(r["Identifier"], r["User"], r["Otp"]) for r in rows],
                         [("DEFAULT", "ann", ""), ("THIRD", "cy", "")], "a secret column empty (NEW-320)")

    def test_every_row_deleted_gives_the_one_row_back_in_a_json_file(self):
        """A run reads a data row: a file with none would fail it, so the build writes the test's row again."""
        (self.folder / "config.json").write_text('{"TEST_DATA_FORMAT": "json"}', encoding="utf-8")
        self.build("a", multi_row_model())
        self.publish(["robot"])
        path = self.apps / "site" / "Data" / "a.json"
        path.write_text(json.dumps({"Data": []}), encoding="utf-8")
        self.publish(["robot"])
        rows = self.rows_json()
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual((rows[0]["Environment"], rows[0]["Identifier"]), ("QA", "DEFAULT"))
        self.assertEqual(rows[0]["User"], "ann")

    def test_every_row_deleted_gives_the_one_row_back_in_an_excel_file(self):
        self.build("a", multi_row_model())
        self.publish(["robot"])
        book = self.apps / "site" / "Data" / "a.xlsx"
        self.make_workbook(book)
        from openpyxl import load_workbook
        workbook = load_workbook(book)
        for row in list(workbook["Data"].iter_rows(min_row=2)):
            for cell in row:
                cell.value = None
        workbook.save(book)
        self.assertEqual(pe.read_data_table(book)[1], [])
        self.publish(["robot"])
        rows = pe.read_data_table(book)[1]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual((rows[0]["Environment"], rows[0]["Identifier"], rows[0]["User"]), ("QA", "DEFAULT", "ann"))

    def test_an_excel_row_cleared_by_hand_is_not_filled_again(self):
        """BUG-55: publish_engine.update_data_file writes a new column only into the rows with a value, so a row a
        tester cleared does not become a data set with no Environment or Identifier."""

        self.build("a", multi_row_model())
        self.publish(["robot"])
        path = self.apps / "site" / "Data" / "a.xlsx"
        self.make_workbook(path)
        from openpyxl import load_workbook
        workbook = load_workbook(path)
        for cell in workbook["Data"][3]:
            cell.value = None
        workbook.save(path)
        self.build("a", multi_row_model(extra={"OTP": "000000"}))
        self.publish(["robot"])
        rows = pe.read_data_table(path)[1]
        self.assertEqual([r["Identifier"] for r in rows], ["DEFAULT", "THIRD"], rows)


# ============================================================
# Escaping in the Playwright languages
# ============================================================

def literals(line):
    """The string literals of one line of TypeScript, as their values."""

    return [json.loads(found) for found in STRING.findall(line)]


class TypeScriptEscaping(PublishCase):
    """publish_engine / plugin_script: a value is one double-quoted literal on its line, never a template."""

    def test_values_test_names_and_selectors_are_written_as_literals_of_the_same_text(self):
        model = note_model("a", value=TRICKY)
        model["test_name"] = 'Pay "bills" \\ ${now}'
        model["locators"][0]["selector"] = 'input[name="note"][data-x=\'a\\b\']'
        model["keywords"].append({"name": "Check Note", "page": "Notes", "params": [], "notes": [],
                                  "ops": [m.op("text_should_contain", m.loc("NOTE"), m.text(TRICKY))]})
        model["steps"].append({"step": 2, "keyword": "Check Note", "page": "Notes", "args": [],
                               "ops": [m.comment("Step 2: check")]})
        self.build("a", model)
        _, warnings = self.publish(["playwright-ts"])
        self.assertEqual(warnings, [])
        page = self.text("playwright-ts/pages/methods/SiteNotesPage.ts")
        fill = next(line for line in page.splitlines() if "this.fill(" in line)
        check = next(line for line in page.splitlines() if "this.textShouldContain(" in line)
        self.assertEqual(literals(fill)[-1], TRICKY)
        self.assertEqual(literals(check)[-1], TRICKY)
        self.assertNotIn("`", STRING.sub("", fill), "never a template literal: ${...} stays text")
        self.assertTrue(fill.rstrip().endswith(");"), "the value's newline is escaped, the statement on one line")
        spec = self.text("playwright-ts/tests/a.spec.ts")
        title = next(line for line in spec.splitlines() if line.startswith("test("))
        self.assertEqual(literals(title)[0], 'Pay "bills" \\ ${now}')
        locators = json.loads(self.text("Pages/locators/SiteNotesPage.locators.json"))
        self.assertEqual(locators["note"]["primary"], 'input[name="note"][data-x=\'a\\b\']')

    def test_a_raw_selector_and_a_flow_switch_are_literals_too(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import ts_script as plugin
        body, params, unsupported = plugin.emit_keyword(
            ["user"], [m.op("fill", m.raw(m.text('css=[title="a\\b"] >> '), m.var("user")), m.text(TRICKY))], {})
        self.assertEqual(unsupported, [])
        line, = body
        self.assertEqual(literals(line), ['css=[title="a\\b"] >> ', TRICKY])
        self.assertIn("String(user)", line)


class NamelessTestCase(PublishCase):
    """FWR-C: a test case without a name leaves the model's test name empty; every framework names the test by its own."""

    def test_the_model_keeps_no_name_the_test_case_does_not_have(self):
        import model_builder
        _, _, model = model_builder.build_model({"objective": "x", "steps": []}, {"steps": []}, {"steps": []},
                                                {"elements": []})
        self.assertEqual(model["test_name"], "")

    def test_every_framework_names_the_test_by_its_own_name(self):
        for target in pe.TARGETS:
            with self.subTest(target=target):
                shutil.rmtree(self.apps, ignore_errors=True)
                shutil.rmtree(self.generated, ignore_errors=True)
                self.build("buy_boots", {**note_model("x"), "test_name": ""})
                self.publish([target])
                files = [p for p in (self.apps / "site").rglob("*") if p.is_file() and p.suffix in
                         (".robot", ".ts", ".js", ".py")]
                tests = [p for p in files if "buy_boots" in p.name]
                self.assertTrue(tests, "the test's file is named by the test")
                self.assertTrue(any("buy_boots" in p.read_text(encoding="utf-8") for p in tests), "its title too")
                for path in files:
                    self.assertNotIn("Generated Test", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
