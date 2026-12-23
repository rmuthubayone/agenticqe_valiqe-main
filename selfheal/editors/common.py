"""
Accept's bookkeeping, the same for every editor: a backup of the file
before the change, the editor's check after it (a check that fails puts
the backup back), a log of the changes made (<state_dir>/accepted.json)
and undo. No framework imports: a Playwright project need not have
Robot Framework.

Usage:
    change = changed(path, line, edit, state_dir, check, entry)
        edit(path) -> (text before, text after); check() -> (ok, output)
    undo(change_id, state_dir)
"""

import contextlib
import contextvars
import difflib
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path


def state_dir_of(config, root=None):
    """The self-healing memory folder (config state_dir, which SELFHEAL_STATE_DIR replaces - config.apply_state_dir):
    a relative one is below the folder the run started in. Backups of accepted changes are kept in it."""

    state = Path(config["state_dir"])
    return state if state.is_absolute() else Path(root or ".") / state


ACCEPTED_FILE = "accepted.json"
BACKUPS = "backups"


def digest(text):
    """The text's hash, whatever its line ends (a file read with or without them translated is the same file)."""

    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def log_of(state_dir):
    path = Path(state_dir) / ACCEPTED_FILE
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def save_log(state_dir, entries):
    path = Path(state_dir) / ACCEPTED_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


PENDING_FILE = "pending_changes.json"


