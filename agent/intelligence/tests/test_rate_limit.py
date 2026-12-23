"""
The portal's request limit per caller (DEC-03 / SEC-75): the setting server.requests_per_minute (default 60, 0 is off),
a caller is the signed-in person else the client address, over the limit a call gets 429 with Retry-After, pages
are not counted, the UI's own refresh polls have a budget of their own, and a header a caller sends cannot give it a
new address.

Run (from agent/intelligence/tests):
    ..\\..\\..\\.venv\\Scripts\\python.exe -m unittest test_rate_limit -v
"""

import http.client
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import helpers
from qeip.config import SETTINGS_FIELDS
from qeip.web import ApiError, RateLimiter, Router, make_server

MARK = {"X-Requested-With": "test"}


class Server:
    def __init__(self, limit, trusted=""):
        self.tmp = tempfile.TemporaryDirectory()
        helpers.write(Path(self.tmp.name) / "index.html", "<!doctype html><title>t</title>")
        self.limit = limit
        self.router = helpers.limited(Router())
        self.router.rate_limit = lambda: self.limit
        self.router.trusted = lambda: trusted
        self.logged = []
        self.router.rate_refused = lambda caller, limit: self.logged.append((caller, limit))
        self.router.add("GET", "/api/ok", lambda req: {"ok": True})
        self.router.add("GET", "/api/live", lambda req: {"ok": True})
        # a stand-in for sign-in: the header X-Test-User names the person
        self.router.guard = lambda method, pattern, params, cookie, headers, query=None, body=None, client=None: \
            {"name": headers["X-Test-User"], "project": None} if headers.get("X-Test-User") else None
        self.server = make_server(self.router, self.tmp.name, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]

    def get(self, path="/api/ok", **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path, headers={**MARK, **headers})
        r = conn.getresponse()
        r.read()
        out = (r.status, r.getheader("Retry-After"))
        conn.close()
        return out

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()


