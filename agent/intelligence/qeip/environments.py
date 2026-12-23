"""
Environments beyond an address (GAP-22): what a run on an application's environment gets, the approval a run on
some environments waits for.

    credentials   each environment may have its own (apps.py env_credentials: data/envs/<app>.<env>.secrets.json,
                  out of git, values never shown): its crawls and sign-ins read them (the derived crawl config
                  names that file), and a run, suite run or build on it gets each as QE_SECRET_<NAME>
    test data     each environment's overrides (environments.json "data"): such a job gets each as QE_DATA_<NAME>
                  (run_variables; jobs.JobRunner.environment_hook); an environment with neither adds nothing
    approval      an environment marked "Runs need approval": a run, suite run or build on it is not queued but
                  waits as an approval request until someone with "Approve runs" (exec.approve) in the project
                  approves it (it starts then, as the person who asked) or refuses it. Nobody approves their own
                  request. Approval needs sign-in (SEC-59): with sign-in off there is one local person, who would
                  approve their own requests, so a run on such an environment is refused (audited
                  run_refused_no_sign_in) and nothing waiting is approved until sign-in is on. Every step is audited.

Kept in data/environment_runs.json: {"approvals": [...]} (APPROVALS_KEEP newest), each with its project; a project's
members see their own project's only. A "results" list written by an older version stays in the file, unused.

Usage (api.Platform):
    gates = Environments(paths, store, apps)
    gates.check(kind, req, actor)              # raises ApprovalNeeded for an environment that needs approval
    gates.approvals(); gates.decide(aid, "approve" | "refuse", by, start)
"""

import re
import secrets
import threading
import time
from pathlib import Path

from qeip.config import read_json, write_json
from qeip.projects import current

GATED_KINDS = ("run", "suite", "build", "e2e")      # e2e: a scenario run across frameworks (GAP-27)
APPROVALS_KEEP = 500
PRIVATE = re.compile(r"^_")
SRC = Path(__file__).resolve().parents[2] / "src"         # the pipeline's code (environment_values: the names a run gets)


class ApprovalNeeded(ValueError):
    """The run waits for an approval (its id)."""

    def __init__(self, approval_id, env):
        super().__init__({"approval": f"runs on {env} need approval: the request waits for someone allowed to "
                                      f"approve runs"})
        self.approval = approval_id


NEEDS_SIGN_IN = ("runs on {env} need approval, and approval needs sign-in: with sign-in off nobody else can "
                 "approve them. Turn sign-in on (Administration), or have the environment stop asking for approval")


class ApprovalNeedsSignIn(ValueError):
    """A run on an environment that asks for approval while sign-in is off: refused, not approved (SEC-59)."""

    def __init__(self, env):
        super().__init__(NEEDS_SIGN_IN.format(env=env))


def _who(actor):
    """The person behind "local": the signed-in one of this request (auth.ACTOR)."""
    if actor != "local":
        return actor
    from qeip.auth import ACTOR
    return ACTOR.get() or actor


