"""ARC-74: behind a reverse proxy that holds the certificate, a network address is served over plain HTTP - only when
asked for, with sign-in on and trusted proxies named; X-Forwarded-* is believed only from those proxies."""

import os
import unittest
from types import SimpleNamespace
from unittest import mock

import helpers

import run_platform
from qeip import access_api, proxy_mode
from qeip.api import Platform

PROXY = "10.0.0.5"


def req(client, proto="https", forwarded=None):
    headers = {"X-Forwarded-Proto": proto} if proto else {}
    if forwarded:
        headers["X-Forwarded-For"] = forwarded
    return SimpleNamespace(client=client, headers=headers)


class Startup(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        clean = {k: v for k, v in os.environ.items()
                 if k not in (proxy_mode.BEHIND_ENV, proxy_mode.PROXIES_ENV)}
        patcher = mock.patch.dict(os.environ, clean, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self._repo.__exit__(None, None, None)

    def build(self, **kw):
        from qeip import config
        real = config.Paths.discover
        config.Paths.discover = staticmethod(lambda data_dir=None: self.paths)
        try:
            return run_platform.build(0, start_threads=False, **kw)
        finally:
            config.Paths.discover = real

    def with_admin(self):
        p = Platform(self.paths, start_threads=False)
        p.auth.create_user("boss", "a long password", platform_admin=True)
        p.close()

    def refused(self, **kw):
        with self.assertRaises(SystemExit) as stop:
            self.build(**kw)
        return str(stop.exception)

    def test_today_a_network_address_without_a_certificate_is_still_refused(self):
        self.with_admin()
        self.assertIn("turn HTTPS on", self.refused(host="0.0.0.0"))
        self.assertIn("turn HTTPS on", self.refused(host="0.0.0.0", trusted_proxy=[PROXY]),
                      "naming a proxy alone changes nothing")
        os.environ[proxy_mode.PROXIES_ENV] = PROXY
        self.assertIn("turn HTTPS on", self.refused(host="0.0.0.0"), "nor does the variable alone")

    def test_behind_a_proxy_a_network_address_is_served_with_sign_in_and_a_named_proxy(self):
        self.with_admin()
        platform, server = self.build(host="127.0.0.1", behind_proxy=True, trusted_proxy=[PROXY])
        self.assertFalse(getattr(server, "tls", False), "plain HTTP: the proxy holds the certificate")
        server.server_close()
        platform.close()
        os.environ.pop(proxy_mode.BEHIND_ENV)
        os.environ.pop(proxy_mode.PROXIES_ENV)
        platform, server = self.build(host="0.0.0.0", behind_proxy=True, trusted_proxy=[PROXY])
        try:
            self.assertEqual(server.server_address[0], "0.0.0.0")
        finally:
            server.server_close()
            platform.close()

    def test_behind_a_proxy_still_needs_sign_in_and_a_named_proxy(self):
        self.assertIn("name the proxy", self.refused(host="0.0.0.0", behind_proxy=True))      # no proxy named
        os.environ.pop(proxy_mode.BEHIND_ENV)
        self.assertIn("sign-in", self.refused(host="0.0.0.0", behind_proxy=True, trusted_proxy=[PROXY]))  # no users


class Forwarded(unittest.TestCase):
    def test_a_header_from_an_untrusted_address_is_not_believed(self):
        for client in ("203.0.113.9", "10.0.0.6", "127.0.0.1", ""):
            self.assertFalse(proxy_mode.forwarded_https(req(client), PROXY), client)
        self.assertTrue(proxy_mode.forwarded_https(req(PROXY), PROXY))
        self.assertTrue(proxy_mode.forwarded_https(req("10.1.2.3"), "10.1.0.0/16"))
        self.assertFalse(proxy_mode.forwarded_https(req(PROXY, proto="http"), PROXY))
        self.assertFalse(proxy_mode.forwarded_https(req(PROXY, proto=""), PROXY))
        self.assertFalse(proxy_mode.forwarded_https(req(PROXY), ""), "no proxy named: nobody is trusted")

    def test_the_caller_address_is_the_connections_own_unless_a_trusted_proxy_forwards_it(self):
        from qeip import at_server
        spoof = req("203.0.113.9", forwarded="127.0.0.1")
        self.assertIsNone(at_server.client_address(spoof, PROXY), "a spoofed X-Forwarded-For from outside")
        genuine = req(PROXY, forwarded="198.51.100.7")
        self.assertEqual(str(at_server.client_address(genuine, PROXY)), "198.51.100.7")
        with mock.patch.dict(os.environ, {proxy_mode.PROXIES_ENV: PROXY, proxy_mode.BEHIND_ENV: "1"}):
            self.assertEqual(at_server.trusted_proxies(None), PROXY, "in the mode the variable is the default for the setting")


class CookieSecure(unittest.TestCase):
    """The session cookie is marked Secure from a forwarded protocol only as the mode says."""

    def setUp(self):
        clean = {k: v for k, v in os.environ.items() if k not in (
            proxy_mode.BEHIND_ENV, proxy_mode.PROXIES_ENV, "QEIP_SECURE_COOKIE")}
        patcher = mock.patch.dict(os.environ, clean, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_default_mode_keeps_todays_behaviour_the_header_is_believed_from_anyone(self):
        self.assertTrue(access_api.cookie_is_secure(req("127.0.0.1")))
        self.assertTrue(access_api.cookie_is_secure(req("203.0.113.9")))
        self.assertFalse(access_api.cookie_is_secure(req("127.0.0.1", proto="http")))
        self.assertFalse(access_api.cookie_is_secure(None))

    def test_behind_a_proxy_a_spoofed_header_from_an_untrusted_address_does_not_mark_the_cookie(self):
        os.environ[proxy_mode.BEHIND_ENV] = "1"
        os.environ[proxy_mode.PROXIES_ENV] = PROXY
        self.assertFalse(access_api.cookie_is_secure(req("203.0.113.9")), "spoofed from another computer")
        self.assertFalse(access_api.cookie_is_secure(req("127.0.0.1")), "a local client is not the proxy")
        self.assertTrue(access_api.cookie_is_secure(req(PROXY)))
        self.assertFalse(access_api.cookie_is_secure(req(PROXY, proto="http")))

    def test_the_setting_names_the_proxy_too_and_the_variable_still_forces_secure(self):
        os.environ[proxy_mode.BEHIND_ENV] = "1"
        settings = SimpleNamespace(get=lambda key: "10.9.9.9" if key == "portal.trusted_proxies" else None)
        self.assertTrue(access_api.cookie_is_secure(req("10.9.9.9"), settings))
        self.assertFalse(access_api.cookie_is_secure(req(PROXY), settings), "the setting replaces the variable")
        os.environ["QEIP_SECURE_COOKIE"] = "1"
        self.assertTrue(access_api.cookie_is_secure(req("203.0.113.9", proto="http")))


class Live(unittest.TestCase):
    """A real server on a free port, asked as a proxy and as anybody else (the test's own address is 127.0.0.1)."""

    @classmethod
    def setUpClass(cls):
        import threading
        from qeip.web import Router, make_server
        from qeip.api import register_routes
        cls._repo = helpers.temp_repo()
        paths = cls._repo.__enter__()
        helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
        cls.p = Platform(paths, start_threads=False)
        cls.p.auth.create_user("ann", "a long secret 1", platform_admin=True)
        router = Router()
        register_routes(router, cls.p)
        cls.server = make_server(router, paths.ui, port=0)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.p.close()
        cls._repo.__exit__(None, None, None)

    def setUp(self):
        clean = {k: v for k, v in os.environ.items() if k not in (
            proxy_mode.BEHIND_ENV, proxy_mode.PROXIES_ENV, "QEIP_SECURE_COOKIE", "QEIP_ALLOWED_HOSTS")}
        patcher = mock.patch.dict(os.environ, clean, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ask(self, path="/api/where", method="GET", headers=None, body=None):
        import http.client
        import json
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        sent = {"X-Requested-With": "x", "Content-Type": "application/json", **(headers or {})}
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=sent)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, r.getheader("Set-Cookie") or "", data

    def sign_in(self, headers=None):
        return self.ask("/api/login", "POST", headers, {"name": "ann", "password": "a long secret 1"})

    def test_mode_off_is_as_before_the_forwarded_host_and_protocol_are_not_used(self):
        self.assertEqual(self.ask()[0], 401, "past the host check: asks for sign-in")
        self.assertEqual(self.ask(headers={"X-Forwarded-Host": "qe.example.test"})[0], 401, "ignored, Host is local")
        status, cookie, _ = self.sign_in()
        self.assertEqual(status, 200)
        self.assertNotIn("Secure", cookie)
        self.assertIn("Secure", self.sign_in({"X-Forwarded-Proto": "https"})[1], "today's behaviour")

    def test_a_direct_request_in_proxy_mode_is_refused(self):
        os.environ[proxy_mode.BEHIND_ENV] = "1"
        os.environ[proxy_mode.PROXIES_ENV] = "10.9.9.9"          # the proxy is another address than the caller
        for path in ("/api/where", "/", "/index.html"):
            self.assertEqual(self.ask(path)[0], 403, path)
        spoof = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "qe.example.test", "X-Forwarded-For": "10.9.9.9"}
        self.assertEqual(self.ask(headers=spoof)[0], 403, "spoofed forwarding headers change nothing")
        self.assertEqual(self.sign_in(spoof)[0], 403)

    def test_a_trusted_proxy_forwarding_https_gets_secure_cookies_and_its_host_checked(self):
        os.environ[proxy_mode.BEHIND_ENV] = "1"
        os.environ[proxy_mode.PROXIES_ENV] = "127.0.0.1"          # the test plays the gateway
        forwarded = {"Host": "internal:9", "X-Forwarded-Host": "qe.example.test", "X-Forwarded-Proto": "https"}
        self.assertEqual(self.ask(headers=forwarded)[0], 403, "the forwarded host is not listed in QEIP_ALLOWED_HOSTS")
        os.environ["QEIP_ALLOWED_HOSTS"] = "qe.example.test"
        self.assertEqual(self.ask(headers=forwarded)[0], 401, "listed: passes the host check")
        status, cookie, _ = self.sign_in({**forwarded, "Origin": "https://qe.example.test"})
        self.assertEqual(status, 200)
        self.assertIn("Secure", cookie)
        self.assertEqual(self.sign_in({**forwarded, "Origin": "https://evil.example.test"})[0], 403)
        plain = {"Host": "internal:9", "X-Forwarded-Host": "qe.example.test", "X-Forwarded-Proto": "http"}
        self.assertNotIn("Secure", self.sign_in({**plain, "Origin": "http://qe.example.test"})[1])


class Addresses(unittest.TestCase):
    def test_the_public_address_is_built_in_one_place_from_what_a_trusted_proxy_forwards(self):
        def asked(client, **headers):
            return SimpleNamespace(client=client, headers={"Host": "internal:8765", **headers})
        sent = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "qe.example.test"}
        with mock.patch.dict(os.environ, {proxy_mode.BEHIND_ENV: "1"}):
            self.assertEqual(proxy_mode.public_base(asked(PROXY, **sent), PROXY), "https://qe.example.test")
            self.assertEqual(proxy_mode.public_base(asked("203.0.113.9", **sent), PROXY), "http://internal:8765",
                             "from anyone else the forwarded values are ignored")
            rfc = {"Forwarded": 'for=198.51.100.7;proto=https;host="qe.example.test"'}
            self.assertEqual(proxy_mode.public_base(asked(PROXY, **rfc), PROXY), "https://qe.example.test")
            self.assertTrue(proxy_mode.refuses(asked("203.0.113.9"), PROXY))
            self.assertFalse(proxy_mode.refuses(asked(PROXY), PROXY))
        self.assertFalse(proxy_mode.refuses(asked("203.0.113.9"), PROXY), "mode off: nobody is refused")
        self.assertEqual(proxy_mode.public_base(asked(PROXY, **sent), PROXY), "http://internal:8765",
                         "mode off: the headers are not used")


class Hardening(unittest.TestCase):
    """Round 2 of ARC-74: spoofed and odd forwarding headers, the proxy list, the host in a built address."""

    def setUp(self):
        clean = {k: v for k, v in os.environ.items() if k not in (proxy_mode.BEHIND_ENV, proxy_mode.PROXIES_ENV)}
        patcher = mock.patch.dict(os.environ, clean, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def message(client, *lines):
        from email.message import Message
        headers = Message()
        for name, value in lines:
            headers[name] = value
        return SimpleNamespace(client=client, headers=headers)

    def test_an_untrusted_peer_gains_nothing_from_any_forwarding_header(self):
        from qeip import at_server
        os.environ[proxy_mode.BEHIND_ENV] = "1"
        lines = [("x-forwarded-for", "127.0.0.1"), ("FORWARDED", 'for="[::1]:80";proto=https;host=qe.example.test'),
                 ("X-Forwarded-Host", "qe.example.test"), ("X-Real-IP", "127.0.0.1"),
                 ("X-FORWARDED-PROTO", "https"), ("Host", "internal:9")]
        asked = self.message("203.0.113.9", *lines)
        self.assertIsNone(at_server.client_address(asked, PROXY))
        self.assertFalse(at_server.at_server(asked, SimpleNamespace(get=lambda k: PROXY)))
        self.assertFalse(proxy_mode.forwarded_https(asked, PROXY))
        self.assertEqual(proxy_mode.request_host(asked, PROXY), "internal:9")
        self.assertEqual(proxy_mode.public_base(asked, PROXY), "http://internal:9")
        self.assertTrue(proxy_mode.refuses(asked, PROXY))

    def test_a_trusted_proxy_that_adds_its_own_line_is_read_in_full(self):
        from qeip import at_server
        asked = self.message(PROXY, ("X-Forwarded-For", "127.0.0.1"), ("X-Forwarded-For", "198.51.100.7"))
        self.assertEqual(str(at_server.client_address(asked, PROXY)), "198.51.100.7", "not the caller's first line")
        asked = self.message(PROXY, ("Forwarded", "for=127.0.0.1"), ("Forwarded", 'for="[2001:db8::7]:4711"'))
        self.assertEqual(str(at_server.client_address(asked, PROXY)), "2001:db8::7")

    def test_odd_forwarded_values_never_name_a_trusted_or_local_address(self):
        from qeip import at_server
        for said in ("unknown", "_hidden", "", ",", "10.0.0.5, unknown", "127.0.0.1, junk"):
            asked = self.message(PROXY, ("X-Forwarded-For", said))
            ip = at_server.client_address(asked, PROXY)
            self.assertFalse(ip is not None and ip.is_loopback, said)

    def test_a_mapped_address_matches_a_listed_address_both_ways(self):
        self.assertTrue(proxy_mode.peer_is_trusted("::ffff:10.0.0.5", PROXY))
        self.assertTrue(proxy_mode.peer_is_trusted("10.0.0.5", "::ffff:10.0.0.5"))
        self.assertTrue(proxy_mode.peer_is_trusted("10.1.2.3", "::ffff:10.1.0.0/112"))
        self.assertFalse(proxy_mode.peer_is_trusted("10.0.0.6", "::ffff:10.0.0.5"))

    def test_a_bad_or_catch_all_entry_is_refused_with_a_message(self):
        for text, said in (("10.0.0.5, nonsense", "nonsense"), ("0.0.0.0/0", "every address"), ("::/0", "every address"),
                           ("10.0.0.5;0.0.0.0/0", "every address")):
            with self.assertRaises(ValueError) as caught:
                proxy_mode.check_proxies(text)
            self.assertIn(said, str(caught.exception))
        proxy_mode.check_proxies("10.0.0.5, 10.1.0.0/24, ::ffff:10.2.0.1, fd00::/8")
        os.environ[proxy_mode.BEHIND_ENV] = "1"
        self.assertFalse(proxy_mode.peer_is_trusted("203.0.113.9", "0.0.0.0/0"), "at run time too: nobody")
        self.assertFalse(proxy_mode.peer_is_trusted("2001:db8::1", "::/0"))

    def test_the_variable_trusts_nobody_with_the_mode_off(self):
        os.environ[proxy_mode.PROXIES_ENV] = PROXY
        self.assertEqual(proxy_mode.trusted_text(None), "")
        os.environ[proxy_mode.BEHIND_ENV] = "1"
        self.assertEqual(proxy_mode.trusted_text(None), PROXY)

    def test_a_forwarded_host_cannot_smuggle_another_site_into_the_public_address(self):
        os.environ[proxy_mode.BEHIND_ENV] = "1"
        for host in ("qe.example.test:80@evil.test", "qe.example.test:80" + chr(92) + "@evil.test", "qe.example.test/x",
                     "qe.example.test:80#@evil.test", "qe.example.test?x", "a b.test", "qe.example.test:99999999"):
            asked = SimpleNamespace(client=PROXY, headers={"X-Forwarded-Host": host, "Host": "internal"})
            self.assertEqual(proxy_mode.public_base(asked, PROXY), "", host)
        asked = SimpleNamespace(client=PROXY, headers={"X-Forwarded-Host": "QE.example.test:8443"})
        self.assertEqual(proxy_mode.public_base(asked, PROXY), "http://qe.example.test:8443")

    def test_the_start_refuses_a_bad_list_with_the_reason(self):
        os.environ[proxy_mode.BEHIND_ENV] = "1"
        os.environ[proxy_mode.PROXIES_ENV] = "0.0.0.0/0"
        from qeip import editions
        with self.assertRaises(SystemExit) as stop:
            editions.start(port=0, host="0.0.0.0", start_threads=False)
        self.assertIn("every address", str(stop.exception))


if __name__ == "__main__":
    unittest.main()
