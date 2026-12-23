"""
Job runner: starts pipeline commands (crawl, build, run, checks) as separate
processes, one queue per lane, and records them in the store.

Lanes keep jobs that share files apart: build and run both use agent/output,
so they share the "pipeline" lane and never run at the same time; a crawl has
its own lane, and so have one-page scans and recording sessions (one window at
a time). On top of the lanes, the whole server runs at most limit_hook() jobs at
once (server.max_running_jobs, 1 by default: they share one local model and one
machine); the oldest waiting job starts first. A recording session is not
counted: a person is working in its window.

A lane runs one job at a time, unless width_hook(lane) gives it more (GAP-55: the
scenario lane, server.scenario_jobs_at_once): then up to that many, each next one
only when beside_hook(job, running ones) allows it (no shared scenario or data
rows). A lane holds one place of the server-wide limit however many it runs.

Each job writes its stdout and stderr to <logs_dir>/<job id>.log, which the UI
tails. When a job ends, the finish hooks for its kind run (the ingestors);
a failing hook is recorded as an event and never breaks the runner.

A lane never ends on an error (NEW-315): an error of the platform while it starts,
watches or ends a job ends that job FAILED with the reason (its process stopped)
and the lane goes on; an error reading the next job is tried again after a growing
pause. A lane thread found stopped is started again by the next submit and by the
health check (revive_lanes), never after stop().

Usage:
    runner = JobRunner(store, logs_dir)
    runner.add_finish_hook("build", ingest_build)
    job_id = runner.submit("build", ["python", "orchestrator.py", ...], cwd=...)
    runner.cancel(job_id)
    runner.tail(job_id)
"""

import os
import re
import subprocess
import sys
import logging
import threading
import time
from pathlib import Path

from qeip import in_use
from qeip.requests_first import Way


# ============================================================
# Configuration
# ============================================================

LANES = {"crawl": "crawl", "build": "pipeline", "run": "pipeline", "learning": "pipeline", "check": "check",
         "scan": "scan", "record": "record", "scenario": "scenario", "e2e": "scenario", "health": "health", "suite": "suite",
         "journey_try": "health"}     # a try opens browsers like a health check: one of them at a time
DEFAULT_LANE = "misc"
# Lanes outside the server-wide limit: a recording session is a person working in a browser window.
UNLIMITED_LANES = {"record"}
# Exit codes other than 0 that still mean done, per kind: a crawl that finished with
# some pages failed (crawler.py EXIT_PAGES_FAILED; the pages are in its summary).
DONE_EXIT_CODES = {"crawl": {3}, "learning": {2}}      # learning: two builds that could not be compared are a result too
TAIL_BYTES = 64 * 1024
POLL_SECONDS = 0.5
LANE_RETRY_MAX_SECONDS = 30   # the longest pause before a lane reads its next job again after an error (NEW-315)
FINISH_WATCH_S = 0.25       # how often the portal looks for jobs a worker ended (NEW-146: their end is told without a 2 s gap)

IS_WINDOWS = os.name == "nt"
# The Way of the job this thread runs (NEW-218): its start, its progress looks and its finish hooks give way to a
# request being answered within one budget per job (requests_first.Way)
_JOB_WAY = threading.local()
LOG = logging.getLogger("valiqe.jobs")      # qeip/server_log.py writes it to data/logs/server.log


# ============================================================
# Process helpers
# ============================================================

# agent/src/process_tree.py, loaded once (e2e/locks.py): one stop and one start-time read for every runner
# (BUG-129, DEC-15)
from e2e.locks import process_tree  # noqa: E402
KILL_GRACE_SECONDS = process_tree.KILL_GRACE_SECONDS
_kill_tree = process_tree.kill_pid               # a process id: stop it and what it started
_process_started = process_tree.process_started  # when it began (ctypes on Windows, no PowerShell per job)


VARIABLE_FLAGS = ("--variable", "-v")

# An environment variable whose name says it holds a secret (a key, token, password ...): a job gets it only
# when its project allows that name (secret_hook). Shell bookkeeping names that merely look alike pass.
SECRET_ENV = re.compile(r"(^|_)(PASSWORD|PASSWD|PWD|PASSCODE|PASSPHRASE|SECRET|SECRETS|TOKEN|API_?KEY|"
                        r"ACCESS_?KEY|PRIVATE_?KEY|CLIENT_?SECRET|CREDENTIALS?|AUTH|CONNECTION_?STRING)(_|$)",
                        re.I)
NOT_SECRET_ENV = {"PWD", "OLDPWD"}


def job_environment(base, allowed):
    """(the environment a job gets, the secret-looking names withheld): every variable of base except those
    whose name looks like a secret's and is not in allowed."""
    allowed = {a.upper() for a in (allowed or ())}
    env, withheld = {}, []
    for name, value in base.items():
        if name.upper() not in NOT_SECRET_ENV and SECRET_ENV.search(name) and name.upper() not in allowed:
            withheld.append(name)
            continue
        env[name] = value
    return env, sorted(withheld)


# AUD-D: a variable is `--variable NAME:value` as two arguments, or as one ("--variable NAME:value",
# "--variable=NAME:value", "-v NAME:value")
ONE_ARGUMENT = re.compile(r"^(?P<head>(?:--variable|-v)(?:=|\s+))(?P<name>[^:]*):(?P<value>.*)$", re.S)


def variable_arguments(command):
    """[(position, head, name, value)] of each variable the command sets: head is the text before NAME in the
    argument ("" when the flag is the argument before). The one reader of a command's variables."""
    found = []
    for i, arg in enumerate(command or ()):
        arg = str(arg)
        one = ONE_ARGUMENT.match(arg)
        if one:
            found.append((i, one["head"], one["name"], one["value"]))
        elif i and str(command[i - 1]) in VARIABLE_FLAGS and ":" in arg:
            name, value = arg.split(":", 1)
            found.append((i, "", name, value))
    return found


def secret_variables(command):
    """variable_arguments of the command whose name is a secret's (the one shared rule) and that has a value."""
    from qeip.schema import SECRET_KEY
    return [v for v in variable_arguments(command) if v[3] and SECRET_KEY.search(v[2].strip())]


