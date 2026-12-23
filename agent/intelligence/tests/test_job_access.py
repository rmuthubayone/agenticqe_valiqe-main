"""
What a job shows to whom (SEC-58), over the real server: the command, exit code, raw log and stage logs of a job are
for those with "See job commands, exit codes and technical logs" (exec.logs: authoring and admin roles by default).
A person without it - a role that only reads and runs - gets the job without them and, of its log, only the lines
written for people, from the API itself, not only on screen; a custom role saved before the permission existed
keeps seeing logs when it authors.

Run (agent/intelligence/tests):
    python -m unittest test_job_access -v
"""

import json
import time
import unittest

import helpers  # noqa: F401  (puts the platform on the path)
from qeip.config import write_json
from qeip.routes.jobs import plain_log_lines
from test_identity import Server

LOG = ("$ runner --secret-flag --token=abc\n"
       "RAW-LOG-LINE Traceback (most recent call last): internal detail\n"
       "[1/1] checkout\n"
       "» Running checkout\n"
       "  [run] ... FAILED exit 2 at C:/internal/path/run.py\n"
       "!! failed [run] Step 3 could not click Pay. What to do: fix the locator. Evidence: shot.png\n")


class JobAccessTests(Server):
    eve_user = {"perms": []}               # a signed-in person without exec.logs

    def setUp(self):
        super().setUp()
        for name, role in (("eve", self.runner()), ("tess", "test_engineer")):
            self.add_user(name, role)
        self.eve, self.tess = self.chosen_password("eve"), self.chosen_password("tess")
        log = self.paths.logs / "failed-run.log"
        log.write_bytes(LOG.encode("utf-8"))
        store = self.p.store
        self.job = store.create_job("build", app="demo", title="Checkout build", command=["runner", "--secret-flag"],
                                    params={"tests": ["checkout"]}, log_path=log)
        store.update_job(self.job, status="FAILED", started_at=time.time() - 30, ended_at=time.time() - 5,
                         exit_code=2, summary={"tests": [{"test": "checkout", "failure": {
                             "stage": "run", "message": "Step 3 could not click Pay", "first_step": 3,
                             "log": "C:/internal/stage.log", "log_tail": ["STAGE-RAW-LINE"]}}]})
        self.log_file = str(log)
        detail = {"failure": {"stage": "run", "log": "C:/internal/stage.log", "log_tail": ["STAGE-RAW-LINE"]}}
        store.add_rows("stage_outcomes", [{"job_id": self.job, "test": "checkout", "stage": "run", "status": "FAILED",
                                           "detail": detail, "source_path": "C:/internal/report.json"}])
        store.add_rows("step_outcomes", [{"job_id": self.job, "test": "checkout", "step_no": 3, "step_text": "Click Pay",
                                          "result": "FAIL", "message": "could not click", "detail": detail,
                                          "source_path": "C:/internal/report.json"}])

    def test_run_d_a_job_result_route_refuses_what_is_not_a_run_jobs_kept_result(self):
        """RUN-D: ?job= and /jobs/<id>/files: a build job, a job that did not run the test, an unknown job, a way out of
        the folder, and a run job whose folder is gone; the one that kept its result opens."""
        helpers.write(self.paths.tests_dir / "chk" / "test_case.json", {"objective": "o", "steps": []})
        store = self.p.store
        run = store.create_job("run", app="demo", title="r", command=["x"], params={"tests": ["chk"]})
        store.update_job(run, status="DONE", summary={"tests": [{"test": "chk", "own_result": True}]})
        kept = self.paths.data / "job_results" / run / "chk"
        helpers.write(kept / "run_report.json", {"robot": {"result": "PASS"}, "steps": []})
        helpers.write(kept / "results" / "log.html", "<html>mine</html>")
        self.assertEqual(self.status_of(f"/api/results/chk?job={run}", self.tess), 200)
        self.assertEqual(self.status_of(f"/api/results/chk/jobs/{run}/files/log.html", self.tess), 200)
        for job in (self.job, "nojob", "..%2F..", "x%2Fy"):
            self.assertEqual(self.status_of(f"/api/results/chk?job={job}", self.tess), 404, job)
        self.assertEqual(self.status_of(f"/api/results/other?job={run}", self.tess), 404, "the job did not run it")
        self.assertEqual(self.status_of(f"/api/results/chk/jobs/{run}/files/..%2F..%2Fpass", self.tess) in (403, 404), True)
        import shutil
        shutil.rmtree(self.paths.data / "job_results" / run)
        self.assertEqual(self.status_of(f"/api/results/chk?job={run}", self.tess), 404, "cleaned up")

    def test_new_194_a_suite_runs_report_links_come_with_the_job_from_its_family_map(self):
        """The Suite runs screen draws a run's report links from the job (its framework family's map), for each
        family, for a run kept from before (no links stored), and for a person without the logs right."""
        store = self.p.store
        runs = {}
        for name, summary in (("robot", {"kind": "robot", "tests": []}),
                              ("playwright", {"kind": "playwright", "tests": [], "execution_report": "report/index.html"})):
            runs[name] = store.create_job("suite", app="demo", title=name, command=["x"], params={})
            store.update_job(runs[name], status="DONE", summary=summary)
        for cookie in (self.tess, self.eve):
            status, job, _ = self.call(f"/api/jobs/{runs['robot']}", cookie=cookie)
            self.assertEqual(status, 200, job)
            self.assertEqual([r["path"] for r in job["summary"]["reports"]], ["log.html", "report.html"])
            status, job, _ = self.call(f"/api/jobs/{runs['playwright']}", cookie=cookie)
            self.assertEqual([(r["label"], r["path"]) for r in job["summary"]["reports"]],
                             [("Execution report", "report/index.html"), ("Playwright report", "html/index.html")])
        self.assertNotIn("reports", store.get_job(runs["robot"])["summary"], "read when shown, never stored")
        status, job, _ = self.call(f"/api/jobs/{self.job}", cookie=self.tess)
        self.assertNotIn("reports", job["summary"], "a build is not a suite run")

    def test_a_role_that_only_runs_gets_no_command_exit_code_or_raw_log_from_the_api(self):
        status, job, _ = self.call(f"/api/jobs/{self.job}", cookie=self.eve)
        self.assertEqual(status, 200, job)
        text = json.dumps(job)
        for hidden in ("--secret-flag", "exit_code", "log_path", "STAGE-RAW-LINE", "internal/stage.log"):
            self.assertNotIn(hidden, text)
        self.assertTrue(job["plain"])
        self.assertEqual((job["status"], job["summary"]["tests"][0]["failure"]["message"]),
                         ("FAILED", "Step 3 could not click Pay"), "the status and plain summary stay")
        listed = json.dumps(self.call("/api/jobs", cookie=self.eve)[1])
        self.assertNotIn("--secret-flag", listed, "the job list leaves the command out too")
        status, log, _ = self.call(f"/api/jobs/{self.job}/log", cookie=self.eve)
        self.assertEqual(status, 200, log)
        self.assertTrue(log["plain"])
        for hidden in ("RAW-LOG-LINE", "secret-flag", "internal/path", "Evidence", "shot.png"):
            self.assertNotIn(hidden, log["text"])
        self.assertIn("» Running checkout", log["text"])
        self.assertIn("!! failed [run] Step 3 could not click Pay.", log["text"], "what went wrong, in plain words")
        self.assertIn("  [run] ... FAILED\n", log["text"], "the stage strip still reads its stages")
        self.assertEqual(log["offset"], log["size"], "the whole log was read")
        # the raw log file itself is not served to them either
        self.assertEqual(self.call(f"/api/file?path={self.log_file}", cookie=self.eve)[0], 403)

    def test_steps_and_stages_leave_out_stage_logs_and_report_paths_for_a_role_that_only_runs(self):
        """SEC-61: every way in to the rows, the job's steps (all or one test's) and its stages."""
        for path in ("steps", "steps?test=checkout", "stages"):
            status, rows, _ = self.call(f"/api/jobs/{self.job}/{path}", cookie=self.eve)
            self.assertEqual(status, 200, rows)
            self.assertEqual(len(rows), 1, path)
            text = json.dumps(rows)
            for hidden in ("STAGE-RAW-LINE", "internal/stage.log", "internal/report.json", "source_path"):
                self.assertNotIn(hidden, text, path)
        steps = self.call(f"/api/jobs/{self.job}/steps", cookie=self.eve)[1]
        self.assertEqual((steps[0]["step_text"], steps[0]["result"]), ("Click Pay", "FAIL"), "the plain facts stay")
        for who in (self.tess, self.admin):
            for path in ("steps", "stages"):
                self.assertIn("STAGE-RAW-LINE", json.dumps(self.call(f"/api/jobs/{self.job}/{path}", cookie=who)[1]))

    def test_other_ways_in_to_a_job_hide_logs_and_paths_for_a_role_that_only_runs(self):
        """NEW-31: wait, junit, self-heal, compare, the job list and the live stream, one way in each."""
        hidden = ("STAGE-RAW-LINE", "internal/stage.log", "internal/report.json", "source_path", "--secret-flag")
        for path in (f"/api/jobs/{self.job}/wait?seconds=0", f"/api/jobs/{self.job}/junit", f"/api/jobs/{self.job}/selfheal",
                     f"/api/build/{self.job}/compare", "/api/jobs", f"/api/jobs/{self.job}"):
            status, body, _ = self.call(path, cookie=self.eve, raw=True)
            text = body.decode("utf-8", "replace") if isinstance(body, bytes) else json.dumps(body)
            for word in hidden:
                self.assertNotIn(word, text, path)

    def status_of(self, path, cookie):
        return self.call(path, cookie=cookie, raw=True)[0]

    NAMES = ("stdout.txt", "STDERR.TXT", "output.xml", "Log.HTML", "trace.zip", "x-trace.ZIP", "run.log", "a.har",
             "console.txt", "debug.out", "logs/plan.txt", "Traces/t.txt", "test-results/a.txt")

    def test_a_build_stage_log_is_not_served_to_a_role_that_only_runs(self):
        """SEC-62: stage logs by name or folder, one case per name, through the file routes."""
        import urllib.parse
        helpers.write(self.paths.tests_dir / "chk" / "test_case.json", {"objective": "o", "steps": []})
        folder = self.paths.generated / "chk"
        for name in self.NAMES:
            helpers.write(folder / name, "STAGE-RAW-LINE")
        helpers.write(folder / "notes.txt", "plain notes")
        for route in ("/api/file", "/api/raw"):
            url = lambda f: f"{route}?path=" + urllib.parse.quote(str(f))
            for name in self.NAMES:
                self.assertEqual(self.status_of(url(folder / name), self.eve), 403, (route, name))
            self.assertEqual(self.status_of(url(folder / "notes.txt"), self.eve), 200, route)
        for name in ("stdout.txt", "output.xml", "run.log", "logs/plan.txt"):
            status = self.status_of("/api/file?path=" + urllib.parse.quote(str(folder / name)), self.tess)
            self.assertEqual(status, 200, f"{name} for those who see logs")

    def test_result_folders_serve_no_log_like_file_to_a_role_that_only_runs(self):
        """SEC-62: the run, result and triage file routes, one case per name; a plain file is not refused."""
        for name in self.NAMES:
            quoted = name.replace("/", "%2F")
            for who, expect in ((self.eve, 403), (self.tess, 404)):
                for route in (f"/api/suite-runs/{self.job}/files/{name}", f"/api/results/chk/files/{name}",
                              f"/api/triage/file?source=x&path={quoted}"):
                    self.assertEqual(self.status_of(route, who), expect, (route, who))
        for route in (f"/api/suite-runs/{self.job}/files/shot.png", "/api/results/chk/files/shot.png",
                      "/api/triage/file?source=x&path=shot.png"):
            self.assertNotEqual(self.status_of(route, self.eve), 403, route)

    def test_names_that_resolve_to_a_log_are_refused_like_the_log(self):
        """SEC-62: a trailing dot or space, a stream, an 8.3 short name; on the run, result, triage and file routes."""
        tricks = ["log.html.", "log.html%20", "log.html::$DATA"]
        for name in tricks:
            for route in (f"/api/suite-runs/{self.job}/files/{name}", f"/api/results/chk/files/{name}"):
                self.assertEqual(self.status_of(route, self.eve), 403, route)
        from qeip.log_files import require_logs_in
        from qeip.web import ApiError
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "log.html").write_text("x")
            for name in ["log.html.", "log.html ", "log.html::$DATA", "sub/../log.html", "LOG.HTML"]:
                with self.assertRaises(ApiError, msg=name):
                    require_logs_in(self.eve_user, base, name)
            try:                                    # the real 8.3 name, where the volume makes one
                import ctypes
                buf = ctypes.create_unicode_buffer(300)
                if (ctypes.windll.kernel32.GetShortPathNameW(str(base / "log.html"), buf, 300) and
                    Path(buf.value).name.lower() != "log.html"):
                    with self.assertRaises(ApiError, msg=buf.value):
                        require_logs_in(self.eve_user, base, Path(buf.value).name)
            except AttributeError:
                pass

    def test_a_junction_to_an_outside_logs_folder_is_refused(self):
        """NEW-36: a link that leads outside the route root to a log folder is refused (fail closed); a plain one is not."""
        import subprocess, tempfile
        from pathlib import Path
        from qeip.log_files import require_logs_in
        from qeip.web import ApiError
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            outside = Path(tmp) / "elsewhere" / "logs"
            plain = Path(tmp) / "elsewhere" / "pics"
            under = Path(tmp) / "logs" / "project"          # a linked folder that only sits under a 'logs' folder
            for d in (root, outside, plain, under):
                d.mkdir(parents=True)
            (outside / "a.txt").write_text("x")
            (plain / "a.png").write_text("x")
            (under / "a.png").write_text("x")
            try:
                for link, dest in (("viewlogs", outside), ("viewpics", plain), ("project", under)):
                    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(root / link), str(dest)], capture_output=True)
                    if r.returncode:
                        self.skipTest("a junction cannot be made here")
            except OSError:
                self.skipTest("a junction cannot be made here")
            with self.assertRaises(ApiError):
                require_logs_in(self.eve_user, root, "viewlogs/a.txt")
            require_logs_in(self.eve_user, root, "viewpics/a.png")
            require_logs_in(self.eve_user, root, "project/a.png")     # the folders above the link's target do not count

    def test_a_project_under_a_log_named_folder_and_trace_like_names_are_not_refused(self):
        """SEC-62: only the parts below the route's root count; traceability.xlsx and debug_page.py are plain files."""
        from qeip.log_files import require_logs_in, is_log_like
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "logs" / "project"
            base.mkdir(parents=True)
            for name in ("shot.png", "traceability.xlsx", "debug_page.py", "tracer.txt"):
                (base / name).write_text("x")
                require_logs_in(self.eve_user, base, name)          # no error
            (base / "logs").mkdir()
            (base / "logs" / "a.txt").write_text("x")
            from qeip.web import ApiError
            with self.assertRaises(ApiError):
                require_logs_in(self.eve_user, base, "logs/a.txt")  # a log folder below the root still counts
        for name in ("traceability.xlsx", "debug_page.py", "trace.zip", "trace-1.zip", "a.trace"):
            self.assertEqual(is_log_like(name), name in ("trace.zip", "trace-1.zip", "a.trace"), name)

    def test_the_open_health_check_reports_the_four_checks_without_detail(self):
        """GAP-21: database, data folder, job runner and schema version; ids and OK/FAIL only, no paths or secrets."""
        from unittest import mock
        from pathlib import Path
        status, body, _ = self.call("/api/health")                       # no cookie
        self.assertEqual((status, body["status"], body["ok"]), (200, "up", True), body)
        self.assertEqual(body["checks"], {"database": "OK", "data": "OK", "runner": "OK", "schema": "OK"})
        from qeip import service_health
        service_health._public.clear()                                   # the open answer is held for a few seconds
        with mock.patch.object(Path, "write_text", side_effect=PermissionError(13, "denied", str(self.paths.data))):
            status, body, _ = self.call("/api/health")
        self.assertEqual((status, body["status"], body["checks"]["data"]), (503, "down", "FAIL"))
        self.assertNotIn(str(self.paths.data), json.dumps(body))
        from qeip.store import SCHEMA_VERSION
        self.p.store._db.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION + 1),))
        self.p.store._db.commit()
        service_health._public.clear()
        status, body, _ = self.call("/api/health")
        self.assertEqual((status, body["checks"]["schema"]), (503, "FAIL"))
        self.assertNotIn("newer", json.dumps(body))

    def test_authoring_and_admin_roles_keep_everything(self):
        for who in (self.tess, self.admin):
            job = self.call(f"/api/jobs/{self.job}", cookie=who)[1]
            self.assertEqual((job["command"], job["exit_code"]), (["runner", "--secret-flag"], 2))
            self.assertEqual(job["summary"]["tests"][0]["failure"]["log_tail"], ["STAGE-RAW-LINE"])
            log = self.call(f"/api/jobs/{self.job}/log", cookie=who)[1]
            self.assertEqual(log["text"], LOG)

    def test_a_custom_role_saved_before_the_permission_keeps_logs_when_it_authors(self):
        self.p.store.doc_put("roles", {
            "author": {"name": "Author", "description": "", "permissions": ["build.view", "build.cases", "exec.view"]},
            "reader": {"name": "Reader", "description": "", "permissions": ["build.view", "exec.view"]}})
        for name, role in (("amy", "author"), ("rex", "reader")):
            self.add_user(name, role)
        amy, rex = self.chosen_password("amy"), self.chosen_password("rex")
        self.assertIn("exec.logs", self.p.roles.permissions("author"))
        self.assertNotIn("exec.logs", self.p.roles.permissions("reader"))
        self.assertIn("--secret-flag", json.dumps(self.call(f"/api/jobs/{self.job}", cookie=amy)[1]))
        self.assertNotIn("--secret-flag", json.dumps(self.call(f"/api/jobs/{self.job}", cookie=rex)[1]))
        # a role saved now holds what it is given: an author without the permission does not see logs
        status, body, _ = self.call("/api/roles", "POST", {"name": "New author", "permissions": ["build.view", "build.cases"]},
                                    cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.assertNotIn("exec.logs", self.p.roles.permissions(body["created"]))


class PlainLinesTests(unittest.TestCase):
    def test_a_chunk_keeps_only_the_lines_written_for_people(self):
        self.assertEqual(plain_log_lines(LOG), [
            "[1/1] checkout", "» Running checkout", "  [run] ... FAILED",
            "!! failed [run] Step 3 could not click Pay."])


if __name__ == "__main__":
    unittest.main()
