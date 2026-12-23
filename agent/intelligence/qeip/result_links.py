"""
Results links (NEW-188): the pages of one run's results open each other.

A run's result pages (an execution report and its test pages, Robot's log.html and report.html, a Playwright
report, their screenshots) are served sandboxed (SEC-03: "sandbox allow-scripts allow-popups", never
allow-same-origin), so a page has no origin of its own and the session cookie (SameSite=Strict) is not sent with
a link it follows. When a signed-in person opens a result page from the portal, the results route answers with a
redirect to a results link of that run's folder:

    /api/results-link/<token>/<path inside the run's folder>

Pages inside the folder then reach each other by their relative paths. A link:
- opens files of that one folder only (no way up, no link or junction out of it), only with GET;
- lasts results.link_hours (default 8 hours) and is bound to the person's session, project and their right to read
  that kind of results at the moment it was made: each use checks the session is still live (signing out, signing
  out everywhere, a new password or an archived account end it) and the person still holds the right in that project;
- is not a session: it opens no API and no other folder; its token is random, kept in this portal's memory only (a
  restart ends every link: the portal opens the page again with a new one), and is never written to the log or
  the audit (a refusal names the link's short id);
- serves every page with the same sandbox header as the route it came from.

One mechanism for every results route (scenario runs, a test's run results, framework runs, triage files, a page
opened by path: /api/raw):
ResultLinks.respond serves a file or redirects its page to a link; result_response builds the file's answer.
"""

import hashlib
import mimetypes
import os
import secrets
import threading
import time
from pathlib import Path

from qeip.log_files import require_logs_in
from qeip.permissions import holds, rule_for
from qeip.pipeline_files import DOWNLOAD_SUFFIXES
from qeip.playwright_results import with_report_storage
from qeip.web import ApiError, Response

LINK_ROUTE = "/api/results-link/{token}/{path:path}"
LINK_PREFIX = "/api/results-link/"
DEFAULT_HOURS = 8.0
MAX_LINKS = 5000                # the oldest links go first beyond this many
# A page that can hold script (HTML, SVG, XML): opened sandboxed, apart from the portal's session (SEC-03)
SANDBOXED = ("text/html", "image/svg+xml", "application/xml", "text/xml", "application/xhtml+xml")
SANDBOX = "sandbox allow-scripts allow-popups"
GONE = "this results link has ended or is not valid: open the run's results from the portal again"


def through_link(base, target):
    """Whether a link (symbolic link, junction) lies between the folder and the file."""
    here = Path(base)
    for part in Path(target).relative_to(here).parts:
        here = here / part
        if here.is_symlink() or os.path.isjunction(here):
            return True
    return False


def content_type(target, types=None):
    """The file's content type: from types ({suffix: type}, the route's own list; None when not in it), else as the
    system names it."""
    if types is not None:
        return types.get(Path(target).suffix.lower())
    return mimetypes.guess_type(str(target))[0] or "application/octet-stream"


def result_response(target, ctype, headers=None):
    """A result file's answer: a page that can hold script opens sandboxed (and a Playwright report gets its
    storage), a Word or PDF document downloads, text says its charset."""
    target = Path(target)
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", **(headers or {})}
    if target.suffix.lower() in DOWNLOAD_SUFFIXES:
        headers["Content-Disposition"] = f'attachment; filename="{target.name}"'
    data = target.read_bytes()
    if ctype.startswith(SANDBOXED):
        headers["Content-Security-Policy"] = SANDBOX
        data = with_report_storage(data, ctype)         # Playwright's report needs a storage to start
    if ctype.startswith("text/") and "charset" not in ctype:
        ctype += "; charset=utf-8"
    return Response(data, content_type=ctype, headers=headers)


def _key(token):
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


