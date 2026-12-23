"""
Outbound addresses: which URLs the portal itself may call on a person's behalf.

A notification channel (Teams, Slack, Zoom webhook) must be an https address outside the machine's
link-local range (http too when the deployment sets QEIP_ALLOW_HTTP_WEBHOOKS=1); an application's start URL the readiness check fetches may be any http(s) address
except the link-local range (cloud metadata services live there: 169.254.169.254 and the like).
Loopback and private addresses stay allowed for applications: test environments often run there.

Usage:
    check_url(url, https_only=True)     # ValueError with a plain message when refused
    no_redirect_opener().open(req)      # a redirect is an HTTPError, never followed to an unchecked address
"""

import ipaddress
import socket
from urllib import request as urlrequest
from urllib.parse import urlparse

METADATA_HOSTS = {"metadata.google.internal", "metadata", "instance-data"}


def _addresses(host):
    try:
        return {info[4][0] for info in socket.getaddrinfo(host, None)}
    except (OSError, UnicodeError):
        return set()


def check_url(url, https_only=False):
    """Refuse (ValueError) a URL the portal must not call: not http(s) (or not https when https_only), no
    host, a metadata service name, or a host that is or resolves to a link-local / unspecified address."""
    import os
    parsed = urlparse(str(url or "").strip())
    if https_only and os.environ.get("QEIP_ALLOW_HTTP_WEBHOOKS") == "1":     # an in-house relay without TLS
        https_only = False
    schemes = ("https",) if https_only else ("http", "https")
    if parsed.scheme not in schemes:
        raise ValueError(f"the address must start with {' or '.join(s + '://' for s in schemes)}")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("the address has no host name")
    if host in METADATA_HOSTS:
        raise ValueError(f"{host} is not an address the portal calls")
    for address in {host} | _addresses(host):
        try:
            ip = ipaddress.ip_address(address.split("%")[0])
        except ValueError:
            continue
        if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            raise ValueError(f"{host} is not an address the portal calls (link-local or reserved)")
    return url


class _NoRedirect(urlrequest.HTTPRedirectHandler):
    """A redirect is never followed: the checked address is the only one called (a 3xx comes back as an error)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def no_redirect_opener():
    """A urllib opener that answers a redirect with HTTPError instead of following it to an unchecked address."""
    return urlrequest.build_opener(_NoRedirect())
