"""
Where the data folder is (ARC-76). The database and the files beside it need a local disk and one VALIQE process:
on a network share file locks are unreliable, and a cloud sync client rewrites files while VALIQE uses them.
`problems(path)` lists what is wrong in plain words ([] when the folder looks local); the words to look for (cloud
folder names, environment variables, network file system types) are in data_location.json.

    problems(path)                                  # [{"kind": "network" | "cloud", "why": "..."}]
    problems(path, drive_type=lambda root: 4, mounts=[("/mnt/x", "nfs")], environ={...})    # faked, in tests
"""

import json
import os
import sys
from pathlib import Path

WORDS_FILE = Path(__file__).with_name("data_location.json")
DRIVE_REMOTE = 4            # GetDriveTypeW: DRIVE_REMOTE


def words():
    try:
        data = json.loads(WORDS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return {k: [str(v) for v in data.get(k) or []] for k in
            ("cloud_folder_names", "cloud_environment_variables", "network_filesystems")}


def _windows_drive_type(root):
    import ctypes
    return ctypes.windll.kernel32.GetDriveTypeW(root)


def _linux_mounts():
    """[(mount point, file system type)] from /proc/mounts; [] when it cannot be read."""
    out = []
    try:
        for line in Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) >= 3:
                out.append((parts[1].replace("\040", " "), parts[2]))
    except OSError:
        pass
    return out


def problems(path, drive_type=None, mounts=None, environ=None, windows=None):
    """What makes this folder a poor home for the data: on a network share, or inside a cloud-synced folder."""
    found = []
    windows = (os.name == "nt") if windows is None else windows
    path = str(path)
    if windows == (os.name == "nt"):
        path = os.path.abspath(path)
    environ = os.environ if environ is None else environ
    w = words()
    if windows:
        if path.startswith("\\\\") or path.startswith("//"):
            found.append({"kind": "network", "why": "the data folder is on a network share (a UNC path)"})
        else:
            root = os.path.splitdrive(path)[0] + "\\"
            try:
                kind = (drive_type or _windows_drive_type)(root)
            except (OSError, AttributeError):
                kind = None
            if kind == DRIVE_REMOTE:
                found.append({"kind": "network", "why": f"the data folder is on a mapped network drive ({root})"})
    else:
        best = ""
        fs = ""
        for point, kind in (mounts if mounts is not None else _linux_mounts()):
            norm = point.rstrip("/") or "/"
            if (path == norm or path.startswith(norm.rstrip("/") + "/")) and len(norm) >= len(best):
                best, fs = norm, kind
        if fs.lower() in {n.lower() for n in w["network_filesystems"]}:
            found.append({"kind": "network", "why": f"the data folder is on a network file system ({fs})"})
    lowered = path.replace("\\", "/").lower()
    parts = [p for p in lowered.split("/") if p]
    names = [n.lower() for n in w["cloud_folder_names"]]
    hit = next((n for n in names if any(p == n or p.startswith(n + " - ") or p.startswith(n + "-") for p in parts)), None)
    if hit is None:
        for var in w["cloud_environment_variables"]:
            base = str(environ.get(var) or "").replace("\\", "/").rstrip("/").lower()
            if base and (lowered == base or lowered.startswith(base + "/")):
                hit = var
                break
    if hit:
        found.append({"kind": "cloud", "why": f"the data folder is inside a cloud-synced folder ({hit})"})
    return found


def sentence(found):
    return "; ".join(f["why"] for f in found) + ". Keep the data on a local disk, one VALIQE process per data folder"
