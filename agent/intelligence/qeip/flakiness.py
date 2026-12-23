"""
Flakiness and quarantine (4.5.5): tests whose result changes while the test
does not.

Per test, its live runs since the build that last changed the built test (the latest
flaky.window of them; only a change of the built script starts a new window, so a fix is not
mistaken for flakiness and a build before every run does not empty it). A PASS that ran only
some of its steps is left out of the window; a PASS after retries counts as a fail then a pass:
    flips   result changes between consecutive attempts (PASS -> FAIL or back)
    score   flips / (runs - 1), in % (0 = always the same result)
    state   flaky       both passes and failures in the window
            failing     every run failed
            stable      every run passed
            partial     only PASS runs that ran some of their steps (NOT RUN / NOT BUILT): not a full pass
            too few     fewer than flaky.min_runs runs
Failures carry their first failed step, page and triage category: when
every failure stops at the same step for the same reason it is said so (a
real problem is more likely than flakiness); different steps or reasons
point to timing or data.

Quarantine (data/quarantine.json, audited): a quarantined test is left out
of a run of all tests (orchestrator --exclude; unless the run asks for it), and out of the tests-passed figures.
Suggestions: quarantine a flaky test whose score is at least
flaky.quarantine_score; release a quarantined test once its last
flaky.release_after live runs passed.

Usage:
    f = Flakiness(paths, settings, store, app_data, history)
    f.report(app="shop"); f.quarantine("t1", "times out on the size list"); f.release("t1")
"""

import threading
import time

from qeip.app_data import FAILED_RESULTS
from qeip.config import read_json, write_json
from qeip.run_history import step_key


