"""
Insights: Application KPIs (4.6.1) and the intelligence feed (4.6.2).
Every number is computed from evidence the platform already has - the
crawl output, each test's run_report.json and the ledger (jobs, events) -
and comes with the rows behind it. A value with no evidence is None,
never guessed.

KPIs of an application:
    states          states of its current crawl (the one the map shows);
                    pages, page types
    flows           the journeys the crawler follows (config "journeys" and
                    the recordings, recording_reader.py) with their crawled
                    checkpoint pages; coverage = checkpoint pages a built
                    test's route passes through
    pass rate       PASS steps / executed steps (PASS, FAIL, WARN) of each
                    test's latest run (run_report.json)
    coverage        crawled states on a built test's route / all states;
                    per page type too
    health          tests passing / flaky / failing / untested; flaky as
                    Execution › Flakiness & quarantine judges it (flakiness.py:
                    passes and failures among its latest flaky.window live
                    runs since its last successful build)

History: data/kpi_history.json keeps a snapshot per application whenever a
value changes (at most HISTORY_KEEP), taken only when a crawl, build or
run job finishes (never on a read, never while another job of the
application runs); the deltas on the cards and the
feed's "coverage changed" items come from it.

Feed: the ledger's events (jobs, scans, recordings, locator fixes, test
data, readiness) in plain words, plus what the ledger shows between
runs: a test that broke (passed before, fails now) or was fixed, a crawl
that found more or fewer states than the one before, a KPI that moved,
tests to rebuild after a page changed. Newest first; each item links to
the screen with its rows.

Usage:
    ins = Insights(paths, apps, app_data, store, page_scans)
    ins.kpis("shop"); ins.feed(app="shop", limit=50)
"""

import os
import threading
import time

from qeip.app_data import FAILED_RESULTS
from qeip import app_figures, job_kinds, job_outcome
from qeip.config import read_json, write_json
from qeip.db import equals_or_null
from qeip.links import hash_link
from qeip.projects import AppRecords, current


FLAKY_WINDOW = 5
HISTORY_KEEP = 200
# NEW-54: the job kinds whose files feed the KPIs (data: a kind a project adds to jobs.LANES that changes them goes here)
BUSY_LOG_EVERY = 60      # seconds between two kpi_busy_failed events of one application
KPI_JOB_KINDS = ("crawl", "build", "run", "suite", "scenario", "e2e")
FEED_JOBS = 300          # jobs read for the feed's derived items


def _pct(part, whole):
    return round(100.0 * part / whole, 1) if whole else None


