"""
Run results (RES-E): the list shows each test's newest result from the project's shared run history - pipeline runs,
framework suite runs (so a Playwright project's runs appear), scenario runs and runs recorded from a tester's own
program - not the run report file of a built test.

Run (agent/intelligence/tests):
    python -m unittest test_run_results -v
"""

import time
import unittest

import helpers
from qeip.api import Platform
from qeip.auth import PROJECT
from test_identity import Server


class LatestResultsTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.p = Platform(self.paths, start_threads=False)
        self.clock = time.time() - 1000

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def job(self, kind, tests, project=None, params=None, status="DONE", app="demo"):
        self.clock += 10
        mark = PROJECT.set(project) if project else None
        try:
            jid = self.p.store.create_job(kind, app=app, title=kind, params=params or {})
        finally:
            if mark is not None:
                PROJECT.reset(mark)
        self.p.store.update_job(jid, status=status, started_at=self.clock - 5, ended_at=self.clock,
                                summary={"tests": tests})
        return jid

    def test_each_test_shows_its_newest_result_across_every_kind_of_run(self):
        self.job("run", [{"test": "buy", "run": "FAIL"}])
        self.job("suite", [{"test": "PwFw:shop.spec.ts::cart", "run": "PASS"}], params={"mode": "live"})
        newer = self.job("run", [{"test": "buy", "run": "PASS"}])
        local = self.job("suite", [{"test": "PwFw:pay.spec.ts::card", "run": "FAIL"}],
                         params={"mode": "live", "from_local_program": True})
        self.job("scenario", [{"test": "scenario:checkout.flow", "run": "PASS"}])
        by_test = self.p.run_history.latest()
        rows = sorted(by_test.values(), key=lambda r: r["at"], reverse=True)
        self.assertEqual(set(by_test), {"buy", "PwFw:shop.spec.ts::cart", "PwFw:pay.spec.ts::card",
                                        "scenario:checkout.flow"}, "a Playwright project's tests appear")
        self.assertEqual((by_test["buy"]["result"], by_test["buy"]["job"]), ("PASS", newer), "newest per test")
        self.assertEqual(by_test["PwFw:pay.spec.ts::card"]["job"], local, "a run recorded from a tester's program")
        self.assertEqual([r["at"] for r in rows], sorted((r["at"] for r in rows), reverse=True), "newest first")

    def test_the_kpi_choice_and_the_results_page_are_one_function_differing_in_mode(self):
        self.job("suite", [{"test": "Fw:a.x", "run": "PASS"}], params={"mode": "live"})
        dry = self.job("suite", [{"test": "Fw:a.x", "run": "FAIL"}], params={"mode": "dry"})
        self.assertEqual(self.p.run_history.latest(mode="live")["Fw:a.x"]["result"], "PASS", "the page: live only")
        self.assertEqual(self.p.run_history.latest(mode=None)["Fw:a.x"]["job"], dry)
        self.assertEqual(self.p.app_data.latest_runs("demo", [], self.p.run_history)["Fw:a.x"]["job"], dry,
                         "the KPI screen and portfolio choice is the same one, live and dry")

    def test_a_dry_run_an_unfinished_run_and_another_projects_run_are_not_results(self):
        self.job("suite", [{"test": "Fw:a.x", "run": "PASS"}], params={"mode": "dry"})
        self.job("run", [{"test": "run1", "run": "PASS"}], status="RUNNING")
        self.job("run", [{"test": "theirs", "run": "PASS"}], project="team-w")
        mine = self.job("run", [{"test": "mine", "run": "FAIL"}])
        mark = PROJECT.set("team-w")
        try:
            self.assertEqual(list(self.p.run_history.latest()), ["theirs"])
        finally:
            PROJECT.reset(mark)
        mark = PROJECT.set("default")
        try:
            self.assertEqual([(t, r["job"]) for t, r in self.p.run_history.latest().items()], [("mine", mine)])
        finally:
            PROJECT.reset(mark)


class ResultsRouteTests(Server):
    def test_the_list_is_served_to_a_viewer_and_the_old_detail_route_still_works(self):
        self.add_user("vic", "viewer")
        vic = self.chosen_password("vic")
        jid = self.p.store.create_job("suite", app="demo", title="s", params={"mode": "live"})
        self.p.store.update_job(jid, status="FAILED", ended_at=time.time(),
                                summary={"tests": [{"test": "PwFw:a.spec.ts::x", "run": "FAIL"}]})
        status, rows, _ = self.call("/api/results", cookie=vic)
        self.assertEqual(status, 200, rows)
        self.assertEqual([(r["test"], r["result"], r["kind"], r["job"]) for r in rows],
                         [("PwFw:a.spec.ts::x", "FAIL", "suite", jid)])
        self.assertEqual(self.call("/api/results/no-such-test", cookie=vic)[0], 404)


if __name__ == "__main__":
    unittest.main()
