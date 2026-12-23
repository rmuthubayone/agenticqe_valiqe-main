"""
Company sign-in through OpenID Connect (GAP-25), and the settings it shares with directory sync (scim.py).

A platform administrator turns it on (Platform settings › Sign-in › Company sign-in, auth.oidc) and sets the
company's sign-in service (Administration › Users › Company sign-in): its issuer address, the client id VALIQE has
there and the client secret, which is kept in data/identity.secrets.json (git-ignored as every *.secrets.json) and
never shown again. The sign-in screen then offers "Sign in with <label>".

The flow (authorization code with PKCE): /api/oidc/start sends the browser to the issuer's sign-in with a random
state, nonce and code verifier; the issuer sends it back to /api/oidc/callback with a code, which VALIQE exchanges
for an ID token at the issuer's token endpoint (with the client secret). The token's signature (RS256 against the
issuer's published keys, or HS256 with the client secret), issuer, audience, expiry and nonce are checked.

The person is the VALIQE user linked to the token's issuer and subject (sub); else the user with the token's email
(any case), only when the token marks that email verified (email_verified true), and never a platform
administrator unless a platform administrator allowed that account's link (Administration › Users); the first
match links the account. No user is ever made from an email the token does not mark verified (SEC-57). The
issuer sends the browser back to the address a platform administrator set for links (auth.link_base), never one
built from the request's Host or forwarding headers; with none set the company sign-in is refused. A first sign-in
creates the user with no project rights (source "oidc", no password); the
company directory's groups in the token (the group claim, "groups" unless set) put them into the VALIQE groups
that name those directory groups (groups.py external), and take them out of such groups the token no longer names.
A person with VALIQE's two-step sign-in gives its code after the company sign-in too, unless an administrator
trusts the company's own second step (auth.oidc_trust_mfa, off by default; auth.py company_sign_in).

The issuer and its endpoints must be https; http only on this machine (127.0.0.1 / localhost: a local test
service).

Files (data/, out of git):
    identity.json          {"oidc": {"issuer", "client_id", "label", "group_claim", "scopes"}}
    identity.secrets.json  {"oidc_client_secret", "scim_token"}

Usage (api.Platform):
    platform.identity = IdentityConfig(paths, store)
    platform.oidc = Oidc(platform.identity, settings)
    url = platform.oidc.start("https://valiqe.example/api/oidc/callback")
    claims = platform.oidc.finish(code, state)      # {"email", "name", "groups", ...}; OidcError
    who = platform.oidc.person(claims)              # {"email", "display", "groups", "verified", "subject"}
"""

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from urllib import parse as urlparse_mod
from urllib import request as urlrequest
from urllib.parse import urlparse

from qeip.config import read_json, write_json

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
PENDING_S = 600                 # a sign-in started must come back within this
DISCOVERY_S = 3600              # the issuer's settings and keys are read again after this
SKEW_S = 120                    # clock difference allowed on exp / iat
TIMEOUT = 15
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")       # PKCS#1 v1.5 DigestInfo


class OidcError(Exception):
    """A sign-in that cannot go on; the message is the person's."""


def b64url_decode(text):
    text = str(text)
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def rs256_valid(n, e, signed, signature):
    """True when signature is the RSASSA-PKCS1-v1_5 SHA-256 signature of signed under the public key (n, e)."""
    size = (n.bit_length() + 7) // 8
    if len(signature) != size:
        return False
    found = pow(int.from_bytes(signature, "big"), e, n).to_bytes(size, "big")
    info = SHA256_PREFIX + hashlib.sha256(signed).digest()
    wanted = b"\x00\x01" + b"\xff" * (size - len(info) - 3) + b"\x00" + info
    return hmac.compare_digest(found, wanted)