class Environments:
    FILE = "environment_runs.json"

    def __init__(self, paths, store, apps, auth_on=lambda: False):
        self.file = paths.data / self.FILE
        self.store, self.apps = store, apps
        self.auth_on = auth_on
        self._lock = threading.Lock()
        self.on_refused = None      # (request) called once a waiting request is refused: what it held is dropped (DEC-23)

    # ---------------- what a job on an environment gets ----------------

    def run_variables(self, kind, app, env):
        """QE_DATA_<NAME> per test data override and QE_SECRET_<NAME> per credential of the application's
        environment, for a run, suite run or build on it; {} for anything else."""
        if kind not in GATED_KINDS or not app or not env:
            return {}
        try:
            e = self.apps.environment(app, env)
            values = self.apps.env_secret_values(app, env)
        except (KeyError, ValueError):
            return {}
        out = {}                 # QE_ENV stays as the job sets it (commands.run): a run on "default" reads as before
        from qeip.commands import load_pipeline_module      # the one naming rule: an API build reads the same names
        out.update(load_pipeline_module(SRC / "environment_values.py").data_variables(e.get("data")))
        if e.get("api_url"):             # NEW-75: API tests call this environment's API (api_support reads API_BASE_URL)
            out["API_BASE_URL"] = str(e["api_url"])
        from e2e.secret_columns import shared      # the one secret rule: which variable each secret is set in
        out.update(shared().source_variables(values))
        return out

    # ---------------- approvals ----------------

    def _all(self):
        data = read_json(self.file, {}) or {}
        return {**data, "approvals": list(data.get("approvals") or [])}

    def _save(self, data):
        data["approvals"] = data["approvals"][-APPROVALS_KEEP:]
        write_json(self.file, data)

    def needs_approval(self, kind, req):
        app, env = req.get("app"), req.get("env")
        if kind not in GATED_KINDS or not isinstance(app, str) or not isinstance(env, str) or not app or not env:
            return False
        try:
            return bool(self.apps.environment(app, env).get("approval"))
        except (KeyError, ValueError):
            return False

    def check(self, kind, req, actor="local"):
        """Raises ApprovalNeeded (the request kept, waiting) when the environment needs approval."""
        if not self.needs_approval(kind, req):
            return
        actor = _who(actor)
        if not self.auth_on():
            self.store.audit("run_refused_no_sign_in", f"{req['app']}:{req['env']}",
                             after={"kind": kind, "app": req["app"], "env": req["env"]}, actor=actor)
            raise ApprovalNeedsSignIn(req["env"])
        aid = secrets.token_hex(6)
        row = {"id": aid, "project": current(), "kind": kind, "app": req["app"], "env": req["env"],
               "request": {k: v for k, v in req.items() if not PRIVATE.match(str(k))},
               "asked_by": actor, "asked_at": time.time(), "status": "waiting"}
        with self._lock:
            data = self._all()
            data["approvals"].append(row)
            self._save(data)
        self.store.audit("run_approval_asked", aid, after={"kind": kind, "app": req["app"], "env": req["env"]},
                         actor=actor)
        raise ApprovalNeeded(aid, req["env"])

    def approvals(self, status=None):
        """The request's project's approval requests, newest first."""
        rows = [a for a in self._all()["approvals"] if a.get("project") == current()]
        return [a for a in reversed(rows) if status is None or a["status"] == status]

    def decide(self, aid, decision, by, start):
        """approve: start(kind, request, actor) runs the kept request (the jobs); refuse: nothing runs.
        KeyError: no such waiting request in this project; PermissionError: one's own request."""
        if decision not in ("approve", "refuse"):
            raise ValueError({"decision": "approve or refuse"})
        with self._lock:
            data = self._all()
            row = next((a for a in data["approvals"] if a["id"] == aid and a.get("project") == current()
                        and a["status"] == "waiting"), None)
            if row is None:
                raise KeyError(aid)
            if decision == "approve" and not self.auth_on():
                raise PermissionError("approving runs needs sign-in: with sign-in off nobody else can approve them")
            if self.auth_on() and by == row["asked_by"]:
                raise PermissionError("someone else approves or refuses a request of yours")
            row.update(status="approved" if decision == "approve" else "refused", decided_by=by,
                       decided_at=time.time())
            self._save(data)
        jobs = []
        if decision == "refuse" and self.on_refused:
            try:
                self.on_refused(dict(row["request"]))
            except Exception:                         # a refusal stands whatever the clean-up says
                pass
        if decision == "approve":
            try:
                request = dict(row["request"])
                if row["kind"] == "e2e" and request.get("run_anyway") and request.get("confirmed_by"):  # NEW-265: only a scenario run confirmed to run anyway
                    request["approved_by"] = by
                jobs = start(row["kind"], request, row["asked_by"])
            except Exception as exc:
                # approved, yet it could not start (GAP-54: e.g. its secret values are gone): the request says so,
                # instead of an approval with no run
                why = str(getattr(exc, "message", "") or exc)
                with self._lock:
                    data = self._all()
                    for a in data["approvals"]:
                        if a["id"] == aid:
                            a.update(status="not_started", why=why)
                    self._save(data)
                self.store.audit("run_approved_not_started", aid,
                                 after={"kind": row["kind"], "app": row["app"], "env": row["env"],
                                        "asked_by": row["asked_by"], "why": why}, actor=by)
                raise
            with self._lock:
                data = self._all()
                for a in data["approvals"]:
                    if a["id"] == aid:
                        a["jobs"] = jobs
                self._save(data)
        self.store.audit("run_approved" if decision == "approve" else "run_refused", aid,
                         after={"kind": row["kind"], "app": row["app"], "env": row["env"], "asked_by": row["asked_by"],
                                **({"jobs": jobs} if jobs else {})}, actor=by)
        return {**row, "jobs": jobs}
