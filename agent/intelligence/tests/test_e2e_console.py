"""
The Scenario Builder's runs and first use, in the Scenario Builder edition (VALIQE's run queue, ARC-26):
  - its live console (BUG-43): a run printing many lines is followed to its end - the page asks from the last
    line it has, by the run's own line numbers;
  - its runs on record (BUG-44): a run is a job of VALIQE's run queue, kept in VALIQE's store and in its Results
    folder (job.json, console.txt), followed again after a restart, one run at a time, and a run that ended without
    its results (refused at its start, crashed, interrupted) stays in the runs list and the dashboard with why;
  - a new folder and a new scenario (BUG-46): no frameworks.json yet is a first-run answer (409, project
    "frameworks"), not an error; a scenario without steps says so in words.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_e2e_console -v
"""

import json
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401 - the platform on the path
import e2e.config
from e2e import jobstate, metrics, server


class Folder(unittest.TestCase):
    """A scenario folder of its own (e2e.config.PROJECT switched to it) and its Scenario Builder edition."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-folder-"))
        self.before = e2e.config.PROJECT
        e2e.config.use_project(self.tmp)
        self.addCleanup(lambda: (e2e.config.use_project(self.before), shutil.rmtree(self.tmp, ignore_errors=True)))
        (self.tmp / "Scenarios").mkdir()
        (self.tmp / "Results").mkdir()

    def scenario(self, name, steps):
        helpers.write(self.tmp / "Scenarios" / f"{name}.json", {"name": name, "steps": steps})

    def frameworks(self):
        (self.tmp / "web").mkdir(exist_ok=True)
        helpers.write(self.tmp / "frameworks.json", {"frameworks": {"Web": {"path": "web", "type": "robot"}}})

    def edition(self):
        """The Scenario Builder edition of the folder (stopped at the end of the test, or by stop())."""
        builder = helpers.BuilderEdition(self.tmp)
        self.addCleanup(lambda: builder.close() if not getattr(builder, "closed", False) else None)
        return builder

    @staticmethod
    def stop(builder):
        builder.close()
        builder.closed = True

    def serve(self):
        return self.edition().base

    @staticmethod
    def get(url, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                         headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.loads(error.read())

    def wait(self, base, job_id):
        for _ in range(240):
            status, job = self.get(f"{base}/api/e2e/jobs/{job_id}")
            if status == 200 and job["status"] != "RUNNING":
                # the job's status is set before the platform's finish hook keeps the run's record and console in its
                # folder: wait for that, as the page following the run does (it asks for the console after the end)
                folder = Path(job.get("results") or "")
                for _ in range(40):
                    if not folder.is_dir() or (folder / jobstate.CONSOLE).is_file():
                        break
                    threading.Event().wait(0.25)
                return job
            threading.Event().wait(0.25)
        self.fail("the run did not end")


class ConsoleTests(Folder):
    def test_a_long_run_is_followed_to_its_last_line(self):
        builder = self.edition()
        store = builder.platform.store
        job_id = store.create_job("e2e", title="Run scenario s", params={"e2e_scenario": "s", "mode": "run",
                                                                          "results": str(self.tmp / "Results" / "r")})
        log = builder.platform.paths.logs / f"{job_id}.log"
        log.write_text("".join(f"{n}\n" for n in range(2500)), encoding="utf-8")
        store.update_job(job_id, status="DONE", log_path=str(log), started_at=1.0, ended_at=2.0)
        seen, since = [], 0
        for _ in range(10):                          # the page asking again and again
            part = self.get(f"{builder.base}/api/e2e/jobs/{job_id}?since={since}")[1]
            seen += part["lines"]
            if part["count"] == since:
                break
            since = part["count"]
        self.assertEqual(seen[-1], "2499", "the last line reaches the page")
        self.assertEqual(part["count"], 2500)
        later = self.get(f"{builder.base}/api/e2e/jobs/{job_id}?since=2400")[1]["lines"]
        self.assertEqual(later[0], "2400", "asked from a line: from that line")
        # the console is the run's own file too, at its end: all of it (BUG-44)
        (self.tmp / "Results" / "r").mkdir(parents=True)
        builder.platform.e2e.finish_run(store.get_job(job_id))
        lines = (self.tmp / "Results" / "r" / jobstate.CONSOLE).read_text(encoding="utf-8").split()
        self.assertEqual((len(lines), lines[-1]), (2500, "2499"))


class RunRecordTests(Folder):
    """BUG-44: runs are not lost on a restart of the builder."""

    def setUp(self):
        super().setUp()
        self.scenario("Flow", [{"id": "a", "framework": "Web", "test": "Tests/A.robot"}])

    def test_a_run_is_followed_again_after_a_restart(self):
        # a scenario starts only in frameworks its folder names (no frameworks, no run: 409); this one names a
        # framework whose folder is gone, so the run starts and then ends as failed
        self.frameworks()
        shutil.rmtree(self.tmp / "web")
        first = self.edition()
        status, started = self.get(f"{first.base}/api/e2e/scenarios/Flow/run", {"mode": "dry"})
        self.assertEqual(status, 200, started)
        job = self.wait(first.base, started["job"])
        folder = Path(started["results"])
        # the runner could not plan the run (the framework folder is gone): its run.json and console say so
        self.assertEqual(job["status"], "FAIL")
        self.assertTrue((folder / "run.json").exists())
        self.assertTrue((folder / jobstate.JOB).is_file())
        self.assertIn("ERROR", (folder / jobstate.CONSOLE).read_text(encoding="utf-8"))
        self.stop(first)
        # a restart: the page following the run gets its end and its console, not "no such run" for ever
        restarted = self.edition()
        followed = self.get(f"{restarted.base}/api/e2e/jobs/{started['job']}")[1]
        self.assertEqual(followed["status"], "FAIL")
        self.assertTrue(any("ERROR" in line for line in followed["lines"]), followed["lines"])
        # the run stays in the runs list and the dashboard, with why it ended
        listed = self.get(f"{restarted.base}/api/e2e/runs")[1]["runs"]
        self.assertEqual([(r["scenario"], r["status"]) for r in listed], [("Flow", "FAIL")])
        self.assertIn("frameworks.json", listed[0]["first_failure"]["reason"])
        self.assertTrue(listed[0]["console"].endswith("/console.txt"))
        board = metrics.dashboard(self.tmp / "Results", days=0, mode="all")
        self.assertEqual((board["totals"]["runs"], board["totals"]["failed"]), (1, 1))
        self.assertIn("frameworks.json", board["recent"][0]["failure"]["reason"])

    def test_one_run_at_a_time_and_a_run_cut_off_by_a_restart_is_kept(self):
        self.frameworks()      # a scenario runs only in the frameworks its folder names
        builder = self.edition()
        # a run going on when the platform stopped (its record in its folder, its job in the queue)
        folder = self.tmp / "Results" / "Flow-20260101-000000"
        folder.mkdir()
        store = builder.platform.store
        job_id = store.create_job("e2e", title="Run scenario Flow", params={"e2e_scenario": "Flow", "mode": "run",
                                                                             "results": str(folder)})
        store.update_job(job_id, status="RUNNING", started_at=time.time() - 1)
        jobstate.save({"id": job_id, "scenario": "Flow", "mode": "run", "status": "RUNNING",
                       "started": time.time() - 1, "results": str(folder)})
        self.assertEqual([r["status"] for r in self.get(f"{builder.base}/api/e2e/runs")[1]["runs"]], ["RUNNING"])
        self.stop(builder)
        # after the restart it ended as failed, said so; the dashboard counts it
        builder = self.edition()
        self.assertEqual(self.get(f"{builder.base}/api/e2e/jobs/{job_id}")[1]["status"], "FAIL")
        listed = self.get(f"{builder.base}/api/e2e/runs")[1]["runs"]
        self.assertEqual((listed[0]["status"], listed[0]["first_failure"]["reason"]), ("FAIL", jobstate.INTERRUPTED))
        # the next runs start, one at a time (the queue's scenario lane: the applications and the desktop are shared)
        ids = [self.get(f"{builder.base}/api/e2e/scenarios/Flow/run", {"mode": "dry"})[1]["job"] for _ in range(2)]
        for job in ids:
            self.wait(builder.base, job)
        store = builder.platform.store
        spans = sorted((store.get_job(j)["started_at"], store.get_job(j)["ended_at"]) for j in ids)
        self.assertLessEqual(spans[0][1], spans[1][0], "the second run started after the first ended")
        self.assertEqual(len(self.get(f"{builder.base}/api/e2e/runs")[1]["runs"]), 3)

    def test_a_run_that_ends_with_its_results_is_listed_from_them(self):
        """A run with its run.json is listed from it, as before: job.json adds only its console."""
        folder = self.tmp / "Results" / "Flow-20260102-000000"
        helpers.write(folder / "run.json", {"scenario": "Flow", "started": "2026-01-02T00:00:00",
                                            "finished": "2026-01-02T00:00:05", "failed_steps": 0,
                                            "rows": [{"row": 1, "steps": [{"id": "a", "framework": "Web",
                                                                           "status": "PASS"}]}]})
        jobstate.save({"id": "done1", "scenario": "Flow", "status": "PASS", "started": time.time(),
                       "results": str(folder)})
        (folder / jobstate.CONSOLE).write_text("ok\n", encoding="utf-8")
        listed = server.Studio().runs()["runs"]
        self.assertEqual([(r["status"], r["steps"]) for r in listed], [("PASS", 1)])
        self.assertTrue(listed[0]["console"].endswith("/console.txt"))

    def test_a_run_without_a_job_shows_who_started_it_from_its_run_file(self):
        """A run the portal has no job for (started outside it, or its job record removed) lists its run.json "by"."""
        folder = self.tmp / "Results" / "Flow-20260102-000000"
        helpers.write(folder / "run.json", {"scenario": "Flow", "started": "2026-01-02T00:00:00",
                                            "finished": "2026-01-02T00:00:05", "failed_steps": 0, "by": "Ann Tester",
                                            "rows": [{"row": 1, "steps": [{"id": "a", "framework": "Web",
                                                                           "status": "PASS"}]}]})
        other = self.tmp / "Results" / "Flow-20260101-000000"
        helpers.write(other / "run.json", {"scenario": "Flow", "started": "2026-01-01T00:00:00",
                                           "finished": "2026-01-01T00:00:05", "failed_steps": 0, "rows": []})
        listed = server.Studio().runs()["runs"]
        self.assertEqual([r["by"] for r in listed], ["Ann Tester", None])


class FirstRunTests(Folder):
    """BUG-46: a new folder and a new scenario say what to do, not a raw error."""

    def test_a_folder_without_frameworks_is_a_first_run_answer(self):
        base = self.serve()
        for path in ("/api/e2e/scenarios", "/api/e2e/context", "/api/e2e/library"):
            status, body = self.get(base + path)
            self.assertEqual(status, 409, path)
            self.assertEqual(body["detail"], {"project": "frameworks"})
            self.assertIn("No automation frameworks yet", body["error"])
        helpers.write(self.tmp / "frameworks.json", {"frameworks": {}})     # a file naming none yet: the same
        self.assertEqual(self.get(base + "/api/e2e/scenarios")[1].get("detail"), {"project": "frameworks"})
        # the builder starts in such a folder (the first-run screen is its page's)
        from e2e.__main__ import main
        with mock.patch("e2e.server.serve") as serve:
            self.assertEqual(main(["serve", "--no-browser", "--port", "0"]), 0)
        serve.assert_called_once()

    def test_a_new_scenario_without_steps_says_so(self):
        self.frameworks()
        studio = server.Studio()
        studio.create({"name": "New"})
        data = studio.test_data("New")
        self.assertEqual((data["empty"], data["columns"], data["rows"]), (True, [], [{}]))
        check = studio.check("New")
        self.assertEqual((check["ok"], check["empty"]), (False, True))
        self.assertIn("has no steps yet", check["problems"][0]["message"])
        self.assertNotIn("expected {", check["problems"][0]["message"])
        builder = self.edition()
        for mode in ("run", "dry"):                   # nothing to run: refused in words, no run started
            status, refused = self.get(f"{builder.base}/api/e2e/scenarios/New/run", {"mode": mode})
            self.assertEqual(status, 422)
            self.assertIn("has no steps yet", refused["error"])
        self.assertEqual(builder.platform.store.list_jobs(kind="e2e"), [])
        # a scenario file that is wrong: a 422 with its message, not a crash (500, "ConfigError: ...")
        self.scenario("Bad", [{"id": "a", "framework": "Nowhere", "test": "x.robot"}])
        status, body = self.get(builder.base + "/api/e2e/scenarios/Bad/testdata")
        self.assertEqual(status, 422)
        self.assertIn("framework 'Nowhere' is not in frameworks.json", body["error"])
        self.assertFalse(body["error"].startswith("ConfigError"))


class StandaloneNamesTests(Folder):
    """UX-21: the Scenario Builder edition uses full VALIQE's names, and its first-run screen names more than one kind of
    automation framework."""

    def test_the_standalone_page_uses_the_portal_names(self):
        import re
        nav = (helpers.PLATFORM / "ui" / "js" / "nav.js").read_text(encoding="utf-8")
        section = nav[nav.index('id: "asb"'):]
        section = section[:section.index("] },")]
        portal = {m.group(1): m.group(2) for m in re.finditer(r'id: "(\w+)", name: "([^"]+)"', section)}
        expected = {"Automation Scenario Builder"} | {portal[k] for k in ("scenario", "fields", "runs", "dupscen")}
        # UX-20 on the Frameworks page: plain labels for a framework's data set and extra run options
        admin = (server.PAGE / "js" / "admin.js").read_text(encoding="utf-8")
        for developer_word in ("<label>Identifier", '"Robot options"', "<label>Robot options"):
            self.assertNotIn(developer_word, admin)
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        base = self.serve()                             # sign-in off until a first administrator
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 420, "height": 800})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/#/scenarios")
            page.wait_for_selector("#page .empty", timeout=30000)        # no frameworks yet: the first-run screen
            words = page.locator("#nav").inner_text()
            for name in expected:
                self.assertIn(name, words)
            for old in ("Duplicates", "Scenario editor"):
                self.assertNotIn(old, words + "\n")
            self.assertIn("Automation Scenario Builder", page.title())
            empty = page.locator("#page .empty").inner_text()
            self.assertIn("automation frameworks", empty)               # framework-neutral: names no kind (NEW-207)
            self.assertNotIn("Robot", empty)
            self.assertNotIn("Playwright", empty)
            browser.close()
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
