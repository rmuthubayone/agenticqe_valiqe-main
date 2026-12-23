"""Run locks and data-row reservations: who holds the results folder and which data rows (one run at a time per
Results folder, one data row per run), split out of runner.py. runner re-exports every name."""
import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

RUN_LOCK = ".running.json"      # in the results root: the run in progress, while it runs
# GAP-55: a run that may go beside other such runs (the portal's scenario jobs, several at once) holds a lock file of
# its own; any of them keeps a run that wants the folder to itself out, and the folder's run lock keeps them out
BESIDE_LOCK = ".running-beside-{pid}.json"
BESIDE_LOCKS = ".running-beside-*.json"
LOCK_MAX_HOURS = 24             # a lock older than this is left over (its process id may have been reused)


class RunBusy(ValueError):
    """Another run is going in the same results root: one run at a time (one SAP GUI)."""


def _shared_process_tree():
    """agent/src/process_tree.py (standard library only), loaded once by its path (e2e.agent_source): the portal does not
    put agent/src on sys.path (BUG-129: one stop and one liveness check for the build helper, the job runner and the
    scenario runs)."""
    from e2e import agent_source
    return agent_source.load("process_tree", "qeip_process_tree")


process_tree = _shared_process_tree()
process_alive = process_tree.process_alive    # True while the process runs (Windows: asked without signalling it)


def running(results_root):
    """The run in progress under results_root - {pid, scenario, results, requested_by, started} from its lock file -
    or None. A lock left by a process that has ended, or older than LOCK_MAX_HOURS, is no run. Whoever starts runs
    in the same Results folder (the builder, the portal, run.ps1, a Teams listener) reads this file to wait its turn."""
    root = Path(results_root)
    info = _lock_holder(root / RUN_LOCK)
    if info:
        return info
    for path in sorted(root.glob(BESIDE_LOCKS)):        # runs side by side (GAP-55): any one of them
        info = _lock_holder(path)
        if info:
            return info
    return None


def _lock_holder(path):
    """The live run holding one lock file ({pid, scenario, results, ...}), or None."""
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        try:            # being written right now: a run is starting
            young = time.time() - path.stat().st_mtime < 10
        except OSError:
            return None
        return {"pid": 0, "scenario": "?", "results": "", "requested_by": "", "started": ""} if young else None
    if not isinstance(info, dict):
        return None
    try:
        started = datetime.fromisoformat(str(info.get("started")))
        if (datetime.now() - started).total_seconds() > LOCK_MAX_HOURS * 3600:
            return None
    except ValueError:
        return None
    return info if process_alive(int(info.get("pid") or 0)) else None


RESERVED = ".reserved"          # in the results root: the data rows runs hold while they run (GAP-27)
# The reservations this process holds (runs side by side share one process). Process-wide on purpose (ARC-61): a
# reservation is a file naming this process's pid; which of them are this process's own is a fact about the process,
# not about one run, and a run must see the reservations of the runs beside it to tell its own from another process's.
_HELD = set()
_HELD_LOCK = threading.Lock()


def data_pool(scenario_file, reservation=None):
    """The pool a scenario's data rows are held in (GAP-27): its data_reservation's "pool", else its file's name (its
    data sheet has that name). One rule for the run and for the portal's scheduler (BUG-82)."""
    return str((reservation or {}).get("pool") or Path(scenario_file).stem).strip()


def pool_key(pool):
    """A pool as pools are compared, and as its reservation files are named: case and characters a file name cannot
    hold aside (Windows: "Reports" and "reports" are one file)."""
    return (re.sub(r"[^\w .-]+", "_", str(pool)).strip() or "data").casefold()


def _row_file(root, pool, number):
    return Path(root) / RESERVED / f"{pool_key(pool)} - row {number}.json"


