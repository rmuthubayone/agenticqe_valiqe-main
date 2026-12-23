"""
The guard of the pages selfheal serves on this computer (review.py, ask.py), SEC-94.

They listen on 127.0.0.1 only, but any web page the person has open can still send them requests, and a
site whose name is pointed at 127.0.0.1 (DNS rebinding) could read them. So:

    Host       must be 127.0.0.1:<port> or localhost:<port>, on every request (the page, its files, the API)
    Origin     when the browser sends one, it must be this server's own
    token      every API call carries the session's random token in the X-Selfheal-Token header; the token is
               only in the address the server opened / printed (?token=...), and the page's own script sends it
    body       a POST to the API is application/json (a form or text/plain post from another page is refused)
"""

import hmac
import secrets
from urllib.parse import parse_qs, urlsplit

TOKEN_HEADER = "X-Selfheal-Token"


def new_token():
    return secrets.token_urlsafe(24)


def own_hosts(port):
    return {f"127.0.0.1:{port}", f"localhost:{port}"}


def same_token(given, token):
    return bool(given) and bool(token) and hmac.compare_digest(str(given).encode("utf-8"), str(token).encode("utf-8"))


def query_token(path):
    return (parse_qs(urlsplit(path).query).get("token") or [""])[0]


def drain(handler, limit=1 << 20):
    """A refused request's body read and dropped (up to limit), so the refusal reaches the caller - a socket
    closed with unread data is reset on some systems, and the caller sees no answer at all."""

    try:
        size = min(int(handler.headers.get("Content-Length") or 0), limit)
    except ValueError:
        size = 0
    if size > 0:
        handler.rfile.read(size)
    handler.close_connection = True


def refused(handler, token, api, post, foreign_origin_ok=False, token_in_query=False, json_only=True):
    """
    Why this request is refused, or None. handler: the BaseHTTPRequestHandler; api: an /api/ call (needs the
    token); post: a POST (needs a JSON body). foreign_origin_ok / token_in_query: a beacon from the page under
    test (another origin, and no header can be set on it) - its token comes in the address instead.
    """

    port = handler.server.server_address[1]
    host = (handler.headers.get("Host") or "").strip().lower()
    if host not in own_hosts(port):
        return "not this server's address"
    origin = handler.headers.get("Origin")
    if origin is not None and not foreign_origin_ok and \
            origin.strip().lower() not in {f"http://{h}" for h in own_hosts(port)}:
        return "another site's request"
    if api:
        given = handler.headers.get(TOKEN_HEADER) or (query_token(handler.path) if token_in_query else "")
        if not same_token(given, token):
            return "no session token"
    if post and json_only:
        kind = (handler.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if kind != "application/json":
            return "not JSON"
    return None
