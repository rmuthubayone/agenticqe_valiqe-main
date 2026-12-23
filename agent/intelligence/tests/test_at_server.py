"""
ARC-05: features that open a window on the VALIQE server's screen (the recorder, the scan browser, signing in by
hand, the SAP spy, a visible browser) work only for a person at the server's machine. One decision
(qeip/at_server.py): the request's address is a loopback one; behind a trusted proxy, the address it forwards.
Elsewhere the server refuses with a plain message (409, detail feature) and the screens turn the control off
beforehand, saying what the person gets instead.

A request from another computer is made here by a forwarding header from a proxy nobody trusted: such a request
is never taken as at the server.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_at_server.py -v
"""

import unittest
from types import SimpleNamespace
from unittest import mock

import helpers
from qeip import at_server
from qeip.web import ApiError
from test_access_control import Portal
from test_testcases import with_pipeline_code

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover - the venv has it
    sync_playwright = None

AWAY = {"X-Forwarded-For": "203.0.113.9"}       # a documentation address: another computer


def req(client, headers=None):
    return SimpleNamespace(client=client, headers=headers or {})


class Settings:
    def __init__(self, trusted=""):
        self.trusted = trusted

    def get(self, key):
        return self.trusted if key == at_server.SETTING else None


class DecisionTests(unittest.TestCase):
    def test_the_servers_own_addresses_are_at_the_server(self):
        for client in ("127.0.0.1", "127.0.0.5", "::1", "::ffff:127.0.0.1"):
            self.assertTrue(at_server.at_server(req(client), Settings()), client)

    def test_another_computer_is_not(self):
        for client in ("10.0.0.7", "192.168.1.20", "203.0.113.9", "", "not an address"):
            self.assertFalse(at_server.at_server(req(client), Settings()), client)

    def test_a_request_forwarded_by_a_proxy_nobody_trusted_is_never_at_the_server(self):
        """A proxy on the server's own machine makes every request look local: forwarding headers say otherwise."""
        self.assertFalse(at_server.at_server(req("127.0.0.1", AWAY), Settings()))
        self.assertFalse(at_server.at_server(req("127.0.0.1", {"Forwarded": "for=203.0.113.9"}), Settings()))

    def test_a_trusted_proxy_tells_the_address_it_forwards(self):
        trusted = Settings("10.0.0.5, 10.1.0.0/16")
        self.assertFalse(at_server.at_server(req("10.0.0.5", AWAY), trusted))
        self.assertTrue(at_server.at_server(req("10.0.0.5", {"X-Forwarded-For": "127.0.0.1"}), trusted))
        # proxies in a row: the last address that is not a trusted proxy is the person's
        chain = {"X-Forwarded-For": "203.0.113.9, 10.1.2.3"}
        self.assertEqual(str(at_server.client_address(req("10.0.0.5", chain), trusted.trusted)), "203.0.113.9")
        # an address the browser itself wrote in first cannot make it local
        spoofed = {"X-Forwarded-For": "127.0.0.1, 203.0.113.9"}
        self.assertFalse(at_server.at_server(req("10.0.0.5", spoofed), trusted))
        self.assertTrue(at_server.at_server(req("127.0.0.1"), trusted), "no forwarding: the request's own address")

    def test_a_call_made_inside_the_portal_is_at_the_server(self):
        self.assertTrue(at_server.at_server(SimpleNamespace(headers={}), Settings()), "no address: not over the network")

    def test_every_post_added_after_install_is_checked_and_keeps_its_arguments(self):
        added = {}

        class Collect:                                   # a router that only adds (as some tests use)
            def add(self, method, pattern, fn):
                added[(method, pattern)] = fn

        router = Collect()
        at_server.install(router, SimpleNamespace(settings=Settings()))
        router.add("POST", "/api/record", lambda req, *args: ("ran", args))
        handler = added[("POST", "/api/record")]
        away = SimpleNamespace(client="203.0.113.9", headers={}, _body=b"{}", json=lambda: {})
        with self.assertRaises(ApiError) as refused:
            handler(away)
        self.assertEqual(refused.exception.status, 409)
        self.assertEqual(handler(SimpleNamespace(headers={}, _body=b""), "x"), ("ran", ("x",)))

    def test_a_body_asking_for_a_visible_browser(self):
        """Judged as the routes judge it: headed is any true value (bool(headed)), browser is "headed"."""
        for body in ({"headed": True}, {"headed": 1}, {"headed": "yes"}, {"browser": "headed"},
                     {"options": {"headed": True}}, {"params": {"browser": "headed"}},
                     {"changes": {"headed": True}},                                  # an agent settings default
                     {"schedules": [{"name": "nightly", "params": {"browser": "headed"}}]}):  # a saved schedule
            self.assertTrue(at_server.asks_for_screen(body), body)
        for body in ({}, {"headed": False}, {"headed": 0}, {"headed": ""}, {"headed": None},
                     {"browser": "headless"}, {"browser": "Headed"}, {"options": {"headed": False}}, [], None):
            self.assertFalse(at_server.asks_for_screen(body), body)

    def test_a_command_showing_a_window(self):
        self.assertTrue(at_server.shows_window(["crawler.py", "--headed"]))
        self.assertTrue(at_server.shows_window(["robot", "--variable", "HEADLESS:False", "suite.robot"]))
        self.assertTrue(at_server.shows_window(["npx", "playwright", "test"], {"QE_BROWSER": "headed"}))
        self.assertFalse(at_server.shows_window(["orchestrator.py", "--headless"], {"QE_BROWSER": "headless"}))
        self.assertFalse(at_server.shows_window(["robot", "--variable", "HEADLESS:True"]))

    def test_a_job_showing_a_window_is_refused_only_for_a_request_from_another_computer(self):
        at_server.check_job("crawl", ["crawler.py", "--headed"])        # no request: the server itself (a schedule)
        token = at_server._AWAY.set(True)
        try:
            with self.assertRaises(ApiError) as refused:
                at_server.check_job("crawl", ["crawler.py", "--headed"])
            self.assertEqual((refused.exception.status, refused.exception.detail["feature"]), (409, "headed"))
            at_server.check_job("crawl", ["crawler.py"])
            with self.assertRaises(ApiError):
                at_server.check_request({"tests": "all", "browser": "headed"})
        finally:
            at_server._AWAY.reset(token)
        self.assertFalse(at_server.away(), "set only while the request is answered")

    def test_the_wrapper_says_away_while_the_handler_runs(self):
        added = {}

        class Collect:
            def add(self, method, pattern, fn):
                added[(method, pattern)] = fn

        router = Collect()
        at_server.install(router, SimpleNamespace(settings=Settings()))
        router.add("POST", "/api/x", lambda req: at_server.away())
        body = lambda: {}                                                                   # noqa: E731
        self.assertTrue(added[("POST", "/api/x")](SimpleNamespace(client="203.0.113.9", headers={}, _body=b"{}", json=body)))
        self.assertFalse(added[("POST", "/api/x")](SimpleNamespace(client="127.0.0.1", headers={}, _body=b"{}", json=body)))
        self.assertFalse(at_server.away())


class RouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = paths = cls._repo.__enter__()
        with_pipeline_code(paths)
        helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
        cls.portal = Portal(paths)
        cls.p = cls.portal.p
        cls.admin = cls.portal.first_admin()     # another computer reaches VALIQE only with sign-in on (SEC-67)

    @classmethod
    def tearDownClass(cls):
        cls.portal.close()
        cls._repo.__exit__(None, None, None)

    def call(self, *args, **kwargs):
        kwargs.setdefault("cookie", self.admin)
        return self.portal.call(*args, **kwargs)

    def refused(self, path, body, feature):
        status, answer, _ = self.call(path, "POST", body, headers=AWAY)
        self.assertEqual(status, 409, (path, answer))
        self.assertEqual(answer["detail"], {"at_server": False, "feature": feature})
        self.assertIn("VALIQE server", answer["error"])
        self.assertIn(at_server.FEATURES[feature]["instead"], answer["error"], "it says what the person gets instead")
        return answer

    def not_refused_for_place(self, path, body, headers=None):
        status, answer, _ = self.call(path, "POST", body, headers=headers)
        self.assertFalse(status == 409 and isinstance(answer, dict) and (answer.get("detail") or {}).get("at_server") is False,
                         (path, status, answer))

    def test_where_tells_the_screens(self):
        here = self.call("/api/where")[1]
        away = self.call("/api/where", headers=AWAY)[1]
        self.assertTrue(here["at_server"])
        self.assertFalse(away["at_server"])
        self.assertEqual(set(away["features"]), set(at_server.FEATURES))
        self.assertTrue(all(f["message"] for f in away["features"].values()))

    def test_the_recorder_and_the_scan_browser_open_nothing_from_another_computer(self):
        with mock.patch.object(self.p.page_scans, "open_browser") as opened, \
                mock.patch.object(self.p, "submit", return_value=["job-1"]) as submitted:
            self.refused("/api/record", {"app": "demo", "scenario": "Save"}, "record")
            self.refused("/api/scan-browser/open", {"app": "demo"}, "scan_browser")
            self.assertFalse(opened.called, "no browser opened")
            self.assertFalse(submitted.called, "no recorder job queued")
            # at the server: as before
            self.not_refused_for_place("/api/record", {"app": "demo", "scenario": "Save"})
            self.assertTrue(submitted.called)

    def test_the_sap_spy_is_turned_on_only_at_the_server_and_off_from_anywhere(self):
        with mock.patch.object(self.p.sap_spy, "spy", return_value={"on": False}) as spy, \
                mock.patch.object(self.p.sap_spy, "highlight", return_value={"highlighted": None}):
            self.refused("/api/sap-spy/spy", {"on": True, "mode": "record"}, "sap_spy")
            self.refused("/api/sap-spy/highlight", {"id": "wnd[0]/usr/btnSave"}, "sap_spy")
            self.assertFalse(spy.called)
            self.not_refused_for_place("/api/sap-spy/spy", {"on": False}, headers=AWAY)
            self.not_refused_for_place("/api/sap-spy/highlight", {"id": None}, headers=AWAY)
            self.not_refused_for_place("/api/sap-spy/spy", {"on": True})

    def test_a_visible_browser_is_refused_from_another_computer_and_headless_goes_ahead(self):
        with mock.patch.object(self.p, "submit", return_value=["job-1"]) as submitted:
            self.refused("/api/crawl", {"app": "demo", "headed": True}, "headed")
            self.refused("/api/run", {"app": "demo", "tests": ["t1"], "browser": "headed"}, "headed")
            self.refused("/api/build", {"app": "demo", "tests": ["t1"], "end_at": "run", "browser": "headed"}, "headed")
            self.refused("/api/e2e/scenarios/x/run", {"mode": "run", "browser": "headed"}, "headed")
            self.assertFalse(submitted.called)
            self.not_refused_for_place("/api/crawl", {"app": "demo", "headed": False}, headers=AWAY)
            self.not_refused_for_place("/api/run", {"app": "demo", "tests": ["t1"], "browser": "headless"}, headers=AWAY)
            self.not_refused_for_place("/api/crawl", {"app": "demo", "headed": True})

    def test_a_scenario_run_asking_for_the_browser_with_any_true_value_is_refused(self):
        """The route takes bool(headed): 1 and "yes" start a headed run, so they are refused from away too."""
        with mock.patch.object(self.p.e2e, "run", return_value={"job": "job-1"}) as started, \
                mock.patch.object(self.p.e2e, "project", return_value=self.p.paths.repo):
            for headed in (True, 1, "yes"):
                self.refused("/api/e2e/scenarios/s1/run", {"mode": "run", "headed": headed}, "headed")
            self.assertFalse(started.called, "no run started on the server's screen")
            self.not_refused_for_place("/api/e2e/scenarios/s1/run", {"mode": "run", "headed": False}, headers=AWAY)
            self.assertEqual(started.call_args[0][1]["headed"], False)

    def test_a_screen_route_with_a_body_that_is_not_an_object_is_still_refused(self):
        with mock.patch.object(self.p.page_scans, "open_browser") as opened, \
                mock.patch.object(self.p, "submit", return_value=["job-1"]) as submitted:
            self.refused("/api/record", [], "record")
            self.refused("/api/scan-browser/open", [], "scan_browser")
            self.refused("/api/scan-browser/open", "text", "scan_browser")
            self.assertFalse(opened.called or submitted.called)

    def test_build_again_from_another_computer_does_not_take_the_earlier_runs_visible_browser(self):
        """Build again copies the earlier run's options: a visible browser is refused before any job is made."""
        store = self.p.store
        build = store.create_job("build", app="demo", title="build of t1", params={"tests": ["t1"], "app": "demo"})
        store.create_job("run", app="demo", title="run of t1",
                         params={"after_build": build, "options": {"mode": "live", "browser": "headed"}})
        before = len(store.list_jobs(limit=1000))
        status, answer, _ = self.call(f"/api/build/{build}/again", "POST", {}, headers=AWAY)
        self.assertEqual(status, 409, answer)
        self.assertEqual(answer["detail"], {"at_server": False, "feature": "headed"})
        self.assertEqual(len(store.list_jobs(limit=1000)), before, "no job made")
        # at the server, the same build is taken again (its commands are made: no refusal for the place)
        with mock.patch.object(self.p, "_framework_req", side_effect=ValueError({"tests": "stop here"})) as built:
            status, answer, _ = self.call(f"/api/build/{build}/again", "POST", {})
        self.assertTrue(built.called, (status, answer))
        self.assertEqual(built.call_args[0][0].get("browser"), "headed")

    def test_a_visible_browser_from_the_agent_settings_default_is_refused_from_another_computer(self):
        """The request does not ask for it, the command made from the default does: refused before it is queued."""
        spec = ("Crawl demo", ["crawler.py", "--config", "c.json", "--headed"], {}, {"app": "demo", "options": {}})
        before = len(self.p.store.list_jobs(limit=1000))
        with mock.patch.object(self.p.commands, "crawl", return_value=[spec]):
            status, answer, _ = self.call("/api/crawl", "POST", {"app": "demo"}, headers=AWAY)
        self.assertEqual(status, 409, answer)
        self.assertEqual(answer["detail"], {"at_server": False, "feature": "headed"})
        self.assertEqual(len(self.p.store.list_jobs(limit=1000)), before, "no job made")

    def test_a_job_queued_for_a_request_from_another_computer_is_checked_by_the_runner(self):
        """Every way into the job runner (a suite run, a scenario run) is checked, not only Platform.submit."""
        before = len(self.p.store.list_jobs(limit=1000))
        token = at_server._AWAY.set(True)
        try:
            with self.assertRaises(ApiError):
                self.p.runner.submit("suite", ["npx", "playwright", "test"], cwd=self.paths.repo,
                                     env={"QE_BROWSER": "headed"})
        finally:
            at_server._AWAY.reset(token)
        self.assertEqual(len(self.p.store.list_jobs(limit=1000)), before)

    def test_saving_a_visible_browser_as_a_default_or_in_a_schedule_is_refused_from_another_computer(self):
        with mock.patch.object(self.p.agent_cfg, "save") as saved, \
                mock.patch.object(self.p.settings, "save_schedules") as scheduled:
            status, answer, _ = self.call("/api/agents/crawler", "PUT", {"changes": {"headed": True}}, headers=AWAY)
            self.assertEqual((status, answer["detail"]["feature"]), (409, "headed"), answer)
            status, answer, _ = self.call("/api/settings", "PUT", {"schedules": [
                {"name": "nightly", "kind": "run", "time": "02:00", "params": {"browser": "headed"}}]}, headers=AWAY)
            self.assertEqual((status, answer["detail"]["feature"]), (409, "headed"), answer)
            self.assertFalse(saved.called or scheduled.called)

    def test_signing_in_by_hand_only_at_the_server_and_by_its_login_steps_from_anywhere(self):
        identities = {"identities": [{"name": "clerk", "manual_sign_in": True},
                                     {"name": "robot", "manual_sign_in": False}]}
        with mock.patch.object(self.p.apps, "identities", return_value=identities), \
                mock.patch.object(self.p, "submit", return_value=["job-1"]) as submitted:
            self.refused("/api/sign-in", {"app": "demo", "identity": "clerk"}, "manual_sign_in")
            self.assertFalse(submitted.called)
            self.not_refused_for_place("/api/sign-in", {"app": "demo", "identity": "robot"}, headers=AWAY)
            self.not_refused_for_place("/api/sign-in", {"app": "demo", "identity": "clerk"})

    def test_a_trusted_proxy_setting_is_honoured(self):
        with mock.patch.object(self.p.settings, "get", side_effect=lambda key, *a: "127.0.0.1"
                               if key == at_server.SETTING else self.p.settings.__class__.get(self.p.settings, key, *a)):
            self.assertFalse(self.call("/api/where", headers=AWAY)[1]["at_server"])
            self.assertTrue(self.call("/api/where", headers={"X-Forwarded-For": "127.0.0.1"})[1]["at_server"])


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class ScreenTests(unittest.TestCase):
    """The screens, from another computer: the control is off and the note says what to do instead."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        paths = cls._repo.__enter__()
        with_pipeline_code(paths)
        from qeip.api import Platform, register_routes
        from qeip.web import Router, make_server
        import threading
        cls.p = Platform(paths, start_threads=False)
        cls.p.page_scans.tabs = lambda: {"port": 0, "open": False, "tabs": []}      # no scan browser here
        router = Router()
        register_routes(router, cls.p)
        cls.server = make_server(router, helpers.PLATFORM / "ui", port=0)
        cls.p.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.p.port}/"
        cls.p.auth.create_user("ann", "a long secret 1", platform_admin=True)   # sign-in on (SEC-67)
        cls.token = cls.p.auth.login("ann", "a long secret 1")[0]
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.p.close()
        cls._repo.__exit__(None, None, None)

    def screen(self, route, away, selector):
        context = self.browser.new_context(extra_http_headers=AWAY if away else {})
        from qeip.auth import COOKIE
        context.add_cookies([{"name": COOKIE, "value": self.token, "url": self.base}])
        context.add_init_script("localStorage.setItem('qeip.app', 'demo')")
        page = context.new_page()
        try:
            page.goto(f"{self.base}?away={int(away)}{route}")
            page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
            control = page.locator(selector).first
            control.wait_for(state="attached", timeout=10000)
            page.wait_for_timeout(500)                       # /api/where answered
            notes = page.locator("[data-server-note]")
            return control.is_disabled(), notes.count(), (notes.first.inner_text() if notes.count() else "")
        finally:
            context.close()

    def test_the_recorder_and_scan_browser_buttons_say_why_they_are_off(self):
        for route, selector, feature in (("#/disc/recorder", "[data-start]", "record"),
                                         ("#/disc/scan", "[data-open-browser]", "scan_browser")):
            off, notes, text = self.screen(route, True, selector)
            self.assertTrue(off, f"{route}: off from another computer")
            self.assertEqual(notes, 1)
            self.assertIn("On the VALIQE server only", text)
            self.assertIn(at_server.FEATURES[feature]["instead"], text)
            off, notes, _ = self.screen(route, False, selector)
            self.assertFalse(off, f"{route}: on at the server")
            self.assertEqual(notes, 0)

    def test_the_crawl_forms_show_the_browser_box_is_off_from_another_computer(self):
        off, notes, _ = self.screen("#/disc/crawl", True, '[data-f="headed"]')
        self.assertTrue(off)
        self.assertEqual(notes, 1)
        off, notes, _ = self.screen("#/disc/crawl", False, '[data-f="headed"]')
        self.assertFalse(off)


if __name__ == "__main__":
    unittest.main()
