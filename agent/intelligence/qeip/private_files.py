"""
Files that hold password hashes, secrets, sessions, backups or keys are readable only by the account VALIQE runs
as (SEC-114).

    private     users.json, password_resets.json, every *.secrets.json, .env files, the database (qeip.sqlite and
                its -wal / -shm, its copies *.bak and data/backups/db), the full backups (data/backups/platform)
    created     0600 (a folder 0700) when VALIQE writes them: write_json makes its temporary file so before the
                rename, a backup zip is made empty and private before it is written
    at start    the data folder becomes 0700 and private files found looser are tightened (secure); the platform
                says how many in its events. A TLS key readable by others is reported, never changed (it is not
                VALIQE's file)

Windows: os.chmod there sets only the read-only flag, so icacls is used instead: inherited access is removed and
only the account VALIQE runs as is granted full control (a folder passes it on to what it holds). When icacls is
missing or refuses, nothing changes and nothing fails: restrict says False, and the folder's own access applies, so
put the data folder where only the service account and administrators can read it. ENFORCED says whether POSIX
modes apply; ACLS whether icacls is tried.

Usage:
    from qeip import private_files
    private_files.is_private(path)          # True for the files above
    private_files.restrict(path)            # 0600 / 0700 (POSIX); False where nothing is enforced
    private_files.create_empty(path)        # an empty private file, to write into
    private_files.secure(paths)             # the start check: [paths tightened]
"""

import os
import re
import stat
import subprocess
from pathlib import Path

ENFORCED = os.name != "nt"
ACLS = os.name == "nt"
FILE_MODE, FOLDER_MODE = 0o600, 0o700
NAMES = {"users.json", "password_resets.json", "startup.json", "qeip.sqlite", "qeip.sqlite-wal", "qeip.sqlite-shm",
         "audit_waiting.jsonl"}      # NEW-299: audit rows the database could not take yet (store.py)
# folders of the data folder with many files and none of the above: not walked by the start check
BULKY = {"page_scans", "recordings", "suite_runs", "recorder_profiles", "logs", "exports", "deleted", "output",
         "backups"}


KEPT_COPY = re.compile(r"\.migrated-to-db(\.\d+)?$")      # what an upgrade kept of a state file (ARC-50): as private as it


def is_private(path):
    name = KEPT_COPY.sub("", Path(path).name.lower())
    return (name in NAMES or name.endswith(".secrets.json") or name == ".env" or name.endswith(".env")
            or (name.startswith("qeip.") and name.endswith(".bak")) or name.startswith("qeip.sqlite.moved-to-postgresql"))


def restrict(path):
    """Only the owner may read (and write) path: 0600, or 0700 for a folder. False where that is not enforced
    (Windows) or the file is gone."""
    if ACLS:
        return _icacls(path)
    if not ENFORCED:
        return False
    try:
        os.chmod(path, FOLDER_MODE if Path(path).is_dir() else FILE_MODE)
        return True
    except OSError:
        return False


def _owner():
    user = os.environ.get("USERNAME") or ""
    domain = os.environ.get("USERDOMAIN") or ""
    return domain + chr(92) + user if user and domain else user


def _icacls(path, reset=False):
    """Windows: drop inherited access, grant only the current account full control; with reset the access the file
    carries of its own goes too (it is first set back to what it inherits). False when icacls is missing or
    refuses (never raises)."""
    owner = _owner()
    if not owner or not Path(path).exists():
        return False
    grant = f"{owner}:(OI)(CI)F" if Path(path).is_dir() else f"{owner}:F"
    try:
        if reset:                                        # a call of its own: icacls takes /reset alone
            subprocess.run(["icacls", str(path), "/reset"], capture_output=True, text=True, timeout=20)
        done = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", grant],
                              capture_output=True, text=True, timeout=20)
        return done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _acl_looser(path):
    """Windows: more than one account has access (icacls lists one line per entry). False when it cannot be told."""
    try:
        out = subprocess.run(["icacls", str(path)], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return sum(1 for line in out.splitlines() if ":(" in line) > 1


def create_empty(path):
    """An empty file only its owner may read, made before anything is written into it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE))
    restrict(path)
    return path


def looser(path):
    """Group or others may read or write path (POSIX)."""
    if ACLS:
        return _acl_looser(path)
    try:
        return ENFORCED and bool(Path(path).stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO))
    except OSError:
        return False


def _candidates(paths):
    """What the start check looks at one by one: the data and backups folders, the data folder's private files, the
    crawl configs' secrets, the .env files, and (POSIX only, a stat each) every file under the backups folder. On
    Windows the files under the backups folder are covered by the folder and found by _explicit_looser instead."""
    data = Path(paths.data)
    found = [data, Path(paths.backups)]
    for folder, dirs, files in os.walk(data):
        dirs[:] = [d for d in dirs if d not in BULKY]
        found += [Path(folder) / f for f in files if is_private(f)]
    backups = Path(paths.backups)
    if backups.is_dir() and not ACLS:
        found += [f for f in backups.rglob("*") if f.is_file()]
    agent = Path(getattr(paths, "agent", data))
    configs = Path(getattr(paths, "shared_configs", agent / "crawl_configs"))   # the home's copy when one is in use
    found += [f for f in configs.glob("*.secrets.json")] + [agent / ".env", Path(getattr(paths, "config", agent)) / ".env"]
    return [f for f in dict.fromkeys(found) if f.exists()]


def _explicit_looser(folder, timeout=600):
    """Windows: the files and folders under folder that carry their own (not inherited) access for an account other
    than the current one, found with ONE recursive icacls call whatever their number (an entry without "(I)" is
    explicit). Everything that inherits is covered by the folder itself. [] when icacls is missing or refuses."""
    owner = _owner().lower()
    folder = Path(folder)
    if not owner or not folder.is_dir():
        return []
    known = {str(folder): folder}
    for here, dirs, files in os.walk(folder):
        for name in dirs + files:
            known[os.path.join(here, name)] = Path(here) / name
    try:
        out = subprocess.run(["icacls", str(folder), "/T", "/C"], capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found, current = {}, None
    for line in out.splitlines():
        if not line.strip():
            current = None
            continue
        if ":(" not in line:
            continue
        head, _, flags = line.partition(":(")
        if not line[0].isspace():                       # "<path> <account>:(flags)": the first entry of a path
            current, account = None, head.strip()
            for i in (i for i, c in enumerate(head) if c == " "):
                if head[:i] in known:
                    current, account = known[head[:i]], head[i + 1:].strip()
        else:
            account = head.strip()
        if current is not None and "(I)" not in "(" + flags and account.lower() != owner:
            found[str(current)] = current
    return list(found.values())


def secure(paths):
    """The start check: the data folder, the backups and every private file made owner-only where they were
    looser. Returns the paths tightened (on Windows by icacls, where several accounts had access).
    Windows: the folders are tightened first (what inherits from them is covered), each private file outside the
    backups is checked on its own, and the backups folder is read once for files with access of their own, so the
    number of icacls calls does not grow with the number of backup files."""
    tightened = [p for p in _candidates(paths) if looser(p) and restrict(p)]
    backups = Path(paths.backups)
    if ACLS and backups.is_dir():
        tightened += [p for p in _explicit_looser(backups) if _icacls(p, reset=True)]
    return tightened


def key_warning(key):
    """A sentence when the TLS private key may be read by others (POSIX), else ""."""
    if key and looser(key):
        return (f"the TLS private key {key} can be read by other accounts on this machine: "
                f"make it readable by this account only (chmod 600)")
    return ""
