"""
Heal history: the same heal across runs, so a proposal can say it was
healed the same way in N runs and the tests passed each time - and
Accept without a person can ask for that (config accept.min_runs).

Kept in the state folder (it outlives the output folders a CI makes for
each build), one entry per run:

    <state_dir>/heals.json
        {"runs": {run id: {"at", "heals": {"<old> -> <new>": passed}}}}

passed: every test that used the heal passed (true), one failed (false),
not known (null). A run is known by its output folder and its first
record's time, so writing its report again (the review page) updates the
same entry. The newest MAX_RUNS runs are kept.

Usage:
    history = HealHistory(".selfheal")
    history.record(run_id(output_dir, records), {("#old", "#new"): True})
    history.of("#old", "#new")      -> {"runs": 3, "passed": 3, "failed": 0}
"""

import json
from pathlib import Path

from selfheal.baseline import Lock, read, write


# ============================================================
# Configuration
# ============================================================

FILE = "heals.json"
MAX_RUNS = 50


def key_of(old, new):
    return f"{old} -> {new}"


def run_id(output_dir, records):
    """The run: its output folder and its first record's time (None for a run with no records)."""

    times = [r.get("at") for r in records or [] if r.get("at")]
    if not times:
        return None
    return f"{Path(output_dir).resolve()}|{min(times)}"


# ============================================================
# History
# ============================================================

class HealHistory:
    def __init__(self, state_dir):
        self.path = Path(state_dir) / FILE
        self.data = None

    def runs(self):
        if self.data is None:
            self.data = read(self.path) or {"runs": {}}
        return self.data["runs"]

    def record(self, run, heals):
        """This run's heals {(old, new): passed}; written only where the state folder exists (a run made it)."""

        if not run or not heals or not self.path.parent.is_dir():
            return
        from time import strftime
        entry = {key_of(old, new): passed for (old, new), passed in heals.items()}
        with Lock(self.path):
            current = read(self.path) or {"runs": {}}
            earlier = current["runs"].get(run) or {}
            current["runs"][run] = {"at": earlier.get("at") or strftime("%Y-%m-%dT%H:%M:%S"),
                                    "heals": {**(earlier.get("heals") or {}), **entry}}
            newest = sorted(current["runs"].items(), key=lambda item: item[1].get("at") or "")[-MAX_RUNS:]
            current["runs"] = dict(newest)
            write(self.path, current)
        self.data = current

    def of(self, old, new):
        """{"runs", "passed", "failed"}: the runs this heal was made in, those where its tests passed, failed."""

        key = key_of(old, new)
        results = [run["heals"][key] for run in self.runs().values() if key in (run.get("heals") or {})]
        return {"runs": len(results), "passed": sum(1 for r in results if r is True),
                "failed": sum(1 for r in results if r is False)}
