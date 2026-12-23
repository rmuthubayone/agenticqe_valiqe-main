"""
What the route modules share (ARC-09): request helpers that were api.py's module functions, and RouteKit -
the router, the platform and the handlers one section takes from another.

Usage (api.register_routes):
    k = RouteKit(router, platform)
    jobs.register_jobs(k)           # each section: add = k.add; k.share(job=job); job = k.later("job")
"""

import re
from types import SimpleNamespace

from qeip import job_kinds
from qeip.web import ApiError


LOG_CHUNK = 256 * 1024


JOB_KINDS = tuple(job_kinds.KINDS)       # the job kinds the table lists; a filter also takes any other kind's code name


def _errors(exc):
    detail = exc.args[0] if exc.args else str(exc)
    if isinstance(detail, dict):
        return ApiError(400, "validation failed", detail)
    return ApiError(400, str(detail))


def _platform_admin(req):
    """Sign-in off, or a platform administrator: the Administration screens list everything."""
    user = getattr(req, "user", None)
    return not isinstance(user, dict) or bool(user.get("platform_admin"))


def _job_or_404(platform, job_id):
    job = platform.store.get_job(job_id)
    if not job:
        raise ApiError(404, f"no job {job_id}")
    return job


def _kind_arg(req):
    """The ?kind= of a jobs list: a kind's code name (listed in the job-kind table or not: the Activity filter offers
    the kinds the server returned), or None."""
    kind = req.arg("kind")
    if kind and not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", kind):
        raise ApiError(400, "kind must be a job kind's code name")
    return kind or None


def _int_arg(req, name, default, lo=0, hi=10 ** 9):
    try:
        return max(lo, min(hi, int(req.arg(name, default))))
    except (TypeError, ValueError):
        raise ApiError(400, f"{name} must be a number")


class _LiveHeaders:
    """A request's headers with the project the live stream names (?project=) as the project header, and marked
    as background (live.py)."""

    def __init__(self, headers, project):
        from qeip.auth import BACKGROUND_HEADER, PROJECT_HEADER
        self._headers = headers
        self._own = {BACKGROUND_HEADER.lower(): "1", PROJECT_HEADER.lower(): project}

    def get(self, name, default=None):
        if name.lower() in self._own:
            return self._own[name.lower()] or default
        return self._headers.get(name, default)


class _Body:
    """A request with another JSON body (a route that adds to what was sent)."""

    def __init__(self, req, body):
        self._req, self._body = req, body

    def json(self):
        return self._body

    def arg(self, name, default=None):
        return self._req.arg(name, default)


class RouteKit:
    """The router, the platform, router.add, and the handlers the sections share (h). A section shares its
    handlers another section uses (share), and takes another's as a function that looks it up at each call
    (later): a section may use one defined in a section registered after it, as the one closure did."""

    def __init__(self, router, p):
        self.router, self.p, self.add = router, p, router.add
        self.h = SimpleNamespace()

    def share(self, **handlers):
        for name, handler in handlers.items():
            setattr(self.h, name, handler)

    def later(self, name):
        def call(*args, **kwargs):
            return getattr(self.h, name)(*args, **kwargs)
        call.__name__ = call.__qualname__ = name
        return call
