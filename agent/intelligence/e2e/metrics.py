"""Execution metrics of a scenario folder: the Scenario Builder's Dashboard, in both editions (e2e/server.py registers
it; on the platform GET /api/e2e/dashboard). Read from the runs in Results (each run's run.json, as runner.py writes it):

    GET /api/dashboard?days=30&scenario=&mode=live     days: 7, 30, 90, 365 or 0 (every run); mode: live | dry | all

    totals       runs, passed / failed / stopped, pass rate, steps run and their pass rate, run time
    before       the same figures for the period before (the change since then)
    trend        per day (per week past 90 days): runs passed, failed and stopped, average run time
    scenarios    per scenario: runs, pass rate, average and last run time, the last runs (oldest first)
    frameworks   per framework: steps run, passed and failed, average step time
    failing      the steps that failed most, with the last reason (the failing keyword and its message) and the
                 screenshot of that failure (last_screenshot: relative to Results)
    slowest      the steps that take longest on average
    recent       the last runs, each with its first failure (failure: step, reason, screenshot)

A run passed when every step it ran passed (a step left out, SKIPPED, is not counted); a run stopped from the page
is STOPPED. Steps NOT RUN (after a failure, or a stop) count in neither pass rate. A run older than run.json's
"dry" flag is counted as a live run. A run.json that cannot be read is left out. Given the Scenarios folder, only the
runs of the scenarios in it now count: a deleted scenario's runs stay in Results but in no figure, and a new scenario
of a deleted one's name counts only its own runs (as its versions start afresh).

Usage:
    from e2e import metrics
    metrics.dashboard(Path("Results"), days=30)
"""
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

PERIODS = (7, 30, 90, 365, 0)
MODES = ("live", "dry", "all")
RAN = ("PASS", "FAIL")                       # a step that ran to a result
TOP = 10                                     # rows of the failing and slowest step tables
STRIP = 15                                   # last runs shown per scenario
DELETED_FOLDER = "Deleted Scenarios"         # where a deleted scenario's file goes, in Results (e2e/server.py delete)
DELETED = re.compile(r"^(.+)-(\d{8}-\d{6})\.json$")     # <name>-<when deleted>.json

_cache = {}                                  # run.json path -> ((mtime_ns, size), run)


# ------------------------------------------------------------------ reading the runs

def _time(text):
    try:
        return datetime.fromisoformat(text) if text else None
    except (TypeError, ValueError):
        return None


def read_run(path):
    """One run from its run.json: {folder, scenario, started, seconds, status, dry, steps: [...]}; None: unreadable."""
    try:
        stat = path.stat()
        key = (stat.st_mtime_ns, stat.st_size)
        if path in _cache and _cache[path][0] == key:
            return _cache[path][1]
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    started, finished = _time(data.get("started")), _time(data.get("finished"))
    if not started:
        return None
    steps = []
    for row in data.get("rows", []):
        for step in row.get("steps", []):
            seconds = step.get("seconds")
            steps.append({"id": step.get("id", ""), "title": step.get("title", ""), "framework": step.get("framework", ""),
                          "status": step.get("status", ""), "reason": step.get("reason", ""),
                          "screenshot": step.get("screenshot"),
                          "seconds": float(seconds) if isinstance(seconds, (int, float)) else None})
    run = {"folder": path.parent.name, "scenario": data.get("scenario") or path.parent.name.rsplit("-", 2)[0],
           "started": started, "seconds": (finished - started).total_seconds() if finished else None,
           "status": "STOPPED" if data.get("stopped") else "PASS" if not data.get("failed_steps") else "FAIL",
           "dry": bool(data.get("dry")), "steps": steps}
    _cache[path] = (key, run)
    return run


def interrupted_run(folder):
    """A run of the builder that ended without its run.json (refused at its start, crashed, interrupted; job.json,
    e2e/jobstate.py): a failed run without steps, its reason said (BUG-44: it stays in the figures). None: not such
    a run."""
    from e2e import jobstate
    job = jobstate.ended_without_results(folder)
    if not job:
        return None
    try:
        started = datetime.fromtimestamp(float(job["started"]))
        finished = datetime.fromtimestamp(float(job["finished"])) if job.get("finished") else None
    except (KeyError, TypeError, ValueError, OSError):
        return None
    return {"folder": Path(folder).name, "scenario": job.get("scenario") or Path(folder).name.rsplit("-", 2)[0],
            "started": started, "seconds": (finished - started).total_seconds() if finished else None,
            "status": "STOPPED" if job.get("status") == "STOPPED" else "FAIL", "dry": job.get("mode") == "dry",
            "steps": [], "interrupted": True, "reason": jobstate.reason(job, folder)}


