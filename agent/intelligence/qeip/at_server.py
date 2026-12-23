"""
At the server (ARC-05): is the person asking sitting at the VALIQE server's own machine? Some features open a
window on the server's screen - the recorder, the scan browser, signing in by hand for a crawl, the SAP spy and
SAP recorder, a visible (headed) browser for a crawl, build or run. From another computer nobody sees that
window, so these are refused with a plain message unless the person is at the server, and the screens say so
beforehand (GET /api/where).

One decision, used everywhere:
    at_server(req, settings)    the request's own address is the server's (a loopback address). Behind a
                                reverse proxy the address is the proxy's: name it in Platform settings ›
                                Portal › Trusted proxies, and the address it forwards (X-Forwarded-For) is
                                used instead. A request that carries forwarding headers from a proxy that
                                is not trusted is never taken as at the server (they may be anyone's).

The features, what each needs and what the person gets instead, are data (FEATURES). The routes that need
the server's screen are data too (SCREEN_ROUTES, and any POST or PUT whose body asks for a visible browser:
headed set to a true value, or browser "headed" - judged as the routes judge them - in the body or in an
object or list inside it: its options, params, changes, a saved schedule's params), checked by
install(router, platform) around their handlers, after the portal's guard: a refusal is 409 with
{"detail": {"at_server": false, "feature"}}.

A request turned into a job may take a visible browser from somewhere other than its body: an earlier run's
options (Build again), a default in the agent settings. So the job's own command is checked too
(check_job, called by the job runner before a job is queued, and by Platform.submit for all of a request's
jobs before the first is queued): a command that shows a window (WINDOW_SIGNS) is refused, with the same
409, while the request that queues it comes from another computer. Jobs the server starts by itself (a
schedule firing) are not a request and are not refused.

Still open (not built here):
- ARC-05's option b: a browser that runs on the server shown inside the portal page (picture and clicks
  streamed), and a small helper on the tester's computer that records or signs in there and uploads the
  recording or session.
- The Scenario Builder's free-text Advanced option that turns headless off (a variable typed by hand) is
  not read: a run with it opens its browser on the server's screen.
- A schedule saved at the server (or before this check) that shows the browser, or that takes a visible
  browser from the agent settings' default, opens it on the server's screen when it fires.
- A reverse proxy on the server's own machine must send X-Forwarded-For (or Forwarded) and be named in
  Trusted proxies: a request from a trusted proxy that names nobody is never taken as at the server (an unnamed
  local proxy still makes every request look local).

Usage:
    install(router, platform)                       # before any route is added (api.register_routes)
    register_where(router, platform)                # GET /api/where
    where(req, settings) -> {"at_server", "client", "features": {name: {title, needs, instead}}}
"""

import contextvars
import ipaddress

from qeip.web import ApiError

SETTING = "portal.trusted_proxies"

FEATURES = {
    "record": {
        "title": "The recorder",
        "needs": "opens a browser window on the VALIQE server's screen to record what you do",
        "instead": "Record at the VALIQE server's machine; the recordings made there are listed here for everyone, "
                   "and their test cases can be opened and built from here."},
    "scan_browser": {
        "title": "The scan browser",
        "needs": "opens Chrome on the VALIQE server's screen",
        "instead": "Scan a page by its address instead (it is opened without a window on the server), or open the "
                   "scan browser at the VALIQE server's machine."},
    "manual_sign_in": {
        "title": "Signing in by hand",
        "needs": "opens a browser window on the VALIQE server's screen for you to sign in",
        "instead": "Sign in at the VALIQE server's machine once: the session saved there is used by every crawl of "
                   "this identity, from any computer."},
    "sap_spy": {
        "title": "The SAP spy and SAP recorder",
        "needs": "watch and mark SAP GUI on the VALIQE server's screen",
        "instead": "Use them at the VALIQE server's machine; saved SAP recordings can be opened, checked and built "
                   "from here."},
    "headed": {
        "title": "Show the browser",
        "needs": "opens the browser window on the VALIQE server's screen",
        "instead": "Run without a window (headless) from here: the report, its log and its screenshots show what "
                   "happened."},
}