class Insights:
    def __init__(self, paths, apps, app_data, store, page_scans):
        self.paths, self.apps, self.app_data = paths, apps, app_data
        self.store, self.page_scans = store, page_scans
        self.history_file = paths.data / "kpi_history.json"
        self.records = AppRecords(paths.data)     # the platform files them by project and application (SEC-42)
        self._lock = threading.Lock()
        self._busy_logged = {}     # app -> when kpi_busy_failed was last logged
        self.run_history = None    # set by the platform: the run history Reports and Telemetry read
        self.flakiness = None      # set by the platform: one definition of a flaky test (4.5.5)

    # ============================================================
    # Test results from the ledger
    # ============================================================

    def _run_history(self):
        """{test: [(ended_at, status, job id)]} oldest first, from run jobs' summaries; {test: last good build at}."""
        runs, builds = {}, {}
        for job in reversed(self.store.list_jobs(kind="run", limit=FEED_JOBS, project=current())):
            if job["status"] not in ("DONE", "FAILED"):
                continue
            for t in (job.get("summary") or {}).get("tests") or []:
                status = t.get("run") if t.get("run") in ("PASS", "FAIL") else t.get("status")
                if t.get("test") and status:
                    runs.setdefault(t["test"], []).append((job.get("ended_at") or job["created_at"], status, job["id"]))
        for job in self.store.list_jobs(kind="build", status="DONE", limit=FEED_JOBS, project=current()):
            for t in (job.get("summary") or {}).get("tests") or []:
                if t.get("test") and t.get("status") not in FAILED_RESULTS:
                    at = job.get("ended_at") or job["created_at"]
                    builds[t["test"]] = max(builds.get(t["test"], 0), at)
        return runs, builds

    def _health(self, tests, runs, builds, app=None):
        judged = {r["test"]: r for r in self.flakiness.report(app)["tests"]} if self.flakiness else {}
        rows = []
        for t in tests:
            if self.flakiness:
                j = judged.get(t["test"]) or {"state": None, "results": []}
                flaky = j["state"] == "flaky"
                since = [(r["at"], r["result"], r["job"]) for r in j["results"]]
            else:
                since = [r for r in runs.get(t["test"], []) if r[0] >= builds.get(t["test"], 0)][-FLAKY_WINDOW:]
                statuses = {s for _, s, _ in since}
                flaky = bool(statuses & {"PASS"}) and bool(statuses & set(FAILED_RESULTS))
            if not t["result"]:
                state = "untested"
            elif flaky:
                state = "flaky"
            elif t["result"] in FAILED_RESULTS:
                state = "failing"
            else:
                state = "passing"
            rows.append({"test": t["test"], "state": state, "result": t["result"], "mode": t["mode"],
                         "at": t["at"], "built": t["built"],
                         "recent": [{"at": a, "status": s, "job": j} for a, s, j in since]})
        return rows

    # ============================================================
    # KPIs (4.6.1)
    # ============================================================

    def _flows(self, app, src, covered):
        """Journeys of the crawl config (and recordings) with their crawled checkpoint pages."""
        entries = self.app_data.page_entries(src) if src else []
        pages_by_journey = {}
        for e in entries:
            if e.get("journey"):
                pages_by_journey.setdefault(e["journey"], []).append(e)
        defined = []
        try:
            config = self.page_scans.config(app, "default")
            defined = [j for j in config.get("journeys") or [] if isinstance(j, dict) and j.get("name")]
        except Exception:      # an unreadable config: the crawled journeys are still listed
            pass
        names = [j["name"] for j in defined] + [n for n in pages_by_journey if n not in {j["name"] for j in defined}]
        by_name = {j["name"]: j for j in defined}
        flows = []
        for name in names:
            pages = pages_by_journey.get(name, [])
            folders = [p.get("folder") for p in pages]
            touched = [f for f in folders if covered.get(f)]
            j = by_name.get(name, {})
            flows.append({
                "flow": name, "source": "recording " + j["source"] if j.get("source") else ("config" if j else "crawl"),
                "checkpoints": len([s for s in j.get("steps") or [] if "crawl" in s]) or None,
                "pages_crawled": len(folders), "pages_on_test_routes": len(touched),
                "coverage": _pct(len(touched), len(folders)),
                "pages": [{"folder": f, "tests": sorted({t for ts in covered.get(f, {}).values() for t in ts})}
                          for f in folders],
                "tests": sorted({t for f in touched for ts in covered[f].values() for t in ts}),
            })
        flows.sort(key=lambda f: (-(f["coverage"] or -1), f["flow"]))
        return flows

    def kpis(self, app, snapshot=False, source=None):
        crawl = app_figures.crawl_figures(self.app_data, app)      # PF-C: the one calculation the portfolio and Reports read
        src, crawled = crawl["src"], crawl["crawled"]
        covered, _ = self.app_data.covered_with_carried(app)
        tests = self.app_data.test_statuses(self.app_data.tests_by_app().get(app, []))
        runs, builds = self._run_history()
        health = self._health(tests, runs, builds, app)

        # pass rate: each test's latest run, from the shared run history (pipeline, framework-suite and scenario runs);
        # a test whose only run is a run_report.json outside the platform keeps that report's counts
        latest = self.app_data.latest_runs(app, tests, self.run_history)
        passed = app_figures.pass_figures(latest, leave_out=self.flakiness.quarantined() if self.flakiness else ())
        steps, pass_rows, covered_rows = passed["steps"], passed["pass_rows"], crawl["covered_rows"]
        run_at = [r["at"] for r in latest.values() if r.get("at")]
        run_modes = {r.get("mode") for r in latest.values() if r.get("mode")}

        # coverage per page type
        types = {}
        for e in crawled:
            kind = e.get("page_type") or "(no type)"
            row = types.setdefault(kind, {"type": kind, "pages": 0, "states": 0, "covered": 0, "pages_with_tests": 0})
            row["pages"] += 1
            row["states"] += e.get("states") or 0
            n = len(covered.get(e.get("folder"), {}))
            row["covered"] += n
            row["pages_with_tests"] += 1 if n else 0
        type_rows = sorted(types.values(), key=lambda r: (-r["covered"], -r["pages"]))
        for r in type_rows:
            r["coverage"] = _pct(r["covered"], r["states"])

        flows = self._flows(app, src, covered)
        counts = {k: sum(1 for h in health if h["state"] == k) for k in ("passing", "flaky", "failing", "untested")}
        values = {
            "states": crawl["states"], "pages": crawl["pages"],
            "flows": len(flows), "pass_rate": passed["pass_rate"],
            "tests_passed": passed["tests_passed"], "tests_run": passed["tests_run"],
            "not_run_steps": passed["not_run_steps"], "stopped_early": passed["stopped_early"],
            "coverage": crawl["coverage"], "tests": len(tests), **counts,
        }
        history = self.snapshot(app, values, source) if snapshot else self.history(app)
        # the latest snapshot of a finished job (NEW-55: it carries its source; older rows stay for the chart) whose values
        # differ from today's: what the deltas compare with
        # (ALR-A/KPI-B/REP-C) while a crawl, build or run of the application is active its files are half written:
        # no change is reported against them; the deltas return once the job has finished and its snapshot is taken
        busy = self._busy(app)
        previous = None if busy else next(
            (h for h in reversed(history) if h.get("source") and any(h.get(k) != v for k, v in values.items())), None)
        rebuild = self.page_scans.pending_rebuilds(app)
        return {
            "app": app, "at": time.time(), "values": values,
            "delta": {k: (round(values[k] - previous[k], 1) if previous and isinstance(values[k], (int, float))
                          and isinstance(previous.get(k), (int, float)) else None) for k in values},
            "previous_at": previous["at"] if previous else None, "job_running": busy,
            "evidence": {
                "crawl": {"source": src["id"] if src else None, "at": src["at"] if src else None},
                "runs_at": max(run_at, default=None),
                "run_modes": sorted(run_modes),
            },
            "rows": {"pass_rate": pass_rows, "steps": steps, "covered": covered_rows, "page_types": type_rows,
                     "flows": flows, "health": health},
            "rebuild": rebuild, "routes_older_crawl": crawl["older_crawl"],
            "run_basis": app_figures.LIVE_AND_DRY_RUNS,
            "trend": [{k: h.get(k) for k in ("at", "states", "pass_rate", "coverage", "passing", "failing")}
                      for h in history[-30:]],
        }

    # ---------------- KPI history ----------------

    def _kpi_entries(self, app):
        """{key: [snapshots]} of the keys this request's project may read for the application (its own, and the
        older one filed by the name alone); the old kpi_history.json is read into the database once (ARC-72)."""
        self._import_old_history()
        return self.store.kpi_rows({self.records.key(app), app})

    def _import_old_history(self):
        if not self.history_file.exists():
            return
        with self._lock:
            try:
                data = read_json(self.history_file)
            except (ValueError, OSError):
                return                       # unreadable: left where it is, nothing guessed
            self.store.kpi_import(data, HISTORY_KEEP)
            try:
                os.replace(self.history_file, self.history_file.with_name(self.history_file.name + ".migrated"))
            except OSError:
                pass

    def history(self, app):
        return list(self.records.pick(self._kpi_entries(app), app) or [])

    def snapshot(self, app, values, source=None):
        """Appends the values when one changed since the last snapshot; returns the application's history (the
        request's project's, SEC-42). One row is added to the database; no file is rewritten."""
        with self._lock:
            entries = self._kpi_entries(app)
            items = list(self.records.pick(entries, app) or [])
            last = items[-1] if items else None
            # NEW-55: each snapshot names the job that took it; when a snapshot names its job, an older row without a source never stands for "unchanged"
            if last is None or (source and not last.get("source")) or any(last.get(k) != v for k, v in values.items()):
                item = {"at": time.time(), **values}
                if source:
                    item["source"] = source
                key = self.records.key(app)
                if key not in entries and items:        # the older entry's history moves under the project's key
                    self.store.kpi_import({key: items}, HISTORY_KEEP)
                self.store.kpi_append(key, item, HISTORY_KEEP)
                items = (items + [item])[-HISTORY_KEEP:]
            return items

    def _busy(self, app, skip=None):
        """Whether a job (other than skip) that changes the application's KPI inputs is running: its results are not
        complete. Counts RUNNING jobs of KPI_JOB_KINDS only (no setting says when a queued job is stale, so a waiting
        one holds nothing back). A running job with no application counts when its params name this one, or name
        none (it covers every application). A failure to look is treated as busy, never as idle, and is logged."""
        try:
            for j in self.store.active_jobs():
                if j.get("id") == skip or j.get("status") != "RUNNING" or j.get("kind") not in KPI_JOB_KINDS:
                    continue
                if j.get("app"):
                    if j["app"] == app:
                        return True
                    continue
                params = j.get("params") or {}
                named = params.get("apps") or ([params["app"]] if params.get("app") else [])
                if isinstance(named, str):
                    named = [named]
                if not named or app in named:
                    return True
            return False
        except Exception as exc:
            now = time.monotonic()
            if now - self._busy_logged.get(app, -BUSY_LOG_EVERY) < BUSY_LOG_EVERY:
                return True                 # logged lately: a page read must not write an event each time
            self._busy_logged[app] = now
            try:
                self.store.event("kpi_busy_failed", f"{app}: the running jobs could not be read ({exc}); treated as busy",
                                 app=app, severity="warn")
            except Exception:
                pass
            return True

    def after_job(self, job):
        """Finish hook (crawl, build, run): a snapshot of the job's application, so the feed sees what moved. This
        is the only place a snapshot is taken (a page read never writes); not while another job of it still runs."""
        apps = [job["app"]] if job.get("app") else self.apps.names()
        for app in apps:
            if self._busy(app, skip=job.get("id")):
                continue
            try:
                self.kpis(app, snapshot=True, source=job.get("id"))
            except Exception as exc:     # a KPI that cannot be computed must not stop the job's hooks
                self.store.event("kpi_failed", f"{app}: {exc}", app=app, severity="warn", ref={"job": job["id"]})

    # ============================================================
    # Intelligence feed (4.6.2)
    # ============================================================

    def _event_items(self, app):
        items = []
        jobs, job_apps = {}, {}      # job_apps: the tests of each application, once
        # the request's project's events only (SEC-31)
        events = self.store.project_events(current(), {"app": equals_or_null(app)} if app else None,
                                           order="ts desc", limit=FEED_JOBS)
        own = job_outcome.own_event_jobs(events)
        for e in events:
            ref = e.get("ref") or {}
            kind, sev, msg = e["kind"], e["severity"], e["message"]
            item = {"ts": e["ts"], "app": e.get("app"), "kind": kind, "severity": sev, "title": msg,
                    "detail": None, "link": None}
            job_id = ref.get("job") if isinstance(ref, dict) else None
            if job_id and job_id not in jobs:
                jobs[job_id] = self.store.get_job(job_id)
            job = jobs.get(job_id)
            if kind == "job_finished" and job and (job["id"] in own or (
                    job["kind"] in ("scan", "record", "health") and job["status"] == "DONE")):
                continue      # one line per job (ALR-B): its own event says more (page_scanned, recording_saved, ...)
            if kind == "job_finished" and job:
                word = job_kinds.word(job["kind"])
                done = job["status"] == "DONE"
                item.update(kind=f"{job['kind']}_finished", title=f"{word} {'finished' if done else job['status'].lower()}: "
                            f"{job.get('title') or job['id']}", link=job_kinds.link(job["kind"], job["id"]),
                            detail=_job_detail(job))
                warning = job_outcome.crawl_warning(job)
                if warning:          # some pages unfinished: a warning, not a clean success (ACT-C)
                    item.update(severity="warn", job_warning=warning["text"],
                                out=(job.get("summary") or {}).get("out"),
                                title=f"{word} finished with {warning['text']}: {job.get('title') or job['id']}")
                if job_outcome.stopped(job):             # a job a person cancelled: information, not a warning
                    item["severity"] = "info"
                item["job_status"] = job["status"]       # the Command Center's "Errors only" shows a failed run
                item["job"] = job["id"]                  # ... and finds the run's tests to see a later pass (ALR-C)
                if not item["app"]:
                    item["app"] = job.get("app")
                if not item["app"] and job["kind"] in ("run", "suite", "scenario", "e2e", "build"):
                    # started with no application chosen: its tests say whose it is (FEED-A)
                    if "tests" not in job_apps:
                        job_apps["tests"] = self.app_data.tests_by_app()      # read once for the whole feed
                    owners = self.app_data.apps_of_job(job, job_apps["tests"])
                    if app and owners and app not in owners:
                        continue
                    item["app"] = app if app and owners else (next(iter(owners)) if len(owners) == 1 else None)
            elif kind == "page_scanned":
                item.update(title=f"Page scanned: {msg}", link="#/disc/scan",
                            detail=str(ref["error"])[:300] if ref.get("error") else None)   # the failed scan's reason
            elif kind == "page_scan_saved":
                tests = ref.get("tests_to_rebuild") or []
                item.update(title=f"Page scan saved: {msg}", link="#/disc/scan",
                            detail=f"tests to rebuild: {', '.join(tests)}" if tests else None)
            elif kind in ("recording_saved", "recording_empty"):
                item.update(title=f"Recording {'saved' if kind == 'recording_saved' else 'with nothing saved'}: {msg}",
                            link="#/disc/recorder")
            elif kind == "locator_fixes_reapplied":
                item.update(title=f"Approved locator fixes put back after a build ({msg})", link="#/disc/health/locators")
            elif kind == "test_data_reapplied":
                item.update(title=f"Edited test data put back after a build: {msg}", link="#/build/data")
            elif kind == "crawl_health":
                item.update(title=f"Health check: {msg}", link="#/disc/health")
            elif kind in ("test_quarantined", "test_released", "quarantine_skipped"):
                item.update(title={"test_quarantined": "Quarantined: ", "test_released": "Released from quarantine: ",
                                   "quarantine_skipped": "Quarantined tests "}[kind] + msg, link="#/exec/flaky")
            elif kind == "report_written":
                item.update(title=msg, link="#/ins/reports")
            elif kind == "readiness":
                item.update(title=f"Local readiness: {msg}", link="#/exec/env")
            elif kind in ("ingest_failed", "kpi_failed", "job_lost"):
                item.update(severity="error" if kind != "job_lost" else "warn")
            if app and item["app"] not in (None, app):
                continue      # another application's event (an app-less event is shown for every application)
            items.append(item)
        return items

    def _derived_items(self, app):
        items = []
        # tests that broke or were fixed between two runs
        runs, _ = self._run_history()
        tests = set(self.app_data.tests_by_app().get(app, [])) if app else None
        for test, rows in runs.items():
            if tests is not None and test not in tests:
                continue
            for (a0, s0, _), (a1, s1, job) in zip(rows, rows[1:]):
                if s0 == "PASS" and s1 in FAILED_RESULTS:
                    items.append({"ts": a1, "app": app, "kind": "test_broke", "severity": "error",
                                  "title": f"{test} broke: it passed in the run before, it fails now",
                                  "detail": self._first_failure(job, test), "link": hash_link("exec", "results", test)})
                elif s0 in FAILED_RESULTS and s1 == "PASS":
                    items.append({"ts": a1, "app": app, "kind": "test_fixed", "severity": "info",
                                  "title": f"{test} passes again", "detail": None, "link": hash_link("exec", "results", test)})
        # crawls: more or fewer states than the crawl before into the same output
        last = {}
        for job in reversed(self.store.list_jobs(kind="crawl", app=app, limit=FEED_JOBS, project=current()) if app
                            else self.store.list_jobs(kind="crawl", limit=FEED_JOBS, project=current())):
            s = job.get("summary") or {}
            if job["status"] != "DONE" or s.get("states") is None:
                continue
            before = last.get(s.get("out"))
            if before is not None and s["states"] != before:
                diff = s["states"] - before
                items.append({"ts": job.get("ended_at") or job["created_at"], "app": job.get("app"),
                              "kind": "crawl_change", "severity": "info" if diff > 0 else "warn",
                              "title": f"{abs(diff)} {'new' if diff > 0 else 'fewer'} states in {s.get('out')} "
                                       f"({before} -> {s['states']})",
                              "detail": None, "link": hash_link("disc", "crawl", job["id"])})
            last[s.get("out")] = s["states"]
        # KPIs that moved
        for a in ([app] if app else self.apps.names()):
            hist = self.history(a)
            hist = [h for h in hist if h.get("source")]       # NEW-55: only a finished job's snapshots are compared
            for h0, h1 in zip(hist, hist[1:]):
                for key, label, unit in (("coverage", "Automation coverage", " pts"), ("pass_rate", "Pass rate", " pts"),
                                         ("failing", "Failing tests", "")):
                    v0, v1 = h0.get(key), h1.get(key)
                    if isinstance(v0, (int, float)) and isinstance(v1, (int, float)) and abs(v1 - v0) >= 1:
                        worse = (v1 < v0) if key != "failing" else (v1 > v0)
                        items.append({"ts": h1["at"], "app": a, "kind": "kpi_change",
                                      "severity": "warn" if worse else "info",
                                      "title": f"{label} {'dropped' if v1 < v0 else 'rose'} {abs(round(v1 - v0, 1))}{unit} "
                                               f"({v0} -> {v1})", "detail": None, "link": "#/ins/appkpi"})
        # tests to rebuild
        for test, pages in self.page_scans.pending_rebuilds(app).items():
            latest = max(pages, key=lambda p: p.get("at") or 0)
            items.append({"ts": latest.get("at") or 0, "app": latest.get("app"), "kind": "needs_rebuild",
                          "severity": "warn",
                          "title": f"{test} needs a rebuild: its route passes through "
                                   f"{', '.join(p['page'] for p in pages)}, changed since its build",
                          "detail": latest.get("reason"), "link": "#/build/builds"})
        return items

    def _first_failure(self, job_id, test):
        rows = self.store.rows("step_outcomes", {"job_id": job_id, "test": test, "result": "FAIL"},
                               order="step_no", limit=1)
        if not rows:
            return None
        r = rows[0]
        return f"step {(r.get('detail') or {}).get('label') or r['step_no']}: {(r.get('message') or '')[:200]}"

    def feed(self, app=None, severity=None, kind=None, limit=100, before=None):
        items = self._event_items(app) + self._derived_items(app)
        if severity:
            order = {"info": 0, "warn": 1, "error": 2}
            items = [i for i in items if order.get(i["severity"], 0) >= order.get(severity, 0)]
        if kind:
            items = [i for i in items if i["kind"].startswith(kind)]
        if before:
            items = [i for i in items if (i["ts"] or 0) < before]
        items.sort(key=lambda i: i["ts"] or 0, reverse=True)
        items = _fold_repeats(items)
        kinds = sorted({i["kind"] for i in items})
        return {"items": items[:limit], "more": len(items) > limit, "kinds": kinds,
                "kind_words": {k: job_kinds.event_word(k) for k in kinds}}


