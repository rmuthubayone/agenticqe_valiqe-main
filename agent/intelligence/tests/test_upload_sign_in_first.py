"""
NEW-316: a body larger than the normal limit (an upload: a backup file, a run's results) is read only for whom may send
it. Sign-in, permission and the request limit are checked on the request line and headers first; a refused upload
is answered without reading its body and its connection is closed, so no byte of it is taken for a next request.

Each class starts its own server on a free port (a throwaway repository for the real portal); nothing here touches the
real portal, its data folder or the network.

Run (from agent/intelligence/tests):  python -m unittest test_upload_sign_in_first -v
"""
import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path

import helpers
from qeip import auth as auth_mod
from qeip.web import MAX_BODY, UPLOAD_PATHS, ApiError, Router, make_server
from test_access_control import MARK, Clock, Portal

BIG = MAX_BODY + 1024                     # above the normal limit, within every upload's own


def exchange(port, head, body=b"", wait=5):
    """Sends the request's head (and the part of its body given), reads the answer until the server closes or stops
    sending. (status line, "closed" | "open"): "open" when the server kept the connection and waited for more."""
    with socket.create_connection(("127.0.0.1", port), timeout=wait) as s:
        s.sendall(head + body)
        got = b""
        try:
            while True:
                part = s.recv(65536)
                if not part:
                    break
                got += part
        except TimeoutError:
            return (got.decode("latin-1").split("\r\n", 1)[0] if got else "no answer"), "open"
        except ConnectionError:
            pass
        return got.decode("latin-1").split("\r\n", 1)[0], "closed"


def head(port, path, length, extra=None, method="POST"):
    lines = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json", **MARK, **(extra or {})}
    if length is not None:
        lines["Content-Length"] = str(length)
    return (f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in lines.items()) + "\r\n").encode()


def big_body(size=BIG):
    pad = size - len(b'{"pad": ""}')
    return json.dumps({"pad": "x" * pad}).encode()


