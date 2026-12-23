"""
NEW-258: a live scenario run refused for a held-back test (NEW-247, qeip/later_runs.py) starts anyway only when a
person confirms it: the confirmation names the held-back tests they were shown, holds for that one run (never
remembered, never a setting), is audited (who, which tests), needs the right to start the run and stays in the
person's own project. A schedule, a batch or a call without the confirmation stays refused.

    cd agent/intelligence/tests && python -m unittest discover -s . -p test_run_anyway.py
"""

import json
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import helpers
import test_e2e_engine  # noqa: F401  (sets E2E_PROJECT before the e2e package is first imported)
import e2e.config  # noqa: E402
from qeip import auth as auth_mod  # noqa: E402
from qeip import later_runs  # noqa: E402
from qeip.web import ApiError  # noqa: E402


class RunAnyway(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        work = Path(self._tmp.name)
        fw = work / "Web-Framework"
        helpers.write(fw / "Resources" / "Common.resource", "*** Keywords ***\nOpen It\n    No Operation\n")
        helpers.write(fw / "Tests" / "a.robot", "*** Test Cases ***\nA\n    No Operation\n")
        helpers.write(fw / "Tests" / "b.robot", "*** Test Cases ***\nB\n    No Operation\n")
        self.folder = work / "E2E"
        helpers.write(self.folder / "frameworks.json", {"frameworks": {"Web": {"path": "../Web-Framework"}}})
        helpers.write(self.folder / "Scenarios" / "Flow.json", {"name": "Flow", "steps": [
            {"id": "s1", "framework": "Web", "test": "Tests/a.robot"}]})
        helpers.write(self.folder / "Scenarios" / "Other.json", {"name": "Other", "steps": [
            {"id": "s1", "framework": "Web", "test": "Tests/b.robot"}]})
        helpers.write(self.folder / "config.json", {"TEST_DATA_FORMAT": "json"})
        self._was = e2e.config.PROJECT
        e2e.config.use_project(self.folder)
        self._sleep = auth_mod.time.sleep
        auth_mod.time.sleep = lambda s: None
        self.builder = helpers.BuilderEdition(self.folder)
        self.platform = self.builder.platform
        self.bridge = self.platform.e2e
        self.generated = self.platform.paths.generated
        self.t1 = self.built("t1", fw / "Tests" / "a.robot")
        self.t2 = self.built("t2", fw / "Tests" / "b.robot")
        self.second_pass = later_runs.second_pass()
        self.second_pass.record_run(self.t1, "PASS")
        self.second_pass.record_run(self.t1, "FAIL", keyword="Open It")           # held back
        for patch in (mock.patch("e2e.server.Studio.refuse_unchecked", return_value={}),
                      mock.patch.object(self.bridge.runner, "submit", return_value="job-1")):
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        auth_mod.time.sleep = self._sleep
        self.builder.close()
        e2e.config.use_project(self._was)
        self._tmp.cleanup()

    def built(self, name, published):
        out = self.generated / name
        helpers.write(out / "generated_test.parts.json", {"locators": [{"name": "A"}]})
        helpers.write(out / "run_report.json", {"out": str(out), "outputs": {
            "suite": str(out / "generated_test"), "final_suite": str(published)}})
        return out

    def send(self, path, method="GET", body=None, cookie=None):
        """(status, json answer, Set-Cookie) of one request to the builder."""
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        if cookie:
            headers["Cookie"] = cookie
        req = urllib.request.Request(self.builder.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, json.loads(resp.read()), resp.headers.get("Set-Cookie")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read()), None

    def call(self, *args, **kw):
        return self.send(*args, **kw)[:2]

    def people(self):
        """{name: session cookie}: an administrator, a view-only person and an executor."""
        _, _, cookie = self.send("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})
        out = {"ann": cookie.split(";")[0]}
        for name, role in (("vic", "viewer"), ("rex", "executor")):
            self.assertEqual(self.call("/api/users", "POST", {"name": name, "password": "first pass 1", "project": "default",
                                                              "role": role}, cookie=out["ann"])[0], 200)
            _, _, signed = self.send("/api/login", "POST", {"name": name, "password": "first pass 1"})
            out[name] = signed.split(";")[0]
            self.assertEqual(self.call("/api/account/password", "POST", {"current": "first pass 1",
                                                                         "password": f"{name} own pass"}, cookie=out[name])[0], 200)
        return out

    def audit(self, action):
        return [r for r in self.platform.store.rows("audit") if r.get("action") == action]

    def test_refused_without_the_confirmation_and_started_with_it_for_that_run_only(self):
        run = "/api/e2e/scenarios/Flow/run"
        status, refused = self.call(run, "POST", {"mode": "run"})
        self.assertEqual(status, 422, refused)
        self.assertEqual([t["test"] for t in refused["detail"]["not_ready"]], ["t1"])
        self.assertEqual(self.audit("run_anyway"), [])
        for wrong in (True, "t1", [1], [""]):
            self.assertEqual(self.call(run, "POST", {"mode": "run", "run_anyway": wrong})[0], 400, wrong)
        status, wrong = self.call(run, "POST", {"mode": "run", "run_anyway": ["t2"]})   # not the test held back
        self.assertEqual(status, 422, wrong)
        status, started = self.call(run, "POST", {"mode": "run", "run_anyway": ["t1"]})
        self.assertEqual((status, started.get("job")), (200, "job-1"), started)
        rows = self.audit("run_anyway")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["target"], "job-1")
        self.assertEqual([t["test"] for t in rows[0]["after"]["tests"]], ["t1"])
        # the confirmation does not carry to the next run: not remembered, not a setting
        self.assertEqual(self.call(run, "POST", {"mode": "run"})[0], 422)
        self.assertEqual(len(self.audit("run_anyway")), 1)
        # a dry run needs none and writes no confirmation row
        self.assertEqual(self.call(run, "POST", {"mode": "dry"})[0], 200)
        self.assertEqual(len(self.audit("run_anyway")), 1)

    def test_a_confirmation_does_not_cover_a_test_held_after_the_person_looked(self):
        self.second_pass.record_run(self.t2, "PASS")
        self.second_pass.record_run(self.t2, "FAIL")
        helpers.write(self.folder / "Scenarios" / "Flow.json", {"name": "Flow", "steps": [
            {"id": "s1", "framework": "Web", "test": "Tests/a.robot"},
            {"id": "s2", "framework": "Web", "test": "Tests/b.robot"}]})
        status, body = self.call("/api/e2e/scenarios/Flow/run", "POST", {"mode": "run", "run_anyway": ["t1"]})
        self.assertEqual(status, 422, body)
        self.assertEqual(sorted(t["test"] for t in body["detail"]["not_ready"]), ["t1", "t2"])

    def test_a_batch_a_schedule_a_rerun_and_a_matrix_behave_the_same(self):
        with e2e.config.within_project(self.folder):
            with self.assertRaises(ApiError) as caught:
                self.bridge.run_many(["Flow", "Other"], {"mode": "run"})
            self.assertIn("not_ready", caught.exception.detail)
            self.assertEqual(self.bridge.run_many(["Flow", "Other"], {"mode": "run", "run_anyway": ["t1"]})["job"], "job-1")
        self.assertEqual([r["target"] for r in self.audit("run_anyway")], ["job-1"])
        # a schedule, even one saved with the confirmation in its params, never carries it
        from qeip.scheduler import Scheduler
        seen = []
        scheduler = Scheduler(mock.MagicMock(), lambda kind, params: seen.append(params) or ["j"], mock.MagicMock())
        scheduler.fire({"name": "nightly", "kind": "scenarios", "params": {"scenarios": "Flow", "run_anyway": ["t1"]}},
                       time.localtime())
        self.assertTrue(seen and "run_anyway" not in seen[0], seen)
        # the platform's own scenarios job (what a schedule starts) builds its request without it
        with e2e.config.within_project(self.folder):
            with self.assertRaises(ApiError) as caught:
                self.platform.start_kept("scenarios", {"scenarios": "Flow,Other", "run_anyway": ["t1"]}, "scheduler",
                                         approved=False)
        self.assertIn("not_ready", caught.exception.detail)
        # a rerun from the failure: refused, and started with this request's confirmation only
        run = self.folder / "Results" / "Flow-20261201-101010"
        helpers.write(run / "run.json", {"scenario": "Flow", "failed_steps": 1, "rows": [{"row": 1, "steps": [
            {"id": "s1", "framework": "Web", "title": "A", "status": "FAIL", "reason": "x"}]}]})
        self.assertEqual(self.call(f"/api/e2e/runs/{run.name}/rerun", "POST", {})[0], 422)
        status, again = self.call(f"/api/e2e/runs/{run.name}/rerun", "POST", {"run_anyway": ["t1"]})
        self.assertEqual((status, again.get("job")), (200, "job-1"), again)
        # a matrix run says the held-back tests in each refused entry
        with e2e.config.within_project(self.folder):
            matrix = self.bridge.run_matrix("Flow", {"mode": "run"})["matrix"]
        self.assertTrue(matrix and all(e.get("not_ready") for e in matrix), matrix)

    def test_an_approval_keeps_who_confirmed_and_the_audit_row_names_confirmer_and_approver(self):
        """NEW-265: a run waiting for an environment's approval keeps the confirmation (the tests, and who - the
        signed-in person, never a field of the request); approved, the audit row names both people."""
        from qeip.environments import ApprovalNeeded
        gates = self.platform.environments
        for patch in (mock.patch.object(self.bridge, "_gated", return_value=[("shop", "qa")]),
                      mock.patch.object(gates, "needs_approval", return_value=True),
                      mock.patch.object(gates, "auth_on", return_value=True)):
            patch.start()
            self.addCleanup(patch.stop)
        forged = {"mode": "run", "environment": "qa", "run_anyway": ["t1"], "confirmed_by": "boss", "approved_by": "boss"}
        with e2e.config.within_project(self.folder):
            with self.assertRaises(ApprovalNeeded) as asked:
                self.bridge.run("Flow", forged, actor="ann")
            self.assertEqual(self.audit("run_anyway"), [], "nothing started, nothing confirmed yet")
            row = next(a for a in gates.approvals() if a["id"] == asked.exception.approval)
            self.assertEqual(row["request"]["run_anyway"], ["t1"])
            self.assertEqual(row["request"]["confirmed_by"], "ann", "the signed-in person, not the client's field")
            self.assertNotIn("approved_by", row["request"])
            gates.decide(row["id"], "approve", "bob", self.platform.start_kept)
        rows = self.audit("run_anyway")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["after"]["confirmed_by"], rows[0]["after"]["approved_by"]), ("ann", "bob"))
        self.assertEqual([t["test"] for t in rows[0]["after"]["tests"]], ["t1"])
        # a direct run (no approval) never takes the two names from the request
        with mock.patch.object(self.bridge, "_gated", return_value=[]):
            with e2e.config.within_project(self.folder):
                self.bridge.run("Flow", {"mode": "run", "run_anyway": ["t1"], "confirmed_by": "boss", "approved_by": "boss"},
                                actor="ann")
        rows = self.audit("run_anyway")
        self.assertEqual(len(rows), 2)
        last = next(r for r in rows if "approved_by" not in r["after"])
        self.assertNotIn("confirmed_by", last["after"])
        self.assertNotIn("approved_by", last["after"])
        self.assertEqual(last["actor"], "ann")


    def test_misuse_another_projects_scenario_and_a_view_only_role(self):
        people = self.people()
        confirmed = {"mode": "run", "run_anyway": ["t1"]}
        self.assertEqual(self.call("/api/e2e/scenarios/Elsewhere/run", "POST", confirmed, cookie=people["ann"])[0], 404,
                         "a scenario of another project is not in this one")
        self.assertEqual(self.call("/api/e2e/scenarios/Flow/run", "POST", confirmed, cookie=people["vic"])[0], 403,
                         "a view-only role cannot run anyway")
        self.assertEqual(self.call("/api/e2e/runs/Flow-20261201-101010/rerun", "POST", confirmed, cookie=people["vic"])[0], 403)
        self.assertEqual(self.call("/api/e2e/scenarios/Flow/run", "POST", confirmed)[0], 401, "nobody signed in")
        self.assertEqual(self.audit("run_anyway"), [])
        status, body = self.call("/api/e2e/scenarios/Flow/run", "POST", confirmed, cookie=people["rex"])
        self.assertEqual(status, 200, body)                # the right to start the run is the right to run anyway
        self.assertEqual(self.audit("run_anyway")[0]["actor"], "rex")


if __name__ == "__main__":
    unittest.main()
