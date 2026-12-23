"""
Web: a small standard-library HTTP server with a JSON router and static files.

Routes are registered with a method and a path pattern; {name} segments are
passed to the handler as keyword arguments. A handler gets a Request and
returns a dict / list (sent as JSON) or a Response. Raising ApiError returns
that status with {"error": message}.

The server binds to 127.0.0.1 by default: the platform starts processes on
this machine, so it must not be reachable from the network.

Usage:
    router = Router()
    router.add("GET", "/api/jobs/{job_id}", get_job)
    serve(router, static_dir, host="127.0.0.1", port=8765)
"""

import hashlib
import json
import logging
import mimetypes
import re
import secrets
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from qeip import requests_first
from qeip.store import StateConflict


MAX_BODY = 5 * 1024 * 1024
# SEC-75: a connection that sends nothing (headers, body, a TLS handshake) or reads nothing for this long is closed;
# at most this many connections are served at once (the rest are refused at once, 503), so slow clients cannot
# hold every thread. A page's live stream holds one connection per browser.
REQUEST_TIMEOUT_S = 60
MAX_CONNECTIONS = 64
class ClientGone(Exception):
    """The caller closed its connection before the answer was written (a closed tab, a page moved on, a test's
    browser shut down): nothing to answer and no server fault - the connection is closed, no error is logged and
    no second answer is tried on the dead socket (NEW-185)."""


LOG = logging.getLogger("valiqe.request")      # qeip/server_log.py writes it to data/logs/server.log (GAP-105)
CONTENT_LENGTH = re.compile(r"^[0-9]{1,15}$")
UPLOAD_PATHS = {"/api/backups/upload": 260 * 1024 * 1024,
                "/api/local/results": 40 * 1024 * 1024}      # a backup file, base64-encoded: its own, larger limit
# Sent on every response unless the handler set its own value.
SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "SAMEORIGIN",
                    "Referrer-Policy": "same-origin"}
# The screens' page (ARC-24): script only from the portal's own files and the page's own inline script (by its
# hash), so a value a screen puts into the page unescaped cannot run script; styles inline (the screens set
# style attributes); fonts only from the portal itself (DEP-07: no request leaves the portal for them).
CONTENT_POLICY = ("default-src 'self'; script-src 'self' {hashes}; style-src 'self' 'unsafe-inline'; "
                  "font-src 'self' data:; "
                  "img-src 'self' data: blob:; connect-src 'self'; frame-src 'self' blob:; object-src 'none'; "
                  "base-uri 'self'; form-action 'self'; frame-ancestors 'self'")
INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)


def content_policy(html):
    """The Content-Security-Policy of an HTML page of the portal, allowing its own inline scripts by hash."""
    import base64
    text = html.decode("utf-8", "replace") if isinstance(html, bytes) else str(html)
    text = text.replace("\r\n", "\n").replace("\r", "\n")       # as the browser's HTML parser reads it
    hashes = " ".join(f"'sha256-{base64.b64encode(hashlib.sha256(s.encode('utf-8')).digest()).decode()}'"
                      for s in INLINE_SCRIPT.findall(text))
    return CONTENT_POLICY.format(hashes=hashes).replace("  ", " ")
# Host names the API answers to (a page on another site whose name resolves to this machine is refused);
# more names, comma separated, in QEIP_ALLOWED_HOSTS (a deployment behind a gateway).
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
REQUESTED_WITH = "X-Requested-With"
JSON_TYPES = ("application/json", "application/scim+json")    # SCIM 2.0 clients send the second (GAP-25)


def is_json(ctype):
    return any(t in (ctype or "") for t in JSON_TYPES)


def allowed_hosts():
    import os
    extra = {h.strip().lower() for h in (os.environ.get("QEIP_ALLOWED_HOSTS") or "").split(",") if h.strip()}
    return LOCAL_HOSTS | extra


