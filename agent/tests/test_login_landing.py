"""
The click that submits a user type's login (crawl_scans._login_landing, login_of): when the crawl recorded no
result for it (its Sign in click is a denied action, so there is no transition out of the login page) the
route goes on to the page the signed-in user lands on - the crawl config's start URL - instead of staying on
the login page. A recorded transition decides first; a step shown only on the login state stays there.

    .venv\\Scripts\\python.exe -m unittest agent.tests.test_login_landing -v
"""

import json
import os
import shutil
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = os.path.dirname(os.path.abspath(__file__))
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import crawl_scans  # noqa: E402
from test_discovery import Crawl, element  # noqa: E402

SUBMIT = '[data-testid="login-submit"]'


def with_selectors(key, tag, label, *selectors, href=None):
    found = element(key, tag, label, href)
    found["element"]["selectors"] = [{"selector": selector} for selector in selectors]
    return found


class LoginLanding(Crawl):
    """A login page (no user type), the signed-in home page (user type "customer") and a page its link opens."""

    def setUp(self):
        super().setUp()
        self.page("login", "http://x/login", [
            element("heading", "h1", "Sign in to Online Portal"),
            element("tagline", "p", "Your orders, your way"),
            element("usernameInput", "input", "Username"),
            element("passwordInput", "input", "Password"),
            with_selectors("signInButton", "button", "Sign in", SUBMIT, "role=button[name=\"Sign in\"s]"),
            with_selectors("helpButton", "button", "Help", '[data-testid="login-help"]')])
        self.page("home", "http://x/", [
            element("greeting", "span", "Welcome back to Demo Shop"),
            element("yourOrders", "h2", "Your orders"),
            element("openPlan", "a", "Open a Plan", "http://x/plans/open")], identity="customer")
        self.page("open-plan", "http://x/plans/open", [element("heading", "h1", "Open a Plan")], identity="customer")
        self.login = crawl_scans.login_of(
            {"start_url": "http://x/", "identities": {"customer": {"login": [
                {"type": "fill", "target": {"css": "[data-testid='login-username']"}, "value": "avery"},
                {"type": "click", "target": {"css": f"[data-testid='login-submit']"}}]}}}, "customer")

    def page(self, name, url, elements, identity=None):
        if (self.crawl / name).exists():
            shutil.rmtree(self.crawl / name)
        super().page(name, url, elements)
        path = self.crawl / name / "crawl_report.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**report, "identity": identity}), encoding="utf-8")

    def case(self, *steps):
        return {"objective": "Sign in on http://x/login", "identity": "customer", "steps": [
            {"step": 1, "action": "Open", "description": "Open the application \"http://x/login\""},
            {"step": 2, "action": "Enter", "description": "Enter \"avery\" in the \"Username\" field", "data": "avery"},
            *[{"step": n, "action": action, "description": text} for n, (action, text) in enumerate(steps, start=3)]]}

    def route(self, case, login="default"):
        step_states = []
        _, route, unmatched, _, _ = crawl_scans.select_for_test(
            case, self.crawl, identity="customer", step_states=step_states,
            login=self.login if login == "default" else login)
        return route, unmatched, {s["step"]: s for s in step_states}

    def test_the_login_config_names_its_submit_button_and_the_landing_url(self):
        self.assertEqual(self.login, {"submit": ['[data-testid="login-submit"]'], "landing_url": "http://x/"})
        self.assertIsNone(crawl_scans.login_of({"start_url": "http://x/", "identities": {"customer": {}}}, "customer"))
        self.assertIsNone(crawl_scans.login_of({"identities": {"customer": {"login": [
            {"type": "click", "target": {"css": "#go"}}]}}}, "customer"), "no start URL: no landing page")

    def test_a_sign_in_the_crawl_has_no_result_for_goes_on_to_the_landing_page(self):
        route, unmatched, states = self.route(self.case(("Click", "Click on the \"Sign in\" button"),
                                                       ("Verify", "Verify \"Your orders\" is shown")))
        self.assertEqual(unmatched, [], route)
        self.assertEqual((states[3]["page"], states[3]["how"]), ("home", crawl_scans.LOGIN_LANDING), route)
        self.assertEqual(states[3]["element_scan"].endswith("1.scan.json"), True)
        self.assertTrue(states[3]["element_scan"].replace("\\", "/").split("/")[-3] == "login",
                        "the element clicked is the login page's")
        self.assertEqual((states[4]["page"], states[4]["how"]), ("home", "current state"), route)

    def test_without_the_login_the_route_stays_on_the_login_page(self):
        route, _, states = self.route(self.case(("Click", "Click on the \"Sign in\" button"),
                                                ("Verify", "Verify \"Your orders\" is shown")), login=None)
        self.assertEqual((states[3]["page"], states[4]["page"]), ("login", "login"), route)

    def test_a_click_on_another_button_of_the_login_page_stays(self):
        route, _, states = self.route(self.case(("Click", "Click on the \"Help\" button")))
        self.assertEqual(states[3]["page"], "login", route)

    def test_a_step_shown_only_on_the_login_state_stays_there(self):
        # A wrong password and its error: the message is on the login page, not on the landing page.
        self.page("login", "http://x/login", [
            element("usernameInput", "input", "Username"),
            with_selectors("signInButton", "button", "Sign in", SUBMIT),
            element("failed", "div", "Sign-in failed. Enter your credentials")])
        route, _, states = self.route(self.case(("Click", "Click on the \"Sign in\" button"),
                                                ("Verify", "Verify \"Sign-in failed\" is shown")))
        self.assertEqual((states[3]["page"], states[4]["page"]), ("login", "login"), route)

    def test_a_result_the_crawl_recorded_decides_first(self):
        # The crawl pressed Sign in and kept the state it led to (a second state of the login page).
        folder = self.crawl / "login"
        (folder / "scans" / "2.scan.json").write_text(json.dumps({"meta": {"url": "http://x/login"}, "elements": [
            element("failed", "div", "Sign-in failed")]}), encoding="utf-8")
        states = json.loads((folder / "states.json").read_text(encoding="utf-8"))
        states.append({"state_id": "login2", "n": 2, "url": "http://x/login", "scan": "scans/2.scan.json", "depth": 1,
                       "reached_by": 1, "parent": "login1"})
        (folder / "states.json").write_text(json.dumps(states), encoding="utf-8")
        (folder / "transitions.json").write_text(json.dumps([
            {"id": 1, "from_state": "login1", "to_state": "login2", "status": "ok",
             "action": {"type": "click", "element_key": "signInButton", "name": "Sign in"}}]), encoding="utf-8")
        route, _, states = self.route(self.case(("Click", "Click on the \"Sign in\" button")))
        self.assertEqual((states[3]["page"], states[3]["how"]), ("login", "the crawl's transition"), route)


if __name__ == "__main__":
    unittest.main()
