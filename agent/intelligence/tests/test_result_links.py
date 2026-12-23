"""
A run's result pages open each other (NEW-188), over the real server with sign-in on.

Result pages are served sandboxed without allow-same-origin (SEC-03), so the session cookie (SameSite=Strict) does
not go with a link such a page follows. Opened from the portal, a result page is redirected to a results link of
its run's folder (qeip/result_links.py); the pages of that folder then reach each other by relative path, without
the cookie. The link opens that folder only, only for GET, for a limited time, while its person's session lives and
they keep the right; its token is never written to the audit or the log.

Run (agent/intelligence/tests):
    python -m unittest test_result_links -v
"""

import logging
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, urljoin

import helpers
from qeip.web import Request
from test_identity import Server

SANDBOX = "sandbox allow-scripts allow-popups"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ResultLinkTests(Server):
    def setUp(self):
        super().setUp()
        self.add_user("tess", "test_engineer")          # reads results and logs
        self.tess = self.chosen_password("tess")
        work = self.paths.agent.parent / "scenario-work"
        helpers.write(work / "Web-Framework" / "Tests" / "a.robot", "*** Test Cases ***\nA\n    No Operation\n")
        self.folder = work / "E2E"
        helpers.write(self.folder / "frameworks.json", {"frameworks": {"Web": {"path": "../Web-Framework"}}})
        helpers.write(self.folder / "Scenarios" / "Flow.json", {"name": "Flow", "steps": []})
        run = self.folder / "Results" / "Flow-20261130-101010"
        helpers.write(run / "report" / "index.html", '<a href="t1.html">t1</a>')
        helpers.write(run / "report" / "t1.html", '<img src="../02 ship/evidence/shot 1.png">')
        helpers.write(run / "02 ship" / "evidence" / "shot 1.png", "PNG")
        helpers.write(self.folder / "Results" / "Other-20261130-111111" / "report" / "index.html", "other run")
        helpers.write(self.folder / "Results" / "secret.html", "not a run's")
        self.p.settings.save({"scenario.project": str(self.folder)})
        # a test's Robot results and a Playwright report next to them
        helpers.write(self.paths.tests_dir / "chk" / "test_case.json", {"objective": "o", "steps": []})
        self.robot = self.paths.agent.parent / "robot-results"
        helpers.write(self.p.paths.generated / "chk" / "run_report.json", {"outputs": {"results": str(self.robot)}})
        helpers.write(self.robot / "report.html", '<a href="log.html#s1">log</a>')
        helpers.write(self.robot / "log.html", '<a href="report.html">report</a><img src="shot.png">')
        helpers.write(self.robot / "shot.png", "PNG")
        helpers.write(self.robot / "html" / "index.html", "<script>playwrightReportBase64</script>")
        helpers.write(self.robot / "html" / "data" / "a1.png", "PNG")
        helpers.write(self.robot / "html" / "trace" / "index.html", "trace viewer")
        self.records = []
        handler = logging.Handler()
        handler.emit = lambda record: self.records.append(record.getMessage())
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        level = logging.getLogger().level
        logging.getLogger().setLevel(logging.INFO)
        self.addCleanup(logging.getLogger().setLevel, level)

    def get(self, url, cookie=None, method="GET"):
        """(status, body, headers) of a request that follows no redirect; url: a path or a whole address."""
        headers = {"X-Requested-With": "test", **({"Cookie": cookie} if cookie else {})}
        req = urllib.request.Request(url if url.startswith("http") else self.base + url, method=method, headers=headers)
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(req, timeout=30) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read(), exc.headers

    def link_of(self, path, cookie=None):
        """The results link the portal gives for a result page."""
        status, _, headers = self.get(path, cookie or self.tess)
        self.assertEqual(status, 302, path)
        location = headers["Location"]
        self.assertTrue(location.startswith("/api/results-link/"), location)
        return self.base + location

    def token_of(self, link):
        return link.split("/api/results-link/")[1].split("/")[0]

    def assert_page(self, url):
        """The page opens without the session cookie (as from a sandboxed page), still sandboxed."""
        status, body, headers = self.get(url)
        self.assertEqual(status, 200, (url, body))
        self.assertEqual(headers["Content-Security-Policy"], SANDBOX)
        self.assertNotIn("allow-same-origin", headers["Content-Security-Policy"])
        self.assertEqual(headers["Referrer-Policy"], "no-referrer", "the token does not leave in a Referer")
        return body

    def test_a_test_page_opens_from_a_scenario_runs_execution_report(self):
        report = self.link_of("/api/e2e/results/Flow-20261130-101010/report/index.html")
        self.assertIn(b"t1.html", self.assert_page(report))
        page = urljoin(report, "t1.html")
        self.assertIn(b"shot 1.png", self.assert_page(page))
        status, body, headers = self.get(urljoin(page, "../02%20ship/evidence/shot%201.png"))
        self.assertEqual((status, body), (200, b"PNG"), "a screenshot by relative path")
        self.assertNotIn("Content-Security-Policy", headers)
        # before NEW-188 the same page, without the cookie, was refused
        self.assertEqual(self.get("/api/e2e/results/Flow-20261130-101010/report/t1.html")[0], 401)

    def test_robot_log_and_report_link_each_other(self):
        report = self.link_of("/api/results/chk/files/report.html")
        log = urljoin(report, "log.html#s1")
        self.assertIn(b"report.html", self.assert_page(log))
        self.assertIn(b"log.html", self.assert_page(urljoin(log, "report.html")))
        self.assertEqual(self.get(urljoin(log, "shot.png"))[:2], (200, b"PNG"))

    def test_a_playwright_reports_own_pages_and_pictures_load(self):
        index = self.link_of("/api/results/chk/files/html/index.html")
        self.assertIn(b"localStorage", self.assert_page(index), "the report keeps its storage shim")
        self.assertEqual(self.get(urljoin(index, "data/a1.png"))[:2], (200, b"PNG"))
        self.assertIn(b"trace viewer", self.assert_page(urljoin(index, "trace/index.html")))

    def test_a_framework_runs_pages_open_through_the_same_link(self):
        job = self.p.store.create_job("suite", title="Suite", params={"results": str(self.robot)})
        report = self.link_of(f"/api/suite-runs/{job}/files/report.html")
        self.assert_page(urljoin(report, "log.html"))

    def test_the_link_opens_nothing_outside_its_run_folder(self):
        report = self.link_of("/api/e2e/results/Flow-20261130-101010/report/index.html")
        root = report.split("/report/index.html")[0]
        for path in ("../Other-20261130-111111/report/index.html", "..%2FOther-20261130-111111%2Freport%2Findex.html",
                     "%2e%2e/%2e%2e/secret.html", "%2E%2E%5Csecret.html", "report/..%2F..%2Fsecret.html",
                     "C:%2FWindows%2Fwin.ini", "%2Fetc%2Fpasswd", "/" + str(self.folder / "Results" / "secret.html"),
                     str(self.robot / "log.html").replace("\\", "/")):
            status, body, _ = self.get(f"{root}/{path}")
            self.assertEqual(status, 404, (path, body))
            self.assertNotIn(b"not a run's", body)
            self.assertNotIn(b"other run", body)
        # a link of a test's results does not open the scenario runs, nor the other way round
        robot = self.link_of("/api/results/chk/files/report.html")
        self.assertEqual(self.get(urljoin(robot, "report/index.html"))[0], 404)
        self.assertEqual(self.get(f"{root}/report.html")[0], 404)
        self.assertEqual(self.get(f"{root}/log.html")[0], 404)

    def test_the_link_takes_only_get(self):
        report = self.link_of("/api/results/chk/files/report.html")
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            self.assertIn(self.get(report, method=method)[0], (403, 405), method)
        self.assertEqual(self.get(report)[0], 200, "still open after the refused writes")

    def test_an_ended_tampered_or_guessed_link_is_refused(self):
        report = self.link_of("/api/results/chk/files/report.html")
        token = self.token_of(report)
        tampered = token[:-1] + ("A" if token[-1] != "A" else "B")
        for url in (report.replace(token, tampered), report.replace(token, "x" * len(token)),
                    report.replace(token, "")):
            self.assertEqual(self.get(url)[0], 404, url)
        self.p.result_links.clock = lambda: time.time() + 8 * 3600 + 5     # the default: 8 hours
        self.assertEqual(self.get(report)[0], 404, "an expired link")
        self.p.result_links.clock = time.time

    def test_the_link_ends_with_the_session_and_with_the_right(self):
        report = self.link_of("/api/results/chk/files/report.html")
        self.assertEqual(self.call("/api/logout", "POST", {}, cookie=self.tess)[0], 200)
        self.assertEqual(self.get(report)[0], 404, "signed out")
        tess = self.sign_in("tess", "my own pass 1")
        report = self.link_of("/api/results/chk/files/report.html", tess)
        self.p.projects.set_member("default", "tess", "viewer")              # viewer: no logs
        self.assertEqual(self.get(urljoin(report, "log.html"))[0], 403, "log.html needs the logs right")
        self.p.projects.remove_member("default", "tess")
        self.assertEqual(self.get(report)[0], 404, "no longer in the project")

    def test_a_link_is_bound_to_its_project(self):
        other = self.p.projects.create("Other", workspace=False)["id"]
        self.p.projects.set_member(other, "tess", "test_engineer")
        report = self.link_of("/api/results/chk/files/report.html")
        status, body, _ = self.call("/api/session/project", "POST", {"project": other}, cookie=self.tess)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.get(report)[0], 200, "made in the default project: switching does not move it")
        self.p.projects.remove_member("default", "tess")
        self.assertEqual(self.get(report)[0], 404, "the other project's right does not open it")

    def other_projects_job(self, *folders):
        """A scenario run job of another project for these run folders (a folder shared before SEC-43), with the
        record the portal keeps in each run's folder (job.json: the job's id)."""
        from e2e import jobstate
        from qeip.auth import PROJECT
        found = [x["id"] for x in self.p.projects.list() if x.get("name") == "Elsewhere"]
        other = found[0] if found else self.p.projects.create("Elsewhere", workspace=False)["id"]
        mark = PROJECT.set(other)
        try:
            results = [str(self.folder / "Results" / f) for f in folders]
            params = {"results": results[0], **({"results_all": results} if len(results) > 1 else {})}
            job = self.p.store.create_job("e2e", title="run", params=params)
        finally:
            PROJECT.reset(mark)
        for folder in results:
            if Path(folder).is_dir():
                jobstate.save({"id": job, "status": "PASS", "results": folder})
        return job

    def own_run_without_job(self):
        """The Flow run as a run of the folder no portal job started (its run.json only)."""
        helpers.write(self.folder / "Results" / "Flow-20261130-101010" / "run.json",
                      {"scenario": "Flow", "file": "Flow.json", "rows": [], "failed_steps": 0})
        return "Flow-20261130-101010"

    def make_older_jobs(self, count):
        """count newer scenario jobs of the Default project (the run list read only the newest 500 before NEW-204)."""
        from qeip.store import ALL_PROJECTS
        start = len(self.p.store.list_jobs(kind="e2e", limit=100000, project=ALL_PROJECTS))
        for n in range(count):
            self.p.store.create_job("e2e", title="filler", params={"results": str(self.folder / "Results" / f"x-{n}")})
        self.assertEqual(len(self.p.store.list_jobs(kind="e2e", limit=100000, project=ALL_PROJECTS)), start + count)

    def test_a_run_older_than_the_newest_jobs_stays_its_projects_by_every_way_in(self):
        """NEW-204: a run's job is read by the id its record keeps, whatever its age: a run of another project whose
        job is older than the newest 500 scenario jobs is still refused by every way in, and a run with no job found
        is the folder's owning project's only."""
        other_run = "Other-20261130-111111"
        self.own_run_without_job()
        self.other_projects_job(other_run)
        self.make_older_jobs(501)
        refused = f"/api/e2e/results/{other_run}/report/index.html"
        status, body, _ = self.get(refused, self.tess)
        self.assertEqual(status, 403, body)                                          # results file
        self.assertNotIn(b"other run", body)
        names = [r["folder"] for r in self.call("/api/e2e/runs", cookie=self.tess)[1]["runs"]]
        self.assertIn("Flow-20261130-101010", names, "the project's own run is listed")
        self.assertNotIn(other_run, names)                                             # runs list
        status, _, _ = self.call(f"/api/e2e/runs/{other_run}/rerun", "POST", {}, cookie=self.tess)
        self.assertEqual(status, 404, "run again from its failure")                    # run detail: rerun
        # read link: a link made for the project's own run reaches nothing of the other run
        link = self.link_of("/api/e2e/results/Flow-20261130-101010/report/index.html")
        self.assertEqual(self.get(urljoin(link, f"../../{other_run}/report/index.html"))[0], 404)
        # the other project's own people still open it
        elsewhere = [x["id"] for x in self.p.projects.list() if x.get("name") == "Elsewhere"][0]
        self.p.projects.update(elsewhere, settings={"scenario.project": str(self.folder)})   # named before SEC-43
        self.add_user("olga")
        self.p.projects.set_member(elsewhere, "olga", "test_engineer")
        olga = self.chosen_password("olga")
        status, body, _ = self.call("/api/session/project", "POST", {"project": elsewhere}, cookie=olga)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.get(refused, olga)[0], 302, "its own project's run opens (through its link)")
        self.assertIn(other_run, [r["folder"] for r in self.call("/api/e2e/runs", cookie=olga)[1]["runs"]])

    def test_a_run_whose_job_is_not_found_is_the_folders_owners_only(self):
        """NEW-204: a run with no job found (started outside the portal, or its record gone) opens for the project
        that owns the scenario folder only, never for every project that works in it."""
        team = self.p.projects.create("Team Two", workspace=False)["id"]
        self.p.projects.update(team, settings={"scenario.project": str(self.folder)})   # named it too, before SEC-43
        self.p.projects.set_member(team, "tess", "test_engineer")
        jobless = self.own_run_without_job()                                           # no record, no job
        self.assertIn(jobless, [r["folder"] for r in self.call("/api/e2e/runs", cookie=self.tess)[1]["runs"]])
        self.assertEqual(self.get(f"/api/e2e/results/{jobless}/report/index.html", self.tess)[0], 302,
                         "the folder's owner (Default, whose folder it is) opens it")
        status, body, _ = self.call("/api/session/project", "POST", {"project": team}, cookie=self.tess)
        self.assertEqual(status, 200, body)
        status, body, _ = self.get(f"/api/e2e/results/{jobless}/report/index.html", self.tess)
        self.assertEqual(status, 403, "another project working in the folder does not")
        self.assertNotIn(jobless, [r["folder"] for r in self.call("/api/e2e/runs", cookie=self.tess)[1]["runs"]])

    def test_a_runs_report_is_made_again_only_by_those_who_open_it(self):
        """NEW-269: making a run's execution report again needs what opening the run needs - the right to view runs,
        in the run's own project; another project's run is no run here, and nothing of it is written."""
        from qeip.permissions import rule_for
        self.assertEqual(rule_for("POST", "/api/e2e/runs/{folder}/report"), rule_for("GET", "/api/e2e/results/{rel:path}"))
        own, other_run = self.own_run_without_job(), "Other-20261130-111111"
        helpers.write(self.folder / "Results" / other_run / "run.json", {"scenario": "Other", "rows": []})
        self.other_projects_job(other_run)
        other_page = self.folder / "Results" / other_run / "report" / "index.html"
        status, body, _ = self.call(f"/api/e2e/runs/{other_run}/report", "POST", {}, cookie=self.tess)
        self.assertEqual(status, 404, body)
        self.assertEqual(other_page.read_text(encoding="utf-8"), "other run", "nothing of the other run written")
        status, body, _ = self.call(f"/api/e2e/runs/{quote('../' + own)}/report", "POST", {}, cookie=self.tess)
        self.assertEqual(status, 404, "a run of the project's Results folder only")
        status, body, _ = self.call(f"/api/e2e/runs/{own}/report", "POST", {}, cookie=self.tess)
        self.assertEqual(status, 409, body)                        # its own run: kept no output.xml to make it from
        self.assertIn("output.xml", body.get("error") or str(body))
        self.add_user("vic", "viewer")
        vic = self.chosen_password("vic")
        status, body, _ = self.call(f"/api/e2e/runs/{own}/report", "POST", {}, cookie=vic)
        self.assertEqual(status, 409, "a viewer, who opens the run, may ask for it too (no right refuses: 403)")
        status, body, _ = self.call(f"/api/e2e/runs/{other_run}/report", "POST", {}, cookie=vic)
        self.assertEqual(status, 404, "but not of another project's run")

    def test_with_no_project_chosen_the_folders_runs_all_open(self):
        """NEW-204: with no project chosen (sign-in off: one machine), every run of the folder opens, an old one too."""
        other_run = "Other-20261130-111111"
        self.own_run_without_job()
        self.other_projects_job(other_run)
        self.make_older_jobs(501)
        names = [r["folder"] for r in self.p.e2e.runs()["runs"]]
        self.assertIn(other_run, names)
        self.assertIn("Flow-20261130-101010", names)
        self.assertEqual(self.p.e2e.result_file(f"{other_run}/report/index.html").status, 200)

    def two_projects_runs(self):
        """(own, other): a run of the Flow scenario of the folder's own project (Default: no portal job) and a newer
        one another project's job started (a folder two projects named before SEC-43), each with its run.json."""
        own, other = "Flow-20261130-101010", "Flow-20261130-111111"
        for name, at in ((own, "10:10"), (other, "11:11")):
            helpers.write(self.folder / "Results" / name / "run.json",
                          {"scenario": "Flow", "file": "Flow.json", "started": f"2026-11-30T{at}:00",
                           "finished": f"2026-11-30T{at}:30", "failed_steps": 0,
                           "rows": [{"row": 1, "steps": [{"id": "s1", "framework": "Web", "status": "PASS",
                                                          "seconds": 5 if name == own else 500}]}]})
        self.other_projects_job(other)
        return own, other

    def dashboard_runs(self, cookie):
        status, body, _ = self.call("/api/e2e/dashboard?days=0&mode=all", cookie=cookie)
        self.assertEqual(status, 200, body)
        return body["totals"]["runs"], [r["folder"] for r in body["recent"]]

    def test_another_projects_runs_are_in_no_figure_of_the_folder(self):
        """NEW-215: the dashboard and every figure read from the scenario folder's runs (the runs list with each
        scenario's latest run, a run's usual step times) leave out another project's runs, by the one rule of the
        runs list (_run_jobs); each project still sees its own."""
        own, other = self.two_projects_runs()
        self.assertEqual(self.dashboard_runs(self.tess), (1, [own]), "the dashboard counts the project's own runs only")
        latest = self.call("/api/e2e/runs?latest=1", cookie=self.tess)[1]["runs"]
        self.assertEqual([r["folder"] for r in latest], [own],
                         "each scenario's latest run is the project's own, not none (another's newer run left out first)")
        from unittest import mock
        from qeip.auth import PROJECT
        seen = {}
        mark = PROJECT.set("default")
        try:
            with mock.patch("e2e.runner.run_progress", lambda *a, **kw: seen.update(kw) or {}):
                self.p.e2e._progress({"e2e_scenario": "Flow", "results": str(self.folder / "Results" / "Flow-x")}, 0)
            hidden = seen["hidden"]([self.folder / "Results" / own, self.folder / "Results" / other])
        finally:
            PROJECT.reset(mark)
        self.assertEqual(hidden, {other}, "a run's usual step times leave out another project's runs")
        from e2e.groups import usual_seconds
        self.assertEqual(usual_seconds("Flow", self.folder / "Results", hidden=lambda runs: {other}), {"s1": 5})
        # the other project (by its own person) sees its run and none of the folder owner's
        elsewhere = [x["id"] for x in self.p.projects.list() if x.get("name") == "Elsewhere"][0]
        self.p.projects.update(elsewhere, settings={"scenario.project": str(self.folder)})   # named before SEC-43
        self.add_user("olga")
        self.p.projects.set_member(elsewhere, "olga", "test_engineer")
        olga = self.chosen_password("olga")
        self.assertEqual(self.call("/api/session/project", "POST", {"project": elsewhere}, cookie=olga)[0], 200)
        self.assertEqual(self.dashboard_runs(olga), (1, [other]), "the other project sees none of the owner's runs")
        self.assertEqual([r["folder"] for r in self.call("/api/e2e/runs?latest=1", cookie=olga)[1]["runs"]], [other])

    def test_a_run_reuses_values_from_its_projects_own_runs_only(self):
        """NEW-215: what a step not run gave is reused from the project's own runs only, by the one rule of the runs
        list: the run the portal queues is given the list of them (its file, before any option passed to the steps),
        and the check before a run reads the same; the other project of the folder gets its own run only. With no
        project chosen (sign-in off) the run is given no list: every run, as before."""
        from unittest import mock
        from e2e.config import within_project
        from e2e.groups import last_values, only_runs, read_earlier_runs
        from qeip.auth import PROJECT
        own, other = self.two_projects_runs()
        results = self.folder / "Results"
        new = results / "Flow-20261130-121212"
        new.mkdir()
        argv = ["python", "-m", "e2e", "run", "Flow.json", "--results", str(new), "--", "--loglevel", "DEBUG"]

        def given(project):
            mark = PROJECT.set(project)
            try:
                out = self.p.e2e._with_earlier_runs(argv, [new])
                studio = self.p.e2e.studio()
                with mock.patch("e2e.runner.precheck", lambda *a, **kw: seen.update(kw) or {"ok": True}), \
                        mock.patch("e2e.config.load_scenario", lambda *a: "Flow"), \
                        mock.patch.object(studio, "frameworks", lambda: {}), \
                        mock.patch.object(studio, "validation", lambda name: {}), within_project(self.folder):
                    studio.check("Flow")
                checked = seen["hidden"]([results / own, results / other])
            finally:
                PROJECT.reset(mark)
            at = out.index("--earlier-runs")
            self.assertLess(at, out.index("--"), "a runner option, not one passed through to the steps")
            return read_earlier_runs(out[at + 1]), checked

        seen = {}
        names, checked = given("default")
        self.assertIn(own, names)
        self.assertNotIn(other, names, "another project's run of the folder is not among the owner's runs")
        self.assertEqual(checked, {other}, "the check before a run leaves it out too")
        self.assertEqual(last_values("Flow", results, exclude=new, hidden=only_runs(names))[1]["s1"]["run"], own)
        self.assertEqual(last_values("Flow", results, exclude=new)[1]["s1"]["run"], other,
                         "without the list the newer run of the other project would be reused")
        elsewhere = [x["id"] for x in self.p.projects.list() if x.get("name") == "Elsewhere"][0]
        self.p.projects.update(elsewhere, settings={"scenario.project": str(self.folder)})   # named before SEC-43
        names, checked = given(elsewhere)
        self.assertIn(other, names)
        self.assertNotIn(own, names, "the other project gets none of the owner's runs")
        self.assertEqual(checked, {own})
        self.assertEqual(self.p.e2e._with_earlier_runs(argv, [new]), argv, "sign-in off: no list, every run")

    def test_a_run_another_project_is_queueing_is_not_the_owners_before_its_job_is_written(self):
        """NEW-215: from being queued until its job's id is written a run has no job, which made it the folder
        owner's (a run started outside the portal): its record names the project that queued it (_queued), so the
        owner's earlier runs, runs list and check leave it out; a record of the old shape (no project) is as before."""
        from e2e import jobstate
        from qeip.auth import PROJECT
        own, _ = self.two_projects_runs()
        results = self.folder / "Results"
        elsewhere = [x["id"] for x in self.p.projects.list() if x.get("name") == "Elsewhere"][0]
        self.p.projects.update(elsewhere, settings={"scenario.project": str(self.folder)})   # named before SEC-43
        queued = "Flow-20261130-121212"
        helpers.write(results / queued / "run.json",
                      {"scenario": "Flow", "file": "Flow.json", "started": "2026-11-30T12:12:00", "failed_steps": 0,
                       "rows": [{"row": 1, "steps": [{"id": "s1", "framework": "Web", "status": "PASS"}]}]})

        def hidden_for(project):
            mark = PROJECT.set(project)
            try:
                return self.p.e2e.hidden_runs([results / own, results / queued])
            finally:
                PROJECT.reset(mark)

        mark = PROJECT.set(elsewhere)
        try:
            record = self.p.e2e._queued(scenario="Flow", status="RUNNING", results=str(results / queued))
        finally:
            PROJECT.reset(mark)
        self.assertEqual(record["project"], elsewhere)
        jobstate.save(record)
        self.assertEqual(hidden_for("default"), {queued}, "the owner does not reuse a run another project is queueing")
        self.assertNotIn(queued, [r["folder"] for r in self.call("/api/e2e/runs", cookie=self.tess)[1]["runs"]])
        jobstate.save({k: v for k, v in record.items() if k != "project"})
        self.assertEqual(hidden_for("default"), set(), "no project in the record: the owner's, as before")
        self.assertEqual(hidden_for(elsewhere), {own, queued}, "a run with no job is never a non-owner's")

    def test_with_no_project_chosen_the_dashboard_counts_every_run(self):
        """NEW-215: with no project chosen (sign-in off: one machine) the dashboard counts every run of the folder."""
        from qeip.api import register_routes
        from qeip.web import Router
        own, other = self.two_projects_runs()
        router = Router()
        register_routes(router, self.p)
        handler, params = router.match("GET", "/api/e2e/dashboard")
        out = handler(Request("GET", "/api/e2e/dashboard", {"days": ["0"], "mode": ["all"]}, b""), **params)
        self.assertEqual((out["totals"]["runs"], {r["folder"] for r in out["recent"]}), (2, {own, other}))

    def test_another_projects_scenario_run_is_refused_by_every_way_in(self):
        """NEW-189: the results route checks the run is the request's project's, as the run list does."""
        helpers.write(self.folder / "Results" / "Many-20261130-121212" / "report" / "index.html", "second of a set")
        self.other_projects_job("Other-20261130-111111")
        self.other_projects_job("Flow-20261130-000000", "Many-20261130-121212")     # a job of several scenarios
        own = "/api/e2e/results/Flow-20261130-101010/report/index.html"
        self.assertEqual(self.get(own, self.tess)[0], 302, "the project's own run still opens")
        for path in ("/api/e2e/results/Other-20261130-111111/report/index.html",       # by path
                     "/api/e2e/results/Many-20261130-121212/report/index.html",        # the second run of a set
                     "/api/e2e/results/Flow-20261130-101010%2F..%2FOther-20261130-111111%2Freport%2Findex.html",
                     "/api/e2e/results/Flow-20261130-101010/..%2F..%2FOther-20261130-111111/report/index.html"):
            status, body, _ = self.get(path, self.tess)
            self.assertIn(status, (403, 404), (path, body))
            self.assertNotIn(b"other run", body)
        names = [r["folder"] for r in self.call("/api/e2e/runs", cookie=self.tess)[1]["runs"]]
        self.assertNotIn("Other-20261130-111111", names, "the run list and the route agree")
        # through a link made for the project's own run: no way to the other run's folder
        link = self.link_of(own)
        for rel in ("../../Other-20261130-111111/report/index.html", "..%2F..%2FOther-20261130-111111%2Freport%2Findex.html"):
            status, body, _ = self.get(urljoin(link, rel) if "%" not in rel else link.rsplit("/report/", 1)[0] + "/" + rel)
            self.assertEqual(status, 404, rel)
            self.assertNotIn(b"other run", body)

    def test_a_scenario_runs_log_needs_the_logs_right_directly_and_through_its_link(self):
        """NEW-189: a log-like file of a scenario run is for those who may see job logs (SEC-62), as the build and
        framework results routes: asked for directly, and reached from the run's report through its link."""
        run = self.folder / "Results" / "Flow-20261130-101010"
        helpers.write(run / "log.html", "robot log")
        helpers.write(run / "Logs" / "browser.txt", "console")
        self.add_user("vera", "viewer")                    # reads scenarios and results, not logs
        vera = self.chosen_password("vera")
        for path in ("log.html", "LOG.HTML", "Logs/browser.txt", "report/../log.html", "report/..%2Flog.html"):
            status, body, _ = self.get(f"/api/e2e/results/Flow-20261130-101010/{path}", vera)
            self.assertIn(status, (403, 404), (path, body))
            self.assertNotIn(b"robot log", body)
        link = self.link_of("/api/e2e/results/Flow-20261130-101010/report/index.html", vera)
        self.assertEqual(self.get(urljoin(link, "t1.html"))[0], 200, "the report's own pages open")
        for rel in ("../log.html", "../Logs/browser.txt"):
            self.assertEqual(self.get(urljoin(link, rel))[0], 403, rel)
        # the logs right opens them
        self.assertEqual(self.get("/api/e2e/results/Flow-20261130-101010/log.html", self.tess)[0], 302)
        tess_link = self.link_of("/api/e2e/results/Flow-20261130-101010/report/index.html")
        self.assertEqual(self.get(urljoin(tess_link, "../log.html"))[:2], (200, b"robot log"))

    def test_a_page_opened_by_path_reaches_its_pages_through_a_link_checked_as_the_route(self):
        """NEW-190: /api/raw sends a page through a results link of its folder; each file the page reaches is
        checked as /api/raw checks it (project, logs right, readable folder, no secret file)."""
        out = self.p.paths.generated / "chk" / "results"
        helpers.write(out / "report.html", '<a href="log.html">log</a><img src="shot.png">')
        helpers.write(out / "log.html", "robot log")
        helpers.write(out / "shot.png", "PNG")
        helpers.write(out / "password.txt", "hunter2")
        page = "/api/raw?path=" + quote(str(out / "report.html"))
        link = self.link_of(page)
        self.assert_page(link)
        self.assertIn(b"robot log", self.assert_page(urljoin(link, "log.html")))
        self.assertEqual(self.get(urljoin(link, "shot.png"))[:2], (200, b"PNG"))
        status, body, _ = self.get(urljoin(link, "password.txt"))
        self.assertEqual(status, 403, "a secret file is never served, through a link either")
        self.assertNotIn(b"hunter2", body)
        self.assertEqual(self.get(urljoin(link, "../../other/report.html"))[0], 404, "nothing outside the folder")
        # the logs right, on every use of the link
        self.p.projects.set_member("default", "tess", "viewer")
        self.assertEqual(self.get(urljoin(link, "log.html"))[0], 403)
        self.assertEqual(self.get("/api/raw?path=" + quote(str(out / "log.html")), self.tess)[0], 403)
        # another project's test: neither the page nor, through a link made before, its files
        self.p.projects.set_member("default", "tess", "test_engineer")
        link = self.link_of(page)
        self.p.app_data.project_tests = lambda: set()      # the test is no longer the project's
        self.assertEqual(self.get(urljoin(link, "report.html"))[0], 403)
        self.assertEqual(self.get(page, self.tess)[0], 403)

    def test_a_triage_file_page_opens_through_its_folders_link(self):
        """NEW-190: a page next to a framework result's output.xml (/api/triage/file) redirects to its link."""
        helpers.write(self.robot / "output.xml", "<robot/>")
        self.p.triage_agent.file_source = lambda source: {"path": str(self.robot / "output.xml")}
        link = self.link_of("/api/triage/file?source=file:x&path=report.html")
        self.assertIn(b"log.html", self.assert_page(link))
        self.assertIn(b"report.html", self.assert_page(urljoin(link, "log.html")))

    def test_the_token_is_in_neither_the_audit_nor_the_log(self):
        report = self.link_of("/api/e2e/results/Flow-20261130-101010/report/index.html")
        token = self.token_of(report)
        self.get(report)
        self.get(report.split("/report/")[0] + "/..%2F..%2Fsecret.html")
        self.get(urljoin(report, "nothing.html"))
        self.p.projects.set_member("default", "tess", "viewer")
        self.p.projects.remove_member("default", "tess")
        self.get(report)                                                      # refused: audited by its short id
        rows = self.p.store.rows("audit", {}, limit=500)
        self.assertTrue(any(r["action"] == "results_link_refused" for r in rows), rows[:3])
        self.assertNotIn(token, repr(rows))
        self.assertTrue(self.records, "the request log was read")
        self.assertNotIn(token, "\n".join(self.records))


class SignInOffTests(unittest.TestCase):
    def test_without_a_session_the_page_is_served_as_it_is(self):
        """Sign-in off (or an access token): no link; the page itself, sandboxed."""
        import tempfile
        from pathlib import Path
        from qeip.result_links import ResultLinks
        with tempfile.TemporaryDirectory() as tmp:
            helpers.write(Path(tmp) / "report.html", "<html>r</html>")
            links = ResultLinks(None, {"results.link_hours": 8})
            for user in (None, {"name": "local", "local": True, "project": "default"},
                         {"name": "ci", "project": "default", "token": {"id": "t"}}):
                req = Request("GET", "/x", {}, b"", cookie="qeip_session=abc", user=user)
                page = links.respond(req, tmp, "report.html", "/api/results/{test}/files/{path:path}")
                self.assertEqual((page.status, page.headers["Content-Security-Policy"]), (200, SANDBOX), user)


if __name__ == "__main__":
    unittest.main()
