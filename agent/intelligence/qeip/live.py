"""
Live: one server-sent-events stream per person and project in a browser (ARC-25), GET /api/live, in place of
screens asking again every few seconds - the browser's tabs share it (ui/js/live.js). The stream wakes when a job, an event or a task changes (store.Changes); with no
change it sends nothing but a keep-alive comment.

Events (each "event: <name>" with JSON data):
    hello   {"project"}                                 on connecting
    jobs    {"active": [...], "ended": [...], "moved"}  the project's queued and running jobs (id, kind, app,
            title, status, log_size, mine); ended: jobs that left the list since the last event (id, status, kind,
            app, title, result, mine; next: what a failed run should do next); moved: a job started, ended or changed
            status (false: only a log grew). Sent on connecting too. mine: the person on the stream started the
            job (who else did is never told) - the screens tell them when it ends (FEA-11, ui/js/jobnotice.js).
    tasks   {"tasks": [...]}                            the person's background tasks in the project (tasks.py)
    notice  {"events": [...]}                           the project's new feed events (id, ts, kind, severity,
            message, app) - only to a person who may see the feed
    end     {"reason"}                                  the stream stops: "renew" (connect again), "access" (the
            session ended or access changed: the screens ask again and sign in), "closing" (the portal stops)

Access is checked as for the routes the stream stands for, by the portal's own guard: jobs and tasks as
GET /api/jobs, notices as GET /api/feed; and again every RECHECK_S, so a session that ends or a role taken
away ends the stream. The project is the query's ?project= (a browser's EventSource cannot send headers),
checked exactly as the X-QEIP-Project header. A re-check does not keep an idle session alive.

At most STREAMS_PER_PERSON streams per person and STREAMS_MAX in all: beyond, 429, and the screens keep
asking as before (polling is the fallback whenever the stream cannot connect, ui/js/live.js).

Usage (api.py):
    register_live_routes(router, platform, check)      # check(req, pattern, project) -> person | None, or ApiError
"""

import json
import threading
import time

from qeip.web import ApiError, Stream
from qeip.db import above

RECHECK_S = 5             # access checked again this often
BEAT_S = 15               # a keep-alive comment this often (a gone browser is noticed by it)
ACTIVE_WAIT_S = 1.0       # with jobs running: their logs are looked at this often
LOG_GAP_S = 2.0           # a log that only grew is told at most this often (a status change at once)
RENEW_S = 30 * 60         # a stream ends after this; the browser connects again by itself
STREAMS_PER_PERSON = 6
STREAMS_MAX = 64
NOTICES_AT_ONCE = 20
RETRY_MS = 3000


def frame(event, data):
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


