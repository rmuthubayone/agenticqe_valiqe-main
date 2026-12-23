r"""
NEW-164: the Test cases list has no Review column (UI or API rows), nobody can mark an API case reviewed, and "Build API
tests" lists the cases the AI flagged with problems (NEEDS_REVIEW) as left out, with their problems, while the others
are built. In a real browser on a throwaway portal, loopback only; the build request is caught in the browser, so no job
is started. Skipped when Playwright is not installed.

Run (repo root):
    .venv\Scripts\python.exe -m unittest discover -s agent\intelligence\tests -p test_api_review_column_gone.py -v
"""

import json
import unittest
from pathlib import Path

import helpers
from test_page_scans import make_repo
from test_testcases import with_pipeline_code
import test_ui_flows
from test_ui_flows import _BrowserCase, expect, sync_playwright

OPENAPI = {"openapi": "3.0.0", "info": {"title": "t", "version": "1"}, "servers": [{"url": "/api/v1"}],
           "paths": {"/orders": {"get": {"summary": "List", "responses": {"200": {"description": "ok"}}}}}}
PROBLEMS = ["step 1: the path /nosuch is not in the API description", "step 2: no expected status"]


def api_case(name, status, problems=()):
    return {"name": name, "type": "API", "status": status, "problems": list(problems),
            "steps": [{"step": 1, "description": "List.", "request": {"method": "GET", "path": "/orders"},
                       "expect": {"status": 200}}]}


def setUpModule():
    test_ui_flows.setUpModule()


def tearDownModule():
    test_ui_flows.tearDownModule()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class NoReviewColumn(_BrowserCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        with_pipeline_code(cls.paths)
        ws = cls.paths.repo / "ws"
        helpers.write(ws / "shop" / "Resources" / "Common.resource", "*** Keywords ***\nShop Step\n    No Operation\n")
        helpers.write(ws / "shop" / "Tests" / "Cart.robot", "*** Test Cases ***\nPasses\n    No Operation\n")
        helpers.write(Path(cls.paths.workspace) / "input" / "api" / "openapi.json", OPENAPI)
        cases = Path(cls.paths.workspace) / "input" / "test_cases" / "api" / "demo" / "orders"
        helpers.write(cases / "List_orders.json", api_case("List orders", "READY"))
        helpers.write(cases / "Kept_case.json", api_case("Kept case", "REVIEWED"))
        helpers.write(cases / "Odd_case.json", api_case("Odd case", "NEEDS_REVIEW", PROBLEMS))
        cls.start_server()
        cls.p.settings.save({"frameworks.workspace": "ws"})
        cls.p.frameworks.apply_active()
        cls.p.frameworks.activate("shop")
        cls.p.apps.save_config("demo", {"api.openapi": "api/openapi.json"})
        cls.p.apps.save_environments("demo", [
            {"name": "default"},
            {"name": "qa", "start_url": "https://qa.demo.example.com/", "api_url": "http://127.0.0.1:9/api/v1", "api_writes": True}])

    def headers(self):
        table = self.page.locator("[data-table] table").first
        expect(table).to_be_visible()
        return [h.strip() for h in table.locator("th").all_inner_texts()]

    def test_the_list_has_no_review_column_and_no_button_for_ui_or_api_rows(self):
        self.open("#/build/cases")
        headers = self.headers()
        self.assertNotIn("Review", headers)
        self.assertIn("Needs fixing", headers)
        rows = self.page.locator("[data-table] tbody tr")
        self.assertEqual(rows.count(), 4, "one UI case and three API cases")
        self.assertEqual(self.page.locator("[data-review]").count(), 0, "no Mark reviewed button")
        text = self.page.locator("[data-table]").inner_text()
        for gone in ("Mark reviewed", "Take mark off", "NEEDS REVIEW", "NOT REVIEWED"):
            self.assertNotIn(gone, text)
        self.assertIn("2 problems", text, "the flagged case's problems are shown in Needs fixing")
        self.no_script_errors()

    def test_generate_dialog_does_not_tell_anyone_to_mark_cases_reviewed(self):
        self.open("#/build/cases")
        self.page.locator("[data-gen-api]").click()
        dialog = self.page.locator("dialog, .dialog, [role=dialog]").last
        expect(dialog).to_be_visible()
        self.assertNotIn("mark reviewed", dialog.inner_text().lower())
        self.assertNotIn("not marked reviewed", dialog.inner_text().lower())
        self.no_script_errors()

    def test_build_api_tests_lists_the_case_left_out_with_its_problems_and_builds_the_others(self):
        sent = []

        def handle(route, request):
            sent.append(json.loads(request.post_data or "{}"))
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"job_id": "j1"}))

        self.page.route("**/api/api-tests/demo/build", handle)
        self.open("#/build/cases")
        self.page.locator("[data-build-api]").click()
        left = self.page.locator("[data-left-out]")
        expect(left).to_be_visible()
        self.assertEqual(self.page.locator("[data-left-out-case]").count(), 1, "only the flagged case is left out")
        item = self.page.locator("[data-left-out-case]").first.inner_text()
        self.assertIn("Odd case", item)
        for problem in PROBLEMS:
            self.assertIn(problem, item)
        self.assertNotIn("Kept case", left.inner_text(), "a case already marked REVIEWED is built as before")
        self.assertIn("2 of 3 API test cases are built", self.page.locator("dialog, .dialog, [role=dialog]").last.inner_text())
        self.page.locator("[data-go]").click()
        self.page.wait_for_timeout(300)
        self.assertEqual(sorted(sent[0]), ["discard_edits", "env"], "the request names an environment and the edits switch only")
        self.assertEqual(len(sent), 1,
                         "the request names an environment and the edits switch only: no way to force a case in")
        self.no_script_errors()

    def test_the_review_route_is_gone(self):
        self.page.goto(self.base)
        for method in ("POST", "PUT"):
            status = self.page.evaluate(
                "async (m) => (await fetch('/api/api-cases/demo/review', {method: m, headers: {'Content-Type': 'application/json'},"
                " body: JSON.stringify({case: 'orders/Odd_case.json', reviewed: true})})).status", method)
            self.assertIn(status, (404, 405))
        data = json.loads((Path(self.paths.workspace) / "input" / "test_cases" / "api" / "demo" / "orders" / "Odd_case.json").read_text())
        self.assertEqual(data["status"], "NEEDS_REVIEW", "nothing was changed")


if __name__ == "__main__":
    unittest.main()
