"""
Scheduler: submits scheduled crawl / build / run / report jobs (4.7.5, GAP-19).

A schedule belongs to a project (its administrators keep it, Project › Schedules; platform administrators keep
every project's, Platform settings › Schedules) and starts its job:

    at a time        once per day at or after its time, on its days (no days: every day; some days: weekly)
    every N          every N minutes (5 or more) or hours, on its days
    after deploy     when the project's deployment pipeline calls its webhook (on_deploy; DeployHooks below)

A schedule with only "after deploy" set never starts by the clock. When each schedule last ran is stored
(Settings.mark_fired), so a restart does not start it twice, and so is when the scheduler last looked
(Settings.mark_checked): on start-up, a run that came due while VALIQE was down is run once (missed "run_once",
the default, as before) or skipped (missed "skip", audited "schedule_skipped"). Each start is audited
("schedule_fired", with what started it).

The deploy webhook: POST /api/deploy-hook/<project> with "Authorization: Bearer <the project's token>" and an
optional JSON body {"schedule": "<name>"} (else every enabled "after deploy" schedule of the project). The token
is made by the project's administrators, shown once, and only its hash is kept, in data/deploy_hooks.secrets.json.
An access token of the project that may start runs (exec.run, access_tokens.py, GAP-16) is taken too; the answer
names the jobs each schedule started ({"started": [...], "jobs": {name: [job ids]}}), for a pipeline to wait for.

Usage:
    s = Scheduler(settings, submit, store)    # submit(kind, params) -> [job ids]
    s.start(); s.tick(now)                    # tick is called by the thread, or by tests
    s.start_up(now)                           # the missed-run policy (the thread calls it first)
    s.deploy(project, name=None, now)         # the webhook
"""

import hashlib
import hmac
import secrets
import threading
import time
from pathlib import Path

from qeip.config import DAYS, read_json, write_json
from qeip.requests_first import Way
from qeip.store import ALL_PROJECTS


CHECK_SECONDS = 30
# NEW-317: a refused schedule is tried again on each check, at most this many times for one due time; then one
# event says it gave up and it waits for its next due time (no retry loop, no flood of events)
SUBMIT_TRIES = 10
STAMP = "%Y-%m-%d %H:%M"
UNIT_SECONDS = {"minutes": 60, "hours": 3600}


def _epoch(stamp):
    try:
        return time.mktime(time.strptime(stamp[:16], STAMP))
    except (TypeError, ValueError):
        return None


def refusal_words(exc):
    """Why a schedule's job was refused, in the words a person reads (NEW-317): a refusal's own message as it is (a
    check's ValueError, the Scenario Builder's ApiError); an operating-system error's words, not its number; else its
    words joined, or its type's name when it has none."""
    if getattr(exc, "strerror", None):                       # OSError(13, 'Permission denied'): not "13"
        return f"{exc.strerror}: {exc.filename}" if getattr(exc, "filename", None) else exc.strerror
    if len(exc.args) == 1 and exc.args[0] not in ("", None):
        return exc.args[0]
    return ": ".join(str(a) for a in exc.args if a not in ("", None)) or type(exc).__name__


def interval_seconds(item):
    return int(item["every"]) * UNIT_SECONDS.get(item.get("unit") or "minutes", 60) if item.get("every") else 0


def last_occurrence(item, now):
    """The latest time at or before now a time-of-day schedule was due (epoch seconds), None if none in a week."""
    if not item.get("time") or item.get("every"):
        return None
    hour, minute = (int(x) for x in item["time"].split(":"))
    base = time.mktime(now)
    for back in range(8):
        day = time.localtime(base - back * 86400)
        at = time.mktime((day.tm_year, day.tm_mon, day.tm_mday, hour, minute, 0, 0, 0, -1))
        if at <= base and (not item.get("days") or DAYS[time.localtime(at).tm_wday] in item["days"]):
            return at
    return None


