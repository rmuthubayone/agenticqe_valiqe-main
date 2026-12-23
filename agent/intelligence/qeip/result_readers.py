"""
One registry of the readers of a suite run's results file, keyed by the format the framework's map names
(framework_maps/*.json "run": {"results": <file>, "format": <format>}). A run's job carries that file and format
in its params (frameworks.py), so reading a finished run never asks which framework it was.

    read = READERS[params["results_format"]]
    tests, steps = read(path, prefix="shop:", root=..., apps=..., default_app=..., job_id=..., rel=..., listed=False)
"""

from pathlib import Path

from qeip.playwright_results import READERS as _JSON_READERS
from qeip.robot_results import read_output


def read_robot_xml(path, listed=False, **kw):
    """Robot's output.xml, in the reader signature of the others (a dry run's tests are in it as run)."""
    return read_output(path, **kw)


READERS = dict(_JSON_READERS, **{"robot-xml": read_robot_xml})


# ---------------- the failure record of a run (TRI-D) ----------------
#
# One neutral record per failed step (or, with no failed step, per failed test): where it failed, the message, the
# relevant log lines and the screenshots. Each reader puts the framework's own facts in the same shape (a step row's
# detail "failure", a test's "failure"); this builds the records from them and keeps them in the run's results folder,
# so the run's cleaning removes them with the rest. Who classifies the failures (triage or self-healing) reads these
# the same way.

import json
from pathlib import PurePosixPath, PureWindowsPath

FAILURES_FILE = "failures.json"
LOG_LINES_KEPT = 20


def failure_records(tests, steps, job_id=None):
    """The failure records of read results. The readers' failure facts are moved here, out of the step rows' detail and
    the tests' "failure" entries, so the ledger and the job's summary keep no second copy."""
    records, stepped = [], set()
    for row in steps or ():
        if str(row.get("result") or "").upper() != "FAIL":
            continue
        detail = row.get("detail") or {}
        failure = detail.pop("failure", None) or {}      # moved to the record: the row keeps no second copy
        stepped.add(row.get("test"))
        records.append({"job_id": job_id, "test": row.get("test"), "step": detail.get("label") or row.get("step_no"),
                        "step_text": row.get("step_text"),
                        "message": failure.get("message") or row.get("message") or "",
                        "log": list(failure.get("log") or [])[-LOG_LINES_KEPT:],
                        "screenshots": list(failure.get("screenshots") or [])})
    for t in tests or ():
        failure = t.pop("failure", None) or {}
        if str(t.get("status") or "").upper() == "FAIL" and t.get("test") not in stepped:
            records.append({"job_id": job_id, "test": t.get("test"), "step": None, "step_text": None,
                            "message": failure.get("message") or t.get("message") or "",
                            "log": list(failure.get("log") or [])[-LOG_LINES_KEPT:],
                            "screenshots": list(failure.get("screenshots") or [])})
    return records


def write_failures(folder, records):
    """Keep the records in the run's results folder (nothing is written for a run without failures)."""
    if folder is None or not records:
        return None
    path = Path(folder) / FAILURES_FILE
    path.write_text(json.dumps(records, indent=1, default=str), encoding="utf-8")
    return path


def _inside(shot):
    """A screenshot is a path below the results folder: never absolute, never climbing out of it."""
    text = str(shot or "")
    if not text or "\x00" in text:
        return False
    pure = PureWindowsPath(text)
    return not (pure.is_absolute() or pure.drive or pure.root or text.startswith(("/", "\\"))
                or ".." in PurePosixPath(text.replace("\\", "/")).parts)


def read_failures(folder):
    """The records kept in a run's results folder ([] when none or unreadable); a screenshot path that is not
    below the folder is dropped."""
    try:
        data = json.loads((Path(folder) / FAILURES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    out = []
    for r in data if isinstance(data, list) else []:
        if isinstance(r, dict):
            r = dict(r, screenshots=[s for s in r.get("screenshots") or [] if _inside(s)])
            out.append(r)
    return out
