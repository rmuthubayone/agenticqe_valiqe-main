"""The shared settings form (SET-C, SET-D, DEC-22) in a real browser: its groups expand and collapse, a list at the
top jumps to each, "changed from default" filters with a count, Save still sees changes in a collapsed group, a field
with a live list is a select, and a time of day names the server's zone. Skipped without Playwright.

Run (agent/intelligence/tests):
    python -m unittest test_form_groups -v
"""
import functools
import http.server
import threading
import unittest
from pathlib import Path

UI = Path(__file__).resolve().parents[1] / "ui"

PAGE = """<!doctype html><title>t</title><div id="root"></div><div id="sched"></div><script type="module">
import { renderForm } from "/js/forms.js";
import { access } from "/js/ui.js";
import { scheduleTable } from "/js/views/schedules.js";
access.zone = { name: "TST", offset: "+05:30", label: "TST (UTC+05:30)" };
const fields = [
  {key: "a.one", label: "One", type: "int", default: 5, group: "First"},
  {key: "a.two", label: "Two", type: "str", default: "x", group: "First"},
  {key: "b.app", label: "Application", type: "str", default: "", group: "Second", choices_from: "apps"},
  {key: "b.env", label: "Environment", type: "str", default: "default", group: "Second", choices_from: "environments", env_of: "b.app"},
  {key: "b.time", label: "Backup time", type: "str", default: "02:00", group: "Second", clock: true},
  {key: "c.model", label: "Model", type: "str", default: "m1", group: "Third", choices_from: "models"},
];
const lists = { apps: ["shop", "depot"], environments: { shop: ["default", "staging"], depot: ["default", "uat"] }, models: ["m1", "m2"] };
window.form = renderForm(document.getElementById("root"), fields, {"a.one": 9, "a.two": null, "b.app": null, "b.env": null, "b.time": null, "c.model": null}, { lists, id: "t" });
scheduleTable(document.getElementById("sched"), { schedules: [{ name: "n", kind: "run", time: "03:00", enabled: true, app: "shop", last_fired: "2026-11-26 03:00" }], days: ["Mon"] },
  { apps: ["shop", "depot"], lists, save: async (items) => { window.saved = items; } });
window.ready = true;
</script>"""

VISIBLE = "[...document.querySelectorAll('.field')].filter(f => f.checkVisibility()).map(f => f.dataset.key)"
OPTIONS = "[...document.querySelectorAll(\"%s option\")].map(o => o.textContent)"


class FormGroups(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
            cls.pw = sync_playwright().start()
            cls.browser = cls.pw.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"Playwright with Chromium is not available: {exc}")
        (UI / "_form_groups.html").write_text(PAGE, encoding="utf-8")
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(UI))
        handler.log_message = lambda *a, **k: None
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()
            (UI / "_form_groups.html").unlink(missing_ok=True)
        if hasattr(cls, "browser"):
            cls.browser.close()
            cls.pw.stop()

    def open(self):
        page = self.browser.new_page()
        page.goto(f"http://127.0.0.1:{self.server.server_address[1]}/_form_groups.html")
        page.wait_for_function("window.ready === true")
        return page

    def test_groups_expand_collapse_jump_and_filter_changed_from_default(self):
        page = self.open()
        is_open = lambda name: page.evaluate(f"document.querySelector('details[data-group=\"{name}\"]').open")
        self.assertEqual([is_open(n) for n in ("First", "Second", "Third")], [True, False, False], "the first group is open")
        self.assertEqual(page.inner_text("[data-changedcount]"), "1", "one setting (a.one = 9) differs from its default 5")
        page.click("[data-jump=Third]")
        self.assertTrue(is_open("Third"), "a jump opens its group")
        page.click("[data-collapseall]")
        self.assertEqual([is_open(n) for n in ("First", "Second", "Third")], [False, False, False])
        # Save keeps working across collapsed groups: a change made in a group that is then collapsed is still sent
        page.click("[data-expandall]")
        page.select_option("[data-key='c.model'] select", "m2")
        page.click("[data-collapseall]")
        self.assertEqual(page.evaluate("window.form.changes()"), {"c.model": "m2"})
        self.assertEqual(page.inner_text("[data-changedcount]"), "2")
        # the filter shows only what differs, and the groups that have such a setting open
        page.check("[data-onlychanged]")
        self.assertEqual(page.evaluate(VISIBLE), ["a.one", "c.model"])
        self.assertFalse(page.evaluate("document.querySelector('details[data-group=Second]').checkVisibility()"))
        page.uncheck("[data-onlychanged]")
        self.assertEqual(len(page.evaluate(VISIBLE)), 3, "First (2 fields) and Third (1) are open, Second is still collapsed")
        page.click("[data-expandall]")
        self.assertEqual(len(page.evaluate(VISIBLE)), 6)
        page.close()

    def test_a_field_with_a_live_list_is_a_select_and_the_environment_follows_the_application(self):
        page = self.open()
        page.click("[data-expandall]")
        self.assertEqual(page.evaluate(OPTIONS % "[data-key='c.model']")[1:], ["m1", "m2"])
        self.assertEqual(page.evaluate(OPTIONS % "[data-key='b.env']")[1:], ["default", "staging", "uat"],
                         "no application chosen: every application's environments")
        page.select_option("[data-key='b.app'] select", "depot")
        self.assertEqual(page.evaluate(OPTIONS % "[data-key='b.env']")[1:], ["default", "uat"], "the application's own")
        page.select_option("[data-key='b.env'] select", "uat")
        self.assertEqual(page.evaluate("window.form.changes()"), {"b.app": "depot", "b.env": "uat"})
        page.close()

    def test_a_time_of_day_and_the_schedule_editor_name_the_servers_zone(self):
        page = self.open()
        page.click("[data-expandall]")
        self.assertIn("TST (UTC+05:30)", page.inner_text("[data-key='b.time'] .lab"))
        self.assertGreaterEqual(page.inner_text("#sched").count("TST (UTC+05:30)"), 3, "the note, When and Last run")
        self.assertIn("TST (UTC+05:30)", page.get_attribute("#sched [data-s=time]", "title"))
        # the schedule's environment is a select fed by the live list, following the row's application
        self.assertEqual(page.evaluate(OPTIONS % "#sched [data-s=env]"), ["default", "default", "staging"])
        page.select_option("#sched [data-s=app]", "depot")
        self.assertEqual(page.evaluate(OPTIONS % "#sched [data-s=env]"), ["default", "default", "uat"])
        page.close()


if __name__ == "__main__":
    unittest.main()
