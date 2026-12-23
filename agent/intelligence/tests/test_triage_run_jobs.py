"""
TRI-D: the pipeline's run jobs (kind "run") keep the same neutral failure record as a framework suite run, made by the
reader of the framework whose results file their kept result folder holds (Robot's output.xml, Playwright's
results.json), and the Failure triage items show its log lines and screenshots; the run job's kept screenshots are
served through the suite-run file route, images only, project-checked and sandboxed.
"""

import json
import os
import subprocess
import sys
import time
import unittest

import helpers
from qeip.api import Platform, register_routes
from qeip.auth import PROJECT
from qeip.ingest import ingest_orchestrator_job, job_results_folder
from qeip.web import ApiError, Request, Router

SECRET = "Run-Job-S3cret"
ROBOT_SUITE = f"""*** Test Cases ***
Pay
    Pay Now

*** Keywords ***
Pay Now
    Log    opening the cart
    Log    <img src="fail.png" width="800px">    html=True
    Fail    Card declined for {SECRET}
"""


def robot_results(folder):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "Pay.robot").write_text(ROBOT_SUITE, encoding="utf-8")
    (folder / "fail.png").write_bytes(b"\x89PNG")
    subprocess.run([sys.executable, "-m", "robot", "--console", "none", "--outputdir", str(folder),
                    str(folder / "Pay.robot")], check=False)


def playwright_results(folder, root):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "fail.png").write_bytes(b"\x89PNG")
    spec = {"title": "pay", "file": "tests/pay.spec.ts", "tags": [], "tests": [
        {"projectName": "chromium", "status": "unexpected", "annotations": [], "results": [
            {"status": "failed", "duration": 5, "error": {"message": f"declined {SECRET}"},
             "steps": [{"title": "pay", "steps": [], "error": {"message": "declined"}}],
             "stdout": [{"text": "opening the cart\n"}],
             "attachments": [{"name": "screenshot", "contentType": "image/png",
                              "path": str((folder / "fail.png").resolve())}]}]}]}
    (folder / "results.json").write_text(json.dumps(
        {"config": {"rootDir": str(root)}, "suites": [{"title": "pay", "file": "tests/pay.spec.ts", "specs": [spec]}]}),
        encoding="utf-8")


class RunJobFailureTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        self.p = Platform(self.paths, start_threads=False)
        self.router = Router()
        register_routes(self.router, self.p)

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def run_job(self, make, test="t1", label="1"):
        results = self.paths.generated / test / "results"
        make(results)
        helpers.write(self.paths.generated / test / "run_report.json", {
            "outputs": {"results": str(results)},
            "run_result": {"result": "FAIL", "failure": {"label": label, "message": "m"},
                           "steps": [{"step": 1, "label": label, "run": "FAIL"}]},
            "steps": [{"step": 1, "label": label, "capability": "click", "status": "LOCATED", "run": "FAIL",
                       "run_message": "step failed"}], "seconds": 3})
        job = self.p.store.create_job("run", params={"tests": [test]})
        self.p.store.update_job(job, started_at=time.time() - 5, status="DONE")
        ingest_orchestrator_job(self.p.store, self.p.store.get_job(job), self.paths, self.p.settings,
                                lambda j: {SECRET})
        return job

    def serve(self, job, path, user=None):
        url = f"/api/suite-runs/{job}/files/{path}"
        handler, params, _ = self.router.match_route("GET", url)
        return handler(Request("GET", url, {}, b"", user=user), **params)

    def check_item(self, job):
        _info, items = self.p.triage_agent.items(f"job:{job}")
        item = next(i for i in items if i["test"] == "t1")
        self.assertEqual(str(item["step"]), "1")
        self.assertTrue(any("opening the cart" in line for line in item["log"]), item)
        self.assertEqual(item["screenshots"], ["t1/results/fail.png"])
        self.assertNotIn(SECRET, json.dumps(items), "masked on the way to the screen")
        kept = job_results_folder(self.paths.data, job, "t1")
        self.assertTrue((kept / "failures.json").is_file(), "kept beside the run job's own copy of the result")
        self.assertNotIn(SECRET, (kept / "failures.json").read_text(encoding="utf-8"))
        return item

    def test_a_robot_run_job_has_its_log_lines_and_screenshot(self):
        job = self.run_job(robot_results)
        self.check_item(job)
        self.assertEqual(self.serve(job, "t1/results/fail.png").body[:4], b"\x89PNG")

    def test_a_playwright_run_job_has_its_log_lines_and_screenshot(self):
        job = self.run_job(lambda folder: playwright_results(folder, self.paths.repo))
        self.check_item(job)
        self.assertEqual(self.serve(job, "t1/results/fail.png").body[:4], b"\x89PNG")

    def test_misuse_of_the_file_route(self):
        job = self.run_job(robot_results)
        kept = job_results_folder(self.paths.data, job, "t1")
        (self.paths.data / "job_results" / "secret.png").write_bytes(b"\x89PNG")
        outside = self.paths.data / "outside"
        outside.mkdir()
        (outside / "x.png").write_bytes(b"\x89PNG")
        for path in ("t1/results/../../secret.png", "t1/results/../failures.json", "../t1/results/fail.png",
                     "t1/failures.json", "t1/results/output.xml", "t1/results/log.html", "t1/run_report.json",
                     "x/results/fail.png"):
            with self.assertRaises(ApiError, msg=path) as caught:
                self.serve(job, path)
            self.assertIn(caught.exception.status, (403, 404), path)
        (kept / "results" / "real").mkdir()
        (kept / "results" / "real" / "a.png").write_bytes(b"\x89PNG")
        try:
            os.symlink(outside, kept / "results" / "link", target_is_directory=True)
            os.symlink(kept / "results" / "real", kept / "results" / "alias", target_is_directory=True)
        except (OSError, NotImplementedError):
            import _winapi
            _winapi.CreateJunction(str(outside), str(kept / "results" / "link"))
            _winapi.CreateJunction(str(kept / "results" / "real"), str(kept / "results" / "alias"))
        for path in ("t1/results/link/x.png", "t1/results/alias/a.png"):
            with self.assertRaises(ApiError, msg=path) as caught:
                self.serve(job, path)
            self.assertEqual(caught.exception.status, 403, "a link or junction inside the folder is refused")
        self.assertEqual(self.serve(job, "t1/results/real/a.png").body[:4], b"\x89PNG", "the plain path is served")

    def test_misuse_another_projects_run_job(self):
        token = PROJECT.set("other-project")
        try:
            job = self.run_job(robot_results)
        finally:
            PROJECT.reset(token)
        with self.assertRaises(ApiError) as caught:
            self.serve(job, "t1/results/fail.png", user={"name": "x", "project": "mine", "perms": ["*"]})
        self.assertEqual(caught.exception.status, 403)
        token = PROJECT.set("mine")
        try:
            with self.assertRaises(KeyError):
                self.p.triage_agent.items(f"job:{job}")
        finally:
            PROJECT.reset(token)


class RobotSuiteJobTests(unittest.TestCase):
    """A framework suite job read from Robot's output.xml (format robot-xml) keeps failures.json too."""

    def test_a_robot_suite_job_writes_failures_json(self):
        with helpers.temp_repo() as paths:
            p = Platform(paths, start_threads=False)
            try:
                p._run_secret_values = lambda job: {SECRET}
                job_dir = paths.data / "suite_run_r53e"
                robot_results(job_dir)
                params = {"framework": "shop", "root": str(paths.repo), "results": paths.rel(job_dir),
                          "results_file": "output.xml", "results_format": "robot-xml"}
                job = p.store.create_job("suite", title="t", params=params)
                p.store.update_job(job, status="DONE", started_at=time.time() - 5)
                summary = p._finish_suite_run(p.store.get_job(job))
                self.assertEqual([t["status"] for t in summary["tests"]], ["FAIL"])
                records = json.loads((job_dir / "failures.json").read_text(encoding="utf-8"))
                self.assertEqual(len(records), 1)
                self.assertIn("opening the cart", " ".join(records[0]["log"]))
                self.assertEqual(records[0]["screenshots"], ["fail.png"])
                self.assertNotIn(SECRET, json.dumps(records))
                _info, items = p.triage_agent.items(f"job:{job}")
                self.assertEqual(items[0]["screenshots"], ["fail.png"])
                self.assertNotIn(SECRET, json.dumps(items))
            finally:
                p.close()


if __name__ == "__main__":
    unittest.main()