def host_name(value):
    """'host:port' / '[::1]:port' -> the host name, lower case."""
    value = (value or "").strip().lower()
    if value.startswith("["):
        return value[:value.find("]") + 1] if "]" in value else value
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def bearer_token(headers):
    """The token of an "Authorization: Bearer <token>" header, or ""."""
    given = str((headers or {}).get("Authorization") or "")
    return given[7:].strip() if given[:7].lower() == "bearer " else ""


def _netloc(value):
    """The site a header names, lower case; "" when it is malformed (urlparse raises ValueError), so it never matches."""
    try:
        return urlparse(value).netloc.lower()
    except ValueError:
        return ""


def check_request_origin(method, headers, bearer_ok=None, token_call=False, client=None, trusted=""):
    """Refuse what a page of another site could send through the person's browser: an API request whose Host
    is not this server's name (DNS rebinding), a write from another origin, and a write that is neither JSON
    nor marked by the portal's own pages (a plain form or link cannot set either). bearer_ok: () -> True when
    the request is to a route that takes a bearer token (Router.allow_bearer) and carries a valid one; only
    then does that token stand in for the mark. token_call: a pipeline's call without a session cookie
    (Router.token_call): no browser sends it for another site's page, so only the Host is checked and the route
    answers for its token itself (401 missing or wrong, 403 without the right: GAP-40). client, trusted: the
    request's own address and the trusted proxies (ARC-74): a host a trusted proxy forwards stands in for Host.
    ApiError 403."""
    from qeip import proxy_mode
    host = proxy_mode.request_host(type("Asked", (), {"client": client or "", "headers": headers})(), trusted)
    if host and host_name(host) not in allowed_hosts():
        raise ApiError(403, f"this server does not answer to {host_name(host)}: add it to QEIP_ALLOWED_HOSTS")
    if method not in WRITE_METHODS:
        return
    # a browser names its page's site in Origin, also on a call that carries a bearer token and no cookie (SEC-64);
    # a pipeline sends none, so a token call is refused only when it names another site
    origin = headers.get("Origin")
    if origin and origin != "null":
        if not host or _netloc(origin) != host.strip().lower():
            raise ApiError(403, "a request from another site is refused")
    elif origin == "null":
        raise ApiError(403, "a request from another site is refused")
    # NEW-33: a browser also says so in Sec-Fetch-Site, and in Referer when it sends no Origin; a pipeline sends none
    # of the three, so its token calls keep working
    if str(headers.get("Sec-Fetch-Site") or "").strip().lower() == "cross-site":
        raise ApiError(403, "a request from another site is refused")
    referer = headers.get("Referer")
    if not origin and referer and (not host or _netloc(referer) != host.strip().lower()):
        raise ApiError(403, "a request from another site is refused")
    if token_call:
        return
    ctype = headers.get("Content-Type") or ""
    if is_json(ctype) or headers.get(REQUESTED_WITH):
        return
    # a valid bearer token on a route that takes one (a directory's, scim.py) is as safe: another site's page
    # cannot set it; any other Authorization header is not
    if not (bearer_ok and bearer_ok()):
        raise ApiError(403, f"send JSON or the {REQUESTED_WITH} header")


# ============================================================
# Request / response
# ============================================================