def shown_command(command):
    """The command as the platform stores and shows it: the value of a variable whose name is a secret's
    (NAME:value after --variable / -v, or in one argument with them) is masked. The job runs the real command."""
    from qeip.schema import MASK
    out = [str(c) if not isinstance(c, str) else c for c in command]
    for i, head, name, _value in secret_variables(command):
        out[i] = f"{head}{name}:{MASK}"
    return out


def secret_argv_positions(command):
    """{argv position: variable name} of each secret variable of the command."""
    return {str(i): name for i, _head, name, _value in secret_variables(command)}


def fill_secrets(spec, lookup):
    """(env additions, argv, missing names) for a queued job whose secrets were kept out of the database: each
    name in spec secret_names, and each secret variable at spec secret_argv, is read through lookup(name) on the
    machine that runs the job. A missing name is listed, never guessed."""
    env, missing = {}, []
    for name in spec.get("secret_names") or ():
        value = lookup(name)
        if value is None:
            missing.append(name)
        else:
            env[name] = value
    argv = list(spec.get("argv") or ())
    for pos, name in (spec.get("secret_argv") or {}).items():
        value = lookup(name)
        if value is None:
            missing.append(name)
        elif int(pos) < len(argv):
            argv[int(pos)] = f"{argv[int(pos)].split(':', 1)[0]}:{value}"      # NAME: and any "--variable " head stay
    return env, argv, sorted(set(missing))


# SEC-71: a value shorter than this is not masked in job output (it would hide ordinary words).
MIN_MASKED_SECRET = 4
NOT_SECRET_VALUES = {"true", "false", "none", "null"}    # a switch named like a secret (USE_AUTH=true)
LINE_LIMIT = 1024 * 1024        # a job line longer than this is masked and written in pieces
PROGRESS_SECONDS = 5           # how often a running build is looked at: its model use, its monthly limit (NEW-26)
OUTPUT_DRAIN_SECONDS = 10       # after the job ends, the longest wait for the rest of its output


def secret_values(env, command):
    """The secret values a job's output must never show: each variable of env whose name looks like a
    secret's, and each NAME:value after --variable / -v whose name is a secret's (shown_command)."""
    values = {v for k, v in (env or {}).items()
              if isinstance(v, str) and k.upper() not in NOT_SECRET_ENV and SECRET_ENV.search(k)}
    values |= {value for _i, _head, _name, value in secret_variables(command)}
    return {v for v in values
            if len(v.strip()) >= MIN_MASKED_SECRET and v.strip().lower() not in NOT_SECRET_VALUES}


class OutputMask:
    """Replaces known secret values in job output (bytes) by the mask, longest first, so a value that holds
    another is masked whole. Each value is matched as UTF-8 and as the platform's console encoding, where it stands
    alone (the shared rule, secret_values.standalone: a number is never masked inside a longer number)."""

    def __init__(self, values):
        from qeip.schema import MASK
        from e2e.secret_columns import shared
        self.mask = MASK.encode("utf-8")
        import locale
        forms = set()
        for v in values or ():
            for enc in ("utf-8", locale.getpreferredencoding(False)):
                try:
                    forms.add(v.encode(enc))
                except (UnicodeEncodeError, LookupError):
                    pass
        self.forms = sorted((f for f in forms if f), key=len, reverse=True)
        self.pattern = re.compile(b"|".join(shared().standalone(f) for f in self.forms)) if self.forms else None

    def __call__(self, data):
        return self.pattern.sub(lambda _m: self.mask, data) if self.pattern else data


def copy_masked(source, log, mask, cap=0):
    """Copies a job's output (a pipe) into its log line by line with the secret values masked, so the log
    file, every page that shows it and every reader of it never hold them. cap: the most bytes the log takes
    (0: no limit); after it the output is still read (the job is never blocked) but not kept (GAP-106)."""
    written, capped = 0, False
    try:
        while True:
            line = source.readline(LINE_LIMIT)
            if not line:
                break
            if capped:
                continue
            if cap and written + len(line) > cap:
                capped = True
                log.write(f"\n[platform] log full at {cap // (1024 * 1024)} MB: the rest of the output is not kept "
                          "(Settings > Jobs > Largest job log)\n".encode("utf-8"))
                log.flush()
                continue
            data = mask(line)
            written += len(data)
            log.write(data)
            log.flush()
    except (OSError, ValueError):
        pass
    finally:
        for f in (source, log):          # the log too: a job that left a process holding the pipe closes it here
            try:
                f.close()
            except OSError:
                pass


def error_words(exc, env=None, argv=()):
    """An error of the platform in words for a job's note, the server log or the health check: its type and message,
    secret values (of the server's and the job's environment and command) masked, at most 300 characters."""
    mask = OutputMask(secret_values({**os.environ, **(env or {})}, argv or ()))
    return mask(f"{type(exc).__name__}: {exc}".encode("utf-8", "replace")).decode("utf-8", "replace")[:300]


class InstanceLock:
    """One job runner per data folder: a second portal on the same folder would take the first one's running
    jobs for lost. The lock is the operating system's (released when the process ends, also on a crash)."""

    def __init__(self, path):
        self.path = Path(path)
        self._file = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.path, "a+")
        try:
            if IS_WINDOWS:
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            raise RuntimeError(f"another VALIQE portal is already using {self.path.parent} "
                               "(its jobs would be taken for lost): stop it, or give this one its own data folder")
        f.seek(0)
        f.truncate()
        f.write(str(os.getpid()))
        f.flush()
        self._file = f

    def release(self):
        if self._file is None:
            return
        try:
            if IS_WINDOWS:
                import msvcrt
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self._file.close()
        self._file = None


def run_here_configured(settings):
    """Whether the portal runs jobs itself: QE_JOBS_RUN_HERE (0 / false / no: queue only; for containers) over the
    setting jobs.run_here (default true)."""
    env = os.environ.get("QE_JOBS_RUN_HERE", "").strip().lower()
    if env:
        return env not in ("0", "false", "no", "off")
    value = settings.get("jobs.run_here")
    return True if value is None else bool(value)


_popen_kwargs = process_tree.new_group_kwargs     # a job's own process group, ended together by _kill_tree


def runs_partial(run, build):
    """
    Whether a run job with discovery rounds starts after its build failed:
    each test the build could not build published the steps before the
    one that failed (a partial build), and running them is how a discovery
    run captures the page that step needs.
    """

    options = (run.get("params") or {}).get("options") or {}
    if build.get("status") != "FAILED" or not int(options.get("discover") or 0):
        return False
    tests = (build.get("summary") or {}).get("tests") or []
    return bool(tests) and all(t.get("status") != "ERROR" or (t.get("partial") or {}).get("suite") for t in tests)


