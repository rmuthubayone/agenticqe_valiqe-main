"""
Where the tests find self-healing (required on the VALIQE server, NEW-83), so no test depends on a sibling folder:

    ensure()           before qeip.config is imported: SELFHEAL_REPO (kept when set) is the first real checkout that
                       has selfheal/editors/locator_store.py - a folder beside the repository or one of its parents,
                       newest first - else a throwaway marker-only fixture (an empty package and an empty
                       locator_store.py, no logic) so a server starts and answers.
    real()             True when SELFHEAL_REPO holds the real editor; a test that writes locators skips otherwise
    fake_selfheal(f)   a folder that looks like the selfheal repository (its package, editor marker and Playwright
                       adapter) for tests about how runs load it
"""

import atexit
import os
import shutil
import tempfile
from pathlib import Path

ENV = "SELFHEAL_REPO"
ROOT = Path(__file__).resolve().parents[2]
MARKER = Path("selfheal") / "editors" / "locator_store.py"
FIXTURE = []                                     # the throwaway marker-only folder, when one was made


def has_editor(folder):
    return (Path(folder) / MARKER).is_file() and (Path(folder) / "selfheal" / "__init__.py").is_file()


def real_editor(folder):
    return has_editor(folder) and (Path(folder) / MARKER).stat().st_size > 0


def candidates():
    """Folders that may hold a real checkout: beside the repository root or beside one of its parents (a worktree
    sits several levels down), newest first."""
    found = []
    for parent in list(ROOT.parents)[:5]:
        try:
            found += [p for p in parent.glob("selfheal*") if p.is_dir()]
        except OSError:
            continue
    return sorted(set(found), key=lambda p: p.stat().st_mtime, reverse=True)


def fake_selfheal(folder):
    """A folder that looks like the selfheal repository (its package, the editor marker and the Playwright adapter)."""
    folder = Path(folder)
    for relative, text in ((Path("selfheal") / "__init__.py", ""), (MARKER, ""),
                           (Path("selfheal") / "adapters" / "playwright" / "js" / "register.js", ""),
                           (Path("selfheal") / "adapters" / "playwright" / "js" / "reporter.js", "")):
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return folder


def ensure():
    """Sets SELFHEAL_REPO when it is not set (see the module docstring); returns the folder."""
    if os.environ.get(ENV):
        return Path(os.environ[ENV])
    for folder in candidates():
        if real_editor(folder):
            os.environ[ENV] = str(folder)
            return folder
    temp = Path(tempfile.mkdtemp(prefix="selfheal-marker-"))
    FIXTURE.append(temp)
    atexit.register(shutil.rmtree, temp, True)
    fake_selfheal(temp)
    os.environ[ENV] = str(temp)
    return temp


def real():
    folder = os.environ.get(ENV)
    return bool(folder) and real_editor(folder)
