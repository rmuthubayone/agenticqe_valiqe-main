"""
Flakiness and quarantine (4.5.5), execution telemetry (4.6.5) and release
readiness with reports (4.6.6) on a hand-made ledger: a build, live and dry
runs with their failed steps.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import time
import unittest

import unittest.mock
from pathlib import Path

import helpers
from qeip import built_tests
from qeip.api import Platform
from qeip.db import starts_with

HOUR = 3600


class QualityTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        # t1 names the demo application's host, so it belongs to demo; it is built (published suite)
        helpers.write(self.paths.repo / "agent" / "input" / "test_cases" / "t1" / "test_case.json",
                      {"objective": "o", "steps": [{"step": 1, "action": "Open https://demo.example.com/"}]})
        helpers.write(self.paths.output / "tests" / "t1.robot", "*** Test Cases ***\nt1\n    No Operation\n")
        self.p = helpers.choose_framework(Platform(self.paths, start_threads=False))   # RUL-25: a run names its framework
        self.now = time.time()
        self.p.settings.save({"flaky.min_runs": 2})      # these tests judge few runs; the default is 5 (FLK-B)

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def build(self, at, test="t1"):
        s = self.p.store
        j = s.create_job("build", app="demo", title="b", command=["x"])
        s.update_job(j, status="DONE", created_at=at - 60, started_at=at - 60, ended_at=at,
                     summary={"tests": [{"test": test, "status": "BUILT"}]})
        return j

    def live_run(self, at, result, fail_step=None, page=None, mode="live", test="t1", seconds=30.0, message="Timeout 30000ms exceeded"):
        s = self.p.store
        j = s.create_job("run", app="demo", title="r", command=["x"], params={"options": {"mode": mode}})
        counts = {"PASS": 5} if result == "PASS" else {"PASS": 3, "FAIL": 1, "NOT RUN": 1}
        s.update_job(j, status="DONE" if result == "PASS" else "FAILED", created_at=at - seconds, started_at=at - seconds,
                     ended_at=at, summary={"tests": [{"test": test, "status": result, "run": result, "seconds": seconds,
                                                      "step_counts": counts}]})
        if fail_step:
            s.add_rows("step_outcomes", [{"job_id": j, "test": test, "step_no": fail_step, "result": "FAIL", "locate": "MATCH",
                                          "message": message, "detail": {"label": str(fail_step), "page": page}}])
        return j

    def history(self):
        """Before the build: a failure (not judged). After: pass, fail at 3, pass, fail at 5 (live), a dry pass."""
        n = self.now
        self.live_run(n - 50 * HOUR, "FAIL", 2, "home")
        self.build(n - 40 * HOUR)
        self.live_run(n - 30 * HOUR, "PASS")
        self.live_run(n - 20 * HOUR, "FAIL", 3, "cart")
        self.live_run(n - 10 * HOUR, "PASS", seconds=20.0)
        self.live_run(n - 5 * HOUR, "FAIL", 5, "checkout", message="locator.waitFor: Timeout 30000ms exceeded")
        self.live_run(n - 4 * HOUR, "PASS", mode="dry")

    # ---------------- 4.5.5 ----------------

    def test_flakiness_and_quarantine(self):
        self.history()
        f = self.p.flakiness
        r = next(x for x in f.report(app="demo")["tests"] if x["test"] == "t1")
        self.assertEqual((r["state"], r["runs"], r["passes"], r["fails"], r["flips"], r["score"]), ("flaky", 4, 2, 2, 3, 100.0),
                         "live runs since the build only")
        self.assertEqual([x["step"] for x in r["failures"]], ["3", "5"])
        self.assertEqual(r["pattern"], "2 different failing steps / reasons")
        self.assertFalse(r["same_failure"])
        self.assertEqual(r["suggest"], "quarantine")

        with self.assertRaises(ValueError):
            f.quarantine("t1", " ")
        with self.assertRaises(KeyError):
            f.quarantine("nope", "x")
        f.quarantine("t1", "times out on checkout")
        req, held = f.run_selection({"tests": "all", "mode": "live"})
        self.assertEqual((req["tests"], req["exclude"], held), ("all", ["t1"], ["t1"]), "a run of all tests leaves it out")
        self.assertNotIn("exclude", f.run_selection({"tests": "all", "include_quarantined": True})[0])
        self.assertEqual(f.run_selection({"tests": ["t1"]})[0], {"tests": ["t1"]}, "picked by name: it runs")
        # (a run of all tests takes built tests only, NEW-102: both of these have a suite)
        with unittest.mock.patch.object(built_tests.BuiltTests, "finder",
                                        lambda self, names=None: (lambda name: (Path("S") / name, 1.0))):
            ids = self.p.submit("run", {"tests": "all"})
        job = self.p.store.get_job(ids[0])
        self.assertEqual((len(ids), job["params"]["tests"], job["params"]["excluded"]), (1, "all", ["t1"]), "still one batch")
        self.assertEqual(job["command"][job["command"].index("--exclude") + 1:], ["t1"])

        for k in range(3):
            self.live_run(time.time() + k + 1, "PASS")
        r = next(x for x in f.report(app="demo")["tests"] if x["test"] == "t1")
        self.assertEqual((r["quarantine"]["reason"], r["suggest"]), ("times out on checkout", "release"))
        f.release("t1")
        self.assertEqual(f.quarantined(), {})
        self.assertEqual([a["action"] for a in self.p.store.rows("audit", {"action": starts_with("test_")})],
                         ["test_released", "test_quarantined"])

    def test_flk_b_two_differing_runs_are_not_judged_by_default(self):
        """FLK-B: the default is 5 runs; a project's own value is kept; no quarantine below it."""
        self.p.settings.save({"flaky.min_runs": None})
        self.assertEqual(self.p.settings.get("flaky.min_runs"), 5)
        self.live_run(self.now - 3 * HOUR, "PASS")
        self.live_run(self.now - 2 * HOUR, "FAIL", 4, "cart")
        r = next(x for x in self.p.flakiness.report(app="demo")["tests"] if x["test"] == "t1")
        self.assertEqual((r["state"], r["suggest"]), ("too few", None))
        self.p.settings.save({"flaky.min_runs": 2})
        r = next(x for x in self.p.flakiness.report(app="demo")["tests"] if x["test"] == "t1")
        self.assertEqual((r["state"], r["score"]), ("flaky", 100.0), "a value the project set is kept")

    def test_flk_c_too_few_runs_says_how_many_more(self):
        min_runs = self.p.settings.get("flaky.min_runs")
        self.assertGreater(min_runs, 1)
        self.assertEqual(self.p.flakiness.report(app="demo")["too_few"], {"tests": 1, "more_runs": min_runs},
                         "a new project: no run yet")
        self.live_run(self.now - 3600, "PASS")
        r = self.p.flakiness.report(app="demo")
        self.assertEqual(r["too_few"], {"tests": 1, "more_runs": min_runs - 1})
        for k in range(min_runs):
            self.live_run(self.now - 3000 + k, "PASS")
        self.assertEqual(self.p.flakiness.report(app="demo")["too_few"], {"tests": 0, "more_runs": None})

    def text_run(self, at, number, text, message):
        s = self.p.store
        j = s.create_job("run", app="demo", title="r", command=["x"], params={"options": {"mode": "live"}})
        s.update_job(j, status="FAILED", created_at=at - 30, started_at=at - 30, ended_at=at,
                     summary={"tests": [{"test": "t1", "status": "FAIL", "run": "FAIL", "seconds": 30.0,
                                         "step_counts": {"PASS": 3, "FAIL": 1}}]})
        s.add_rows("step_outcomes", [{"job_id": j, "test": "t1", "step_no": number,
                   "step_text": text, "result": "FAIL", "locate": "MATCH", "message": message,
                   "detail": {"label": str(number), "page": "cart"}}])
        return j

    def test_a_step_is_known_by_its_text_and_shows_its_newest_message(self):
        """TEL-A: a step that moved from number 3 to 4 stays one row, with the newest message and time."""
        n = self.now
        self.build(n - 10 * HOUR)
        self.text_run(n - 3 * HOUR, 3, "Click  Pay", "old message")
        self.text_run(n - 1 * HOUR, 4, "Click Pay", "new message")
        self.text_run(n - 2 * HOUR, 4, "Click Save", "other step")
        steps = {r["key"]: r for r in self.p.telemetry.trends(app="demo")["steps"]}
        pay = steps["t1 · Click Pay"]
        self.assertEqual((pay["failures"], pay["message"], pay["step"]), (2, "new message", "4"))
        self.assertAlmostEqual(pay["at"], n - 1 * HOUR, delta=5)
        self.assertEqual(steps["t1 · Click Save"]["failures"], 1)
        self.assertEqual(len(steps), 2)

    def test_a_text_that_repeats_in_one_test_stays_two_rows(self):
        n = self.now
        self.build(n - 10 * HOUR)
        s = self.p.store
        j = s.create_job("run", app="demo", title="r", command=["x"], params={"options": {"mode": "live"}})
        s.update_job(j, status="FAILED", created_at=n - 60, started_at=n - 60, ended_at=n - HOUR,
                     summary={"tests": [{"test": "t1", "status": "FAIL", "run": "FAIL", "seconds": 3.0,
                                         "step_counts": {"FAIL": 1}}]})
        s.add_rows("step_outcomes", [{"job_id": j, "test": "t1", "step_no": k, "step_text": "click",
                                      "keyword": "Click Pay", "result": "FAIL", "locate": "MATCH", "message": "m",
                                      "detail": {"label": str(k), "page": "cart"}} for k in (1, 2)])
        keys = sorted(r["key"] for r in self.p.telemetry.trends(app="demo")["steps"])
        self.assertEqual(keys, ["t1 · click Click Pay (step 1)", "t1 · click Click Pay (step 2)"])

    def test_flakiness_pattern_follows_the_same_key(self):
        n = self.now
        self.build(n - 10 * HOUR)
        self.text_run(n - 3 * HOUR, 3, "Click Pay", "a")
        self.text_run(n - 2 * HOUR, 4, "Click Pay", "b")
        r = next(x for x in self.p.flakiness.report(app="demo")["tests"] if x["test"] == "t1")
        self.assertTrue(r["same_failure"])
        self.assertIn("every failure stops at Click Pay", r["pattern"])

    def test_same_failure_is_not_flaky(self):
        n = self.now
        self.build(n - 10 * HOUR)
        self.live_run(n - 3 * HOUR, "FAIL", 4, "cart")
        self.live_run(n - 2 * HOUR, "FAIL", 4, "cart")
        r = next(x for x in self.p.flakiness.report(app="demo")["tests"] if x["test"] == "t1")
        self.assertEqual((r["state"], r["score"], r["suggest"]), ("failing", 0.0, None))
        self.assertTrue(r["same_failure"])
        self.assertIn("every failure stops at step 4", r["pattern"])

    def partial_run(self, at, with_field):
        s = self.p.store
        j = s.create_job("run", app="demo", title="r", command=["x"], params={"options": {"mode": "live"}})
        row = {"test": "t1", "status": "PASS", "run": "PASS", "seconds": 5.0, "step_counts": {"PASS": 3, "NOT RUN": 33}}
        if with_field:
            row["ran_of"] = {"ran": 3, "total": 36}
        s.update_job(j, status="DONE", created_at=at - 5, started_at=at - 5, ended_at=at, summary={"tests": [row]})

    def test_run_c_a_partial_pass_is_not_a_full_pass_in_flakiness(self):
        n = self.now
        self.build(n - 10 * HOUR)
        self.live_run(n - 3 * HOUR, "PASS")
        self.partial_run(n - 2 * HOUR, with_field=True)       # the field written when the run was ingested
        self.partial_run(n - 1 * HOUR, with_field=False)      # an older job: worked out from the same counts
        r = next(x for x in self.p.flakiness.report(app="demo")["tests"] if x["test"] == "t1")
        # FLK-D: the partial passes are left out of the window (and counted beside it)
        self.assertEqual((r["runs"], r["passes"], r["fails"], r["state"], r["partial_runs"]), (1, 1, 0, "too few", 2))

    def build_hash(self, at, digest, test="t1"):
        s = self.p.store
        j = s.create_job("build", app="demo", title="b", command=["x"])
        s.update_job(j, status="DONE", created_at=at - 60, started_at=at - 60, ended_at=at,
                     summary={"tests": [{"test": test, "status": "BUILT", "script_hash": digest}]})

    def test_flk_a_a_build_of_the_same_script_keeps_the_window(self):
        n = self.now
        self.build_hash(n - 10 * HOUR, "aaa")
        self.live_run(n - 9 * HOUR, "PASS")
        self.build_hash(n - 8 * HOUR, "aaa")              # built again, the same script
        self.live_run(n - 7 * HOUR, "FAIL", 3, "cart")
        self.build_hash(n - 6 * HOUR, "aaa")
        r = next(x for x in self.p.flakiness.report(app="demo")["tests"] if x["test"] == "t1")
        self.assertEqual((r["state"], r["runs"], r["flips"]), ("flaky", 2, 1))
        self.build_hash(n - 5 * HOUR, "bbb")              # the script changed: a new window
        r = next(x for x in self.p.flakiness.report(app="demo")["tests"] if x["test"] == "t1")
        self.assertEqual((r["state"], r["runs"]), ("too few", 0))
        self.live_run(n - 4 * HOUR, "PASS")
        self.build_hash(n - 3 * HOUR, "bbb")
        r = next(x for x in self.p.flakiness.report(app="demo")["tests"] if x["test"] == "t1")
        self.assertEqual(r["runs"], 1)

    def test_flk_a_the_build_records_the_hash_of_the_built_script(self):
        from qeip.ingest import script_hash
        script = self.paths.repo / "built.spec.ts"
        script.write_text("test('a', () => {});", encoding="utf-8")
        report = {"outputs": {"suite": str(script)}}
        first = script_hash(report, self.paths.repo)
        self.assertEqual(first, script_hash(report, self.paths.repo))
        script.write_text("test('b', () => {});", encoding="utf-8")
        self.assertNotEqual(first, script_hash(report, self.paths.repo))
        self.assertIsNone(script_hash({"outputs": {"suite": "missing.ts"}}, self.paths.repo))

    def test_flk_a_a_change_of_the_tests_data_or_model_is_a_change_of_the_test(self):
        from qeip.ingest import script_hash
        repo = self.paths.repo
        (repo / "built.spec.ts").write_text("test('a', () => {});", encoding="utf-8")
        (repo / "suite.json").write_text('{"email": "a@x"}', encoding="utf-8")
        (repo / "suite.parts.json").write_text('{"steps": []}', encoding="utf-8")
        report = {"outputs": {"final_suite": str(repo / "built.spec.ts"), "suite": str(repo / "suite.robot"),
                              "data": str(repo / "suite.json")}}
        (repo / "suite.robot").write_text("x", encoding="utf-8")
        base = script_hash(report, repo)
        (repo / "suite.json").write_text('{"email": "b@x"}', encoding="utf-8")       # the data only
        data_changed = script_hash(report, repo)
        self.assertNotEqual(base, data_changed)
        (repo / "suite.parts.json").write_text('{"steps": [{"step": 1}]}', encoding="utf-8")   # a page or locator
        self.assertNotEqual(data_changed, script_hash(report, repo))

    def test_flk_a_a_build_without_a_recorded_script_starts_a_new_window(self):
        n = self.now
        self.live_run(n - 5 * HOUR, "PASS")
        self.build(n - 4 * HOUR)                          # no hash recorded: counted as a change
        r = next(x for x in self.p.flakiness.report(app="demo")["tests"] if x["test"] == "t1")
        self.assertEqual(r["runs"], 0)

    def test_flk_d_a_pass_after_retries_counts_as_a_flip(self):
        n = self.now
        self.build(n - 10 * HOUR)
        self.live_run(n - 3 * HOUR, "PASS")
        s = self.p.store
        j = s.create_job("run", app="demo", title="r", command=["x"], params={"options": {"mode": "live"}})
        s.update_job(j, status="DONE", created_at=n - 2 * HOUR - 5, started_at=n - 2 * HOUR - 5, ended_at=n - 2 * HOUR,
                     summary={"tests": [{"test": "t1", "status": "PASS", "run": "PASS", "seconds": 5.0,
                                         "step_counts": {"PASS": 5}, "attempts": 2}]})
        r = next(x for x in self.p.flakiness.report(app="demo")["tests"] if x["test"] == "t1")
        self.assertEqual((r["state"], r["flips"], r["retried_passes"]), ("flaky", 2, 1))
        self.assertEqual((r["suggest"], r["fails"]), ("quarantine", 0))

    def test_run_c_the_job_list_text_reads_the_field(self):
        from qeip import partial_run
        self.assertEqual(partial_run.ran_of({"PASS": 3, "NOT_BUILT": 2, "NOT RUN": 1}), {"ran": 3, "total": 6})
        self.assertIsNone(partial_run.ran_of({"PASS": 5}))
        self.assertIsNone(partial_run.ran_of(None))
        self.assertIsNone(partial_run.of_test({"run": "FAIL", "step_counts": {"PASS": 1, "NOT RUN": 4}}), "a failure is no partial pass")

    # ---------------- 4.6.5 ----------------

    def test_telemetry(self):
        self.history()
        t = self.p.telemetry.trends(app="demo", days=30, mode="live")
        self.assertEqual((t["totals"]["tests"], t["totals"]["jobs"], t["totals"]["passed"]), (5, 5, 2))
        self.assertEqual(t["totals"]["failed_steps"], 3)
        self.assertEqual(sum(d["tests"] for d in t["days_rows"]), 5)
        self.assertEqual(t["totals"]["step_pass_rate"], round(100 * (2 * 5 + 3 * 3) / (2 * 5 + 3 * 4), 1))
        test = t["tests"][0]
        self.assertEqual((test["test"], test["runs"], test["pass_rate"], test["last_s"]), ("t1", 5, 40.0, 30.0))
        self.assertEqual({p["key"] for p in t["pages"]}, {"home", "cart", "checkout"})
        self.assertEqual(sum(c["failures"] for c in t["causes"]), 3)
        self.assertEqual(self.p.telemetry.trends(app="demo", days=30, mode="dry")["totals"]["tests"], 1)
        self.assertEqual(self.p.telemetry.trends(app="demo", days=30, mode=None)["totals"]["tests"], 6)
        self.assertEqual(self.p.telemetry.trends(app="other", days=30)["totals"]["tests"], 0)

    # ---------------- 4.6.6 ----------------

    def test_the_report_holds_figures_and_no_verdict(self):
        self.history()
        text = self.p.reports.report_html("demo")
        self.assertIn("Report: demo", text)
        self.assertIn("Test stability", text)
        for gone in ("NO-GO", "GO WITH CONDITIONS", "NOT ASSESSABLE", "Release readiness", "Criteria", "verdict"):
            self.assertNotIn(gone, text, gone)
        self.assertEqual(self.p.submit("report", {"app": "demo"}), [])
        files = self.p.reports.reports()
        self.assertEqual(len(files), 1)
        written = (self.paths.exports / files[0]["name"]).read_text(encoding="utf-8")
        self.assertIn("Report: demo", written)
        with self.assertRaises(ValueError):
            self.p.submit("report", {})

    def test_report_schedule(self):
        self.p.settings.save_schedules([{"name": "nightly report", "kind": "report", "app": "demo", "time": "00:00",
                                         "enabled": True}])
        fired = self.p.scheduler.tick(time.localtime())
        self.assertEqual(fired, ["nightly report"])
        files = self.p.reports.reports()
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0]["pdf"] and (self.paths.exports / files[0]["pdf"]).read_bytes()[:4] == b"%PDF", "a PDF beside the HTML")


if __name__ == "__main__":
    unittest.main()
