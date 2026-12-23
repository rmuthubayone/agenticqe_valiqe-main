"""
Safe saves of the scenario folder's files (BUG-45): written whole or not at all, and refused when someone else saved
the file since the saver read it.

    write_text(path, text)       a temporary file of this writer's own, then one rename (Windows: retried while a
                                 reader holds the file a moment)
    replace_with(path, write)    the same for a file another library writes (write(temp path): an Excel workbook)
    version(path)                the file's version as a page keeps it: "" for no file
    check(path, given)           ApiError 409 when given (a page's version) is not the file's any more
"""

import os
import threading
import time
from pathlib import Path


def _replace(tmp, path):
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 19:
                Path(tmp).unlink(missing_ok=True)
                raise
            time.sleep(0.05)


def _temp(path):
    path = Path(path)
    return path.with_name(f".{path.stem}.{os.getpid()}-{threading.get_ident()}.tmp{path.suffix}")


def write_text(path, text, encoding="utf-8"):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _temp(path)
    tmp.write_text(text, encoding=encoding)
    _replace(tmp, path)


def replace_with(path, write):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _temp(path)
    try:
        write(tmp)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    _replace(tmp, path)


def version(path):
    try:
        return str(Path(path).stat().st_mtime_ns)
    except OSError:
        return ""


def check(path, given, what="this file"):
    """given None: the caller sent no version (an older page): saved as before."""
    if given is None:
        return
    if str(given) != version(path):
        from qeip.web import ApiError
        raise ApiError(409, f"{what} was changed by someone else since you opened it: reload to see their change, "
                            f"then make yours again", {"version": "changed"})