class ApiError(Exception):
    def __init__(self, status, message, detail=None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.detail = detail


class Request:
    def __init__(self, method, path, query, body, cookie=None, user=None, headers=None):
        self.method = method
        self.path = path
        self.query = query
        self._body = body
        self.cookie = cookie      # the Cookie header (sign-in, auth.py)
        self.user = user          # the signed-in person in the request's project (auth.Auth.context)
        self.headers = headers or {}
        self.client = ""          # the caller's address (web.py sets it; sign-in counts wrong passwords by it)

    def arg(self, name, default=None):
        values = self.query.get(name)
        return values[0] if values else default

    def json(self):
        if not self._body:
            return {}
        try:
            return json.loads(self._body.decode("utf-8"))
        except ValueError as exc:
            raise ApiError(400, f"invalid JSON body: {exc}")


class Response:
    def __init__(self, body, status=200, content_type="application/json", headers=None):
        self.body = body if isinstance(body, bytes) else str(body).encode("utf-8")
        self.status = status
        self.content_type = content_type
        self.headers = headers or {}


class Stream:
    """A response sent as it is made: chunks (bytes or str) from an iterator, each flushed at once, the connection
    closed at its end (server-sent events, live.py). The request's person and project stay set while it runs; it
    ends when the iterator does or the browser goes away."""

    def __init__(self, chunks, content_type="text/event-stream; charset=utf-8", headers=None):
        self.chunks = chunks
        self.status = 200
        self.content_type = content_type
        self.headers = headers or {}


def image_response(req, data, content_type):
    """An image the browser asks for again each time it shows it, answered "not modified" (304) while it is
    the same: a state replaced by a page scan keeps its screenshot's path, so a stored copy would be the old one."""
    tag = '"' + hashlib.sha1(data).hexdigest()[:20] + '"'
    headers = {"Cache-Control": "no-cache", "ETag": tag}
    if req.headers.get("If-None-Match") == tag:
        return Response(b"", status=304, content_type=content_type, headers=headers)
    return Response(data, content_type=content_type, headers=headers)


# ============================================================
# Router
# ============================================================

def path_param(name, raw, pattern):
    """A route parameter decoded, refused when it could reach outside what the route names (SEC-80): a slash or a
    backslash inside a one-segment {name}, a .. segment, a null character. The handlers check their own values too."""
    value = unquote(raw)
    parts = re.split(r"[\\/]", value)
    one_segment = "{%s}" % name in pattern
    if "\0" in value or ".." in parts or (one_segment and (len(parts) > 1 or value == ".")) or (
            not one_segment and "\\" in value):
        raise ApiError(404, "no such address (it holds a character this call does not take)")
    return value


class RateLimiter:
    """A request limit per caller per minute (SEC-75 / DEC-03): a fixed one-minute window per caller, thread-safe, and
    memory bounded (windows that ended are dropped; at most MAX_CALLERS are kept). limit() is read on every call, so
    a changed setting applies at once; 0 or less: off."""
    WINDOW_S = 60
    MAX_CALLERS = 5000

    def __init__(self, limit, clock=time.time):
        self.limit, self.clock = limit, clock
        self.counter = None                # request_load.RequestCounter: told of every request, whatever the limit
        self._windows = {}                 # caller -> [window start, requests, refusals]
        self._lock = threading.Lock()

    POLLS = ":polls"                       # what a background refresh adds to the caller's key: its own budget

    def hit(self, caller, factor=1, background=False):
        """None while the caller is within its budget; else (seconds until it may ask again, True on the first refusal
        of this window - the one that is logged). background: a screen's own refresh, which has a budget of its own
        (factor times the limit); the counter is told the same, so nothing is classified twice."""
        try:
            limit = int(self.limit() or 0) * factor
        except (TypeError, ValueError):
            limit = 0
        over = self._hit(caller + (self.POLLS if background else ""), limit)
        if self.counter is not None:       # counted here, with the limiter's key and kind (request_load.py)
            try:
                from qeip.request_load import person_of
                self.counter.note(person_of(caller), background, over is not None)
            except Exception:              # counting never fails a request
                pass
        return over

    def _hit(self, caller, limit):
        if limit <= 0:
            return None
        now = self.clock()
        with self._lock:
            if len(self._windows) >= self.MAX_CALLERS:
                for key in [k for k, w in self._windows.items() if now - w[0] >= self.WINDOW_S]:
                    del self._windows[key]
                while len(self._windows) >= self.MAX_CALLERS:          # still full: the oldest go
                    del self._windows[min(self._windows, key=lambda k: self._windows[k][0])]
            window = self._windows.get(caller)
            if window is None or now - window[0] >= self.WINDOW_S:
                window = self._windows[caller] = [now, 0, 0]
            if window[1] < limit:
                window[1] += 1
                return None
            window[2] += 1
            return max(1, int(window[0] + self.WINDOW_S - now + 0.999)), window[2] == 1


class Router:
    def __init__(self):
        self.routes = []
        # guard(method, route pattern, path params, cookie header, headers) -> the signed-in person
        # ({name, project, perms, ...}) | None, raising ApiError (401 / 403) to refuse
        self.guard = None
        from qeip import proxy_mode
        self.trusted = proxy_mode.trusted_text     # () -> the trusted proxies (ARC-74); the routes add the setting
        self.rate_limit = lambda: 0    # () -> requests per caller per minute (0: off); the routes add the setting
        self.limiter = RateLimiter(lambda: self.rate_limit())
        self.rate_refused = None       # (caller, limit): called once per caller per minute when requests are refused
        self.bearer = []          # (path prefix, check(token) -> bool): routes that take a bearer token
        self.token_only = []      # path prefixes of routes that take nothing but a bearer token (allow_bearer only)

    def allow_bearer(self, prefix, check, only=False):
        """Requests under prefix that carry a bearer token check() accepts need no X-Requested-With mark. only:
        the routes under prefix take nothing but a bearer token (they refuse a call without one themselves)."""
        self.bearer.append((prefix, check))
        if only:
            self.token_only.append(prefix)

    def bearer_ok(self, path, headers):
        token = bearer_token(headers)
        return bool(token) and any(path.startswith(prefix) and check(token) for prefix, check in self.bearer)

    def token_call(self, path, headers):
        """A pipeline's call (GAP-40): no session cookie, and a bearer token, or a route that takes only one. A
        browser adds neither an Authorization header nor a call without its cookie for another site's page."""
        from qeip.auth import Auth
        if Auth.token_of(headers.get("Cookie")):
            return False                           # a browser's call: the cross-site check holds
        return bool(bearer_token(headers)) or any(path.startswith(prefix) for prefix in self.token_only)

    def add(self, method, pattern, handler):
        # {name} matches one path segment, {name:path} the rest of the path.
        regex = re.sub(r"\{(\w+):path\}", r"(?P<\1>.+)", pattern)
        regex = "^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", regex) + "$"
        self.routes.append((method, re.compile(regex), handler, pattern))

    def match_route(self, method, path):
        """(handler, params, route pattern); (None, None, None) when no route has the path."""
        allowed = False
        for m, regex, handler, pattern in self.routes:
            found = regex.match(path)
            if found:
                if m == method:
                    return handler, {k: path_param(k, v, pattern) for k, v in found.groupdict().items()}, pattern
                allowed = True
        if allowed:
            raise ApiError(405, f"{method} not allowed on {path}")
        return None, None, None

    def match(self, method, path):
        handler, params, _ = self.match_route(method, path)
        return handler, params


