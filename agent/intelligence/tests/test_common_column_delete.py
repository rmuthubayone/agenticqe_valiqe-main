"""
NEW-161: a column of the Common Test Data can be deleted (not Environment or Identifier, which pick the row), by a
person who may change test data. Before it goes, the screen names the tests and scenario steps that read it (the
catalog the scenario check uses) and says they will get no value from the common data; Cancel keeps it. The column
leaves every row of both copies (JSON and Excel), audited.

Run (from agent/intelligence/tests):
    python -m unittest discover -s . -p test_common_column_delete.py -v
"""

import json
import unittest
from types import SimpleNamespace
from unittest import mock

import helpers
import test_built_tests
from qeip.testdata import read_sheet
from test_built_tests import two_project_portal


def columns(path):
    return list(read_sheet(path)[0])


class DeleteColumnApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._fixture = two_project_portal()
        cls.f = cls._fixture.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._fixture.__exit__(None, None, None)

    def call(self, path, who, method="GET", body=None):
        return self.f.portal.call(path, method, body, cookie=who)[:2]

    def test_a_column_leaves_every_row_of_both_copies_and_is_audited(self):
        json_copy = self.f.pw / "Test Data" / "Common Test Data.json"
        excel_copy = json_copy.with_suffix(".xlsx")
        self.assertEqual(self.call("/api/testdata-common/sync", self.f.bob, "POST", {"to": "excel"})[0], 200)
        self.assertIn("Coupon", columns(excel_copy))
        version = self.call("/api/testdata-common", self.f.bob)[1]["version"]
        status, out = self.call("/api/testdata-common", self.f.bob, "PUT", {"delete_column": "Coupon", "version": version})
        self.assertEqual(status, 200, out)
        self.assertNotIn("Coupon", [c["name"] for c in out["columns"]])
        self.assertEqual((columns(json_copy), columns(excel_copy)), (["Environment", "Identifier", "Store"],) * 2)
        self.assertIn("Coupon", columns(self.f.rb / "Test Data" / "Common Test Data.json"), "another project's file")
        audit = self.f.p.store.rows("audit", {"action": "test_data_column_deleted"}, limit=10)
        self.assertEqual(len(audit), 1)
        self.assertIn("Coupon", json.dumps(audit[0]))

    def test_environment_identifier_and_a_viewer_are_refused(self):
        # misuse by each way in: the API call for a row key, an unknown column, and a viewer without build.data
        for column in ("Environment", "identifier", "No Such Column", ""):
            status, out = self.call("/api/testdata-common", self.f.bob, "PUT", {"delete_column": column})
            self.assertEqual(status, 400, (column, out))
        self.assertEqual(self.call("/api/testdata-common", self.f.vera, "PUT", {"delete_column": "Store"})[0], 403)
        self.assertIn("Store", columns(self.f.pw / "Test Data" / "Common Test Data.json"))
        self.assertIn("Environment", columns(self.f.pw / "Test Data" / "Common Test Data.json"))

    def test_the_readers_are_asked_by_anyone_who_sees_the_data(self):
        status, out = self.call("/api/testdata-common/readers?column=Store", self.f.vera)
        self.assertEqual((status, out), (200, {"column": "Store", "tests": [], "steps": []}), "no scenario folder")
        self.assertEqual(self.call("/api/testdata-common/readers", self.f.bob)[0], 400)


class ReadersTests(unittest.TestCase):
    """The tests and scenario steps that read a column: the catalog's reads (the scenario check's)."""

    def test_tests_and_the_scenario_steps_running_them_are_named(self):
        with helpers.temp_repo() as paths:
            folder = paths.repo / "scenarios"
            helpers.write(folder / "Scenarios" / "Checkout.json", {"name": "Checkout", "steps": [
                {"framework": "pw", "test": "tests/a.spec.ts"},
                {"framework": "rb", "keyword": "Use Coupon", "title": "Apply the coupon"},
                {"framework": "rb", "keyword": "Open Home"},
                {"framework": "rb", "keyword": "Use Coupon", "disabled": True}]})
            items = [{"framework": "pw", "type": "Test", "file": "tests/a.spec.ts", "name": "tests/a.spec.ts :: buys",
                      "reads": ["coupon"]},
                     {"framework": "pw", "type": "Test", "file": "tests/b.spec.ts", "name": "tests/b.spec.ts :: browses",
                      "reads": ["Store"]},
                     {"framework": "rb", "type": "Keyword", "file": "k.resource", "name": "Use Coupon", "reads": ["Coupon"]},
                     {"framework": "rb", "type": "Keyword", "file": "k.resource", "name": "Open Home", "reads": []}]
            from qeip.e2e_bridge import E2EBuilder
            builder = E2EBuilder.__new__(E2EBuilder)
            studio = SimpleNamespace(library=lambda: {"items": items})
            with mock.patch.object(E2EBuilder, "project", return_value=folder), \
                    mock.patch.object(E2EBuilder, "studio", return_value=studio), \
                    mock.patch.object(E2EBuilder, "my_places", return_value={}), \
                    mock.patch.object(E2EBuilder, "allowed", return_value={"pw", "rb"}):
                got = builder.column_readers("Coupon")
        self.assertEqual(got, {"tests": ["pw: tests/a.spec.ts :: buys"],
                               "steps": ["Checkout: step 1 (tests/a.spec.ts)", "Checkout: step 2 (Apply the coupon)"]},
                         "a disabled step and a step not reading it are left out")