class ResultLinks:
    """The portal's results links (in memory). auth: auth.Auth; settings: results.link_hours."""

    def __init__(self, auth, settings, clock=time.time):
        self.auth = auth
        self.settings = settings
        self.clock = clock
        self._links = {}            # sha256 of the token -> the link (never the token itself)
        self._lock = threading.Lock()

    def hours(self):
        try:
            value = float(self.settings.get("results.link_hours") or DEFAULT_HOURS)
        except (TypeError, ValueError):
            value = DEFAULT_HOURS
        return min(max(value, 0.05), 168.0)

    def make(self, req, folder, pattern, types=None, logs=True, guard=None):
        """A new link's token to the folder for the request's signed-in person, or None when the request has no
        session (sign-in off: the pages reach each other as they are; an access token: a pipeline reads files, it
        follows no links). pattern: the route that serves the folder; its rule is the right a use needs. types and
        logs: as the route serves the folder - its file types, and whether a log-like file needs the logs right.
        guard(user, target): the route's own checks of each file it serves (ApiError when refused), run on every
        use of the link in the link's project (a route whose folder holds files of several owners)."""
        user = getattr(req, "user", None)
        session = self.auth.session_key(getattr(req, "cookie", None)) if self.auth is not None else None
        if not isinstance(user, dict) or user.get("local") or user.get("token") or not session or not user.get("project"):
            return None
        token = secrets.token_urlsafe(32)
        now = self.clock()
        link = {"id": secrets.token_hex(4), "session": session, "user": user["name"], "project": user["project"],
                "folder": Path(folder).resolve(), "need": rule_for("GET", pattern), "types": types, "logs": logs,
                "guard": guard, "expires": now + self.hours() * 3600}
        with self._lock:
            for key in [k for k, v in self._links.items() if v["expires"] <= now]:
                del self._links[key]
            while len(self._links) >= MAX_LINKS:
                del self._links[min(self._links, key=lambda k: self._links[k]["expires"])]
            self._links[_key(token)] = link
        return token

    def respond(self, req, folder, rel, pattern, types=None, logs=True, guard=None):
        """A file of a run's results folder, which the route has checked is the request's: a page that can hold
        script, asked for in a signed-in session, is redirected to its results link; anything else is served.
        guard: as make."""
        folder = Path(folder).resolve()
        target = (folder / rel).resolve()
        if folder not in target.parents:
            raise ApiError(404, "file not found")
        ctype = content_type(target, types)
        if ctype is None or not target.is_file():
            raise ApiError(404, "file not found")
        if ctype.startswith(SANDBOXED):
            token = self.make(req, folder, pattern, types, logs, guard)
            if token:
                rel_url = "/".join(_quote(part) for part in target.relative_to(folder).parts)
                return Response(b"", status=302, content_type="text/plain; charset=utf-8",
                                headers={"Location": f"{LINK_PREFIX}{token}/{rel_url}",
                                         "Referrer-Policy": "no-referrer"})
        return result_response(target, ctype)

    def _refuse(self, link, why, status=404, message=GONE):
        """A refused use: audited under the link's short id (never its token); the request's own refusal audit,
        which would name the token, is skipped."""
        from qeip.auth import ACTOR, PROJECT
        marks = [(ACTOR, ACTOR.set(link["user"])), (PROJECT, PROJECT.set(link["project"]))] if link else []
        try:
            if self.auth is not None and link is not None:
                self.auth.store.audit("results_link_refused", f"link {link['id']}", after={"why": why})
        except Exception:                      # the audit never turns a refusal into a 500
            pass
        finally:
            for var, mark in reversed(marks):
                var.reset(mark)
        error = ApiError(status, message)
        error.audited = True
        return error

    def _guard(self, link, user, target):
        """The route's own checks of the file (link["guard"]), in the link's project, as the route ran them."""
        from qeip.auth import ACTOR, PROJECT
        marks = [(ACTOR, ACTOR.set(link["user"])), (PROJECT, PROJECT.set(link["project"]))]
        try:
            link["guard"](user, target)
        except ApiError as exc:
            refused = exc
        except (PermissionError, ValueError, OSError):
            refused = ApiError(404, "file not found")
        else:
            refused = None
        finally:
            for var, mark in reversed(marks):
                var.reset(mark)
        if refused is not None:
            raise self._refuse(link, "route", refused.status, refused.message)

    def open(self, token, rel):
        """The file rel of the token's folder, served as its route serves it; ApiError 404 for a link that is
        unknown, ended or no longer its person's, and for a path outside the folder."""
        now = self.clock()
        with self._lock:
            link = self._links.get(_key(token))
            if link is not None and link["expires"] <= now:
                del self._links[_key(token)]
                link = None
        if link is None:
            raise self._refuse(None, "unknown")
        session = self.auth.session_by_key(link["session"], background=True)
        user = self.auth.context(link["user"], link["project"]) if session and session["user"] == link["user"] else None
        need = link["need"]
        if user is None or user["project"] != link["project"] or user.get("must_change") or user.get("must_mfa") or (
                need not in ("open", "signed", "member") and not holds(user, need)):
            with self._lock:
                self._links.pop(_key(token), None)
            raise self._refuse(link, "signed out" if not session else "no longer allowed")
        folder = link["folder"]
        try:
            target = (folder / rel).resolve()
            outside = folder not in target.parents or through_link(folder, folder / rel)
        except (OSError, ValueError):
            outside = True
        if outside:
            raise self._refuse(link, "outside the folder", message="file not found")
        try:
            if link["logs"]:
                require_logs_in(user, folder, rel)
        except ApiError as exc:
            raise self._refuse(link, "logs", exc.status, exc.message)
        if link.get("guard") is not None:
            self._guard(link, user, target)
        ctype = content_type(target, link["types"])
        if ctype is None or not target.is_file():
            raise ApiError(404, "file not found")
        return result_response(target, ctype, {"Referrer-Policy": "no-referrer"})


def _quote(part):
    from urllib.parse import quote
    return quote(part, safe="")


def register(k):
    """GET /api/results-link/<token>/<path>: a file of the link's folder (no session needed: the link is checked)."""
    p = k.p

    def link_file(req, token, path):
        return p.result_links.open(token, path)

    k.router.add("GET", LINK_ROUTE, link_file)
