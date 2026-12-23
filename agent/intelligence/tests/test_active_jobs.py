"""
Work going on is read whole (NEW-214): a lock, a "one at a time" check or the set of busy jobs asks the store for
every queued and running job by its status (Store.active_jobs, indexed, no count limit), never the newest few jobs
filtered afterwards, so an older queued or running job is never missed however many jobs ended after it.

Run (from agent/intelligence/tests):
    python -m unittest discover -s . -p test_active_jobs.py -v
"""

import unittest
from unittest import mock

import helpers
from qeip.api import Platform
from qeip.auth import PROJECT

NEWER = 60          # more than the newest 50 (the run lock) and 20 (the learning measure) read before NEW-214


class ActiveJobsTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.addCleanup(self._repo.__exit__, None, None, None)
        self.p = Platform(self.paths, start_threads=False)
        self.addCleanup(self.p.close)
        self.results = self.paths.agent.parent / "scenario-work" / "Results"

    def older_then_finished(self, kind, params=None, command=None, newer=NEWER):
        """A queued job of this kind, then `newer` jobs of the same kind created after it that ended."""
        old = self.p.store.create_job(kind, title="old", params=params or {}, command=command)
        for n in range(newer):
            done = self.p.store.create_job(kind, title=f"done {n}", params={"results": str(self.results / f"x-{n}")})
            self.p.store.update_job(done, status="DONE")
        return old

    def test_the_store_reads_every_queued_and_running_job_by_kind_and_project(self):
        old = self.older_then_finished("e2e")
        self.p.store.update_job(old, status="RUNNING")
        self.assertNotIn(old, [j["id"] for j in self.p.store.list_jobs(kind="e2e", limit=50)],
                         "the job is older than the newest 50")
        self.assertEqual([j["id"] for j in self.p.store.active_jobs(kind="e2e")], [old])
        self.assertEqual(self.p.store.active_jobs(kind="crawl"), [], "kind narrows them")
        other = self.p.projects.create("Elsewhere", workspace=False)["id"]
        self.assertEqual(self.p.store.active_jobs(kind="e2e", project=other), [], "another project's are not its")
        mark = PROJECT.set(other)
        try:
            self.assertEqual(self.p.store.active_jobs(kind="e2e", project=None), [],
                             "no project named: the request's project, never every project")
        finally:
            PROJECT.reset(mark)
        self.assertEqual([j["id"] for j in self.p.store.active_jobs(kind="e2e", project="default")], [old])

    def test_an_older_running_scenario_job_still_holds_the_run_lock(self):
        """The run lock of a run folder of the portal's own scenario job (older than the newest 50 jobs) is the
        portal's own, so a new run queues behind it instead of being refused as a run from outside; each folder
        of a job of several scenarios counts."""
        first, second = str(self.results / "A-20261130-101010"), str(self.results / "B-20261130-101011")
        old = self.older_then_finished("e2e", params={"results": first, "results_all": [first, second]})
        self.p.store.update_job(old, status="RUNNING")
        ours = self.p.e2e._ours()
        self.assertIn(first, ours)
        self.assertIn(second, ours, "the second scenario's run takes the lock with its own folder")
        self.assertNotIn(str(self.results / "x-1"), ours, "a job that ended holds nothing")

    def test_an_older_queued_learning_measure_is_still_the_one_going_on(self):
        from qeip.learning_measure import KIND
        old = self.older_then_finished(KIND)
        self.assertEqual((self.p.learning_measure.active_job() or {}).get("id"), old)

    def test_an_older_queued_crawl_is_still_the_crawl_going_on(self):
        """The crawl findings and the crawl health page ask whether a crawl of the application is going on: an
        older queued crawl counts however many crawls of it ended since; another application's or project's not."""
        old = self.p.store.create_job("crawl", app="shop", title="old")
        for n in range(25):         # more than the newest 20 read before
            self.p.store.update_job(self.p.store.create_job("crawl", app="shop", title=f"done {n}"), status="DONE")
        self.assertEqual(self.p.crawl_health.running_crawl("shop"), old)
        self.assertIsNone(self.p.crawl_health.running_crawl("other"), "another application's crawl is not its")
        other = self.p.projects.create("Elsewhere", workspace=False)["id"]
        mark = PROJECT.set(other)
        try:
            self.assertIsNone(self.p.crawl_health.running_crawl("shop"), "another project's crawl is not its")
        finally:
            PROJECT.reset(mark)

    def test_running_now_shows_every_queued_and_running_job_whatever_its_age(self):
        """Activity's "Running now" lists a job started before the period, or older than the jobs it reads for the
        period's figures; the period's list and totals are unchanged; another project's running job is not shown."""
        import time
        cc = self.p.command_center
        old = self.p.store.create_job("crawl", app="shop", title="old")
        self.p.store.update_job(old, status="RUNNING", created_at=time.time() - 30 * 86400)
        self.p.store.audit("job_started", old, actor="someone")
        recent = self.p.store.create_job("build", app="shop", title="recent")
        self.p.store.audit("job_started", recent, actor="another")
        with mock.patch("qeip.command_center.ACTIVITY_SCAN", 1):     # the period reads one job and audit row only
            act = cc.activity(days=7)
        self.assertEqual([j["id"] for j in act["running"]], [recent, old], "newest first, the older one too")
        self.assertEqual(act["total"], 1, "the period's figures count the period's jobs only")
        self.assertEqual(next(j for j in act["running"] if j["id"] == old)["actor"], "someone",
                         "who started it, though its audit row is not among those read for the period")
        self.assertNotIn("command", act["running"][1])
        self.assertEqual([j["id"] for j in cc.activity(days=7, kind="build")["running"]], [recent], "kind narrows it")
        self.assertEqual(cc.activity(days=7, app="other")["running"], [], "application narrows it")
        other = self.p.projects.create("Elsewhere", workspace=False)["id"]
        mark = PROJECT.set(other)
        try:
            self.assertEqual(cc.activity(days=7)["running"], [], "another project's running jobs are not shown")
        finally:
            PROJECT.reset(mark)

    def test_an_older_queued_jobs_recorder_profile_stays_in_use(self):
        profile = self.paths.agent.parent / "profiles" / "shop"
        profile.mkdir(parents=True)
        self.older_then_finished("crawl", command=["python", "crawl.py", "--profile", str(profile)], newer=3)
        self.assertIn(profile.resolve(), self.p.housekeeping._profiles_in_use())


if __name__ == "__main__":
    unittest.main()
