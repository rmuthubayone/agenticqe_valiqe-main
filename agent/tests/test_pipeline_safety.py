"""
Safety of the crawler and the publisher on shared applications (review findings SEC-04, 05, 07, 14, 15, 16, 24, 29):
a pop-up's OK is never clicked on a dialog that is not a consent banner; a form's unnamed submit control is not
acted on; calls that may change data are listed in the page report; known secrets are hidden in every form and
in what scans taken outside a crawl and the log write; a data sheet the publisher no longer writes is moved aside,
never deleted; secrets are read with logging off and kept out of the data record; private values never reach the
naming model.

The browser tests open local HTML only (set_content and routed requests): no site is contacted.
"""

import json
import re
import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock
from http import server as http_server
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawler  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
import page_names  # noqa: E402
import publish_engine as pe  # noqa: E402
import secret_values  # noqa: E402

TEMPLATE = Path(__file__).resolve().parents[1] / "crawl_configs" / "templates" / "new_application.json"


class Secrets(unittest.TestCase):

    def setUp(self):
        self.saved = dict(secret_values.SECRETS)
        secret_values.SECRETS.clear()

    def tearDown(self):
        secret_values.SECRETS.clear()
        secret_values.SECRETS.update(self.saved)


# ---------------------------------------------------------------
# SEC-05: the pop-up closer
# ---------------------------------------------------------------

def _browser_or_skip(test):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        test.skipTest("Playwright is not installed")
    playwright = sync_playwright().start()
    try:
        browser = playwright.chromium.launch(headless=True)
    except Exception as error:
        playwright.stop()
        test.skipTest(f"no Chromium: {error}")
    return playwright, browser


DIALOG = """<html><body><main><h1>Orders</h1><p>Order list</p></main>
<div role="dialog" aria-modal="true" style="position:fixed;inset:20%;background:#fff">
  <p>{text}</p>{buttons}</div></body></html>"""


