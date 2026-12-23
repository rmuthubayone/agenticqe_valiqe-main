"""
Service health (GAP-104): what a monitor or an administrator needs to tell a healthy server from one that only
answers. /api/health stays the open "up" status (no detail, no sign-in). /api/health/detail (platform
administrators) runs these checks and says OK, WARN or FAIL for each:

    database     a read and a write
    location     the data folder is on a local disk, not a network share or a cloud-synced folder (ARC-76)
    runner       the job runner's lane threads are alive (one found stopped is started again), jobs not paused
    scheduler    the scheduler thread is alive (SKIP when the server runs without background threads)
    disk         free space on the data folder's disk against backup.min_free_mb (and a 1 GB floor)
    housekeeping the last clean-up ran within two days
    model        the local model server (Ollama) answers (WARN, not FAIL: only builds need it)
    paths        the folders the settings, frameworks, projects and crawl configs point at exist (a count only)
    claude       the Claude Code command is found, or an API key is set and allowed; only looked for, Claude is never
                 called (no tokens): OK or MISSING (MISSING is degraded, not down: only some steps need Claude)

No secret, path or setting value is in the answer; the overall status is "ok", "degraded" (a WARN) or "down"
(a FAIL: the route answers 503 so a monitor sees it without reading the body).
"""

import os
import threading
import shutil
import time

from pathlib import Path

from qeip.config import read_json
from qeip.readiness import ollama_status

DAY = 86400


def _check(cid, name, status, detail):
    return {"id": cid, "name": name, "status": status, "detail": detail}


def _database(p):
    try:
        p.store.schema_version()
        p.store.meta_set("health_probe", int(time.time()))
        return _check("database", "Database", "OK", "read and write work")
    except Exception as exc:                         # noqa: BLE001 - reported
        return _check("database", "Database", "FAIL", f"{type(exc).__name__}: {exc}")


def _runner(p):
    runner = p.runner
    try:
        revived = runner.revive_lanes()              # a lane thread found stopped is started again (NEW-315)
    except Exception:                                # noqa: BLE001 - it could not be: reported as stopped below
        revived = []
    lanes = dict(runner._threads)
    dead = sorted(n for n, t in lanes.items() if not t.is_alive())
    if dead:
        return _check("runner", "Job runner", "FAIL", f"lane thread stopped: {', '.join(dead)}")
    if getattr(runner, "_stopping", False):
        return _check("runner", "Job runner", "FAIL", "stopping")
    stuck = runner.stuck_lanes()                     # alive, yet retrying an error before their next job (NEW-315)
    if stuck:
        return _check("runner", "Job runner", "FAIL", "; ".join(
            f"lane {lane} cannot go on to its next job (trying again for {secs} s): {said}"
            for lane, (secs, said) in sorted(stuck.items())))
    if getattr(runner, "_draining", False):
        running = sum(1 for j in p.store.active_jobs() if j["status"] == "RUNNING")
        return _check("runner", "Job runner", "WARN", f"maintenance mode: no job starts; {running} still running"
                      + (" (safe to stop)" if not running else ""))
    if getattr(runner, "_paused", False):
        return _check("runner", "Job runner", "WARN", "paused (a restore is running): no job starts")
    return _check("runner", "Job runner", "OK", f"{len(lanes)} lane(s) alive"
                  + (f"; started again: {', '.join(revived)}" if revived else ""))


def _scheduler(p):
    thread = getattr(p.scheduler, "thread", None)
    if thread is None:
        return _check("scheduler", "Scheduler", "SKIP", "not started (no background threads)")
    if not thread.is_alive():
        return _check("scheduler", "Scheduler", "FAIL", "its thread has stopped: schedules do not fire")
    return _check("scheduler", "Scheduler", "OK", "running")


def _disk(p):
    try:
        free = shutil.disk_usage(p.paths.data).free
    except OSError as exc:
        return _check("disk", "Free disk space", "WARN", f"not readable: {exc.strerror or exc}")
    need = int(p.settings.get("backup.min_free_mb") or 0) * 1024 * 1024
    mb = free // (1024 * 1024)
    status = "FAIL" if free < max(need, 100 * 1024 * 1024) else ("WARN" if free < max(2 * need, 1024 ** 3) else "OK")
    return _check("disk", "Free disk space", status, f"{mb} MB free")