def check_address(url):
    """ValueError unless url is https (http on this machine only) and an address the portal may call."""
    from qeip.outbound import check_url
    parsed = urlparse(str(url or ""))
    if parsed.scheme != "https" and not (parsed.scheme == "http" and (parsed.hostname or "") in LOOPBACK):
        raise ValueError("the address must start with https:// (http:// only on this machine)")
    check_url(url)
    return url


class IdentityConfig:
    """identity.json and identity.secrets.json: the company sign-in and directory sync settings."""

    def __init__(self, paths, store):
        self.store = store
        self.file = paths.data / "identity.json"
        self.secrets_file = paths.data / "identity.secrets.json"
        self.lock = threading.RLock()

    def _read(self, path):
        try:
            data = read_json(path, {}) or {}
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    def data(self):
        return self._read(self.file)

    def secrets(self):
        return self._read(self.secrets_file)

    def oidc(self):
        return {"issuer": "", "client_id": "", "label": "company account", "group_claim": "groups",
                "scopes": "openid email profile", **(self.data().get("oidc") or {})}

    def view(self):
        secret = self.secrets()
        return {"oidc": {**self.oidc(), "client_secret": bool(secret.get("oidc_client_secret"))},
                "scim": {"token": bool(secret.get("scim_token")), "base": "/api/scim/v2"}}

    def save_oidc(self, body):
        """{"issuer", "client_id", "client_secret" (empty keeps it), "remove_secret", "label", "group_claim"};
        audited without the secret. ValueError {field: problem}."""
        body = body if isinstance(body, dict) else {}
        issuer = str(body.get("issuer") or "").strip().rstrip("/")
        errors = {}
        if issuer:
            try:
                check_address(issuer)
            except ValueError as exc:
                errors["issuer"] = str(exc)
        client_id = str(body.get("client_id") or "").strip()[:300]
        label = str(body.get("label") or "company account").strip()[:60]
        claim = str(body.get("group_claim") or "groups").strip()[:80]
        if errors:
            raise ValueError(errors)
        with self.lock:
            before = self.view()["oidc"]
            data, secret = self.data(), self.secrets()
            data["oidc"] = {"issuer": issuer, "client_id": client_id, "label": label, "group_claim": claim,
                            "scopes": "openid email profile"}
            write_json(self.file, data)
            given = str(body.get("client_secret") or "")
            if body.get("remove_secret") or given:
                if given and not body.get("remove_secret"):
                    secret["oidc_client_secret"] = given
                else:
                    secret.pop("oidc_client_secret", None)
                write_json(self.secrets_file, secret)
            after = self.view()["oidc"]
        self.store.audit("identity_changed", "company sign-in",
                         before={k: v for k, v in before.items() if after.get(k) != v},
                         after={k: v for k, v in after.items() if before.get(k) != v})
        return after

    def new_scim_token(self):
        """A new directory sync token (shown once; the old one stops working)."""
        token = secrets.token_urlsafe(32)
        with self.lock:
            secret = self.secrets()
            secret["scim_token"] = token
            write_json(self.secrets_file, secret)
        self.store.audit("identity_changed", "directory sync", after={"token": "new"})
        return token

    def remove_scim_token(self):
        with self.lock:
            secret = self.secrets()
            if secret.pop("scim_token", None) is not None:
                write_json(self.secrets_file, secret)
        self.store.audit("identity_changed", "directory sync", after={"token": "removed"})

    def scim_token_ok(self, token):
        wanted = self.secrets().get("scim_token")
        return bool(wanted and token) and hmac.compare_digest(str(wanted), str(token))


