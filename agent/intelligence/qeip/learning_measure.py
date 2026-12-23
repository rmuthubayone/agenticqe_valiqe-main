"""
Learning measure (NEW-77): what the project's verified fixes are worth, measured by replaying past builds, kept per run
and shown on Build > Build trend.

    job        kind "learning" (rights build.run, the pipeline lane beside builds): agent/src/replay_builds.py "learning"
               builds the chosen tests twice from their crawls - the verified fixes not shown, then shown, each test never
               shown its own fixes - build only, nothing against the application, nothing written to the project's
               framework (the replay publishes into its own folder), the same settings for both builds. Supervision is
               off for both, so Claude is asked nothing to check or fix; the model settings of the installation decide
               what each stage asks, and Claude is used only where they send a stage to it.
    tests      the person's picks, or the last N built tests, of the project's own: a test with no crawl, or never built
               in the project, is skipped with the reason
    measure    one row per run in the platform database (learning_measures): date, project, the tests, the store's
               verified-fix count, and replay_builds.evaluate()'s figures - quality per stage (understood, placed,
               automated, reused), cost (calls, tokens, seconds, the local model and Claude apart), corrections_held
               and mistakes_repeated - learning off against on. A figure a build did not record is None ("not
               recorded"), never 0.
    schedule   setting learning.measure_days (0, off, by default): the last learning.measure_tests built tests every N
               days, with no person present - refused cleanly (an event, shown on Build trend) when the model limit is
               reached or a build is running
    screen     section(): the latest measure and its trend, the store's verified fixes, the builds since the last
               measure; learning.baseline_cases says how few tests are too few to call it a baseline

Usage (api.Platform):
    p.learning_measure.start({"app": "shop", "last": 10}, actor="ann")      # the job id
    p.learning_measure.section(by="day", days=0)
"""

import json
import shutil
import threading
import time
from pathlib import Path

from qeip import job_kinds
from qeip.name_words import words
from qeip.build_review import MAX_JOBS, BuildReview, period_start
from qeip.commands import load_pipeline_module
from qeip.jobs import python_exe
from qeip.projects import DEFAULT, current, job_project
from qeip.usage import QuotaReached

KIND = "learning"
EVALUATION = "evaluation.json"
CASES = "cases.json"
MAX_TESTS = 200
FIGURE_SUMS = ("corrections_held", "mistakes_repeated", "local_calls", "local_tokens", "local_seconds",
               "claude_calls", "claude_tokens", "claude_seconds")
META_LAST = "learning_measure_last:"
META_REFUSED = "learning_measure_refused:"
MAX_FIX_ROWS = 200
MAX_BUILD_ROWS = 100


def _value(figure):
    """A figure of the evaluation as stored: None when the build did not record it (never 0)."""
    return None if figure is None or figure == "not recorded" else figure


def _cell(cell):
    return {"off": _value(cell.get("before")), "on": _value(cell.get("after")),
            "difference": _value(cell.get("difference"))}


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _sums(raw_stages, figure):
    """A test's figure, off and on, added over the stages BOTH builds recorded: {"off", "on", "stages" (those added),
    "left_out" (the others and why)}. A stage one build did not record is left out of both sides, never counted as 0
    on one side and a number on the other; None when no stage was recorded in both."""
    used, left, off, on = [], [], 0, 0
    for stage, figures in raw_stages.items():
        cell = figures.get(figure)
        if cell is None:
            continue
        before, after = _value(cell.get("before")), _value(cell.get("after"))
        if _number(before) and _number(after):
            used.append(stage)
            off += before
            on += after
        elif before is None and after is None:
            left.append(f"{stage} not recorded in either build")
        else:
            left.append(f"{stage} not recorded in the learning {'off' if before is None else 'on'} build")
    return {"off": round(off, 1) if used else None, "on": round(on, 1) if used else None,
            "stages": used, "left_out": left}


def _total(per_test, figure):
    """{"off", "on", "difference", "tests", "per_test_off", "per_test_on", "stages", "left_out"} over the tests that
    recorded the figure in both builds; None when no test did. "stages" and "left_out" say what it was added over."""
    found = [t[figure] for t in per_test.values() if t.get(figure) and t[figure]["off"] is not None]
    if not found:
        return None
    off, on, n = round(sum(f["off"] for f in found), 1), round(sum(f["on"] for f in found), 1), len(found)
    return {"off": off, "on": on, "difference": round(on - off, 1), "tests": n,
            "per_test_off": round(off / n, 1), "per_test_on": round(on / n, 1),
            "stages": sorted({s for f in found for s in f["stages"]}),
            "left_out": sorted({x for t in per_test.values() if t.get(figure) for x in t[figure]["left_out"]})}