class TheServerAlone(unittest.TestCase):
    """The order of the checks in web.py, with a guard that is told what it was given."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        Path(self._tmp.name, "index.html").write_text("<!doctype html><title>t</title>", encoding="utf-8")
        router = self.router = Router()
        self.ran, self.guarded, self.allow = [], [], False
        for path in UPLOAD_PATHS:
            router.add("POST", path, lambda req, p=path: self.ran.append((p, len(req._body))) or {"ok": True})
        router.add("POST", "/api/small", lambda req: self.ran.append(("small", len(req._body))) or {"ok": True})
        router.add("GET", "/api/ok", lambda req: {"ok": True})

        def guard(method, pattern, params, cookie, headers, query=None, body=None, client=None):
            self.guarded.append(body)
            if not self.allow:
                raise ApiError(401, "sign in first")
            return None
        router.guard = guard
        self.server = make_server(router, self._tmp.name, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def test_every_upload_route_refuses_before_its_body_is_sent_and_closes_the_connection(self):
        for path in UPLOAD_PATHS:
            self.guarded.clear()
            status, state = exchange(self.port, head(self.port, path, BIG))
            self.assertIn(" 401 ", status, path)
            self.assertEqual(state, "closed", f"{path}: answered without waiting for the body, then closed")
            self.assertEqual(self.guarded, [None], "checked once, on the headers alone")
        self.assertEqual(self.ran, [])

    def test_a_refused_upload_body_is_never_taken_for_the_next_request(self):
        smuggled = f"GET /api/ok HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n\r\n".encode()
        path = next(iter(UPLOAD_PATHS))
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(head(self.port, path, BIG))
            first = b""
            while b"\r\n\r\n" not in first:
                first += s.recv(4096)
            self.assertIn(b" 401 ", first.split(b"\r\n", 1)[0])
            try:
                s.sendall(smuggled)                     # what would be the body: a request of its own
                rest = first.split(b"\r\n\r\n", 1)[1]
                while True:
                    part = s.recv(4096)
                    if not part:
                        break
                    rest += part
            except (ConnectionError, TimeoutError):
                rest = b""
        self.assertNotIn(b"HTTP/1.", rest, "no second answer: the body's bytes were not read as a request")

    def test_an_allowed_upload_is_read_whole_after_the_check_and_counted_once(self):
        self.allow = True
        counted = []
        self.router.limiter.hit = lambda caller, factor=1, background=False: counted.append(caller)
        path = next(iter(UPLOAD_PATHS))
        body = big_body()
        status, _ = exchange(self.port, head(self.port, path, len(body), {"Connection": "close"}), body, wait=30)
        self.assertIn(" 200 ", status)
        self.assertEqual(self.ran, [(path, len(body))])
        self.assertEqual(self.guarded[0], None, "first on the headers alone")
        self.assertEqual(set(self.guarded[1]), {"pad"}, "then with the body, for what it names")
        self.assertEqual(len(counted), 1, "the request limit counts it once")

    def test_a_normal_body_is_checked_once_with_its_body_as_before(self):
        self.allow = True
        body = b'{"app": "a"}'
        status, _ = exchange(self.port, head(self.port, "/api/small", len(body), {"Connection": "close"}), body)
        self.assertIn(" 200 ", status)
        self.assertEqual(self.guarded, [{"app": "a"}])

    def test_the_request_limit_refuses_an_upload_before_its_body_is_read(self):
        self.allow = True
        self.router.rate_limit = lambda: 1
        helpers.limited(self.router)
        path = next(iter(UPLOAD_PATHS))
        self.assertIn(" 200 ", exchange(self.port, head(self.port, path, 2, {"Connection": "close"}), b"{}")[0])
        status, state = exchange(self.port, head(self.port, path, BIG))
        self.assertIn(" 429 ", status)
        self.assertEqual(state, "closed")
        self.assertEqual(len(self.ran), 1)

    def test_lengths_that_are_too_large_missing_lying_or_chunked(self):
        for path, limit in UPLOAD_PATHS.items():
            status, state = exchange(self.port, head(self.port, path, limit + 1))
            self.assertEqual((status.split(" ")[1], state), ("413", "closed"), path)
            status, state = exchange(self.port, head(self.port, path, None, {"Transfer-Encoding": "chunked"}),
                                     b"5\r\n{\"a\":\r\n")
            self.assertEqual((status.split(" ")[1], state), ("411", "closed"), path)
            self.guarded.clear()
            status, _ = exchange(self.port, head(self.port, path, None, {"Connection": "close"}))
            self.assertIn(" 401 ", status, "no length: no body; the guard still decides")
            status, state = exchange(self.port, head(self.port, path, BIG), b'{"pad": "short')
            self.assertEqual((status.split(" ")[1], state), ("401", "closed"),
                             f"{path}: a length larger than what is sent is refused at once, not waited for")
        self.assertEqual(self.ran, [])

    def test_a_route_that_does_not_exist_is_not_read_either(self):
        status, state = exchange(self.port, head(self.port, next(iter(UPLOAD_PATHS)), BIG, method="PUT"))
        self.assertIn(status.split(" ")[1], ("404", "405"), status)
        self.assertEqual(state, "closed")
        self.assertEqual(self.guarded, [])


class ThePortal(unittest.TestCase):
    """The real guard: sign-in on, with an administrator, a viewer and sessions that ended."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        helpers.write(cls.paths.ui / "index.html", "<!doctype html><title>t</title>")
        cls._clock, auth_mod.time = auth_mod.time, Clock()
        cls.portal = Portal(cls.paths)
        cls.admin = cls.portal.first_admin()
        cls.viewer = cls.portal.user(cls.admin, "vera", "default", role="viewer")

    @classmethod
    def tearDownClass(cls):
        cls.portal.close()
        auth_mod.time = cls._clock
        cls._repo.__exit__(None, None, None)

    def refused(self, cookie, expected, extra=None):
        port = self.portal.port
        for path in UPLOAD_PATHS:
            sent = {**({"Cookie": cookie} if cookie else {}), **(extra or {})}
            status, state = exchange(port, head(port, path, BIG, sent))
            self.assertIn(f" {expected} ", status, f"{path} with {cookie and cookie[:12]}")
            self.assertEqual(state, "closed", f"{path}: answered before the body, then closed")

    def test_an_access_token_that_is_wrong(self):
        self.refused(None, 401, {"Authorization": "Bearer " + "x" * 43})

    def test_an_access_token_without_the_permission(self):
        token, _row = self.portal.p.access_tokens.create("vera", "default", ["exec.view"], "view only",
                                                         allowed=["exec.view"])
        self.refused(None, 403, {"Authorization": f"Bearer {token}"})

    def test_no_session(self):
        self.refused(None, 401)

    def test_a_session_that_does_not_exist(self):
        self.refused("qeip_session=" + "0" * 43, 401)

    def test_a_session_that_ended(self):
        cookie = self.portal.user(self.admin, "edna", "default")
        auth_mod.time.shift += 13 * 3600              # past auth.session_hours (12 by default)
        try:
            self.refused(cookie, 401)
        finally:
            auth_mod.time.shift -= 13 * 3600

    def test_signed_in_without_the_permission(self):
        self.refused(self.viewer, 403)

    def test_the_administrator_still_uploads_and_sign_in_still_works(self):
        self.portal.sign_in("vera", "vera own pass")
        port = self.portal.port
        body = big_body()
        status, _ = exchange(port, head(port, "/api/local/results", len(body), {"Cookie": self.admin,
                                                                               "Connection": "close"}), body, wait=60)
        self.assertNotIn(status.split(" ")[1], ("401", "403", "413", "429"), status)


class SignInOff(unittest.TestCase):
    def test_on_this_machine_with_no_users_an_upload_is_read_as_before(self):
        with helpers.temp_repo() as paths:
            helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
            portal = Portal(paths)
            try:
                body = big_body()
                status, _ = exchange(portal.port, head(portal.port, "/api/local/results", len(body),
                                                       {"Connection": "close"}), body, wait=60)
            finally:
                portal.close()
        self.assertNotIn(status.split(" ")[1], ("401", "403", "413", "429"), status)

    def test_from_another_machine_an_upload_is_refused_before_its_body(self):
        with helpers.temp_repo() as paths:
            helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
            portal = Portal(paths)
            try:
                for path in UPLOAD_PATHS:
                    status, state = exchange(portal.port, head(portal.port, path, BIG,
                                                               {"Host": f"valiqe.example:{portal.port}"}))
                    self.assertIn(" 403 ", status, path)
                    self.assertEqual(state, "closed", f"{path}: answered before the body, then closed")
            finally:
                portal.close()


if __name__ == "__main__":
    unittest.main()
