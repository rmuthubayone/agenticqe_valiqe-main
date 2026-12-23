"""
The standalone builder's Dashboard (e2e/metrics.py): execution metrics from the runs in a scenario folder's Results
(run.json each), per period, scenario and live / dry runs; its route is on the builder's own server only.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_e2e_metrics.py -v
"""

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

import helpers
import test_e2e_engine  # noqa: F401  (sets E2E_PROJECT before the e2e package is first imported)
import e2e.config  # noqa: E402
from e2e import metrics
from e2e.server import register
from qeip.web import Router

TODAY = date(2026, 11, 10)


def step(sid, status, framework="Orders", seconds=None, reason=""):
    s = {"id": sid, "framework": framework, "title": f"Title {sid}", "status": status, "reason": reason}
    if seconds is not None:
        s["seconds"] = seconds
    return s


def run(results, name, started, minutes, steps, **more):
    folder = results / f"{name}-{started.replace('-', '').replace(':', '').replace('T', '-')}"
    finished = f"{started[:11]}{int(started[11:13]) + minutes // 60:02d}:{int(started[14:16]) + minutes % 60:02d}:00"
    failed = sum(1 for s in steps if s["status"] not in ("PASS", "SKIPPED"))
    helpers.write(folder / "run.json", {"scenario": name, "started": started, "finished": finished, "failed_steps": failed,
                                        "rows": [{"row": 1, "steps": steps}], **more})


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.results = Path(self._tmp.name) / "Results"
        r = self.results
        run(r, "Order", "2026-11-10T09:00:00", 10, [step("order1", "PASS", seconds=100), step("pick1", "PASS", "Warehouse", 200)])
        run(r, "Order", "2026-11-09T09:00:00", 20, [step("order1", "PASS", seconds=300),
                                                     step("pick1", "FAIL", "Warehouse", 400, "Pick list not found"),
                                                     step("pick2", "NOT RUN", "Warehouse", reason="an earlier step failed")])
        run(r, "Order", "2026-11-08T09:00:00", 5, [step("order1", "SKIPPED", reason="commented out"),
                                                    step("pick1", "PASS", "Warehouse", 60)], started_from=2)
        run(r, "Return", "2026-11-09T10:00:00", 2, [step("order9", "STOPPED"), step("order10", "NOT RUN")], stopped=True)
        run(r, "Return", "2026-11-10T11:00:00", 1, [step("order9", "PASS", seconds=30)], dry=True)
        run(r, "Order", "2026-11-01T09:00:00", 30, [step("order1", "FAIL", seconds=50, reason="old")])   # the week before
        run(r, "Order", "2026-08-01T09:00:00", 30, [step("order1", "PASS", seconds=50)])                  # months ago
        helpers.write(r / "Broken-20261110-120000" / "run.json", "{not json")
        helpers.write(r / "Deleted Scenarios" / "Old.json", {"name": "Old"})

    def tearDown(self):
        self._tmp.cleanup()

    def test_the_week(self):
        d = metrics.dashboard(self.results, days=7, today=TODAY)
        t = d["totals"]
        self.assertEqual((t["runs"], t["passed"], t["failed"], t["stopped"]), (4, 2, 1, 1), "the dry run is not a live run")
        self.assertEqual(t["pass_rate"], 50.0)
        self.assertEqual((t["steps"], t["steps_passed"], t["step_pass_rate"]), (5, 4, 80.0),
                         "skipped, not run and stopped steps count in neither rate")
        self.assertEqual(t["avg_s"], round((600 + 1200 + 300 + 120) / 4, 1))
        self.assertEqual((d["before"]["runs"], d["before"]["pass_rate"]), (1, 0.0), "the 7 days before")
        self.assertEqual(d["period"], {"days": 7, "from": "2026-11-04", "to": "2026-11-10", "mode": "live", "weekly": False})
        self.assertEqual([x["day"] for x in d["trend"]][-3:], ["2026-11-08", "2026-11-09", "2026-11-10"])
        self.assertEqual(len(d["trend"]), 7, "every day, empty ones too")
        self.assertEqual({k: d["trend"][-2][k] for k in ("passed", "failed", "stopped")}, {"passed": 0, "failed": 1, "stopped": 1})
        self.assertEqual(d["scenario_names"], ["Order", "Return"])

        order = next(s for s in d["scenarios"] if s["scenario"] == "Order")
        self.assertEqual((order["runs"], order["pass_rate"], order["last_status"]), (3, 66.7, "PASS"))
        self.assertEqual([x["result"] for x in order["strip"]], ["PASS", "FAIL", "PASS"], "oldest first")
        self.assertEqual(d["scenarios"][0]["scenario"], "Return", "the scenario that passes least first")

        self.assertEqual([(f["framework"], f["steps"], f["failed"]) for f in d["frameworks"]], [("Warehouse", 3, 1), ("Orders", 2, 0)])
        self.assertEqual([(s["step"], s["failures"], s["runs"], s["last_reason"]) for s in d["failing"]],
                         [("pick1", 1, 3, "Pick list not found")])
        self.assertEqual([(s["step"], s["avg_s"], s["max_s"]) for s in d["slowest"]][0], ("pick1", 220.0, 400.0))
        self.assertEqual([r["started"] for r in d["recent"]][0], "2026-11-10T09:00:00", "newest first")

    def test_filters(self):
        d = metrics.dashboard(self.results, days=7, mode="dry", today=TODAY)
        self.assertEqual((d["totals"]["runs"], d["recent"][0]["dry"]), (1, True))
        self.assertEqual(metrics.dashboard(self.results, days=7, mode="all", today=TODAY)["totals"]["runs"], 5)
        d = metrics.dashboard(self.results, days=7, scenario="Return", today=TODAY)
        self.assertEqual(([s["scenario"] for s in d["scenarios"]], d["scenario_names"]), (["Return"], ["Order", "Return"]),
                         "the filter keeps every name to choose from")
        d = metrics.dashboard(self.results, days=0, today=TODAY)
        self.assertEqual((d["totals"]["runs"], d["before"], d["period"]["from"]), (6, None, "2026-08-01"))
        self.assertTrue(d["period"]["weekly"], "past 90 days: per week")
        self.assertEqual(d["trend"][0]["day"], "2026-07-27", "the week from Monday")
        self.assertEqual(metrics.dashboard(self.results, days="13", today=TODAY)["period"]["days"], 30, "an unknown period: 30 days")
        self.assertEqual(metrics.dashboard(Path(self._tmp.name) / "none", today=TODAY)["totals"]["runs"], 0)

    def test_a_deleted_scenario_counts_nowhere(self):
        """Only the scenarios in the folder now count: a deleted one's runs are in no figure, and a new scenario of a
        deleted one's name counts only the runs after that delete."""
        scenarios = Path(self._tmp.name) / "Scenarios"
        helpers.write(scenarios / "Order.json", {"name": "Order"})          # Return was deleted
        helpers.write(self.results / "Deleted Scenarios" / "Return-20261109-120000.json", {"name": "Return"})
        d = metrics.dashboard(self.results, days=0, mode="all", today=TODAY, scenarios=scenarios)
        self.assertEqual(([s["scenario"] for s in d["scenarios"]], d["scenario_names"]), (["Order"], ["Order"]))
        self.assertEqual(d["totals"]["runs"], 5)
        self.assertNotIn("Return", {r["scenario"] for r in d["recent"]})
        # a new Return, made after the delete: only its run after the delete (the dry run of 10 Nov) counts
        helpers.write(scenarios / "Return.json", {"name": "Return"})
        d = metrics.dashboard(self.results, days=0, mode="all", today=TODAY, scenarios=scenarios)
        self.assertEqual([(s["scenario"], s["runs"]) for s in d["scenarios"] if s["scenario"] == "Return"], [("Return", 1)])
        self.assertEqual(metrics.dashboard(self.results, days=0, mode="all", today=TODAY)["totals"]["runs"], 7,
                         "without the folder: every run, as before")

    def test_a_run_rewritten_is_read_again(self):
        self.assertEqual(metrics.dashboard(self.results, days=7, today=TODAY)["totals"]["failed"], 1)
        run(self.results, "Order", "2026-11-09T09:00:00", 20, [step("order1", "PASS", seconds=300), step("pick1", "PASS", "Warehouse", 401)])
        self.assertEqual(metrics.dashboard(self.results, days=7, today=TODAY)["totals"]["failed"], 0)

    def test_runs_the_platform_hides_are_in_no_figure(self):
        """NEW-215: the runs the platform says are another project's (hidden: their folder names) count nowhere."""
        every = metrics.dashboard(self.results, days=0, mode="all", today=TODAY)
        asked = []
        hide = lambda folders: asked.extend(folders) or {f.name for f in folders if f.name.startswith("Return-")}  # noqa: E731
        d = metrics.dashboard(self.results, days=0, mode="all", today=TODAY, hidden=hide)
        self.assertTrue(asked, "the platform is asked about the folder's runs")
        self.assertEqual(d["totals"]["runs"], every["totals"]["runs"] - 2)
        self.assertNotIn("Return", d["scenario_names"])
        self.assertNotIn("Return", [s["scenario"] for s in d["scenarios"]])
        self.assertFalse([r for r in d["recent"] if r["scenario"] == "Return"])


class RouteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name) / "E2E"
        helpers.write(self.folder / "frameworks.json", {"frameworks": {}})
        run(self.folder / "Results", "Flow", date.today().isoformat() + "T09:00:00", 3, [step("s1", "PASS", seconds=5)])
        run(self.folder / "Results", "Gone", date.today().isoformat() + "T08:00:00", 3, [step("s1", "PASS", seconds=5)])
        helpers.write(self.folder / "Scenarios" / "Flow.json", {"name": "Flow", "steps": []})   # Gone was deleted
        self._was = e2e.config.PROJECT
        e2e.config.use_project(self.folder)

    def tearDown(self):
        e2e.config.use_project(self._was)
        self._tmp.cleanup()

    def get(self, server, path, cookie=None):
        req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{path}", headers={"Cookie": cookie} if cookie else {})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, None

    def test_in_both_editions(self):
        """The dashboard is the builder's, in both editions (ARC-26): the Scenario Builder edition's Dashboard and
        full VALIQE's Scenario dashboard read GET /api/e2e/dashboard."""
        builder = helpers.BuilderEdition(self.folder)
        server = builder.server
        try:
            status, body = self.get(server, "/api/e2e/dashboard?days=7")
            self.assertEqual((status, body["totals"]["runs"], body["scenarios"][0]["scenario"]), (200, 1, "Flow"))
            data = json.dumps({"name": "ann", "password": "a long secret 1"}).encode()
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/api/users", data=data,
                                                          headers={"Content-Type": "application/json"})).close()
            self.assertEqual(self.get(server, "/api/e2e/dashboard")[0], 401, "with sign-in on: a session first")
        finally:
            builder.close()

        class Patterns(Router):
            seen = []

            def add(self, method, pattern, handler):
                self.seen.append(pattern)
        register(Patterns(), None)          # the routes the platform registers under /api/e2e, in both editions
        self.assertIn("/api/dashboard", Patterns.seen)


if __name__ == "__main__":
    unittest.main()