class DeleteColumnBrowserTests(test_built_tests.ProjectScreensBrowserTests):
    """The Common Test Data pane: a delete on each column but Environment and Identifier, asking first."""

    def common_pane(self, who):
        page = self.page_as(who, "build/data")
        page.click("[data-tab='common']")
        page.wait_for_selector("[data-common] table.sheet", timeout=15000)
        return page

    def test_the_delete_asks_naming_the_readers_and_cancel_keeps_the_column(self):
        page = self.common_pane(self.f.bob)
        offered = page.eval_on_selector_all("[data-delcol]", "bs => bs.map((b) => b.dataset.delcol)")
        self.assertEqual(sorted(offered), ["Coupon", "Store"], "no delete on Environment or Identifier")
        page.route("**/api/testdata-common/readers*", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"column": "Store", "tests": ["pw: tests/a.spec.ts :: buys"],
                             "steps": ["Checkout: step 2 (Apply the coupon)"]})))
        page.click("[data-delcol='Store']")
        dialog = page.wait_for_selector("[data-ok]", timeout=15000).evaluate("(b) => b.closest('dialog, .dialog, [role=dialog]')?.innerText || document.body.innerText")
        self.assertIn("pw: tests/a.spec.ts :: buys", dialog)
        self.assertIn("Checkout: step 2 (Apply the coupon)", dialog)
        self.assertIn("will get no value from Common Test Data", dialog)
        page.click("[data-close]")
        json_copy = self.f.pw / "Test Data" / "Common Test Data.json"
        self.assertIn("Store", columns(json_copy), "Cancel keeps it")
        page.click("[data-delcol='Store']")
        page.click("[data-ok]")
        page.wait_for_function("() => !document.querySelector(\"[data-delcol='Store']\")", timeout=15000)
        self.assertNotIn("Store", columns(json_copy))

    def test_the_delete_dialog_names_the_readers_the_server_finds(self):
        """NEW-185: no faked reply - the dialog is filled by the real /api/testdata-common/readers (the readers are
        what the scenarios' steps read; the framework library is not asked here: the pane names what the server finds)."""
        page = self.common_pane(self.f.bob)
        asked = []
        page.on("response", lambda r: asked.append((r.url, r.status)) if "/api/testdata-common/readers" in r.url else None)
        page.click("[data-delcol='Coupon']")
        dialog = page.wait_for_selector("[data-ok]", timeout=15000).evaluate(
            "(b) => b.closest('dialog, .dialog, [role=dialog]')?.innerText || document.body.innerText")
        self.assertEqual([s for _, s in asked], [200], asked)
        self.assertTrue(asked[0][0].endswith("column=Coupon"), asked)
        real = page.evaluate("() => fetch('/api/testdata-common/readers?column=Coupon').then((r) => r.json())")
        self.assertEqual(real, {"column": "Coupon", "tests": [], "steps": []}, "this project has no scenario folder")
        for name in list(real.get("tests") or []) + list(real.get("steps") or []):
            self.assertIn(name, dialog)
        self.assertNotIn("will get no value", dialog, "nothing reads it: no warning")
        self.assertIn("Coupon", dialog)
        page.click("[data-close]")
        self.assertIn("Coupon", columns(self.f.pw / "Test Data" / "Common Test Data.json"), "Cancel keeps it")

    def test_a_viewer_sees_no_delete(self):
        page = self.common_pane(self.f.vera)
        self.assertEqual(page.locator("[data-delcol]").count(), 0)

    # the inherited screens are tested in test_built_tests
    test_the_portfolio_shows_the_tests_built_in_the_projects_framework = None
    test_test_cases_say_built = None
    test_a_project_with_no_framework_is_told_so_on_both_screens = None


if __name__ == "__main__":
    unittest.main()
