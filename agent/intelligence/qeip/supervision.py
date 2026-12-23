"""
Supervisor fixes from the platform (agent/src/supervisor.py): undo one, and
the fixes a test's person undid.

A fix undone is never applied to that test again, and the stage it changed
is made again by the next build (supervisor.undo). The pipeline's own
function does the work; this module only checks the request.

Usage:
    undo(paths, "Logged_in", "31", "locate")   # [{"step", "stage", "fix", "problem"}]
    undone(paths, "Logged_in")                 # ["31|choose|frame1:cardNumberInput||", ...]
"""

from qeip.commands import TEST_NAME, load_pipeline_module
from qeip.config import read_json

STAGES = ("route", "plan", "locate", "pages", "generate", "run", "expand")    # expand: earlier builds' checks


def _folder(paths, test):
    if not isinstance(test, str) or not TEST_NAME.fullmatch(test):
        raise ValueError({"test": "not a test name"})
    folder = paths.generated / test
    if not folder.is_dir():
        raise KeyError(test)
    return folder


def undo(paths, test, step, stage=None):
    """Undoes the supervisor's fixes of a test's step (of one stage's check, or all)."""
    folder = _folder(paths, test)
    if not str(step or "").strip():
        raise ValueError({"step": "a step label is needed"})
    if stage not in (None, "", *STAGES):
        raise ValueError({"stage": f"one of {', '.join(STAGES)}"})
    supervisor = load_pipeline_module(paths.src / "supervisor.py")
    found = supervisor.undo(folder, str(step), stage=stage or None)
    return [{"step": f.get("step"), "stage": supervisor.FIX_STAGE.get((f.get("fix") or {}).get("type")),
             "fix": supervisor.fix_id(f), "problem": f.get("problem")} for f in found]


def undone(paths, test):
    """The ids of the fixes undone for a test (supervisor.fix_id)."""
    folder = _folder(paths, test)
    data = read_json(folder / "supervisor" / "undone.json", {}) or {}
    return [entry.get("fix") for entry in data.get("undone") or []]
