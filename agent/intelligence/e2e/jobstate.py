"""The record a scenario run keeps in its own folder, beside its results. Runs are jobs of the platform's run queue
(qeip/jobs.py, lane "scenario"); the bridge (qeip/e2e_bridge.py) writes this record when it queues a run and when
the run ends, so the folder's runs list and the dashboard know a run that is going on, or that ended without its
results (BUG-44), in either edition and after a restart.

    job.json      in the run's folder: id (the platform's job), scenario, mode, status, started, finished, by,
                  results, error (why it ended without results)
    console.txt   in the run's folder: everything the runner printed (copied from the job's log when it ends)

Usage:
    jobstate.save(job)                       # job["results"]: the run's folder
    jobstate.load(folder), jobstate.reason(job, folder)
"""
import json
from pathlib import Path

from e2e import safefile

JOB = "job.json"
CONSOLE = "console.txt"
INTERRUPTED = ("The run ended before it finished (the platform or the machine stopped, or the runner crashed): "
               "see its console")


def folder_of(job, root=None):
    """The run's folder (job["results"]; a relative one under root)."""
    folder = Path(job.get("results") or "")
    return folder if folder.is_absolute() or root is None else Path(root) / folder


def record(job):
    """What job.json keeps of a job: everything but its console lines."""
    return {k: v for k, v in job.items() if k not in ("lines", "dropped", "stopping")}


def save(job, root=None):
    try:
        safefile.write_text(folder_of(job, root) / JOB, json.dumps(record(job), indent=2, default=str) + "\n")
    except OSError:
        pass                                    # the run goes on; its end writes it again


def load(folder):
    try:
        data = json.loads((Path(folder) / JOB).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("id") else None


def result_of(folder):
    """PASS / FAIL / STOPPED from the run's run.json; None when the runner wrote none."""
    try:
        data = json.loads((Path(folder) / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return "STOPPED" if data.get("stopped") else "PASS" if not data.get("failed_steps") else "FAIL"


def reason(job, folder):
    """Why a run that wrote no run.json ended: the job's own error, else the last ERROR line of its console (a
    scenario or setting the runner refused), else that it ended before it finished."""
    if job.get("error"):
        return job["error"]
    lines, _ = console(folder, 200)
    found = next((line.strip() for line in reversed(lines) if line.strip().startswith("ERROR")), "")
    found = found[len("ERROR"):].lstrip(": ").strip() if found else ""
    return found[:400] or INTERRUPTED


def ended_without_results(folder):
    """A run that ended without its run.json (refused at its start, crashed, interrupted): its record, else None
    (a run going on, a run with its run.json, a folder that is not a run of the builder)."""
    folder = Path(folder)
    if (folder / "run.json").is_file():
        return None
    job = load(folder)
    if not job or job.get("status") == "RUNNING":
        return None
    return job


def console(folder, keep):
    """(the last keep lines of the run's console, how many lines came before them)."""
    try:
        text = (Path(folder) / CONSOLE).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], 0
    lines = text.replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    dropped = max(0, len(lines) - keep)
    return lines[dropped:], dropped


__all__ = ["CONSOLE", "INTERRUPTED", "JOB", "console", "ended_without_results", "folder_of", "load", "reason",
           "record", "result_of", "save"]
