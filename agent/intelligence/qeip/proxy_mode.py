"""
Behind a reverse proxy that holds the HTTPS certificate (ARC-74). Off unless asked for: today's rule stands (a
network address needs --cert/--key and sign-in; a loopback address needs neither).

On, by --behind-proxy or QEIP_BEHIND_PROXY=1, together with the proxies' addresses (--trusted-proxy ADDR, repeatable,
or QEIP_TRUSTED_PROXIES="10.0.0.5,10.1.0.0/24", or the setting portal.trusted_proxies once running):

* the server may listen on a network address over plain HTTP, but only with sign-in on and at least one trusted
  proxy named; the proxy should be the only thing that can reach the port (a network rule, not this code's);
* X-Forwarded-Proto and X-Forwarded-For are believed only from a request whose own address is a trusted proxy; from
  any other address they are ignored (the session cookie is not marked Secure by a header anyone could send, and the
  address in the audit is the connection's own).
Host names the proxy forwards still have to be listed in QEIP_ALLOWED_HOSTS.
"""
import ipaddress
import os
import re

BEHIND_ENV = "QEIP_BEHIND_PROXY"
PROXIES_ENV = "QEIP_TRUSTED_PROXIES"
_TRUE = ("1", "true", "yes", "on")


def behind_proxy(environ=None):
    return str((environ if environ is not None else os.environ).get(BEHIND_ENV) or "").strip().lower() in _TRUE


def env_proxies(environ=None):
    return str((environ if environ is not None else os.environ).get(PROXIES_ENV) or "").strip()


def trusted_text(settings=None, environ=None):
    """The trusted proxies: the setting portal.trusted_proxies when it has a value, else - in this mode only -
    QEIP_TRUSTED_PROXIES (with the mode off the variable trusts nothing, as before ARC-74)."""
    from qeip.at_server import SETTING
    value = (settings.get(SETTING) if settings is not None else "") or ""
    return str(value).strip() or (env_proxies(environ) if behind_proxy(environ) else "")


def check_proxies(text):
    """Start-up check of the proxies named: ValueError (a clear message) for an entry that is no address or network
    and for one that trusts every address (0.0.0.0/0, ::/0), which would make the forwarded headers anybody's."""
    for part in str(text or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            raise ValueError(f"trusted proxy {part!r} is not an address or network (10.0.0.5, 10.1.0.0/24)") from None
        if net.prefixlen == 0:
            raise ValueError(f"trusted proxy {part!r} would trust every address: name the proxy's own address or network")


def header_text(headers, name):
    """Every line of a header, joined by commas: a proxy may add its own line instead of extending the first, and
    the first line alone could be the caller's."""
    get_all = getattr(headers, "get_all", None)
    lines = get_all(name) if callable(get_all) else None
    if lines is None:
        one = headers.get(name)
        lines = [one] if one else []
    return ",".join(str(line) for line in lines if line)


def has_proxies(text):
    from qeip.at_server import _addresses
    return any(True for _ in _addresses(text))


def peer_is_trusted(peer, text):
    from qeip.at_server import _addresses, _ip
    ip = _ip(peer or "")
    return ip is not None and any(ip in net for net in _addresses(text))


def _forwarded_pair(headers, key):
    """What the Forwarded header (RFC 7239) says for key (proto, host), from its first element; "" when it says none."""
    first = header_text(headers, "Forwarded").split(",")[0]
    for pair in first.split(";"):
        name, _, value = pair.strip().partition("=")
        if name.lower() == key:
            return value.strip().strip('"')
    return ""


def _forwarded(headers, x_header, key):
    return (header_text(headers, x_header).split(",")[0].strip() or _forwarded_pair(headers, key)).lower()


def forwarded_https(req, text):
    """True when the request says it came over HTTPS (X-Forwarded-Proto, or Forwarded: proto=) and its own address
    is a trusted proxy."""
    headers = getattr(req, "headers", None) or {}
    return (_forwarded(headers, "X-Forwarded-Proto", "proto") == "https" and
            peer_is_trusted(getattr(req, "client", ""), text))


def request_host(req, text):
    """The site name the person typed: the Host header, or - from a trusted proxy - what it forwards in
    X-Forwarded-Host (or Forwarded: host=). From any other address the forwarded name is ignored."""
    headers = getattr(req, "headers", None) or {}
    if behind_proxy() and peer_is_trusted(getattr(req, "client", ""), text):
        said = _forwarded(headers, "X-Forwarded-Host", "host")
        if said:
            return said
    return str(headers.get("Host") or "")


VALID_HOST = re.compile(r"^(?:[a-z0-9]([a-z0-9.-]*[a-z0-9])?|\[[0-9a-f:.]+\])(?::[0-9]{1,5})?$", re.I)


def public_base(req, text):
    """THE one place an absolute address is built from a request (ARC-74): protocol://host the person used, as a
    trusted proxy forwards them (https from X-Forwarded-Proto, the host from X-Forwarded-Host), else the
    request's own Host over http. "" when there is no host."""
    host = request_host(req, text)
    if not VALID_HOST.fullmatch(host or ""):     # "ok.test:80@evil.test" passes a check of the part before ":";
                                                 # fullmatch: "$" alone would accept a trailing newline
        return ""
    return f"{'https' if behind_proxy() and forwarded_https(req, text) else 'http'}://{host}"


def refuses(req, text):
    """True when the mode is on and the request did not come from a trusted proxy: the plain-HTTP port is then no
    way round the gateway."""
    return behind_proxy() and not peer_is_trusted(getattr(req, "client", ""), text)


def allows_plain_http(proxies):
    """Whether a network address may be served without the server's own certificate."""
    return behind_proxy() and has_proxies(proxies)