def _housekeeping(p):
    last = read_json(p.paths.data / p.housekeeping.LAST_FILE) or {}
    at = last.get("at")
    if not at:
        return _check("housekeeping", "Clean-up", "WARN", "has not run yet")
    age = (time.time() - at) / DAY
    return _check("housekeeping", "Clean-up", "OK" if age <= 2 else "WARN", f"last ran {age:.1f} day(s) ago")


def _model(p):
    try:
        status = ollama_status(p.agent_cfg.effective("planner").get("OLLAMA_URL"))
    except Exception as exc:                         # noqa: BLE001
        return _check("model", "Local model", "WARN", f"not checked: {type(exc).__name__}")
    if not status["reachable"]:
        return _check("model", "Local model", "WARN", "the local model server does not answer")
    return _check("model", "Local model", "OK", f"answers, {len(status['installed'])} model(s) installed")


def _claude(p):
    try:
        info = p.model_routing.describe().get("claude")
    except Exception as exc:                         # noqa: BLE001
        return _check("claude", "Claude", "MISSING", f"not checked: {type(exc).__name__}")
    if not info:
        return _check("claude", "Claude", "MISSING", "the model settings could not be read")
    if info.get("found"):
        return _check("claude", "Claude", "OK", "the Claude Code command is installed (not called)")
    if info.get("use_api_key") and info.get("api_key_set"):
        return _check("claude", "Claude", "OK", "an API key is configured (not called)")
    return _check("claude", "Claude", "MISSING", "the Claude Code command was not found and no API key is configured")


def _paths(p):
    from qeip import path_check
    try:
        gone = path_check.missing(p)
    except Exception as exc:                         # noqa: BLE001
        return _check("paths", "Folders in the settings", "WARN", f"not checked: {type(exc).__name__}")
    if gone:
        return _check("paths", "Folders in the settings", "WARN",
                      f"{len(gone)} folder(s) the settings point at do not exist here (after a restore on another "
                      "machine?): GET /api/paths/check lists them")
    return _check("paths", "Folders in the settings", "OK", "every folder the settings point at exists")


def _schema(p):
    try:
        p.store.check_schema_current()
        return _check("schema", "Database version", "OK", "current")
    except Exception as exc:                         # noqa: BLE001 - reported
        return _check("schema", "Database version", "FAIL", str(exc))


_probe_lock = threading.Lock()
_probe_count = [0]
PUBLIC_SECONDS = 10                 # the open check is answered from the last result for this long (one probe at most)
_public = {}                        # data folder -> (time, result)
_public_lock = threading.Lock()


def _data_folder(p):
    with _probe_lock:
        _probe_count[0] += 1
        n = _probe_count[0]
    probe = Path(p.paths.data) / f".health-{os.getpid()}-{threading.get_ident()}-{n}.tmp"   # unique per call
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return _check("data", "Data folder", "OK", "writable")
    except OSError as exc:
        return _check("data", "Data folder", "FAIL", f"not writable: {exc.strerror or exc}")


def _data_location(p):
    from qeip import data_location
    found = data_location.problems(p.paths.data)
    if found:
        return _check("location", "Data location", "WARN", data_location.sentence(found))
    return _check("location", "Data location", "OK", "a local disk")


def public_health(p):
    """What anyone may see without signing in (GAP-21): per check only its id and OK or FAIL, never a message or a
    path. The database, the data folder, the job runner and the schema version."""
    with _public_lock:                          # one probe at most per interval, whoever asks (it writes a file)
        now = time.monotonic()
        held = _public.get(str(p.paths.data))
        if held and now - held[0] < PUBLIC_SECONDS:
            return dict(held[1])
        checks = {c["id"]: ("OK" if c["status"] == "OK" else "FAIL")
                  for c in (fn(p) for fn in (_database, _data_folder, _runner, _schema))}
        down = "FAIL" in checks.values()
        result = {"ok": not down, "status": "down" if down else "up", "time": time.time(), "checks": checks}
        _public[str(p.paths.data)] = (now, result)
        return dict(result)


def service_health(p):
    checks = [fn(p) for fn in (_database, _data_folder, _data_location, _schema, _runner, _scheduler, _disk, _housekeeping, _model,
                               _claude, _paths)]
    states = {c["status"] for c in checks}
    status = "down" if "FAIL" in states else ("degraded" if states & {"WARN", "MISSING"} else "ok")
    return {"status": status, "ok": status != "down", "time": time.time(), "checks": checks}