def repeats_discovery(job, before):
    """
    Whether a framework run queued after discovery rounds would only run their tests again:
    the rounds ended DONE, so their last round ran the published tests and every one passed.
    Running them a second time repeats what they change in the application (a second order,
    a second application), which shifts the data the next tests expect. A framework run
    without rounds before it is never one. NEW-113: a framework run is no longer queued with the rounds (their end
    decides, Platform._queue_follow_up); this stays for what an older portal queued and is still waiting.
    """

    after = (job.get("params") or {}).get("after_discovery")
    return bool(after) and before.get("id") == after and before.get("status") == "DONE"


# ============================================================
# Runner
# ============================================================


class JobRunner:
    def __init__(self, store, logs_dir, instance=None, run_here=True):
        self.store = store
        # DEP-02: False: the portal only queues jobs (their whole spec kept in the database) and workers
        # (worker.py) run them; run_here_hook () -> bool answers it live (settings jobs.run_here)
        self.run_here = bool(run_here)
        self.run_here_hook = None
        self.logs_dir = Path(logs_dir)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self._hooks = {}
        self.env_hook = None      # () -> variables every job gets from the request's project (api.py: its framework)
        # (kind, app, env name) -> variables a job on an application's environment gets: its test data overrides
        # and credentials (GAP-22, environments.py); the job's own variables win
        self.environment_hook = None
        self.secret_hook = None   # (job) -> names of secret-looking variables the job may get (api.py)
        self.limit_hook = None    # () -> jobs the whole server runs at once (api.py: server.max_running_jobs); None: no limit
        self.timeout_hook = None  # (kind) -> longest run in seconds, 0 or None: no limit (api.py: jobs.max_minutes, BUG-128)
        self.disk_hook = None     # () -> a plain message when the disk is too full to start a job, else None (BUG-124)
        self.log_cap_hook = None  # () -> most bytes a job's log takes, 0: no limit (api: jobs.max_log_mb, GAP-106)
        self.quiet_hook = None    # () -> seconds a job's log may stay unchanged before it is stopped, 0: no limit (BUG-128)
        self.progress_hook = None # (job) -> called about every PROGRESS_SECONDS while a build runs (NEW-26, GAP-68)
        self.resolve_hook = None  # (relative path) -> absolute, for the folders a job's params name (in_use markers)
        self.submit_check = None  # (kind, argv, env) -> raises to refuse a job before it is queued (at_server.check_job)
        self._shared_running = 0  # jobs running now that count against that limit
        self.width_hook = None    # (lane) -> jobs the lane runs at once (GAP-55); None or 1: one at a time
        self.beside_hook = None   # (job, the lane's jobs running) -> whether it may start beside them (GAP-55)
        self._picked = {}         # job id -> lane: picked by its lane and not ended yet (still QUEUED a moment)
        self._job_threads = set() # the threads of jobs a wide lane runs beside each other
        self._procs = {}
        self._specs = {}
        self._withheld = {}       # job id -> secret-looking variable names withheld from it, for its summary (GAP-102)
        self._finishing = set()   # jobs whose process ended and whose result loaders (finish hooks) still run (NEW-110)
        self._cancelled = set()
        self._starting = set()    # jobs a lane has picked and not yet finished with: their cancel marks stay
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._threads = {}
        self._stopping = False
        self._paused = False      # no new job is started (a restore replaces the database under the lanes, BUG-125)
        self._pauses = 0          # pause() calls not yet resumed: a backup inside a restore holds twice
        self._draining = False    # maintenance mode on: no job starts, running ones finish (GAP-95)
        self._lost = []           # jobs the previous server left running: their finish hooks run once they are set up
        self._launching = set()   # jobs a lane has picked that are not yet RUNNING (pause() waits for them)
        self._unsettled = {}      # job id -> (its lane, its note): a job a platform error ended whose end is not written yet
        self._lane_trouble = {}   # lane -> (since, the error in words, tries): a lane retrying an error before its next job
        # the platform takes the data folder's lock before it opens the database and hands it over (BUG-120)
        self._instance = instance
        if self._instance is None:
            self._instance = InstanceLock(self.logs_dir.parent / "jobs.lock")
            self._instance.acquire()
        self._recover()

    # ---------------- setup ----------------

    def _recover(self):
        """After a restart: a QUEUED job is queued again (its kept spec) and starts in turn; a RUNNING one
        cannot be re-attached. A process the previous server started that still runs is stopped first
        (identified by its id and start time), so it never runs beside the next job of its lane in the same
        folders. A queued job whose command carried a secret value (kept masked) must be started again."""
        requeued = []
        for job in self.store.active_jobs():
            if job.get("claimed_by") or (job.get("status") == "QUEUED" and not self.run_here):
                continue            # a worker's (its lease decides) or one the workers are to take (DEP-02)
            if job.get("status") == "QUEUED":
                spec = self.store.job_spec(job["id"])
                if spec and spec.get("argv") and not spec.get("masked"):
                    self._specs[job["id"]] = spec
                    requeued.append(job)
                    self.store.event("job_requeued", f"{job['kind']} job {job['id']} was waiting when the "
                                     "platform stopped; queued again", app=job.get("app"), ref={"job": job["id"]})
                    continue
            stopped = False
            if job.get("status") == "RUNNING" and job.get("pid") and job.get("started_at"):
                began = _process_started(job["pid"])
                if began is not None and abs(began - float(job["started_at"])) < 30:
                    _kill_tree(job["pid"])
                    stopped = True
            self.store.update_job(job["id"], status="FAILED", ended_at=time.time())
            self._release(job["id"])
            if job.get("status") == "RUNNING":
                self._lost.append(job["id"])
            what = "its process was still running and was stopped" if stopped else \
                "it carried a secret value: start it again" if job.get("status") == "QUEUED" else "marked FAILED"
            self.store.event("job_lost", f"{job['kind']} job {job['id']} was still active "
                             f"when the platform stopped; {what}",
                             app=job.get("app"), severity="warn", ref={"job": job["id"]})
        for job in requeued:
            self._ensure_lane(job["kind"])

    def read_lost(self):
        """Run the finish hooks (ingest of results, snapshots) of the jobs the previous server left running, so
        what they wrote before the stop is read (GAP-95). A job that wrote nothing readable ends as any failed
        job does. Called once, after the hooks are added."""
        lost, self._lost = self._lost, []
        for job_id in lost:
            try:
                self._finish(job_id)
            except Exception as exc:                 # noqa: BLE001 - one job never stops the others
                self.store.event("ingest_failed", f"job {job_id}: {exc}", severity="error", ref={"job": job_id})
        return lost

    @property
    def draining(self):
        return bool(self._draining)

    def drain(self, on=True):
        """Maintenance mode for an upgrade or a reboot: no new job starts (queued ones wait and start again after
        the restart), running ones finish. Returns the running jobs' ids. drain(False) ends it."""
        with self._lock:
            was = self._draining
            self._draining = bool(on)
        if on and not was:
            return self.pause(wait=0.0)
        if not on and was:
            self.resume()
        return [j["id"] for j in self.store.active_jobs() if j["status"] == "RUNNING"]

    def _ensure_lane(self, kind):
        """The worker thread of the kind's lane, started when missing or found stopped (NEW-315); none after stop()."""
        self._start_lanes([LANES.get(kind, DEFAULT_LANE)])

    def revive_lanes(self):
        """Every lane whose thread has stopped is started again (none after stop()); the lanes started (NEW-315)."""
        with self._lock:
            lanes = list(self._threads)
        return self._start_lanes(lanes)

    def stuck_lanes(self):
        """Lanes alive that cannot go on to their next job: lane -> (seconds it has been retrying, the error in words),
        for the health check (NEW-315). The lane retries by itself and drops out once its store reads and writes work."""
        now = time.time()
        with self._lock:
            return {lane: (int(now - since), said) for lane, (since, said, _) in self._lane_trouble.items()}

    def _start_lanes(self, lanes):
        """Starts the thread of each lane that has none alive. A thread is replaced only once it has ended, so two
        threads never serve one lane and a job is never picked twice. Returns the lanes whose thread was replaced."""
        replaced = []
        with self._lock:
            if self._stopping:
                return replaced
            for lane in lanes:
                old = self._threads.get(lane)
                if old is not None and old.is_alive():
                    continue
                t = threading.Thread(target=self._lane_loop, args=(lane,), daemon=True, name=f"lane-{lane}")
                self._threads[lane] = t
                t.start()
                if old is not None:
                    replaced.append(lane)
            self._wake.notify_all()
        for lane in replaced:
            LOG.warning("job lane %s had stopped; started again", lane)
            try:
                self.store.event("job_lane_restarted", f"the {lane} job lane had stopped; it was started again and "
                                 "its waiting jobs go on", severity="warn", ref={"lane": lane})
            except Exception:                    # noqa: BLE001 - the lane runs again whether or not this is told
                pass
        return replaced

    def add_finish_hook(self, kind, func):
        self._hooks.setdefault(kind, []).append(func)

    def pause(self, wait=30.0):
        """Stop starting jobs; returns the running ones (a list of job ids). Jobs already running go on. A job a
        lane has picked but not yet started is waited for (up to `wait` s), so the list is complete (BUG-125).
        Every pause() needs its resume(); the runner starts jobs again when the last one is resumed."""
        deadline = time.time() + wait
        with self._lock:
            self._pauses += 1
            self._paused = True
            while self._launching and time.time() < deadline:
                self._wake.wait(0.05)
            still_launching = set(self._launching)      # the wait ran out: count them as running, so a caller
        running = [j["id"] for j in self.store.active_jobs() if j["status"] == "RUNNING"]   # refuses (BUG-125)
        return running + sorted(still_launching - set(running))

    def resume(self):
        with self._lock:
            self._pauses = max(0, self._pauses - 1)
            self._paused = self._pauses > 0
            self._wake.notify_all()

    def stop(self, timeout=10.0):
        """Stop taking jobs; wait up to `timeout` s for a running job to record its end,
        so the store is not closed under a lane (running processes are not killed)."""
        with self._lock:
            self._stopping = True
            self._wake.notify_all()
            threads = list(self._threads.values()) + list(self._job_threads)
        deadline = time.time() + timeout
        for t in threads:
            if t is not threading.current_thread() and t.is_alive():    # one that never started is not waited for
                t.join(max(0.0, deadline - time.time()))
        self._instance.release()

    def runs_here(self):
        """Whether this portal runs the jobs itself (settings jobs.run_here, default true) or only queues them."""
        if self.run_here_hook is None:
            return self.run_here
        try:
            return bool(self.run_here_hook())
        except Exception:                # a broken setting: today's way
            return True

    def start_remote_watch(self, seconds=FINISH_WATCH_S):
        """Runs the finish hooks (ingest, snapshots) of jobs the workers ended, once each, from this portal."""
        def watch():
            while not self._stopping:
                try:
                    for job_id in self.store.take_finished():
                        self._finishing.add(job_id)
                        try:
                            self._finish(job_id)
                        except Exception as exc:        # noqa: BLE001 - one job never stops the others
                            self.store.event("ingest_failed", f"job {job_id}: {exc}", severity="error",
                                             ref={"job": job_id})
                except Exception:                      # noqa: BLE001 - the store closing under the loop
                    pass
                with self._lock:
                    self._wake.wait(seconds)
        threading.Thread(target=watch, daemon=True, name="worker-finish-watch").start()

    # ---------------- submit / cancel ----------------

    def submit(self, kind, command, *, cwd, env=None, app=None, env_name=None, title=None,
               params=None, after=None):
        """Queue a command; returns the job id. env: extra environment variables.
        after: a job id this one waits for; it is skipped unless that job ends DONE
        (both must be in the same lane, which keeps their order). A framework run after
        discovery rounds (params after_discovery) is skipped when the rounds end DONE as well:
        their last round ran the same tests and they passed (repeats_discovery)."""
        if self.env_hook:
            env = {**self.env_hook(), **(env or {})}
        if self.environment_hook and app and env_name:
            env = {**self.environment_hook(kind, app, env_name), **(env or {})}
        real = [str(c) for c in command]
        if self.submit_check:
            self.submit_check(kind, real, env or {})
        job_id = self.store.create_job(kind, app=app, env=env_name, title=title,
                                       command=shown_command(real), params=params)
        in_use.mark(self._job_folders(params), job_id)      # BUG-91: clean-up leaves a folder a live job works in
        log_path = self.logs_dir / f"{job_id}.log"
        spec = {"cwd": str(cwd), "env": dict(env or {}), "after": after, "argv": real}
        shown = shown_command(real)
        # kept in the database so a restart queues it again; a secret value is never kept (masked: the job
        # must then be started again after a restart)
        secret_env = {k for k in spec["env"] if SECRET_ENV.search(k) and k.upper() not in NOT_SECRET_ENV}
        kept_env = {k: v for k, v in spec["env"].items() if k not in secret_env}
        kept = {**spec, "env": kept_env, "argv": shown, "masked": shown != real or bool(secret_env)}
        if not self.runs_here():
            # queue only (DEP-02): a worker runs it. The database keeps no secret value, only the NAMES of the
            # secrets (and the argv positions that carry one); the worker reads them from its own environment
            # or its git-ignored secrets file.
            self.store.update_job(job_id, log_path=str(log_path),
                                  spec={**kept, "secret_names": sorted(secret_env),
                                        "secret_argv": secret_argv_positions(real)})
            self.store.event("job_queued", f"{kind} job {job_id} is waiting for a worker", app=app,
                             ref={"job": job_id})
            return job_id
        self.store.update_job(job_id, log_path=str(log_path), spec=kept)
        with self._lock:
            self._specs[job_id] = spec
        self._ensure_lane(kind)
        return job_id

    def record_finished(self, kind, *, title, params, started_by, exit_code=0, app=None):
        """A job that ran elsewhere (a tester's machine, DEC-41) recorded as finished DONE here, and its kind's finish
        hooks run on it as for a job this server ran: its results are read, stored and counted the same way."""
        job_id = self.store.create_job(kind, app=app, title=title, params=params, started_by=started_by)
        now = time.time()
        self.store.update_job(job_id, status="DONE", exit_code=int(exit_code), started_at=now, ended_at=now)
        self._finish(job_id)
        return job_id

    def _job_folders(self, params):
        return in_use.job_folders(params, self.resolve_hook or Path)

    def _release(self, job_id):
        """The job has ended (or never ran): its in-use markers go."""
        job = self.store.get_job(job_id) or {}
        in_use.clear(self._job_folders(job.get("params")), job_id)

    def cancel(self, job_id):
        job = self.store.get_job(job_id)
        if not job or job["status"] not in ("QUEUED", "RUNNING"):
            return False
        with self._lock:
            self._cancelled.add(job_id)
            proc = self._procs.get(job_id)
        if proc is not None:
            _kill_tree(proc.pid)
        else:
            self.store.update_job(job_id, status="CANCELLED", ended_at=time.time())
            self._release(job_id)
            with self._lock:
                self._specs.pop(job_id, None)        # never started: nothing of it kept (BUG-27)
        return True

    # ---------------- lane worker ----------------

    def _next_job(self, lane):
        if self._paused:
            return None
        jobs = [j for j in self.store.active_jobs() if LANES.get(j["kind"], DEFAULT_LANE) == lane]
        busy = [j for j in jobs if j["status"] == "RUNNING" or j["id"] in self._picked]
        if len(busy) >= self._width(lane):
            return None                         # lane busy
        ids = {j["id"] for j in busy}
        for job in jobs:
            if job["id"] in ids or job["id"] in self._cancelled:
                continue
            if job["id"] in self._specs:
                after = self._specs[job["id"]].get("after")
                if after and (self.store.get_job(after) or {}).get("status") in ("QUEUED", "RUNNING"):
                    # waits for that job, also in another lane (a build's Playwright run, lane suite)
                    continue
                if busy and not self._beside(job, busy):
                    continue                    # shares a scenario or data rows with one running: waits
                return job
        return None

    def _width(self, lane):
        """Jobs the lane runs at once: 1 unless width_hook says more (a broken setting: 1)."""
        if self.width_hook is None:
            return 1
        try:
            return max(1, int(self.width_hook(lane) or 1))
        except Exception:
            return 1

    def _beside(self, job, busy):
        if self.beside_hook is None:
            return False
        try:
            return bool(self.beside_hook(job, busy))
        except Exception:                # a broken hook: one at a time
            return False

    def _limit(self):
        if self.limit_hook is None:
            return 0
        try:
            return max(0, int(self.limit_hook() or 0))
        except Exception:                # a broken setting: the safe value
            return 1

    def _max_seconds(self, kind):
        if self.timeout_hook is None or LANES.get(kind, DEFAULT_LANE) in UNLIMITED_LANES:
            return 0
        try:
            return max(0, int(self.timeout_hook(kind) or 0))
        except Exception:                # a broken setting: no limit rather than a killed job
            return 0

    def _quiet_seconds(self, kind):
        """Seconds a job's log may stay unchanged before the job is stopped; 0: no limit (BUG-128)."""
        if self.quiet_hook is None or LANES.get(kind, DEFAULT_LANE) in UNLIMITED_LANES:
            return 0
        try:
            return max(0, int(self.quiet_hook() or 0))
        except Exception:
            return 0

    def _may_start(self, job, lane):
        """Room under the server-wide limit, and no older job of another lane waiting for it."""
        if lane in UNLIMITED_LANES or lane in self._picked.values():
            return True                         # the lane already holds its place (GAP-55)
        limit = self._limit()
        if not limit:
            return True
        if self._shared_running >= limit:
            return False
        for other in self._threads:
            if other == lane or other in UNLIMITED_LANES or other in self._lane_trouble:
                continue                        # a lane that cannot go on holds no other lane (NEW-315)
            waiting = self._next_job(other)
            if waiting is not None and (waiting.get("created_at") or 0) < (job.get("created_at") or 0):
                return False
        return True

    def _lane_loop(self, lane):
        """The lane's thread: picks its next job and runs it, until stop(). It never ends on an error (NEW-315): an
        error reading the next job is tried again after a growing pause (up to LANE_RETRY_MAX_SECONDS, cut short by
        stop()); an error running a job ends that job only (_run_in_lane), also when its own thread cannot start.
        While it retries, the health check names it (stuck_lanes) and the other lanes do not wait for it (_may_start);
        its first look that works ends the spell (_pick)."""
        while True:
            try:
                picked = self._pick(lane)
            except Exception as exc:            # noqa: BLE001 - a database error never ends the lane
                said = error_words(exc)
                with self._lock:
                    since, _, tries = self._lane_trouble.get(lane, (time.time(), "", 0))
                    tries += 1
                    self._lane_trouble[lane] = (since, said, tries)
                if tries == 1:                   # told once per spell of errors, not once per try
                    LOG.warning("job lane %s could not go on to its next job (%s); trying again", lane, said)
                if not self._lane_pause(min(LANE_RETRY_MAX_SECONDS, POLL_SECONDS * 2 ** min(tries, 10))):
                    return
                continue
            if picked is None:                  # stop()
                return
            job, wide = picked
            if not wide:
                self._run_in_lane(job, lane)
                continue
            t = threading.Thread(target=self._run_in_lane, args=(job, lane), daemon=True,
                                 name=f"lane-{lane}-{job['id']}")
            with self._lock:                    # started under the lock: stop() never sees it unstarted
                try:
                    t.start()
                    self._job_threads.add(t)
                    failed = None
                except Exception as exc:         # noqa: BLE001 - no thread for it ("can't start new thread")
                    failed = exc
            if failed is not None:
                self._run_in_lane(job, lane, failed_start=failed)    # that job ends, the lane goes on

    def _pick(self, lane):
        """(the lane's next job, whether the lane runs jobs side by side), once one may start; None after stop().
        Each look first writes the end of the lane's jobs a platform error ended (_settle): one left RUNNING holds its
        lane, and only its lane (NEW-315)."""
        while True:
            self._settle(lane)
            with self._lock:
                if self._stopping:              # checked before touching the store again
                    return None
                job = self._next_job(lane)
                if self._lane_trouble.pop(lane, None) is not None:     # a look that works ends a spell of errors
                    LOG.warning("job lane %s goes on to its jobs again", lane)
                if job is not None and self._may_start(job, lane):
                    # one place of the server-wide limit per lane, taken by its first job (GAP-55)
                    shared = lane not in UNLIMITED_LANES and lane not in self._picked.values()
                    if shared:
                        self._shared_running += 1
                    self._picked[job["id"]] = lane
                    self._launching.add(job["id"])
                    return job, self._width(lane) > 1
                self._wake.wait(POLL_SECONDS)

    def _lane_pause(self, seconds):
        """Waits `seconds` (stop() cuts it short); False once the runner is stopping."""
        deadline = time.time() + seconds
        with self._lock:
            while not self._stopping and time.time() < deadline:
                self._wake.wait(max(0.0, deadline - time.time()))
            return not self._stopping

    def _run_in_lane(self, job, lane, failed_start=None):
        """Runs a picked job and frees its places in the lane. failed_start: the error that kept the thread a wide
        lane made for the job from starting; the job then ends as on any other error (NEW-315)."""
        way = _JOB_WAY.way = Way()          # one budget for the job's start, progress looks and finish hooks
        with self._lock:
            spec = dict(self._specs.get(job["id"]) or {})      # its secret values, for the note of an error
        try:
            if failed_start is not None:
                raise failed_start
            way()                           # between jobs: a request being answered goes first (NEW-218)
            self._run(job)
        except Exception as exc:            # noqa: BLE001 - one job's error never ends its lane (NEW-315)
            self._broken(job, exc, spec, lane)
        finally:
            _JOB_WAY.way = None
            with self._lock:
                self._picked.pop(job["id"], None)
                if lane not in UNLIMITED_LANES and lane not in self._picked.values():
                    self._shared_running -= 1           # the lane's last job: its place is free
                self._job_threads.discard(threading.current_thread())
                self._wake.notify_all()

    def _run(self, job):
        with self._lock:
            self._starting.add(job["id"])
        try:
            self._start_and_wait(job)
        finally:
            with self._lock:
                self._starting.discard(job["id"])
                self._launching.discard(job["id"])
                self._wake.notify_all()
            self._forget(job["id"])

    def _broken(self, job, exc, spec, lane):
        """An error of the platform while it started, watched or ended the job (NEW-315): the job is never started
        again (its spec goes first), its process is stopped if it still runs, and it ends FAILED with the reason, or
        CANCELLED when it was cancelled. When the store cannot take that now, its lane writes it before it reads its
        next job (_settle), so the job never holds its lane as RUNNING; the other lanes go on."""
        job_id = job["id"]
        with self._lock:
            self._specs.pop(job_id, None)
            proc = self._procs.pop(job_id, None)
            self._launching.discard(job_id)     # pause() no longer waits for it
            self._starting.discard(job_id)
            self._wake.notify_all()
        if proc is not None and proc.poll() is None:
            _kill_tree(proc.pid)
            try:
                proc.wait(timeout=KILL_GRACE_SECONDS + 5)
            except Exception:                    # noqa: BLE001 - stopped as far as it can be
                pass
        said = error_words(exc, spec.get("env"), spec.get("argv"))
        LOG.error("job %s (%s) ended by a platform error: %s", job_id, job.get("kind"), said)
        with self._lock:
            self._unsettled[job_id] = (lane, f"stopped: the platform hit an error while it ran this job ({said})")
        try:
            self._settle(lane)
        except Exception:                        # noqa: BLE001 - written later, before the lane's next job
            pass

    def _settle(self, lane):
        """Writes the end of each of the lane's jobs a platform error ended (_broken) that is still QUEUED or RUNNING
        in the store, frees its folders and runs its finish hooks; raises when the store still cannot take it (the
        lane then pauses, tries again and is named by the health check). Only its own lane settles a job, so a job
        whose end cannot be written holds no other lane, and its end is written and told once."""
        while True:
            with self._lock:
                job_id = next((j for j, (owner, _) in self._unsettled.items() if owner == lane), None)
                if job_id is None:
                    return
                _, note = self._unsettled.pop(job_id)
                status = "CANCELLED" if job_id in self._cancelled else "FAILED"
            try:
                now = self.store.get_job(job_id) or {}
                if now.get("status") not in ("QUEUED", "RUNNING"):
                    self._release(job_id)               # it had ended (or its row is gone): nothing to write
                    continue
                summary = now.get("summary") if isinstance(now.get("summary"), dict) else {}
                self.store.update_job(job_id, status=status, ended_at=time.time(), summary={**summary, "note": note})
            except Exception:
                with self._lock:
                    self._unsettled.setdefault(job_id, (lane, note))
                raise
            try:
                self._release(job_id)                   # its folders: also a job whose thread never started
            except Exception as exc:             # noqa: BLE001 - its end is written; its end is still told
                LOG.warning("job %s: its folders could not be marked free (%s)", job_id, error_words(exc))
            if status == "FAILED":
                try:
                    self.store.event("job_error", f"{now.get('kind')} job {job_id} {note}", app=now.get("app"),
                                     severity="error", ref={"job": job_id})
                except Exception:                # noqa: BLE001 - the job's own note says it; its end still runs
                    pass
            self._finish(job_id)

    def _forget(self, job_id):
        """A job that ended leaves nothing in memory (BUG-27): its spec, and cancel marks of jobs no longer
        queued or running. The mark of a job a lane is starting stays until that lane is done with it (BUG-50):
        cancel() has already recorded it CANCELLED, so it is no longer active, yet its lane still has to see it."""
        self._release(job_id)                # also a job cancelled or skipped before it ran
        active = {j["id"] for j in self.store.active_jobs()}
        with self._lock:
            self._specs.pop(job_id, None)
            self._cancelled &= active | self._starting

    def _start_and_wait(self, job):
        job_id = job["id"]
        with self._lock:
            spec = self._specs.get(job_id)
            cancelled = job_id in self._cancelled
        # What the store holds now, not what the lane read when it picked the job: a job cancelled (or ended
        # elsewhere) since then is never started (BUG-24, BUG-50); nor is one whose spec was dropped by cancel().
        now = self.store.get_job(job_id) or {}
        if cancelled or spec is None or now.get("status") != "QUEUED":
            if now.get("status") in ("QUEUED", "RUNNING"):
                self.store.update_job(job_id, status="CANCELLED", ended_at=time.time())
            return
        if spec.get("after"):
            before = self.store.get_job(spec["after"]) or {}
            if before.get("status") != "DONE" and not runs_partial(job, before):
                # Nothing ran, so no finish hooks (nothing to ingest).
                self.store.update_job(job_id, status="CANCELLED", ended_at=time.time(), summary={
                    "note": f"not started: job {spec['after']} ended {before.get('status') or 'missing'}"})
                return
            if repeats_discovery(job, before):
                self.store.update_job(job_id, status="CANCELLED", ended_at=time.time(), summary={
                    "note": f"not started: the discovery run {spec['after']} already ran these tests and they "
                            f"passed; its results are the run's. A second run would repeat what the tests "
                            f"change in the application (an order placed, an application submitted)."})
                return
        if self.disk_hook is not None:
            try:
                full = self.disk_hook()
            except Exception:            # a broken check never blocks a job
                full = None
            if full:
                with open(job["log_path"], "ab") as note:
                    note.write(f"[platform] not started: {full}\n".encode("utf-8"))
                self.store.update_job(job_id, status="FAILED", ended_at=time.time(),
                                      summary={"note": f"not started: {full}"})
                self.store.event("job_refused", f"{job['kind']} job {job_id} was not started: {full}",
                                 app=job.get("app"), severity="error", ref={"job": job_id})
                self._finish(job_id)
                return
        allowed = set()
        if self.secret_hook:
            from qeip.auth import PROJECT
            mark = PROJECT.set(job.get("project"))          # the job's project's settings
            try:
                allowed = set(self.secret_hook(job) or ())
            except Exception:            # a broken hook withholds every secret-looking variable
                allowed = set()
            finally:
                PROJECT.reset(mark)
        env, withheld = job_environment(dict(os.environ), allowed)
        if withheld:
            with self._lock:
                self._withheld[job_id] = list(withheld)
        env.update(spec.get("env", {}))
        env.setdefault("PYTHONUNBUFFERED", "1")
        if job["kind"] == "build":
            env["QE_QUOTA_FILE"] = str(self.quota_file(job_id))     # a build reads it at each stage boundary (GAP-68)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        browsers = browsers_path()
        if browsers:
            # The Browser library's own copy of the browsers sits under .venv in a path longer than Windows'
            # 260 characters, which Node cannot start (spawn ENOENT); the shared cache has the same builds.
            env.setdefault("PLAYWRIGHT_BROWSERS_PATH", browsers)
        log_path = Path(job["log_path"])
        started = time.time()
        argv = spec.get("argv") or job["command"]
        # SEC-71: what the job prints reaches its log with every known secret value masked: the job's own
        # secret-looking variables, the server's (withheld or not) and secret --variable values
        mask = OutputMask(secret_values({**os.environ, **env}, argv))
        log = open(log_path, "ab")
        pump = None
        try:
            log.write(mask(f"$ {' '.join(job['command'])}\n".encode("utf-8")))     # NEW-46: the command line too
            if withheld:
                log.write(f"[platform] secret-looking variables withheld from this job: {', '.join(withheld)} "
                          f"(a project allows names in Project settings > Jobs > Secret names)\n".encode("utf-8"))
            log.flush()
            try:
                proc = subprocess.Popen(argv, cwd=spec.get("cwd"), env=env,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, **_popen_kwargs())
            except OSError as exc:
                log.write(mask(f"could not start: {exc}\n".encode("utf-8")))
                self.store.update_job(job_id, status="FAILED", started_at=started,
                                      ended_at=time.time())
                self._finish(job_id)
                return
            try:
                cap = max(0, int(self.log_cap_hook() or 0)) if self.log_cap_hook else 0
            except Exception:
                cap = 0
            pump = threading.Thread(target=copy_masked, args=(proc.stdout, log, mask, cap), daemon=True,
                                    name=f"job-output-{job_id}")
            pump.start()
            with self._lock:
                self._procs[job_id] = proc
                cancelled = job_id in self._cancelled
            self.store.update_job(job_id, status="RUNNING", started_at=started, pid=proc.pid)
            with self._lock:
                self._launching.discard(job_id)
                self._wake.notify_all()
            if cancelled:                   # cancelled between the last check and the start (BUG-24)
                _kill_tree(proc.pid)
            limit = self._max_seconds(job["kind"])
            quiet = self._quiet_seconds(job["kind"])
            ticking = bool(self.progress_hook) and job["kind"] == "build"
            timed_out, why = False, ""
            last_size, last_change, last_tick = -1, time.time(), 0.0
            while True:
                try:
                    code = proc.wait(timeout=1.0 if (limit or quiet or ticking) else None)
                    break
                except subprocess.TimeoutExpired:
                    now = time.time()
                    if ticking and now - last_tick >= PROGRESS_SECONDS:
                        last_tick = now
                        _job_way()()                 # a request being answered goes first (NEW-218)
                        try:
                            self.progress_hook(job)
                        except Exception:        # a broken check never stops a build
                            pass
                    if limit and now - started >= limit:
                        why = f"it ran longer than its limit of {limit // 60} min"
                    elif quiet:
                        try:
                            size = log_path.stat().st_size
                            if cap and size >= cap:           # a full log does not grow: the job is not quiet (GAP-106)
                                size = last_size + 1
                        except OSError:
                            size = last_size
                        if size != last_size:
                            last_size, last_change = size, now
                        elif now - last_change >= quiet:
                            why = f"its log did not grow for {quiet // 60} min"
                    if why:
                        timed_out = True
                        log.write(mask(f"[platform] stopped: {why} (Settings > Server)\n".encode("utf-8")))
                        log.flush()
                        _kill_tree(proc.pid)
                        code = proc.wait()
                        break
            # the output still in the pipe; a process the job left running that holds the pipe open (a browser)
            # does not hold the job: its output is still copied while it runs
            pump.join(timeout=OUTPUT_DRAIN_SECONDS)
        finally:
            if pump is None or not pump.is_alive():
                log.close()
        with self._lock:
            self._procs.pop(job_id, None)
            cancelled = job_id in self._cancelled
        done = code == 0 or code in DONE_EXIT_CODES.get(job["kind"], ())
        status = "CANCELLED" if cancelled else ("DONE" if done and not timed_out else "FAILED")
        extra = {}
        stopped = None if (cancelled or done or timed_out) else self._stopped_at_limit(job_id, log_path)
        if stopped:
            extra["summary"] = {"note": stopped}
        if timed_out and not cancelled:
            extra["summary"] = {"note": f"stopped: {why}"}
            self.store.event("job_timed_out", f"{job['kind']} job {job_id} was stopped: {why}",
                             app=job.get("app"), severity="error", ref={"job": job_id, "limit_minutes": limit // 60})
        self.store.update_job(job_id, status=status, exit_code=code, ended_at=time.time(), **extra)
        self._finish(job_id)

    def _stopped_at_limit(self, job_id, log_path):
        """DEC-33: the reason (plain words) when a build that failed was stopped by the project's monthly model limit:
        the platform had written the limit to the build's quota file and the build said it stopped at a stage
        boundary. The log gets a plain line too; the build is FAILED and 'build again from this step' resumes it."""
        try:
            reason = self.quota_file(job_id).read_text(encoding="utf-8").strip()
            said = "[quota]" in Path(log_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        if not reason or not said:
            return None
        text = "stopped: the monthly model limit was reached"
        try:
            with open(log_path, "ab") as note:
                note.write(f"[platform] {text} ({reason})\n".encode("utf-8"))
        except OSError:
            pass
        return text

    def quota_file(self, job_id):
        """The file a build reads at each stage boundary: the platform writes the reason into it while the project
        is past its monthly limit and removes it when it is not (GAP-68); it is removed when the job ends."""
        return self.logs_dir / f"{job_id}.quota"

    def finishing(self, job_id):
        """Whether the job's process has ended but its results are not in yet: the finish hooks run here, or a worker
        ended it and the hooks have not run (NEW-110). Its end is not told, and its page not drawn, before they have."""
        if job_id in self._finishing:
            return True
        job = self.store.get_job(job_id) or {}
        return bool(job.get("finish_pending"))

    def _finish(self, job_id):
        self._finishing.add(job_id)
        try:
            self._finish_hooks(job_id)
        finally:
            self._finishing.discard(job_id)
            self.store.changes.bump()            # wakes the live stream: the end is told now, with its results in

    def _finish_hooks(self, job_id):
        self._release(job_id)
        try:
            self.quota_file(job_id).unlink()
        except OSError:
            pass
        job = self.store.get_job(job_id)
        if not job:                          # its row is gone (a restore replaced the database, BUG-125)
            return
        from qeip.auth import PROJECT        # the hooks read the job's project's settings and framework
        mark = PROJECT.set(job.get("project"))
        way = _job_way()                     # the job's own Way in a lane; a fresh one from the finish watch
        try:
            for hook in self._hooks.get(job["kind"], []):
                way()                        # between finish hooks: a request being answered goes first (NEW-218)
                try:
                    hook(job)
                except Exception as exc:              # a broken ingestor must not stop the lane
                    self.store.event("ingest_failed", f"{hook.__name__}: {exc}", app=job.get("app"),
                                     severity="error", ref={"job": job_id})
        finally:
            PROJECT.reset(mark)
        with self._lock:
            names = self._withheld.pop(job_id, None)
        if names:                    # the names only, never a value: the job summary says what was held back (GAP-102)
            now = self.store.get_job(job_id) or {}
            summary = now.get("summary") if isinstance(now.get("summary"), dict) else {}
            self.store.update_job(job_id, summary={**summary, "withheld_secret_names": names})
        self.store.event("job_finished", f"{job['kind']} {job['status']}", app=job.get("app"),
                         severity="info" if job["status"] == "DONE" else "warn",
                         ref={"job": job_id, "exit_code": job.get("exit_code")})

    # ---------------- logs ----------------

    def tail(self, job_id, max_bytes=TAIL_BYTES):
        job = self.store.get_job(job_id)
        if not job or not job.get("log_path"):
            return ""
        path = Path(job["log_path"])
        if not path.exists():
            return ""
        size = path.stat().st_size
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
            data = f.read()
        return data.decode("utf-8", errors="replace")


def _job_way():
    """The Way of the job this thread runs (one budget per job), else a new one: a job finished from the finish
    watch or after a restart (NEW-218). Calling the result gives way once."""
    return getattr(_JOB_WAY, "way", None) or Way()


def browsers_path():
    """Playwright's shared browser cache (%LOCALAPPDATA%\\ms-playwright on Windows) when it exists."""
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return None
    base = os.environ.get("LOCALAPPDATA") if IS_WINDOWS else os.path.expanduser("~/.cache")
    path = Path(base or "") / "ms-playwright"
    return str(path) if base and path.is_dir() else None


def python_exe(repo_root):
    """The project venv's python (AGENTS.md: never the global python)."""
    venv = Path(repo_root) / ".venv" / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
    return str(venv) if venv.exists() else sys.executable