def _holder(path):
    """Who holds a reservation, or None (none, or left over: by a run that ended, or older than LOCK_MAX_HOURS, as
    the run lock - its process id may have been reused, BUG-82)."""
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        try:            # being written right now: held; a file left half written: not
            young = time.time() - path.stat().st_mtime < 10
        except OSError:
            return None
        return {"scenario": "?", "results": ""} if young else None
    if not isinstance(info, dict):
        return None
    pid = int(info.get("pid") or 0)
    if pid == os.getpid():
        with _HELD_LOCK:
            return info if str(path) in _HELD else None
    try:
        if (datetime.now() - datetime.fromisoformat(str(info.get("started")))).total_seconds() > LOCK_MAX_HOURS * 3600:
            return None
    except ValueError:
        return None
    return info if process_alive(pid) else None


def reserve_rows(root, pool, numbers, info):
    """Holds the data rows numbers of pool for this run; RunBusy (nothing held) when another run holds one.
    Returns the reservations, to release when the run ends."""
    taken = []
    for number in numbers:
        path = _row_file(root, pool, number)
        path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(3):
            try:
                handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                other = _holder(path)
                if other:
                    release_rows(taken)
                    raise RunBusy(f"data row {number} of {pool} is held by the run of '{other.get('scenario')}' "
                                  f"({other.get('results')}): one run at a time uses a data row") from None
                path.unlink(missing_ok=True)                 # left over by a run that ended
                continue
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump({"pid": os.getpid(), "started": datetime.now().isoformat(timespec="seconds"),
                           "row": number, **info}, out)
            with _HELD_LOCK:
                _HELD.add(str(path))
            taken.append(path)
            break
        else:
            release_rows(taken)
            raise RunBusy(f"{path}: data row {number} could not be held")
    return taken


def free_row(root, pool, count, info):
    """(the first data row of pool no other run holds, its reservation); RunBusy when every row is held."""
    for number in range(1, count + 1):
        try:
            return number, reserve_rows(root, pool, [number], info)
        except RunBusy:
            continue
    raise RunBusy(f"every data row of {pool} ({count}) is held by another run: one run at a time uses a data row")


def release_rows(paths):
    for path in paths:
        with _HELD_LOCK:
            _HELD.discard(str(path))
        Path(path).unlink(missing_ok=True)


def _beside_holder(root):
    """A live run of another process holding a side-by-side lock in root (GAP-55), or None; the left-over files of
    runs that ended are removed."""
    for path in sorted(Path(root).glob(BESIDE_LOCKS)):
        other = _lock_holder(path)
        if other and int(other.get("pid") or 0) != os.getpid():
            return other
        if not other:
            path.unlink(missing_ok=True)
    return None


def take_run_lock(results_root, info, beside=False):
    """Takes the results root's run lock for this process (a lock left over is replaced); RunBusy when another run
    holds it. beside (GAP-55): a lock of this process's own that other side-by-side runs share, refused only while
    a run holds the folder's lock to itself. Returns the lock file, to remove when the run ends."""
    root = Path(results_root)
    root.mkdir(parents=True, exist_ok=True)
    stamp = {"pid": os.getpid(), "started": datetime.now().isoformat(timespec="seconds"), **info}
    if beside:
        path = root / BESIDE_LOCK.format(pid=os.getpid())
        for written in (False, True):               # before writing, and after (one starting at the same moment)
            other = _lock_holder(root / RUN_LOCK)
            if other and int(other.get("pid") or 0) != os.getpid():
                if written:
                    path.unlink(missing_ok=True)
                raise RunBusy(f"'{other.get('scenario')}' is running ({other.get('results')}): it has the Results "
                              f"folder to itself") from None
            if not written:
                path.write_text(json.dumps(stamp), encoding="utf-8")
        return path
    path = root / RUN_LOCK
    for _ in range(3):
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            other = _lock_holder(path)
            if other and int(other.get("pid") or 0) != os.getpid():
                raise RunBusy(f"'{other.get('scenario')}' is running ({other.get('results')}): one run at a time "
                              f"(one SAP GUI)") from None
            path.unlink(missing_ok=True)                                # left over by a run that ended
            continue
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(stamp, out)
        other = _beside_holder(root)                # runs side by side are going: this one waits its turn
        if other:
            path.unlink(missing_ok=True)
            raise RunBusy(f"'{other.get('scenario')}' is running ({other.get('results')}): one run at a time "
                          f"(one SAP GUI)")
        return path
    raise RunBusy(f"{path}: the run lock could not be taken")