class Streams:
    """The open streams, counted per person (limits)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._open = {}

    def full(self, person):
        with self._lock:
            return sum(self._open.values()) >= STREAMS_MAX or self._open.get(person, 0) >= STREAMS_PER_PERSON

    def take(self, person):
        with self._lock:
            if sum(self._open.values()) >= STREAMS_MAX or self._open.get(person, 0) >= STREAMS_PER_PERSON:
                return False
            self._open[person] = self._open.get(person, 0) + 1
            return True

    def give_back(self, person):
        with self._lock:
            self._open[person] = max(0, self._open.get(person, 0) - 1)

    def count(self, person=None):
        with self._lock:
            return sum(self._open.values()) if person is None else self._open.get(person, 0)


def register_live_routes(router, p, check):
    streams = p.live_streams = Streams()

    def allowed(req, pattern, project, quiet=False):
        try:
            return True, check(req, pattern, project, quiet=quiet)
        except ApiError:
            return False, None

    def live(req):
        project = req.arg("project") or None
        user = check(req, "/api/jobs", project)          # refused here: 401 / 403, as the jobs list
        person = user["name"] if user else "local"
        if streams.full(person):
            raise ApiError(429, "too many live streams open: the screens ask again every few seconds instead")
        return Stream(_events(req, p, check, allowed, streams, user, project, person))

    router.add("GET", "/api/live", live)


def _events(req, p, check, allowed, streams, user, project, person):
    changes = p.store.changes
    pid = user["project"] if user else None
    started = checked = beat = time.time()
    feed_ok = allowed(req, "/api/feed", project, quiet=True)[0]
    last = {"jobs": None, "moved": None, "sent": 0.0, "tasks": None}
    newest = p.store.rows("events", order="id desc", limit=1)
    last_event = newest[0]["id"] if newest else 0
    active_ids = []
    if not streams.take(person):           # counted once it runs: a stream never started holds no place
        yield frame("end", {"reason": "busy"})
        return
    from qeip.auth import PROJECT
    mark = PROJECT.set(pid)                # the stream's project, whatever the session's is
    try:
        yield f"retry: {RETRY_MS}\n\n"
        yield frame("hello", {"project": pid})
        while True:
            seen = changes.seq
            now = time.time()
            if changes.closed:
                yield frame("end", {"reason": "closing"})
                return
            if now - started > RENEW_S:
                yield frame("end", {"reason": "renew"})
                return
            if now - checked > RECHECK_S:
                checked = now
                ok, again = allowed(req, "/api/jobs", project)
                if not ok or (again or {}).get("project") != pid:
                    yield frame("end", {"reason": "access"})
                    return
                feed_ok = allowed(req, "/api/feed", project, quiet=True)[0]
            # ---- the project's jobs (as GET /api/context counts them and /api/jobs lists them) ----
            active = [j for j in p.store.active_jobs() if not pid or p.projects.job_project(j) == pid]
            rows = [{"id": j["id"], "kind": j["kind"], "app": j.get("app"), "title": j.get("title"),
                     "status": j["status"], "log_size": _log_size(j), "mine": _mine(j, person, user)} for j in active]
            # NEW-110: a job whose process ended but whose results are not in yet has not ended for the page
            waiting = [i for i in active_ids if i not in {r["id"] for r in rows} and p.runner.finishing(i)]
            full = [(r["id"], r["status"], r["log_size"]) for r in rows] + [(i, "finishing", 0) for i in waiting]
            moved = [(r["id"], r["status"]) for r in rows] + [(i, "finishing") for i in waiting]
            if full != last["jobs"] and (moved != last["moved"] or now - last["sent"] >= LOG_GAP_S):
                gone = [i for i in active_ids if i not in {r["id"] for r in rows} and i not in waiting]
                ended = []
                for job_id in gone:
                    job = p.store.get_job(job_id)
                    # what a notice of its end says and links to (FEA-11): never who else started it
                    ended.append({"id": job_id, "status": job["status"] if job else "GONE",
                                  **({"kind": job["kind"], "app": job.get("app"), "title": job.get("title"),
                                      "result": job.get("result"), "mine": _mine(job, person, user)} if job else {})})
                    words = _next_words(p, job) if job else ""
                    if words:                               # only a failed run has one (NEW-124)
                        ended[-1]["next"] = words
                yield frame("jobs", {"active": rows, "ended": ended, "moved": moved != last["moved"]})
                last.update(jobs=full, moved=moved, sent=now)
                active_ids = [r["id"] for r in rows] + waiting
            # ---- the person's tasks ----
            tasks = p.tasks.of(person, pid) if hasattr(p, "tasks") else []
            key = [(t["id"], t["state"]) for t in tasks]
            if key != last["tasks"]:
                if last["tasks"] is not None or tasks:
                    yield frame("tasks", {"tasks": tasks})
                last["tasks"] = key
            # ---- the project's new events ----
            if feed_ok:
                new = p.store.project_events(pid, {"id": above(last_event)}, order="id asc", limit=NOTICES_AT_ONCE)
                if new:
                    last_event = new[-1]["id"]
                    yield frame("notice", {"events": [{k: e.get(k) for k in ("id", "ts", "kind", "severity",
                                                                              "message", "app")} for e in new]})
            if now - beat >= BEAT_S:
                beat = now
                yield ": keep-alive\n\n"
            changes.wait(seen, ACTIVE_WAIT_S if rows else BEAT_S)
    finally:
        PROJECT.reset(mark)
        streams.give_back(person)


def _next_words(p, job):
    """What a failed run should do next, for its notice ("Next: Rebuild": job_outcome.next_words, NEW-124); "" when
    it cannot be said (never stops the stream)."""
    from qeip import job_outcome
    try:
        return job_outcome.next_words(job, job_outcome.run_outcome_module(p.paths)) if job.get("kind") in ("run", "suite") else ""
    except Exception:
        return ""


def _mine(job, person, user=None):
    """Whether the person on the stream started the job (only that is told, not who else did). Without sign-in
    nobody is known: the browser marks the jobs it started itself (jobnotice.js), so none is "mine" here."""
    return bool(user) and bool(person) and (job.get("started_by") or "local") == person


def _log_size(job):
    try:
        from pathlib import Path
        path = job.get("log_path")
        return Path(path).stat().st_size if path else 0
    except OSError:
        return 0
