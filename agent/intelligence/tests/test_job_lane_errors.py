"""
NEW-315: a job lane never ends on an error. An error of the platform while it starts, watches or ends a job ends
that job (FAILED with the reason, its process stopped) and the lane goes on; an error reading the next job is tried
again after a growing pause; a lane thread found stopped is started again by the next submit and by the health
check, never after stop(); a job is never run twice because its lane was replaced.

Run (agent/intelligence/tests):
    python -m unittest test_job_lane_errors -v
"""

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (puts the platform on sys.path)
from qeip import jobs
from qeip.jobs import JobRunner
from qeip.store import Store


def wait_for(cond, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def dead_thread():
    t = threading.Thread(target=lambda: None)
    t.start()
    t.join()
    return t


class LaneErrorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "db.sqlite")
        self.runner = JobRunner(self.store, Path(self.tmp.name) / "logs")
        poll = mock.patch.object(jobs, "POLL_SECONDS", 0.05)      # short pauses: the tests do not wait for seconds
        poll.start()
        self.addCleanup(poll.stop)

    def tearDown(self):
        self.runner.stop()
        self.store.close()
        self.tmp.cleanup()

    def status(self, job_id):
        return self.store.get_job(job_id)["status"]

    def py(self, code):
        return [sys.executable, "-c", code]

    def submit(self, code, kind="check"):
        return self.runner.submit(kind, self.py(code), cwd=self.tmp.name)

    def events(self, kind):
        return [e for e in self.store.rows("events") if e["kind"] == kind]

    def failing_update(self, when):
        """store.update_job raising RuntimeError while when(job_id, fields) holds."""
        real = self.store.update_job

        def update(job_id, **fields):
            if when(job_id, fields):
                raise RuntimeError("the database connection was lost")
            return real(job_id, **fields)
        return mock.patch.object(self.store, "update_job", side_effect=update)

    def test_an_error_before_a_job_starts_fails_that_job_and_the_lane_goes_on(self):
        real = jobs.job_environment
        calls = []

        def broken_once(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("the environment could not be read")
            return real(*a, **k)
        with mock.patch.object(jobs, "job_environment", side_effect=broken_once):
            first = self.submit("print('first')")
            second = self.submit("print('second')")
            self.assertTrue(wait_for(lambda: self.status(second) == "DONE"), "the lane went on to the next job")
        self.assertEqual(self.status(first), "FAILED")
        note = self.store.get_job(first)["summary"]["note"]
        self.assertIn("the platform hit an error while it ran this job", note)
        self.assertIn("the environment could not be read", note)
        self.assertTrue(self.runner._threads["check"].is_alive())
        self.assertEqual([e["ref"]["job"] for e in self.events("job_error")], [first])
        self.assertEqual(self.runner.pause(wait=0.5), [], "nothing is left counted as starting")
        self.runner.resume()

    def test_an_error_after_the_process_started_stops_it_and_fails_the_job(self):
        marker = Path(self.tmp.name) / "still-ran.txt"
        with self.failing_update(lambda job_id, f: f.get("status") == "RUNNING" and job_id == state["first"]):
            state = {"first": None}
            self.runner.pause()
            first = state["first"] = self.submit(f"import time; time.sleep(3); open({str(marker)!r}, 'w').write('x')")
            second = self.submit("print('second')")
            self.runner.resume()
            self.assertTrue(wait_for(lambda: self.status(second) == "DONE"))
        self.assertEqual(self.status(first), "FAILED")
        time.sleep(4)
        self.assertFalse(marker.exists(), "its process was stopped, so it never runs beside the next job")

    def test_an_error_reading_the_next_job_is_tried_again_and_the_lane_lives(self):
        real = self.store.active_jobs
        failures = [3]

        def flaky(*a, **k):
            if failures[0]:
                failures[0] -= 1
                raise RuntimeError("the database is restarting")
            return real(*a, **k)
        with self.assertLogs("valiqe.jobs", "WARNING") as logged, \
                mock.patch.object(self.store, "active_jobs", side_effect=flaky):
            job = self.submit("print('after the database came back')")
            lane = self.runner._threads["check"]
            self.assertTrue(wait_for(lambda: self.status(job) == "DONE"))
        self.assertIs(self.runner._threads["check"], lane, "the same lane thread, still alive")
        self.assertTrue(lane.is_alive())
        said = [r.getMessage() for r in logged.records]
        self.assertEqual(sum("could not go on to its next job" in m for m in said), 1, "told once per spell, not per try")
        self.assertEqual(sum("goes on to its jobs again" in m for m in said), 1)
        self.assertEqual(self.runner.stuck_lanes(), {}, "the spell is over")

    def test_a_dead_lane_thread_is_replaced_on_the_next_submit(self):
        dead = dead_thread()
        self.runner._threads["check"] = dead
        job = self.submit("print('ran')")
        self.assertTrue(wait_for(lambda: self.status(job) == "DONE"))
        self.assertIsNot(self.runner._threads["check"], dead)
        self.assertEqual([e["ref"]["lane"] for e in self.events("job_lane_restarted")], ["check"])
        self.assertEqual(self.runner.revive_lanes(), [], "a live lane is left alone")

    def test_no_lane_is_started_again_after_stop(self):
        job = self.submit("print('ran')")
        self.assertTrue(wait_for(lambda: self.status(job) == "DONE"))
        self.runner.stop()
        lane = self.runner._threads["check"]
        self.assertFalse(lane.is_alive())
        self.assertEqual(self.runner.revive_lanes(), [])
        self.runner._ensure_lane("check")
        self.runner._ensure_lane("crawl")
        self.assertIs(self.runner._threads["check"], lane, "no thread resurrected after shutdown")
        self.assertNotIn("crawl", self.runner._threads)

    def test_stop_ends_a_lane_that_is_pausing_after_errors(self):
        with mock.patch.object(jobs, "POLL_SECONDS", 2.0), \
                mock.patch.object(self.store, "active_jobs", side_effect=RuntimeError("the database is gone")):
            self.runner._ensure_lane("check")
            lane = self.runner._threads["check"]
            time.sleep(0.3)                     # the lane is in its pause after the first error
            began = time.time()
            self.runner.stop(timeout=10)
        self.assertFalse(lane.is_alive())
        self.assertLess(time.time() - began, 2.0, "stop cuts the pause short")

    def test_a_job_whose_end_could_not_be_written_is_never_run_again_when_its_lane_is_replaced(self):
        ran = Path(self.tmp.name) / "ran.txt"
        code = f"open({str(ran)!r}, 'a').write('x')"
        with self.failing_update(lambda job_id, f: job_id == state["first"] and f.get("status") == "DONE"
                                 and not state["seen"].append(1) and len(state["seen"]) == 1):
            state = {"first": None, "seen": []}
            self.runner.pause()
            first = state["first"] = self.submit(code)
            self.runner.resume()
            self.assertTrue(wait_for(lambda: self.status(first) == "FAILED"))
        self.runner._threads["check"] = dead_thread()      # the lane replaced
        second = self.submit("print('second')")
        self.assertTrue(wait_for(lambda: self.status(second) == "DONE"))
        time.sleep(0.5)
        self.assertEqual(ran.read_text(), "x", "the first job ran once")

    def test_a_job_left_running_while_the_database_was_down_is_ended_once_it_is_back(self):
        down = [True]
        with self.failing_update(lambda job_id, f: down[0] and "status" in f):
            self.runner.pause()
            first = self.submit("import time; time.sleep(30)")
            second = self.submit("print('second')")
            self.runner.resume()
            self.assertTrue(wait_for(lambda: first in self.runner._unsettled))
            time.sleep(0.5)
            self.assertEqual(self.status(second), "QUEUED", "the lane waits while it cannot write")
            down[0] = False
            self.assertTrue(wait_for(lambda: self.status(second) == "DONE"))
        self.assertEqual(self.status(first), "FAILED")
        self.assertIn("the database connection was lost", self.store.get_job(first)["summary"]["note"])

    def test_a_cancelled_job_hit_by_an_error_ends_cancelled(self):
        with self.failing_update(lambda job_id, f: job_id == state["first"] and f.get("status") == "CANCELLED"
                                 and not state["seen"].append(1) and len(state["seen"]) == 1):
            state = {"first": None, "seen": []}
            self.runner.pause()
            first = state["first"] = self.submit("import time; time.sleep(30)")
            self.runner.resume()
            self.assertTrue(wait_for(lambda: self.status(first) == "RUNNING"))
            self.runner.cancel(first)
            self.assertTrue(wait_for(lambda: self.status(first) == "CANCELLED"))
        self.assertEqual(self.events("job_error"), [], "a stopped job is not told as an error")

    def test_a_wide_lane_job_hit_by_an_error_ends_alone(self):
        """The scenario lane runs jobs side by side (GAP-55): a job thread's error fails only its job."""
        self.runner.width_hook = lambda lane: 2 if lane == "scenario" else 1
        self.runner.beside_hook = lambda job, busy: True
        real = jobs.job_environment
        calls = []

        def broken_once(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("broken")
            return real(*a, **k)
        with mock.patch.object(jobs, "job_environment", side_effect=broken_once):
            self.runner.pause()
            first = self.submit("print(1)", kind="scenario")
            second = self.submit("print(2)", kind="scenario")
            self.runner.resume()
            self.assertTrue(wait_for(lambda: self.status(second) == "DONE"))
            self.assertTrue(wait_for(lambda: self.status(first) == "FAILED"))
        self.assertTrue(wait_for(lambda: not self.runner._job_threads and not self.runner._picked))
        self.assertEqual(self.runner._shared_running, 0, "its place under the server-wide limit is free again")
        third = self.submit("print(3)", kind="scenario")
        self.assertTrue(wait_for(lambda: self.status(third) == "DONE"))

    def test_a_wide_lane_job_whose_thread_cannot_start_ends_failed_and_the_lane_goes_on(self):
        """The thread a wide lane makes for a job cannot start ("can't start new thread"): that job ends FAILED, its
        places in the lane are free, nothing waits for it, and stop() does not trip over the thread that never ran."""
        self.runner.width_hook = lambda lane: 2 if lane == "scenario" else 1
        self.runner.beside_hook = lambda job, busy: True
        real_start = threading.Thread.start
        state = {"first": None}

        def start(thread):
            if thread.name == f"lane-scenario-{state['first']}":
                raise RuntimeError("can't start new thread")
            return real_start(thread)
        with mock.patch.object(threading.Thread, "start", start):
            self.runner.pause()
            first = state["first"] = self.submit("print(1)", kind="scenario")
            second = self.submit("print(2)", kind="scenario")
            self.runner.resume()
            self.assertTrue(wait_for(lambda: self.status(second) == "DONE"), "the lane went on to the next job")
            self.assertTrue(wait_for(lambda: self.status(first) == "FAILED"))
        self.assertIn("can't start new thread", self.store.get_job(first)["summary"]["note"])
        self.assertTrue(self.runner._threads["scenario"].is_alive())
        self.assertTrue(wait_for(lambda: not self.runner._picked and not self.runner._job_threads))
        self.assertEqual(self.runner._launching, set())
        self.assertEqual(self.runner._shared_running, 0)
        began = time.time()
        self.assertEqual(self.runner.pause(wait=5), [], "nothing is left counted as starting")
        self.assertLess(time.time() - began, 1.0, "pause() does not wait for the job that never started")
        self.runner.resume()
        self.runner.stop()                      # does not raise: a thread that never started is not joined
        self.assertFalse(self.runner._threads["scenario"].is_alive())

    def test_a_job_whose_end_cannot_be_written_holds_only_its_own_lane(self):
        """One job's end write failing for good: its lane waits and the health check names it; a job of another
        lane still runs, also when the stuck lane has an older job waiting under the server-wide limit."""
        from types import SimpleNamespace
        from qeip import service_health
        self.runner.limit_hook = lambda: 1
        with self.failing_update(lambda job_id, f: job_id == state["a"] and "status" in f):    # it stays QUEUED
            state = {"a": None}
            self.runner.pause()
            a = state["a"] = self.submit("print('a')")
            behind = self.submit("print('behind a')")
            other = self.submit("print('other lane')", kind="crawl")
            self.runner.resume()
            self.assertTrue(wait_for(lambda: self.status(other) == "DONE"), "another lane's job still runs")
            self.assertTrue(wait_for(lambda: "check" in self.runner.stuck_lanes()))
            self.assertEqual(self.status(behind), "QUEUED", "only its own lane waits for it")
            self.assertTrue(self.runner._threads["check"].is_alive())
            health = service_health._runner(SimpleNamespace(runner=self.runner, store=self.store))
            self.assertEqual(health["status"], "FAIL", health)
            self.assertIn("lane check cannot go on", health["detail"])
            self.assertIn("the database connection was lost", health["detail"])
        self.assertTrue(wait_for(lambda: self.status(behind) == "DONE"), "once it can be written the lane goes on")
        self.assertEqual(self.status(a), "FAILED")
        self.assertEqual(self.runner.stuck_lanes(), {})

    def test_a_restart_fails_a_job_left_running_by_a_lost_database(self):
        down = [True]
        with self.failing_update(lambda job_id, f: down[0] and f.get("status") in ("FAILED", "DONE")):
            job = self.submit("print('x')")
            self.assertTrue(wait_for(lambda: job in self.runner._unsettled))
            self.runner.stop()
        self.assertEqual(self.status(job), "RUNNING", "the database never took its end")
        again = JobRunner(self.store, Path(self.tmp.name) / "logs")
        try:
            self.assertEqual(self.status(job), "FAILED")
            self.assertEqual([e["ref"]["job"] for e in self.events("job_lost")], [job])
        finally:
            again.stop()

    def test_worker_mode_starts_no_lane(self):
        """DEP-02: with the jobs run by workers, the portal starts no lane, dead or not; the job waits for a worker."""
        self.runner.run_here = False
        self.runner._threads["check"] = dead = dead_thread()
        job = self.submit("print(1)")
        time.sleep(0.3)
        self.assertIs(self.runner._threads["check"], dead)
        self.assertEqual(self.status(job), "QUEUED")


if __name__ == "__main__":
    unittest.main()
