"""Group runs and process control, split out of runner.py: several scenarios in one go (side by side when
independent), ending a process tree, asking a run to stop, and what earlier runs gave (last_values, usual_seconds).
runner re-exports every name."""
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from e2e import safefile
from e2e.config import project_folder
from e2e.locks import process_tree, take_run_lock    # process_tree: agent/src/process_tree.py, loaded once in locks

STOP_FILE = "STOP"              # in the results folder: stop the run
EARLIER_RUNS = "earlier_runs.json"  # in a run's folder: the runs whose values it may reuse (the platform's, NEW-215)
RUN_STAMP = re.compile(r"-(\d{8}-\d{6})(?:-(\d+))?$")     # "<scenario>-YYYYMMDD-HHMMSS[-n]": when it started


def run_order(folder):
    """A run folder's place among the runs: when it started (the stamp the runner and the portal put in its name, and
    its number among runs started in the same second), else when it last changed. Not the folder's own time alone: it
    moves whenever something is written in the folder later, so a run just written could list below an older one
    (NEW-168)."""
    try:
        changed = folder.stat().st_mtime
    except OSError:
        changed = 0.0
    found = RUN_STAMP.search(folder.name)
    if found:
        return found.group(1), int(found.group(2) or 1), changed
    return datetime.fromtimestamp(changed).strftime("%Y%m%d-%H%M%S"), 0, changed


def newest_first(folders):
    """Run folders, the newest run first (run_order): the one order of every list of runs."""
    return sorted(folders, key=run_order, reverse=True)


def visible(folders, hidden=None, chunk=50):
    """The run folders, in the order given, without those of another project (NEW-215). The builder knows no projects:
    hidden(folders) -> the names of those that are not the asking project's (the platform's one rule, the same for
    the runs list, the dashboard and each figure); None: every run. Asked a chunk at a time, so a list that stops
    early asks about no more runs than it reads."""
    folders = list(folders)
    for at in range(0, len(folders), chunk):
        part = folders[at:at + chunk]
        hide = hidden(part) if hidden else set()
        yield from (f for f in part if Path(f).name not in hide)


def only_runs(names):
    """hidden (as visible() takes it) of a run that may read these runs of its folder only: the list the platform
    wrote when it queued the run (write_earlier_runs, NEW-215); None: every run (no list: the builder on its own,
    sign-in off, a run started outside the platform)."""
    if names is None:
        return None
    allowed = set(names)
    return lambda part: {Path(f).name for f in part} - allowed


def write_earlier_runs(folder, names):
    """Writes the run names a queued run may reuse values from (EARLIER_RUNS, in its folder); returns the file."""
    target = Path(folder) / EARLIER_RUNS
    safefile.write_text(target, json.dumps(sorted(names), indent=1) + "\n")
    return target


def read_earlier_runs(path):
    """The run names of an EARLIER_RUNS file; a file that cannot be read gives none (the run reuses nothing rather
    than another project's values)."""
    try:
        names = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {n for n in names if isinstance(n, str)} if isinstance(names, list) else set()


def last_values(name, results_root, exclude=None, hidden=None):
    """{row number: {step id: {"produced", "data", "run", "at"}}}: per step, what it gave in the scenario's latest run
    that passed it (run.json; a hidden value *** is left out). A step whose newest run failed has none (GAP-67).
    hidden: as visible() (another project's runs left out, NEW-215: the platform's rule, or the run's only_runs)."""
    found = {}
    root = Path(results_root)
    folders = newest_first(p for p in root.glob("*-*") if (p / "run.json").is_file() and p != exclude) \
        if root.is_dir() else []
    keep = lambda values: {k: v for k, v in (values or {}).items() if v != "***"}  # noqa: E731
    for folder in visible(folders, hidden):
        try:
            data = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("scenario") != name:
            continue
        for row in data.get("rows", []):
            steps = found.setdefault(row.get("row", 1), {})
            for step in row.get("steps", []):
                if step.get("status") == "FAIL":        # GAP-67: a later failure makes an older pass stale
                    steps.setdefault(step["id"], None)
                if step.get("status") == "PASS" and step["id"] not in steps:
                    steps[step["id"]] = {"produced": keep(step.get("produced")), "data": keep(step.get("data")),
                                         "run": folder.name,
                                         "at": data.get("finished") or data.get("started")}  # GAP-67: when it was made
    return found