class Flakiness:
    def __init__(self, paths, settings, store, app_data, history):
        self.paths, self.settings, self.store = paths, settings, store
        self.app_data, self.history = app_data, history
        self._lock = threading.Lock()

    @property
    def file(self):
        return self.paths.project_data / "quarantine.json"     # the workspace's own, if it has one

    # ============================================================
    # Quarantine
    # ============================================================

    def quarantined(self):
        return read_json(self.file, {}) or {}

    def quarantine(self, test, reason, actor="local"):
        if test not in self.history.pipeline_tests() and test not in {r["test"] for r in self.history.runs(mode=None)}:
            raise KeyError(test)
        reason = str(reason or "").strip()[:300]
        if not reason:
            raise ValueError({"reason": "say why the test is quarantined"})
        with self._lock:
            data = self.quarantined()
            data[test] = {"at": time.time(), "by": actor, "reason": reason}
            write_json(self.file, data)
        self.store.audit("test_quarantined", test, after={"reason": reason}, actor=actor)
        self.store.event("test_quarantined", f"{test}: {reason}", app=self._app_of(test), severity="warn")
        return data[test]

    def release(self, test, actor="local"):
        with self._lock:
            data = self.quarantined()
            before = data.pop(test, None)
            if before is None:
                raise KeyError(test)
            write_json(self.file, data)
        self.store.audit("test_released", test, before=before, actor=actor)
        self.store.event("test_released", f"{test} is out of quarantine", app=self._app_of(test))
        return before

    def _app_of(self, test):
        for app, tests in self.app_data.tests_by_app().items():
            if app and test in tests:
                return app
        for r in reversed(self.history.runs(mode=None)):     # a framework or scenario test: its runs' application
            if r["test"] == test:
                return r["app"]
        return None

    def run_selection(self, req):
        """A run request of all tests with tests in quarantine: still one batch, with orchestrator --exclude."""
        if req.get("tests") not in (None, "all") or req.get("include_quarantined"):
            return req, []
        others = set(req.get("other_apps") or [])     # another application's tests (Platform._own_tests)
        names = [t["name"] for t in self.app_data.commands.test_cases() if t["name"] not in others]
        held = [n for n in names if n in self.quarantined()]
        if not held:
            return req, []
        if len(held) == len(names):
            raise ValueError({"tests": "every test is in quarantine: pick tests, or include quarantined tests"})
        return dict(req, exclude=held), held

    # ============================================================
    # Report
    # ============================================================

    def report(self, app=None):
        window = self.settings.get("flaky.window")
        min_runs = self.settings.get("flaky.min_runs")
        runs = self.history.runs(mode="live", app=app)
        names = self.history.pipeline_tests(app) | {r["test"] for r in runs}
        builds = self.history.last_changes()
        per_test = {}
        for r in runs:
            if r["at"] >= builds.get(r["test"], 0):
                per_test.setdefault(r["test"], []).append(r)
        # FLK-D: a partial pass (RUN-C) is no evidence either way: left out of the window
        partial_of = {t: sum(1 for r in rs if r.get("ran_of")) for t, rs in per_test.items()}
        per_test = {t: [r for r in rs if not r.get("ran_of")] for t, rs in per_test.items()}
        recent = {t: rs[-window:] for t, rs in per_test.items()}
        failed_jobs = {r["job"] for rs in recent.values() for r in rs if r["result"] in FAILED_RESULTS}
        first = self.history.first_failures(failed_jobs)
        held = self.quarantined()
        rows = []
        for test in sorted(names):
            rs = recent.get(test, [])
            results = [r["result"] for r in rs]
            fails = [r for r in rs if r["result"] in FAILED_RESULTS]
            passes = [r for r in rs if r["result"] == "PASS"]
            # FLK-D: a pass after retries (the result reader's attempts) is a failed attempt, then a pass
            attempts = []
            for r in rs:
                attempts += [False] * ((r.get("attempts") or 1) - 1) * (r["result"] == "PASS") + [r["result"] == "PASS"]
            retried = sum(1 for r in passes if (r.get("attempts") or 1) > 1)
            flips = sum(1 for a, b in zip(attempts, attempts[1:]) if a != b)
            score = round(100.0 * flips / (len(attempts) - 1), 1) if len(attempts) > 1 else None
            if not rs and partial_of.get(test):
                state = "partial"
            elif len(rs) < min_runs:
                state = "too few"
            elif (passes and fails) or retried:
                state = "flaky"
            elif fails:
                state = "failing"
            else:
                state = "stable"
            failures = []
            for r in fails:
                f = first.get((r["job"], test))
                failures.append({"job": r["job"], "at": r["at"], "step": f and f.get("step"), "step_key": f and step_key(f), "page": f and f.get("page"),
                                 "category": f and f.get("category"), "message": ((f and f.get("message")) or "")[:300]})
            signatures = {(f["step_key"], f["category"]) for f in failures if f["step_key"] is not None}
            same = len(fails) >= 2 and len(signatures) == 1
            q = held.get(test)
            last = rs[-self.settings.get("flaky.release_after"):]
            suggest = None
            if not q and state == "flaky" and (score or 0) >= self.settings.get("flaky.quarantine_score"):
                suggest = "quarantine"
            elif q and len(last) >= self.settings.get("flaky.release_after") and all(r["result"] == "PASS" and (r.get("attempts") or 1) == 1 for r in last) \
                    and all(r["at"] > q["at"] for r in last):
                suggest = "release"
            rows.append({
                "test": test, "state": state, "runs": len(rs), "passes": len(passes), "fails": len(fails),
                "flips": flips, "score": score, "retried_passes": retried, "partial_runs": partial_of.get(test, 0), "fail_rate": round(100.0 * len(fails) / len(rs), 1) if rs else None,
                "since_build": builds.get(test), "all_runs": len(per_test.get(test, [])),
                "results": [{"job": r["job"], "at": r["at"], "result": r["result"], "seconds": r["seconds"],
                             "attempts": r.get("attempts") or 1} for r in rs],
                "failures": failures, "same_failure": same,
                "pattern": ("every failure stops at {} ({})".format(*next(iter(signatures))) if same
                            else f"{len(signatures)} different failing steps / reasons" if len(signatures) > 1 else None),
                "quarantine": q, "suggest": suggest,
            })
        order = {"flaky": 0, "failing": 1, "stable": 2, "partial": 3, "too few": 4}
        rows.sort(key=lambda r: (not r["quarantine"], order[r["state"]], -(r["score"] or 0), r["test"]))
        counts = {k: sum(1 for r in rows if r["state"] == k) for k in order}
        counts["quarantined"] = sum(1 for r in rows if r["quarantine"])
        # FLK-C: on a new project most tests have too few runs; "run N more times" is for the most common run count
        # among them (a tie: the fewest runs, so the most runs are asked for), N from flaky.min_runs
        few = [r["runs"] for r in rows if r["state"] == "too few"]
        common = min(sorted(set(few)), key=lambda n: (-few.count(n), n)) if few else None
        too_few = {"tests": len(few), "more_runs": None if common is None else min_runs - common}
        return {"app": app, "window": window, "min_runs": min_runs, "tests": rows, "counts": counts, "too_few": too_few,
                "quarantine_score": self.settings.get("flaky.quarantine_score"),
                "release_after": self.settings.get("flaky.release_after"),
                "orphans": sorted(t for t in held if t not in {x["test"] for x in rows}) if not app else []}