def _fold_repeats(items):
    """Identical information lines (same kind, words and application) are shown once, the newest, with how many
    there were in "count" (FEED-C). Warnings, errors and a job's own line are never folded: each is a fact to read."""
    seen, out = {}, []
    for i in items:                                  # newest first
        if i["severity"] != "info" or i.get("job"):
            out.append(i)
            continue
        key = (i["kind"], i["title"], i.get("app"))
        if key in seen:
            seen[key]["count"] += 1
            continue
        seen[key] = i = dict(i, count=1)
        out.append(i)
    return out


def _job_detail(job):
    s = job.get("summary") or {}
    if job["kind"] in ("build", "run"):
        totals = s.get("totals") or {}
        # A failed build names its test, stage and first failing step (ingest.failure_summary).
        failed = []
        for t in s.get("tests") or []:
            f = t.get("failure") if isinstance(t, dict) else None
            if f:
                step = f" at step {f['first_step']}" if f.get("first_step") else ""
                part = (t.get("partial") or {})
                built = f", steps 1-{part['until_step']} built" if part.get("suite") else ""
                failed.append(f"{t['test']}: {f.get('stage')}{step}{built}")
        return "; ".join(failed) or ", ".join(f"{k} {n}" for k, n in totals.items()) or s.get("note")
    if job["kind"] == "crawl":
        if s.get("pages_written"):
            return "pages: " + ", ".join(p["folder"] for p in s["pages_written"])
        if s.get("pages") is not None:
            return f"{s['pages']} pages, {s.get('states')} states"
        return s.get("note")
    if job["kind"] == "record" and s.get("events") is not None:
        return f"{s.get('actions')} actions, {s.get('page_scans')} page scans"
    return None