class PopupCloser(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.playwright, cls.browser = _browser_or_skip(cls)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def control(self, text, buttons):
        page = self.browser.new_page()
        try:
            page.set_content(DIALOG.format(text=text, buttons="".join(f"<button>{b}</button>" for b in buttons)))
            found = page.evaluate(crawler._POPUP_SCRIPT, {"words": crawler._popup_words({})})
            return (found or {}).get("control")
        finally:
            page.close()

    def test_ok_on_a_confirmation_is_never_chosen_cancel_is(self):
        self.assertEqual(self.control("Delete this order?", ["OK", "Cancel"]), "cancel")

    def test_accept_on_a_dialog_that_is_not_about_consent_is_never_chosen(self):
        self.assertIsNone(self.control("Approve the booking?", ["Accept"]))

    def test_a_consent_banner_is_still_accepted(self):
        self.assertEqual(self.control("We use cookies to improve your visit.", ["OK"]), "ok")

    def test_not_now_closes_a_promotion(self):
        self.assertEqual(self.control("Ten percent off today", ["Subscribe", "Not now"]), "not now")

    # SEC-85: a close word is a close control only as the whole label; consent is read from what names the popup.

    def popup(self, body):
        """The popup script's answer on a page with this dialog body."""
        page = self.browser.new_page()
        try:
            page.set_content(DIALOG.format(text="", buttons=body))
            return page.evaluate(crawler._POPUP_SCRIPT, {"words": crawler._popup_words({})}) or {}
        finally:
            page.close()

    def test_a_label_that_only_starts_with_a_close_word_is_never_a_close_control(self):
        for label in ("Cancel order", "Cancel booking", "Close account", "Skip verification", "Dismiss alert"):
            with self.subTest(label):
                self.assertIsNone(self.control(f"{label}?", [label]))

    def test_a_close_class_counts_only_on_an_icon_only_control(self):
        found = self.popup('<button class="btn-close-account">Close account</button>'
                           '<button id="dismiss-request">Withdraw request</button>')
        self.assertIsNone(found.get("control"))
        self.assertEqual(self.popup('<button class="btn-close"></button>').get("control"), "btn-close")
        self.assertEqual(self.popup('<button class="close">&times;</button>').get("control"), "×")

    def test_a_whole_close_label_or_an_x_is_still_chosen(self):
        self.assertEqual(self.control("Cancel this order?", ["Cancel order", "Cancel"]), "cancel")
        self.assertEqual(self.control("News", ["Close"]), "close")
        self.assertEqual(self.control("News", ["×"]), "×")
        self.assertEqual(self.popup('<button aria-label="Close"><svg width="9" height="9"></svg></button>')
                         .get("control"), "close")

    def test_a_consent_banner_named_by_its_heading_or_label_is_accepted(self):
        self.assertEqual(self.popup("<h2>Your privacy choices</h2><p>We and our partners store data.</p>"
                                    "<button>Allow all</button>").get("control"), "allow all")
        page = self.browser.new_page()
        try:
            page.set_content('<html><body><main><h1>Home</h1></main><div role="region" aria-label="Cookie banner" '
                             'style="position:fixed;bottom:0;left:0;right:0;height:60px;background:#fff">'
                             '<p>We store data on your device.</p><button>Accept</button></div></body></html>')
            found = page.evaluate(crawler._POPUP_SCRIPT, {"words": crawler._popup_words({})})
            self.assertEqual((found["control"], found["consent"]), ("accept", True))
        finally:
            page.close()

    def test_allow_on_a_sign_in_dialog_with_a_cookie_footer_is_never_chosen(self):
        found = self.popup("<h2>Share your account data with this app?</h2><p>It will read your profile.</p>"
                           "<button>Allow</button><button>Agree</button>"
                           "<small>This site uses cookies. Cookie policy.</small>")
        self.assertEqual((found.get("control"), found.get("consent")), (None, False))
        page = self.browser.new_page()
        try:   # the same through the closer: nothing is allowed; Escape is all it tries
            page.set_content(DIALOG.format(text="Share your account data with this app?", buttons=(
                "<button onclick=\"document.title='allowed'\">Allow</button>"
                "<small>This site uses cookies and consent tools.</small>")))
            crawler.dismiss_popups(page, {}, timeout_ms=1000)
            self.assertNotEqual(page.title(), "allowed")
        finally:
            page.close()


class PopupCloserActs(unittest.TestCase):
    """SEC-85: the closer clicks only a real close control, and sends no call that may change data."""

    @classmethod
    def setUpClass(cls):
        cls.playwright, cls.browser = _browser_or_skip(cls)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def open(self, buttons):
        reached = []

        def server(route):
            reached.append((route.request.method, route.request.url.split("?")[0]))
            if route.request.resource_type == "document":
                route.fulfill(status=200, content_type="text/html", body=DIALOG.format(
                    text="Your order is ready.", buttons=buttons))
            else:
                route.fulfill(status=200, content_type="application/json", body="{}")

        context = self.browser.new_context()
        self.addCleanup(context.close)
        context.route("**/*", server)
        page = context.new_page()
        page.goto("http://app.test/orders")
        reached.clear()
        return page, reached

    def test_a_cancel_order_dialog_is_left_alone(self):
        page, reached = self.open("<button onclick=\"fetch('/api/orders/7/cancel', {method: 'POST'});"
                                  " document.title='cancelled'\">Cancel order</button>")
        closed = crawler.dismiss_popups(page, {}, timeout_ms=1000)
        self.assertNotEqual(page.title(), "cancelled")
        self.assertNotIn("POST", [m for m, _ in reached])
        self.assertNotIn("cancel order", [c["control"] for c in closed])

    def test_an_x_or_close_still_closes_the_dialog(self):
        for button in ('<button class="close" onclick="this.parentNode.remove()">&times;</button>',
                       '<button onclick="this.parentNode.remove()">Close</button>'):
            with self.subTest(button):
                page, _ = self.open(button)
                closed = crawler.dismiss_popups(page, {}, timeout_ms=1000)
                self.assertEqual(len(closed), 1, closed)
                self.assertEqual(page.locator("[role=dialog]").count(), 0)

    def test_a_call_that_may_change_data_is_not_sent_while_a_popup_is_closed(self):
        page, reached = self.open("<button onclick=\"fetch('/api/notices/seen', {method: 'POST'}).catch(() => {});"
                                  " fetch('/api/notices'); this.parentNode.remove()\">Close</button>")
        closed = crawler.dismiss_popups(page, {}, timeout_ms=1000)
        page.wait_for_timeout(200)
        self.assertEqual([c["control"] for c in closed], ["close"])
        self.assertIn(("GET", "http://app.test/api/notices"), reached, "reads still reach the server")
        self.assertNotIn("POST", [m for m, _ in reached], reached)


# ---------------------------------------------------------------
# SEC-04: deny phrases, unnamed submits, write calls
# ---------------------------------------------------------------

def _element(tag, name="", form=True, **attributes):
    element = {"tag": tag, "attributes": attributes, "accessibleName": name}
    if form:
        element["form"] = {"tag": "form"}
    return element


class ReadOnlyCrawl(unittest.TestCase):

    def test_an_icon_only_submit_in_a_form_is_denied(self):
        self.assertEqual(crawler._denied(_element("button"), {}), crawler.UNNAMED_SUBMIT)
        self.assertEqual(crawler._denied(_element("input", type="submit"), {}), crawler.UNNAMED_SUBMIT)
        self.assertEqual(crawler._denied(_element("button", type="submit"), {}), crawler.UNNAMED_SUBMIT)

    def test_named_controls_and_plain_buttons_are_not_denied_for_it(self):
        self.assertIsNone(crawler._denied(_element("button", name="Search"), {}))
        self.assertIsNone(crawler._denied(_element("button", type="button"), {}), "a plain button sends nothing")
        self.assertIsNone(crawler._denied(_element("button", form=False), {}), "outside a form")

    def test_the_decision_names_it(self):
        scan = {"elements": [{"key": "k1", "element": {**_element("button"), "selectors": [
            {"selector": "#go", "unique": True, "kind": "id"}]}}]}
        decisions = [d for _, d in crawler.candidate_actions(scan, {"allowed_domains": ["x"]}, "http://x/")]
        self.assertEqual(decisions, ["skip:denied (unnamed submit)"])

    def test_a_new_application_starts_read_only(self):
        deny = json.loads(TEMPLATE.read_text(encoding="utf-8"))["deny_actions"]
        for phrase in ("save", "submit", "confirm", "approve", "reject", "transfer", "send", "create", "update",
                       "apply", "purchase", "buy now", "checkout", "cancel order", "close account", "reset",
                       "delete", "pay now"):
            self.assertIn(phrase, deny)
        self.assertNotIn("pay", deny, "pay alone would block Payment and PayPal")


class WriteCalls(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.playwright, cls.browser = _browser_or_skip(cls)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def test_calls_that_may_change_data_are_recorded_reads_are_not(self):
        context = self.browser.new_context()
        context.route("**/*", lambda route: route.fulfill(status=200, body="{}", content_type="application/json"))
        page = context.new_page()
        try:
            page.goto("http://app.test/orders")
            with crawler.ActivityWatch(page) as watch:
                page.evaluate("""async () => {
                    await fetch('/api/orders?id=7', {method: 'GET'});
                    await fetch('/api/orders/7?token=abc', {method: 'DELETE'});
                    await fetch('/api/cart', {method: 'POST', body: '{}'});
                }""")
            self.assertEqual(watch.write_requests, [{"method": "DELETE", "url": "http://app.test/api/orders/7"},
                                                    {"method": "POST", "url": "http://app.test/api/cart"}])
        finally:
            context.close()

    def explore_a_write_button(self, **allow):
        """A local page whose button reads a list, then posts a change: what reached the server, and the transition."""
        from page_scanner import scan_page

        reached = []

        def server(route):
            reached.append((route.request.method, route.request.url.split("?")[0]))
            if route.request.resource_type == "document":
                route.fulfill(status=200, content_type="text/html", body="""<html><body><h1>Records</h1>
                    <button id="archive" type="button" onclick="(async () => {
                        await fetch('/api/records', {method: 'GET'});
                        await fetch('/api/records/7/archive', {method: 'POST', body: '{}'}).catch(() => {});
                        document.querySelector('h1').textContent = 'Done';
                    })()">Archive</button></body></html>""")
            else:
                route.fulfill(status=200, content_type="application/json", body="{}")

        context = self.browser.new_context()
        context.route("**/*", server)
        page = context.new_page()
        try:
            page.goto("http://app.test/records")
            scan = lambda p: scan_page(p, page_name="records", build="test")
            before = scan(page)
            reached.clear()
            _, transition = crawler.act(page, before, {"type": "click", "target": {"css": "#archive"}}, scan,
                                        options={"action_timeout_ms": 3000, "precheck_ms": 0}, **allow)
            return reached, transition
        finally:
            context.close()

    def test_exploring_does_not_send_a_write_call_by_default(self):
        reached, transition = self.explore_a_write_button()
        self.assertIn(("GET", "http://app.test/api/records"), reached, "reads still reach the server")
        self.assertNotIn("POST", [method for method, _ in reached], reached)
        self.assertEqual(transition["write_requests"],
                         [{"method": "POST", "url": "http://app.test/api/records/7/archive", "blocked": True}])

    def test_a_config_that_allows_writes_sends_them(self):
        reached, transition = self.explore_a_write_button(allow_writes=True)
        self.assertIn(("POST", "http://app.test/api/records/7/archive"), reached)
        self.assertEqual(transition["write_requests"], [{"method": "POST", "url": "http://app.test/api/records/7/archive"}])

    def test_the_page_crawl_takes_the_choice_from_its_config(self):
        out = tempfile.mkdtemp()
        try:
            config = {"app": "app", "start_url": "http://app.test/"}
            self.assertFalse(crawler.PageCrawl(None, config, {"name": "records"}, out).allow_writes)
            self.assertTrue(crawler.PageCrawl(None, {**config, "allow_write_requests": True},
                                              {"name": "records"}, out).allow_writes)
            self.assertFalse(crawler.PageCrawl(None, {**config, "allow_write_requests": True},
                                               {"name": "records", "allow_write_requests": False}, out).allow_writes)
        finally:
            shutil.rmtree(out, ignore_errors=True)


# ---------------------------------------------------------------
# SEC-68: writes blocked on the whole browser context
# ---------------------------------------------------------------

GUARD_PAGES = {
    "/start.html": """<html><body><h1>Start</h1>
        <button id="tab" onclick="window.open('/tab.html')">Open</button>
        <button id="late" onclick="setTimeout(() => fetch('/api/late', {method: 'POST', body: '{}'}), 1200)">Late</button>
        <button id="save" onclick="fetch('/api/save', {method: 'POST', body: '{}'})">Save</button>
        </body></html>""",
    "/tab.html": """<html><body><h1>Tab</h1><script>fetch('/api/from-tab', {method: 'POST', body: '{}'})</script>
        </body></html>""",
    "/sw.html": """<html><body><h1>Worker</h1><script>
        navigator.serviceWorker.register('/sw.js').then(() => document.title = 'registered',
                                                         () => document.title = 'refused');
        </script></body></html>""",
    "/sw.js": "self.addEventListener('install', () => fetch('/api/from-worker', {method: 'POST', body: '{}'}));",
}


class _Recorder(http_server.BaseHTTPRequestHandler):
    """A loopback server: serves GUARD_PAGES, answers {} to any call, and lists what reached it."""

    def _answer(self):
        self.server.reached.append((self.command, self.path.split("?")[0]))
        body = GUARD_PAGES.get(self.path.split("?")[0], "{}").encode()
        kind = "text/javascript" if self.path.endswith(".js") else "text/html" if self.path.endswith(".html") \
            else "application/json"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _answer

    def log_message(self, *args):
        pass


class _LoopbackSite(unittest.TestCase):
    """A browser and a loopback server that lists the calls reaching it (no tests of its own)."""

    @classmethod
    def setUpClass(cls):
        cls.playwright, cls.browser = _browser_or_skip(cls)
        cls.server = http_server.ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
        cls.server.reached = []
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.out = tempfile.mkdtemp()
        self.server.reached.clear()
        self.crawls = []

    def tearDown(self):
        for crawl in self.crawls:
            if crawl.context is not None:
                crawl.context.close()
        shutil.rmtree(self.out, ignore_errors=True)

    def open(self, path="/start.html", **config):
        crawl = crawler.PageCrawl(self.browser, {"app": "app", "start_url": self.base + path, **config},
                                  {"name": "start"}, self.out)
        crawl._new_context()
        self.crawls.append(crawl)
        crawl.page.goto(self.base + path)
        return crawl

    def posts(self):
        return [path for method, path in self.server.reached if method != "GET"]


class WholeContextBlocking(_LoopbackSite):
    """SEC-68: no call that may change data leaves the crawl's browser outside the author's own steps."""

    def test_a_tab_the_action_opens_sends_no_write(self):
        crawl = self.open()
        with crawler.ActivityWatch(crawl.page, block_writes=True) as watch:
            crawl.page.click("#tab")
            crawl.page.wait_for_timeout(2500)
        self.assertTrue(any("/tab.html" in url for url in watch.opened_tabs), watch.opened_tabs)
        self.assertIn(("GET", "/tab.html"), self.server.reached, "the tab was loaded")
        self.assertEqual(self.posts(), [])
        self.assertEqual(crawl._guard_report()["writes_blocked_outside_actions"]["calls"][0]["method"], "POST")

    def test_a_timer_firing_after_the_action_sends_no_write(self):
        crawl = self.open()
        with crawler.ActivityWatch(crawl.page, block_writes=True):
            crawl.page.click("#late")
        crawl.page.wait_for_timeout(2000)
        self.assertEqual(self.posts(), [])
        self.assertEqual(crawl._guard_report()["writes_blocked_outside_actions"]["count"], 1)

    def test_a_service_worker_is_not_registered(self):
        crawl = self.open("/sw.html")
        crawl.page.wait_for_function("document.title !== ''", timeout=5000)
        crawl.page.wait_for_timeout(1000)
        self.assertEqual(crawl.page.evaluate("navigator.serviceWorker.getRegistrations().then(r => r.length)"), 0)
        self.assertNotIn(("GET", "/sw.js"), self.server.reached, "the worker's script is never even fetched")
        self.assertEqual(self.posts(), [])

    def test_the_page_between_actions_sends_no_write(self):
        crawl = self.open()
        crawl.page.evaluate("fetch('/api/between', {method: 'POST', body: '{}'}).catch(() => {})")
        crawl.page.wait_for_timeout(500)
        self.assertEqual(self.posts(), [])

    def test_the_authors_own_steps_still_send_theirs(self):
        crawl = self.open()
        crawl._run([{"type": "click", "target": {"css": "#save"}}], required=True)
        self.assertEqual(self.posts(), ["/api/save"])
        crawl.page.evaluate("fetch('/api/after', {method: 'POST', body: '{}'}).catch(() => {})")
        crawl.page.wait_for_timeout(500)
        self.assertEqual(self.posts(), ["/api/save"], "after the step the page is blocked again")

    def test_a_tab_opened_by_an_authors_step_is_not_let_through(self):
        crawl = self.open()
        crawl._run([{"type": "click", "target": {"css": "#tab"}}], required=True)
        crawl.page.wait_for_timeout(1500)
        self.assertEqual(self.posts(), [], "only the step's own page sends its calls")

    def test_a_config_that_allows_writes_has_no_guard(self):
        crawl = self.open(allow_write_requests=True)
        crawl.page.evaluate("fetch('/api/between', {method: 'POST', body: '{}'})")
        self.assertEqual(self.posts(), ["/api/between"])

    def test_websocket_messages_from_the_page_are_dropped_the_servers_still_arrive(self):
        try:
            from websockets.sync.server import serve
        except ImportError:
            self.skipTest("no websockets package for the loopback socket server")
        received = []

        def handler(socket):
            socket.send("hello")
            for message in socket:
                received.append(message)
        with serve(handler, "127.0.0.1", 0) as socket_server:
            threading.Thread(target=socket_server.serve_forever, daemon=True).start()
            port = socket_server.socket.getsockname()[1]
            crawl = self.open()
            script = """port => new Promise(done => {
                const socket = new WebSocket('ws://127.0.0.1:' + port);
                socket.onmessage = event => { socket.send('change ' + event.data); done(event.data); };
                setTimeout(() => done('nothing'), 4000);
            })"""
            self.assertEqual(crawl.page.evaluate(script, port), "hello", "the server's messages reach the page")
            crawl.page.wait_for_timeout(500)
            self.assertEqual(received, [])
            with crawl._author_steps():
                crawl.page.evaluate(script, port)
                crawl.page.wait_for_timeout(500)
            self.assertEqual(received, ["change hello"], "the author's steps send theirs")
            socket_server.shutdown()

    def test_every_config_gets_the_default_deny_actions_and_keeps_its_own(self):
        config = crawler.with_defaults({"app": "a", "start_url": "http://x/", "deny_actions": ["archive"]})
        for phrase in ("archive", "log out", "sign out", "delete", "close account", "change password"):
            self.assertIn(phrase, config["deny_actions"])
        self.assertNotIn("pay", config["deny_actions"], "pay alone would block Payment and PayPal")
        self.assertNotIn("deny_actions", crawler.with_defaults({"use_defaults": False}))


# ---------------------------------------------------------------
# SEC-84: explored actions replayed with writes blocked
# ---------------------------------------------------------------

GUARD_PAGES["/write.html"] = """<html><body><h1>Records</h1>
    <button id="archive" onclick="fetch('/api/archive', {method: 'POST', body: '{}'});
                                  document.querySelector('h1').textContent = 'Archived'">Archive</button>
    <button id="save" onclick="fetch('/api/save', {method: 'POST', body: '{}'})">Save</button>
    </body></html>"""

ARCHIVE = {"type": "click", "target": {"css": "#archive"}}
SAVE = {"type": "click", "target": {"css": "#save"}}


class ReplayedActions(_LoopbackSite):
    """SEC-84: an action explored with its write blocked is never sent for real when it is replayed."""

    def crawl(self, page_config=None, **config):
        crawl = crawler.PageCrawl(self.browser, {"app": "app", "start_url": self.base + "/write.html",
                                                 "capture_popups": False, **config},
                                  {"name": "records", **(page_config or {})}, self.out)
        crawl._arrived = lambda state: True
        self.crawls.append(crawl)
        return crawl

    def test_exploring_then_restoring_a_child_state_sends_no_write(self):
        crawl = self.crawl()
        crawl.open_entry()
        self.assertEqual(crawl.restore({"state_id": "archived", "path": [crawler._replayable(ARCHIVE)],
                                        "url": self.base + "/write.html", "_scan": {}}), "replay")
        self.assertEqual(crawl.page.inner_text("h1"), "Archived", "the step itself was replayed")
        crawl.page.wait_for_timeout(300)
        self.assertEqual(self.posts(), [])

    def test_an_undo_click_sends_no_write(self):
        crawl = self.crawl()
        crawl.open_entry()
        crawl.current = ("after", {})
        crawl.undo = {"from": "before", "to": "after", "action": ARCHIVE}
        self.assertEqual(crawl.restore({"state_id": "before", "path": [], "url": self.base + "/write.html",
                                        "_scan": {}}), "undo")
        crawl.page.wait_for_timeout(300)
        self.assertEqual(self.posts(), [])

    def test_a_remembered_flows_explored_steps_send_no_write_its_authors_steps_do(self):
        crawl = self.crawl({"url": self.base + "/write.html", "target": self.base + "/next",
                            "reach": [SAVE, crawler._replayable(ARCHIVE)], "author_steps": 1})
        crawl.open_entry()
        crawl.page.wait_for_timeout(300)
        self.assertEqual(self.posts(), ["/api/save"])
        self.assertEqual(crawl.page.inner_text("h1"), "Archived")

    def test_a_flow_from_an_older_report_runs_every_reach_step_blocked(self):
        crawl = self.crawl({"url": self.base + "/write.html", "target": self.base + "/next",
                            "reach": [SAVE, ARCHIVE]})
        crawl.open_entry()
        crawl.page.wait_for_timeout(300)
        self.assertEqual(self.posts(), [])

    def test_a_pages_own_reach_steps_are_the_authors(self):
        crawl = self.crawl({"reach": [SAVE]})
        crawl.open_entry()
        crawl.page.wait_for_timeout(300)
        self.assertEqual(self.posts(), ["/api/save"])

    def test_the_remembered_path_counts_the_authors_steps(self):
        crawl = self.crawl({"reach": [SAVE]})
        crawl._remember_path(self.base + "/next", {"path": [crawler._replayable(ARCHIVE)]},
                             {"type": "click", "target": {"css": "a"}})
        self.assertEqual(len(crawl.path_links[self.base + "/next"]), 3)
        self.assertEqual(crawl.path_authors[self.base + "/next"], 1)
        flow = self.crawl({"target": self.base + "/next", "reach": crawl.path_links[self.base + "/next"],
                           "author_steps": 1})
        flow._remember_path(self.base + "/last", {"path": []}, {"type": "click", "target": {"css": "a"}})
        self.assertEqual(flow.path_authors[self.base + "/last"], 1, "a flow's own path keeps its author's count")

    def test_a_config_that_allows_writes_replays_them(self):
        crawl = self.crawl(allow_write_requests=True)
        crawl.open_entry()
        crawl.restore({"state_id": "archived", "path": [crawler._replayable(ARCHIVE)],
                       "url": self.base + "/write.html", "_scan": {}})
        crawl.page.wait_for_timeout(300)
        self.assertEqual(self.posts(), ["/api/archive"])


class RecordedJourneys(_LoopbackSite):
    """SEC-87: a recorded journey is crawled only when chosen, and its steps run once per crawl of a checkpoint."""

    def checkpoint(self, recorded=True, run="20261125010101", folder=None):
        page = {"name": "buy_bag", "url": self.base + "/write.html", "reach": [SAVE],
                "journey": {"name": "buy", "checkpoint": "bag", "steps": 1, **({"recorded": True} if recorded else {})}}
        crawl = crawler.PageCrawl(self.browser, self.config(run), page, folder or Path(self.out) / "buy_bag")
        crawl._arrived = lambda state: True
        self.crawls.append(crawl)
        return crawl

    def config(self, run):
        return {"app": "app", "start_url": self.base + "/write.html", "capture_popups": False, "_run_stamp": run}

    def test_a_retry_in_a_new_page_crawl_replays_the_recorded_steps_with_writes_blocked(self):
        self.checkpoint().open_entry()
        again = self.checkpoint()                # crawl_page's second attempt: a new PageCrawl, same folder and run
        again.open_entry()
        again.page.wait_for_timeout(300)
        self.assertEqual(self.posts(), ["/api/save"], "the recording's write was sent on its first run only")

    def test_the_retry_loop_of_crawl_page_sends_no_second_write(self):
        alive = iter([True, False, True])      # the browser "dies" during the first attempt
        patch = crawl_patch.object(crawler, "_alive", lambda browser: next(alive, True))
        patch.start()
        page = {"name": "buy_bag", "url": self.base + "/write.html", "reach": [SAVE], "scan_only": True,
                "journey": {"name": "buy", "checkpoint": "bag", "steps": 1, "recorded": True}}
        try:
            result = crawler._crawl_page_job(self.config("20261125010101"), page,
                                             Path(self.out) / "buy_bag", crawler.new_run_state(),
                                             browser=self.browser, relaunch=lambda: self.browser)
        finally:
            patch.stop()
        self.assertTrue(result["report"]["browser_restarted"], "the page was crawled twice")
        self.assertEqual(self.posts(), ["/api/save"])

    def test_a_later_round_of_the_same_crawl_replays_them_blocked_a_new_crawl_runs_them(self):
        self.checkpoint().open_entry()
        self.checkpoint().open_entry()           # round 2: the same run stamp (crawl_rounds)
        self.checkpoint(run="20261126010101").open_entry()     # the next crawl run
        self.crawls[-1].page.wait_for_timeout(300)
        self.assertEqual(self.posts(), ["/api/save"] * 2)

    def test_every_round_of_crawl_rounds_has_one_run_stamp(self):
        stamps = []
        patches = [crawl_patch.object(crawler, "crawl_site",
                                      lambda config, *args, **kwargs: stamps.append(config.get("_run_stamp")) or []),
                   crawl_patch.object(crawler, "missing_pages", lambda out, entries: {"gaps": ["p"], "failed": []})]
        for patch in patches:
            patch.start()
        try:
            crawler.crawl_rounds({"app": "app", "start_url": self.base + "/write.html", "site": {"max_rounds": 3},
                                  "journeys": [{"name": "buy", "steps": [SAVE, {"crawl": "bag"}]}]}, self.out)
        finally:
            for patch in reversed(patches):
                patch.stop()
        self.assertGreaterEqual(len(stamps), 2)
        self.assertEqual(len(set(stamps)), 1, stamps)
        self.assertTrue(stamps[0])

    def test_a_flow_through_a_recorded_checkpoint_takes_none_of_its_steps_for_the_authors(self):
        crawl = self.checkpoint()
        crawl._remember_path(self.base + "/next", {"path": []}, {"type": "click", "target": {"css": "#next"}})
        self.assertEqual(crawl.path_authors[self.base + "/next"], 0)
        written = self.checkpoint(recorded=False)
        written._remember_path(self.base + "/next", {"path": []}, {"type": "click", "target": {"css": "#next"}})
        self.assertEqual(written.path_authors[self.base + "/next"], 1)

    def test_a_recheck_notes_the_run_for_the_page_not_its_staging_folder(self):
        folder = Path(self.out) / "buy_bag"
        recheck = self.checkpoint(folder=Path(self.out + ".recheck") / "buy_bag")
        self.addCleanup(shutil.rmtree, self.out + ".recheck", ignore_errors=True)
        recheck.runs_folder = folder
        recheck.open_entry()
        self.checkpoint().open_entry()
        self.crawls[-1].page.wait_for_timeout(300)
        self.assertEqual(self.posts(), ["/api/save"])

    def test_an_unreadable_run_note_fails_closed_and_says_so(self):
        Path(self.out).mkdir(parents=True, exist_ok=True)
        (Path(self.out) / "recorded_runs.json").write_text("{cut off", encoding="utf-8")
        crawl = self.checkpoint()
        crawl.open_entry()
        crawl.page.wait_for_timeout(300)
        self.assertEqual(self.posts(), [], "writes stay blocked when the note of earlier runs cannot be read")
        self.assertTrue(any("recorded_runs.json" in n for n in crawl.recorded_notes), crawl.recorded_notes)
        self.assertEqual((Path(self.out) / "recorded_runs.json").read_text(encoding="utf-8"), "{cut off")

    def test_a_missing_run_note_is_a_first_run(self):
        self.assertFalse((Path(self.out) / "recorded_runs.json").exists())
        self.checkpoint().open_entry()
        self.crawls[-1].page.wait_for_timeout(300)
        self.assertEqual(self.posts(), ["/api/save"])

    def test_a_page_renamed_by_the_naming_pass_is_not_a_first_run(self):
        self.checkpoint().open_entry()
        renamed = self.checkpoint(folder=Path(self.out) / "shopping_bag")    # same page, its folder renamed
        renamed.open_entry()
        renamed.page.wait_for_timeout(300)
        self.assertEqual(self.posts(), ["/api/save"], "the page's identity is its crawl name, not its folder")

    def test_a_hand_written_journey_still_sends_on_a_retry(self):
        self.checkpoint(recorded=False).open_entry()
        self.checkpoint(recorded=False).open_entry()
        self.crawls[-1].page.wait_for_timeout(300)
        self.assertEqual(self.posts(), ["/api/save"] * 2)

    def restore_twice(self, crawl):
        for n in range(2):
            crawl.current = None
            crawl.restore({"state_id": f"s{n}", "path": [], "url": self.base + "/write.html", "_scan": {}})
        crawl.page.wait_for_timeout(300)

    def test_a_restore_does_not_run_a_recorded_journeys_steps_again(self):
        crawl = self.checkpoint()
        crawl.open_entry()
        self.restore_twice(crawl)
        self.assertEqual(self.posts(), ["/api/save"], "the journey's step ran once, not on every restore")
        self.assertEqual(crawl.page.url, self.base + "/write.html")

    def test_a_clean_open_does_not_run_them_again_either(self):
        crawl = self.checkpoint()
        crawl.open_entry()
        crawl.open_entry(clean=True)
        crawl.page.wait_for_timeout(300)
        self.assertEqual(self.posts(), ["/api/save"])

    def test_a_journey_the_config_wrote_still_runs_its_steps_each_open(self):
        crawl = self.checkpoint(recorded=False)
        crawl.open_entry()
        self.restore_twice(crawl)
        self.assertEqual(self.posts(), ["/api/save"] * 3, "its reset steps are made for that")


class RecordedJourneysChosen(unittest.TestCase):
    """SEC-87: every way a crawl takes its pages leaves out a recording the config did not choose."""

    def config(self, **extra):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        events = [{"seq": 1, "type": "goto", "url": "https://shop.example.com/", "tabId": 1},
                  {"seq": 2, "type": "click", "url": "https://shop.example.com/", "tabId": 1,
                   "element": {"tag": "a", "role": "link", "text": "Bag",
                               "selectors": [{"kind": "css", "selector": "#bag", "unique": True}]}},
                  {"seq": 3, "type": "click", "url": "https://shop.example.com/bag", "tabId": 1,
                   "element": {"tag": "div", "selectors": [{"kind": "css", "selector": "#x", "unique": True}]}}]
        (folder / "hat.recording.json").write_text(json.dumps(
            {"meta": {"description": "Buy a hat"}, "events": events}), encoding="utf-8")
        return crawler.with_journeys({"app": "shop", "start_url": "https://shop.example.com/",
                                      "recordings": str(folder), **extra})

    def test_not_chosen_by_default(self):
        config = self.config()
        self.assertEqual([p["name"] for p in config["pages"]], ["buy_a_hat_bag"], "still a journey to name")
        self.assertIs(config["pages"][0]["chosen"], False)
        self.assertTrue(config["pages"][0]["journey"]["recorded"])

    def test_chosen_by_journey_name_file_name_or_all(self):
        for choice in (["buy_a_hat"], ["hat.recording.json"], ["hat"], True):
            self.assertNotIn("chosen", self.config(recorded_journeys=choice)["pages"][0], choice)
        self.assertIs(self.config(recorded_journeys=["other"])["pages"][0]["chosen"], False)

    def test_a_pages_crawl_and_a_site_crawl_leave_it_out_a_named_crawl_runs_it(self):
        config = self.config()
        taken = []

        class Stop(Exception):
            pass

        class Pool:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def submit(self, config, page, *args):
                taken.append(page.get("name"))
                raise Stop()

        patch = crawl_patch.object(crawler, "PagePool", Pool)
        patch.start()
        try:
            for only in (None, "buy_a_hat"):
                with self.assertRaises(Stop):
                    crawler.crawl_pages(config, tempfile.mkdtemp(), only=only)
        finally:
            patch.stop()
        self.assertEqual(taken, ["start", "buy_a_hat_bag"])
        # A site crawl's listed pages.
        self.assertEqual([p["name"] for p in crawler.listed_pages(config)], [])
        self.assertEqual([p["name"] for p in crawler.listed_pages(self.config(recorded_journeys=True))],
                         ["buy_a_hat_bag"])


# ---------------------------------------------------------------
# SEC-88: the '#' route probe opens no denied route
# ---------------------------------------------------------------

GUARD_PAGES["/routes.html"] = """<html><body><nav><a href="#/orders">Orders</a></nav><main><h1>Home</h1>
    <a href="#/logout">Leave</a> <a href="#/account/close">Account</a> <a href="#/help">Help</a></main>
    <script>window.addEventListener('hashchange', () => {
        fetch('/api/route/' + location.hash.replace(/[^a-z]+/g, '_'));
        document.querySelector('h1').textContent = location.hash; });</script></body></html>"""


def _link(href, text, region=None, title=None, **fields):
    return {"tag": "a", "role": "link", "text": text, "attributes": {"href": href, **({"title": title} if title else {})},
            **({"section": {"role": region}} if region else {}), **fields}


class RouteProbe(_LoopbackSite):
    """SEC-88: every way a '#' link names a denied action keeps it out of the route probe."""

    CONFIG = {"deny_actions": ["logout", "close account", "sign out", "delete"]}

    def test_denied_by_text_link_route_words_or_dialog_and_the_navigation_first(self):
        page = "https://app.example.com/home"
        scan = {"elements": [
            _link("#/help", "Help"),
            _link("#/bye", "Bye", title="Logout now"),              # its title
            _link("#/logout", "Leave"),                              # its link
            _link("#/account/close", "Account"),                     # the route's words
            _link("#/signOut", "Me"),                                # the phrase run together
            _link("#/yes", "Yes", dialog={"name": "Delete this order?"}),   # a dialog asking a denied action
            _link("#/orders", "Orders", region="navigation"),
        ]}
        self.assertEqual(crawler.route_fragments(scan, page, self.CONFIG), ["/orders", "/help"])
        self.assertEqual(len(crawler.route_fragments(scan, page)), 7, "without a config: every '#' link")

    def test_the_probe_on_a_page_never_opens_the_denied_routes(self):
        crawl = self.open("/routes.html")
        scan = {"elements": [_link("#/orders", "Orders", region="navigation"), _link("#/logout", "Leave"),
                             _link("#/account/close", "Account"), _link("#/help", "Help")]}
        learned = crawler.learn_hash_routes(crawl.page, scan, probes=3, settle_ms=200, config=self.CONFIG)
        crawl.page.wait_for_timeout(200)
        opened = [path for method, path in self.server.reached if path.startswith("/api/route/")]
        self.assertNotIn("/api/route/_logout", opened)
        self.assertNotIn("/api/route/_account_close", opened)
        self.assertIn("/api/route/_orders", opened)
        self.assertEqual(learned["probed"], 2)


# ---------------------------------------------------------------
# SEC-89: no field's private value is written into a scan
# ---------------------------------------------------------------

GUARD_PAGES["/fields.html"] = """<html><body><h1>Your details</h1><form>
    <label>Name <input id="who" value="Jane Q Customer"></label>
    <label>Address <textarea id="addr">12 Elm Street</textarea></label>
    <label>Card <input name="cardNumber" value="4111111111111111"></label>
    <label>PIN <input id="pin" value="4321"></label>
    <label>Code <input autocomplete="one-time-code" id="code" value="908172"></label>
    <label>Routing <input id="rt" type="number" value="110000000"></label>
    <label>Country <select id="country"><option value="us" selected>US</option><option value="ca">CA</option></select></label>
    <label>Paying from account number <select id="acct"><option value="98765432" selected>Main</option></select></label>
    <label>Gift <input type="checkbox" id="gift" checked></label>
    <label>Empty <input id="empty"></label>
    </form><iframe src="/cardframe.html"></iframe></body></html>"""
GUARD_PAGES["/cardframe.html"] = """<html><body><input autocomplete="cc-number" value="5500005555555559" id="cc">
    <input id="holder" value="J Customer"></body></html>"""


GUARD_PAGES["/tier.html"] = """<html><body><select id="tier"><option value="gold" selected>Gold</option></select>
    <select id="shipping"><option value="ups" selected>UPS</option></select>
    <input id="tiernote" value="vip customer"></body></html>"""


class PrivateFieldValues(_LoopbackSite):
    """SEC-89: a scan keeps a select's option and a box's tick; any other field says only whether it is filled."""

    PRIVATE = ("Jane Q Customer", "12 Elm Street", "4111111111111111", "4321", "908172", "110000000",
               "98765432", "5500005555555559", "J Customer")

    def test_a_crawled_scan_main_page_and_frame_holds_no_private_value(self):
        crawl = crawler.PageCrawl(self.browser, {"app": "app", "start_url": self.base + "/fields.html",
                                                 "capture_popups": False}, {"name": "details"}, self.out)
        self.crawls.append(crawl)
        crawl.open_entry()
        crawl.page.wait_for_timeout(300)
        scan = crawl.scan(crawl.page)
        written = json.dumps(scan)
        for value in self.PRIVATE:
            self.assertNotIn(value, written)
        fields = [e["element"] for e in scan["elements"] if "formValue" in e["element"]]
        by_id = {(f.get("attributes") or {}).get("id") or (f.get("attributes") or {}).get("name"): f["formValue"]
                 for f in fields}
        self.assertEqual(by_id.get("country"), "us", "a select's option is state")
        self.assertEqual(by_id.get("gift"), "on")
        self.assertEqual(by_id.get("who"), "filled")
        self.assertEqual(by_id.get("empty"), "")
        self.assertEqual(by_id.get("acct"), "filled", "a private select: only that it is filled")
        self.assertTrue(any(f.get("frame") for f in fields), "the frame's fields were read too")

    def form_values(self, crawl, config=None):
        scan = {"elements": [{"key": k, "element": {"tag": tag, "cssPath": "#" + k}}
                             for k, tag in (("tier", "select"), ("shipping", "select"), ("tiernote", "input"))]}
        return {e["key"]: e["element"].get("formValue")
                for e in crawler.add_form_values(crawl.page, scan, config)["elements"]}

    def test_a_word_the_project_adds_keeps_a_selects_option_inside_the_page(self):
        crawl = self.open("/tier.html")
        self.assertEqual(self.form_values(crawl), {"tier": "gold", "shipping": "ups", "tiernote": "filled"})
        # The scan entries carry no id or label: only the page's script can tell the select is private.
        config = {"words": {"sensitive_fields": ["tier", "pin"]}}
        self.assertEqual(self.form_values(crawl, config),
                         {"tier": "filled", "shipping": "ups", "tiernote": "filled"},
                         "'pin' starts no word of 'shipping'")
        self.assertEqual(self.form_values(crawl, {}), {"tier": "gold", "shipping": "ups", "tiernote": "filled"},
                         "another config's call: its own words only (NEW-171)")

    def test_the_words_are_data_a_config_extends(self):
        field = {"tag": "select", "label": "Membership tier", "attributes": {"id": "tier"}}
        self.assertEqual(crawler.form_value(field, "gold", "select"), "gold")
        config = {"words": {"sensitive_fields": ["membership"]}}
        self.assertEqual(crawler.form_value(field, "gold", "select", config), "filled")
        self.assertEqual(crawler.form_value({"tag": "select", "label": "Shipping method"}, "ups", "select",
                                            config), "ups", "'pin' starts no word of 'shipping'")

    def test_a_fill_is_undone_only_from_an_empty_field(self):
        def fill(value):
            return {"type": "fill", "target": {"element": {"tag": "input", "role": "textbox", "formValue": value,
                    "attributes": {"id": "who"}, "selectors": [{"selector": "#who", "kind": "id", "unique": True}]}}}
        self.assertEqual(crawler.undo_action(fill(""))["value"], "")
        self.assertIsNone(crawler.undo_action(fill("filled")), "the earlier text is not known: replayed instead")


# ---------------------------------------------------------------
# SEC-90: an identity's "screenshots": false holds for every picture
# ---------------------------------------------------------------

class IdentityPictures(_LoopbackSite):
    """SEC-90: no screenshot or page HTML of an identity that takes none, by any way a crawl keeps one."""

    def crawl(self, screenshots):
        identity = {"signed_in": {"text": "Records"}, **({} if screenshots else {"screenshots": False})}
        config = {"app": "app", "start_url": self.base + "/write.html", "identities": {"clerk": identity}}
        crawl = crawler.PageCrawl(self.browser, config, {"name": "records", "identity": "clerk"},
                                  str(Path(self.out) / "records"))
        self.crawls.append(crawl)
        crawl._new_context()
        crawl.page.goto(self.base + "/write.html")
        return crawl

    def pictures(self):
        return sorted(p.name for p in Path(self.out).rglob("*") if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".html"))

    def keep_all(self, crawl):
        crawl._snapshot("action_failed")                               # an error snapshot
        crawl._capture_popup("Offer")                                  # a popup met for the first time
        crawl._add_state(crawl.scan(crawl.page), 0, None, [])          # a state

    def test_none_for_an_identity_without_screenshots(self):
        crawl = self.crawl(screenshots=False)
        self.keep_all(crawl)
        self.assertEqual(self.pictures(), [])
        self.assertTrue(list(Path(self.out).rglob("*.scan.json")), "the scans are still written")

    def test_another_identity_keeps_them(self):
        self.keep_all(self.crawl(screenshots=True))
        names = self.pictures()
        self.assertTrue(any(n.endswith(".html") for n in names), names)
        self.assertGreaterEqual(sum(1 for n in names if not n.endswith(".html")), 3, names)


# ---------------------------------------------------------------
# SEC-86: a login page or a goto step on another site is refused
# ---------------------------------------------------------------

GUARD_PAGES["/login.html"] = """<html><body><h1>Sign in</h1><input id="pw" type="password"></body></html>"""
GUARD_PAGES["/own-framed.html"] = """<html><body><iframe id="f" src="/login.html"></iframe></body></html>"""

GUARD_PAGES["/hop.html"] = """<html><body><button id="go" onclick="location.href='http://localhost:'+location.port+'/login.html'">go</button></body></html>"""


class _NoBrowserPage:
    """A page that fails the test when anything is opened or typed."""

    url = "about:blank"

    def __getattr__(self, name):
        raise AssertionError(f"page.{name} was used")


class OtherSites(_LoopbackSite):
    """SEC-86: credentials are typed only on the config's own sites; each environment has its own sessions."""

    def config(self, **identity):
        return {"app": "app", "start_url": self.base + "/start.html", "allowed_domains": ["127.0.0.1"],
                "identities": {"buyer": {"login": [{"type": "fill", "target": {"css": "#pw"}, "value": "S3cret!"}],
                                         **identity}}}

    def test_a_login_url_on_another_site_is_refused_before_anything_is_typed(self):
        config = self.config(login_url="https://other-site.example/login.html")
        with self.assertRaises(ValueError) as refused:
            crawler.run_login(_NoBrowserPage(), config, config["identities"]["buyer"])
        self.assertIn("outside allowed_domains", str(refused.exception))
        self.assertIn("nothing typed", str(refused.exception))

    def test_a_person_signing_in_is_not_sent_to_another_site(self):
        config = self.config(login_url="https://other-site.example/login.html")
        config["identities"]["buyer"].pop("login")
        with self.assertRaises(ValueError):
            crawler.sign_in(config, "buyer", headed=True, browser=self.browser)

    def test_a_login_step_going_to_another_site_is_refused_before_the_password_is_typed(self):
        config = self.config(login_url=self.base + "/login.html")
        config["identities"]["buyer"]["login"].insert(0, {"type": "goto", "url": "https://other-site.example/"})
        crawl = self.open("/login.html")
        with self.assertRaises(ValueError):
            crawler.run_login(crawl.page, config, config["identities"]["buyer"])
        self.assertEqual(crawl.page.input_value("#pw"), "")
        self.assertTrue(crawl.page.url.startswith(self.base))

    def test_a_journey_goto_to_another_site_is_refused(self):
        crawl = self.open("/start.html", allowed_domains=["127.0.0.1"])
        with self.assertRaises(crawler.RestoreError) as refused:
            crawl._run([{"type": "goto", "url": "https://other-site.example/"}], required=True)
        self.assertIn("outside allowed_domains", str(refused.exception))
        self.assertTrue(crawl.page.url.startswith(self.base))
        crawl._run([{"type": "goto", "url": self.base + "/login.html"}], required=True)
        self.assertEqual(crawl.page.url, self.base + "/login.html", "the config's own site still opens")

    def test_new04_a_sign_in_redirected_to_another_host_is_not_given_the_password(self):
        config = self.config(login_url=self.base + "/hop.html")
        steps = config["identities"]["buyer"]["login"]
        steps.insert(0, {"type": "click", "target": {"css": "#go"}})
        steps[1]["value"] = "${secret:pw}"
        crawl = self.open("/start.html")
        with self.assertRaises(ValueError) as refused:
            crawler.run_login(crawl.page, config, config["identities"]["buyer"])
        self.assertIn("nothing typed", str(refused.exception))
        self.assertTrue(crawl.page.url.startswith("http://localhost:"), crawl.page.url)
        self.assertEqual(crawl.page.input_value("#pw"), "")

    def test_new04_a_journey_step_typing_a_secret_on_another_host_is_refused(self):
        crawl = self.open("/hop.html", allowed_domains=["127.0.0.1"])
        crawl.page.click("#go")
        crawl.page.wait_for_url("http://localhost:*/login.html")
        with self.assertRaises(crawler.RestoreError) as refused:
            crawl._run([{"type": "fill", "target": {"css": "#pw"}, "value": "${env:ANY_SECRET}"}], required=True)
        self.assertIn("outside allowed_domains", str(refused.exception))
        self.assertEqual(crawl.page.input_value("#pw"), "")

    def test_new27_a_secret_is_not_typed_into_a_frame_on_another_host(self):
        crawl = self.open("/own-framed.html", allowed_domains=["127.0.0.1"])
        crawl.page.evaluate("document.getElementById('f').src = 'http://localhost:' + location.port + '/login.html'")
        crawl.page.wait_for_timeout(1500)
        step = {"type": "fill", "target": {"css": "#pw", "frame": "#f"}, "value": "${env:ANY_SECRET}"}
        with self.assertRaises(crawler.RestoreError) as refused:
            crawl._run([step], required=True)
        self.assertIn("outside allowed_domains", str(refused.exception))
        self.assertEqual(crawl.page.frame_locator("#f").locator("#pw").input_value(), "")

    def test_new27_a_frame_on_the_own_site_still_takes_the_secret(self):
        import os
        os.environ["ANY_SECRET"] = "x1"
        self.addCleanup(os.environ.pop, "ANY_SECRET", None)
        crawl = self.open("/own-framed.html", allowed_domains=["127.0.0.1"])
        step = {"type": "fill", "target": {"css": "#pw", "frame": "#f"}, "value": "${env:ANY_SECRET}"}
        crawl._run([step], required=True)
        self.assertEqual(crawl.page.frame_locator("#f").locator("#pw").input_value(), "x1")

    def test_new27_a_srcdoc_frame_of_an_own_site_page_still_takes_the_secret(self):
        import os
        os.environ["ANY_SECRET"] = "x2"
        self.addCleanup(os.environ.pop, "ANY_SECRET", None)
        crawl = self.open("/own-framed.html", allowed_domains=["127.0.0.1"])
        crawl.page.evaluate("document.getElementById('f').srcdoc = '<input id=\"pw\" type=\"password\">'")
        crawl.page.wait_for_timeout(1000)
        step = {"type": "fill", "target": {"css": "#pw", "frame": "#f"}, "value": "${env:ANY_SECRET}"}
        crawl._run([step], required=True)
        self.assertEqual(crawl.page.frame_locator("#f").locator("#pw").input_value(), "x2")

    def test_new28_a_secret_is_not_typed_on_a_page_that_is_not_http(self):
        crawl = self.open("/start.html", allowed_domains=["127.0.0.1"])
        crawl.page.goto('data:text/html,<input id="pw" type="password">')
        with self.assertRaises(crawler.RestoreError) as refused:
            crawl._run([{"type": "fill", "target": {"css": "#pw"}, "value": "${env:ANY_SECRET}"}], required=True)
        self.assertIn("not an http(s) page", str(refused.exception))
        self.assertEqual(crawl.page.input_value("#pw"), "")

    def test_new12_a_sign_in_lock_held_too_long_is_a_plain_page_failure(self):
        import threading
        from safe_files import file_lock
        config = self.config(login_url=self.base + "/login.html")
        crawl = self.open("/start.html", identities=config["identities"], identity="buyer")
        path = crawler.session_file(crawl.config, "buyer")
        held, release = threading.Event(), threading.Event()

        def hold():
            with file_lock(path):
                held.set()
                release.wait(10)

        holder = threading.Thread(target=hold)
        holder.start()
        self.addCleanup(holder.join)
        self.addCleanup(release.set)
        held.wait(5)
        with crawl_patch.object(crawler, "SIGN_IN_LOCK_S", 0.3):
            with self.assertRaises(crawler.RestoreError) as refused:
                crawl._sign_in_again("the sign-in page showed")
        self.assertIn("held the sign-in", str(refused.exception))

    def test_the_own_site_still_signs_in(self):
        config = self.config(login_url=self.base + "/login.html")
        crawl = self.open("/start.html")
        crawler.run_login(crawl.page, config, config["identities"]["buyer"])
        self.assertEqual(crawl.page.input_value("#pw"), "S3cret!")

    def test_each_environment_has_its_own_session_files(self):
        first = crawler.session_file({"app": "shop"}, "buyer")
        qa = crawler.session_file({"app": "shop", "_environment": "qa"}, "buyer")
        stage = crawler.session_file({"app": "shop", "_environment": "stage"}, "buyer")
        self.assertEqual(first.name, "shop_buyer.json", "the first environment's name is kept")
        self.assertEqual(len({first, qa, stage}), 3)
        self.assertNotEqual(crawler.session_file({"app": "shop", "_environment": "qa"}, "admin"), qa)


# ---------------------------------------------------------------
# SEC-15 / SEC-14: secrets hidden
# ---------------------------------------------------------------

class Redaction(Secrets):

    def test_every_form_of_a_secret_is_hidden(self):
        secret_values.remember("user.password", "S3cret pa&ss")
        text = ("typed S3cret pa&ss, url ?p=S3cret%20pa%26ss and S3cret+pa%26ss, html S3cret pa&amp;ss, "
                "upper S3CRET PA&SS")
        hidden = secret_values.redact_text(text)
        self.assertNotIn("S3cret", hidden)
        self.assertNotIn("S3CRET", hidden)
        self.assertEqual(hidden.count("${secret:user.password}"), 5, hidden)

    def test_a_short_secret_is_hidden_only_as_a_fields_whole_value(self):
        secret_values.remember("pin", "731")
        data = {"value": "731", "text": "Room 731 is on floor 7"}
        self.assertEqual(secret_values.redact(data), {"value": "${secret:pin}", "text": "Room 731 is on floor 7"})

    def test_env_values_a_config_names_are_known_before_anything_is_typed(self):
        os.environ["QE_TEST_SAFETY_PW"] = "env-only-value"
        try:
            crawler.use_credentials({"login": [{"value": "${env:QE_TEST_SAFETY_PW}"}]})
            self.assertEqual(crawler.redact("shown env-only-value"), "shown ${env:QE_TEST_SAFETY_PW}")
        finally:
            del os.environ["QE_TEST_SAFETY_PW"]

    def test_the_log_hides_secrets(self):
        secret_values.remember("password", "hunter22x")
        folder = Path(tempfile.mkdtemp())
        saved = crawler.RUN.log_file
        try:
            crawler.RUN.log_file = str(folder / "crawl.log")
            crawler.log("typed hunter22x into the field")
            self.assertNotIn("hunter22x", (folder / "crawl.log").read_text(encoding="utf-8"))
        finally:
            crawler.RUN.log_file = saved
            shutil.rmtree(folder, ignore_errors=True)

    def test_a_scan_taken_outside_a_crawl_blanks_passwords_and_hides_secrets(self):
        secret_values.remember("api", "tok-998877")
        scan = {"meta": {"url": "https://app.test/a?k=tok-998877"},
                "elements": [{"key": "p", "element": {"tag": "input", "attributes": {"type": "password", "value": "typed"},
                                                      "value": "typed"}},
                             {"key": "t", "element": {"tag": "div", "text": "key tok-998877"}}]}
        folder = Path(tempfile.mkdtemp())
        try:
            crawler.write_scan_page(folder, scan, "https://app.test/a?k=tok-998877", "a", "app_a", source="tab")
            written = "".join(p.read_text(encoding="utf-8") for p in folder.rglob("*.json"))
            self.assertNotIn("typed", written)
            self.assertNotIn("tok-998877", written)
        finally:
            shutil.rmtree(folder, ignore_errors=True)


# ---------------------------------------------------------------
# SEC-24: what the naming model sees
# ---------------------------------------------------------------

class NamingPrompt(Secrets):

    def test_emails_long_numbers_and_secrets_never_reach_the_model(self):
        secret_values.remember("pw", "zebra-crossing")
        prompt = page_names.page_prompt([{"title": "Account of ann@corp.example 1234567 zebra-crossing",
                                          "path": "/items/9876543", "controls": []}])
        for private in ("ann@corp.example", "1234567", "9876543", "zebra-crossing"):
            self.assertNotIn(private, prompt)
        self.assertIn("Account of", prompt)


# ---------------------------------------------------------------
# SEC-07 / SEC-16: the publisher
# ---------------------------------------------------------------

class PoliteCrawl(unittest.TestCase):
    """SEC-29: robots.txt is obeyed unless the config says it is the client's own test environment; the crawl
    names itself; at most 30 page loads a minute by default, slower when robots.txt asks."""

    ROBOTS = "User-agent: *\nDisallow: /admin\nCrawl-delay: 5\n"
    NONE_ALLOWED = "User-agent: *\nDisallow: /\n"

    def setUp(self):
        crawler._ROBOTS.clear()
        self.fetched = []

    def fetch(self, text):
        def get(url):
            self.fetched.append(url)
            return text
        return get

    def test_pages_robots_txt_forbids_are_not_crawled(self):
        config = {"start_url": "https://shop.example.com/"}
        get = self.fetch(self.ROBOTS)
        self.assertFalse(crawler.robots_allow("https://shop.example.com/admin/users", config, get))
        self.assertTrue(crawler.robots_allow("https://shop.example.com/products", config, get))
        self.assertEqual(self.fetched, ["https://shop.example.com/robots.txt"], "read once per site")

    def test_the_clients_own_test_environment_is_crawled_whatever_robots_txt_says(self):
        config = {"start_url": "https://staging.example.com/", "own_test_environment": True}
        get = self.fetch(self.NONE_ALLOWED)
        self.assertTrue(crawler.robots_allow("https://staging.example.com/admin", config, get))
        self.assertEqual(crawler.polite_pacing(config, get)["max_page_loads_per_minute"], 30)
        self.assertTrue(crawler.robots_allow("http://localhost:8000/admin", {"start_url": "http://localhost:8000/"},
                                             get), "a site on this machine")
        self.assertEqual(self.fetched, [], "robots.txt is not even read")

    def test_a_start_page_robots_txt_forbids_stops_the_crawl_with_the_way_out(self):
        config = {"start_url": "https://staging.example.com/"}
        with self.assertRaises(crawler.RobotsDisallowed) as caught:
            crawler.polite_pacing(config, self.fetch(self.NONE_ALLOWED))
        self.assertIn("own_test_environment", str(caught.exception))

    def test_thirty_page_loads_a_minute_by_default_slower_for_a_crawl_delay(self):
        self.assertEqual(crawler.polite_pacing({"start_url": "https://a.example.com/"}, self.fetch(""))
                         ["max_page_loads_per_minute"], 30)
        own = {"start_url": "https://b.example.com/", "pacing": {"max_page_loads_per_minute": 120}}
        self.assertEqual(crawler.polite_pacing(own, self.fetch(""))["max_page_loads_per_minute"], 120,
                         "a config's own rate is kept")
        slow = crawler.polite_pacing({"start_url": "https://c.example.com/", "pacing": {"enabled": False}},
                                     self.fetch(self.ROBOTS))
        self.assertEqual((slow["enabled"], slow["max_page_loads_per_minute"]), (True, 12),
                         "Crawl-delay 5 s: 12 a minute, even with pacing turned off")

    def test_an_unreadable_robots_txt_allows_the_crawl(self):
        def broken(url):
            raise OSError("no answer")
        self.assertTrue(crawler.robots_allow("https://d.example.com/any", {"start_url": "https://d.example.com/"},
                                             broken))

    def test_the_browser_says_it_is_the_valiqe_crawler(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                agent = crawler.browser_user_agent(browser, {})
                page = browser.new_context(user_agent=agent).new_page()
                page.set_content("<p>x</p>")
                sent = page.evaluate("navigator.userAgent")
            finally:
                browser.close()
        self.assertTrue(sent.endswith("VALIQE-Crawler/1.0"), sent)
        self.assertEqual(crawler.browser_user_agent(None, {"user_agent": "Mine/2"}), "Mine/2")
        self.assertIn("VALIQE-Crawler", crawler.SITEMAP_USER_AGENT)


class Publisher(unittest.TestCase):

    def setUp(self):
        try:
            from agent.tests.test_publish_engine import sign_in_model
        except ImportError:
            from test_publish_engine import sign_in_model
        self.folder = Path(tempfile.mkdtemp())
        self.generated, self.apps = self.folder / "generated", self.folder / "Apps"
        for test, model in (("a", sign_in_model("a")), ("b", sign_in_model("b", remember=True))):
            (self.generated / test).mkdir(parents=True)
            (self.generated / test / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def publish(self):
        return pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", ["robot", "playwright-ts"])

    def test_a_data_sheet_no_longer_published_is_moved_aside_not_deleted(self):
        self.publish()
        data = self.apps / "shop" / "Data" / "b.xlsx"
        self.assertTrue(data.exists())
        shutil.rmtree(self.generated / "b")
        _, warnings = self.publish()
        self.assertFalse(data.exists())
        moved = list((self.folder / ".agent" / "removed").rglob("b.xlsx"))
        self.assertEqual(len(moved), 1, "the testers' sheet is kept aside")
        self.assertTrue(any("moved to" in w and "b.xlsx" in w for w in warnings), warnings)
        self.assertFalse((self.apps / "shop" / "Tests" / "generated" / "b.robot").exists(),
                         "an unchanged generated file is deleted")
        self.assertEqual(list((self.folder / ".agent" / "removed").rglob("b.robot")), [])

    def test_a_secret_is_read_with_logging_off_and_kept_out_of_the_data_record(self):
        self.publish()
        test = (self.apps / "shop" / "Tests" / "generated" / "a.robot").read_text(encoding="utf-8")
        off = test.index("Set Log Level    NONE")
        self.assertLess(off, test.index("Get Data    Password"))
        self.assertLess(test.index("Get Data    Password"), test.index("Set Log Level    ${log_level}"))
        record = json.loads((self.apps / "shop" / pe.DATA_RECORD).read_text(encoding="utf-8"))
        self.assertTrue(record["Data/a.xlsx"]["written"]["Password"].startswith(pe.SECRET_DIGEST))
        self.assertEqual(record["Data/a.xlsx"]["written"]["User"], "ann", "other values as they were")
        # A second build finds the digest still matching: nothing changes, nothing is re-hashed.
        self.publish()
        again = json.loads((self.apps / "shop" / pe.DATA_RECORD).read_text(encoding="utf-8"))
        self.assertEqual(again["Data/a.xlsx"]["written"]["Password"], record["Data/a.xlsx"]["written"]["Password"])

    def test_same_value_compares_a_secret_by_its_digest(self):
        recorded = pe.recorded_values({"Password": "pw", "User": "ann"})
        self.assertTrue(pe.same_value("pw", recorded["Password"]))
        self.assertFalse(pe.same_value("other", recorded["Password"]))
        self.assertTrue(pe.same_value("ann", recorded["User"]))


# ---------------------------------------------------------------
# TST-12: every place the crawler clicks, types or submits is listed
# ---------------------------------------------------------------

class WritePathsAreListed(unittest.TestCase):
    """A new click, fill or key press in the crawler, or a new caller of perform(), fails here until it is listed
    with a reason, so nobody adds a path that skips the write guard unnoticed."""

    ACTIONS = re.compile(r"\.(click|dblclick|fill|press|press_sequentially|type|check|uncheck|select_option|tap"
                         r"|set_input_files|dispatch_event)\(|\.(keyboard|mouse)\.(press|click|type|down|up)\(")
    # "Class.function" (or "function") -> why a direct browser action there is allowed
    DIRECT = {
        "_click_covered_spot": "perform()'s retry for a target under an overlay; same guarded step",
        "make_editable": "perform()'s helper that focuses a field before typing; same guarded step",
        "perform": "the one place a recorded action is carried out; callers below hold the write guard",
        "precheck": "a trial click (trial=True) only checks the target can be clicked; nothing is sent",
        "_covered": "a trial click (trial=True) only checks the target is not covered; nothing is sent",
        "dismiss_popups": "closes a popup by a real close control or Escape; tested in PopupCloserActs",
        "PageCrawl._run": "replay's Escape to go back out of a screen; sends no data",
    }
    # Helper modules with direct actions: "Class.function" -> why
    HELPERS = {
        "page_recorder.py": {
            "_run_script": "runs only inside a recording session, when the person starting the recording supplies "
                           "a script; the recorder is the person's own browser session, not a crawl, so no crawl "
                           "write guard applies",
        },
    }
    CALLERS = {
        "act": "every crawl action; blocks writes unless the config allows them",
        "run_login": "the sign-in steps of the configured identity; typing is refused off site",
        "PageCrawl._run": "replay of recorded steps; writes blocked unless authored or allowed",
    }

    @staticmethod
    def _owners(tree):
        """line -> (start line, dotted Class.function name) of the innermost function holding it."""
        import ast
        owner = {}

        def walk(node, path):
            for child in ast.iter_child_nodes(node):
                here = path
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    here = path + [child.name]
                    if not isinstance(child, ast.ClassDef):
                        for n in range(child.lineno, child.end_lineno + 1):
                            if n not in owner or owner[n][0] < child.lineno:
                                owner[n] = (child.lineno, ".".join(here))
                walk(child, here)
        walk(tree, [])
        return owner

    @classmethod
    def _functions(cls, path=None):
        import ast
        src = Path(path or crawler.__file__).read_text(encoding="utf-8")
        return src, cls._owners(ast.parse(src)), ast.parse(src)

    @classmethod
    def _code_lines(cls, src):
        """line number -> the line's code with comments dropped (tokenize, so a '#' inside a string such as a
        selector stays)."""
        import io
        import tokenize
        lines = dict(enumerate(src.splitlines(), 1))
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.COMMENT:
                row, col = tok.start
                lines[row] = lines[row][:col]
        return lines

    def _unlisted(self, src, listed):
        import ast
        owner = self._owners(ast.parse(src))
        found = {}
        for n, code in self._code_lines(src).items():
            if self.ACTIONS.search(code):
                found.setdefault(owner.get(n, (0, "<module>"))[1], []).append(n)
        return {f: ns for f, ns in found.items() if f not in listed}

    def test_direct_browser_actions_are_only_in_listed_functions(self):
        src = Path(crawler.__file__).read_text(encoding="utf-8")
        unlisted = self._unlisted(src, self.DIRECT)
        self.assertFalse(unlisted, "a browser action outside the listed places (add it with a reason, "
                                   "or send it through act()): %s" % unlisted)

    def test_helper_modules_direct_actions_are_listed(self):
        for name, listed in self.HELPERS.items():
            src = (Path(crawler.__file__).parent / name).read_text(encoding="utf-8")
            unlisted = self._unlisted(src, listed)
            self.assertFalse(unlisted, "%s: a browser action outside the listed places: %s" % (name, unlisted))
            self.assertEqual(set(listed) - set(self._unlisted(src, {})), set(), "a listed place has no action left")

    def test_perform_is_only_called_from_listed_functions(self):
        import ast
        _, owner, tree = self._functions()
        callers = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "perform":
                callers.add(owner.get(node.lineno, (0, "<module>"))[1])
        self.assertEqual(callers - set(self.CALLERS), set(), "perform() called from an unlisted place")

    def test_the_guard_catches_a_planted_call(self):
        planted = "def sneaky(page):\n    page.click('#buy')  # not hidden by this comment\n"
        self.assertEqual(self._unlisted(planted, {}), {"sneaky": [2]})
        hidden = "def sneaky2(page):\n    page.locator('#buy').click()\n"
        self.assertEqual(self._unlisted(hidden, {}), {"sneaky2": [2]}, "a '#' selector before the call")
        self.assertEqual(self._unlisted("def ok(page):\n    x = 1  # page.click('a')\n", {}), {})

    def test_a_listed_name_in_another_class_is_not_allowed(self):
        planted = "class Other:\n    def _run(self, page):\n        page.click('#x')\n"
        self.assertEqual(self._unlisted(planted, self.DIRECT), {"Other._run": [3]})


class ReplayBlocksWrites(unittest.TestCase):
    """The replay and sign-in paths carry out steps through perform(); under the write guard a click whose page
    posts data is stopped, as it is in act()."""

    @classmethod
    def setUpClass(cls):
        cls.playwright, cls.browser = _browser_or_skip(cls)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def test_a_step_performed_under_the_guard_sends_no_post(self):
        reached = []

        def server(route):
            reached.append(route.request.method)
            if route.request.resource_type == "document":
                route.fulfill(status=200, content_type="text/html", body=
                              "<button id=b onclick=\"fetch('/api/save', {method: 'POST'}).catch(() => {})\">Go</button>")
            else:
                route.fulfill(status=200, content_type="application/json", body="{}")

        context = self.browser.new_context()
        self.addCleanup(context.close)
        context.route("**/*", server)
        page = context.new_page()
        page.goto("http://app.test/")
        reached.clear()
        with crawler.ActivityWatch(page, block_writes=True):
            crawler.perform(page, {"type": "click", "target": {"css": "#b"}}, None, 2000)
        page.wait_for_timeout(200)
        self.assertNotIn("POST", reached)


if __name__ == "__main__":
    unittest.main()