def digest(evaluation, built, skipped=()):
    """The stored form of replay_builds.evaluate()'s result: {"compared", "warnings", "tests", "skipped", "stages"
    (the total per stage, off / on / difference), "per_test" (every figure of every stage, off / on), "per_test_sums"
    (per test, over the stages both builds recorded), "headline" (the figures of the Build trend), "not_recorded"}.
    "not recorded" becomes None everywhere."""
    settings = evaluation.get("settings") or {}
    compared = bool(settings.get("compared"))
    raw = evaluation.get("tests") or {}
    per_test = {test: {stage: {figure: _cell(cell) for figure, cell in figures.items()
                               if _value(cell.get("before")) is not None or _value(cell.get("after")) is not None}
                       for stage, figures in stages.items()}
                for test, stages in raw.items()}
    sums = {test: {figure: _sums(stages, figure) for figure in FIGURE_SUMS} for test, stages in raw.items()}
    totals = {stage: {figure: {"off": _value(c.get("before")), "on": _value(c.get("after")),
                               "difference": _value(c.get("difference")), "tests": c.get("tests")}
                      for figure, c in figures.items()} for stage, figures in (evaluation.get("total") or {}).items()}
    return {"compared": compared,
            "warnings": list(settings.get("differences") or []) + [f"not recorded: {m}" for m in
                                                                   settings.get("not_recorded") or []],
            "tests": list(built), "compared_tests": sorted(per_test), "skipped": list(skipped),
            "stages": totals, "per_test": per_test, "per_test_sums": sums,
            "headline": {figure: _total(sums, figure) for figure in FIGURE_SUMS} if compared else
                        {figure: None for figure in FIGURE_SUMS},
            "not_recorded": list(evaluation.get("not_recorded") or [])}


