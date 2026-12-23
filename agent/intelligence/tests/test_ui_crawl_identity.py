"""
NEW-326 in a real browser: the crawl form offers the application's sign-in identities by name to someone who may not
read the full identity details (the identity route answers 403, as it does for a Test engineer), and an application
whose crawl configuration cannot be read says so in plain words instead of offering only guest without a word.

Own throwaway server (temp repository, port 0). Skipped when Playwright is not installed.

Run (agent/intelligence/tests):
    python -m unittest test_ui_crawl_identity
"""

import re
import threading
import unittest

import helpers
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:          # pragma: no cover - the venv has it
    sync_playwright = None

UI = helpers.PLATFORM / "ui"
READY_TIMEOUT_MS = 15000


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class CrawlFormIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        helpers.write(cls.paths.crawl_configs / "broken.json", "{ not json")
        cls.p = Platform(cls.paths, start_threads=False)
        router = Router()
        register_routes(router, cls.p)
        cls.server = make_server(router, UI, port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/"
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._pw.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.p.close()
        cls._repo.__exit__(None, None, None)

    def test_the_form_offers_the_identities_without_the_secrets_route(self):
        context = self._browser.new_context()
        context.add_init_script("localStorage.setItem('qeip.app', 'demo'); localStorage.setItem('qeip.crawl.start', '1')")
        page = context.new_page()
        errors, asked = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def refused(route):                  # what a Test engineer gets from the full identity route
            asked.append(route.request.url)
            route.fulfill(status=403, json={"error": "forbidden"})
        page.route(re.compile(r".*/api/apps/[^/]+/identities.*"), refused)
        try:
            page.goto(f"{self.base}#/disc/crawl")
            page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=READY_TIMEOUT_MS)
            select = page.locator('#page [data-f="identity"]')
            expect(select.locator("option")).to_have_count(3)
            self.assertEqual(select.locator("option").all_text_contents(), ["guest", "buyer", "manual"])
            expect(page.locator("#page [data-ident-note]")).to_have_text("")

            page.locator('#page [data-f="app"]').select_option("broken")
            expect(select.locator("option")).to_have_count(1)
            note = page.locator("#page [data-ident-note]")
            expect(note).to_contain_text("The sign-in identities of broken could not be read")
            self.assertNotIn("json", note.inner_text().lower(), "plain words, not the file or the error text")

            page.locator('#page [data-f="app"]').select_option("demo")
            expect(select.locator("option")).to_have_count(3)
            expect(note).to_have_text("")
            self.assertEqual(asked, [], "the form never asks the route that needs the sign-in secrets permission")
            self.assertEqual(errors, [], "no script error")
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
