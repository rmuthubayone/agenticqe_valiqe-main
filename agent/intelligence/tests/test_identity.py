"""
Users and roles beyond one role per person (GAP-25), over the real server: groups, self-service password reset,
two-step sign-in with an authenticator app, company sign-in (OpenID Connect) and directory sync (SCIM 2.0). Each is
off until a platform administrator turns it on; the company sign-in and directory are loopback stubs the tests start.

Run (agent/intelligence/tests):
    python -m unittest test_identity -v
"""

import json
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

import helpers
from qeip import auth as auth_mod
from qeip import mfa
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server


class Server(unittest.TestCase):
    """A platform on a loopback port, with its first administrator ann signed in (self.admin)."""

    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        self._sleep = auth_mod.time.sleep
        auth_mod.time.sleep = lambda s: None
        self.p = Platform(self.paths, start_threads=False)
        router = Router()
        register_routes(router, self.p)
        self.server = make_server(router, self.paths.ui, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        status, _, set_cookie = self.call("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})
        self.assertEqual(status, 200)
        self.admin = set_cookie.split(";")[0]

    def tearDown(self):
        auth_mod.time.sleep = self._sleep
        self.server.shutdown()
        self.server.server_close()
        self.p.close()
        self._repo.__exit__(None, None, None)

    def call(self, path, method="GET", body=None, cookie=None, headers=None, raw=False):
        data = json.dumps(body).encode() if body is not None else None
        h = {"X-Requested-With": "test", **({"Content-Type": "application/json"} if data else {})}
        h.update(headers or {})
        if cookie:
            h["Cookie"] = cookie
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                text = resp.read()
                return resp.status, (text if raw else json.loads(text or b"{}")), resp.headers.get("Set-Cookie")
        except urllib.error.HTTPError as exc:
            with exc:
                text = exc.read()
                try:
                    return exc.code, (text if raw else json.loads(text or b"{}")), None
                except ValueError:
                    return exc.code, text, None

    def settings(self, **values):
        status, body, _ = self.call("/api/settings", "PUT", {"changes": {k.replace("__", "."): v for k, v in values.items()}},
                                    cookie=self.admin)
        self.assertEqual(status, 200, body)

    def add_user(self, name, role=None, email="", password="first pass 1"):
        body = {"name": name, "password": password, "email": email}
        if role:
            body.update(project="default", role=role)
        status, out, _ = self.call("/api/users", "POST", body, cookie=self.admin)
        self.assertEqual(status, 200, out)

    def runner(self):
        """A custom role that starts every kind of run (crawl, build, scenario, execution) and reads everything,
        changing nothing - what the ready-made Executor was until the owner made it the Scenario Builder's only
        (9 Dec): its id, the role made at the first call."""
        status, body, _ = self.call("/api/roles", cookie=self.admin)
        self.assertEqual(status, 200, body)
        if not any(r["id"] == "runner" for r in body["roles"]):
            views = [p["id"] for p in body["permissions"] if p["id"].endswith(".view")]
            status, body, _ = self.call("/api/roles", "POST", {"name": "Runner", "permissions": views + [
                "disc.crawl", "build.run", "asb.run", "exec.run"]}, cookie=self.admin)
            self.assertEqual((status, body.get("created")), (200, "runner"), body)
        return "runner"

    def sign_in(self, name, password, **extra):
        status, body, c = self.call("/api/login", "POST", {"name": name, "password": password, **extra})
        self.assertEqual(status, 200, body)
        return c.split(";")[0]

    def chosen_password(self, name, given="first pass 1", chosen="my own pass 1"):
        """name signs in with the given password and chooses their own; their session cookie."""
        cookie = self.sign_in(name, given)
        status, body, _ = self.call("/api/account/password", "POST", {"current": given, "password": chosen},
                                    cookie=cookie)
        self.assertEqual(status, 200, body)
        return cookie

    def audit(self, action):
        return self.p.store.rows("audit", {"action": action})


class LastSignInTests(Server):
    def test_a_sign_in_writes_no_users_file(self):    # ARC-72
        self.add_user("bob")
        writes = []
        real = self.p.store.doc_put
        self.p.store.doc_put = lambda name, *a, **k: (writes.append(name), real(name, *a, **k))[1]
        self.addCleanup(setattr, self.p.store, "doc_put", real)
        count = lambda: len([w for w in writes if w == "users"])
        start = count()
        self.sign_in("bob", "first pass 1")
        self.sign_in("bob", "first pass 1")
        self.assertEqual(count(), start, "sign-ins write no users file")
        self.assertEqual(self.p.auth.get_user("bob")["last_login"] > 0, True)
        self.assertEqual(len(self.audit("signed_in")), 3, "each sign-in is still audited")   # ann's, and two of bob's
        self.assertTrue(self.p.auth.get_user("bob")["last_login"], "the last sign-in is kept in the database")
        self.assertFalse(self.p.auth._users()["bob"].get("last_login"), "and not in the users file")
        before = count()
        self.chosen_password("bob")          # a password change is a security write: made at once, never held back
        self.assertGreater(count(), before)


class GroupTests(Server):
    def make_group(self, name, members, role=None):
        status, body, _ = self.call("/api/groups", "POST", {"name": name, "members": members}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        gid = body["created"]
        if role:
            status, body, _ = self.call(f"/api/groups/{gid}/roles/default", "PUT", {"role": role}, cookie=self.admin)
            self.assertEqual(status, 200, body)
        return gid

    def test_rights_are_the_union_of_own_and_group_roles_while_groups_are_on(self):
        status, body, _ = self.call("/api/roles", "POST", {"name": "Triager", "permissions": ["exec.triage"]},
                                    cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.add_user("bob", "viewer")
        self.add_user("cy")                                  # no project of their own
        self.make_group("Triage desk", ["bob", "cy"], role="triager")
        bob, cy = self.chosen_password("bob"), self.chosen_password("cy")

        # off (the default): groups are kept but give nothing
        perms = self.call("/api/session", cookie=bob)[1]["user"]["perms"]
        self.assertNotIn("exec.triage", perms)
        self.assertIsNone(self.call("/api/session", cookie=cy)[1]["user"]["project"])

        self.settings(auth__groups=True)
        user = self.call("/api/session", cookie=bob)[1]["user"]
        self.assertIn("exec.triage", user["perms"], "the group's role adds its permissions")
        self.assertIn("build.view", user["perms"], "and the person's own role still counts")
        self.assertEqual(user["roles"], ["viewer", "triager"])
        self.assertEqual(user["role_name"], "Viewer + Triager")
        user = self.call("/api/session", cookie=cy)[1]["user"]
        self.assertEqual(user["project"], "default", "a group's role opens the project")
        self.assertEqual(user["perms"], ["exec.triage"])

    def test_groups_are_for_platform_administrators_and_every_change_is_audited(self):
        self.add_user("bob", "project_admin")
        bob = self.chosen_password("bob")
        self.assertEqual(self.call("/api/groups", cookie=bob)[0], 403)
        gid = self.make_group("Runners", ["bob"], role="executor")
        status, body, _ = self.call(f"/api/groups/{gid}", "PUT", {"members": [], "description": "night runs"},
                                    cookie=self.admin)
        self.assertEqual(status, 200, body)
        status, body, _ = self.call(f"/api/groups/{gid}", "PUT", {"members": ["nobody"]}, cookie=self.admin)
        self.assertEqual(status, 400, "a member must be a user")
        for action in ("group_created", "group_role_set", "group_member_removed", "group_changed"):
            rows = self.audit(action)
            self.assertTrue(rows, action)
            self.assertEqual(rows[0]["actor"], "ann")
        # a role a group holds cannot be deleted
        status, body, _ = self.call("/api/roles", "POST", {"name": "Night", "permissions": ["exec.run"]},
                                    cookie=self.admin)
        self.call(f"/api/groups/{gid}/roles/default", "PUT", {"role": "night"}, cookie=self.admin)
        self.assertEqual(self.call("/api/roles/night/delete", "POST", {}, cookie=self.admin)[0], 400)
        self.assertEqual(self.call(f"/api/groups/{gid}/delete", "POST", {}, cookie=self.admin)[0], 200)
        self.assertTrue(self.audit("group_deleted"))
        self.assertEqual(self.call("/api/roles/night/delete", "POST", {}, cookie=self.admin)[0], 200)

    def test_a_person_is_never_deleted_and_an_archived_one_keeps_their_groups(self):     # GAP-90
        self.add_user("bob", "viewer")
        gid = self.make_group("Readers", ["bob"])
        self.assertEqual(self.call("/api/users/bob/delete", "POST", {}, cookie=self.admin)[0], 403, "refused by the server")
        self.assertEqual(self.call("/api/users/bob/archive", "POST", {}, cookie=self.admin)[0], 200)
        self.assertEqual(self.p.groups.get(gid)["members"], ["bob"], "their data stays")

    def test_a_group_edit_keeps_its_archived_members(self):     # GAP-90: the picker hides them, the server keeps them
        self.add_user("bob", "viewer")
        self.add_user("cy", "viewer")
        gid = self.make_group("Readers", ["bob", "cy"])
        self.assertEqual(self.call("/api/users/bob/archive", "POST", {}, cookie=self.admin)[0], 200)
        status, body, _ = self.call(f"/api/groups/{gid}", "PUT", {"members": ["cy"]}, cookie=self.admin)   # no bob: hidden
        self.assertEqual(status, 200, body)
        self.assertEqual(self.p.groups.get(gid)["members"], ["bob", "cy"], "the archived member stays")
        self.call(f"/api/groups/{gid}", "PUT", {"members": []}, cookie=self.admin)
        self.assertEqual(self.p.groups.get(gid)["members"], ["bob"], "an active one can be removed, an archived one stays")
        self.call("/api/users/bob/restore", "POST", {}, cookie=self.admin)
        self.call(f"/api/groups/{gid}", "PUT", {"members": []}, cookie=self.admin)
        self.assertEqual(self.p.groups.get(gid)["members"], [], "once restored, a person is an ordinary member")

    def test_the_users_list_says_how_long_a_sign_in_lasts(self):          # USR-A
        self.settings(auth__session_hours=3, auth__idle_minutes=45)
        body = self.call("/api/users", cookie=self.admin)[1]
        self.assertEqual(body["session"], {"hours": 3.0, "idle_minutes": 45.0})
        self.settings(auth__session_hours=1.5, auth__idle_minutes=0)
        self.assertEqual(self.call("/api/users", cookie=self.admin)[1]["session"], {"hours": 1.5, "idle_minutes": 0.0})


class PasswordResetTests(Server):
    def setUp(self):
        super().setUp()
        self.sent = []
        self.p.auth.mailer = lambda to, subject, lines: self.sent.append((to, subject, "\n".join(lines)))
        self.p.auth.background = False
        self.link = "https://qe.example.test"                 # the address an administrator set for links
        self.p.auth.link_base = lambda: self.link
        self.add_user("bob", "viewer", email="bob@example.test")

    def token(self):
        text = self.sent[-1][2]
        return text.split("#/reset/")[1].split()[0]

    def test_off_until_an_administrator_turns_it_on(self):
        self.assertEqual(self.call("/api/password-reset", "POST", {"who": "bob"})[0], 404)
        self.assertFalse(self.call("/api/session")[1]["options"]["reset"])
        self.settings(auth__password_reset=True)
        self.assertTrue(self.call("/api/session")[1]["options"]["reset"])

    def test_a_link_by_email_sets_a_new_password_once(self):
        self.settings(auth__password_reset=True)
        old = self.chosen_password("bob")
        status, body, _ = self.call("/api/password-reset", "POST", {"who": "BOB@example.test"})
        self.assertEqual(status, 200)
        self.assertEqual(self.sent[-1][0], ["bob@example.test"])
        token = self.token()
        self.assertNotIn(token, json.dumps(self.p.store.rows("audit")), "the link is never in the audit")
        self.assertNotIn(token, json.dumps(self.p.store.doc_get("password_resets")[0]), "only its hash is kept")
        status, body, _ = self.call("/api/password-reset/confirm", "POST", {"token": token, "password": "short"})
        self.assertEqual(status, 400, "the password rules apply")
        status, body, _ = self.call("/api/password-reset/confirm", "POST", {"token": token, "password": "a new pass 2"})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.call("/api/session", cookie=old)[1]["user"], None, "other sessions end")
        self.sign_in("bob", "a new pass 2")
        self.assertEqual(self.call("/api/login", "POST", {"name": "bob", "password": "my own pass 1"})[0], 401)
        status, body, _ = self.call("/api/password-reset/confirm", "POST", {"token": token, "password": "a new pass 3"})
        self.assertEqual(status, 400, "a link works once")
        self.assertTrue(self.audit("password_reset"))

    def test_the_link_starts_only_with_the_address_an_administrator_set(self):
        # misuse (SEC-55): whoever asks for the link chose the Host and X-Forwarded-Proto the link was built from
        self.settings(auth__password_reset=True)
        self.chosen_password("bob")
        forged = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "evil.example.test"}
        status, body, _ = self.call("/api/password-reset", "POST", {"who": "bob"}, headers=forged)
        self.assertEqual(status, 200, body)
        self.assertIn(f"{self.link}/#/reset/", self.sent[-1][2])
        self.link = ""                                          # no address set: no link, and the screen says why
        for who in ("bob", "nobody"):
            status, body, _ = self.call("/api/password-reset", "POST", {"who": who}, headers=forged)
            self.assertEqual(status, 409, body)
            self.assertIn("platform administrator sets it", body["error"])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.p.store.doc_get("password_resets")[0]), 1, "no new link kept")

    def test_the_answer_does_not_say_whether_an_account_exists(self):
        self.settings(auth__password_reset=True)
        self.add_user("cy")                                    # no email: no link
        answers = [self.call("/api/password-reset", "POST", {"who": who})[1]
                   for who in ("bob", "nobody", "cy", "nobody@example.test")]
        self.assertEqual(len({json.dumps(a) for a in answers}), 1, answers)
        self.assertEqual(len(self.sent), 1, "only bob's account gets a link")
        # SEC-112: what was typed for no account is not kept, only "unknown name", outside the audit chain
        rows = [r for r in self.audit("password_reset_asked") if not (r["after"] or {}).get("matched")]
        self.assertEqual({(r["target"], r["chain"]) for r in rows}, {("unknown name", None)})
        self.assertNotIn("nobody", json.dumps(self.p.store.rows("audit", limit=1000)))

    def test_an_expired_link_and_too_many_asks(self):
        self.settings(auth__password_reset=True)
        self.call("/api/password-reset", "POST", {"who": "bob"})
        token = self.token()
        def expire(data):
            for entry in data.values():
                entry["expires"] = 1
        self.p.store.doc_update("password_resets", expire)
        status, _, _ = self.call("/api/password-reset/confirm", "POST", {"token": token, "password": "a new pass 2"})
        self.assertEqual(status, 400)
        for _ in range(5):
            self.call("/api/password-reset", "POST", {"who": "bob"})
        self.assertEqual(len(self.sent), 3, "at most three links per name in five minutes")