KILL_GRACE_SECONDS = process_tree.KILL_GRACE_SECONDS
kill_tree = process_tree.kill_tree
new_group = process_tree.new_group_kwargs         # Popen arguments: its own group, so the tree ends together


def request_stop(results):
    """Asks the run writing to the results folder to stop (the runner looks twice a second)."""
    folder = Path(results)
    if not folder.is_dir():
        return False
    (folder / STOP_FILE).write_text(datetime.now().isoformat(timespec="seconds") + "\n", encoding="utf-8")
    return True


# ============================================================
# Several scenarios in one go: the independent ones side by side (GAP-27)
# ============================================================

PARALLEL_MAX = 4                # at most this many scenario runs side by side


class _Prefixed:
    """A console of one of the runs side by side: each line says whose it is."""

    def __init__(self, name, out, lock):
        self.name, self.out, self.lock, self.part = name, out, lock, ""

    def write(self, text):
        self.part += text
        *lines, self.part = self.part.split("\n")
        if lines:
            with self.lock:
                for line in lines:
                    self.out.write(f"[{self.name}] {line}\n")

    def flush(self):
        self.out.flush()


def run_group(scenarios, make_runner, results=None, parallel=1, out=sys.stdout, beside=False):
    """Runs scenarios one after the other, or - parallel > 1 - those marked "independent" (no shared desktop, window
    or data) side by side, at most parallel (PARALLEL_MAX) at once, then the others one at a time. The group holds
    the Results folder's run lock while it runs (no other run starts beside it). make_runner(scenario, out, lock):
    the Runner of one; results: the run folder of each (None: Results/<scenario>-<time>). beside (GAP-55): the group
    holds a side-by-side lock instead (take_run_lock), so other such runs may go beside it.
    Returns [(scenario name, failed steps, run folder)] in the order given."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    parallel = max(1, min(int(parallel or 1), PARALLEL_MAX))
    folders = list(results or [None] * len(scenarios))
    root = Path(folders[0]).parent if folders[0] else project_folder() / "Results"
    names = ", ".join(s.name for s in scenarios)
    where = str(folders[0] or root)       # the job of the portal that holds it knows it by its first folder
    lock = take_run_lock(root, {"scenario": names, "results": where, "requested_by": ""},
                         beside=beside) if parallel > 1 or beside else None
    done, printing = [None] * len(scenarios), threading.Lock()

    def one(index, side_by_side):
        scenario = scenarios[index]
        console = _Prefixed(scenario.name, out, printing) if side_by_side else out
        try:
            failed, run_dir = make_runner(scenario, console, lock is None).run(folders[index])
        except Exception as error:      # noqa: BLE001 - one run that cannot start does not stop the others
            print(f"[{scenario.name}] ERROR    the run could not start: {error}", file=out, flush=True)
            failed, run_dir = 1, None
        if side_by_side:
            console.write("\n")
        done[index] = (scenario.name, failed, run_dir)

    try:
        together = [i for i, s in enumerate(scenarios) if parallel > 1 and s.independent]
        if together:
            print(f"Side by side ({parallel} at a time): {', '.join(scenarios[i].name for i in together)}",
                  file=out, flush=True)
            with ThreadPoolExecutor(max_workers=parallel) as pool:
                list(pool.map(lambda i: one(i, True), together))
        for index in (i for i in range(len(scenarios)) if i not in together):
            one(index, False)
    finally:
        if lock:
            lock.unlink(missing_ok=True)
    return done


def usual_seconds(name, results_root, last=10, hidden=None):
    """{step id: median seconds} of the scenario's last runs, from the steps that passed; hidden: as visible() (the
    runs of another project left out)."""
    seen = {}
    folders = newest_first(p for p in Path(results_root).glob("*-*") if (p / "run.json").is_file()) \
        if Path(results_root).is_dir() else []
    runs = 0
    for folder in visible(folders, hidden):
        try:
            data = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("scenario") != name:
            continue
        for row in data.get("rows", []):
            for step in row.get("steps", []):
                if step.get("status") == "PASS" and step.get("seconds"):
                    seen.setdefault(step["id"], []).append(step["seconds"])
        runs += 1
        if runs >= last:
            break
    return {k: sorted(v)[len(v) // 2] for k, v in seen.items()}
