"""
NEW-183: the one Crawl health and locators screen (NEW-155) has one rule for its Locators tab: the tab reads with the
screen's own right (Discovery's view), so whoever opens the screen sees both tabs without an error; changing a locator
(Approve, Save, Revert) needs "Fix locators and assets", is disabled on the tab for anyone else and refused by the API.

Run (from agent/intelligence/tests):
    python -m unittest discover -s . -p test_health_locators_rights.py -v
"""

import unittest

import helpers  # the portal's modules on the path
from qeip import permissions
from test_built_tests import sync_playwright, two_project_portal

READS = ("/api/elements/locators", "/api/elements/proposals")      # what the Locators tab reads
WRITES = ("/api/elements/fixes", "/api/elements/fixes/revert")     # what changes a locator


def make_role(f, name, perms):
    status, body, _ = f.portal.call("/api/roles", "POST", {"name": name, "permissions": perms}, cookie=f.admin)
    assert status == 200, body
    return name.lower().replace(" ", "_")


class LocatorsTabRightsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._fixture = two_project_portal()
        cls.f = cls._fixture.__enter__()
        f = cls.f
        cls.reader = f.portal.user(f.admin, "rhea", "team-b", role=make_role(f, "Discovery reader", ["disc.view"]))
        cls.keeper = f.portal.user(f.admin, "kai", "team-b",
                                   role=make_role(f, "Locator keeper", ["disc.view", "build.assets"]))
        cls.builder = f.portal.user(f.admin, "bea", "team-b",
                                    role=make_role(f, "Builder only", ["build.view", "build.assets"]))

    @classmethod
    def tearDownClass(cls):
        cls._fixture.__exit__(None, None, None)

    def status(self, path, who, method="GET", body=None):
        return self.f.portal.call(path, method, body, cookie=who)[0]

    def test_one_rule_the_tab_reads_with_the_screens_right(self):
        screen = permissions.rule_for("GET", "/api/crawl-health/{app}")
        self.assertEqual(screen, "disc.view")
        self.assertEqual({p: permissions.rule_for("GET", p) for p in READS}, {p: screen for p in READS})
        self.assertEqual({p: permissions.rule_for("POST", p) for p in WRITES}, {p: "build.assets" for p in WRITES})

    def test_a_discovery_reader_reads_the_tab_and_may_not_change_a_locator(self):
        self.assertEqual(self.status("/api/crawl-health/shop", self.reader), 200)
        self.assertEqual(self.status("/api/elements/locators?app=shop", self.reader), 200)
        # misuse: the direct API calls that change a locator, without the right
        for path in WRITES:
            self.assertEqual(self.status(f"{path}?app=shop", self.reader, "POST", {"key": "x", "selector": "#a"}), 403,
                             path)
        for path in WRITES:        # with it, the request is the API's to judge (no such locator), not refused
            self.assertNotEqual(self.status(f"{path}?app=shop", self.keeper, "POST", {"key": "x", "selector": "#a"}),
                                403, path)

    def test_a_role_without_discoverys_view_reads_neither_tab(self):
        self.assertEqual(self.status("/api/crawl-health/shop", self.builder), 403)
        self.assertEqual(self.status("/api/elements/locators?app=shop", self.builder), 403)


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class LocatorsTabBrowserTests(unittest.TestCase):
    """Both roles open the screen and its Locators tab: no error; only the keeper may type and save a selector."""

    @classmethod
    def setUpClass(cls):
        cls._fixture = two_project_portal()
        cls.f = cls._fixture.__enter__()
        f = cls.f
        cls.reader = f.portal.user(f.admin, "rhea", "team-b", role=make_role(f, "Discovery reader", ["disc.view"]))
        cls.keeper = f.portal.user(f.admin, "kai", "team-b",
                                   role=make_role(f, "Locator keeper", ["disc.view", "build.assets"]))
        cls.pw_runner = sync_playwright().start()
        cls.browser = cls.pw_runner.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw_runner.stop()
        cls._fixture.__exit__(None, None, None)

    def open_tab(self, cookie):
        context = self.browser.new_context()
        self.addCleanup(context.close)
        name, _, value = cookie.partition("=")
        context.add_cookies([{"name": name, "value": value, "url": self.f.portal.base}])
        context.add_init_script("localStorage.setItem('qeip.app', 'shop')")
        page = context.new_page()
        failed = []
        page.on("response", lambda r: failed.append((r.status, r.url)) if "/api/" in r.url and r.status >= 400 else None)
        page.goto(f"{self.f.portal.base}/#/disc/health/locators")
        page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
        pane = page.locator('[data-pane="locators"]')
        pane.locator("h2, h3, .empty, table").first.wait_for(timeout=15000)
        return page, pane, failed

    def test_both_roles_open_the_tab_without_an_error(self):
        for who, cookie in (("reader", self.reader), ("keeper", self.keeper)):
            page, pane, failed = self.open_tab(cookie)
            self.assertEqual(pane.locator(".note.bad").count(), 0, (who, pane.inner_text()))
            self.assertEqual(failed, [], who)
            self.assertIn("Crawl health and locators", page.inner_text("#page h1"))


if __name__ == "__main__":
    unittest.main()