def pending_of(state_dir):
    try:
        return json.loads((Path(state_dir) / PENDING_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_pending(state_dir, pending):
    path = Path(state_dir) / PENDING_FILE
    if pending:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(pending, indent=1) + "\n", encoding="utf-8")
    elif path.exists():
        path.unlink()


@contextlib.contextmanager
def os_lock(state_dir, name, wait=True):
    """An operating-system lock on state/locks/<name>.lock, gone when the process ends (a killed one frees it).
    Yields True when held; with wait=False yields False at once when another process holds it."""
    path = Path(state_dir) / "locks" / f"{name}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    got = False
    try:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except OSError:
                if not wait:
                    break
                time.sleep(0.05)
        yield got
    finally:
        if got:
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def file_lock_name(path):
    return "file-" + hashlib.sha256(str(Path(path).resolve()).lower().encode("utf-8")).hexdigest()[:20]


def update_pending(state_dir, change_id, item):
    """Adds (item) or removes (None) one change's record, leaving other processes' records as they are."""
    with os_lock(state_dir, "pending"):
        pending = pending_of(state_dir)
        if item is None:
            pending.pop(change_id, None)
        else:
            pending[change_id] = item
        save_pending(state_dir, pending)


EDIT_WINDOW = 60        # seconds after a change's record within which a write is the change's own edit


def recover(state_dir):
    """Puts back a change whose check never finished (the run was killed, for example by a timeout): a file
    still as that change left it goes back to its backup; one changed since is left alone. A record whose
    after-digest is not known yet (killed during the edit) goes back only when the file was last written within
    EDIT_WINDOW of the record: a file written later holds someone else's edit, so it is left as it is and its
    backup kept, with a warning naming both. A file
    another process is editing now is skipped. Returns the files put back."""

    back = []
    for change_id, item in list(pending_of(state_dir).items()):
        try:
            name = file_lock_name(item["file"])
        except KeyError:
            update_pending(state_dir, change_id, None)
            continue
        with os_lock(state_dir, name, wait=False) as got:
            if not got:
                continue                      # a live editor of that file: its record is not ours to undo
            try:
                text = Path(item["file"]).read_text(encoding="utf-8")
                now = digest(text)
                if item.get("after") is None:
                    differs = now != digest(Path(item["backup"]).read_text(encoding="utf-8"))
                    started = item.get("started")
                    ours = started is not None and Path(item["file"]).stat().st_mtime <= started + EDIT_WINDOW
                    undone = differs and ours        # written by the killed edit itself, not by someone later
                    if differs and not ours:
                        print(f"selfheal: a change to {item['file']} did not finish; the file was left as it is "
                              f"(it was changed later) and its backup kept at {item['backup']}", file=sys.stderr)
                else:
                    undone = now == item["after"]
                if undone:
                    shutil.copy2(item["backup"], item["file"])
                    back.append(item["file"])
            except (OSError, KeyError):
                pass
            update_pending(state_dir, change_id, None)
    return back


PATCH_DIR = contextvars.ContextVar("selfheal_patch_dir", default=None)


@contextlib.contextmanager
def patch_only(folder):
    """Inside it nothing is written to a script or data file: each change is made on a copy and its diff is
    written as a patch in `folder` (Accept with accept.write_files off)."""

    token = PATCH_DIR.set(Path(folder))
    try:
        yield
    finally:
        PATCH_DIR.reset(token)


def patch_of(path, line, edit, change_id):
    """The change edit(path) would make, made on a copy in a temp folder and returned as a patch file; the real
    file is only read. The framework's own check cannot run on a copy: the dryrun says so."""

    with tempfile.TemporaryDirectory(prefix="selfheal-patch-") as temp:
        copy = Path(temp) / path.name
        shutil.copy2(path, copy)
        before, after = edit(copy)
    diff = "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                        fromfile=f"a/{path.name}", tofile=f"b/{path.name}"))
    folder = PATCH_DIR.get()
    folder.mkdir(parents=True, exist_ok=True)
    patch = folder / f"{change_id}.patch"
    patch.write_text(f"# for {path}" + chr(10) + diff, encoding="utf-8")
    return {"id": change_id, "ok": True, "file": str(path), "line": line, "diff": diff,
            "dryrun": "not checked: written as a patch, nothing was changed", "patch": str(patch)}


def changed(path, line, edit, state_dir, check, entry,
            failed="the check failed after the change: it was put back"):
    """
    A change made by edit(path) -> (before, after): a backup kept, then
    check() -> (ok, output); a check that fails puts the backup back
    (reason: failed). Returns {"id", "ok", "file", "line", "diff", "dryrun", "reason"?}.
    """

    path = Path(path)
    change_id = uuid.uuid4().hex[:12]
    if PATCH_DIR.get() is not None:
        return patch_of(path, line, edit, change_id)
    recover(state_dir)                        # a change an earlier, killed run left unchecked goes back first
    with os_lock(state_dir, file_lock_name(path)):     # one editor of a file at a time, across processes
        return _changed_locked(path, line, edit, state_dir, check, entry, failed, change_id)


def _changed_locked(path, line, edit, state_dir, check, entry, failed, change_id):
    backup = Path(state_dir) / BACKUPS / change_id / path.name
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup)
    # the record first, with the edit's digest still unknown: a kill between the edit and the next line
    # cannot lose it (recover puts the backup back when the file differs from it)
    record = {"file": str(path), "backup": str(backup), "after": None, "started": time.time()}
    update_pending(state_dir, change_id, record)
    try:
        before, after = edit(path)
    except Exception:
        shutil.copy2(backup, path)
        update_pending(state_dir, change_id, None)
        raise
    diff = "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                        fromfile=f"{path.name} (before)", tofile=f"{path.name} (accepted)"))
    update_pending(state_dir, change_id, {**record, "after": digest(after)})
    try:
        ok, output = check()
    except BaseException:
        shutil.copy2(backup, path)
        update_pending(state_dir, change_id, None)
        raise
    update_pending(state_dir, change_id, None)
    if not ok:
        shutil.copy2(backup, path)
        return {"id": change_id, "ok": False, "file": str(path), "line": line, "diff": diff,
                "dryrun": output, "reason": failed}

    entries = log_of(state_dir)
    entries.append({"id": change_id, **entry, "file": str(path), "line": line, "backup": str(backup),
                    "after": digest(after), "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "undone": False})
    save_log(state_dir, entries)
    return {"id": change_id, "ok": True, "file": str(path), "line": line, "diff": diff, "dryrun": output}


def undo(change_id, state_dir):
    """Puts the file of an accepted change back as it was. Raises ValueError."""

    recover(state_dir)
    entries = log_of(state_dir)
    entry = next((e for e in entries if e["id"] == change_id), None)
    if entry is None or entry.get("undone"):
        raise ValueError(f"no accepted change {change_id} to undo")
    if digest(Path(entry["file"]).read_text(encoding="utf-8")) != entry.get("after"):
        raise ValueError(f"{Path(entry['file']).name} changed after the change was accepted: undo it by hand "
                         f"(the file before: {entry['backup']})")
    shutil.copy2(entry["backup"], entry["file"])
    entry["undone"] = True
    save_log(state_dir, entries)
    return entry
