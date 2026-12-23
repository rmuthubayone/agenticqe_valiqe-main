"""
Safe writes of the files a crawl, a build and the portal share (a crawl's site.json, page_types.json,
page_summary.json, coverage.json ...).

write_text(path, text)    the new text in a temporary file of this writer's own, then one rename: a reader
                          never sees half a file, and two writers never share a temporary file (Windows: the
                          rename is tried again while a reader or a virus scan holds the file a moment)
replace_with(path, save)  the same for a file a library writes itself (save(temporary path): a workbook's save)
file_lock(path)           held around a read-change-write of a shared file (<path>.lock), across threads and
                          processes, so two writers never lose each other's change; reentrant=True: a thread that
                          holds it already goes on (a publish's lock, taken again by the shared write it calls)

The platform's own copy of the same idea: agent/intelligence/qeip/config.py (write_json, file_lock).
"""

import contextlib
import os
import threading
import time
from pathlib import Path

LOCK_TIMEOUT_S = 30
_THREAD_LOCKS = {}
_THREAD_LOCKS_GUARD = threading.Lock()
_HELD = threading.local()       # {lock file: how deep this thread holds it}


def write_text(path, text, encoding="utf-8", newline=None):
    replace_with(path, lambda tmp: tmp.write_text(text, encoding=encoding, newline=newline))


def replace_with(path, save):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        save(tmp)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 19:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


def _thread_lock(key):
    with _THREAD_LOCKS_GUARD:
        return _THREAD_LOCKS.setdefault(key, threading.RLock())


@contextlib.contextmanager
def file_lock(path, timeout=LOCK_TIMEOUT_S, reentrant=False):
    """Hold <path>.lock (this process's threads and other processes alike). A lock not had within timeout
    seconds raises TimeoutError. reentrant: when this thread holds it already, go on holding it."""

    lock_path = Path(str(path) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    key = str(lock_path.resolve())
    held = _HELD.__dict__.setdefault("depth", {})
    if reentrant and held.get(key):
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return
    local = _thread_lock(key)
    if not local.acquire(timeout=timeout):
        raise TimeoutError(f"{path} is locked by another writer")
    try:
        with open(lock_path, "a+b") as handle:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"{path} is locked by another writer")
                    time.sleep(0.05)
            held[key] = held.get(key, 0) + 1
            try:
                yield
            finally:
                held[key] -= 1
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        local.release()