def read_runs(results, hidden=None):
    """Every readable run in the Results folder, oldest first; a run that ended before it finished counts as
    failed. hidden: as groups.visible (the runs of another project left out of every figure, NEW-215)."""
    from e2e.groups import visible
    results = Path(results)
    if not results.is_dir():
        return []
    folders = sorted({p.parent for pattern in ("*/run.json", "*/job.json") for p in results.glob(pattern)})
    shown = set(visible(folders, hidden))
    runs = [read_run(p) for p in results.glob("*/run.json") if p.parent in shown]
    runs += [interrupted_run(p.parent) for p in results.glob("*/job.json") if p.parent in shown]
    return sorted((r for r in runs if r), key=lambda r: r["started"])


def current_runs(runs, results, scenarios):
    """The runs of the scenarios in the scenarios folder now, without those from before a scenario of the same name
    was last deleted."""
    names = {p.stem for p in Path(scenarios).glob("*.json")}
    deleted = {}
    for p in (Path(results) / DELETED_FOLDER).glob("*.json"):
        m = DELETED.match(p.name)
        if m and m[1] in names:
            when = datetime.strptime(m[2], "%Y%m%d-%H%M%S")
            deleted[m[1]] = max(deleted.get(m[1], when), when)
    local = lambda t: t.astimezone().replace(tzinfo=None) if t.tzinfo else t
    return [r for r in runs if r["scenario"] in names
            and (r["scenario"] not in deleted or local(r["started"]) > deleted[r["scenario"]])]


# ------------------------------------------------------------------ figures

def _rate(part, whole):
    return round(100 * part / whole, 1) if whole else None


def _avg(values):
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 1) if values else None


def totals(runs):
    steps = [s for r in runs for s in r["steps"] if s["status"] in RAN]
    passed = sum(1 for s in steps if s["status"] == "PASS")
    count = {status: sum(1 for r in runs if r["status"] == status) for status in ("PASS", "FAIL", "STOPPED")}
    return {"runs": len(runs), "passed": count["PASS"], "failed": count["FAIL"], "stopped": count["STOPPED"],
            "pass_rate": _rate(count["PASS"], len(runs)), "steps": len(steps), "steps_passed": passed,
            "steps_failed": len(steps) - passed, "step_pass_rate": _rate(passed, len(steps)),
            "avg_s": _avg(r["seconds"] for r in runs), "total_s": round(sum(r["seconds"] or 0 for r in runs), 1),
            "scenarios": len({r["scenario"] for r in runs})}


def trend(runs, first, last, weekly):
    """A bucket per day (per week, from Monday) from first to last, empty ones included."""
    start = first - timedelta(days=first.weekday()) if weekly else first
    step = timedelta(days=7 if weekly else 1)
    buckets, day = {}, start
    while day <= last:
        buckets[day] = []
        day += step
    for run in runs:
        d = run["started"].date()
        d = d - timedelta(days=d.weekday()) if weekly else d
        if d in buckets:
            buckets[d].append(run)
    return [{"day": d.isoformat(), "passed": sum(1 for r in rs if r["status"] == "PASS"),
             "failed": sum(1 for r in rs if r["status"] == "FAIL"), "stopped": sum(1 for r in rs if r["status"] == "STOPPED"),
             "avg_s": _avg(r["seconds"] for r in rs)} for d, rs in buckets.items()]


def per_scenario(runs):
    out = {}
    for run in runs:
        out.setdefault(run["scenario"], []).append(run)
    rows = []
    for name, rs in out.items():
        last = rs[-1]
        rows.append({"scenario": name, **{k: v for k, v in totals(rs).items() if k in ("runs", "passed", "failed", "stopped",
                                                                                      "pass_rate", "avg_s")},
                     "last_s": last["seconds"], "last_at": last["started"].isoformat(), "last_status": last["status"],
                     "strip": [{"result": r["status"], "at": r["started"].isoformat(), "seconds": r["seconds"],
                                "folder": r["folder"]} for r in rs[-STRIP:]]})
    return sorted(rows, key=lambda r: (r["pass_rate"] if r["pass_rate"] is not None else 101, -r["runs"]))