class Oidc:
    def __init__(self, identity, settings, opener=None):
        self.identity, self.settings = identity, settings
        self.opener = opener          # None: straight to an issuer on this machine, else through any proxy set
        self._pending = {}            # state -> {nonce, verifier, redirect_uri, at}
        self._cache = {}              # issuer -> (at, discovery, keys)
        self._lock = threading.Lock()

    def enabled(self):
        conf = self.identity.oidc()
        return bool(self.settings.get("auth.oidc") and conf["issuer"] and conf["client_id"])

    def label(self):
        return self.identity.oidc()["label"]

    # ---------------- the issuer ----------------

    def _get_json(self, url, data=None, headers=None):
        check_address(url)
        req = urlrequest.Request(url, data=data, headers={"Accept": "application/json", **(headers or {})})
        opener = self.opener or (urlrequest.build_opener(urlrequest.ProxyHandler({}))
                                 if (urlparse(url).hostname or "") in LOOPBACK else urlrequest.build_opener())
        try:
            with opener.open(req, timeout=TIMEOUT) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except OSError as exc:
            raise OidcError(f"the company sign-in did not answer: {exc}")
        except ValueError:
            raise OidcError("the company sign-in answered something other than JSON")

    def discovery(self, refresh=False):
        issuer = self.identity.oidc()["issuer"]
        with self._lock:
            cached = self._cache.get(issuer)
        if cached and not refresh and time.time() - cached[0] < DISCOVERY_S:
            return cached[1]
        found = self._get_json(issuer + "/.well-known/openid-configuration")
        if str(found.get("issuer") or "").rstrip("/") != issuer:
            raise OidcError("the company sign-in names another issuer")
        for key in ("authorization_endpoint", "token_endpoint"):
            if not found.get(key):
                raise OidcError(f"the company sign-in has no {key}")
        with self._lock:
            self._cache[issuer] = (time.time(), found, None)
        return found

    def _keys(self, refresh=False):
        issuer = self.identity.oidc()["issuer"]
        found = self.discovery()
        with self._lock:
            cached = self._cache.get(issuer)
        if cached and cached[2] is not None and not refresh:
            return cached[2]
        if not found.get("jwks_uri"):
            raise OidcError("the company sign-in publishes no keys")
        keys = self._get_json(found["jwks_uri"]).get("keys") or []
        with self._lock:
            self._cache[issuer] = (cached[0] if cached else time.time(), found, keys)
        return keys

    # ---------------- the flow ----------------

    def start(self, redirect_uri):
        """The issuer's sign-in address for this browser (a new state, nonce and PKCE code verifier)."""
        if not self.enabled():
            raise OidcError("company sign-in is off")
        conf, found = self.identity.oidc(), self.discovery()
        check_address(found["authorization_endpoint"])
        state, nonce, verifier = (secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48))
        now = time.time()
        with self._lock:
            self._pending = {k: v for k, v in self._pending.items() if now - v["at"] < PENDING_S}
            if len(self._pending) > 10_000:
                raise OidcError("too many sign-ins in progress: try again in a few minutes")
            self._pending[state] = {"nonce": nonce, "verifier": verifier, "redirect_uri": redirect_uri, "at": now}
        query = {"response_type": "code", "client_id": conf["client_id"], "redirect_uri": redirect_uri,
                 "scope": conf.get("scopes") or "openid email profile", "state": state, "nonce": nonce,
                 "code_challenge": b64url(hashlib.sha256(verifier.encode("ascii")).digest()),
                 "code_challenge_method": "S256"}
        sep = "&" if "?" in found["authorization_endpoint"] else "?"
        return found["authorization_endpoint"] + sep + urlparse_mod.urlencode(query)

    def finish(self, code, state):
        """The checked ID token's claims of a sign-in coming back; OidcError."""
        with self._lock:
            pending = self._pending.pop(str(state or ""), None)
        if not pending or time.time() - pending["at"] >= PENDING_S:
            raise OidcError("this sign-in expired or was already used: start again")
        if not code:
            raise OidcError("the company sign-in sent no code")
        conf, found = self.identity.oidc(), self.discovery()
        client_secret = self.identity.secrets().get("oidc_client_secret") or ""
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": pending["redirect_uri"],
                "client_id": conf["client_id"], "code_verifier": pending["verifier"]}
        if client_secret:
            form["client_secret"] = client_secret
        answer = self._get_json(found["token_endpoint"], urlparse_mod.urlencode(form).encode("ascii"),
                                {"Content-Type": "application/x-www-form-urlencoded"})
        if not answer.get("id_token"):
            raise OidcError("the company sign-in sent no ID token")
        return self.verify(answer["id_token"], pending["nonce"], client_secret)

    def verify(self, token, nonce, client_secret=""):
        conf = self.identity.oidc()
        try:
            head_b64, body_b64, sig_b64 = str(token).split(".")
            header = json.loads(b64url_decode(head_b64))
            claims = json.loads(b64url_decode(body_b64))
            signature = b64url_decode(sig_b64)
        except (ValueError, TypeError):
            raise OidcError("the ID token cannot be read")
        signed = f"{head_b64}.{body_b64}".encode("ascii")
        alg = header.get("alg")
        if alg == "RS256":
            if not self._rs256(header, signed, signature):
                raise OidcError("the ID token's signature is not the company sign-in's")
        elif alg == "HS256" and client_secret:
            wanted = hmac.new(client_secret.encode("utf-8"), signed, hashlib.sha256).digest()
            if not hmac.compare_digest(wanted, signature):
                raise OidcError("the ID token's signature is not the company sign-in's")
        else:
            raise OidcError(f"the ID token is signed with {alg}, which VALIQE does not accept")
        now = time.time()
        audience = claims.get("aud")
        audience = audience if isinstance(audience, list) else [audience]
        if str(claims.get("iss") or "").rstrip("/") != conf["issuer"]:
            raise OidcError("the ID token is from another issuer")
        if conf["client_id"] not in audience or (len(audience) > 1 and claims.get("azp") not in (None, conf["client_id"])):
            raise OidcError("the ID token is for another application")
        if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] + SKEW_S < now:
            raise OidcError("the ID token has expired")
        if isinstance(claims.get("iat"), (int, float)) and claims["iat"] - SKEW_S > now:
            raise OidcError("the ID token is from the future: check the clocks")
        if not hmac.compare_digest(str(claims.get("nonce") or ""), str(nonce)):
            raise OidcError("the ID token is not this sign-in's")
        return claims

    def _rs256(self, header, signed, signature):
        for refresh in (False, True):                  # the issuer may have rolled its keys
            for key in self._keys(refresh=refresh):
                if key.get("kty") != "RSA" or (header.get("kid") and key.get("kid") != header.get("kid")):
                    continue
                try:
                    n = int.from_bytes(b64url_decode(key["n"]), "big")
                    e = int.from_bytes(b64url_decode(key["e"]), "big")
                except (KeyError, ValueError):
                    continue
                if rs256_valid(n, e, signed, signature):
                    return True
        return False

    def person(self, claims):
        """{"email", "display", "groups" (or None), "verified", "subject"} of the token; OidcError without a usable
        email. verified: the email claim itself, marked email_verified true (a preferred_username is never
        verified); subject: issuer and sub, the company account a VALIQE user stays linked to."""
        email, verified = claims.get("email"), claims.get("email_verified") is True
        if not email and "@" in str(claims.get("preferred_username") or ""):
            email, verified = claims["preferred_username"], False
        if not email or "@" not in str(email):
            raise OidcError("the company sign-in gave no email address: ask for the email scope")
        if claims.get("email_verified") is False:
            raise OidcError("the company sign-in has not verified this email address")
        claim =self.identity.oidc().get("group_claim") or "groups"
        groups = claims.get(claim)
        groups = [str(g) for g in groups] if isinstance(groups, list) else None
        sub = str(claims.get("sub") or "").strip()
        return {"email": str(email).strip().lower(), "display": str(claims.get("name") or "")[:80],
                "groups": groups, "verified": verified,
                "subject": f"{str(claims.get('iss') or '').rstrip('/')}|{sub}" if sub else ""}