class LearningMeasure:
    def __init__(self, platform):
        self.p = platform
        self._lock = threading.Lock()    # one start at a time: the check of what runs and the submit

    # ---------------- the pipeline's own modules ----------------

    def _learning_store(self):
        return load_pipeline_module(self.p.paths.src / "learning_store.py")

    def store_folder(self):
        """The project's learning store (learning_store.store_dir's default: its workspace's learning/)."""
        return Path(self.p.paths.workspace) / "learning"

    def _scoped(self):
        """learning_store.project_records of the request's project (projects.job_project: the project its jobs learn
        in), or None when the store cannot be read: a count that is not known is never 0."""
        try:
            return self._learning_store().project_records(job_project({"project": current()}), self.store_folder())
        except Exception:                # noqa: BLE001 - a screen never fails over the store
            return None

    def verified(self):
        """The verified fixes the project's builds are shown [{id, test, stage, answer, corrected, by}] - never another
        project's, nor one that keeps no application (unassigned) - or None when the store cannot be read."""
        found = self._scoped()
        return None if found is None else [
            {"id": r.get("id"), "test": r.get("test"), "stage": r.get("stage"), "answer": r.get("answer"),
             "corrected": r.get("corrected"), "by": r.get("by")} for r in found["shown"]]

    def unassigned(self):
        """How many verified fixes keep no application (learning_store.assignable): shown to no build until an owner
        assigns them (learning_store.py --assign-app); None when the store cannot be read."""
        found = self._scoped()
        return None if found is None else len(found["unassigned"])

    # ---------------- which tests ----------------

    def built_tests(self):
        """[(test, application)] of the project's built tests, the most recently built first."""
        out, seen = [], set()
        for job in self.p.store.list_jobs(kind="build", status="DONE", limit=MAX_JOBS, project=current()):
            for test in BuildReview.tests_of(job):
                if test and test not in seen:
                    seen.add(test)
                    out.append((test, job.get("app")))
        return out

    def cases(self, app=None, tests=None, last=None):
        """{"eligible": [{test, app, file, crawl}], "skipped": [{test, why}]} for the picked tests (or the last N built
        tests, of an application when given). Never a test of another project: only its own test cases count."""
        files = {t["name"]: t["file"] for t in self.p.commands.test_cases()}
        built = dict(self.built_tests())
        names = list(dict.fromkeys(tests)) if tests else [t for t, a in self.built_tests() if not app or a == app]
        limit = None if tests else max(1, min(int(last or 10), MAX_TESTS))
        eligible, skipped, crawls = [], [], {}
        for test in names:
            if limit is not None and len(eligible) >= limit:
                break
            owner = app or built.get(test)
            why = None
            if test not in files:
                why = "not a test case of this project"
            elif test not in built:
                why = "no stored build: it has not been built in this project"
            elif not owner:
                why = "its build names no application"
            elif test not in (self.p.app_data.owned(owner) or set()):
                why = f"not a test case of {owner}"
            else:
                if owner not in crawls:
                    source = self.p.app_data.source(owner)
                    crawls[owner] = str(source["folder"]) if source else None
                if not crawls[owner]:
                    why = f"no crawl of {owner}"
            if why:
                skipped.append({"test": test, "why": why})
            else:
                eligible.append({"test": test, "app": owner, "file": str(files[test]), "crawl": crawls[owner]})
        return {"eligible": eligible, "skipped": skipped}

    # ---------------- the job ----------------

    def active_job(self, kinds=(KIND,)):
        """The project's queued or running job of these kinds, or None: every one, not those among the newest 20
        (NEW-214)."""
        return next((j for kind in kinds for j in self.p.store.active_jobs(kind=kind, project=current())), None)

    def start(self, req, actor="local"):
        """Queue the measure; the job id. ValueError({field: plain message}) for anything that cannot run: no tests to
        measure, no framework, a measure already queued. Reached through Platform.submit("learning", ...), the one
        way every job starts: that is where the project's model limit (QuotaReached) is checked."""
        req = req if isinstance(req, dict) else {}
        errors = {}
        app = req.get("app") or None
        if app is not None and app not in self.p.apps.names():
            errors["app"] = f"no application {app}"
        tests = req.get("tests")
        if tests is not None and (not isinstance(tests, list) or not all(isinstance(t, str) for t in tests)):
            errors["tests"] = "a list of test names"
        last = req.get("last")
        if last is not None and (isinstance(last, bool) or not isinstance(last, int) or not 1 <= last <= MAX_TESTS):
            errors["last"] = f"a number of tests from 1 to {MAX_TESTS}"
        if not errors and not tests and last is None:
            errors["tests"] = "choose test cases, or the last number of built tests"
        if errors:
            raise ValueError(errors)
        found = self.cases(app, tests or None, last)
        if not found["eligible"]:
            why = "; ".join(f"{s['test']}: {s['why']}" for s in found["skipped"][:5]) or "no test has been built here"
            raise ValueError({"tests": f"no test can be measured ({why})"})
        framework = self.p._framework_req({"app": found["eligible"][0]["app"]})
        errors = {}
        framework_app, target = self.p.commands._chosen_framework(       # the one rule of which framework map a job builds for
            framework, self.p.agent_cfg.effective("orchestrator").get("framework"), errors, "framework")
        if errors:
            raise ValueError(errors)
        names = [c["test"] for c in found["eligible"]]
        with self._lock:              # the check of what is running and the submit are one step: two starts never both pass
            busy = self.active_job(("build", KIND))
            if busy:
                raise ValueError({"job": f"job {busy['id']} ({job_kinds.word(busy['kind'])}) is running: a measure "
                                         "starts when it has finished"})
            folder = self.p.frameworks.records.folder("learning_measures") / time.strftime("%Y%m%d-%H%M%S")
            while folder.exists():                # two in one second: the time to the millisecond
                folder = folder.with_name(words().finer_time())
                time.sleep(0.001)
            folder.mkdir(parents=True)
            try:
                (folder / CASES).write_text(json.dumps([{"test_case": c["file"], "crawl": c["crawl"]}
                                                        for c in found["eligible"]], indent=2), encoding="utf-8")
                argv = [python_exe(self.p.paths.repo), str(self.p.paths.src / "replay_builds.py"), "learning",
                        "--tree", str(self.p.paths.repo), "--out", str(folder), "--supervise", "off",
                        "--cases", str(folder / CASES), "--framework", str(framework_app),
                        "--framework-target", target, "--store", str(self.store_folder()),
                        "--json", str(folder / EVALUATION)]
                fixes = self.verified()
                job_id = self.p.runner.submit(
                    KIND, argv, cwd=self.p.paths.repo, title=f"Measure learning: {len(names)} test(s)", app=app or
                    found["eligible"][0]["app"], params={"app": app, "tests": names, "skipped": found["skipped"],
                                                         "results": str(folder), "framework": framework["publish_framework"],
                                                         "target": target, "scheduled": bool(req.get("scheduled")),
                                                         "fixes": None if fixes is None else len(fixes)})
            except BaseException:
                shutil.rmtree(folder, ignore_errors=True)       # nothing queued: nothing left behind
                raise
        self.p.store.audit("job_started", job_id, after={"kind": KIND, "tests": names, "skipped": len(found["skipped"]),
                                                          **({"by": "schedule"} if req.get("scheduled") else {})},
                         actor=actor)
        return job_id

    def finish(self, job):
        """When the job ends, however it ends: its evaluation becomes a measure row (once) and the replay's folder is
        removed - only what the row needs is kept. A job that wrote no evaluation (cancelled, failed before the builds
        could be compared) stores nothing and says so in its summary."""
        params = job.get("params") or {}
        folder = Path(params.get("results") or "")
        try:
            return self._store(job, params, folder)
        finally:
            if params.get("results"):
                shutil.rmtree(folder, ignore_errors=True)

    def _store(self, job, params, folder):
        project = job.get("project") or DEFAULT
        try:
            evaluation = json.loads((folder / EVALUATION).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.p.store.update_job(job["id"], summary={"note": "no measure was made: the replay wrote no evaluation"})
            return None
        if self.p.store.measure_of_job(project, job["id"]) is not None:
            return None
        body = digest(evaluation, params.get("tests") or [], params.get("skipped") or [])
        fixes = params.get("fixes")
        try:                             # the verified fixes the replay read, as it recorded them
            fixes = json.loads((folder / "learning-on" / "replay_settings.json").read_text(
                encoding="utf-8"))["learning_store"]["verified"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        at = job.get("ended_at") or time.time()
        self.p.store.measure_add(project, at, params.get("app"), job["id"], params.get("tests") or [], fixes, body)
        summary = {"measured": True, "tests": len(body["compared_tests"]), "compared": body["compared"],
                   "skipped": len(body["skipped"]),
                   **({} if body["compared"] else {"note": "the two builds were not built with the same settings: "
                                                           + "; ".join(body["warnings"][:3])})}
        self.p.store.update_job(job["id"], summary=summary)
        self.p.store.event("learning_measured", f"learning measured over {len(body['compared_tests'])} test(s)",
                           ref={"job": job["id"]})
        return summary

    # ---------------- the schedule ----------------

    def settings(self):
        """The request's project's schedule: {"every_days" (0: off), "tests", "baseline"}."""
        def number(key, default):
            try:
                return int(self.p.settings.get(key))
            except (TypeError, ValueError):
                return default
        return {"every_days": max(0, number("learning.measure_days", 0)),
                "tests": max(1, number("learning.measure_tests", 10)),
                "baseline": max(1, number("learning.baseline_cases", 10))}

    def _meta(self, prefix, project):
        try:
            value = json.loads(self.p.store.meta_get(prefix + project) or "null")
        except ValueError:
            value = None
        return value if isinstance(value, dict) else None

    def refusal(self):
        """Why the schedule last did not start ({"at", "why"}), or None - and none once the schedule is off."""
        if not self.settings()["every_days"]:
            return None
        return self._meta(META_REFUSED, current() or DEFAULT)

    def tick(self, now=None):
        """Called with every look of the scheduler: starts each project's measure when its days have passed. Returns
        {project: job id}. Never raises: a refusal is an event once, and Build trend shows it."""
        from qeip.auth import PROJECT
        now = time.time() if now is None else now
        started = {}
        for project in self.p.projects.list():
            pid = project["id"]
            mark = PROJECT.set(pid)
            try:
                job = self._tick_project(pid, now)
                if job:
                    started[pid] = job
            except Exception as exc:     # noqa: BLE001 - one project's measure never stops the others or the scheduler
                self._refuse(pid, f"the scheduled measure failed to start: {exc}", now)
            finally:
                PROJECT.reset(mark)
        return started

    def _tick_project(self, pid, now):
        settings = self.settings()
        if not settings["every_days"]:
            return None
        last = (self._meta(META_LAST, pid) or {}).get("at") or 0
        measured = self.p.store.measures(pid, 1)
        last = max(last, measured[0]["at"] if measured else 0)
        if last and now - last < settings["every_days"] * 86400:
            return None
        try:
            job = self.p.submit(KIND, {"last": settings["tests"], "scheduled": True}, actor="scheduler")[0]
        except QuotaReached as exc:
            return self._refuse(pid, f"not started: {exc.args[0]['quota']}", now)
        except ValueError as exc:
            said = exc.args[0] if exc.args else ""
            return self._refuse(pid, "not started: " + ("; ".join(str(v) for v in said.values())
                                                        if isinstance(said, dict) else str(said)), now)
        self.p.store.meta_set(META_LAST + pid, json.dumps({"at": now, "job": job}))
        self.p.store.meta_set(META_REFUSED + pid, "null")
        return job

    def _refuse(self, pid, why, now):
        """The schedule did not start: kept for the screen and said once as an event. What was said last is kept in the
        database, so neither the row nor the event is written again for the same reason, at the next look or after a
        restart; a new reason is written and said."""
        said = self._meta(META_REFUSED, pid)
        if not said or said.get("why") != why:
            self.p.store.meta_set(META_REFUSED + pid, json.dumps({"at": now, "why": why}))
            self.p.store.event("learning_measure_refused", f"scheduled learning measure {why}", severity="warn")
        return None

    # ---------------- the screen ----------------

    def _measure_row(self, m, by):
        body = m["body"]
        return {"id": m["id"], "at": m["at"], "day": period_start(m["at"], by).isoformat(), "app": m["app"],
                "job": m["job_id"], "fixes": m["fixes"], "tests": len(body.get("compared_tests") or m["tests"]),
                "skipped": len(body.get("skipped") or []), "compared": body.get("compared"),
                "headline": body.get("headline") or {}}

    def builds_since(self, since):
        """The project's finished builds after a time and whether each was shown verified fixes: a build records that
        itself (the report's learning_shown, kept in each test's summary as "examples": how many prompts were given
        examples). A build made before it was recorded is "not recorded" - not "none shown"."""
        rows, total, recorded, shown = [], 0, 0, 0
        for job in self.p.store.list_jobs(kind="build", status="DONE", limit=MAX_JOBS, project=current()):
            at = job.get("started_at") or job.get("created_at") or 0
            if at <= since:
                continue
            total += 1
            by_test = {t.get("test"): t.get("examples") for t in (job.get("summary") or {}).get("tests") or []}
            known = [e for e in by_test.values() if isinstance(e, dict)]
            given = sorted(t for t, e in by_test.items() if isinstance(e, dict) and e.get("prompts"))
            recorded += bool(known)
            shown += bool(given)
            if len(rows) < MAX_BUILD_ROWS:
                rows.append({"build": job["id"], "at": at, "tests": BuildReview.tests_of(job),
                             "recorded": bool(known), "shown": given})
        return {"builds": total, "recorded": recorded, "shown": shown, "not_recorded": total - recorded, "rows": rows}

    def section(self, by="day", days=None, now=None):
        """The Learning section of Build trend: {"latest", "measures" (oldest first, within the period), "store",
        "since", "baseline", "schedule", "running"}."""
        now = time.time() if now is None else now
        pid = current() or DEFAULT
        settings = self.settings()
        all_rows = self.p.store.measures(pid, 200)
        since_at = now - days * 86400 if days else None
        rows = [self._measure_row(m, by) for m in reversed(all_rows) if not since_at or m["at"] >= since_at]
        fixes, unassigned = self.verified(), self.unassigned()
        latest = rows[-1] if rows else None
        used = latest["tests"] if latest else 0
        running = self.active_job()
        return {"latest": latest, "measures": rows,
                "store": {"verified": None if fixes is None else len(fixes), "unassigned": unassigned},
                "since": self.builds_since(all_rows[0]["at"] if all_rows else 0),
                "baseline": {"threshold": settings["baseline"], "tests": used,
                             "too_few": bool(latest) and used < settings["baseline"],
                             "message": "too few test cases to call this a baseline"
                                        if latest and used < settings["baseline"] else None},
                "schedule": {"every_days": settings["every_days"], "on": bool(settings["every_days"]),
                             "tests": settings["tests"], "refused": self.refusal()},
                "running": running["id"] if running else None}

    def measure(self, measure_id):
        """One stored measure with the rows behind its numbers (None when it is not the project's)."""
        return self.p.store.measure_get(current() or DEFAULT, measure_id)

    def fixes(self):
        """The verified fixes behind the store's count (the newest rows the screen opens), None when unreadable."""
        found = self.verified()
        return None if found is None else found[:MAX_FIX_ROWS]
