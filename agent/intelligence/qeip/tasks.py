"""
Tasks: slow work a request asks for, done on worker threads (ARC-08). The request answers at once with the
task (202); no request waits on a browser starting or a file being printed.

A task's state is visible: QUEUED -> RUNNING -> DONE / FAILED, with its label, times, message and result (a
file it wrote). Screens ask GET /api/tasks/{id}, or hear the change on the live stream (live.py). A task is
its asker's: another person (or another project) gets 404 for it.

Each kind has its own workers and its own queue limit: a PDF starts a browser, so one PDF is printed at a
time and at most PDF_QUEUE wait; a request beyond the limit is told at once to try again (429), never held.
Tasks are kept in memory for KEEP_S after they end: a portal restart forgets them (the files they wrote stay
in data/exports).

Usage:
    tasks = Tasks(changes=store.changes)
    tasks.define("pdf", workers=1, queue=4)
    t = tasks.submit("pdf", work, label="PDF of #/exec/runs", owner="ann", project="default")
    tasks.get(t["id"], owner="ann", project="default")       # {"id", "state", "label", "message", "file", ...}
"""

import contextvars
import queue
import threading
import time
import uuid

from qeip.requests_first import Way
from qeip.store import ALL_PROJECTS

KEEP_S = 3600
PDF_QUEUE = 4
STATES = ("QUEUED", "RUNNING", "DONE", "FAILED")


class TaskBusy(Exception):
    """The kind's queue is full: the asker is told to try again."""


class Tasks:
    def __init__(self, changes=None):
        self.changes = changes            # store.Changes: moved on at each state change (the live stream wakes)
        self._lock = threading.Lock()
        self._tasks = {}
        self._kinds = {}                  # kind -> {"queue", "workers", "limit", "threads"}
        self._closed = False

    def define(self, kind, workers=1, queue=PDF_QUEUE):
        self._kinds[kind] = {"workers": workers, "limit": queue, "threads": [], "queue": None}

    # ---------------- asking ----------------

    def submit(self, kind, work, *, label="", owner="local", project=None):
        """Queue work() (it returns {"file": path, "message": ...} or None; raising fails the task) and return the
        task. It runs with the asker's request context (person, project). TaskBusy when the queue is full."""
        spec = self._kinds[kind]
        with self._lock:
            self._forget_old()
            waiting = sum(1 for t in self._tasks.values() if t["kind"] == kind and t["state"] == "QUEUED")
            if waiting >= spec["limit"]:
                raise TaskBusy(f"{waiting} {kind} task(s) already wait: try again in a moment")
            task = {"id": time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6], "kind": kind, "label": label,
                    "state": "QUEUED", "message": "", "file": None, "owner": owner, "project": project,
                    "created_at": time.time(), "started_at": None, "ended_at": None}
            self._tasks[task["id"]] = task
            if spec["queue"] is None:
                spec["queue"] = queue.Queue()
            spec["queue"].put((task["id"], contextvars.copy_context(), work))
            while len(spec["threads"]) < spec["workers"]:
                t = threading.Thread(target=self._worker, args=(kind,), daemon=True, name=f"qeip-task-{kind}")
                spec["threads"].append(t)
                t.start()
        self._moved()
        return self._public(task)

    def get(self, task_id, owner=None, project=None):
        """The task, when it is the asker's (owner and project match); None otherwise."""
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or not self._mine(task, owner, project):
                return None
            return self._public(task)

    def file_of(self, task_id, owner=None, project=None):
        """The file a finished task wrote (a Path), when it is the asker's; None otherwise."""
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or not self._mine(task, owner, project) or task["state"] != "DONE":
                return None
            return task.get("_path")

    def of(self, owner=None, project=None, since=0):
        """The asker's tasks that were created or ended after since (newest first)."""
        with self._lock:
            mine = [t for t in self._tasks.values() if self._mine(t, owner, project)
                    and max(t["created_at"], t["ended_at"] or 0, t["started_at"] or 0) >= since]
            return [self._public(t) for t in sorted(mine, key=lambda t: t["created_at"], reverse=True)]

    def close(self):
        self._closed = True
        for spec in self._kinds.values():
            if spec["queue"] is not None:
                for _ in spec["threads"]:
                    spec["queue"].put(None)

    # ---------------- working ----------------

    def _worker(self, kind):
        q = self._kinds[kind]["queue"]
        while not self._closed:
            item = q.get()
            if item is None:
                return
            Way()()                           # a request being answered goes before each task's start (NEW-218)
            task_id, ctx, work = item
            self._set(task_id, state="RUNNING", started_at=time.time())
            try:
                result = ctx.run(work) or {}
                path = result.get("file")
                self._set(task_id, state="DONE", ended_at=time.time(), message=result.get("message") or "",
                          file=path.name if path is not None else None, _path=path)
            except Exception as exc:          # the task fails, the worker goes on
                text = str(exc).splitlines()[0][:300] if str(exc) else type(exc).__name__
                self._set(task_id, state="FAILED", ended_at=time.time(), message=text)

    def _set(self, task_id, **fields):
        with self._lock:
            if task_id in self._tasks:
                self._tasks[task_id].update(fields)
        self._moved()

    def _moved(self):
        if self.changes is not None:
            self.changes.bump()

    def _forget_old(self):
        now = time.time()
        for tid in [t["id"] for t in self._tasks.values() if t["ended_at"] and now - t["ended_at"] > KEEP_S]:
            del self._tasks[tid]

    @staticmethod
    def _mine(task, owner, project):
        """The asker's own: the owner, and the project (None, no project chosen, is Default's like every other read,
        never every project; ALL_PROJECTS names every project on purpose, NEW-76)."""
        if project != ALL_PROJECTS:
            from qeip.projects import request_project
            if (task["project"] or request_project()) != (project or request_project()):
                return False
        return owner is None or task["owner"] == owner

    @staticmethod
    def _public(task):
        out = {k: v for k, v in task.items() if not k.startswith("_") and k != "owner"}
        if out["state"] == "DONE" and out["file"]:
            out["download"] = f"/api/tasks/{task['id']}/file"
        return out
