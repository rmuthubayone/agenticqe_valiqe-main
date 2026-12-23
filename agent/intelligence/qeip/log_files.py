"""Files that are technical logs of a run or build (SEC-62): their names and folders are data (log_like_names.json),
matched case-insensitively; only a person who may see job logs (exec.logs) is served them, by any route that
serves files."""

import fnmatch
import json
import re
from pathlib import Path

from qeip.permissions import holds
from qeip.web import ApiError

_DATA = json.loads((Path(__file__).with_name("log_like_names.json")).read_text(encoding="utf-8"))
FOLDERS = {x.lower() for x in _DATA["folders"]}
NAMES = [x.lower() for x in _DATA["names"]]


def is_log_like(path):
    """True when the path's file name matches a log-like pattern or a folder above it is a log folder."""
    parts = [x for x in str(path).replace("\\", "/").split("/") if x]
    if not parts:
        return False
    name = parts[-1].lower()
    return name in FOLDERS or any(fnmatch.fnmatchcase(name, n) for n in NAMES) \
        or any(x.lower() in FOLDERS for x in parts[:-1])


def _refuse(user):
    raise ApiError(403, "logs are for those who may see job logs: the job's page shows what happened",
                   {"permission": "exec.logs"})


def odd_name(rel):
    """True when a part of the request names a file in a way Windows reads as another (a stream ':', a trailing dot
    or space): such a name opens the same file under a plain one, so it is refused to those without exec.logs."""
    text = re.sub(r"^[A-Za-z]:(?=[/\\]|$)", "", str(rel))          # a drive letter's ':' is not a stream
    parts = [x for x in text.replace("\\", "/").split("/") if x]
    return any(x not in (".", "..") and (":" in x or x.endswith(".") or x.endswith(" ")) for x in parts)


def require_logs(user, path):
    """ApiError 403 when path (relative to the route's root: only its own parts count) is log-like or oddly named,
    and the user may not see job logs."""
    if (is_log_like(path) or odd_name(path)) and not holds(user, "exec.logs"):
        _refuse(user)


def require_logs_in(user, base, rel, raw=None):
    """As require_logs for a request name `rel` under the folder `base`, and for the file it really opens: the
    resolved target is judged by its parts below `base` (8.3 short names, trailing dots and spaces and streams all
    resolve to the real name). `raw` is the request's own text when it is not relative to base (an absolute path)."""
    if holds(user, "exec.logs"):
        return
    if odd_name(rel if raw is None else raw) or (raw is None and is_log_like(rel)):
        _refuse(user)
    root = Path(base).resolve()
    try:
        target = (root / rel).resolve()
    except OSError:
        return                                  # unresolvable: the route's own sandbox refuses it
    try:
        below = target.relative_to(root).as_posix()
    except ValueError:                          # a link or junction leads outside the root: judge the folder it
        link = root                             # leads to and the parts below it, not the folders above that
        for part in Path(rel).parts:
            try:
                link = (link / part).resolve()
                link.relative_to(root)
            except ValueError:
                break
            except OSError:
                return
        try:
            inside = target.relative_to(link).as_posix()
        except ValueError:
            inside = target.name
        if is_log_like(link.name if inside == "." else f"{link.name}/{inside}"):
            _refuse(user)
        return
    if is_log_like(below):
        _refuse(user)
