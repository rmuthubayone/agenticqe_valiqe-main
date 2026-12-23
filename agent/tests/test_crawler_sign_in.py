"""
Sign-in and roles (GAP-11): an authenticator code from a TOTP secret, a saved session reused until it expires (its
folder git-ignored), the wait for a person configurable, a session that ran out (HTTP 401 or the sign-in page where
a page was) signed in again once and the page opened again - never a loop - and each role's pages linked to the same
page of the other roles.

Local pages only (a loopback server in this module); nothing outside is opened.

Run (worktree root, Git Bash):
    python -m unittest agent.tests.test_crawler_sign_in -v
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawler  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
from crawl_store import ROLES, CrawlStore  # noqa: E402

RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"     # base32 of "12345678901234567890" (RFC 6238 test key)


class TempDirCase(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sign_in_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)


class TestAuthenticatorCode(unittest.TestCase):

    def test_the_code_is_the_rfc_6238_one(self):
        self.assertEqual(crawler.totp_code(RFC_SECRET, at=59, digits=8), "94287082")
        self.assertEqual(crawler.totp_code(RFC_SECRET, at=1111111109, digits=8), "07081804")
        self.assertEqual(crawler.totp_code(RFC_SECRET.lower(), at=59), "287082", "6 digits, any letter case")

    def test_a_login_step_types_the_current_code_of_the_named_secret(self):
        with mock.patch.dict(crawler._SECRETS, {"mfa": RFC_SECRET}, clear=False), \
                mock.patch.object(crawler.time, "time", return_value=59):
            self.assertEqual(crawler.resolve_secrets("${totp:mfa}"), "287082")
        with mock.patch.dict(crawler._SECRETS, {"mfa": RFC_SECRET, "mfa.digits": "8"}, clear=False), \
                mock.patch.object(crawler.time, "time", return_value=59):
            self.assertEqual(crawler.resolve_secrets("${totp:mfa}"), "94287082")

    def test_a_missing_authenticator_secret_stops_the_login_steps(self):
        with self.assertRaises(crawler.MissingSecret):
            crawler.resolve_secrets("${totp:no_such_secret_here}")
        self.assertFalse(crawler.secrets_available([{"type": "fill", "value": "${totp:no_such_secret_here}"}]))


    def test_the_code_typed_is_hidden_like_a_secret_in_what_is_written(self):
        # SEC-60: the code is no credentials-file value, yet a scan of the field or a log line must not keep it.
        with mock.patch.dict(crawler._SECRETS, {"mfa": RFC_SECRET}, clear=False),                 mock.patch.object(crawler.time, "time", return_value=59):
            code = crawler.resolve_secrets("${totp:mfa}")
            written = json.dumps(crawler.redact({"value": code, "log": f"typed {code}", "key": RFC_SECRET}))
        self.assertNotIn(code, written)
        self.assertNotIn(RFC_SECRET, written)
        self.assertIn("${totp:mfa}", written)

    def test_the_settings_of_an_authenticator_secret_are_not_hidden_as_secrets(self):
        # GAP-44: a scanned field whose whole value is "6" or "30" is not a secret reference; the key and the
        # other credentials stay hidden.
        values = {"mfa": RFC_SECRET, "mfa.digits": "6", "mfa.period": "30", "password": "hunter2!"}
        with mock.patch.dict(crawler._SECRETS, values, clear=False):
            shown = crawler.redact({"fields": [{"value": "6"}, {"value": "30"}, {"value": RFC_SECRET},
                                               {"value": "hunter2!"}]})
            self.assertEqual(crawler.resolve_secrets("${totp:mfa}"), crawler.totp_code(RFC_SECRET))
        self.assertEqual([f["value"] for f in shown["fields"]],
                         ["6", "30", "${secret:mfa}", "${secret:password}"])

    def test_sec66_a_real_credential_named_like_a_setting_stays_hidden(self):
        # "pin" is no authenticator key, so "pin.period" is a credential; "mfa.period" beside a key stays a setting
        values = {"pin": "4821", "pin.period": "7755", "mfa": RFC_SECRET, "mfa.period": "30"}
        with mock.patch.dict(crawler._SECRETS, values, clear=False):
            shown = crawler.redact({"fields": [{"value": "7755"}, {"value": "4821"}, {"value": "30"}]})
        self.assertEqual([f["value"] for f in shown["fields"]], ["${secret:pin.period}", "${secret:pin}", "30"])

    def test_a_secret_that_is_no_key_is_named_never_shown(self):
        with mock.patch.dict(crawler._SECRETS, {"mfa": "not base32 at all 1!"}, clear=False):
            with self.assertRaises(crawler.MissingSecret) as raised:
                crawler.resolve_secrets("${totp:mfa}")
        self.assertIn("'mfa'", str(raised.exception))
        self.assertNotIn("base32 at all", str(raised.exception))


class TestSavedSession(TempDirCase):

    def test_a_session_whose_cookies_have_all_expired_is_not_used(self):
        now = 2_000_000_000
        self.assertEqual(crawler.session_expired({"cookies": [{"name": "a", "expires": now - 1}]}, now=now),
                         "its cookies have expired")
        self.assertIsNone(crawler.session_expired({"cookies": [{"name": "a", "expires": now - 1},
                                                               {"name": "b", "expires": now + 60}]}, now=now))
        self.assertIsNone(crawler.session_expired({"cookies": [{"name": "a", "expires": -1}]}, now=now),
                          "a browser-session cookie has no expiry time")

    def test_a_session_older_than_the_identitys_hours_is_not_used(self):
        now = 2_000_000_000
        self.assertIn("2 h", crawler.session_expired({"cookies": []}, saved_at=now - 3 * 3600, max_hours=2, now=now))
        self.assertIsNone(crawler.session_expired({"cookies": []}, saved_at=now - 3600, max_hours=2, now=now))

    def test_a_session_of_session_cookies_only_has_an_age_limit_by_default(self):
        # GAP-75: its cookies never expire, so without session_max_hours it was used for ever.
        path = crawler.write_session(self.tmp / "sessions" / "app_member.json",
                                     {"cookies": [{"name": "sid", "value": "x", "expires": -1}], "origins": []})
        crawl = crawler.PageCrawl.__new__(crawler.PageCrawl)
        crawl.config = {"app": "app", "sessions_dir": str(self.tmp / "sessions")}
        crawl.identity_name, crawl.run_state = "member", crawler.new_run_state()
        crawl.identity = {}
        self.assertIsNotNone(crawl._identity_session(), "a fresh one is used")
        old = time.time() - (crawler.SESSION_MAX_HOURS + 1) * 3600
        os.utime(path, (old, old))
        crawl.run_state = crawler.new_run_state()
        self.assertIsNone(crawl._identity_session())
        crawl.identity, crawl.run_state = {"session_max_hours": 0}, crawler.new_run_state()
        self.assertIsNotNone(crawl._identity_session(), "0: no limit")

    def test_a_broken_session_file_is_no_session_and_a_write_leaves_no_temp_file(self):
        # BUG-96: a half-written file (a kill mid-write) failed every signed-in page with a JSONDecodeError.
        path = crawler.write_session(self.tmp / "sessions" / "app_member.json", {"cookies": []})
        self.assertEqual([p.name for p in path.parent.glob("*.tmp")], [], "written through a temporary file")
        path.write_text('{"cookies": [{"na', encoding="utf-8")
        crawl = crawler.PageCrawl.__new__(crawler.PageCrawl)
        crawl.config = {"app": "app", "sessions_dir": str(self.tmp / "sessions")}
        crawl.identity_name, crawl.run_state = "member", crawler.new_run_state()
        crawl.identity = {}
        self.assertIsNone(crawl._identity_session())

    def test_the_sessions_folder_ignores_everything_in_it(self):
        path = crawler.write_session(self.tmp / "sessions" / "app_member.json", {"cookies": []})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"cookies": []})
        self.assertIn("*", (self.tmp / "sessions" / ".gitignore").read_text(encoding="utf-8").splitlines())

    def test_a_folder_with_its_own_gitignore_gets_star_added(self):
        # SEC-60 / NEW-34: a sessions_dir whose .gitignore was there before (and ignores other things) still
        # ignores everything in it: '*' is added, once.
        folder = self.tmp / "sessions"
        folder.mkdir()
        (folder / ".gitignore").write_text("*.log", encoding="utf-8")
        crawler.write_session(folder / "app_member.json", {"cookies": []})
        lines = (folder / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("*.log", lines)
        self.assertIn("*", lines)
        crawler.write_session(folder / "app_member.json", {"cookies": []})
        self.assertEqual((folder / ".gitignore").read_text(encoding="utf-8").splitlines().count("*"), 1)

    def test_a_session_git_would_not_ignore_is_not_written(self):
        folder = self.tmp / "kept"
        with crawl_patch.object(crawler, "_git_ignored", return_value=False):
            with self.assertRaises(RuntimeError) as raised:
                crawler.write_session(folder / "app_member.json", {"cookies": [{"name": "sid", "value": "s3"}]})
        self.assertFalse((folder / "app_member.json").exists())
        self.assertIn("app_member.json", str(raised.exception))
        self.assertNotIn(str(folder), str(raised.exception), "the file is named, not its folder")

    def test_the_wait_for_a_person_is_configurable(self):
        self.assertEqual(crawler.sign_in_wait_minutes({}), 5)
        self.assertEqual(crawler.sign_in_wait_minutes({"sign_in_wait_minutes": 12}), 12)
        self.assertEqual(crawler.sign_in_wait_minutes({"sign_in_wait_minutes": 12}, {"sign_in_wait_minutes": 20}), 20)
        self.assertEqual(crawler.sign_in_wait_minutes({"sign_in_wait_minutes": 12}, {}, given=1.5), 1.5)


def page_folder(root, folder, url):
    store = CrawlStore(root)
    files = store.page(folder)
    files.make_dir()
    files.write("crawl_report.json", json.dumps({"page": folder, "entry_url": url, "finished": True}))


class TestRoles(TempDirCase):

    def test_the_same_page_of_each_role_is_linked_in_every_roles_crawl(self):
        config = {"app": "shop", "start_url": "http://127.0.0.1:9/", "identities": {"member": {}, "admin": {}}}
        guest, member = self.tmp / "shop", self.tmp / "shop_member"
        page_folder(guest, "home", "http://127.0.0.1:9/")
        page_folder(guest, "catalog", "http://127.0.0.1:9/catalog?utm_source=x")
        page_folder(member, "home", "http://127.0.0.1:9/")
        page_folder(member, "orders", "http://127.0.0.1:9/orders")
        linked = crawler.link_roles({**config, "identity": "member"}, member)
        self.assertEqual(linked["roles"], {"guest": "shop", "member": "shop_member"}, "no admin crawl: not listed")
        by_url = {p["url"]: p["roles"] for p in linked["pages"]}
        self.assertEqual(by_url["http://127.0.0.1:9/"], {"guest": "home", "member": "home"})
        self.assertEqual(by_url["http://127.0.0.1:9/orders"], {"member": "orders"}, "what only a member sees")
        self.assertEqual(by_url["http://127.0.0.1:9/catalog?utm_source=x"], {"guest": "catalog"})
        self.assertEqual(CrawlStore(guest).read_json(ROLES), linked, "written into each role's crawl")
        self.assertEqual(CrawlStore(member).read_json(ROLES), linked)


# ---------------------------------------------------------------
# In a browser: a session that ran out
# ---------------------------------------------------------------

class AppHandler(BaseHTTPRequestHandler):
    """/login sets the cookie its ?code says; /account answers 401 and /profile sends to /login unless sid=ok."""

    hits = []
    login_code = "ok"
    accepted = {"ok"}        # the session codes the server takes
    expire_at = None         # a path whose first request ends the session (the server takes "new" from then on)

    def _send(self, status, body="", headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))

    def do_GET(self):
        AppHandler.hits.append(self.path)
        if AppHandler.expire_at and self.path.startswith(AppHandler.expire_at):
            AppHandler.expire_at, AppHandler.accepted, AppHandler.login_code = None, {"new"}, "new"
        signed = any(f"sid={code}" in (self.headers.get("Cookie") or "") for code in AppHandler.accepted)
        if self.path.startswith("/login"):
            self._send(200, "<html><body><h1>Members</h1><button id='go' onclick=\"document.cookie='sid="
                       + AppHandler.login_code + "; path=/'; document.body.insertAdjacentHTML('beforeend',"
                       "'<p>Welcome</p>')\">Sign in</button></body></html>")
        elif self.path.startswith("/account"):
            self._send(200, "<html><body><h1>My Account</h1></body></html>") if signed else self._send(401, "no")
        elif self.path.startswith("/home"):
            if signed:
                self._send(200, "<html><body><h1>Home</h1><p>Welcome back</p>"
                                "<button onclick=\"location.href='/profile'\">Profile</button></body></html>")
            else:
                self._send(302, "", [("Location", "/login")])
        elif self.path.startswith("/profile"):
            if signed:
                self._send(200, "<html><body><h1>Profile</h1></body></html>")
            else:
                self._send(302, "", [("Location", "/login")])
        else:
            self._send(404, "")

    def log_message(self, *args):
        pass


class TestSessionRanOut(TempDirCase):

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), AppHandler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()

    def setUp(self):
        super().setUp()
        AppHandler.hits, AppHandler.login_code, AppHandler.accepted = [], "ok", {"ok"}
        AppHandler.expire_at = None
        self.sessions = self.tmp / "sessions"
        # A saved session that the server no longer accepts.
        crawler.write_session(self.sessions / "shop_member.json", {"cookies": [
            {"name": "sid", "value": "old", "domain": "127.0.0.1", "path": "/", "expires": time.time() + 3600,
             "httpOnly": False, "secure": False, "sameSite": "Lax"}], "origins": []})

    def crawl(self, path, more=(), **identity):
        config = {
            "app": "shop", "start_url": f"{self.base}{path}", "allowed_domains": ["127.0.0.1"],
            "viewport": {"width": 1280, "height": 800}, "sessions_dir": str(self.sessions), "identity": "member",
            "identities": {"member": {"login_url": f"{self.base}/login",
                                      "login": [{"type": "click", "target": {"text": "Sign in"}}],
                                      "signed_in": {"cookie": "sid"}, **identity}},
            "limits": {"max_states_per_page": 2, "max_actions_per_state": 2, "max_depth": 0,
                       "max_minutes_per_page": 1, "action_timeout_ms": 5000},
            "inputs": {}, "pages": [{"name": "page", "url": f"{self.base}{path}", "reach": []}]
            + [{"name": f"page{n}", "url": f"{self.base}{other}", "reach": []} for n, other in enumerate(more, 2)],
            "page_names": {"folders": False, "names": "code", "type_names": "code"}, "capture_popups": False,
        }
        reports = crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)
        return reports if more else reports[0]

    def crawl_while_sessions_end(self, ends, **identity):
        """Three pages; after page n of `ends` ({n: codes the server takes from then on}) the server takes others."""

        run, done = crawler.PageCrawl.run, []

        def counted(crawl):
            report = run(crawl)
            done.append(report)
            AppHandler.accepted = ends.get(len(done), AppHandler.accepted)
            return report
        with mock.patch.object(crawler.PageCrawl, "run", counted):
            return self.crawl("/account?a", ("/account?b", "/account?c"), **identity)

    def test_a_session_another_page_signed_in_anew_is_used_by_the_later_pages(self):
        # BUG-93: page 2 finds the session ended and signs in; page 3 (given the run state of page 1) uses that
        # new session instead of the old one, so it does not sign in once more.
        crawler.write_session(self.sessions / "shop_member.json", {"cookies": [
            {"name": "sid", "value": "first", "domain": "127.0.0.1", "path": "/", "expires": time.time() + 3600,
             "httpOnly": False, "secure": False, "sameSite": "Lax"}], "origins": []})
        AppHandler.accepted = {"first"}
        reports = self.crawl_while_sessions_end({1: {"ok"}})
        self.assertTrue(all(r["finished"] for r in reports), [r["error"] for r in reports])
        self.assertEqual([len(r["signed_in_again"]) for r in reports], [0, 1, 0])
        self.assertEqual(len([h for h in AppHandler.hits if h.startswith("/login")]), 1, AppHandler.hits)

    def crawl_home(self, **identity):
        crawler.write_session(self.sessions / "shop_member.json", {"cookies": [
            {"name": "sid", "value": "ok", "domain": "127.0.0.1", "path": "/", "expires": time.time() + 3600,
             "httpOnly": False, "secure": False, "sameSite": "Lax"}], "origins": []})
        report = self.crawl("/home", **identity)
        transitions = json.loads((self.tmp / "run" / "page" / "transitions.json").read_text(encoding="utf-8"))
        return report, [(t.get("effects") or {}).get("url") or "" for t in transitions if t.get("status") == "ok"]

    def test_a_session_that_ends_during_an_action_is_not_its_result(self):
        # GAP-76: the action that met the end of the session does not lead to the sign-in page: the crawl signs
        # in again and does it once more.
        AppHandler.expire_at = "/profile"
        report, reached = self.crawl_home()
        self.assertTrue(report["finished"], report["error"])
        self.assertFalse([url for url in reached if "/login" in url], reached)
        self.assertTrue([url for url in reached if url.endswith("/profile")], reached)
        self.assertEqual(len(report["signed_in_again"]), 1, report["signed_in_again"])
        self.assertIn("after an action", report["signed_in_again"][0])

    def test_a_signed_in_check_some_pages_do_not_show_signs_in_no_more(self):
        # GAP-76: the server still takes the session: a check text missing on the next page is no sign-out.
        report, reached = self.crawl_home(signed_in={"text": "Welcome back"})
        self.assertTrue(report["finished"], report["error"])
        self.assertTrue([url for url in reached if url.endswith("/profile")], reached)
        self.assertEqual(report["signed_in_again"], [])
        self.assertFalse([h for h in AppHandler.hits if h.startswith("/login")], AppHandler.hits)

    def test_sign_ins_stop_at_the_runs_cap_with_a_clear_message(self):
        # BUG-93: a session that keeps ending (another user of a one-session identity) is not signed in for ever.
        reports = self.crawl_while_sessions_end({2: {"never"}}, max_sign_ins_per_run=1)
        self.assertEqual([r["finished"] for r in reports], [True, True, False], [r["error"] for r in reports])
        self.assertIn("no more sign-ins", reports[2]["error"])
        self.assertEqual(len([h for h in AppHandler.hits if h.startswith("/login")]), 1, AppHandler.hits)

    def saved_sid(self):
        storage = json.loads((self.sessions / "shop_member.json").read_text(encoding="utf-8"))
        return [c["value"] for c in storage["cookies"] if c["name"] == "sid"]

    def test_http_401_signs_in_again_once_and_the_page_is_crawled(self):
        report = self.crawl("/account")
        self.assertTrue(report["finished"], report["error"])
        self.assertEqual(len(report["signed_in_again"]), 1, report["signed_in_again"])
        self.assertIn("HTTP 401", report["signed_in_again"][0])
        self.assertEqual(self.saved_sid(), ["ok"], "the new session is saved for the next crawls")
        self.assertNotIn("sid", json.dumps(report.get("session_file") or ""), "the report names the file only")

    def test_the_sign_in_page_where_the_page_was_signs_in_again(self):
        report = self.crawl("/profile")
        self.assertTrue(report["finished"], report["error"])
        self.assertIn("the sign-in page showed", report["signed_in_again"][0])

    def test_a_sign_in_that_does_not_help_fails_the_page_without_a_loop(self):
        AppHandler.login_code = "still-bad"
        report = self.crawl("/account")
        self.assertFalse(report["finished"])
        self.assertIn("--sign-in member", report["error"])
        self.assertEqual(len([h for h in AppHandler.hits if h.startswith("/account")]), 2, AppHandler.hits)


class SignInPages(BaseHTTPRequestHandler):
    """A sign-in form that posts to /do-login, a page that also posts to /track on load, a form-less sign-in."""

    posts = []
    callback_base = ""

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        SignInPages.posts.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><body>done</body></html>")

    def do_GET(self):
        pages = {
            "/form": '<form method="post" action="/do-login"><input type="password" id="pw"><button>Go</button></form>'
                     '<script>fetch("/track", {method: "POST", body: "x"})</script>',
            "/bare": '<input type="password" id="pw"><button id="go" onclick="fetch(\'/do-login\', {method: \'POST\'})">Go</button>',
        }
        pages.update({
            # Two-step: the user name page posts first (no password field yet), the password page after.
            "/step1": '<form method="post" action="/step2-user"><input id="user" name="u"><button>Next</button></form>',
            # A provider's answer: a form that submits itself to the application's callback (another port).
            "/provider": '<form id="f" method="post" action="%s/callback"><input type="hidden" name="t" value="x"></form>'
                         '<script>document.getElementById("f").submit()</script>' % SignInPages.callback_base,
            # A page whose script writes when a field is typed into (not a submit step).
            "/typing": '<input id="u" oninput=\'fetch("/keystroke", {method: "POST"})\'><button id="go">Go</button>',
        })
        body = pages.get(self.path.split("?")[0], "<html><body>blank</body></html>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)


class TestSignInWrites(unittest.TestCase):
    """DEC-29: a sign-in sends its own form's submission and nothing else."""

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), SignInPages)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.callback_server = ThreadingHTTPServer(("127.0.0.1", 0), SignInPages)   # the application's other address
        threading.Thread(target=cls.callback_server.serve_forever, daemon=True).start()
        SignInPages.callback_base = f"http://127.0.0.1:{cls.callback_server.server_address[1]}"
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()
        cls.callback_server.shutdown()

    def sign_in(self, path, steps):
        from crawl_identity import run_login

        SignInPages.posts = []
        config = {"start_url": f"{self.base}{path}", "allowed_domains": ["127.0.0.1"], "inputs": {}}
        page = self.browser.new_page()
        self.addCleanup(page.close)
        logged = []
        with mock.patch("crawl_identity.log", logged.append):
            run_login(page, config, {"login_url": f"{self.base}{path}", "login": steps},
                      {"action_timeout_ms": 5000})
        return SignInPages.posts, logged

    def test_only_the_password_forms_own_submission_is_sent(self):
        posts, logged = self.sign_in("/form", [
            {"type": "fill", "target": {"css": "#pw"}, "value": "secret-pass-1"},
            {"type": "click", "target": {"css": "button"}}])
        self.assertEqual(posts, ["/do-login"], posts)
        self.assertTrue([line for line in logged if "/track" in line and "blocked" in line], logged)

    def test_a_sign_in_without_a_form_sends_the_call_its_submit_step_makes(self):
        posts, logged = self.sign_in("/bare", [
            {"type": "fill", "target": {"css": "#pw"}, "value": "secret-pass-1"},
            {"type": "click", "target": {"css": "#go"}}])
        self.assertEqual(posts, ["/do-login"], posts)
        self.assertFalse([line for line in logged if "blocked" in line], logged)

    def test_a_write_by_a_step_that_is_not_a_submit_is_blocked(self):
        posts, logged = self.sign_in("/typing", [{"type": "fill", "target": {"css": "#u"}, "value": "someone"}])
        self.assertEqual(posts, [], posts)
        self.assertTrue([line for line in logged if "/keystroke" in line and "blocked" in line], logged)

    def test_a_two_step_sign_in_sends_the_user_name_page_too(self):
        posts, logged = self.sign_in("/step1", [
            {"type": "fill", "target": {"css": "#user"}, "value": "someone"},
            {"type": "click", "target": {"css": "button"}}])
        self.assertEqual(posts, ["/step2-user"], posts)
        self.assertFalse([line for line in logged if "blocked" in line], logged)

    def test_a_providers_auto_submitting_form_reaches_the_applications_callback(self):
        posts, logged = self.sign_in("/provider", [])
        self.assertEqual(posts, ["/callback"], posts)
        self.assertFalse([line for line in logged if "blocked" in line], logged)


if __name__ == "__main__":
    unittest.main()