class TwoStepTests(Server):
    def setUp(self):
        super().setUp()
        self.add_user("bob", "viewer")
        self.add_user("cy", "executor")
        self.bob = self.chosen_password("bob")

    def enrol(self, cookie):
        status, s, _ = self.call("/api/account/mfa/setup", "POST", {}, cookie=cookie)
        self.assertEqual(status, 200, s)
        self.assertTrue(s["uri"].startswith("otpauth://totp/"))
        code = mfa.code_at(s["secret"], mfa.now_step())
        status, body, _ = self.call("/api/account/mfa/enable", "POST", {"code": code}, cookie=cookie)
        self.assertEqual(status, 200, body)
        return s["secret"], body["recovery_codes"]

    def test_the_codes_are_those_of_an_authenticator_app(self):
        secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"               # RFC 6238's SHA1 key
        self.assertEqual(mfa.code_at(secret, 59 // 30), "287082")
        self.assertEqual(mfa.code_at(secret, 1111111109 // 30), "081804")

    def test_a_sign_in_asks_for_the_code_once_set_up(self):
        self.assertEqual(self.call("/api/account/mfa/setup", "POST", {}, cookie=self.bob)[0], 400, "off by default")
        self.settings(auth__mfa=True)
        secret, codes = self.enrol(self.bob)
        self.assertEqual(len(codes), 10)
        self.assertNotIn(secret, helpers.raw_all(self.p.store, "SELECT body FROM state_docs WHERE name = 'users'")[0]["body"], "the secret is not in the users document")
        self.assertIn(secret, self.p.store.doc_get("mfa_secrets")[0]["bob"]["secret"], "kept in the database, not in a file")
        self.assertFalse(self.p.auth.mfa_file.exists())
        for path in ("/api/account/mfa", "/api/session", "/api/users", "/api/users/bob", "/api/account",
                     "/api/audit", "/api/events"):         # ARC-50: nothing that reads back returns the secret
            for cookie in (self.bob, self.admin):
                status, body, _ = self.call(path, "GET", None, cookie=cookie)
                self.assertNotIn(secret, json.dumps(body), path)
        self.assertNotIn(secret, json.dumps(self.p.store.rows("events")) + json.dumps(self.p.store.rows("audit")))
        status, body, _ = self.call("/api/login", "POST", {"name": "bob", "password": "my own pass 1"})
        self.assertEqual((status, body["detail"]), (401, {"mfa": "code"}))
        status, body, _ = self.call("/api/login", "POST", {"name": "bob", "password": "my own pass 1", "code": "000000"})
        self.assertEqual(status, 401)
        self.sign_in("bob", "my own pass 1", code=mfa.code_at(secret, mfa.now_step() + 1))
        status, _, _ = self.call("/api/login", "POST", {"name": "bob", "password": "my own pass 1",
                                                        "code": mfa.code_at(secret, mfa.now_step() + 1)})
        self.assertEqual(status, 401, "a code works once")
        self.sign_in("bob", "my own pass 1", code=codes[0])
        status, _, _ = self.call("/api/login", "POST", {"name": "bob", "password": "my own pass 1", "code": codes[0]})
        self.assertEqual(status, 401, "a recovery code works once")
        self.assertTrue(self.audit("mfa_enabled") and self.audit("mfa_recovery_used"))
        # the administrator switches it off: no code is asked
        self.settings(auth__mfa=False)
        self.sign_in("bob", "my own pass 1")

    def test_required_for_a_role_until_set_up_and_an_administrator_resets_it(self):
        self.settings(auth__mfa=True, auth__mfa_required="roles", auth__mfa_roles=["viewer"])
        user = self.call("/api/session", cookie=self.bob)[1]["user"]
        self.assertTrue(user["must_mfa"])
        status, body, _ = self.call("/api/jobs", cookie=self.bob)
        self.assertEqual((status, body.get("detail")), (403, {"mfa": "setup"}))
        cy = self.chosen_password("cy")
        self.assertFalse(self.call("/api/session", cookie=cy)[1]["user"]["must_mfa"], "an executor need not")
        self.assertEqual(self.call("/api/jobs", cookie=cy)[0], 200)
        self.enrol(self.bob)
        self.assertEqual(self.call("/api/jobs", cookie=self.bob)[0], 200)
        status, body, _ = self.call("/api/account/mfa/disable", "POST", {"password": "my own pass 1"}, cookie=self.bob)
        self.assertEqual(status, 400, "required: it stays on")
        status, body, _ = self.call("/api/users/bob", "PUT", {"mfa_reset": True}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.assertIsNone(self.call("/api/session", cookie=self.bob)[1]["user"], "the reset signs them out")
        self.assertEqual(self.audit("user_changed")[0]["after"].get("mfa_reset"), True)


def _prime(bits):
    """A random prime of that many bits (Miller-Rabin): the test sign-in's own RSA key."""
    import random
    rnd = random.SystemRandom()
    while True:
        n = rnd.getrandbits(bits) | (1 << (bits - 1)) | 1
        if any(n % p == 0 for p in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)):
            continue
        d, r = n - 1, 0
        while d % 2 == 0:
            d, r = d // 2, r + 1
        for _ in range(20):
            x = pow(rnd.randrange(2, n - 2), d, n)
            if x in (1, n - 1):
                continue
            for _ in range(r - 1):
                x = pow(x, 2, n)
                if x == n - 1:
                    break
            else:
                break
        else:
            return n


def rsa_key():
    e = 65537
    while True:
        p, q = _prime(512), _prime(512)
        phi = (p - 1) * (q - 1)
        if p != q and phi % e:
            return p * q, e, pow(e, -1, phi)


class CompanySignIn:
    """A loopback OpenID Connect provider: discovery, keys, and a token endpoint that hands out the ID token the
    test prepared for a code (signed RS256 with its own key)."""

    def __init__(self):
        import base64
        import hashlib
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import parse_qs
        self.key = rsa_key()
        self.codes, self.requests = {}, []
        me = self
        b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
        self.b64 = b64

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, data):
                body = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/.well-known/openid-configuration":
                    self.send({"issuer": me.issuer, "authorization_endpoint": me.issuer + "/authorize",
                               "token_endpoint": me.issuer + "/token", "jwks_uri": me.issuer + "/jwks"})
                elif self.path == "/jwks":
                    n, e, _ = me.key
                    self.send({"keys": [{"kty": "RSA", "kid": "k1", "alg": "RS256",
                                         "n": b64(n.to_bytes(128, "big")), "e": b64(e.to_bytes(3, "big"))}]})
                else:
                    self.send_error(404)

            def do_POST(self):
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
                me.requests.append(form)
                grant = me.codes.pop(form.get("code"), None)
                challenge = grant and b64(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
                if not grant or form.get("client_secret") != "s3cret" or challenge != grant["challenge"]:
                    self.send_response(400)
                    self.end_headers()
                    return
                self.send({"id_token": me.token(grant["claims"], grant.get("key"))})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.issuer = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def token(self, claims, key=None):
        import hashlib
        n, _, d = key or self.key
        head = self.b64(json.dumps({"alg": "RS256", "kid": "k1"}).encode())
        body = self.b64(json.dumps(claims).encode())
        info = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(f"{head}.{body}".encode()).digest()
        padded = b"\x00\x01" + b"\xff" * (128 - len(info) - 3) + b"\x00" + info
        return f"{head}.{body}.{self.b64(pow(int.from_bytes(padded, 'big'), d, n).to_bytes(128, 'big'))}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class CompanySignInTests(Server):
    @classmethod
    def setUpClass(cls):
        cls.idp = CompanySignIn()

    @classmethod
    def tearDownClass(cls):
        cls.idp.close()

    def setUp(self):
        super().setUp()
        self.add_user("bob", "viewer", email="Bob@Example.test")

    def turn_on(self):
        self.p.auth.link_base = lambda: self.base             # the address an administrator set (Notifications)
        status, body, _ = self.call("/api/identity", "PUT", {"oidc": {"issuer": self.idp.issuer, "client_id": "valiqe",
                                                                       "client_secret": "s3cret", "label": "the company account"}},
                                    cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.settings(auth__oidc=True, auth__groups=True)

    def come_back(self, claims=None, key=None, state=None, nonce=None, bind=True):
        """Starts a company sign-in, lets the stub sign the claims for it, and comes back: (status, html, cookie)."""
        from urllib.parse import parse_qs, urlparse

        class Stay(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(Stay, urllib.request.ProxyHandler({}))
        try:
            opener.open(self.base + "/api/oidc/start", timeout=30)
            self.fail("no redirect")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 302)
            where = exc.headers["Location"]
            bound = (exc.headers["Set-Cookie"] or "").split(";")[0]
            exc.close()
        q = {k: v[0] for k, v in parse_qs(urlparse(where).query).items()}
        self.assertTrue(where.startswith(self.idp.issuer + "/authorize"))
        self.assertTrue(bound.startswith("qeip_company_state=" + q["state"]))
        self.assertEqual((q["client_id"], q["code_challenge_method"]), ("valiqe", "S256"))
        import time as _t
        full = {"iss": self.idp.issuer, "aud": "valiqe", "exp": _t.time() + 300, "iat": _t.time(),
                "nonce": nonce or q["nonce"], "sub": "id-" + str((claims or {}).get("email")), **(claims or {})}
        self.idp.codes["c1"] = {"claims": full, "challenge": q["code_challenge"], "key": key}
        status, page, cookie = self.call(f"/api/oidc/callback?code=c1&state={state or q['state']}", raw=True,
                                         cookie=bound if bind else None)
        return status, page.decode(), cookie

    def test_off_until_set_up_and_turned_on(self):
        self.assertFalse(self.call("/api/session")[1]["options"]["company"])
        status, page, _ = self.call("/api/oidc/start", raw=True)
        self.assertEqual(status, 403)
        self.turn_on()
        options = self.call("/api/session")[1]["options"]
        self.assertEqual((options["company"], options["company_label"]), (True, "the company account"))
        view = self.call("/api/identity", cookie=self.admin)[1]
        self.assertIs(view["oidc"]["client_secret"], True)
        self.assertNotIn("s3cret", self.p.identity.file.read_text(encoding="utf-8"))
        self.assertIn("s3cret", self.p.identity.secrets_file.read_text(encoding="utf-8"))
        self.assertNotIn("s3cret", json.dumps(self.p.store.rows("audit")))
        bob = self.chosen_password("bob")
        self.assertEqual(self.call("/api/identity", cookie=bob)[0], 403)

    def test_a_callback_from_another_browser_signs_nobody_in(self):
        """SEC-77: an attacker's callback link opened in a victim's browser carries no state cookie."""
        self.turn_on()
        status, page, cookie = self.come_back({"email": "bob@example.test", "email_verified": True}, bind=False)
        self.assertEqual(status, 403)
        self.assertIn("not started in this browser", page)
        self.assertIsNone(cookie)

    def test_a_known_email_signs_in_as_that_user(self):
        self.turn_on()
        status, page, cookie = self.come_back({"email": "bob@example.TEST", "email_verified": True})
        self.assertEqual(status, 200, page)
        self.assertIn('http-equiv="refresh"', page)
        user = self.call("/api/session", cookie=cookie.split(";")[0])[1]["user"]
        self.assertEqual((user["name"], user["role"]), ("bob", "viewer"))
        self.assertEqual(self.audit("signed_in")[0]["after"], {"via": "oidc"})

    def test_a_first_sign_in_adds_the_person_with_no_rights_unless_a_group_maps_them(self):
        self.turn_on()
        status, body, _ = self.call("/api/groups", "POST", {"name": "QA", "external": "qa-team"}, cookie=self.admin)
        self.call(f"/api/groups/{body['created']}/roles/default", "PUT", {"role": "executor"}, cookie=self.admin)
        status, page, cookie = self.come_back({"email": "dee@example.test", "name": "Dee", "email_verified": True})
        self.assertEqual(status, 200, page)
        user = self.call("/api/session", cookie=cookie.split(";")[0])[1]["user"]
        self.assertEqual((user["name"], user["project"]), ("dee@example.test", None), "no rights of their own")
        self.assertEqual(self.p.auth.get_user("dee@example.test")["source"], "oidc")
        status, page, cookie = self.come_back({"email": "dee@example.test", "groups": ["qa-team", "other"]})
        user = self.call("/api/session", cookie=cookie.split(";")[0])[1]["user"]
        self.assertEqual((user["project"], user["role"]), ("default", "executor"), "the mapped group's role")
        self.come_back({"email": "dee@example.test", "groups": []})
        self.assertEqual(self.p.groups.get(body["created"])["members"], [], "out when the directory says so")
        self.assertEqual(self.audit("user_created")[0]["after"]["source"], "oidc")
        self.assertTrue(self.audit("group_member_added") and self.audit("group_member_removed"))
        self.assertEqual(self.call("/api/login", "POST", {"name": "dee@example.test", "password": ""})[0], 401,
                         "no password sign-in for a company account")

    def test_password_sign_in_can_be_turned_off_only_while_the_company_sign_in_is_on(self):
        """DEP-01: auth.password_login off leaves only the company sign-in, never locks everyone out."""
        self.settings(auth__password_login=False)                       # company sign-in still off: no effect
        self.assertEqual(self.call("/api/login", "POST", {"name": "ann", "password": "a long secret 1"})[0], 200)
        self.turn_on()
        status, body, _ = self.call("/api/login", "POST", {"name": "ann", "password": "a long secret 1"})
        self.assertEqual(status, 403, body)
        self.assertIn("company sign-in", body["error"] if "error" in body else str(body))
        self.assertFalse(self.p.auth.sign_in_options()["password"])
        with mock.patch.dict("os.environ", {"QE_ALLOW_PASSWORD_LOGIN": "1"}):      # the way back in
            self.assertEqual(self.call("/api/login", "POST", {"name": "ann", "password": "a long secret 1"})[0], 200)
        status, page, cookie = self.come_back({"email": "bob@example.test", "email_verified": True})
        self.assertEqual(status, 200, "the company sign-in itself still works")

    def test_only_a_platform_administrator_can_change_password_sign_in(self):
        """DEP-01 follow-up: /api/settings is platform-only; a project admin or engineer is refused, nothing changes."""
        for name, role in (("pam", "project_admin"), ("eng", "test_engineer")):
            self.add_user(name, role=role)
            cookie = self.sign_in(name, "first pass 1")
            status, body, _ = self.call("/api/settings", "PUT", {"changes": {"auth.password_login": False}},
                                        cookie=cookie)
            self.assertEqual(status, 403, (role, body))
        self.assertIsNot(self.p.settings.get("auth.password_login"), False)

    def test_a_forged_or_replayed_answer_is_refused(self):
        self.turn_on()
        other = rsa_key()
        status, page, cookie = self.come_back({"email": "bob@example.test"}, key=other)
        self.assertEqual((status, cookie), (403, None))
        self.assertIn("signature", page)
        status, page, cookie = self.come_back({"email": "bob@example.test"}, nonce="another")
        self.assertEqual((status, cookie), (403, None))
        status, page, cookie = self.come_back({"email": "bob@example.test"}, state="made-up")
        self.assertEqual((status, cookie), (403, None))
        status, page, cookie = self.come_back({"email": "bob@example.test", "aud": "someone-else"})
        self.assertEqual((status, cookie), (403, None))
        self.call("/api/users/bob", "PUT", {"disabled": True}, cookie=self.admin)
        status, page, cookie = self.come_back({"email": "bob@example.test", "email_verified": True})
        self.assertEqual((status, cookie), (403, None), "a disabled user stays out")
        self.assertIn("disabled", page)

    def test_an_email_matches_only_when_verified_and_an_administrator_only_once_allowed(self):
        # misuse (SEC-54): a company account whose email is not verified, or that merely carries a platform
        # administrator's email, must not become that VALIQE user
        self.turn_on()
        status, page, cookie = self.come_back({"email": "bob@example.test", "sub": "b-1"})     # no email_verified
        self.assertEqual((status, cookie), (403, None))
        self.assertIn("not verified", page)
        self.call("/api/users/ann", "PUT", {"email": "ann@example.test"}, cookie=self.admin)
        ann = {"email": "ann@example.test", "email_verified": True, "sub": "a-1"}
        status, page, cookie = self.come_back(ann)
        self.assertEqual((status, cookie), (403, None), "a platform administrator is never matched by email alone")
        self.assertEqual(self.audit("sign_in_failed")[0]["after"]["why"], "platform administrator not linked")
        # SEC-112: a refused company sign-in names the account it matched (bob, ann), outside the audit chain
        self.assertEqual([(r["target"], r["chain"]) for r in self.audit("sign_in_failed")],
                         [("ann", None), ("bob", None)])
        from qeip.auth import AuthError
        with self.assertRaises(AuthError):
            self.p.auth._company_refused("stranger@example.test", "several users have this email", "refused")
        self.assertEqual(self.audit("sign_in_failed")[0]["target"], "unknown name")
        status, body, _ = self.call("/api/users/ann", "PUT", {"company_link": True}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        status, page, cookie = self.come_back(ann)
        self.assertEqual(status, 200, page)
        self.assertEqual(self.call("/api/session", cookie=cookie.split(";")[0])[1]["user"]["name"], "ann")
        # the first match links the account: the same company account signs in; another one with that email not
        status, page, cookie = self.come_back({"email": "bob@example.test", "email_verified": True, "sub": "b-1"})
        self.assertEqual(status, 200, page)
        self.assertEqual(self.p.auth.get_user("bob")["company_subject"], self.idp.issuer + "|b-1")
        status, page, cookie = self.come_back({"email": "bob@example.test", "email_verified": True, "sub": "b-2"})
        self.assertEqual((status, cookie), (403, None), "another company account with the same email")
        status, page, cookie = self.come_back({"email": "bob@example.test", "sub": "b-1"})
        self.assertEqual(status, 200, "the linked company account, verified or not")

    def test_an_unverified_email_makes_no_user(self):
        # misuse (SEC-57): a company account that merely claims an address became a new VALIQE user named after it
        self.turn_on()
        status, page, cookie = self.come_back({"email": "dee@example.test", "name": "Dee"})   # no email_verified
        self.assertEqual((status, cookie), (403, None))
        self.assertIn("not verified", page)
        self.assertIsNone(self.p.auth.get_user("dee@example.test"), "no user made")
        self.assertEqual(sorted(r["target"] for r in self.audit("user_created")), ["ann", "bob"], "no one new")
        self.assertEqual(self.audit("sign_in_failed")[-1]["after"]["why"], "email not verified")

    def test_the_sign_in_returns_only_to_the_address_an_administrator_set(self):
        # misuse (SEC-57): the redirect address was built from the request's Host and X-Forwarded-Proto
        from urllib.parse import parse_qs, urlparse
        self.turn_on()
        self.p.auth.link_base = lambda: "https://qe.example.test/"

        class Stay(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(Stay, urllib.request.ProxyHandler({}))
        forged = urllib.request.Request(self.base + "/api/oidc/start",
                                        headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "evil.example.test"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            opener.open(forged, timeout=30)
        with caught.exception as exc:
            self.assertEqual(exc.code, 302)
            q = parse_qs(urlparse(exc.headers["Location"]).query)
        self.assertEqual(q["redirect_uri"], ["https://qe.example.test/api/oidc/callback"])
        self.p.auth.link_base = lambda: ""                     # none set: company sign-in refused, saying why
        status, page, _ = self.call("/api/oidc/start", raw=True)
        self.assertEqual(status, 403)
        self.assertIn("platform administrator sets it", page.decode())

    def test_two_step_sign_in_applies_after_the_company_sign_in_unless_trusted(self):
        # misuse (SEC-54): someone who holds only the company account of a person with two-step sign-in
        from qeip.auth import COOKIE
        self.turn_on()
        self.settings(auth__mfa=True)
        bob = self.chosen_password("bob")
        status, s, _ = self.call("/api/account/mfa/setup", "POST", {}, cookie=bob)
        self.assertEqual(status, 200, s)
        status, body, _ = self.call("/api/account/mfa/enable", "POST",
                                    {"code": mfa.code_at(s["secret"], mfa.now_step())}, cookie=bob)
        self.assertEqual(status, 200, body)
        verified = {"email": "bob@example.test", "email_verified": True}
        status, page, cookie = self.come_back(verified)
        self.assertEqual(status, 200, page)
        step = cookie.split(";")[0]
        self.assertFalse(step.startswith(COOKIE + "="), "no session before the code")
        session = self.call("/api/session", cookie=step)[1]
        self.assertEqual((session["user"], session["options"].get("company_code")), (None, True))
        self.assertEqual(self.call("/api/jobs", cookie=step)[0], 401)
        status, body, _ = self.call("/api/oidc/code", "POST", {"code": "000000"}, cookie=step)
        self.assertEqual((status, body.get("detail")), (401, {"mfa": "code"}))
        self.assertEqual(self.call("/api/oidc/code", "POST", {"code": mfa.code_at(s["secret"], mfa.now_step() + 1)})[0],
                         401, "no ticket, no sign-in")
        status, body, signed = self.call("/api/oidc/code", "POST",
                                         {"code": mfa.code_at(s["secret"], mfa.now_step() + 1)}, cookie=step)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.call("/api/session", cookie=signed.split(";")[0])[1]["user"]["name"], "bob")
        status, _, _ = self.call("/api/oidc/code", "POST", {"code": "000000"}, cookie=step)
        self.assertEqual(status, 401, "a ticket works once")
        # an administrator trusts the company's own second step: no VALIQE code
        self.settings(auth__oidc_trust_mfa=True)
        status, page, cookie = self.come_back(verified)
        self.assertTrue(cookie.startswith(COOKIE + "="), page)

    def test_required_two_step_spares_company_only_people_only_when_trusted(self):
        self.turn_on()
        self.come_back({"email": "dee@example.test", "email_verified": True})
        self.settings(auth__mfa=True, auth__mfa_required="everyone")
        self.assertTrue(self.p.auth.mfa_required("dee@example.test"))
        self.assertTrue(self.p.auth.mfa_required("bob"))
        self.p.settings.save({"auth.oidc_trust_mfa": True})      # (the administrator, who has no app yet)
        self.assertFalse(self.p.auth.mfa_required("dee@example.test"), "signs in only through the company")
        self.assertTrue(self.p.auth.mfa_required("bob"), "bob has a password here")


class DirectorySyncTests(Server):
    """The test is the company directory: a SCIM 2.0 client on the loopback, as a directory service calls it."""

    def setUp(self):
        super().setUp()
        status, body, _ = self.call("/api/identity/scim-token", "POST", {}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.token = body["new_token"]
        self.settings(auth__scim=True, auth__groups=True)

    def scim(self, path, method="GET", body=None, token=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {token or self.token}", "Accept": "application/scim+json"}
        if data:
            headers["Content-Type"] = "application/scim+json"
        req = urllib.request.Request(self.base + "/api/scim/v2" + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                text = resp.read()
                return resp.status, json.loads(text) if text else None
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read() or b"{}")

    def test_off_or_without_the_token_nothing_opens(self):
        self.assertEqual(self.scim("/Users", token="wrong")[0], 401)
        self.assertNotIn(self.token, json.dumps(self.p.store.rows("audit")))
        self.assertFalse(self.p.identity.file.exists() and self.token in self.p.identity.file.read_text(encoding="utf-8"))
        self.assertIn(self.token, self.p.identity.secrets_file.read_text(encoding="utf-8"))
        self.assertIs(self.call("/api/identity", cookie=self.admin)[1]["scim"]["token"], True)
        self.settings(auth__scim=False)
        self.assertEqual(self.scim("/Users")[0], 404)
        self.settings(auth__scim=True)
        self.assertEqual(self.scim("/ServiceProviderConfig")[1]["patch"], {"supported": True})
        self.call("/api/identity/scim-token/remove", "POST", {}, cookie=self.admin)
        self.assertEqual(self.scim("/Users")[0], 401, "a removed token stops working")

    def test_a_bearer_header_stands_in_for_the_mark_only_on_the_directory_routes_with_its_token(self):
        # misuse (SEC-55): an Authorization header let any bodyless write through the cross-site check
        self.add_user("bob", "viewer")

        def unmarked(path, method="DELETE", token=None, cookie=None):
            headers = {"Authorization": f"Bearer {token or self.token}", **({"Cookie": cookie} if cookie else {})}
            req = urllib.request.Request(self.base + path, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return resp.status, resp.read()
            except urllib.error.HTTPError as exc:
                with exc:
                    return exc.code, exc.read()

        status, body = unmarked("/api/users/bob", cookie=self.admin)
        self.assertEqual(status, 403, body)
        self.assertIsNotNone(self.p.auth.get_user("bob"), "a portal route is not the directory's")
        self.assertEqual(self.scim("/Users", "POST", {"userName": "cal"})[0], 201)
        status, body = unmarked("/api/scim/v2/Users/cal", token="made-up")
        # a pipeline's call (no cookie) is answered by the route for its token: a wrong one is 401 (GAP-40)
        self.assertEqual(status, 401, "a wrong token is no mark either")
        self.assertIsNotNone(self.p.auth.get_user("cal"))
        status, body = unmarked("/api/scim/v2/Users/cal")
        self.assertEqual(status, 204, body)
        self.assertTrue(self.p.auth.get_user("cal")["archived"], "the directory's removal archives (GAP-90)")

    def test_the_directory_adds_changes_disables_and_removes_users(self):
        status, user = self.scim("/Users", "POST", {"schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
                                                     "userName": "eve@example.test", "externalId": "e-1",
                                                     "name": {"givenName": "Eve", "familyName": "Ray"},
                                                     "emails": [{"value": "eve@example.test", "primary": True}],
                                                     "active": True})
        self.assertEqual(status, 201, user)
        self.assertEqual((user["id"], user["displayName"], user["active"]), ("eve@example.test", "Eve Ray", True))
        self.assertEqual(self.scim("/Users", "POST", {"userName": "eve@example.test"})[0], 409)
        found = self.scim('/Users?filter=userName%20eq%20%22EVE@example.test%22')[1]
        self.assertEqual((found["totalResults"], found["Resources"][0]["externalId"]), (1, "e-1"))
        self.assertEqual(self.p.auth.get_user("eve@example.test")["projects"], {}, "no project rights")
        # an existing user linked to a company account, signed in, is disabled by the directory (the PATCH as
        # directories send it)
        self.add_user("bob", "viewer", email="bob@example.test")
        self.p.auth._company_link("bob", "https://idp.example.test|b-1")
        bob = self.chosen_password("bob")
        status, body = self.scim("/Users/bob", "PATCH", {"schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
                                                        "Operations": [{"op": "Replace", "path": "active",
                                                                        "value": "False"}]})
        self.assertEqual((status, body["active"]), (200, False))
        self.assertIsNone(self.call("/api/session", cookie=bob)[1]["user"], "their session ends")
        status, body = self.scim("/Users/eve@example.test", "PUT", {"userName": "eve@example.test",
                                                                    "displayName": "Eve R.", "active": True,
                                                                    "emails": [{"value": "eve.r@example.test"}]})
        self.assertEqual((status, body["emails"][0]["value"]), (200, "eve.r@example.test"))
        self.assertEqual(self.scim("/Users/eve@example.test", "DELETE")[0], 204)
        self.assertTrue(self.p.auth.get_user("eve@example.test")["archived"], "the directory's removal archives (GAP-90)")
        self.assertIs(self.scim("/Users/eve@example.test")[1]["active"], False)
        self.assertEqual(self.scim("/Users/ann", "PATCH", {"Operations": [{"op": "replace", "path": "active",
                                                                            "value": False}]})[0], 403,
                         "a platform administrator is not the directory's")
        for action, target in (("user_created", "eve@example.test"), ("user_changed", "bob"),
                               ("user_archived", "eve@example.test")):
            actors = {r["actor"] for r in self.audit(action) if r["target"] == target}
            self.assertEqual(actors, {"directory sync"}, action)

    def test_the_directory_never_changes_an_administrator_or_a_user_it_does_not_own(self):
        # misuse (SEC-57): directory sync edited, renamed, disabled and removed local platform administrators
        self.add_user("zed", "viewer")
        self.call("/api/users/zed", "PUT", {"platform_admin": True}, cookie=self.admin)
        self.assertTrue(self.p.auth.get_user("zed")["platform_admin"])
        self.add_user("bob", "viewer")                            # a local user, not linked to a company account
        patch = lambda field, value: {"Operations": [{"op": "replace", "path": field, "value": value}]}
        for who in ("zed", "bob"):
            before = self.p.auth.get_user(who)
            for path, method, body in ((f"/Users/{who}", "PATCH", patch("active", False)),
                                       (f"/Users/{who}", "PATCH", patch("displayName", "Someone else")),
                                       (f"/Users/{who}", "PATCH", patch("emails", "x@example.test")),
                                       (f"/Users/{who}", "PUT", {"userName": who, "displayName": "Renamed"}),
                                       (f"/Users/{who}", "DELETE", None)):
                status, out = self.scim(path, method, body)
                self.assertEqual(status, 403, (who, method, out))
            self.assertEqual(self.p.auth.get_user(who), before, f"{who} is unchanged")
        status, group = self.scim("/Groups", "POST", {"displayName": "Ops", "members": [{"value": "bob"}]})
        self.assertEqual(status, 403, "no group puts a local user in")
        self.assertEqual(self.scim("/Users", "POST", {"userName": "fay"})[0], 201)
        status, group = self.scim("/Groups", "POST", {"displayName": "Ops", "members": [{"value": "fay"}]})
        self.assertEqual(status, 201, group)
        gid = group["id"]
        self.assertEqual(self.scim(f"/Groups/{gid}", "PATCH", {"Operations": [
            {"op": "add", "path": "members", "value": [{"value": "zed"}]}]})[0], 403)
        self.p.groups.add_member(gid, "bob")                      # an administrator puts bob in, in VALIQE
        status, body = self.scim(f"/Groups/{gid}", "PUT", {"displayName": "Ops", "members": [{"value": "fay"}]})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.p.groups.get(gid)["members"], ["bob", "fay"], "the directory's list keeps bob")
        self.assertEqual(self.scim(f"/Groups/{gid}", "PATCH", {"Operations": [
            {"op": "remove", "path": 'members[value eq "bob"]'}]})[0], 403)
        refused = self.audit("directory_sync_refused")
        self.assertEqual({r["target"] for r in refused}, {"zed", "bob"})
        self.assertEqual({r["actor"] for r in refused}, {"directory sync"})
        self.assertIn("platform administrator", {r["after"]["why"] for r in refused})

    def test_the_directory_keeps_groups_and_their_members_get_the_group_role(self):
        for name in ("fay", "gus"):
            self.assertEqual(self.scim("/Users", "POST", {"userName": name})[0], 201)
        status, group = self.scim("/Groups", "POST", {"displayName": "Release testers", "externalId": "g-9",
                                                      "members": [{"value": "fay"}]})
        self.assertEqual(status, 201, group)
        gid = group["id"]
        self.assertEqual(self.scim("/Groups", "POST", {"displayName": "Release testers"})[0], 409)
        self.assertEqual(self.scim("/Groups", "POST", {"displayName": "X", "members": [{"value": "nobody"}]})[0], 400)
        self.call(f"/api/groups/{gid}/roles/default", "PUT", {"role": "executor"}, cookie=self.admin)
        self.assertEqual(self.p.auth.context("fay")["role"], "executor", "the administrator's role for the group")
        status, body = self.scim(f"/Groups/{gid}", "PATCH", {"Operations": [
            {"op": "add", "path": "members", "value": [{"value": "gus"}]},
            {"op": "remove", "path": 'members[value eq "fay"]'}]})
        self.assertEqual(status, 200, body)
        self.assertEqual([m["value"] for m in body["members"]], ["gus"])
        self.assertIsNone(self.p.auth.context("fay")["project"])
        listed = self.scim('/Groups?filter=displayName%20eq%20%22release%20testers%22&excludedAttributes=members')[1]
        self.assertEqual(listed["totalResults"], 1)
        self.assertNotIn("members", listed["Resources"][0])
        self.assertEqual(self.scim("/Users/gus")[1]["groups"][0]["value"], gid)
        self.assertEqual(self.scim(f"/Groups/{gid}", "DELETE")[0], 204)
        self.assertIsNone(self.p.groups.get(gid))
        for action in ("group_created", "group_member_added", "group_member_removed", "group_deleted"):
            self.assertEqual(self.audit(action)[0]["actor"], "directory sync", action)

    def test_the_directory_does_not_drop_an_archived_member_and_active_true_restores(self):      # GAP-90
        for name in ("fay", "gus"):
            self.assertEqual(self.scim("/Users", "POST", {"userName": name})[0], 201)
        gid = self.scim("/Groups", "POST", {"displayName": "Testers", "members": [{"value": "fay"}, {"value": "gus"}]})[1]["id"]
        self.assertEqual(self.scim("/Users/fay", "DELETE")[0], 204, "a directory's removal archives")
        self.assertTrue(self.p.auth.get_user("fay")["archived"])
        status, body = self.scim(f"/Groups/{gid}", "PUT", {"displayName": "Testers", "members": [{"value": "gus"}]})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.p.groups.get(gid)["members"], ["fay", "gus"], "PUT keeps the archived member")
        status, body = self.scim(f"/Groups/{gid}", "PATCH", {"Operations": [{"op": "replace", "path": "members", "value": []}]})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.p.groups.get(gid)["members"], ["fay"], "PATCH replace keeps the archived member")
        status, body = self.scim(f"/Groups/{gid}", "PATCH", {"Operations": [{"op": "remove", "path": "members"}]})
        self.assertEqual(self.p.groups.get(gid)["members"], ["fay"], "PATCH remove of every member keeps them")
        # a directory saying active again restores the person, audited like Restore
        self.assertEqual(self.scim("/Users/fay")[1]["active"], False)
        status, body = self.scim("/Users/fay", "PATCH", {"Operations": [{"op": "replace", "path": "active", "value": True}]})
        self.assertEqual(status, 200, body)
        self.assertFalse(self.p.auth.get_user("fay").get("archived"))
        self.assertTrue(body["active"])
        self.assertTrue(self.audit("user_restored"))
        self.scim("/Users/gus", "DELETE")
        status, body = self.scim("/Users/gus", "PUT", {"userName": "gus", "active": True})
        self.assertEqual(status, 200, body)
        self.assertFalse(self.p.auth.get_user("gus").get("archived"), "PUT with active true restores too")
        self.assertEqual(len(self.audit("user_restored")), 2)


if __name__ == "__main__":
    unittest.main()
