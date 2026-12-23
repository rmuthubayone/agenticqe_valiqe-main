"""
"In use" markers (BUG-91, DEC-31): while a job works in a folder, a small file in it says so, and clean-up never
removes a folder that holds a live one. The job runner is the only writer (JobRunner.submit writes, the end of the
job removes); housekeeping is the reader.

The marker holds the job id and the start time. It protects the folder only while the job is queued or running in the
store; otherwise it is stale (the end of the job, a restart's recovery and a cancel clear it, and a marker left by a
crash points at a job the store no longer lists as active, so it cannot pin a folder for ever). The writer's process id
is not kept: in the worker edition another process runs the job, and after a portal restart a process id proves nothing.
"""

import json
import time
from pathlib import Path

MARKER = ".in_use.json"
KEYS = ("staging", "session", "results")          # the params of a job that name a folder it works in


def job_folders(params, resolve=Path):
    """The folders a job's params name as the ones it works in (resolve: a relative one against the repo)."""
    params = params if isinstance(params, dict) else {}
    values = [params.get(k) for k in KEYS] + list(params.get("results_all") or [])
    return [Path(resolve(str(v))) for v in values if v]


def mark(folders, job_id):
    """Write the marker in each folder (made when the job has not yet created it). Never raises: a folder that
    cannot be written is simply not protected."""
    body = json.dumps({"job": job_id, "started": time.time()})
    for folder in folders:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / MARKER).write_text(body, encoding="utf-8")
        except OSError:
            pass


def clear(folders, job_id):
    """Remove this job's marker from each folder (another job's marker stays)."""
    for folder in folders:
        file = folder / MARKER
        try:
            if json.loads(file.read_text(encoding="utf-8")).get("job") == job_id:
                file.unlink()
        except (OSError, ValueError, AttributeError):
            pass


def is_live(folder, store):
    """Whether a live marker is in the folder: its job is queued or running in the store."""
    try:
        data = json.loads((Path(folder) / MARKER).read_text(encoding="utf-8"))
        job = store.get_job(data["job"]) or {}
        return job.get("status") in ("QUEUED", "RUNNING")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