class RateLimitTests(unittest.TestCase):
    def serve(self, limit, trusted=""):
        s = Server(limit, trusted)
        self.addCleanup(s.close)
        return s

    def test_under_the_limit_is_fine_and_over_it_is_429_with_retry_after(self):
        s = self.serve(3)
        self.assertEqual([s.get()[0] for _ in range(3)], [200, 200, 200])
        status, wait = s.get()
        self.assertEqual(status, 429)
        self.assertTrue(wait and 1 <= int(wait) <= 60, wait)

    def test_one_log_line_per_caller_per_minute_not_per_refusal(self):
        s = self.serve(1)
        for _ in range(6):
            s.get()
        self.assertEqual(len(s.logged), 1)
        self.assertEqual(s.logged[0][1], 1)

    def test_each_person_has_a_budget_of_their_own(self):
        s = self.serve(2)
        for _ in range(2):
            s.get(**{"X-Test-User": "ann"})
        self.assertEqual(s.get(**{"X-Test-User": "ann"})[0], 429)
        self.assertEqual(s.get(**{"X-Test-User": "bob"})[0], 200)
        self.assertEqual(s.get()[0], 200)                    # nobody signed in: the address's own budget

    def test_the_setting_changes_the_limit_and_zero_turns_it_off(self):
        s = self.serve(1)
        s.get()
        self.assertEqual(s.get()[0], 429)
        s.limit = 5
        self.assertEqual(s.get()[0], 200)
        s.limit = 0
        self.assertEqual([s.get()[0] for _ in range(20)], [200] * 20)

    def test_pages_and_the_live_stream_are_not_counted(self):
        s = self.serve(1)
        for _ in range(10):
            self.assertEqual(s.get("/")[0], 200)
            self.assertEqual(s.get("/index.html")[0], 200)
            self.assertEqual(s.get("/api/live")[0], 200)
        self.assertEqual(s.get()[0], 200)                    # the budget is still whole

    def test_the_uis_refresh_polls_have_a_budget_of_their_own_four_times_larger(self):
        s = self.serve(2)
        got = [s.get(**{"X-QEIP-Background": "1"})[0] for _ in range(9)]
        self.assertEqual(got, [200] * 8 + [429])
        self.assertEqual(s.get()[0], 200)                    # a person's own calls are not used up by the polls

    def test_a_forwarding_header_gives_no_fresh_budget_unless_the_proxy_is_trusted(self):
        s = self.serve(2)
        got = [s.get(**{"X-Forwarded-For": f"10.0.0.{i}"})[0] for i in range(4)]
        self.assertEqual(got, [200, 200, 429, 429])
        self.assertEqual(s.get(**{"Forwarded": "for=10.9.9.9"})[0], 429)
        t = self.serve(1, trusted="127.0.0.1")               # behind the portal's own named proxy it is believed
        self.assertEqual(t.get(**{"X-Forwarded-For": "10.0.0.1"})[0], 200)
        self.assertEqual(t.get(**{"X-Forwarded-For": "10.0.0.2"})[0], 200)
        self.assertEqual(t.get(**{"X-Forwarded-For": "10.0.0.1"})[0], 429)
        # a made-up address ahead of the real one is not the caller: the last address that is no proxy counts
        self.assertEqual(t.get(**{"X-Forwarded-For": "10.7.7.7, 10.0.0.1"})[0], 429)

    def test_a_caller_that_cannot_sign_in_is_counted_by_address(self):
        s = self.serve(2)

        def refuse(*args, **kwargs):
            raise ApiError(401, "sign in first")
        s.router.guard = refuse
        self.assertEqual([s.get()[0] for _ in range(3)], [401, 401, 429])

    def test_memory_is_bounded_and_old_callers_are_dropped(self):
        now = [0.0]
        limiter = RateLimiter(lambda: 1, clock=lambda: now[0])
        limiter.MAX_CALLERS = 10
        for i in range(50):
            limiter.hit(f"c{i}")
            now[0] += 1
        self.assertLessEqual(len(limiter._windows), 10)
        now[0] += 120
        self.assertIsNone(limiter.hit("c0"))                 # a new minute: a new budget

    def test_the_limiter_is_thread_safe(self):
        limiter = RateLimiter(lambda: 100)
        passed = []

        def work():
            for _ in range(50):
                if limiter.hit("one") is None:
                    passed.append(1)
        threads = [threading.Thread(target=work) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(passed), 100)


class SettingTests(unittest.TestCase):
    def test_the_setting_is_in_platform_settings_with_a_default_of_60(self):
        field = next(f for f in SETTINGS_FIELDS if f["key"] == "server.requests_per_minute")
        self.assertEqual((field["default"], field["min"], field["group"]), (60, 0, "Server"))

    def test_the_portal_reads_the_saved_setting_and_audits_the_refused_caller_once(self):
        from test_access_control import Portal
        with helpers.temp_repo() as paths:
            helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
            portal = Portal(paths)
            helpers.limited(portal.router)
            try:
                self.assertEqual(portal.router.rate_limit(), 60)
                portal.p.settings.save({"server.requests_per_minute": 2})
                self.assertEqual(portal.router.rate_limit(), 2)

                def call():
                    req = urllib.request.Request(portal.base + "/api/context", headers=MARK)
                    try:
                        return urllib.request.urlopen(req, timeout=10).status
                    except urllib.error.HTTPError as exc:
                        return exc.code
                self.assertEqual([call() for _ in range(5)], [200, 200, 429, 429, 429])
                audited = []
                real = portal.p.store.audit
                portal.p.store.audit = lambda action, *a, **k: (audited.append(action), real(action, *a, **k))[1]
                portal.router.limiter._windows.clear()
                portal.p.settings.save({"server.requests_per_minute": 1})
                self.assertEqual([call() for _ in range(4)], [200, 429, 429, 429])
                self.assertEqual(audited.count("rate_limited"), 1)
                portal.p.settings.save({"server.requests_per_minute": 0})
                self.assertEqual(call(), 200)
            finally:
                portal.close()


if __name__ == "__main__":
    unittest.main()