class Scheduler:
    def __init__(self, settings, submit, store, daily=None):
        self.settings = settings
        self.submit = submit
        self.store = store
        self._failing = {}        # (project, schedule) -> the error last logged: a repeat of it is not logged again
        self._tries = {}          # (project, schedule) -> (its last run before this due time, refusals so far)
        self.daily = daily        # called on every check; it decides itself when a day has passed
        self._stop = threading.Event()
        self.thread = None        # the loop's thread once started (service_health reads whether it is alive)
        self.hooks = DeployHooks(Path(settings.paths.data)) if getattr(settings, "paths", None) else None

    def start(self):
        self.thread = threading.Thread(target=self._loop, daemon=True, name="scheduler")
        self.thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        try:
            self.start_up(time.localtime())
        except Exception as exc:                      # never let the thread die
            self.store.event("schedule_failed", str(exc), severity="error")
        while not self._stop.wait(CHECK_SECONDS):
            try:
                self.tick(time.localtime())
                if self.daily:
                    self.daily()
            except Exception as exc:                  # never let the thread die
                self.store.event("schedule_failed", str(exc), severity="error")

    def due(self, item, now):
        if not item.get("enabled"):
            return False
        day = DAYS[now.tm_wday]
        if item.get("days") and day not in item["days"]:
            return False
        if item.get("every"):
            last = _epoch(item.get("last_fired"))
            return last is None or time.mktime(now) - last >= interval_seconds(item)
        if not item.get("time"):                      # after deploy only
            return False
        today = time.strftime("%Y-%m-%d", now)
        if (item.get("last_fired") or "").startswith(today):
            return False
        return time.strftime("%H:%M", now) >= item.get("time", "99:99")

    def fire(self, item, now, why="time", stamp=None):
        """Submits the schedule's job in its project; the job ids, or None when it could not start."""
        params = dict(item.get("params") or {})
        if item.get("app"):
            params.setdefault("app", item["app"])
        if item.get("env"):
            params.setdefault("env", item["env"])
        for key in ("scenarios", "parallel"):       # a "scenarios" schedule (GAP-27)
            if item.get(key):
                params.setdefault(key, item[key])
        params.pop("run_anyway", None)     # a person confirms one run (NEW-258): a schedule never carries it
        before = item.get("last_fired")
        self.settings.mark_fired(item, stamp or time.strftime(STAMP, now))     # marked first: no double firing
        from qeip.auth import PROJECT      # the job runs in the schedule's project (its apps, settings, framework)
        mark = PROJECT.set(item.get("project") or None)
        who = (item.get("project") or "", item["name"])
        try:
            job_ids = self.submit(item["kind"], params)
        except Exception as exc:           # noqa: BLE001 - any refusal (a check, the Scenario Builder, the database), NEW-317
            if getattr(exc, "approval", None):     # its environment needs approval: the request waits (GAP-22)
                self._failing.pop(who, None)       # it is waiting for approval, not failing: a later error is news
                self._tries.pop(who, None)
                self.store.audit("schedule_fired", item["name"], after={"approval": exc.approval}, actor="scheduler")
                return []
            self._refused(item, who, exc, before)
            return None
        finally:
            PROJECT.reset(mark)
        # the job is queued: nothing below undoes the mark (a failing audit row never starts it twice)
        self._failing.pop(who, None)
        self._tries.pop(who, None)
        self.store.audit("schedule_fired", item["name"],
                         after={"jobs": job_ids, **({"by": why} if why != "time" else {})}, actor="scheduler")
        return job_ids

    def _refused(self, item, who, exc, before):
        """The schedule's job was refused: due again on the next check (its mark undone, NEW-29), at most SUBMIT_TRIES
        times for this due time; then one event says so and the mark stays, so it waits for its next due time.
        Each distinct reason is told once (NEW-29), with the schedule's name (NEW-317)."""
        reason = refusal_words(exc)
        held = self._tries.get(who)
        tries = (held[1] if held and held[0] == before else 0) + 1      # counted per due time
        if tries >= SUBMIT_TRIES:
            self._tries.pop(who, None)
            self._failing.pop(who, None)
            self.store.event("schedule_failed", f"{item['name']}: not started, refused {tries} times; it starts again "
                             f"at its next time: {reason}", app=item.get("app"), severity="error")
            return
        self._tries[who] = (before, tries)
        self.settings.mark_fired(item, before or None)     # not run: due again on the next check (NEW-29)
        said = f"{item['name']}: {reason}"
        if self._failing.get(who) != said:         # once per distinct error; quiet until it changes or clears
            self._failing[who] = said
            self.store.event("schedule_failed", said, app=item.get("app"), severity="error")

    def tick(self, now):
        fired = []
        items = self.settings.schedules(ALL_PROJECTS)
        live = {(i.get("project") or "", i["name"]) for i in items}
        for who in [w for w in (*self._failing, *self._tries) if w not in live]:   # a deleted schedule's remembered error
            self._failing.pop(who, None)
            self._tries.pop(who, None)
        way = Way()                           # a request being answered goes first (NEW-218)
        for item in items:
            way()
            if not self.due(item, now):
                continue
            if self.fire(item, now) is not None:
                fired.append(item["name"])
        self.settings.mark_checked(time.strftime(STAMP, now))
        return fired

    def missed(self, item, now, down_since):
        """When a run of this schedule came due while VALIQE was down (after down_since, by now) and did not run:
        that due time (epoch seconds), else None."""
        if not item.get("enabled") or down_since is None:
            return None
        last = _epoch(item.get("last_fired"))
        if item.get("every"):
            if last is None:
                return None
            at = last + interval_seconds(item)
        else:
            at = last_occurrence(item, now)
            if at is None or (last is not None and last >= at):
                return None
        return at if down_since < at <= time.mktime(now) else None

    def start_up(self, now):
        """The missed-run policy of each schedule, once, before the first tick: {"ran": [...], "skipped": [...]}."""
        down = _epoch(self.settings.last_checked() or "")
        out = {"ran": [], "skipped": []}
        for item in self.settings.schedules(ALL_PROJECTS):
            at = self.missed(item, now, down)
            if at is None:
                continue
            # a time-of-day run stands for its day: a missed day's run kept under that day leaves today's to come
            stamp = time.strftime(STAMP, time.localtime(at)) if not item.get("every") else time.strftime(STAMP, now)
            if (item.get("missed") or "run_once") == "skip":
                self.settings.mark_fired(item, stamp)
                self.store.audit("schedule_skipped", item["name"],
                                 after={"due": time.strftime(STAMP, time.localtime(at)), "project": item.get("project")},
                                 actor="scheduler")
                out["skipped"].append(item["name"])
            elif self.fire(item, now, why="missed run", stamp=stamp) is not None:
                out["ran"].append(item["name"])
        self.settings.mark_checked(time.strftime(STAMP, now))
        return out

    def deploy(self, project, name=None, now=None):
        """The project's deploy webhook was called: starts its enabled "after deploy" schedules (or the one
        named). The names started; KeyError when a named one is not such a schedule of the project."""
        return list(self.deploy_jobs(project, name, now))

    def deploy_jobs(self, project, name=None, now=None):
        """deploy(), with what each schedule started: {name: [job ids]} (GAP-16: a CI pipeline waits for them)."""
        now = now or time.localtime()
        chosen = [x for x in self.settings.schedules(project) if x.get("on_deploy") and x.get("enabled")
                  and (name is None or x.get("name") == name)]
        if name is not None and not chosen:
            raise KeyError(name)
        out = {}
        for x in chosen:
            jobs = self.fire(x, now, why="deploy")
            if jobs is not None:
                out[x["name"]] = list(jobs or [])
        return out


class DeployHooks:
    """Each project's deploy webhook token (GAP-19): only its hash is kept, in a git-ignored secrets file."""
    FILE = "deploy_hooks.secrets.json"

    def __init__(self, data_dir):
        self.file = Path(data_dir) / self.FILE
        self._lock = threading.Lock()

    @staticmethod
    def _hash(token):
        return hashlib.sha256(str(token or "").encode()).hexdigest()

    def _all(self):
        return read_json(self.file, {}) or {}

    def has(self, project):
        return project in self._all()

    def new_token(self, project):
        """A new token for the project (the old one stops working); shown once."""
        token = secrets.token_urlsafe(32)
        with self._lock:
            data = self._all()
            data[project] = self._hash(token)
            write_json(self.file, data)
        return token

    def remove(self, project):
        with self._lock:
            data = self._all()
            if data.pop(project, None) is not None:
                write_json(self.file, data)

    def ok(self, project, token):
        kept = self._all().get(project)
        return bool(token) and bool(kept) and hmac.compare_digest(kept, self._hash(token))

    def any_ok(self, token):
        """The token is some project's (the cross-site check's bearer rule; the route checks its project)."""
        digest = self._hash(token)
        return bool(token) and any(hmac.compare_digest(v, digest) for v in self._all().values())