def per_framework(runs):
    out = {}
    for run in runs:
        for step in run["steps"]:
            if step["status"] in RAN:
                out.setdefault(step["framework"], []).append(step)
    rows = [{"framework": name, "steps": len(ss), "passed": sum(1 for s in ss if s["status"] == "PASS"),
             "failed": sum(1 for s in ss if s["status"] == "FAIL"),
             "pass_rate": _rate(sum(1 for s in ss if s["status"] == "PASS"), len(ss)),
             "avg_s": _avg(s["seconds"] for s in ss)} for name, ss in out.items()]
    return sorted(rows, key=lambda r: -r["steps"])


def per_step(runs):
    """Each step of each scenario (scenario, step id): its runs, failures, times and last failure."""
    out = {}
    for run in runs:
        for step in run["steps"]:
            if step["status"] not in RAN:
                continue
            row = out.setdefault((run["scenario"], step["id"]), {
                "scenario": run["scenario"], "step": step["id"], "runs": 0, "failures": 0, "times": [],
                "last_reason": "", "last_at": None, "last_folder": None, "last_screenshot": None})
            row.update(title=step["title"], framework=step["framework"])
            row["runs"] += 1
            if step["seconds"] is not None:
                row["times"].append(step["seconds"])
            if step["status"] == "FAIL":
                row["failures"] += 1
                row.update(last_reason=step["reason"], last_at=run["started"].isoformat(), last_folder=run["folder"],
                           last_screenshot=f"{run['folder']}/{step['screenshot']}" if step.get("screenshot") else None)
    for row in out.values():
        times = row.pop("times")
        row["avg_s"], row["max_s"] = _avg(times), (max(times) if times else None)
    return list(out.values())


# ------------------------------------------------------------------ the dashboard

def _first_failure(run):
    """The first step of a run that failed: {step, title, reason, screenshot (relative to Results)}, or None."""
    step = next((s for s in run["steps"] if s["status"] == "FAIL"), None)
    if step is None:
        return {"step": "", "title": "", "reason": run["reason"], "screenshot": None} if run.get("interrupted") \
            else None
    return {"step": step["id"], "title": step["title"], "reason": step["reason"],
            "screenshot": f"{run['folder']}/{step['screenshot']}" if step.get("screenshot") else None}


def dashboard(results, days=30, scenario=None, mode="live", today=None, hidden=None, scenarios=None):
    """hidden: as groups.visible (on the platform, the runs of another project: NEW-215). scenarios: the Scenarios
    folder (only its scenarios' runs count: current_runs); None: every run."""
    days = int(days) if str(days).isdigit() and int(days) in PERIODS else 30
    mode = mode if mode in MODES else "live"
    today = today or date.today()
    every = read_runs(results, hidden)
    if scenarios is not None:
        every = current_runs(every, results, scenarios)
    every = [r for r in every if mode == "all" or r["dry"] == (mode == "dry")]
    names = sorted({r["scenario"] for r in every}, key=str.lower)
    if scenario:
        every = [r for r in every if r["scenario"] == scenario]
    if days:
        first = today - timedelta(days=days - 1)
        runs = [r for r in every if first <= r["started"].date() <= today]
        before = [r for r in every if first - timedelta(days=days) <= r["started"].date() < first]
    else:
        first = every[0]["started"].date() if every else today
        runs, before = [r for r in every if r["started"].date() <= today], []
    steps = per_step(runs)
    return {
        "period": {"days": days, "from": first.isoformat(), "to": today.isoformat(), "mode": mode,
                   "weekly": (today - first).days >= 90},
        "scenario_names": names, "scenario": scenario or "",
        "totals": totals(runs),
        "before": totals(before) if days else None,
        "trend": trend(runs, first, today, (today - first).days >= 90),
        "scenarios": per_scenario(runs),
        "frameworks": per_framework(runs),
        "failing": sorted((s for s in steps if s["failures"]), key=lambda s: (-s["failures"], s["scenario"]))[:TOP],
        "slowest": sorted((s for s in steps if s["avg_s"] is not None), key=lambda s: -s["avg_s"])[:TOP],
        "recent": [{"folder": r["folder"], "scenario": r["scenario"], "started": r["started"].isoformat(),
                    "status": r["status"], "seconds": r["seconds"], "dry": r["dry"],
                    "steps": sum(1 for s in r["steps"] if s["status"] in RAN),
                    "failed": sum(1 for s in r["steps"] if s["status"] == "FAIL"),
                    "failure": _first_failure(r)} for r in reversed(runs[-TOP:])],
    }