# The routes that open a window on the server's screen, and when (None: always, whatever the body). A route of
# a visible browser is any POST or PUT whose body asks for one (asks_for_screen).
SCREEN_ROUTES = {
    ("POST", "/api/record"): ("record", None),
    ("POST", "/api/scan-browser/open"): ("scan_browser", None),
    ("POST", "/api/sap-spy/spy"): ("sap_spy", lambda p, body: bool(body.get("on"))),            # off: always
    ("POST", "/api/sap-spy/highlight"): ("sap_spy", lambda p, body: body.get("id") is not None),  # a frame drawn
    ("POST", "/api/sign-in"): ("manual_sign_in", lambda p, body: _manual_identity(p, body)),
}

CHECKED_METHODS = ("POST", "PUT", "PATCH")

# A job's command that shows a browser window: an argument, an argument's value (case does not matter), or a
# variable of the job's environment with that value. The same words the commands are built with.
WINDOW_SIGNS = {
    "argv": ("--headed",),
    "argv_values": ("HEADLESS:False",),
    "env": {"QE_BROWSER": "headed"},
}

# The request being answered comes from another computer (set around each checked handler).
_AWAY = contextvars.ContextVar("valiqe_request_away_from_server", default=False)


def _addresses(value):
    for part in str(value or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            continue
        if isinstance(net, ipaddress.IPv6Network) and net.prefixlen >= 96 and net.network_address.ipv4_mapped:
            net = ipaddress.ip_network(f"{net.network_address.ipv4_mapped}/{net.prefixlen - 96}")  # ::ffff:10.0.0.5
        if net.prefixlen == 0:
            from qeip import proxy_mode
            if proxy_mode.behind_proxy():       # trusts everybody (ARC-74): in the proxy mode it trusts nobody
                continue
        yield net


def _ip(text):
    text = (text or "").strip().strip('"')
    if text.startswith("[") and "]" in text:            # [::1]:port
        text = text[1:text.index("]")]
    elif text.count(":") == 1:                           # 10.0.0.1:port
        text = text.split(":")[0]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    return ip.ipv4_mapped or ip if isinstance(ip, ipaddress.IPv6Address) else ip


def _forwarded_for(headers):
    """The addresses a proxy says the request passed through, first (the browser's) to last."""
    from qeip import proxy_mode
    found = [a for a in proxy_mode.header_text(headers, "X-Forwarded-For").split(",") if a.strip()]
    if not found:
        for part in proxy_mode.header_text(headers, "Forwarded").split(","):
            for pair in part.split(";"):
                key, _, value = pair.strip().partition("=")
                if key.lower() == "for" and value:
                    found.append(value)
    return found


def trusted_proxies(settings):
    """The trusted proxies: the setting portal.trusted_proxies, else QEIP_TRUSTED_PROXIES (qeip/proxy_mode.py)."""
    from qeip import proxy_mode
    return proxy_mode.trusted_text(settings)


def client_address(req, trusted=""):
    """The address of the person asking: the request's own, or - from a trusted proxy - the last address it
    forwards that is not a trusted proxy itself. None: it cannot be told - forwarded by a proxy not trusted, or
    sent by a trusted proxy without saying whose it is (a proxy on the server's own machine that adds no forwarding
    header would make every remote request look local)."""
    peer = _ip(getattr(req, "client", "") or "")
    headers = getattr(req, "headers", None) or {}
    forwarded = _forwarded_for(headers)
    proxies = list(_addresses(trusted))
    is_proxy = lambda ip: ip is not None and any(ip in net for net in proxies)        # noqa: E731
    if not forwarded:
        return None if is_proxy(peer) else peer
    if not is_proxy(peer):
        return None                     # forwarding headers from a proxy nobody named: whose request is unknown
    for value in reversed(forwarded):
        ip = _ip(value)
        if ip is None:
            return None
        if not is_proxy(ip):
            return ip
    return _ip(forwarded[0])


def at_server(req, settings=None):
    """True when the person asking sits at the VALIQE server's own machine (a loopback address). A request with
    no address at all is a call made inside the portal, never over the network (web.Request always has one)."""
    if not isinstance(getattr(req, "client", None), str):
        return True                     # web.Request's address is always text ("" when unknown: not here)
    trusted = trusted_proxies(settings)
    ip = client_address(req, trusted)
    return bool(ip is not None and ip.is_loopback)


def message(feature):
    f = FEATURES[feature]
    return f"{f['title']} {f['needs']}, which cannot be seen from your computer: it works only at the VALIQE " \
           f"server's machine. {f['instead']}"


def refusal(feature):
    return ApiError(409, message(feature), {"at_server": False, "feature": feature})


def refuse_unless_at_server(req, settings, feature):
    if not at_server(req, settings):
        raise refusal(feature)


def asks_for_screen(body, depth=3):
    """A request body asking for a visible browser, judged as the routes judge it: headed set to any true value
    (the routes take bool(headed)), or browser equal to "headed" - in the body itself, or in an object or a list
    inside it (its options, params, changes; a saved schedule's params), a few levels down."""
    if isinstance(body, dict):
        if body.get("headed") or body.get("browser") == "headed":
            return True
        parts = body.values()
    elif isinstance(body, list):
        parts = body
    else:
        return False
    return depth > 0 and any(asks_for_screen(part, depth - 1) for part in parts if isinstance(part, (dict, list)))


def shows_window(argv, env=None):
    """A job's command (and its environment) that opens a browser window (WINDOW_SIGNS)."""
    args = [str(a) for a in argv or ()]
    if any(a in WINDOW_SIGNS["argv"] for a in args):
        return True
    values = {v.lower() for v in WINDOW_SIGNS["argv_values"]}
    if any(a.lower() in values for a in args):
        return True
    env = env or {}
    return any(str(env.get(k) or "").lower() == v.lower() for k, v in WINDOW_SIGNS["env"].items())


def away():
    """The request being answered now comes from another computer (False outside a request: the server itself)."""
    return _AWAY.get()


def check_job(kind, argv, env=None):
    """Refuse a job that would open a browser window on the server's screen while the request queuing it comes
    from another computer (the job runner calls it before each job is queued)."""
    if away() and shows_window(argv, env):
        raise refusal("headed")


def check_request(values):
    """Refuse values a job is made from (a request's, or an earlier run's taken again) that ask for a visible
    browser, while the request comes from another computer."""
    if away() and asks_for_screen(values):
        raise refusal("headed")


def _manual_identity(p, body):
    """A sign-in of an identity that signs in by hand (its browser window is shown)."""
    try:
        idents = p.apps.identities(body.get("app"))["identities"]
    except Exception:            # an unknown application: the route itself says so
        return False
    return any(i.get("name") == body.get("identity") and i.get("manual_sign_in") for i in idents)


def where(req, settings):
    ip = client_address(req, trusted_proxies(settings))
    return {"at_server": at_server(req, settings), "client": str(ip) if ip is not None else None,
            "features": {name: {**f, "message": message(name)} for name, f in FEATURES.items()}}


def install(router, p):
    """The screen-needing routes refused unless the person is at the server: SCREEN_ROUTES, and every POST or PUT
    asking for a visible browser. Call it before any route is added: each one added after is checked (router.add
    is wrapped, so the routes other modules add themselves - the Scenario Builder's, sign-in's - are too)."""
    add = router.add

    def checked_add(method, pattern, handler):
        if method in CHECKED_METHODS and pattern.startswith("/api/"):
            handler = _checked(handler, p, SCREEN_ROUTES.get((method, pattern)))
        return add(method, pattern, handler)

    router.add = checked_add


def register_where(router, p):
    """GET /api/where: is the person at the server, and what each feature needs (the screens ask it)."""
    router.add("GET", "/api/where", lambda req: where(req, p.settings))


def _checked(handler, p, screen):
    def call(req, *args, **params):
        is_away = not at_server(req, p.settings)
        if is_away:
            if screen is not None and screen[1] is None:
                raise refusal(screen[0])            # always: whatever the body is
            try:
                body = req.json() if getattr(req, "_body", b"") else {}
            except ApiError:
                body = None                 # not JSON: the route itself says so
            if screen is not None and isinstance(body, dict) and screen[1](p, body):
                raise refusal(screen[0])
            if asks_for_screen(body):
                raise refusal("headed")
        token = _AWAY.set(is_away)          # the jobs it queues are checked too (check_job)
        try:
            return handler(req, *args, **params)
        finally:
            _AWAY.reset(token)
    call.__name__ = getattr(handler, "__name__", "handler")
    call.__wrapped__ = handler
    return call
