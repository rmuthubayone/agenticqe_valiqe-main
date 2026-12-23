"""The Python interpreter a project may choose for its Python test runs (setting run.python, BUG-114): only one inside
the project's framework folder, so a project administrator cannot run another program on the server. Used when the
setting is saved (the portal) and again when a run starts (run_stage)."""

import os
import re
from pathlib import Path

INTERPRETER_NAME = re.compile(r"^(python(\d+(\.\d+)*)?|pythonw)(\.exe)?$", re.IGNORECASE)


def _inside(path, folders):
    for folder in folders:
        try:
            path.relative_to(Path(folder).resolve())
            return True
        except (OSError, ValueError):
            continue
    return False


def refusal(value, folders):
    """Why value (a path) may not be a project's run.python given the framework folders, or None when it may.

    The folder holding it is resolved (symlinks and .. followed) and must be inside a framework folder. The file is
    either a real file there, or - as a Linux venv's bin/python is - a link inside a virtual environment (a
    pyvenv.cfg beside its bin or Scripts folder) to a file that is itself a Python interpreter."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        given = Path(os.path.abspath(text))                  # .. collapsed, the file itself not followed
        parent = given.parent.resolve()                       # a linked folder is followed: where it really is
        target = given.resolve()
    except (OSError, RuntimeError, ValueError):
        return "is not a usable path"
    if not INTERPRETER_NAME.match(given.name) or not INTERPRETER_NAME.match(target.name):
        return "must be a Python interpreter (python, python3, python3.x, python.exe)"
    if not _inside(parent, folders):
        return "must be inside the project's framework folder"
    if target == parent / given.name or _inside(target, folders):
        return None
    if parent.name in ("bin", "Scripts") and (parent.parent / "pyvenv.cfg").is_file():
        return None                                           # a venv's interpreter link to its base Python
    return "must be inside the project's framework folder"
