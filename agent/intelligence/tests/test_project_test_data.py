"""
NEW-160 / NEW-162: Test data reads and writes only the request's project's files - its chosen framework's common data
(Test Data/Common Test Data) and each test's data in its application's folder (Apps/<app>/Data/<test>.xlsx) - through
the shared answer of where a test is built (qeip/built_tests.py). Per test lists the project's built tests with their
own data, "Only built" ticked as before.

Run (from agent/intelligence/tests):
    python -m unittest discover -s . -p test_project_test_data.py -v
"""

import unittest

import helpers  # the portal's modules on the path
import test_built_tests
from qeip.testdata import read_sheet
from test_built_tests import two_project_portal


class ProjectTestDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._fixture = two_project_portal()
        cls.f = cls._fixture.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._fixture.__exit__(None, None, None)

    def call(self, path, who, method="GET", body=None, status=200):
        got, out, _ = self.f.portal.call(path, method, body, cookie=who)
        self.assertEqual(got, status, (path, out))
        return out

    def store(self, root):
        return read_sheet(root / "Test Data" / "Common Test Data.json")[0]["Store"]

    def test_each_project_sees_and_saves_only_its_own_common_data(self):
        team_b, team_r = self.call("/api/testdata-common", self.f.bob), self.call("/api/testdata-common", self.f.dan)
        self.assertEqual((team_b["rows"][0]["Store"], team_r["rows"][0]["Store"]), ("North", "South"))
        self.assertIn("pw", team_b["data_file"].replace("\\", "/").split("/"))
        self.call("/api/testdata-common", self.f.bob, "PUT",
                  {"rows": [{"from": 0, "cells": {"Store": "East"}}], "version": team_b["version"]})
        self.assertEqual((self.store(self.f.pw), self.store(self.f.rb)), ("East", "South"), "Team R's file untouched")
        self.call("/api/testdata-common", self.f.dan, "PUT",
                  {"rows": [{"from": 0, "cells": {"Store": "West"}}], "version": team_r["version"]})
        self.assertEqual((self.store(self.f.pw), self.store(self.f.rb)), ("East", "West"))
        self.call("/api/testdata-common", self.f.bob, "PUT", {"rows": [{"from": 0, "cells": {"Store": "North"}}]})
        self.call("/api/testdata-common", self.f.dan, "PUT", {"rows": [{"from": 0, "cells": {"Store": "South"}}]})

    def test_a_project_with_no_framework_reads_no_ones_common_data(self):
        out = self.call("/api/testdata-common", self.f.nina)
        self.assertEqual((out["format"], out["rows"]), (None, []), "never another project's file")
        self.call("/api/testdata-common", self.f.nina, "PUT", {"rows": [{"from": 0, "cells": {"Store": "X"}}]}, status=400)
        self.assertEqual((self.store(self.f.pw), self.store(self.f.rb)), ("North", "South"))

    def test_per_test_lists_the_projects_built_tests_with_their_own_data(self):
        rows = {r["name"]: r for r in self.call("/api/testdata-list?app=shop", self.f.bob)}
        self.assertEqual((rows["t2"]["built"], rows["t2"]["rows"], rows["t2"]["format"]), (True, 1, "sheet"))
        self.assertFalse(rows["t3"]["built"], "t3's data is in Team R's framework")
        values = self.call("/api/testdata/t2/values", self.f.bob)
        self.assertTrue(values["data_file"].replace("\\", "/").endswith("pw/Apps/shop/Data/t2.xlsx"), values["data_file"])
        self.assertEqual(values["rows"][0]["Search"], "boots")
        rows = {r["name"]: r for r in self.call("/api/testdata-list?app=shop", self.f.dan)}
        self.assertEqual((rows["t2"]["built"], rows["t3"]["built"]), (False, True))

    def test_another_projects_test_or_application_gets_nothing(self):
        # misuse: Team B names the Default project's test t1 and application demo, by every way in
        for method, path in (("GET", "/api/testdata/t1/values"), ("PUT", "/api/testdata/t1/values"),
                             ("POST", "/api/testdata/t1/sync"), ("GET", "/api/testdata-list?app=demo")):
            status = self.f.portal.call(path, method, {"rows": [], "to": "excel"} if method != "GET" else None,
                                        cookie=self.f.bob)[0]
            self.assertIn(status, (403, 404), (method, path))
        # Team N shares the application but not a framework: its tests' data is nobody's file
        out = self.call("/api/testdata/t2/values", self.f.nina)
        self.assertIsNone(out["data_file"])

    def test_the_builds_per_test_data_view_reads_the_projects_framework_only(self):
        """NEW-182: GET /api/testdata/<test> (data file, values, decisions) reads the test's data in the request's
        project's framework, never the installation's publish folder."""
        from qeip.pipeline_files import published_dirs
        planted = published_dirs(self.f.paths)["data"] / "t2.json"
        helpers.write(planted, {"LEAK": "the installation's"})
        try:
            out = self.call("/api/testdata/t2", self.f.bob)
            self.assertTrue(out["data_file"].replace("\\", "/").endswith("pw/Apps/shop/Data/t2.xlsx"), out)
            self.assertNotIn("no_framework", out)
            out = self.call("/api/testdata/t3", self.f.dan)
            self.assertTrue(out["data_file"].replace("\\", "/").endswith("rb/Apps/shop/Data/t3.json"), out)
            self.assertEqual(out["values"]["Data"][0]["Search"], "hats")
            # a project with no framework chosen has no data file and says so
            out = self.call("/api/testdata/t2", self.f.nina)
            self.assertEqual((out["data_file"], out["values"]), (None, None), out)
            self.assertIn("No framework is chosen for this project", out["no_framework"])
            # misuse: another project's test, through Team B
            self.assertIn(self.f.portal.call("/api/testdata/t1", "GET", None, cookie=self.f.bob)[0], (403, 404))
        finally:
            planted.unlink()

    def test_a_page_resource_is_the_projects_frameworks_never_the_installations(self):
        """NEW-182: the locator screens' page resource (Elements.resource_file) is in the request's project's
        framework: a Playwright framework keeps none (its locator files), and with no framework there is none."""
        from qeip.auth import PROJECT
        elements = self.f.p.elements

        def as_project(pid, read):
            mark = PROJECT.set(pid)
            try:
                return read()
            finally:
                PROJECT.reset(mark)
        self.assertIsNone(as_project("team-b", lambda: elements.resource_file("Shop")), "Playwright: locator files")
        self.assertEqual(as_project("team-n", lambda: (elements.resource_file("Shop"), elements._root())), (None, None))
        with self.assertRaises(ValueError) as said:          # no framework: the plain message, no folder looked at
            as_project("team-n", lambda: elements._place({"page": "Shop", "name": "Save", "selector": "#s"}))
        self.assertIn("No framework is chosen", str(said.exception))
        file = as_project("team-r", lambda: elements.resource_file("Shop"))
        self.assertEqual(file.name, "Shop.resource")
        self.assertTrue(str(file).startswith((str(self.f.rb), str(self.f.paths.output))), file)


class PerTestBrowserTests(test_built_tests.ProjectScreensBrowserTests):
    """Test data > Per test lists the project's built test with "Only built" ticked (NEW-162)."""

    def test_per_test_lists_the_built_test(self):
        page = self.page_as(self.f.bob, "build/data")
        page.wait_for_selector("a[href='#/build/data/t2']", timeout=15000)
        self.assertTrue(page.is_checked("[data-built]"), "Only built stays ticked by default")
        self.assertEqual(page.locator("a[href='#/build/data/t3']").count(), 0, "t3 is not built in Team B's framework")

    # the inherited screens are tested in test_built_tests
    test_the_portfolio_shows_the_tests_built_in_the_projects_framework = None
    test_test_cases_say_built = None
    test_a_project_with_no_framework_is_told_so_on_both_screens = None


if __name__ == "__main__":
    unittest.main()
