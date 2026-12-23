"""UX-32: the Scenario Builder's page adds, edits and removes every kind of step with no framework (wait, checkpoint,
API call, database query) from the registry's palette, says what is wrong before it saves, keeps the run rules
(set-up / clean-up, tried again, wait until with its light check), and shows the same after a reload.

The page runs in a real browser against a temporary VALIQE server of its own (a free port, never a portal's) with a
temporary scenario folder.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_scenario_editor_kinds -v
"""
import json
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import helpers

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_e2e_playwright as pw  # noqa: E402  (a Playwright framework made in a temporary folder)

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover - the venv has it
    sync_playwright = None


def make_server(case, project):
    import urllib.request
    from qeip.api import Platform, register_routes
    from qeip.config import Paths
    from qeip.web import Router, make_server as serve
    platform = Platform(Paths(case.repo), start_threads=False)
    platform.settings.save({"scenario.project": str(project)})
    router = Router()
    register_routes(router, platform)
    server = serve(router, helpers.PLATFORM / "ui", port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    case.addCleanup(platform.close)
    case.addCleanup(server.server_close)
    case.addCleanup(server.shutdown)
    return f"http://127.0.0.1:{server.server_address[1]}", platform


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class EditorKinds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-kinds-ui-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        fw_root = pw.make_playwright(self.tmp)
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Pw": {"path": str(fw_root)}}}))
        for folder in ("Scenarios", "Test Data", "Results"):
            (self.tmp / folder).mkdir(exist_ok=True)
        repo = helpers.temp_repo()
        self.repo = repo.__enter__().repo
        self.addCleanup(repo.__exit__, None, None, None)
        self.base, _ = make_server(self, self.tmp)
        self.file = self.tmp / "Scenarios" / "Kinds.json"
        self.post("/api/e2e/scenarios", {"name": "Kinds"})

    def post(self, path, body):
        import urllib.request
        request = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request) as response:
            return json.loads(response.read())

    def open(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.goto(f"{self.base}/#/asb/scenario/Kinds/steps")
        page.wait_for_selector('[data-kindbox="wait"]', timeout=20000)
        return page

    def add(self, page, kind, fields=None, expect_error=None):
        box = page.locator(f'[data-kindbox="{kind}"]')
        if box.get_attribute("open") is None:
            box.locator("summary").click()
        for name, value in (fields or {}).items():
            field = box.locator(f'[data-f="{name}"]')
            if field.evaluate("e => e.tagName") == "SELECT":
                field.select_option(value)
            else:
                field.fill(str(value))
        before = page.locator(".scstep").count()
        box.locator("[data-addkind]").click()
        if not expect_error:
            page.wait_for_function("(n) => document.querySelectorAll('.scstep').length > n", arg=before)
        if expect_error:
            page.wait_for_function("(k) => { const e = document.querySelector(`[data-kindbox=\"${k}\"] [data-kerr]`); return e && !e.hidden && e.textContent; }", arg=kind)
            self.assertIn(expect_error, box.locator("[data-kerr]").inner_text())

    def saved(self):
        return json.loads(self.file.read_text(encoding="utf-8"))["steps"]

    def save(self, page):
        page.click("[data-save]")
        page.wait_for_function("() => document.querySelector('[data-save]').disabled")

    def test_every_kind_is_added_with_its_validation_saved_and_shown_again_after_a_reload(self):
        page = self.open()
        palette = page.locator("[data-kindpalette] [data-kindbox]")
        self.assertEqual([palette.nth(i).get_attribute("data-kindbox") for i in range(palette.count())],
                         ["checkpoint", "wait", "api", "database"], "the palette is the registry's")
        # what is wrong is said before anything is added
        self.add(page, "wait", {"seconds": "0"}, expect_error="above 0")
        self.add(page, "checkpoint", {"message": "", "within": "60"}, expect_error="give a value")
        self.add(page, "database", {"connection": "orders", "query": "delete from orders"}, expect_error=None)
        self.assertEqual(page.locator(".scstep").count(), 1, "a write is not a reading: the step is added with a word of caution, the run refuses it")
        self.assertIn("could write", page.locator("#toasts").inner_text())
        page.locator("[data-rm]").first.click()
        self.assertEqual(page.locator(".scstep").count(), 0)
        self.add(page, "wait", {"seconds": "5"})
        self.add(page, "checkpoint", {"message": "Release the order?", "within": "600", "on_timeout": "pass"})
        self.add(page, "api", {"method": "POST", "url": "http://127.0.0.1:9/orders", "status": "201", "keep": "OrderId = id"})
        self.add(page, "database", {"connection": "orders", "query": "select id from orders where ref = ?",
                                   "params": "{{api1.OrderId}}", "keep": "Id = id", "expect_rows": "1"})
        badges = [page.locator(".scstep .kindbadge").nth(i).inner_text() for i in range(page.locator(".scstep").count())]
        self.assertEqual(badges, ["wait", "checkpoint", "API call", "database query"])
        self.save(page)
        steps = self.saved()
        self.assertEqual([next(k for k in ("wait", "checkpoint", "api", "database") if k in s) for s in steps],
                         ["wait", "checkpoint", "api", "database"])
        self.assertEqual(steps[0]["wait"], 5)
        self.assertEqual(steps[1]["checkpoint"], {"message": "Release the order?", "within": 600, "on_timeout": "pass"})
        self.assertEqual((steps[2]["api"]["method"], steps[2]["api"]["status"], steps[2]["api"]["keep"]),
                         ("POST", [201], {"OrderId": "id"}))
        self.assertEqual(steps[3]["database"]["params"], ["{{api1.OrderId}}"])
        self.assertEqual(steps[3]["database"]["expect_rows"], 1)
        page.reload()
        page.wait_for_selector(".scstep", timeout=20000)
        again = [page.locator(".scstep .kindbadge").nth(i).inner_text() for i in range(page.locator(".scstep").count())]
        self.assertEqual(again, badges)
        self.assertIn("Waits 5 seconds", page.locator("[data-rules]").first.inner_text())

    def test_a_step_is_edited_with_messages_and_removed(self):
        page = self.open()
        self.add(page, "wait", {"seconds": "5"})
        self.add(page, "checkpoint", {"message": "OK?", "within": "60"})
        page.locator(".scstep").first.click()
        panel = page.locator("[data-kpanel]")
        field = panel.locator('[data-f="seconds"]')
        field.fill("0")
        field.dispatch_event("change")
        page.wait_for_function("() => { const e = document.querySelector('[data-kpanel] [data-kerr]'); return e && !e.hidden; }")
        self.assertIn("above 0", panel.locator("[data-kerr]").inner_text())
        field.fill("30")
        field.dispatch_event("change")
        page.wait_for_function("() => document.querySelector('.scstep [data-rules]').textContent.includes('30 seconds')")
        self.save(page)
        self.assertEqual(self.saved()[0]["wait"], 30)
        page.locator(".scstep").nth(1).click()
        panel = page.locator("[data-kpanel]")
        panel.locator("[data-ktitle]").fill("Manager OK")
        panel.locator("[data-ktitle]").dispatch_event("change")
        page.wait_for_function("() => document.querySelectorAll('.scstep b')[1].textContent === 'Manager OK'")
        self.save(page)
        self.assertEqual(self.saved()[1]["title"], "Manager OK")
        page.locator("[data-rm]").first.click()
        self.save(page)
        self.assertEqual([next(k for k in ("wait", "checkpoint") if k in s) for s in self.saved()], ["checkpoint"])

    def test_run_rules_with_a_wait_until_light_check_are_edited_and_kept(self):
        page = self.open()
        self.add(page, "api", {"url": "http://127.0.0.1:9/orders/1", "keep": "Status = status"})
        page.locator(".scstep").first.click()
        rules = page.locator("[data-rules-panel]")
        rules.locator("summary").first.click()
        rules.locator('[data-r="stage"]').select_option("cleanup")
        rules.locator('[data-r="retry-times"]').fill("2")
        rules.locator('[data-r="retry-times"]').dispatch_event("change")
        rules.locator('[data-r="until-on"]').check()
        rules.locator('[data-r="c-value"]').fill("{{api1.Status}}")
        rules.locator('[data-r="c-to"]').fill("Done")
        rules.locator('[data-r="within"]').fill("120")
        rules.locator('[data-r="every"]').fill("5")
        rules.locator("[data-r-check] summary").click()
        rules.locator('[data-f="url"]').fill("http://127.0.0.1:9/orders/1/status")
        rules.locator('[data-f="url"]').dispatch_event("change")
        page.wait_for_function("() => document.querySelector('.scstep [data-rules]').textContent.includes('until')")
        self.save(page)
        step = self.saved()[0]
        self.assertEqual((step["stage"], step["retry"]), ("cleanup", {"times": 2, "pause": 0}))
        self.assertEqual(step["until"]["condition"], {"value": "{{api1.Status}}", "is": "equals", "to": "Done"})
        self.assertEqual((step["until"]["within"], step["until"]["every"]), (120, 5))
        self.assertEqual(step["until"]["check"]["url"], "http://127.0.0.1:9/orders/1/status")
        page.reload()
        page.wait_for_selector(".scstep", timeout=20000)
        self.assertIn("Clean-up", page.locator("[data-rules]").first.inner_text())
        # a wrong value is said, and nothing is changed
        page.locator(".scstep").first.click()
        rules = page.locator("[data-rules-panel]")
        rules.locator('[data-r="within"]').fill("0")
        rules.locator('[data-r="within"]').dispatch_event("change")
        page.wait_for_function("() => { const e = document.querySelector('[data-rules-panel] [data-kerr]'); return e && !e.hidden; }")
        self.assertEqual(self.saved()[0]["until"]["within"], 120)

    def test_a_wait_has_no_retry_rules_and_an_environment_is_asked_only_where_it_is_used(self):
        page = self.open()
        self.add(page, "wait", {"seconds": "2"})
        page.locator(".scstep").first.click()
        self.assertEqual(page.locator('[data-r="retry-times"]').count(), 0)
        self.assertEqual(page.locator('[data-kpanel] [data-f="environment"]').count(), 0)
        self.add(page, "api", {"url": "http://127.0.0.1:9/x"})
        page.locator(".scstep").nth(1).click()
        self.assertEqual(page.locator('[data-kpanel] [data-f="environment"]').count(), 1)

    def test_a_kind_added_only_through_the_registry_is_on_the_page_with_its_own_form(self):
        from e2e import step_kinds

        def parse(value, where):
            if not isinstance(value, dict) or not value.get("text"):
                raise ValueError(f"{where}: a shout needs its text")
            return {"text": value["text"]}
        step_kinds.register(step_kinds.StepKind(
            name="shout", key="shout", label="Shout", noun="a shout", description="Says a text.",
            fields=[step_kinds.Field("text", "What to shout", required=True)], parse=parse, run=lambda *a: None,
            words=lambda s: f"Shout {s['text']}"))
        self.addCleanup(step_kinds.unregister, "shout")
        page = self.open()
        self.add(page, "shout", {}, expect_error="give a value")
        self.add(page, "shout", {"text": "hello"})
        self.assertEqual(page.locator(".scstep .kindbadge").first.inner_text(), "shout")
        self.assertEqual(page.locator(".scstep b").first.inner_text(), "Shout hello")
        self.save(page)
        self.assertEqual(self.saved()[0]["shout"], {"text": "hello"})


if __name__ == "__main__":
    unittest.main()
