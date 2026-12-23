"""
Worker mode (DEP-02): a process that runs the jobs a portal only queues.

The portal is set to queue only (Platform settings > Server > "This server runs the jobs" off, jobs.run_here false);
it keeps each job's whole spec (folder, command, environment) in the database. A worker, started with

    python -m qeip worker [--data DIR] [--id NAME] [--lease SECONDS] [--once]

opens the same data folder (or, once the database is a server's, the same database), and in a loop:

  1. puts back in the queue any running job whose worker's lease ran out (the worker died or lost the database),
  2. claims the oldest queued job it may run, atomically: one transaction, so two workers never get one job; the
     claim is a lease (claimed_by, lease_until) the worker renews with a heartbeat every third of the lease,
  3. runs it in its own folder (<data>/work/<job id>, also QE_JOB_DIR), its output masked and written to the job's
     log, the same log the portal's screens tail,
  4. reports the end (status, exit code); the portal then runs the finish hooks (ingest of results) once.

A heartbeat that finds the job no longer the worker's (lease lost and re-queued, taken by another worker, or
cancelled in the portal) stops the process tree and reports nothing: whoever holds the job now owns its result.

Rules kept from the portal's own runner: a lane runs one job at a time (build and run share agent/output), the whole
server runs at most server.max_running_jobs jobs (counted across all workers), a job that waits for another
(after) waits, and one whose predecessor failed is not started. Not kept: lanes wider than one (scenario jobs run
one at a time), per-kind time limits (jobs.max_minutes applies to all), the progress hook of a running build.

A worker needs the pipeline's files where the job's folder is (the repository), the job's log folder shared with the
portal, and its own environment for secret-looking variables (--secret-names lists the ones jobs may read).
A worker refuses to start while the portal runs jobs itself (jobs.run_here true): the portal and a worker would race.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from qeip import jobs as jobs_mod

DEFAULT_LEASE_S = 30.0
DEFAULT_POLL_S = 2.0


class _NoSettings:
    def get(self, key):
        return None


class WorkerError(RuntimeError):
    pass


def default_id():
    return f"{socket.gethostname()}-{os.getpid()}"


class Worker:
    def __init__(self, store, paths, settings=None, worker_id=None, lease_s=DEFAULT_LEASE_S, poll_s=DEFAULT_POLL_S,
                 secret_names=(), clock=time.time):
        self.store, self.paths, self.settings = store, paths, settings
        self.id = worker_id or default_id()
        self.lease_s, self.poll_s = float(lease_s), float(poll_s)
        self.secret_names = set(secret_names)
        self.clock = clock
        self.stop_event = threading.Event()

    # ---------------- settings read live ----------------

    def _setting(self, key, default=None):
        try:
            value = self.settings.get(key) if self.settings else None
        except Exception:                 # noqa: BLE001 - a broken settings file: the defaults
            value = None
        return default if value is None else value

    def check_selfheal(self):
        """Self-healing is required (NEW-83): a worker that cannot find it stops at start with the portal's own
        message (the one helper, selfheal_loading.locate)."""
        from qeip.frameworks import selfheal_loading
        loading = selfheal_loading()
        folder, why = loading.locate((self.settings.get("selfheal.folder") if self.settings else None),
                                     self.paths.resolve)
        if why:
            raise WorkerError(why)
        loading.export_folder(folder)

    def check_may_run(self):
        if jobs_mod.run_here_configured(self.settings or _NoSettings()):
            raise WorkerError("this VALIQE runs its jobs itself (jobs.run_here is on): a worker would race it for "
                              "the same jobs. Turn 'This server runs the jobs' off in Platform settings > Server "
                              "first, then start the worker")

    # ---------------- claiming ----------------

    def accept(self, job, running):
        """May this worker start the queued job beside the running ones (all workers' and the portal's)."""
        lane = jobs_mod.LANES.get(job["kind"], jobs_mod.DEFAULT_LANE)
        lanes = {jobs_mod.LANES.get(j["kind"], jobs_mod.DEFAULT_LANE) for j in running}
        if lane in lanes and lane not in jobs_mod.UNLIMITED_LANES:
            return False                              # a lane runs one job at a time
        limit = int(self._setting("server.max_running_jobs", 1) or 0)
        counted = {x for x in lanes if x not in jobs_mod.UNLIMITED_LANES}
        if limit and lane not in jobs_mod.UNLIMITED_LANES and len(counted) >= limit:
            return False                              # the whole server's places are taken
        after = (job.get("spec") or {}).get("after")
        if after and (self.store.get_job(after) or {}).get("status") in ("QUEUED", "RUNNING"):
            return False                              # waits for that job
        return True

    def claim(self):
        self.store.requeue_expired(self.clock())
        return self.store.claim_job(self.id, self.lease_s, accept=self.accept, now=self.clock())

    # ---------------- running one job ----------------

    def _skipped(self, job):
        """The note when the job is not to start (its predecessor did not end DONE, or already ran its tests), else
        None: the portal's own rules (jobs.py _start_and_wait)."""
        after = (job.get("spec") or {}).get("after")
        if not after:
            return None
        before = self.store.get_job(after) or {}
        if before.get("status") != "DONE" and not jobs_mod.runs_partial(job, before):
            return f"not started: job {after} ended {before.get('status') or 'missing'}"
        if jobs_mod.repeats_discovery(job, before):
            return f"not started: the discovery run {after} already ran these tests and they passed"
        return None

    def _secret(self, name):
        """A secret the portal named but never stored: this worker's own environment, else its git-ignored
        <data>/worker.secrets.json ({"NAME": "value"}). None when it has neither."""
        for key, value in os.environ.items():
            if key.upper() == name.upper() and value:
                return value
        try:
            data = json.loads((Path(self.paths.data) / "worker.secrets.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        value = data.get(name) if isinstance(data, dict) else None
        return value if isinstance(value, str) and value else None

    def run_job(self, job):
        """Runs a claimed job to its end and reports it. Returns its status, or None when the lease was lost."""
        job_id, spec = job["id"], job["spec"]
        note = self._skipped(job)
        if note:
            self.store.finish_claimed(job_id, self.id, "CANCELLED", None, self.clock(), summary={"note": note})
            return "CANCELLED"
        folder = Path(self.paths.data) / "work" / job_id           # the job's own folder
        folder.mkdir(parents=True, exist_ok=True)
        env, withheld = jobs_mod.job_environment(dict(os.environ), self.secret_names)
        env.update(spec.get("env") or {})
        extra, argv, missing = jobs_mod.fill_secrets(spec, self._secret)
        env.update(extra)
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env["QE_JOB_DIR"] = str(folder)
        env["QE_JOB_ID"] = job_id
        argv = argv or job["command"]
        mask = jobs_mod.OutputMask(jobs_mod.secret_values({**os.environ, **env}, argv))
        log_path = Path(job["log_path"] or folder / "job.log")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log = open(log_path, "ab")
        log.write(mask(f"[worker {self.id}] $ {' '.join(job['command'] or [])}\n".encode("utf-8")))     # NEW-46
        if missing:
            log.write(f"[worker {self.id}] not started: this worker has no value for the secret(s) "
                      f"{', '.join(missing)} (set them in its environment or {Path(self.paths.data) / 'worker.secrets.json'}\n"
                      .encode("utf-8"))
            log.close()
            self.store.finish_claimed(job_id, self.id, "FAILED", None, self.clock(),
                                      summary={"note": "missing secret(s) on the worker: " + ", ".join(missing)})
            return "FAILED"
        if withheld:
            log.write(f"[worker {self.id}] secret-looking variables withheld: {', '.join(withheld)}\n".encode("utf-8"))
        log.flush()
        try:
            proc = subprocess.Popen(argv, cwd=spec.get("cwd"), env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **jobs_mod._popen_kwargs())
        except OSError as exc:
            log.write(mask(f"could not start: {exc}\n".encode("utf-8")))
            log.close()
            self.store.finish_claimed(job_id, self.id, "FAILED", None, self.clock())
            return "FAILED"
        cap = max(0, int(self._setting("jobs.max_log_mb", 0) or 0)) * 1024 * 1024
        pump = threading.Thread(target=jobs_mod.copy_masked, args=(proc.stdout, log, mask, cap), daemon=True)
        pump.start()
        limit = max(0, int(self._setting("jobs.max_minutes", 0) or 0)) * 60
        started, lost, why = self.clock(), False, ""
        next_beat = started + self.lease_s / 3
        while True:
            try:
                code = proc.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                now = self.clock()
                if now >= next_beat:
                    next_beat = now + self.lease_s / 3
                    if not self.store.heartbeat(job_id, self.id, self.lease_s, now):
                        lost = True
                        jobs_mod._kill_tree(proc.pid)
                        code = proc.wait()
                        break
                if limit and now - started >= limit and not why:
                    why = f"it ran longer than its limit of {limit // 60} min"
                    log.write(mask(f"[worker {self.id}] stopped: {why}\n".encode("utf-8")))
                    jobs_mod._kill_tree(proc.pid)
        pump.join(timeout=jobs_mod.OUTPUT_DRAIN_SECONDS)
        if lost:
            return None                     # re-queued or cancelled: whoever holds the job reports its end
        done = code == 0 or code in jobs_mod.DONE_EXIT_CODES.get(job["kind"], ())
        status = "DONE" if done and not why else "FAILED"
        self.store.finish_claimed(job_id, self.id, status, code, self.clock(),
                                  summary={"note": f"stopped: {why}"} if why else None)
        return status

    def run_once(self):
        """Claims and runs one job; its id, or None when nothing was to be taken."""
        job = self.claim()
        if job is None:
            return None
        self.run_job(job)
        return job["id"]

    def run_forever(self):
        self.check_may_run()
        print(f"worker {self.id}: waiting for jobs ({self.store.path if getattr(self.store, 'file_based', True) else 'the database server'})", flush=True)
        while not self.stop_event.is_set():
            try:
                took = self.run_once()
            except WorkerError:
                raise
            except Exception as exc:         # noqa: BLE001 - one bad job or a busy database never ends the worker
                print(f"worker {self.id}: {exc}", file=sys.stderr, flush=True)
                took = None
            if took is None:
                self.stop_event.wait(self.poll_s)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m qeip worker",
                                     description="BayOne VALIQE worker: runs the jobs a portal queues")
    parser.add_argument("--data", default=None, help="data folder (default agent/intelligence/data)")
    parser.add_argument("--id", default=None, help="this worker's name (default host-pid)")
    parser.add_argument("--lease", type=float, default=DEFAULT_LEASE_S, help="seconds a claim holds without a heartbeat")
    parser.add_argument("--poll", type=float, default=DEFAULT_POLL_S, help="seconds between looks at the queue")
    parser.add_argument("--secret-names", default="", help="comma separated secret-looking variable names jobs may read")
    parser.add_argument("--once", action="store_true", help="run at most one job, then end")
    args = parser.parse_args(argv)
    from qeip.config import Paths, Settings
    from qeip import database
    from qeip.store import SchemaOlder
    paths = Paths.discover(data_dir=args.data)
    try:
        store = database.open_store(paths)
    except (SchemaOlder, database.DatabaseError) as exc:
        sys.exit(f"worker stopped: {exc}")
    worker = Worker(store, paths, Settings(paths, store), args.id, args.lease, args.poll,
                    [n.strip() for n in args.secret_names.split(",") if n.strip()])
    try:
        worker.check_selfheal()                  # NEW-83: required, as for the portal (one helper, one message)
        worker.check_may_run()
        if args.once:
            worker.run_once()
        else:
            worker.run_forever()
    except WorkerError as exc:
        sys.exit(f"worker stopped: {exc}")
    except KeyboardInterrupt:
        pass
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