# ============================================================
# Server
# ============================================================

def make_handler(router, static_dir, mounts=None):
    """mounts: {"/prefix/": folder} served read-only besides the page (the Scenario Builder edition's page takes
    the shared screens from /shared/)."""
    static_dir = Path(static_dir).resolve()
    mounts = {prefix: Path(folder).resolve() for prefix, folder in (mounts or {}).items()}

    class Handler(BaseHTTPRequestHandler):
        server_version = "QEIP/1"
        timeout = REQUEST_TIMEOUT_S                 # the connection's socket timeout (SEC-75)

        def log_message(self, fmt, *args):         # quiet: requests are logged by _handle, without the query
            pass

        def send_response(self, code, message=None):
            self._status = code
            super().send_response(code, message)

        def setup(self):
            """With HTTPS the handshake happens here, in the connection's own thread and within its timeout (the
            listening socket does not shake hands on accept: a client that never finishes would hold every
            other connection)."""
            self.broken = False
            shake = getattr(self.request, "do_handshake", None)
            if shake:
                self.request.settimeout(self.timeout)
                try:
                    shake()
                except (OSError, ValueError):
                    self.broken = True
            super().setup()

        def handle(self):
            if not self.broken:
                super().handle()

        def _send(self, resp):
            try:
                self._write_answer(resp)
            except ConnectionError as exc:         # reset, aborted or broken pipe: the caller is gone
                raise ClientGone() from exc

        def _write_answer(self, resp):
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.content_type)
            self.send_header("Content-Length", str(len(resp.body)))
            if "Cache-Control" not in resp.headers:
                self.send_header("Cache-Control", "no-store")
            for k, v in SECURITY_HEADERS.items():
                if k not in resp.headers:
                    self.send_header(k, v)
            for k, v in resp.headers.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(resp.body)

        def _stream(self, resp):
            answer = getattr(self, "_answer", None)
            if answer is not None:
                answer.leave()               # a stream kept open is not being worked on: background work goes on
            self.close_connection = True
            chunks = iter(resp.chunks)
            try:
                self.send_response(resp.status)           # the headers can fail too when the caller has gone (NEW-197)
                self.send_header("Content-Type", resp.content_type)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.send_header("X-Accel-Buffering", "no")         # a proxy in front passes each event on at once
                for k, v in {**SECURITY_HEADERS, **resp.headers}.items():
                    self.send_header(k, v)
                self.end_headers()
                if self.command == "HEAD":
                    return
                for chunk in chunks:
                    self.wfile.write(chunk.encode("utf-8") if isinstance(chunk, str) else chunk)
                    self.wfile.flush()
            except OSError:              # the browser went away (a closed tab, a reload): the stream ends
                pass
            finally:
                close = getattr(chunks, "close", None)
                if close:
                    close()

        def _json(self, data, status=200):
            self._send(Response(json.dumps(data, ensure_ascii=False, default=str), status))

        def _static(self, path):
            root, rel = static_dir, path.lstrip("/") or "index.html"
            for prefix, folder in mounts.items():
                if path.startswith(prefix):
                    root, rel = folder, unquote(path[len(prefix):])
                    target = (root / rel).resolve()
                    if root not in target.parents or not target.is_file():
                        raise ApiError(404, "no such file")
                    break
            target = (root / rel).resolve()
            if root not in target.parents and target != root or not target.is_file():
                target = static_dir / "index.html"      # single-page app fallback
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript",):
                ctype += "; charset=utf-8"
            body = target.read_bytes()
            headers = {"Content-Security-Policy": content_policy(body)} if ctype.startswith("text/html") else {}
            self._send(Response(body, content_type=ctype, headers=headers))

        def _handle(self, method):
            """One request, logged (GAP-105): id, method, the route pattern (never the real path or query, which can
            hold ids or tokens), status, milliseconds, client, signed-in name. No body, header or cookie."""
            started = time.time()
            self.request_id = secrets.token_hex(4)
            self._status, self.log_route, self.log_user = 0, "-", "-"
            try:
                # background work gives way while this request is answered (NEW-198)
                with requests_first.answering() as self._answer:
                    return self._handle_request(method)
            except ClientGone:
                self.close_connection = True
            finally:
                if LOG.isEnabledFor(logging.INFO):
                    client = self.client_address[0] if self.client_address else "-"
                    LOG.info("%s %s %s %s %dms %s user=%s", self.request_id, method, self.log_route, self._status,
                             (time.time() - started) * 1000, client, self.log_user)

        def _caller(self, user):
            """Whose budget a request is: the signed-in person, else the client's address - the connection's own, or
            from a trusted proxy the address it forwards; a forwarding header from anybody else is not believed."""
            if user:
                return "user:" + str(user["name"])
            from qeip.at_server import client_address
            peer = self.client_address[0] if self.client_address else ""
            asked = type("Asked", (), {"client": peer, "headers": self.headers})()
            return "address:" + str(client_address(asked, router.trusted()) or peer)

        def _within_limit(self, pattern, user):
            """The per-caller request limit (DEC-03): 429 with Retry-After over it. The live stream is one long
            connection and is not counted; a page's own background polls have a budget of their own, four times
            the size, so a session that polls while a job runs stays under it."""
            if pattern == "/api/live":
                return
            polling = self.command == "GET" and bool(self.headers.get("X-QEIP-Background"))
            caller = self._caller(user)
            over = router.limiter.hit(caller, 4 if polling else 1, polling)
            if over is None:
                return
            wait, first = over
            if first and router.rate_refused:
                try:
                    router.rate_refused(caller, router.rate_limit() * (4 if polling else 1))
                except Exception:
                    pass
            error = ApiError(429, f"Too many requests: please wait {wait} seconds and try again.")
            error.headers = {"Retry-After": str(wait)}
            raise error

        def _allowed(self, method, pattern, params, cookie, query, data, count=True):
            """The request's person (None while sign-in is off) from the portal's guard - sign-in, permission, the
            project of what the request names (data: its JSON body, None when not read yet) - and the per-caller
            request limit (count: once per request; a caller that cannot sign in is counted by its address)."""
            try:
                user = (router.guard(method, pattern, params, cookie, self.headers, query, data,
                                     client=self.client_address[0] if self.client_address else "")
                        if router.guard else None)
            except ApiError:
                if count:
                    self._within_limit(pattern, None)
                raise
            if count:
                self._within_limit(pattern, user)
            return user

        def _drop_body(self):
            """An error answered before the request's body was read (refused, the wrong type): the body read and
            dropped first. A socket closed with bytes it never read is reset, and on a busy machine the reset can
            reach the caller before the answer does (NEW-168: a refused request's answer, headers and all, was lost).
            A body of unknown length, or above the normal limit (an upload's), is not read: that connection is closed
            after the answer, so no byte of it is ever taken for the next request (NEW-316)."""
            unread, self.unread = self.unread, 0
            if unread is None or unread > MAX_BODY:
                self.close_connection = True
            elif unread:
                try:
                    self.rfile.read(unread)
                except (TimeoutError, OSError):
                    self.close_connection = True

        def _handle_request(self, method):
            parsed = urlparse(self.path)
            path = parsed.path
            declared = (self.headers.get("Content-Length") or "0").strip()
            self.unread = 0 if declared == "0" and not self.headers.get("Transfer-Encoding") else None    # None: not known
            try:
                from qeip import proxy_mode
                if proxy_mode.refuses(type("Asked", (), {"client": self.client_address[0] if self.client_address
                                                         else ""})(), router.trusted()):
                    self.log_route = "(refused)"
                    raise ApiError(403, "this server answers only through its gateway")    # ARC-74
                if not path.startswith("/api/"):
                    self.log_route = "(page)"
                    if method != "GET":
                        raise ApiError(405, "static files are read-only")
                    return self._static(path)
                if self.headers.get("Transfer-Encoding"):
                    raise ApiError(411, "send the body with a Content-Length")
                given = (self.headers.get("Content-Length") or "0").strip()
                if not CONTENT_LENGTH.match(given) or len(self.headers.get_all("Content-Length") or []) > 1:
                    raise ApiError(400, "Content-Length must be one whole number of bytes")
                length = int(given)
                if length > UPLOAD_PATHS.get(path, MAX_BODY):
                    raise ApiError(413, "request body too large")
                self.unread = length
                check_request_origin(method, self.headers, lambda: router.bearer_ok(path, self.headers),
                                     token_call=router.token_call(path, self.headers),
                                     client=self.client_address[0] if self.client_address else "",
                                     trusted=router.trusted())
                if method in WRITE_METHODS and length:
                    ctype = self.headers.get("Content-Type", "")
                    if not is_json(ctype):
                        # also blocks simple cross-site form posts
                        raise ApiError(415, "send JSON (Content-Type: application/json)")
                handler, params, pattern = router.match_route(method, path)
                if handler is None:
                    raise ApiError(404, f"no route {method} {path}")
                cookie = self.headers.get("Cookie")
                query = parse_qs(parsed.query)
                # NEW-316: a body above the normal limit (an upload) is read only for whom may send it: sign-in,
                # permission and the request limit are checked on the request line and headers first
                early = length > MAX_BODY
                if early:
                    self._allowed(method, pattern, params, cookie, query, None)
                try:
                    self.unread = 0
                    body = self.rfile.read(length) if length else b""
                except (TimeoutError, OSError):         # a body sent too slowly: the connection is closed
                    self.close_connection = True
                    return
                if len(body) != length:
                    raise ApiError(400, "the body is shorter than its Content-Length")
                data = None
                if body:
                    try:
                        data = json.loads(body.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        data = None
                user = self._allowed(method, pattern, params, cookie, query, data if isinstance(data, dict) else None,
                                     count=not early)
                self.log_route = pattern or "-"
                self.log_user = user["name"] if user else "-"
                from qeip.auth import ACTOR, PROJECT
                marks = [(ACTOR, ACTOR.set(user["name"])), (PROJECT, PROJECT.set(user["project"]))] if user else []
                try:
                    request = Request(method, path, parse_qs(parsed.query), body, cookie, user, self.headers)
                    request.client = self.client_address[0] if self.client_address else ""
                    try:
                        result = handler(request, **params)
                    except StateConflict:
                        # another writer changed the same state (ARC-50): the change is refused, never run twice (a
                        # handler may have done something else before its write: an audit row, a mail)
                        raise ApiError(409, "Somebody else changed this at the same moment, so your change was not "
                                            "saved: reload the page and try again.")
                    if isinstance(result, Stream):       # sent here, while the request's person and project are set
                        return self._stream(result)
                finally:
                    for var, mark in reversed(marks):
                        var.reset(mark)
                if isinstance(result, Response):
                    return self._send(result)
                return self._json(result if result is not None else {"ok": True})
            except ApiError as exc:
                if exc.status == 403 and not getattr(exc, "audited", False) and getattr(router, "refused", None) \
                        and locals().get("pattern"):
                    try:
                        router.refused(method, pattern, params or {}, exc.message, locals().get("user"))
                    except Exception:
                        pass
                payload = {"error": exc.message}
                if exc.detail is not None:
                    payload["detail"] = exc.detail
                self._drop_body()
                return self._send(Response(json.dumps(payload, ensure_ascii=False, default=str), exc.status,
                                           headers=getattr(exc, "headers", None) or {}))
            except ClientGone:
                raise
            except Exception:
                # SEC-75: what went wrong (paths, names) goes to the server's log only, under a reference
                reference = self.request_id
                LOG.error("[%s] %s %s failed", reference, self.command, self.log_route if self.log_route != "-" else path,
                          exc_info=True)
                return self._json({"error": f"something went wrong on the server (reference {reference}): the "
                                            f"server's log has the details", "reference": reference}, 500)

        def do_GET(self):
            self._handle("GET")

        def do_HEAD(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def do_PUT(self):
            self._handle("PUT")

        def do_DELETE(self):
            self._handle("DELETE")

        def do_PATCH(self):
            self._handle("PATCH")

    return Handler


class PortalServer(ThreadingHTTPServer):
    """A thread per connection, at most max_connections at once (SEC-75): one more is answered 503 and closed at
    once instead of waiting for a thread."""
    daemon_threads = True
    # NEW-238: the waiting line of connections the system keeps while the server accepts them (the default, 5, is
    # far less than the files a screen asks for at once: on a busy machine the rest were refused, and a screen
    # never finished loading). Over max_connections the 503 above answers; below it every one waits its turn.
    request_queue_size = 128

    def __init__(self, address, handler, max_connections=MAX_CONNECTIONS):
        self.max_connections = max_connections
        self._slots = threading.BoundedSemaphore(max_connections)
        self.tls = False
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            if not self.tls:                    # over HTTPS nothing is said before the handshake
                try:
                    request.settimeout(1)
                    request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nRetry-After: 1\r\nContent-Length: 0\r\n"
                                    b"Connection: close\r\n\r\n")
                except OSError:
                    pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def make_server(router, static_dir, host="127.0.0.1", port=8765, mounts=None, max_connections=MAX_CONNECTIONS):
    return PortalServer((host, port), make_handler(router, static_dir, mounts), max_connections)

def use_tls(server, cert, key):
    """Serve HTTPS: wrap the server's socket with the certificate and key (PEM files); TLS 1.2 or newer."""
    import ssl
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=str(cert), keyfile=str(key))
    # the handshake in each connection's thread, within its timeout (Handler.setup), never on accept (SEC-75)
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    server.tls = True
    return server

