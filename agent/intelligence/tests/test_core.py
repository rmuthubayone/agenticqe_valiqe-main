"""
Core tests: store, job runner, schema validation, settings, scheduler.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

import helpers  # noqa: F401  (puts the platform on sys.path)
from qeip import schema
from qeip.db import at_least
from qeip.config import Settings
from qeip.jobs import JobRunner, runs_partial
from qeip.scheduler import Scheduler
from qeip.store import Store


def wait_for(cond, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


# ============================================================
# Store
# ============================================================

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "db.sqlite")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_job_lifecycle_and_json_fields(self):
        job_id = self.store.create_job("build", app="a", command=["x", "y"], params={"k": 1})
        self.assertEqual(self.store.get_job(job_id)["status"], "QUEUED")
        self.store.update_job(job_id, status="DONE", summary={"tests": []})
        job = self.store.get_job(job_id)
        self.assertEqual(job["command"], ["x", "y"])
        self.assertEqual(job["params"], {"k": 1})
        self.assertEqual(job["summary"], {"tests": []})
        self.assertEqual([j["id"] for j in self.store.list_jobs(kind="build")], [job_id])
        self.assertEqual(self.store.list_jobs(kind="run"), [])

    def test_update_job_rejects_unknown_fields(self):
        job_id = self.store.create_job("run")
        with self.assertRaises(ValueError):
            self.store.update_job(job_id, nonsense=1)

    def test_ledger_is_append_only_and_counted(self):
        self.store.add_rows("step_outcomes", [{"job_id": "j", "test": "t", "result": "PASS"}])
        with self.assertRaises(ValueError):
            self.store.add_rows("jobs", [{"id": "x"}])
        with self.assertRaises(ValueError):
            self.store.add_rows("step_outcomes", [{"bogus": 1}])
        self.store.audit("config_saved", "x", before={"a": 1}, after={"a": 2})
        counts = self.store.ledger_counts()
        self.assertEqual(counts["step_outcomes"]["count"], 1)
        self.assertEqual(counts["audit"]["count"], 1)
        self.assertEqual(self.store.rows("audit")[0]["after"], {"a": 2})


# ============================================================
# Job runner
# ============================================================

class JobRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "db.sqlite")
        self.runner = JobRunner(self.store, Path(self.tmp.name) / "logs")
        self.finished = []
        self.runner.add_finish_hook("check", lambda job: self.finished.append(job["id"]))

    def tearDown(self):
        self.runner.stop()
        self.store.close()
        self.tmp.cleanup()

    def status(self, job_id):
        return self.store.get_job(job_id)["status"]

    def test_done_failed_log_and_hook(self):
        ok = self.runner.submit("check", [sys.executable, "-c", "print('hello qeip')"], cwd=self.tmp.name)
        bad = self.runner.submit("check", [sys.executable, "-c", "import sys; sys.exit(3)"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(ok) == "DONE" and self.status(bad) == "FAILED"))
        self.assertIn("hello qeip", self.runner.tail(ok))
        self.assertEqual(self.store.get_job(bad)["exit_code"], 3)
        self.assertTrue(wait_for(lambda: set(self.finished) == {ok, bad}))

    def test_pause_waits_for_a_job_picked_but_not_yet_running(self):    # BUG-125
        import threading
        gate, picked = threading.Event(), threading.Event()
        real = self.runner._start_and_wait

        def held(job):                      # the job is picked, not yet RUNNING
            picked.set()
            gate.wait(10)
            self.store.update_job(job["id"], status="RUNNING", started_at=1)
        self.runner._start_and_wait = held
        job = self.runner.submit("check", [sys.executable, "-c", "print(1)"], cwd=self.tmp.name)
        self.assertTrue(picked.wait(5))
        result = []
        t = threading.Thread(target=lambda: result.append(self.runner.pause()))
        t.start()
        t.join(0.5)
        self.assertTrue(t.is_alive(), "pause waits while a job is between pick and RUNNING")
        gate.set()
        t.join(5)
        self.assertEqual(result, [[job]], "the job is then seen as running")
        self.runner._start_and_wait = real
        self.runner.resume()

    def test_a_job_still_starting_when_the_pause_wait_runs_out_counts_as_running(self):    # BUG-125
        import threading
        gate, picked = threading.Event(), threading.Event()
        real = self.runner._start_and_wait

        def held(job):                      # picked, and still not RUNNING when the wait ends
            picked.set()
            gate.wait(10)
            self.store.update_job(job["id"], status="RUNNING", started_at=1)
        self.runner._start_and_wait = held
        job = self.runner.submit("check", [sys.executable, "-c", "print(1)"], cwd=self.tmp.name)
        self.assertTrue(picked.wait(5))
        try:
            self.assertEqual(self.runner.pause(wait=0.2), [job], "a restore then refuses instead of going ahead")
        finally:
            gate.set()
            self.runner._start_and_wait = real
            self.runner.resume()

    def test_a_job_is_not_started_when_the_disk_is_too_full(self):    # BUG-124
        self.runner.disk_hook = lambda: "the disk is nearly full: 10 MB free"
        job = self.runner.submit("check", [sys.executable, "-c", "print('ran')"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(job) == "FAILED"))
        self.assertIn("nearly full", self.store.get_job(job)["summary"]["note"])
        self.assertIn("not started", self.runner.tail(job))
        self.assertNotIn("ran", self.runner.tail(job).replace("not started", ""))
        self.runner.disk_hook = lambda: None
        ok = self.runner.submit("check", [sys.executable, "-c", "print('ran')"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(ok) == "DONE"))

    def test_pauses_nest_and_the_last_resume_starts_jobs_again(self):    # BUG-123
        self.runner.pause()
        self.runner.pause()
        self.runner.resume()
        self.assertTrue(self.runner._paused)
        self.runner.resume()
        self.assertFalse(self.runner._paused)

    def test_after_waits_for_a_successful_job(self):
        bad = self.runner.submit("check", [sys.executable, "-c", "import sys; sys.exit(1)"], cwd=self.tmp.name)
        skipped = self.runner.submit("check", [sys.executable, "-c", "print('x')"], cwd=self.tmp.name, after=bad)
        good = self.runner.submit("check", [sys.executable, "-c", "print('y')"], cwd=self.tmp.name)
        runs = self.runner.submit("check", [sys.executable, "-c", "print('z')"], cwd=self.tmp.name, after=good)
        self.assertTrue(wait_for(lambda: self.status(runs) == "DONE"))
        self.assertEqual(self.status(skipped), "CANCELLED")
        self.assertIn("ended FAILED", self.store.get_job(skipped)["summary"]["note"])
        self.assertNotIn(skipped, self.finished, "a skipped job has nothing to ingest")

    def test_after_waits_for_a_job_in_another_lane(self):
        # a build into a Playwright framework and its run: lanes pipeline and suite
        slow = self.runner.submit("build", [sys.executable, "-c", "import time; time.sleep(1.5); print('built')"],
                                  cwd=self.tmp.name)
        runs = self.runner.submit("suite", [sys.executable, "-c", "print('ran')"], cwd=self.tmp.name, after=slow)
        self.assertTrue(wait_for(lambda: self.status(runs) in ("DONE", "CANCELLED", "FAILED")))
        self.assertEqual((self.status(slow), self.status(runs)), ("DONE", "DONE"), "it waited, then ran")
        self.assertLess(self.store.get_job(slow)["ended_at"], self.store.get_job(runs)["started_at"])

    def test_a_framework_run_after_passing_discovery_rounds_does_not_run_the_tests_again(self):
        # The rounds' last round ran the tests and they passed: a second run would repeat what they change.
        rounds = self.runner.submit("check", [sys.executable, "-c", "print('rounds passed')"], cwd=self.tmp.name)
        again = self.runner.submit("check", [sys.executable, "-c", "print('ran twice')"], cwd=self.tmp.name,
                                   after=rounds, params={"after_discovery": rounds})
        built = self.runner.submit("check", [sys.executable, "-c", "print('built')"], cwd=self.tmp.name)
        runs = self.runner.submit("check", [sys.executable, "-c", "print('the run')"], cwd=self.tmp.name,
                                  after=built, params={"after_build": built})
        self.assertTrue(wait_for(lambda: self.status(runs) == "DONE" and self.status(again) == "CANCELLED"))
        self.assertIn("already ran these tests", self.store.get_job(again)["summary"]["note"])
        self.assertNotIn("ran twice", self.runner.tail(again) or "")
        self.assertNotIn(again, self.finished, "nothing ran, nothing to ingest")
        self.assertEqual(self.status(runs), "DONE", "a run after a build alone (no rounds) still runs")

    def test_a_discovery_run_starts_after_a_build_that_published_its_partial_tests(self):
        discovery = {"params": {"options": {"discover": 3}}}
        partial = {"status": "ERROR", "partial": {"suite": "Tests/a.robot"}}
        built = {"status": "BUILT"}
        failed = lambda *tests: {"status": "FAILED", "summary": {"tests": list(tests)}}
        self.assertTrue(runs_partial(discovery, failed(partial, built)))
        self.assertFalse(runs_partial({"params": {"options": {"discover": 0}}}, failed(partial)), "no discovery")
        self.assertFalse(runs_partial(discovery, failed(partial, {"status": "ERROR", "partial": {}})),
                         "a test with nothing built")
        self.assertFalse(runs_partial(discovery, {"status": "CANCELLED", "summary": {"tests": [partial]}}))
        self.assertFalse(runs_partial(discovery, failed()), "no test reported")

    def test_new110_a_job_whose_loaders_still_run_is_finishing_and_its_end_is_announced_after_them(self):
        import threading
        hold, inside = threading.Event(), threading.Event()
        def slow(job):
            inside.set()
            hold.wait(20)
        self.runner.add_finish_hook("slowcheck", slow)
        job = self.runner.submit("slowcheck", [sys.executable, "-c", "print('x')"], cwd=self.tmp.name)
        try:
            self.assertTrue(inside.wait(20), "the loaders started")
            self.assertEqual(self.status(job), "DONE", "the status is saved first: the loaders read it")
            self.assertTrue(self.runner.finishing(job), "ended, results not in yet")
            self.assertEqual([e for e in self.store.rows("events") if (e.get("ref") or {}).get("job") == job
                              and e["kind"] == "job_finished"], [], "its end is not announced yet")
        finally:
            hold.set()
        self.assertTrue(wait_for(lambda: not self.runner.finishing(job)))
        self.assertTrue([e for e in self.store.rows("events") if (e.get("ref") or {}).get("job") == job
                         and e["kind"] == "job_finished"], "announced once the results are in")
        # a job a worker ended whose loaders have not run is finishing too (finish_pending)
        other = self.store.create_job("check")
        self.store.update_job(other, status="DONE", finish_pending=1)
        self.assertTrue(self.runner.finishing(other))

    def test_env_is_passed(self):
        job = self.runner.submit("check", [sys.executable, "-c", "import os; print(os.environ['QE_X'])"],
                                 cwd=self.tmp.name, env={"QE_X": "value-42"})
        self.assertTrue(wait_for(lambda: self.status(job) == "DONE"))
        self.assertIn("value-42", self.runner.tail(job))

    def test_new26_a_running_build_is_looked_at_and_its_quota_file_is_named_in_its_environment(self):
        from qeip import jobs
        seen = []
        self.runner.progress_hook = lambda job: seen.append(job["id"])
        code = "import os,time; print(os.environ['QE_QUOTA_FILE']); time.sleep(3.2)"
        with unittest.mock.patch.object(jobs, "PROGRESS_SECONDS", 0.2):
            job = self.runner.submit("build", [sys.executable, "-c", code], cwd=self.tmp.name)
            other = self.runner.submit("check", [sys.executable, "-c", "import time; time.sleep(1.2)"],
                                       cwd=self.tmp.name)
            self.assertTrue(wait_for(lambda: self.status(job) == "DONE" and self.status(other) == "DONE"))
        self.assertGreaterEqual(seen.count(job), 2, "looked at while it ran")
        self.assertNotIn(other, seen, "only builds are looked at")
        self.assertIn(f"{job}.quota", self.runner.tail(job))
        self.assertFalse(self.runner.quota_file(job).exists())

    def test_dec33_a_build_stopped_at_the_monthly_limit_is_failed_with_that_reason_on_the_job_and_in_its_log(self):
        from qeip import jobs
        NL = chr(10)
        reason = "this month's model use of project p is at its limit (3 of 2 calls); an administrator can lift the limit"
        self.runner.progress_hook = lambda job: self.runner.quota_file(job["id"]).write_text(reason, encoding="utf-8")
        wait = ("import os,time" + NL + "f=os.environ['QE_QUOTA_FILE']" + NL
                + "for _ in range(150):" + NL + "    if os.path.exists(f): break" + NL + "    time.sleep(0.1)" + NL)
        stops = wait + "print('  [quota] stopped after Plan: limit')" + NL + "raise SystemExit(1)" + NL
        crashes = wait + "raise SystemExit(1)" + NL            # fails for its own reason while the limit is in force
        with unittest.mock.patch.object(jobs, "PROGRESS_SECONDS", 0.2):
            stopped = self.runner.submit("build", [sys.executable, "-c", stops], cwd=self.tmp.name)
            self.assertTrue(wait_for(lambda: self.status(stopped) == "FAILED", timeout=40))
            crashed = self.runner.submit("build", [sys.executable, "-c", crashes], cwd=self.tmp.name)
            self.assertTrue(wait_for(lambda: self.status(crashed) == "FAILED", timeout=40))
        job = self.store.get_job(stopped)
        self.assertEqual(job["summary"]["note"], "stopped: the monthly model limit was reached")
        log = Path(job["log_path"]).read_text(encoding="utf-8")
        self.assertIn("[platform] stopped: the monthly model limit was reached", log)
        self.assertIn("at its limit", log)
        self.assertFalse(self.runner.quota_file(stopped).exists())
        self.assertNotIn("note", self.store.get_job(crashed).get("summary") or {}, "its own failure keeps its own words")

    def test_cancel_running_and_queued(self):
        slow = self.runner.submit("build", [sys.executable, "-c", "import time; time.sleep(60)"], cwd=self.tmp.name)
        queued = self.runner.submit("run", [sys.executable, "-c", "print(1)"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(slow) == "RUNNING"))
        self.assertEqual(self.status(queued), "QUEUED", "build and run share the pipeline lane")
        self.assertTrue(self.runner.cancel(queued))
        self.assertTrue(self.runner.cancel(slow))
        self.assertTrue(wait_for(lambda: self.status(slow) == "CANCELLED"))
        self.assertEqual(self.status(queued), "CANCELLED")
        self.assertFalse(self.runner.cancel(slow))

    def test_crawl_lane_runs_beside_pipeline(self):
        slow = self.runner.submit("build", [sys.executable, "-c", "import time; time.sleep(30)"], cwd=self.tmp.name)
        crawl = self.runner.submit("crawl", [sys.executable, "-c", "print('crawl')"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(crawl) == "DONE"))
        self.runner.cancel(slow)
        self.assertTrue(wait_for(lambda: self.status(slow) == "CANCELLED"))

    def test_the_server_runs_one_job_at_a_time_oldest_first(self):
        self.runner.limit_hook = lambda: 1
        marker = Path(self.tmp.name) / "release"
        hold = [sys.executable, "-c", "import os, sys, time\nwhile not os.path.exists(sys.argv[1]): time.sleep(0.1)",
                str(marker)]
        build = self.runner.submit("build", hold, cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(build) == "RUNNING"))
        crawl = self.runner.submit("crawl", [sys.executable, "-c", "print('crawl')"], cwd=self.tmp.name)
        time.sleep(0.05)
        check = self.runner.submit("check", [sys.executable, "-c", "print('check')"], cwd=self.tmp.name)
        record = self.runner.submit("record", [sys.executable, "-c", "print('rec')"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(record) == "DONE"), "a recording window is not counted")
        time.sleep(1.5)
        self.assertEqual((self.status(crawl), self.status(check)), ("QUEUED", "QUEUED"),
                         "a crawl waits while a build runs, though its lane is free")
        marker.write_text("go")
        self.assertTrue(wait_for(lambda: self.status(check) == "DONE"))
        jobs = {j: self.store.get_job(j) for j in (build, crawl, check)}
        self.assertLessEqual(jobs[build]["ended_at"], jobs[crawl]["started_at"])
        self.assertLessEqual(jobs[crawl]["started_at"], jobs[check]["started_at"], "the oldest waiting job first")
        self.assertLessEqual(jobs[crawl]["ended_at"], jobs[check]["started_at"])

    def test_a_higher_limit_lets_lanes_run_side_by_side(self):
        self.runner.limit_hook = lambda: 2
        slow = self.runner.submit("build", [sys.executable, "-c", "import time; time.sleep(30)"], cwd=self.tmp.name)
        crawl = self.runner.submit("crawl", [sys.executable, "-c", "print('crawl')"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(crawl) == "DONE"))
        self.runner.cancel(slow)
        self.assertTrue(wait_for(lambda: self.status(slow) == "CANCELLED"))

    def test_the_scenario_lane_runs_two_jobs_at_once_never_one_scenario_or_data_row_twice(self):
        """GAP-55: at width 2 the scenario lane runs two jobs side by side (one place of the server-wide limit);
        a third waits for room, and a job on the same scenario or data rows waits for the one holding them."""
        from qeip.e2e_bridge import E2EBuilder
        self.runner.limit_hook = lambda: 1
        self.runner.width_hook = lambda lane: 2 if lane == "scenario" else 1
        self.runner.beside_hook = E2EBuilder.may_run_beside
        marker = Path(self.tmp.name) / "release"
        hold = [sys.executable, "-c", "import os, sys, time\nwhile not os.path.exists(sys.argv[1]): time.sleep(0.1)",
                str(marker)]

        def job(name, pool, rows=()):
            return self.runner.submit("e2e", hold, cwd=self.tmp.name, params={
                "e2e_scenario": name, "beside": True, "data_rows": [{"pool": pool, "rows": list(rows)}]})
        one = job("Order", "orders", [1])
        two = job("Refund", "refunds")
        self.assertTrue(wait_for(lambda: self.status(one) == "RUNNING" and self.status(two) == "RUNNING"),
                        "two scenario jobs at once")
        again = job("Order", "orders", [2])             # the same scenario
        same_row = job("Reorder", "orders", [1])         # a data row the first holds
        other_row = job("Reorder", "orders", [3])
        crawl = self.runner.submit("crawl", [sys.executable, "-c", "print('crawl')"], cwd=self.tmp.name)
        time.sleep(1.5)
        self.assertEqual([self.status(j) for j in (again, same_row, other_row, crawl)], ["QUEUED"] * 4,
                         "the lane is full; the lane holds the server's one place")
        self.runner.cancel(two)
        self.assertTrue(wait_for(lambda: self.status(other_row) == "RUNNING"), "room: the next that may go beside")
        self.assertEqual((self.status(again), self.status(same_row)), ("QUEUED", "QUEUED"))
        alone = self.runner.submit("e2e", hold, cwd=self.tmp.name, params={"e2e_scenario": "Desk"})
        marker.write_text("go")
        self.assertTrue(wait_for(lambda: all(self.status(j) == "DONE" for j in (one, again, same_row, other_row,
                                                                                alone, crawl))))
        jobs = {j: self.store.get_job(j) for j in (one, again, same_row, other_row, alone)}
        self.assertLessEqual(jobs[one]["ended_at"], jobs[again]["started_at"])
        self.assertLessEqual(jobs[one]["ended_at"], jobs[same_row]["started_at"])
        self.assertGreaterEqual(jobs[alone]["started_at"], max(j["ended_at"] for k, j in jobs.items() if k != alone),
                                "a job not marked to go beside others runs alone (the oldest first)")

    def test_a_crawl_with_some_pages_failed_is_done(self):
        crawl = self.runner.submit("crawl", [sys.executable, "-c", "import sys; sys.exit(3)"], cwd=self.tmp.name)
        broken = self.runner.submit("crawl", [sys.executable, "-c", "import sys; sys.exit(1)"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(crawl) == "DONE" and self.status(broken) == "FAILED"))
        self.assertEqual(self.store.get_job(crawl)["exit_code"], 3)

    def test_a_job_over_its_time_limit_is_stopped_and_marked_and_the_lane_goes_on(self):    # BUG-128
        self.runner.timeout_hook = lambda kind: 2 if kind == "check" else 0
        hung = self.runner.submit("check", [sys.executable, "-c", "import time; time.sleep(120)"], cwd=self.tmp.name)
        after = self.runner.submit("check", [sys.executable, "-c", "print('next')"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(hung) == "FAILED", timeout=30))
        job = self.store.get_job(hung)
        self.assertIn("longer than its limit", job["summary"]["note"])
        self.assertIn("longer than its limit", Path(job["log_path"]).read_text(encoding="utf-8"))
        self.assertTrue(any(e["kind"] == "job_timed_out" for e in self.store.rows("events")))
        self.assertTrue(wait_for(lambda: self.status(after) == "DONE", timeout=30), "the lane is free again")
        self.runner.timeout_hook = lambda kind: 0
        quick = self.runner.submit("check", [sys.executable, "-c", "import time; time.sleep(3)"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(quick) == "DONE", timeout=30), "no limit: left alone")

    def test_a_job_whose_log_stops_growing_is_stopped(self):    # BUG-128
        self.runner.quiet_hook = lambda: 2
        quiet = self.runner.submit("check", [sys.executable, "-c", "import time; print('hi', flush=True); time.sleep(120)"],
                                   cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(quiet) == "FAILED", timeout=30))
        job = self.store.get_job(quiet)
        self.assertIn("did not grow", job["summary"]["note"])
        self.assertIn("did not grow", Path(job["log_path"]).read_text(encoding="utf-8"))
        talker = self.runner.submit("check", [sys.executable, "-c", "import time; [(print(i, flush=True), time.sleep(0.8)) for i in range(8)]"],
                                    cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(talker) == "DONE", timeout=30), "a job that keeps writing is left alone")
        self.runner.quiet_hook = None
        idle = self.runner.submit("check", [sys.executable, "-c", "import time; time.sleep(4)"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(idle) == "DONE", timeout=30), "default off: no limit")

    def test_the_limit_comes_from_the_setting_with_a_per_kind_override(self):
        from qeip.platform import Platform

        class Fake:
            def __init__(self, values):
                self.values = values

            def get(self, key):
                return self.values.get(key)

        class Host:
            settings = Fake({"jobs.max_minutes": 360, "jobs.max_minutes_by_kind": "crawl=720, check = 10, bad=x"})
        limit = lambda kind: Platform._job_minutes_limit(Host, kind)    # noqa: E731
        self.assertEqual((limit("run"), limit("crawl"), limit("check"), limit("bad")), (21600, 43200, 600, 21600))

    def test_recovery_marks_lost_jobs(self):
        job_id = self.store.create_job("run")
        self.store.update_job(job_id, status="RUNNING")
        JobRunner(self.store, Path(self.tmp.name) / "other" / "logs").stop()
        self.assertEqual(self.status(job_id), "FAILED")
        self.assertEqual(self.store.rows("events")[0]["kind"], "job_lost")

    def test_a_secret_variable_is_masked_where_the_command_is_kept_but_the_job_gets_it(self):
        code = "import sys; print('got', sys.argv[-1][::-1])"     # reversed: the log masks the value itself
        job = self.runner.submit("check", [sys.executable, "-c", code, "--variable", "PASSWORD:hunter22",
                                           "--variable", "USER:amy", "PASSWORD:hunter22"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(job) == "DONE"))
        stored = self.store.get_job(job)["command"]
        self.assertNotIn("PASSWORD:hunter22", stored[:-1], "after --variable: masked")
        self.assertIn("USER:amy", stored)
        log = Path(self.store.get_job(job)["log_path"]).read_text(encoding="utf-8")
        self.assertIn("got 22retnuh:DROWSSAP", log, "the process received the real value")
        self.assertNotIn("--variable PASSWORD:hunter22", log, "the log's command line is masked")

    def test_the_audit_never_keeps_a_secret_value(self):
        self.store.audit("test_data_saved", "t", before={"Password": "old-secret"}, after={"Password": "new-secret",
                                                                                         "User": "amy"})
        row = self.store.rows("audit", {"action": "test_data_saved"})[0]
        self.assertNotIn("secret", str(row["before"]) + str(row["after"]))
        self.assertIn("amy", str(row["after"]))

    def test_the_audit_copy_is_off_by_default_and_appends_json_lines_when_set(self):
        copy = Path(self.store.path).parent / "copy" / "audit.jsonl"
        self.store.audit("config_saved", "a", after={"n": 1})
        self.assertFalse(copy.exists(), "off by default")
        self.store.audit_copy_path = lambda: str(copy)
        self.store.audit("config_saved", "b", after={"Password": "s3cret", "n": 2})
        self.store.audit("config_saved", "c", chained=False)
        import json
        lines = [json.loads(x) for x in copy.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([x["target"] for x in lines], ["b", "c"])
        self.assertNotIn("s3cret", copy.read_text(encoding="utf-8"))
        self.assertTrue(self.store.verify_audit()["ok"], "the chain is unchanged")

    def test_a_failed_audit_copy_write_does_not_fail_the_action_and_is_reported(self):
        blocked = Path(self.store.path).parent / "is_a_folder"
        blocked.mkdir()
        self.store.audit_copy_path = lambda: str(blocked)       # cannot be opened as a file
        self.store.audit("config_saved", "x", after={"n": 1})
        self.assertEqual(len(self.store.rows("audit", {"target": "x"})), 1, "the row is kept")
        self.assertEqual(len(self.store.rows("events", {"kind": "audit_copy_failed"})), 1)
        self.store.audit_copy_path = lambda: 1 / 0               # a failing setting lookup is also reported
        self.store.audit("config_saved", "y", after={"n": 1})
        self.assertEqual(len(self.store.rows("audit", {"target": "y"})), 1)

    def test_gap108_rework_repeated_copy_failures_give_one_event_and_one_on_recovery(self):
        blocked = Path(self.store.path).parent / "is_a_folder"
        blocked.mkdir()
        self.store.audit_copy_path = lambda: str(blocked)
        for name in "abc":
            self.store.audit("config_saved", name)
        self.assertEqual(len(self.store.rows("events", {"kind": "audit_copy_failed"})), 1, "not one per row")
        self.assertEqual(len(self.store.rows("audit", {"action": "config_saved"})), 3)
        good = Path(self.store.path).parent / "ok.jsonl"
        self.store.audit_copy_path = lambda: str(good)
        self.store.audit("config_saved", "d")
        self.store.audit("config_saved", "e")
        self.assertEqual(len(self.store.rows("events", {"kind": "audit_copy_recovered"})), 1)
        self.store.audit_copy_path = lambda: str(blocked)
        self.store.audit("config_saved", "f")
        self.assertEqual(len(self.store.rows("events", {"kind": "audit_copy_failed"})), 2, "a new failure: told")

    def test_gap108_rework_the_copy_and_a_new_folder_are_private_and_written_under_the_lock(self):
        from qeip import private_files
        copy = Path(self.store.path).parent / "new folder" / "audit.jsonl"
        self.store.audit_copy_path = lambda: str(copy)
        held = []
        original = self.store._audit_copy
        self.store._audit_copy = lambda row: (held.append(self.store._lock._is_owned()), original(row))[1]
        self.store.audit("config_saved", "a")
        self.assertEqual(held, [True], "the copy is written inside the lock of the insert")
        self.assertTrue(copy.exists())
        self.assertFalse(private_files.looser(copy), "the file is owner-only")
        self.assertFalse(private_files.looser(copy.parent), "so is the folder made for it")

    def test_writes_go_on_while_the_audit_chain_is_checked_and_a_row_added_meanwhile_is_not_a_failure(self):
        from qeip import store as store_mod
        for i in range(30):
            self.store.audit("config_saved", f"t{i}")
        import threading
        original, added, held, verifying = store_mod._audit_chain, [], [], threading.current_thread()

        def watching(prev, row, key=None):
            if threading.current_thread() is not verifying:       # the writer thread calls this too, inside add_rows
                return original(prev, row, key)
            if not added:           # in the middle of the walk: write a row (needs the write lock) from another thread
                t = threading.Thread(target=lambda: self.store.audit("late_row", "w"))
                t.start()
                t.join(5)
                added.append(not t.is_alive())
            held.append(self.store._lock._is_owned())
            return original(prev, row, key)

        with (unittest.mock.patch.object(store_mod, "_audit_chain", watching),
              unittest.mock.patch.object(store_mod, "AUDIT_VERIFY_BATCH", 4)):
            check = self.store.verify_audit()
        self.assertEqual(added, [True], "the write finished while the check was reading")
        self.assertFalse(any(held), "the check does not hold the store's write lock")
        self.assertTrue(check["ok"], check)
        self.assertGreaterEqual(check["rows"], 30)
        self.assertEqual(self.store.verify_audit(full=True)["rows"], 31)

    def _checkpoint_file(self):
        return Path(self.tmp.name) / "audit_checkpoint.json"

    def test_a_later_check_reads_only_the_rows_after_the_checkpoint(self):           # DEC-36
        for i in range(6):
            self.store.audit("config_saved", f"t{i}")
        first = self.store.verify_audit()
        self.assertEqual((first["ok"], first["rows"]), (True, 6))
        self.assertIn("no checkpoint", first["fallback"])
        self.assertTrue(self._checkpoint_file().exists())
        for i in range(3):
            self.store.audit("config_saved", f"n{i}")
        second = self.store.verify_audit()
        self.assertEqual((second["ok"], second["rows"], second["mode"]), (True, 3, "incremental"))
        self.assertNotIn("fallback", second)
        self.assertEqual(self.store.verify_audit(full=True)["rows"], 9, "the full check is still there")

    def test_a_changed_new_row_and_an_old_row_changed_after_the_checkpoint(self):    # DEC-36
        for i in range(4):
            self.store.audit("config_saved", f"t{i}")
        self.store.verify_audit()
        for i in range(3):
            self.store.audit("config_saved", f"n{i}")
        rows = self.store.rows("audit", order="id ASC")
        with self.store._lock:
            self.store._db.execute("UPDATE audit SET target = 'x' WHERE id = ?", (rows[5]["id"],))
            self.store._db.commit()
        check = self.store.verify_audit()
        self.assertEqual((check["ok"], check["first_bad"], check["mode"]), (False, rows[5]["id"], "incremental"))
        self.assertTrue(self.store.verify_audit(full=True)["ok"] is False)

    def test_a_first_new_row_that_does_not_link_to_the_checkpoint_is_found(self):    # DEC-36
        for i in range(3):
            self.store.audit("config_saved", f"t{i}")
        self.store.verify_audit()
        self.store.audit("config_saved", "next")
        rows = self.store.rows("audit", order="id ASC")
        with self.store._lock:
            self.store._db.execute("UPDATE audit SET prev = 'other' WHERE id = ?", (rows[3]["id"],))
            self.store._db.commit()
        check = self.store.verify_audit()
        self.assertEqual((check["ok"], check["first_bad"]), (False, rows[3]["id"]))

    def test_an_edited_unreadable_or_missing_checkpoint_gives_a_full_check_that_says_so(self):   # DEC-36
        for i in range(4):
            self.store.audit("config_saved", f"t{i}")
        self.store.verify_audit()
        file = self._checkpoint_file()
        import json
        saved = file.read_text(encoding="utf-8")
        data = json.loads(saved)
        data["id"] = data["id"] - 2                          # an edited checkpoint: its protection no longer fits
        file.write_text(json.dumps(data), encoding="utf-8")
        edited = self.store.verify_audit()
        self.assertIn("changed", edited.get("fallback", ""))
        self.assertEqual((edited["ok"], edited["rows"]), (True, 4))
        file.write_text("{not json", encoding="utf-8")
        self.assertIn("cannot be read", self.store.verify_audit().get("fallback", ""))
        file.unlink()
        missing = self.store.verify_audit()
        self.assertIn("no checkpoint", missing.get("fallback", ""))
        self.assertTrue(file.exists(), "a passing full check saves a new checkpoint")
        self.assertNotIn("fallback", self.store.verify_audit())

    def test_a_checkpoint_ahead_of_the_records_gives_a_full_check(self):             # DEC-36: a database put back
        for i in range(4):
            self.store.audit("config_saved", f"t{i}")
        self.store.verify_audit()
        with self.store._lock:
            self.store._db.execute("DELETE FROM audit WHERE id = (SELECT max(id) FROM audit)")
            self.store._db.commit()
        check = self.store.verify_audit()
        self.assertIn("does not match", check.get("fallback", ""))

    # NEW-299: the change an audit row records is already saved: a row the database refuses never fails it, and is
    # never lost (DEC-36: the trail stays complete)
    def _refusing(self, refuse):
        original = self.store.add_rows

        def add_rows(table, rows):
            if table == "audit" and any(refuse(r) for r in rows):
                raise self.store.q.connection.Error("the database refused the row")
            return original(table, rows)
        return unittest.mock.patch.object(self.store, "add_rows", add_rows)

    def _actions(self):
        return [r["action"] for r in self.store.rows("audit", order="id", limit=50)]

    def test_an_audit_row_the_database_cannot_take_waits_and_goes_in_first_later(self):
        waiting = Path(self.tmp.name) / "audit_waiting.jsonl"
        self.store.audit("config_saved", "before")
        with self._refusing(lambda r: True):
            self.store.audit("project_created", "p1", after={"name": "P1"})      # no error: the change is saved
            self.store.audit("project_changed", "p1")
            self.assertEqual(self.store.verify_audit().get("waiting"), 2, "the check says rows wait to be written")
        self.assertTrue(waiting.is_file(), "kept outside the database")
        self.store.audit("config_saved", "after")
        self.assertEqual(self._actions(), ["config_saved", "project_created", "project_changed", "config_saved"])
        self.assertFalse(waiting.exists())
        check = self.store.verify_audit(full=True)
        self.assertEqual((check["ok"], check["rows"], check.get("waiting")), (True, 4, None))

    def test_a_row_whose_file_cannot_be_written_either_waits_in_memory(self):
        blocked = Path(self.tmp.name) / "audit_waiting.jsonl"
        blocked.mkdir()                                     # the file cannot be written
        with self._refusing(lambda r: True):
            self.store.audit("project_created", "p1")
        blocked.rmdir()
        self.assertEqual(self.store.verify_audit().get("waiting"), None, "the audit check writes the rows waiting")
        self.assertEqual(self._actions(), ["project_created"])

    def test_misuse_a_row_refused_for_its_content_cannot_leave_a_change_without_a_trail(self):
        with self._refusing(lambda r: r.get("action") == "project_created"):
            self.store.audit("project_created", "p1", after={"name": "made to be refused"})
            self.store.audit("config_saved", "next")
        rows = self.store.rows("audit", order="id", limit=50)
        self.assertEqual([r["action"] for r in rows], ["audit_row_refused", "config_saved"], "the next are not held up")
        self.assertEqual(rows[0]["target"], "p1")
        self.assertEqual(rows[0]["after"]["action"], "project_created")
        self.assertIn("made to be refused", rows[0]["after"]["row"], "the refused row's content is in the trail")
        self.assertFalse((Path(self.tmp.name) / "audit_waiting.jsonl").exists())
        self.assertTrue(self.store.verify_audit(full=True)["ok"])

    def test_a_row_outside_the_chain_stays_outside_it_when_it_waits(self):
        with self._refusing(lambda r: True):
            self.store.audit("sign_in_failed", "ghost", chained=False)
        self.store.audit("config_saved", "x")
        self.assertEqual([r["chain"] is None for r in self.store.rows("audit", order="id", limit=5)], [True, False])

    def test_a_changed_row_is_found_in_a_later_batch(self):
        from qeip import store as store_mod
        for i in range(10):
            self.store.audit("config_saved", f"t{i}")
        with self.store._lock:
            self.store._db.execute("UPDATE audit SET actor = 'x' WHERE id = (SELECT max(id) FROM audit)")
            self.store._db.commit()
        with unittest.mock.patch.object(store_mod, "AUDIT_VERIFY_BATCH", 3):
            check = self.store.verify_audit()
        self.assertFalse(check["ok"])
        self.assertEqual(check["why"], "the row was changed")

    def test_the_audit_is_a_chain_a_changed_or_removed_record_shows(self):
        for i in range(4):
            self.store.audit("config_saved", f"t{i}", before={"n": i}, after={"n": i + 1})
        self.assertEqual(self.store.verify_audit(full=True), {"ok": True, "rows": 4, "keyed": 4, "unkeyed": 0, "first_bad": None,
                                                     "why": ""})
        rows = self.store.rows("audit", order="id ASC")
        with self.store._lock:
            self.store._db.execute("UPDATE audit SET target = 'changed' WHERE id = ?", (rows[1]["id"],))
            self.store._db.commit()
        check = self.store.verify_audit(full=True)
        self.assertEqual((check["ok"], check["first_bad"]), (False, rows[1]["id"]))
        with self.store._lock:
            self.store._db.execute("UPDATE audit SET target = 't1' WHERE id = ?", (rows[1]["id"],))
            self.store._db.execute("DELETE FROM audit WHERE id = ?", (rows[2]["id"],))
            self.store._db.commit()
        check = self.store.verify_audit(full=True)
        self.assertEqual((check["ok"], check["first_bad"]), (False, rows[3]["id"]), "a removed record shows")
        self.store.prune_audit(rows[3]["ts"])                 # retention: the oldest kept record starts the chain
        full = self.store.verify_audit(full=True)
        self.assertTrue(full["ok"] and full["rows"] >= 1, full)
        self.assertTrue(self.store.verify_audit()["ok"], "an incremental check after the prune")

    def _plain_chain(self, rows, upto=None):
        """What someone who can write the database but has no key can do: rows rewritten with plain sha256 values."""
        from qeip.store import _audit_chain
        prev = rows[0]["prev"]          # linked to the row before, as a careful rewrite would be
        with self.store._lock:
            for row in rows:
                row = dict(row)
                row["prev"] = prev
                prev = _audit_chain(prev, row)
                self.store._db.execute("UPDATE audit SET prev = ?, chain = ? WHERE id = ?", (row["prev"], prev, row["id"]))
            self.store._db.commit()

    def test_the_audit_chain_is_keyed_so_rewriting_with_a_recomputed_plain_hash_is_found(self):
        # SEC-83: the key lives in a file beside the database (made on first use), not in it
        for i in range(4):
            self.store.audit("config_saved", f"t{i}", before={"n": i}, after={"n": i + 1})
        self.assertTrue((self.store.path.parent / "audit_chain.secrets.json").is_file())
        rows = self.store.rows("audit", order="id ASC")
        self.assertTrue(all(r["chain"].startswith("k1:") for r in rows))
        # misuse 1: one row changed, the later chain recomputed without the key (plain sha256)
        with self.store._lock:
            self.store._db.execute("UPDATE audit SET target = 'changed' WHERE id = ?", (rows[1]["id"],))
            self.store._db.commit()
        self._plain_chain(self.store.rows("audit", {"id": at_least(rows[1]["id"])}, order="id ASC"))
        check = self.store.verify_audit()
        self.assertEqual((check["ok"], check["first_bad"]), (False, rows[1]["id"]))
        self.assertIn("unkeyed", check["why"])
        # misuse 2: every row rewritten plain (no keyed row left): the key file says when keying began
        self._plain_chain(self.store.rows("audit", order="id ASC"))
        check = self.store.verify_audit()
        self.assertFalse(check["ok"])
        self.assertIn("unkeyed", check["why"])

    def test_the_key_comes_from_the_environment_first_and_a_lost_key_is_reported(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"QEIP_AUDIT_KEY": "from-the-environment"}):
            self.store.audit("config_saved", "t", after={"n": 1})
            self.assertTrue(self.store.verify_audit()["ok"])
            self.assertFalse((self.store.path.parent / "audit_chain.secrets.json").exists())
        check = self.store.verify_audit()                       # the variable is gone and no file: reported
        self.assertEqual(check["ok"], False)
        self.assertIn("key of the chain is missing", check["why"])

    def test_older_unkeyed_rows_still_verify_are_reported_and_pruning_keeps_the_chain_valid(self):
        from qeip.store import _audit_chain
        import os
        from unittest import mock
        with mock.patch.object(type(self.store), "_audit_key", lambda self, create=False: None):
            for i in range(3):                                   # made before keys existed
                self.store.audit("config_saved", f"old{i}", after={"n": i})
        self.assertEqual(self.store.verify_audit()["unkeyed"], 3)
        self.assertTrue(self.store.verify_audit()["ok"])
        for i in range(3):
            self.store.audit("config_saved", f"new{i}", after={"n": i})
        check = self.store.verify_audit()
        self.assertEqual((check["ok"], check["keyed"], check["unkeyed"]), (True, 3, 3))
        self.assertIn("unkeyed", check["note"])
        rows = self.store.rows("audit", order="id ASC")
        self.store.prune_audit(rows[4]["ts"] if rows[4]["ts"] > rows[3]["ts"] else rows[3]["ts"])
        self.assertTrue(self.store.verify_audit()["ok"])

    def test_a_job_gets_only_the_secret_looking_variables_its_project_allows(self):
        import os
        from qeip.jobs import job_environment
        env, withheld = job_environment({"PATH": "p", "PWD": "x", "SHOP_PASSWORD": "a", "OTHER_API_KEY": "b",
                                         "GITHUB_TOKEN": "c", "KEYBOARD": "d"}, {"shop_password"})
        self.assertEqual(sorted(env), ["KEYBOARD", "PATH", "PWD", "SHOP_PASSWORD"])
        self.assertEqual(withheld, ["GITHUB_TOKEN", "OTHER_API_KEY"])
        os.environ["QEIP_TEST_SECRET_TOKEN"] = "zzz"
        self.addCleanup(os.environ.pop, "QEIP_TEST_SECRET_TOKEN", None)
        code = "import os; print('seen', os.environ.get('QEIP_TEST_SECRET_TOKEN'))"
        job = self.runner.submit("check", [sys.executable, "-c", code], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(job) == "DONE"))
        log = Path(self.store.get_job(job)["log_path"]).read_text(encoding="utf-8")
        self.assertIn("seen None", log)
        line = next(l for l in log.splitlines() if "withheld from this job" in l)
        self.assertIn("QEIP_TEST_SECRET_TOKEN", line)

    def test_the_job_summary_names_the_secret_looking_variables_withheld_never_their_values(self):
        """GAP-102: the names are in the summary (not only one log line); a job with none has no such entry."""
        import os
        import json
        os.environ["QEIP_TEST_HELD_TOKEN"] = "zzz-value"
        self.addCleanup(os.environ.pop, "QEIP_TEST_HELD_TOKEN", None)
        job = self.runner.submit("check", [sys.executable, "-c", "print(1)"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: "withheld_secret_names" in (self.store.get_job(job).get("summary") or {})))
        summary = self.store.get_job(job)["summary"]
        self.assertIn("QEIP_TEST_HELD_TOKEN", summary["withheld_secret_names"])
        self.assertNotIn("zzz-value", json.dumps(summary))

    # ---- SEC-71: secret values a job prints never reach its log (one test per way in) ----

    def _log(self, job):
        self.assertTrue(wait_for(lambda: self.status(job) in ("DONE", "FAILED")))
        return Path(self.store.get_job(job)["log_path"]).read_text(encoding="utf-8")

    def test_a_secret_variable_the_job_gets_is_masked_on_stdout_and_stderr(self):
        code = ("import os, sys; v = os.environ['QE_SECRET_SHOP_PASSWORD']; print('out', v); "
                "print('err', v, file=sys.stderr); sys.stdout.write('no newline ' + v)")
        job = self.runner.submit("check", [sys.executable, "-c", code], cwd=self.tmp.name,
                                 env={"QE_SECRET_SHOP_PASSWORD": "Hunter2-secret"})
        log = self._log(job)
        self.assertNotIn("Hunter2-secret", log)
        self.assertNotIn("Hunter2-secret", self.runner.tail(job))
        self.assertIn(f"out {schema.MASK}", log)
        self.assertIn(f"err {schema.MASK}", log)
        self.assertIn(f"no newline {schema.MASK}", log)

    def test_the_command_line_written_at_the_top_of_the_log_hides_a_secret_value_of_the_job(self):
        """NEW-46: the first line of the log is the command; a secret value the job holds is masked there too."""
        job = self.runner.submit("check", [sys.executable, "-c", "print('ok')", "plain-arg-Hunter2-secret"],
                                 cwd=self.tmp.name, env={"QE_SECRET_SHOP_PASSWORD": "plain-arg-Hunter2-secret"})
        log = self._log(job)
        self.assertNotIn("Hunter2-secret", log)
        self.assertIn(schema.MASK, log.splitlines()[0])
        self.assertIn("ok", log)

    def test_a_secret_command_variable_is_masked_when_the_test_prints_it(self):
        code = "import sys; print('got', sys.argv[2])"
        job = self.runner.submit("check", [sys.executable, "-c", code, "--variable", "API_TOKEN:tok-98765"],
                                 cwd=self.tmp.name)
        log = self._log(job)
        self.assertNotIn("tok-98765", log)
        self.assertIn(f"got API_TOKEN:{schema.MASK}", log)

    def test_a_server_secret_withheld_from_the_job_is_masked_if_it_reaches_the_output_another_way(self):
        import os
        os.environ["QEIP_TEST_MODEL_API_KEY"] = "sk-model-key-4242"
        self.addCleanup(os.environ.pop, "QEIP_TEST_MODEL_API_KEY", None)
        secret_file = Path(self.tmp.name) / "copied.txt"
        secret_file.write_text("sk-model-key-4242", encoding="utf-8")
        job = self.runner.submit("check", [sys.executable, "-c", f"print(open(r'{secret_file}').read())"],
                                 cwd=self.tmp.name)
        self.assertNotIn("sk-model-key-4242", self._log(job))

    def test_masking_keeps_ordinary_output_and_short_or_switch_values(self):
        code = "print('result: true', 'abc', 'all 3 tests passed')"
        job = self.runner.submit("check", [sys.executable, "-c", code], cwd=self.tmp.name,
                                 env={"USE_AUTH": "true", "PIN_SECRET": "abc"})
        log = self._log(job)
        self.assertIn("result: true abc all 3 tests passed", log)

    def test_a_finish_hook_reading_the_log_sees_the_masked_output(self):
        # interaction: the ingestors read the log file when a job ends
        seen = []
        self.runner.add_finish_hook("masked", lambda job: seen.append(Path(job["log_path"]).read_text("utf-8")))
        code = "import os; print('pw', os.environ['APP_PASSWORD'])"
        self.runner.submit("masked", [sys.executable, "-c", code], cwd=self.tmp.name,
                           env={"APP_PASSWORD": "pa55word!"})
        self.assertTrue(wait_for(lambda: seen))
        self.assertIn(f"pw {schema.MASK}", seen[0])
        self.assertNotIn("pa55word!", seen[0])

    def test_a_process_left_running_does_not_hold_the_job(self):
        from unittest import mock
        import qeip.jobs as jobs
        import threading
        grandchild = "import time; time.sleep(6); print('child done')"
        child = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {grandchild!r}]); print('parent done')"
        with mock.patch.object(jobs, "OUTPUT_DRAIN_SECONDS", 1):
            job = self.runner.submit("check", [sys.executable, "-c", child], cwd=self.tmp.name)
            self.assertTrue(wait_for(lambda: self.status(job) == "DONE", timeout=4), "not held by the child")
        self.assertIn("parent done", self.runner.tail(job))
        pump = f"job-output-{job}"
        self.assertTrue(wait_for(lambda: not any(t.name == pump for t in threading.enumerate()), timeout=20))
        self.assertIn("child done", self.runner.tail(job), "the child's later output is still copied")

    def test_a_queued_job_is_queued_again_after_a_restart(self):
        from qeip.store import Store
        other = Path(self.tmp.name) / "restart"
        store = Store(other / "qeip.sqlite")
        first = JobRunner(store, other / "logs")
        blocker = first.submit("build", [sys.executable, "-c", "import time; time.sleep(60)"], cwd=self.tmp.name)
        waiting = first.submit("build", [sys.executable, "-c", "print('ran after the restart')"], cwd=self.tmp.name)
        secret = first.submit("build", [sys.executable, "-c", "print(1)", "--variable", "PASSWORD:x"],
                              cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: store.get_job(blocker)["status"] == "RUNNING"))
        first.stop(timeout=0.1)
        first.cancel(blocker)
        self.assertNotIn("spec", store.get_job(waiting), "the kept spec is the runner's, never shown")
        second = JobRunner(store, other / "logs")
        try:
            self.assertTrue(wait_for(lambda: store.get_job(waiting)["status"] == "DONE", timeout=60))
            log = Path(store.get_job(waiting)["log_path"]).read_text(encoding="utf-8")
            self.assertIn("ran after the restart", log)
            self.assertEqual(store.get_job(secret)["status"], "FAILED", "a secret value is never kept")
        finally:
            second.stop()
            store.close()

    def test_migrations_bring_an_old_database_to_the_newest_version(self):
        from qeip import store as store_mod
        path = Path(self.tmp.name) / "old" / "qeip.sqlite"
        helpers.old_database(path)
        s = store_mod.Store(path, allow_migrate=True)
        try:
            self.assertEqual(s.schema_version(), store_mod.SCHEMA_VERSION)
            self.assertEqual(s.get_job("old")["kind"], "crawl", "the data is kept")
            self.assertTrue(list(path.parent.glob("qeip.v1-*.bak")), "a copy before the upgrade")
            s._db.execute("UPDATE meta SET value = '999' WHERE key = 'schema_version'")
            s._db.commit()
        finally:
            s.close()
        with self.assertRaises(RuntimeError):
            store_mod.Store(path)

    def test_one_runner_per_data_folder(self):
        with self.assertRaises(RuntimeError):
            JobRunner(self.store, Path(self.tmp.name) / "logs")

    def test_recovery_stops_a_process_the_previous_server_left_running(self):
        import subprocess
        from qeip import jobs as jobs_mod
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        try:
            started = jobs_mod._process_started(proc.pid)
            self.assertIsNotNone(started)
            job_id = self.store.create_job("build")
            self.store.update_job(job_id, status="RUNNING", pid=proc.pid, started_at=started)
            JobRunner(self.store, Path(self.tmp.name) / "third" / "logs").stop()
            self.assertIsNotNone(proc.wait(timeout=30), "the left-over process was stopped")
            self.assertEqual(self.status(job_id), "FAILED")
            self.assertIn("was stopped", self.store.rows("events")[0]["message"])
        finally:
            if proc.poll() is None:
                proc.kill()


# ============================================================
# Schema / settings / scheduler
# ============================================================

class SchemaTests(unittest.TestCase):
    def test_types(self):
        self.assertEqual(schema.validate({"type": "int", "min": 1, "max": 5}, "3"), (3, None))
        self.assertIn("at most", schema.validate({"type": "int", "max": 5}, 9)[1])
        self.assertIsNotNone(schema.validate({"type": "int"}, 2.5)[1])
        self.assertIsNotNone(schema.validate({"type": "int"}, True)[1])
        self.assertEqual(schema.validate({"type": "float"}, "0.5"), (0.5, None))
        self.assertEqual(schema.validate({"type": "list"}, "a\n\n b "), (["a", "b"], None))
        self.assertIsNotNone(schema.validate({"type": "enum", "choices": ["x"]}, "y")[1])
        self.assertIsNotNone(schema.validate({"type": "str", "pattern": r"\d+"}, "a")[1])
        self.assertEqual(schema.validate({"type": "json", "json_type": "list"}, "[1]"), ([1], None))
        self.assertIsNotNone(schema.validate({"type": "json", "json_type": "list"}, "{}")[1])
        self.assertIsNotNone(schema.validate({"type": "map"}, {"a": True})[1])

    def test_objmap_keeps_comments_and_unknown_fields(self):
        spec = {"type": "objmap", "item": [{"key": "words", "type": "list"}]}
        value, err = schema.validate(spec, {"//": "note", "K": {"words": "a\nb", "extra": 1}})
        self.assertIsNone(err)
        self.assertEqual(value, {"//": "note", "K": {"words": ["a", "b"], "extra": 1}})

    def test_required_cannot_be_reset_and_readonly_refused(self):
        specs = [{"key": "a", "type": "str", "required": True}, {"key": "b", "type": "str", "readonly": True}]
        clean, errors = schema.validate_changes(specs, {"a": None, "b": "x", "c": 1})
        self.assertEqual(clean, {})
        self.assertEqual(set(errors), {"a", "b", "c"})

    def test_paths_and_masks(self):
        obj = {}
        schema.set_path(obj, "limits.max_depth", 3)
        self.assertEqual(schema.get_path(obj, "limits.max_depth"), 3)
        schema.del_path(obj, "limits.max_depth")
        self.assertEqual(obj, {})
        masked = schema.mask_map({"password": "x1", "user": "u", "token": "${secret:t}"})
        self.assertEqual(masked, {"password": schema.MASK, "user": "u", "token": "${secret:t}"})
        self.assertEqual(schema.unmask_map(masked, {"password": "x1"})["password"], "x1")


class SettingsSchedulerTests(unittest.TestCase):
    def test_set_b_no_out_of_date_folder_lines_and_plain_help(self):
        from qeip.config import SETTINGS_FIELDS
        keys = {f["key"] for f in SETTINGS_FIELDS}
        for gone in ("paths.generated_dir", "paths.output_dir", "paths.crawl_configs_dir"):
            self.assertNotIn(gone, keys, "publishing is decided per project (Projects > Frameworks)")
        self.assertFalse([f["key"] for f in SETTINGS_FIELDS if f.get("readonly") and f["key"].startswith("paths.")])
        self.assertFalse([f["key"] for f in SETTINGS_FIELDS if "orchestrator" in (f.get("help") or "").lower()])

    def test_settings_and_schedules(self):
        with helpers.temp_repo() as paths:
            s = Settings(paths)
            self.assertEqual(s.get("server.port"), 8765)
            s.save({"server.port": 9000})
            self.assertEqual(s.get("server.port"), 9000)
            with self.assertRaises(ValueError):
                s.save({"server.port": 1})
            with self.assertRaises(ValueError):
                s.save({"paths.output_dir": "x"})            # SET-B: where builds publish is not a platform setting
            with self.assertRaises(ValueError):
                s.save_schedules([{"name": "n", "kind": "run", "time": "25:00"}])
            s.save_schedules([{"name": "nightly", "kind": "run", "time": "02:00",
                               "days": ["Mon"], "enabled": True}])
            fired = []
            sched = Scheduler(s, lambda kind, params: fired.append((kind, params)) or ["j1"],
                              _NullStore())
            monday_3am = time.strptime("2026-10-05 03:00", "%Y-%m-%d %H:%M")   # a Monday
            monday_1am = time.strptime("2026-10-05 01:00", "%Y-%m-%d %H:%M")
            tuesday = time.strptime("2026-10-06 03:00", "%Y-%m-%d %H:%M")
            self.assertEqual(sched.tick(monday_1am), [])
            self.assertEqual(sched.tick(monday_3am), ["nightly"])
            self.assertEqual(sched.tick(monday_3am), [], "fires once per day")
            self.assertEqual(sched.tick(tuesday), [], "not on its days")
            self.assertEqual(fired, [("run", {})])


    def test_gap108_rework_the_copy_file_setting_refuses_unsafe_places_and_resolves_relative_ones(self):
        from qeip.config import audit_copy_target
        with helpers.temp_repo() as paths:
            s = Settings(paths)
            (paths.data / "a folder").mkdir()
            code = paths.repo / "agent" / "src" / "x.jsonl"
            code.parent.mkdir(parents=True, exist_ok=True)
            for name, value in {"a folder": str(paths.data / "a folder"), "a relative folder": "a folder",
                                "the database": str(paths.db), "the database, relative": "qeip.sqlite",
                                "a secrets file": str(paths.data / "x.secrets.json"),
                                "the users file": "users.json", "the code tree": str(code),
                                "out of the data folder by ..": "../../agent/src/y.jsonl"}.items():
                with self.assertRaises(ValueError, msg=name) as raised:
                    s.save({"audit.copy_file": value})
                self.assertIn("audit.copy_file", raised.exception.args[0], name)
            self.assertFalse(s.get("audit.copy_file"), "nothing was saved")
            s.save({"audit.copy_file": "trail/audit.jsonl"})
            self.assertEqual(audit_copy_target(s.get("audit.copy_file"), paths),
                             (paths.data / "trail" / "audit.jsonl").resolve(), "a relative path is the data folder's")
            self.assertIsNone(audit_copy_target("", paths))
            s.save({"audit.copy_file": None})


class _NullStore:
    def audit(self, *a, **k):
        pass

    def event(self, *a, **k):
        pass



# ============================================================
# Pipeline modules
# ============================================================

class PipelineModuleTests(unittest.TestCase):
    def test_a_changed_module_sees_what_its_neighbour_added(self):
        """orchestrator.py importing a new function of test_data.py, both changed while the platform runs."""
        import os
        from qeip.commands import load_pipeline_module
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            helper, main = folder / "qeip_test_helper.py", folder / "qeip_test_main.py"
            helper.write_text("def old():\n    return 1\n", encoding="utf-8")
            main.write_text("from qeip_test_helper import old\n", encoding="utf-8")
            self.assertEqual(load_pipeline_module(main).old(), 1)
            helper.write_text("def old():\n    return 1\n\ndef new():\n    return 2\n", encoding="utf-8")
            main.write_text("from qeip_test_helper import old, new\n", encoding="utf-8")
            later = time.time() + 5
            os.utime(main, (later, later))
            os.utime(helper, (later, later))
            self.assertEqual(load_pipeline_module(main).new(), 2)
            sys.modules.pop("qeip_test_helper", None)

    def test_an_unchanged_neighbour_stays_one_module_in_the_process(self):
        """Loading a second pipeline module keeps the neighbours already imported when their files did not change:
        a caller that imported one never holds a copy the rest of the process no longer uses."""
        import os
        from qeip.commands import load_pipeline_module
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "qeip_test_shared.py").write_text("STATE = []\n", encoding="utf-8")
            (folder / "qeip_test_one.py").write_text("import qeip_test_shared\n", encoding="utf-8")
            (folder / "qeip_test_two.py").write_text("import qeip_test_shared\n", encoding="utf-8")
            saved = list(sys.path)
            try:
                one = load_pipeline_module(folder / "qeip_test_one.py")
                two = load_pipeline_module(folder / "qeip_test_two.py")
                self.assertIs(one.qeip_test_shared, two.qeip_test_shared)
                self.assertIs(sys.modules["qeip_test_shared"], one.qeip_test_shared)
                (folder / "qeip_test_shared.py").write_text("STATE = ['changed']\n", encoding="utf-8")
                later = time.time() + 5
                os.utime(folder / "qeip_test_shared.py", (later, later))
                os.utime(folder / "qeip_test_two.py", (later, later))
                self.assertEqual(load_pipeline_module(folder / "qeip_test_two.py").qeip_test_shared.STATE, ["changed"],
                                 "a changed neighbour is read again")
            finally:
                sys.path[:] = saved
                for name in ("qeip_test_shared", "qeip_test_one", "qeip_test_two"):
                    sys.modules.pop(name, None)

    def test_a_module_imports_its_own_neighbours_not_another_copys_further_up_the_path(self):
        """Two copies of a pipeline folder (the real one and a test's): each module gets the neighbour beside it,
        even when both folders are already on the path from earlier loads and the other copy comes first."""
        from qeip.commands import load_pipeline_module
        with tempfile.TemporaryDirectory() as tmp:
            copies = []
            for name in ("one", "two"):
                folder = Path(tmp) / name
                folder.mkdir()
                (folder / "qeip_test_where.py").write_text(f"WHERE = {name!r}\n", encoding="utf-8")
                (folder / "qeip_test_user.py").write_text("from qeip_test_where import WHERE\n", encoding="utf-8")
                copies.append(folder)
            saved = list(sys.path)
            try:
                self.assertEqual(load_pipeline_module(copies[0] / "qeip_test_user.py").WHERE, "one")
                self.assertEqual(load_pipeline_module(copies[1] / "qeip_test_user.py").WHERE, "two")
                (copies[0] / "qeip_test_other.py").write_text("from qeip_test_where import WHERE\n", encoding="utf-8")
                # both folders are now on the path, "one" ahead of "two"
                (copies[1] / "qeip_test_other.py").write_text("from qeip_test_where import WHERE\n", encoding="utf-8")
                self.assertEqual(load_pipeline_module(copies[1] / "qeip_test_other.py").WHERE, "two")
            finally:
                sys.path[:] = saved
                for name in ("qeip_test_where", "qeip_test_user", "qeip_test_other"):
                    sys.modules.pop(name, None)


if __name__ == "__main__":
    unittest.main()
