"""
Access control over the real server (TST-04): nothing of another project is named or read (addresses, queries,
JSON bodies, files and job logs), paths never leave the folders the portal may read, wrong passwords lock a name
for a while, writes from another site are refused, every answer carries the security headers and the page runs
only its own scripts, every route has a rule that refuses whom it should, two writers of one file lose no change,
a job cancelled as it starts ends cancelled, and a restart keeps queued jobs.

Each class starts its own portal on a free port over a throwaway repository (helpers.temp_repo); nothing here
touches the real portal, its data folder or the network.

Run (from agent/intelligence/tests):
    ..\\..\\..\\.venv\\Scripts\\python.exe -m unittest test_access_control -v
"""

import base64
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

import helpers
from qeip import auth as auth_mod, jobs as jobs_mod, readiness as readiness_mod
from qeip.api import Platform, register_routes
from qeip.auth import PROJECT
from qeip.store import ALL_PROJECTS
from qeip.config import read_json, update_json
from qeip.jobs import JobRunner
from qeip.permissions import rule_for
from qeip.store import Store
from qeip.web import MAX_BODY, Router, content_policy, make_server
from test_testcases import with_pipeline_code

MARK = {"X-Requested-With": "test"}
SECURITY = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "SAMEORIGIN", "Referrer-Policy": "same-origin"}
NOT_OPEN = ("open", "signed")
# Routes that drive this machine (SAP sessions, a browser window, a PDF printer): never called with a body or
# query a refusal is expected for, in case the refusal is missing.
MACHINE = ("/api/sap-spy", "/api/scan-browser", "/api/export/pdf", "/api/record")


def wait_for(cond, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


class Clock:
    """auth.py's clock: moved on by hand, no pause after a wrong password; everything else is time's."""

    def __init__(self):
        self.shift = 0.0

    def time(self):
        return time.time() + self.shift

    def sleep(self, seconds):
        pass

    def __getattr__(self, name):
        return getattr(time, name)


def framework(root):
    helpers.write(root / "Resources" / "Common.resource", "*** Keywords ***\nOpen It\n    No Operation\n")
    helpers.write(root / "Tests" / "a.robot", "*** Test Cases ***\nA\n    No Operation\n")
    return root


def sample(pattern, values):
    """A route pattern with its {name} / {name:path} segments filled from values ("x" when not given)."""
    return re.sub(r"\{(\w+)(?::path)?\}",
                  lambda m: urllib.parse.quote(str(values.get(m.group(1), "x")), safe=""), pattern)


class Portal:
    """A Platform and its HTTP server on a free port."""

    def __init__(self, paths):
        self.paths = paths
        self.p = Platform(paths, start_threads=False)
        self.router = Router()
        register_routes(self.router, self.p)
        self.server = make_server(self.router, paths.ui, port=0)
        self.port = self.server.server_address[1]
        self.p.port = self.port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.p.close()

    def routes(self):
        return [(m, pattern) for m, _, _, pattern in self.router.routes]

    def call(self, path, method="GET", body=None, cookie=None, project=None, headers=None, data=None):
        """(status, JSON or text, headers)."""
        if data is None and body is not None:
            data = json.dumps(body).encode()
        sent = dict(MARK)
        if data is not None:
            sent["Content-Type"] = "application/json"
        if cookie:
            sent["Cookie"] = cookie
        if project:
            sent[auth_mod.PROJECT_HEADER] = project
        sent.update(headers or {})
        sent = {k: v for k, v in sent.items() if v is not None}
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=sent)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                status, raw, got = resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            with exc:
                status, raw, got = exc.code, exc.read(), exc.headers
        if "json" in (got.get("Content-Type") or ""):
            try:
                return status, json.loads(raw), got
            except ValueError:
                pass
        return status, raw.decode("utf-8", "replace"), got

    def first_admin(self):
        status, body, got = self.call("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})
        assert status == 200, body
        return got["Set-Cookie"].split(";")[0]

    def sign_in(self, name, password):
        status, body, got = self.call("/api/login", "POST", {"name": name, "password": password})
        assert status == 200, (status, body)
        return got["Set-Cookie"].split(";")[0]

    def user(self, admin, name, project, role="test_engineer"):
        status, body, _ = self.call("/api/users", "POST", {"name": name, "password": "first pass 1", "project": project,
                                                           "role": role}, cookie=admin)
        assert status == 200, body
        cookie = self.sign_in(name, "first pass 1")
        status, body, _ = self.call("/api/account/password", "POST",
                                    {"current": "first pass 1", "password": f"{name} own pass"}, cookie=cookie)
        assert status == 200, body
        return cookie


def no_network():
    """Readiness probes answered here, never by a site."""
    saved = readiness_mod.http_probe, readiness_mod.ollama_status
    readiness_mod.http_probe = lambda url, timeout=0: (200, 0.1, None)
    readiness_mod.ollama_status = lambda url: {"base": "http://localhost:11434", "reachable": False,
                                               "installed": [], "running": [], "error": "offline (test)"}
    return lambda: (setattr(readiness_mod, "http_probe", saved[0]), setattr(readiness_mod, "ollama_status", saved[1]))


# ============================================================
# Projects: addresses, queries, bodies, files
# ============================================================

class ProjectIsolationTests(unittest.TestCase):
    """Default (every application, demo and shop), Team B (shared folders: shop and framework FwB) and Team W (a
    workspace of its own). bob: test engineer in Team B; wendy: in Team W; dan: in Default."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = paths = cls._repo.__enter__()
        cls._tmp = tempfile.TemporaryDirectory()
        with_pipeline_code(paths)
        helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
        helpers.write(paths.crawl_configs / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/"})
        helpers.write(paths.tests_dir / "t2" / "test_case.json", {"objective": "o", "steps": [{"step": 1, "action": "Open"}]})
        cls.fw_a, cls.fw_b = framework(Path(cls._tmp.name) / "FwA"), framework(Path(cls._tmp.name) / "FwB")
        cls._clock, auth_mod.time = auth_mod.time, Clock()
        cls._network = no_network()
        cls.portal = portal = Portal(paths)
        p = cls.p = portal.p
        p.app_data.assign("t1", "demo")
        p.app_data.assign("t2", "shop")
        p.frameworks.add(cls.fw_a, "FwA")
        p.frameworks.add(cls.fw_b, "FwB")
        cls.admin = admin = portal.first_admin()
        assert portal.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=admin)[0] == 200
        assert portal.call("/api/projects/team-b", "PUT", {"apps": ["shop"], "frameworks": ["FwB"]}, cookie=admin)[0] == 200
        assert portal.call("/api/projects", "POST", {"name": "Team W"}, cookie=admin)[0] == 200
        cls.bob = portal.user(admin, "bob", "team-b")
        cls.wendy = portal.user(admin, "wendy", "team-w")
        cls.dan = portal.user(admin, "dan", "default")
        cls.default_job = cls.job(None, "demo", "Default's build of demo")
        cls.team_w_job = cls.job("team-w", None, "Team W's build")
        p.store.event("job_finished", "Default's event about demo", app="demo")
        workspace = p.projects.workspace_root("team-w")
        helpers.write(workspace / "input" / "test_cases" / "w1" / "test_case.json", {"objective": "w", "steps": []})
        cls.w1_file = cls.rel(workspace / "input" / "test_cases" / "w1" / "test_case.json")

    @classmethod
    def job(cls, project, app, title):
        mark = PROJECT.set(project)
        try:
            job_id = cls.p.store.create_job("build", app=app, title=title, params={"tests": ["t1"]})
        finally:
            PROJECT.reset(mark)
        log = cls.paths.logs / f"{job_id}.log"
        log.write_text(f"log of {title}", encoding="utf-8")
        cls.p.store.update_job(job_id, status="DONE", started_at=time.time() - 5, ended_at=time.time(),
                               log_path=str(log))
        return job_id

    @classmethod
    def rel(cls, path):
        return cls.paths.rel(path).replace("\\", "/")

    @classmethod
    def tearDownClass(cls):
        cls.portal.close()
        auth_mod.time = cls._clock
        cls._network()
        cls._tmp.cleanup()
        cls._repo.__exit__(None, None, None)

    def call(self, *args, **kwargs):
        return self.portal.call(*args, **kwargs)

    def jobs_count(self):
        return len(self.p.store.list_jobs(limit=500))

    def test_choosing_an_element_in_a_build_review_needs_the_right_and_the_project(self):
        """ARC-54 (2a): a viewer (no right to fix locators), a person of another project and a build of another
        project are each refused, for the choice and for reading the candidates."""
        viewer = self.portal.user(self.admin, "vera", "default", role="viewer")
        body = {"test": "t1", "step": "1", "selector": "#a"}
        choose = f"/api/build/{self.default_job}/choose-element"
        self.assertEqual(self.call(choose, "POST", body, cookie=viewer)[0], 403, "no right to fix locators")
        self.assertEqual(self.call(choose, "POST", body, cookie=self.bob)[0], 403, "another project's person")
        other = f"/api/build/{self.team_w_job}/choose-element"
        self.assertEqual(self.call(other, "POST", body, cookie=self.dan)[0], 403, "another project's build")
        self.assertEqual(self.call(f"/api/build/{self.default_job}/elements?test=t1", cookie=self.bob)[0], 403)
        self.assertEqual(self.call(f"/api/build/{self.team_w_job}/elements?test=t1", cookie=self.dan)[0], 403)

    def test_renaming_a_handed_on_value_in_a_build_review_needs_the_right_and_the_project(self):
        """NEW-244: the same for a value a test hands on - its rename and the list of values - and nothing is kept."""
        viewer = self.portal.user(self.admin, "viola", "default", role="viewer")
        body = {"test": "t1", "step": "1", "name": "Approval Code"}
        rename = f"/api/build/{self.default_job}/rename-value"
        self.assertEqual(self.call(rename, "POST", body, cookie=viewer)[0], 403, "no right to change a build's names")
        self.assertEqual(self.call(rename, "POST", body, cookie=self.bob)[0], 403, "another project's person")
        other = f"/api/build/{self.team_w_job}/rename-value"
        self.assertEqual(self.call(other, "POST", body, cookie=self.dan)[0], 403, "another project's build")
        self.assertEqual(self.call(f"/api/build/{self.default_job}/values?test=t1", cookie=self.bob)[0], 403)
        self.assertEqual(self.call(f"/api/build/{self.team_w_job}/values?test=t1", cookie=self.dan)[0], 403)
        self.assertFalse(list(self.p.paths.repo.rglob("handed_on.asked.json")), "no name was kept anywhere")

    # ---------------- addresses, queries, bodies ----------------

    def test_an_address_naming_another_projects_application_test_or_job_is_refused(self):
        """Every route with {app}, {test} or {job_id} (read from the router), for people of other projects."""
        cases = [(self.bob, {"app": "demo", "test": "t1", "job_id": self.default_job}),
                 (self.wendy, {"job_id": self.default_job}),
                 (self.dan, {"job_id": self.team_w_job})]
        wrong, tried = [], 0
        for cookie, values in cases:
            for method, pattern in self.portal.routes():
                named = set(re.findall(r"\{(\w+)", pattern)) & set(values)
                if not named:
                    continue
                tried += 1
                status, body, _ = self.call(sample(pattern, values), method, {} if method != "GET" else None,
                                            cookie=cookie)
                if status != 403:
                    wrong.append(f"{method} {sample(pattern, values)}: {status} {str(body)[:80]}")
        self.assertGreater(tried, 60, "the routes were read from the router")
        self.assertEqual(wrong, [])

    def test_a_query_naming_another_projects_application_is_refused(self):
        wrong, tried = [], 0
        for method, pattern in self.portal.routes():
            if "{" in pattern or rule_for(method, pattern) in NOT_OPEN or pattern == "/api/context" \
                    or pattern.startswith(MACHINE):
                continue
            tried += 1
            status, body, _ = self.call(pattern + "?app=demo", method, {} if method != "GET" else None,
                                        cookie=self.bob)
            if status != 403:
                wrong.append(f"{method} {pattern}?app=demo: {status} {str(body)[:80]}")
        self.assertGreater(tried, 80)
        self.assertEqual(wrong, [])

    def test_a_json_body_naming_another_projects_application_or_test_is_refused(self):
        before = self.jobs_count()
        wrong, tried = [], 0
        for method, pattern in self.portal.routes():
            if method == "GET" or "{" in pattern or rule_for(method, pattern) in NOT_OPEN \
                    or pattern.startswith(MACHINE):
                continue
            tried += 1
            status, body, _ = self.call(pattern, method, {"app": "demo"}, cookie=self.bob)
            if status != 403:
                wrong.append(f"{method} {pattern} {{app: demo}}: {status} {str(body)[:80]}")
        for path, body in (("/api/crawl", {"apps": ["shop", "demo"]}),
                           ("/api/run", {"test": "t1"}),
                           ("/api/run", {"app": "shop", "tests": ["t2", "t1"]}),
                           ("/api/build", {"tests": ["t1"]}),
                           ("/api/build", {"tests": ["t1"], "reset_data": True}),     # BUG-104: no build right, no reset
                           ("/api/testdata-common/sync", {"tests": ["t1"]})):
            status, got, _ = self.call(path, "POST", body, cookie=self.bob)
            if status != 403:
                wrong.append(f"POST {path} {body}: {status} {str(got)[:80]}")
        self.assertGreater(tried, 30)
        self.assertEqual(wrong, [])
        self.assertEqual(self.jobs_count(), before, "no job was started")

    def test_another_projects_framework_named_in_a_body_is_not_run(self):
        before = self.jobs_count()
        status, body, _ = self.call("/api/suite-runs", "POST", {"framework": "FwA", "suites": ["Tests/a.robot"]},
                                    cookie=self.bob)
        self.assertIn(status, (400, 403), body)
        self.assertEqual(self.jobs_count(), before)
        self.assertEqual(self.call("/api/frameworks/FwA/suites", cookie=self.bob)[0], 403)

    def test_a_non_administrator_cannot_choose_a_frameworks_setup(self):
        """DEC-41 Q2: the setup of a framework's fresh copy runs commands on the server: platform administrators only."""
        stored = lambda: self.p.frameworks.file.read_bytes() if self.p.frameworks.file.exists() else b""
        before = stored()
        for mode in ("standard", "script", "none"):
            status, body, _ = self.call("/api/frameworks/FwA/setup", "POST", {"mode": mode, "script": "tools/x.py"},
                                        cookie=self.bob)
            self.assertEqual(status, 403, (mode, body))
        self.assertEqual(stored(), before, "nothing was changed")
        self.assertEqual(self.p.frameworks.get("FwA", everything=True)["setup"], None)

    # SEC-31: build history / timeline / activity / feed list the request's project's jobs and events only, and a
    # test named in the query (?test=) is checked like one in the address.
    def test_lists_of_builds_activity_and_events_hold_only_the_projects_own(self):
        # a Default build of every test, Team B's t2 among them: shown on t2's timeline unless lists keep to a project
        mark = PROJECT.set(None)
        try:
            every = self.p.store.create_job("build", app="shop", title="Default's build of every test",
                                            params={"tests": "all"})
        finally:
            PROJECT.reset(mark)
        self.p.store.update_job(every, status="DONE", started_at=time.time() - 5, ended_at=time.time(),
                                summary={"tests": [{"test": "t1"}, {"test": "t2"}]})
        mark = PROJECT.set("team-w")
        try:
            self.p.store.event("job_finished", "Team W's event")
        finally:
            PROJECT.reset(mark)
        leaks = []
        for path in ("/api/build/history", "/api/build/timeline?test=t2", "/api/activity", "/api/feed"):
            status, body, _ = self.call(path, cookie=self.bob)
            self.assertEqual(status, 200, path)
            text = json.dumps(body)
            if self.default_job in text or every in text or "Default's" in text or "Team W's" in text:
                leaks.append(path)
        self.assertEqual(leaks, [], "Team B sees Default's build job / event")
        self.assertEqual(self.call("/api/build/timeline?test=t1", cookie=self.bob)[0], 403,
                         "a test of another project named in the query")
        # Default still sees its own, not Team W's
        history = json.dumps(self.call("/api/build/history", cookie=self.dan)[1])
        self.assertIn(self.default_job, history)
        self.assertNotIn(self.team_w_job, history)
        feed = json.dumps(self.call("/api/feed", cookie=self.dan)[1])
        self.assertIn("Default's event about demo", feed)
        self.assertNotIn("Team W's event", feed)

    # SEC-32: a member of a project with its own workspace may not name another project's application in a query
    # (the applications of every workspace and of the shared folders are known, not only the asker's own).
    def test_a_workspace_project_cannot_name_another_projects_application(self):
        got = {path: self.call(path, cookie=self.wendy)[0]
               for path in ("/api/build/history?app=demo", "/api/activity?app=demo", "/api/alerts?app=demo",
                            "/api/feed?app=demo")}
        self.assertEqual(got, {path: 403 for path in got})

    # ---------------- files ----------------

    def test_file_reads_stay_in_the_projects_own_folders(self):
        log = self.rel(self.paths.logs / f"{self.default_job}.log")
        for route in ("/api/file", "/api/raw"):
            self.assertEqual(self.call(f"{route}?path={log}", cookie=self.bob)[0], 403, f"{route}: Default's job log")
        self.assertEqual(self.call(f"/api/file?path={log}", cookie=self.dan)[0], 200, "Default's own job log")
        self.assertEqual(self.call("/api/file?path=" + urllib.parse.quote(str(self.fw_b / "Tests" / "a.robot")),
                                   cookie=self.bob)[0], 200, "its own framework")
        helpers.write(self.paths.agent / "output" / "crawl" / "demo" / "shot.png", "png")
        self.assertEqual(self.call("/api/image?path=agent/output/crawl/demo/shot.png", cookie=self.bob)[0], 403,
                         "a screenshot of another project's application")
        # workspaces: neither side reads the other's folders, also not by climbing out of its own
        self.assertEqual(self.call(f"/api/file?path={self.w1_file}", cookie=self.wendy)[0], 200)
        self.assertEqual(self.call(f"/api/file?path={self.w1_file}", cookie=self.dan)[0], 403, "Team W's test case")
        self.assertEqual(self.call(f"/api/file?path={self.w1_file}", cookie=self.bob)[0], 403)
        self.assertEqual(self.call("/api/file?path=agent/input/test_cases/t2/test_case.json", cookie=self.wendy)[0],
                         403, "the shared folders' test case")
        climb = self.w1_file.rsplit("/", 2)[0] + "/../../../../../../input/test_cases/t2/test_case.json"
        self.assertTrue((self.paths.repo / climb).resolve().is_file(), climb)
        self.assertEqual(self.call(f"/api/file?path={urllib.parse.quote(climb)}", cookie=self.wendy)[0], 403)

    # SEC-74: a file is shown to a project's member only when its folder states an owner that is the project's
    # (an allow-list): a folder nobody listed, an application, test or job log nobody knows is refused, by every
    # route that reads a named file.
    def test_files_with_no_owner_in_the_project_are_refused_by_every_route(self):
        helpers.write(self.paths.output / "notes_added_later" / "notes.txt", "a folder added later")
        helpers.write(self.paths.crawl_configs / "stray.json", {"app": "stray"})       # no such application
        helpers.write(self.paths.tests_dir / "unlisted" / "test_case.json", {"objective": "nobody's"})
        helpers.write(self.paths.generated / "unlisted" / "build.txt", "nobody's build")
        helpers.write(self.paths.logs / "orphan.log", "a log of no job")
        helpers.write(self.paths.crawl_out / "stray" / "shot.png", "png")
        helpers.write(self.paths.recordings_dir / "elsewhere_20260101-000000.recording.json",
                      {"meta": {"app": "demo"}, "events": []})
        unowned = [self.rel(self.paths.output / "notes_added_later" / "notes.txt"),
                   self.rel(self.paths.tests_dir / "unlisted" / "test_case.json"),
                   self.rel(self.paths.generated / "unlisted" / "build.txt"),
                   self.rel(self.paths.logs / "orphan.log"),
                   self.rel(self.paths.recordings_dir / "elsewhere_20260101-000000.recording.json")]
        # Default's applications are every crawl config of the shared folders: "stray" is one of Default's
        not_bobs = [self.rel(self.paths.crawl_configs / "stray.json")]
        wrong = []
        for cookie, who in ((self.bob, "bob"), (self.dan, "dan")):
            for value in unowned + (not_bobs if who == "bob" else []):
                for route in ("/api/file", "/api/raw"):
                    status = self.call(f"{route}?path={urllib.parse.quote(value)}", cookie=cookie)[0]
                    if status != 403:
                        wrong.append(f"{who} {route} {value}: {status}")
                status = self.call("/api/triage?source=" + urllib.parse.quote(f"file:{value}"), cookie=cookie)[0]
                if status != 403:
                    wrong.append(f"{who} triage {value}: {status}")
        status = self.call("/api/image?path=" + urllib.parse.quote(self.rel(self.paths.crawl_out / "stray" /
                                                                             "shot.png")), cookie=self.bob)[0]
        if status != 403:
            wrong.append(f"bob /api/image stray: {status}")
        self.assertEqual(wrong, [])
        # what the project owns is still shown
        self.assertEqual(self.call("/api/file?path=agent/crawl_configs/shop.json", cookie=self.bob)[0], 200)
        self.assertEqual(self.call("/api/file?path=agent/input/test_cases/t2/test_case.json", cookie=self.bob)[0], 200)

    def test_paths_outside_the_readable_folders_are_refused_to_everyone(self):
        data = self.paths.data
        helpers.write(self.paths.sessions / "demo_user.json", {"cookies": ["SESSION-COOKIE"]})
        secret_paths = [
            "../../x",
            "agent/input/test_cases/../../intelligence/data/users.json",
            "agent\\input\\test_cases\\..\\..\\intelligence\\data\\users.json",
            str(data / "users.json"),
            str(data / "users.json").replace("\\", "/"),
            "agent/intelligence/data/projects.json",
            "agent/intelligence/data/qeip.sqlite",
            "agent/crawl_configs/demo.secrets.json",
            "agent/input/test_cases/t1/../../../crawl_configs/demo.secrets.json",
            "agent/output/sessions/demo_user.json",
            "agent/src/local_Agent.py",
        ]
        wrong = []
        for cookie, who in ((self.admin, "ann"), (self.dan, "dan")):
            for route in ("/api/file", "/api/raw", "/api/image"):
                for value in secret_paths:
                    status, body, _ = self.call(f"{route}?path={urllib.parse.quote(value)}", cookie=cookie)
                    if status != 403 or "a@b.c" in str(body) or "SESSION-COOKIE" in str(body):
                        wrong.append(f"{who} {route} {value}: {status} {str(body)[:60]}")
        self.assertEqual(wrong, [])
        status, body, _ = self.call("/api/results/t1/files/" + urllib.parse.quote("../../../intelligence/data/users.json",
                                                                                  safe=""), cookie=self.admin)
        self.assertNotEqual(status, 200, body)

    def test_evidence_documents_of_a_run_are_listed_and_downloaded_inside_the_project(self):
        """RES-D: Word, PDF and HTML documents in a framework run's results folder, through the safe file route."""
        out = self.paths.repo / "suite_out_docs"
        helpers.write(out / "report.html", "<html>r</html>")
        (out / "evidence").mkdir(parents=True, exist_ok=True)
        (out / "evidence" / "run.docx").write_bytes(b"PK\x03\x04docx")
        (out / "evidence" / "run.pdf").write_bytes(b"%PDF-1.4")
        (out / "evidence" / "secret.pdf").write_bytes(b"%PDF-1.4")
        helpers.write(self.paths.repo / "outside.pdf", "x")
        job_id = self.p.store.create_job("suite", app="demo", title="suite", params={"results": str(out)})
        self.p.store.update_job(job_id, status="DONE", started_at=time.time() - 5, ended_at=time.time())
        status, body, _ = self.call(f"/api/suite-runs/{job_id}/documents", cookie=self.dan)
        self.assertEqual(status, 200, body)
        listed = {d["path"]: d["kind"] for d in body["documents"]}
        self.assertEqual(listed, {"report.html": "HTML", "evidence/run.docx": "Word", "evidence/run.pdf": "PDF"},
                         "secret-looking names are not listed")
        status, data, headers = self.call(f"/api/suite-runs/{job_id}/files/evidence/run.docx", cookie=self.dan)
        self.assertEqual(status, 200)
        self.assertIn("attachment", str(headers.get("Content-Disposition") or headers))
        self.assertEqual(self.call(f"/api/suite-runs/{job_id}/files/..%2Foutside.pdf", cookie=self.dan)[0] in (403, 404), True)
        self.assertEqual(self.call(f"/api/suite-runs/{job_id}/documents", cookie=self.bob)[0], 403,
                         "another project's run: refused")

    def test_a_static_path_never_leaves_the_pages_folder(self):
        index = (self.paths.ui / "index.html").read_text(encoding="utf-8")
        for path in ("/../data/users.json", "/..%2f..%2fdata%2fusers.json", "/%2e%2e/%2e%2e/data/users.json",
                     "/..\\..\\data\\users.json"):
            conn = http.client.HTTPConnection("127.0.0.1", self.portal.port, timeout=30)
            try:
                conn.request("GET", path)
                res = conn.getresponse()
                text = res.read().decode("utf-8", "replace")
            finally:
                conn.close()
            self.assertEqual((res.status, text), (200, index), f"{path}: the page, never the file")

    # SEC-33: a member of a project with its own workspace does not read another project's job log through
    # /api/file and /api/raw (the job-log check runs whether or not the project lists applications).
    def test_a_workspace_projects_member_cannot_read_another_projects_job_log(self):
        log = self.rel(self.paths.logs / f"{self.default_job}.log")
        got = {route: self.call(f"{route}?path={log}", cookie=self.wendy)[0] for route in ("/api/file", "/api/raw")}
        self.assertEqual(got, {"/api/file": 403, "/api/raw": 403})

    # SEC-34: a framework the project does not use is not readable through /api/file (framework rows carry
    # "root").
    def test_a_framework_the_project_does_not_use_is_not_readable(self):
        self.assertEqual(self.call("/api/file?path=" + urllib.parse.quote(str(self.fw_a / "Tests" / "a.robot")),
                                   cookie=self.bob)[0], 403, "FwA is Default's, Team B uses FwB")

    # SEC-33: nor does a Default member read a workspace project's job log.
    def test_a_default_member_cannot_read_a_workspace_projects_job_log(self):
        log = self.rel(self.paths.logs / f"{self.team_w_job}.log")
        self.assertEqual(self.call(f"/api/file?path={log}", cookie=self.dan)[0], 403)


# ============================================================
# Sign-in lockout
# ============================================================

class LockoutTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        self._clock, auth_mod.time = auth_mod.time, Clock()
        self.clock = auth_mod.time
        self.portal = Portal(self.paths)
        self.portal.first_admin()

    def tearDown(self):
        self.portal.close()
        auth_mod.time = self._clock
        self._repo.__exit__(None, None, None)

    def login(self, name, password):
        return self.portal.call("/api/login", "POST", {"name": name, "password": password})[0]

    def test_wrong_passwords_lock_the_name_until_the_lock_ends(self):
        for _ in range(auth_mod.LOCK_AFTER - 1):
            self.assertEqual(self.login("ann", "wrong pass 1"), 401)
        self.assertEqual(self.login("ann", "a long secret 1"), 200, "one short of the limit: not locked")
        for _ in range(auth_mod.LOCK_AFTER - 1):
            self.assertEqual(self.login("ann", "wrong pass 1"), 401, "a sign-in started the count again")
        self.assertEqual(self.login("ann", "wrong pass 1"), 401)
        self.assertEqual(self.login("ann", "a long secret 1"), 429, "locked: the right password waits too")
        self.assertEqual(self.login("ann", "wrong pass 1"), 429, "the same answer: nothing is told")
        self.clock.shift += auth_mod.LOCK_S - 10
        self.assertEqual(self.login("ann", "a long secret 1"), 429, "still locked before the time is up")
        self.clock.shift += 20
        self.assertEqual(self.login("ann", "a long secret 1"), 200, "the lock ends")
        rows = self.portal.p.store.rows("audit", {"action": "sign_in_failed"}, limit=100)
        self.assertGreaterEqual(len(rows), 2 * auth_mod.LOCK_AFTER - 1, "each wrong password is audited")

    def test_a_failed_sign_in_keeps_only_a_known_account_and_no_address(self):
        # misuse (SEC-112): a password typed into the name box, or a new name per attempt, must not be kept
        self.assertEqual(self.portal.call("/api/login", "POST", {"name": "Typed Secret 99", "password": "x"},
                                          headers={"X-Forwarded-For": "198.51.100.7"})[0], 401)
        self.assertEqual(self.login("ann", "wrong pass 1"), 401)
        rows = self.portal.p.store.rows("audit", {"action": "sign_in_failed"}, order="id", limit=100)
        self.assertEqual([(r["target"], r["actor"], r["after"]) for r in rows],
                         [(auth_mod.UNKNOWN_NAME, auth_mod.UNKNOWN_NAME, None), ("ann", "ann", None)])
        kept = json.dumps(self.portal.p.store.rows("audit", limit=1000))
        for typed in ("Typed Secret 99", "198.51.100.7"):
            self.assertNotIn(typed, kept)
        self.assertEqual([r["chain"] for r in rows], [None, None], "outside the audit chain")

    def test_failed_sign_ins_are_removed_after_their_retention_and_the_chain_stays_whole(self):
        self.login("ghost", "wrong pass 1")
        self.login("ann", "wrong pass 1")
        p = self.portal.p
        p.store.audit("something_done", "x")                       # chained, after the failed sign-ins
        self.assertTrue(p.store.verify_audit()["ok"])
        report = p.housekeeping.clean(now=auth_mod.time.time() + 29 * 86400)
        self.assertEqual(report["removed"].get("failed_sign_ins", 0), 0, "kept for 30 days by default")
        report = p.housekeeping.clean(now=auth_mod.time.time() + 31 * 86400)
        self.assertEqual(report["removed"]["failed_sign_ins"], 2)
        self.assertEqual(p.store.rows("audit", {"action": "sign_in_failed"}), [])
        self.assertTrue(p.store.rows("audit", {"action": "user_created"}), "other records are not touched")
        self.assertTrue(p.store.verify_audit()["ok"])
        self.login("ghost", "wrong pass 1")
        p.settings.save({"retention.failed_sign_in_days": 1})
        self.assertEqual(p.housekeeping.clean(now=auth_mod.time.time() + 2 * 86400)["removed"]["failed_sign_ins"], 1)
        with self.assertRaises(ValueError):
            p.settings.save({"retention.failed_sign_in_days": 0})     # never "for ever"

    def test_an_unknown_name_locks_alike_and_an_address_trying_many_names_waits(self):
        answers = [self.login("ghost", "wrong pass 1") for _ in range(auth_mod.LOCK_AFTER + 1)]
        self.assertEqual(answers, [401] * auth_mod.LOCK_AFTER + [429], "an unknown name answers as a known one")
        for i in range(auth_mod.ADDRESS_LOCK_AFTER - auth_mod.LOCK_AFTER):
            self.login(f"guess{i}", "wrong pass 1")
        self.assertEqual(self.login("ann", "a long secret 1"), 429, "this address waits, whatever the name")
        self.clock.shift += auth_mod.LOCK_S + 1
        self.assertEqual(self.login("ann", "a long secret 1"), 200, "and the wait ends")

    # ---- SEC-76: behind a trusted proxy wrong passwords count by the person's address (one test per way in) ----

    def via(self, name, password, forwarded=None):
        headers = {"X-Forwarded-For": forwarded} if forwarded else None
        return self.portal.call("/api/login", "POST", {"name": name, "password": password}, headers=headers)[0]

    def trust_this_machine_as_proxy(self):
        self.portal.p.settings.save({"portal.trusted_proxies": "127.0.0.1"})

    def test_people_behind_a_trusted_proxy_are_not_locked_out_by_one_of_them(self):
        self.trust_this_machine_as_proxy()
        for i in range(auth_mod.ADDRESS_LOCK_AFTER + 2):
            self.via(f"guess{i}", "wrong pass 1", "203.0.113.9")
        self.assertEqual(self.via("ann", "a long secret 1", "203.0.113.9"), 429, "the guessing address waits")
        self.assertEqual(self.via("ann", "a long secret 1", "198.51.100.4"), 200, "everyone else behind it does not")

    def test_a_forwarded_address_nobody_trusts_does_not_escape_the_lock(self):
        # no trusted proxy: forwarding headers say nothing, the connection's own address is counted
        for i in range(auth_mod.ADDRESS_LOCK_AFTER + 2):
            self.via(f"guess{i}", "wrong pass 1", f"198.51.100.{i}")
        self.assertEqual(self.via("ann", "a long secret 1", "192.0.2.77"), 429)

    def test_an_address_written_in_by_the_browser_before_the_proxys_does_not_escape_the_lock(self):
        self.trust_this_machine_as_proxy()
        for i in range(auth_mod.LOCK_AFTER + 1):          # the proxy appends the real address after the made-up one
            self.via("ann", "wrong pass 1", f"192.0.2.{i}, 203.0.113.9")
        self.assertEqual(self.via("ann", "a long secret 1", "192.0.2.200, 203.0.113.9"), 429,
                         "the name is locked for the real address")
        self.assertEqual(self.via("ann", "a long secret 1", "198.51.100.4"), 200, "not for someone else")

    def test_a_reset_link_is_counted_by_the_persons_address(self):
        self.trust_this_machine_as_proxy()
        seen = []
        with mock.patch.object(self.portal.p.auth, "request_reset",
                               side_effect=lambda who, address="": seen.append(address) or "said"):
            self.portal.call("/api/password-reset", "POST", {"who": "ann"},
                             headers={"X-Forwarded-For": "203.0.113.9"})
        self.assertEqual(seen, ["203.0.113.9"])

    def test_a_trusted_proxy_that_names_nobody_is_not_this_machine(self):
        """Round 21: a reverse proxy on the server's machine that sends no forwarding header made every remote
        request look local (sign-in off opens to local requests only; at-server features)."""
        auth = self.portal.p.auth
        self.assertTrue(auth.from_here({"Host": "127.0.0.1"}, "127.0.0.1"), "no proxy trusted: the machine itself")
        self.trust_this_machine_as_proxy()
        self.assertFalse(auth.from_here({"Host": "127.0.0.1"}, "127.0.0.1"), "the proxy, naming nobody")
        self.assertTrue(auth.from_here({"Host": "127.0.0.1", "X-Forwarded-For": "127.0.0.1"}, "127.0.0.1"))
        self.assertFalse(auth.from_here({"Host": "127.0.0.1", "X-Forwarded-For": "203.0.113.9"}, "127.0.0.1"))
        from types import SimpleNamespace
        from qeip import at_server
        self.assertFalse(at_server.at_server(SimpleNamespace(client="127.0.0.1", headers={}), self.portal.p.settings),
                         "the at-server features neither")
        self.assertEqual(auth.address_of("127.0.0.1", {}), "127.0.0.1", "counted by the proxy's own address")


# ============================================================
# Requests another site could send
# ============================================================

class RequestOriginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        helpers.write(cls.paths.ui / "index.html", "<!doctype html><title>t</title>")
        cls._clock, auth_mod.time = auth_mod.time, Clock()
        cls.portal = Portal(cls.paths)
        cls.admin = cls.portal.first_admin()

    @classmethod
    def tearDownClass(cls):
        cls.portal.close()
        auth_mod.time = cls._clock
        cls._repo.__exit__(None, None, None)

    def days(self):
        return self.portal.p.settings.get("alerts.days")

    def test_a_signed_in_write_from_another_site_is_refused_and_changes_nothing(self):
        before = self.days()
        body = json.dumps({"changes": {"alerts.days": before + 2}}).encode()
        port = self.portal.port
        cases = {
            "another site": ({"Origin": "https://evil.example"}, 403),
            "another port": ({"Origin": f"http://127.0.0.1:{port + 1}"}, 403),
            "another name": ({"Origin": f"http://localhost:{port}"}, 403),
            "a sandboxed page": ({"Origin": "null"}, 403),
            "a plain form": ({"Content-Type": "text/plain", "X-Requested-With": None}, 403),
            "a form post": ({"Content-Type": "application/x-www-form-urlencoded", "X-Requested-With": None}, 403),
            "a form with the marker": ({"Content-Type": "application/x-www-form-urlencoded"}, 415),
        }
        for name, (headers, expected) in cases.items():
            try:
                status, got, _ = self.portal.call("/api/settings", "PUT", data=body, cookie=self.admin,
                                                  headers={"Content-Type": "application/json", **headers})
            except (ConnectionAbortedError, ConnectionResetError):
                # The server refuses before it reads the body and closes; on Windows the unread body turns the
                # close into a reset, which the client may see before the refusal. Still refused.
                status, got = "reset", None
            self.assertIn(status, (expected, "reset"), f"{name}: {got}")
        self.assertEqual(self.days(), before, "nothing was changed")
        status, got, _ = self.portal.call("/api/settings", "PUT", data=body, cookie=self.admin,
                                          headers={"Origin": self.portal.base})
        self.assertEqual(status, 200, got)
        self.assertEqual(self.days(), before + 2, "the portal's own page writes")
        self.portal.call("/api/settings", "PUT", {"changes": {"alerts.days": None}}, cookie=self.admin)

    def test_signing_in_from_another_site_is_refused_and_the_cookie_is_strict(self):
        status, _, got = self.portal.call("/api/login", "POST", {"name": "ann", "password": "a long secret 1"},
                                          headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        self.assertIsNone(got.get("Set-Cookie"))
        status, _, got = self.portal.call("/api/login", "POST", {"name": "ann", "password": "a long secret 1"})
        cookie = [part.strip() for part in got["Set-Cookie"].split(";")]
        self.assertEqual(status, 200)
        for flag in ("HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(flag, cookie)

    def test_a_body_over_the_limit_is_refused_unread(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.portal.port, timeout=30)
        try:
            conn.putrequest("POST", "/api/alerts/ack")
            for k, v in {"Content-Type": "application/json", "Content-Length": str(MAX_BODY + 1),
                         "Cookie": self.admin, **MARK}.items():
                conn.putheader(k, v)
            conn.endheaders()
            res = conn.getresponse()
            body = json.loads(res.read())
        finally:
            conn.close()
        self.assertEqual(res.status, 413, body)
        self.assertEqual(res.getheader("X-Content-Type-Options"), "nosniff")

    def test_the_server_answers_only_to_its_own_names(self):
        port = self.portal.port
        self.assertEqual(self.portal.call("/api/health", headers={"Host": f"qe.example.test:{port}"})[0], 403)
        with mock.patch.dict(os.environ, {"QEIP_ALLOWED_HOSTS": "qe.example.test"}):
            self.assertEqual(self.portal.call("/api/health", headers={"Host": f"qe.example.test:{port}"})[0], 200,
                             "a name added for a gateway")
            self.assertEqual(self.portal.call("/api/health", headers={"Host": f"other.example.test:{port}"})[0], 403)
            status, body, _ = self.portal.call("/api/alerts/ack", "POST", {"ids": []}, cookie=self.admin,
                                               headers={"Host": f"qe.example.test:{port}",
                                                        "Origin": f"http://qe.example.test:{port}"})
            self.assertNotIn(status, (401, 403), body)


# ============================================================
# Security headers and the page's script policy
# ============================================================

INLINE_A = "window.qeA = 1;"
INLINE_B = "\r\nwindow.qeB = 2;\r\n"
PAGE = (f"<!doctype html><html><head><title>t</title><script>{INLINE_A}</script>\r\n"
        f"<script src=\"app.js\"></script><script type=\"module\">{INLINE_B}</script></head><body></body></html>")


def sha256_source(text):
    text = text.replace("\r\n", "\n")
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode() + "'"


def directives(policy):
    out = {}
    for part in policy.split(";"):
        words = part.split()
        if words:
            out[words[0]] = words[1:]
    return out


class InlineScripts(HTMLParser):
    """The text of each <script> without a src, as the browser hashes it."""

    def __init__(self):
        super().__init__()
        self.scripts, self._in = [], None

    def handle_starttag(self, tag, attrs):
        if tag == "script" and not dict(attrs).get("src"):
            self._in = []

    def handle_data(self, data):
        if self._in is not None:
            self._in.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._in is not None:
            self.scripts.append("".join(self._in))
            self._in = None


class SecurityHeaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        cls.paths.ui.mkdir(parents=True, exist_ok=True)
        (cls.paths.ui / "index.html").write_bytes(PAGE.encode("utf-8"))
        helpers.write(cls.paths.ui / "app.js", "window.qeC = 3;\n")
        helpers.write(cls.paths.agent / "output" / "report.html", "<html><script>alert(1)</script></html>")
        cls.portal = Portal(cls.paths)

    @classmethod
    def tearDownClass(cls):
        cls.portal.close()
        cls._repo.__exit__(None, None, None)

    def assert_secure(self, got, what):
        for k, v in SECURITY.items():
            self.assertEqual(got.get(k), v, f"{what}: {k}")

    def test_every_api_answer_carries_the_security_headers(self):
        cases = [("/api/health", "GET", None, {}, 200), ("/api/nope", "GET", None, {}, 404),
                 ("/api/crawl", "GET", None, {}, 405),
                 ("/api/jobs/x/cancel", "POST", None, {"X-Requested-With": None}, 403),
                 ("/api/agents/runner", "PUT", b"{}", {"Content-Type": "text/plain"}, 415),
                 ("/api/build", "POST", b"{not json", {}, 400),
                 ("/api/health", "HEAD", None, {}, 200)]
        for path, method, data, headers, expected in cases:
            status, _, got = self.portal.call(path, method, data=data, headers=headers)
            what = f"{method} {path}"
            self.assertEqual(status, expected, what)
            self.assert_secure(got, what)
            self.assertEqual(got.get("Cache-Control"), "no-store", what)
            self.assertTrue(got.get("Content-Type", "").startswith("application/json"), what)

    def test_a_refused_request_body_is_read_first_so_its_answer_and_headers_arrive(self):
        """NEW-168: a request refused before its body is read (415 here; a refused origin is the same) has its body
        read and dropped before the answer. The caller (urllib too) sends the headers and then the body: a server
        that answered on the headers and closed reset the connection, and the body's send was aborted
        (ConnectionAbortedError in the header sweep, whenever the answer came before the body). Here the body goes
        only after the server has answered and finished with the connection, when it does so without the body."""
        import select
        import socket
        server = self.portal.server
        body = b'{"keep": "the body"}'
        head = "".join(f"{k}: {v}\r\n" for k, v in {**MARK, "Host": f"127.0.0.1:{self.portal.port}",
                                                   "Content-Type": "text/plain",
                                                   "Content-Length": str(len(body))}.items())
        with socket.create_connection(("127.0.0.1", self.portal.port), timeout=30) as sock:
            sock.sendall(f"PUT /api/agents/runner HTTP/1.1\r\n{head}\r\n".encode())
            answered_early, _, _ = select.select([sock], [], [], 1.0)      # fixed: it waits for the body instead
            deadline = time.monotonic() + 30
            while answered_early and time.monotonic() < deadline and \
                    server._slots._value < server.max_connections:            # its thread done, the socket closed
                time.sleep(0.01)
            sock.sendall(body)
            answer = b""
            while True:
                part = sock.recv(65536)           # with the reset: ConnectionResetError / ConnectionAbortedError
                if not part:
                    break
                answer += part
        status, _, rest = answer.partition(b"\r\n")
        self.assertIn(b" 415 ", status + b" ", answer)
        got = {k.strip().decode(): v.strip().decode() for k, _, v in
               (line.partition(b":") for line in rest.split(b"\r\n\r\n")[0].split(b"\r\n"))}
        self.assert_secure(got, "a refused PUT read over a socket")

    def test_the_page_runs_only_its_own_scripts(self):
        for path in ("/", "/index.html", "/some/screen"):
            status, text, got = self.portal.call(path)
            self.assertEqual(status, 200, path)
            self.assertIn("window.qeA", text)
            self.assert_secure(got, path)
            policy = directives(got.get("Content-Security-Policy") or "")
            scripts = policy.get("script-src") or []
            self.assertEqual(sorted(scripts), sorted(["'self'", sha256_source(INLINE_A), sha256_source(INLINE_B)]),
                             f"{path}: the portal's files and the page's two inline scripts, by hash")
            for word in ("'unsafe-inline'", "'unsafe-eval'", "*", "data:", "http:", "https:", "blob:"):
                self.assertNotIn(word, scripts, path)
            self.assertEqual(policy.get("object-src"), ["'none'"])
            self.assertEqual(policy.get("frame-ancestors"), ["'self'"])
            self.assertEqual(policy.get("base-uri"), ["'self'"])
            self.assertEqual(policy.get("default-src"), ["'self'"])
        status, _, got = self.portal.call("/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", got.get("Content-Type"))
        self.assertEqual(got.get("X-Content-Type-Options"), "nosniff")

    def test_a_report_shown_from_the_api_runs_sandboxed(self):
        status, text, got = self.portal.call("/api/raw?path=agent/output/report.html")
        self.assertEqual(status, 200, text)
        policy = got.get("Content-Security-Policy") or ""
        self.assertIn("sandbox", policy)
        self.assertNotIn("allow-same-origin", policy, "a report cannot reach the portal's API as the person")
        self.assert_secure(got, "/api/raw")

    def test_the_portals_own_page_allows_each_of_its_inline_scripts_and_no_other(self):
        page = (helpers.PLATFORM / "ui" / "index.html").read_bytes()
        found = InlineScripts()
        found.feed(page.decode("utf-8").replace("\r\n", "\n"))
        scripts = directives(content_policy(page))["script-src"]
        self.assertNotIn("'unsafe-inline'", scripts)
        self.assertEqual(sorted(s for s in scripts if s.startswith("'sha256-")),
                         sorted({sha256_source(s) for s in found.scripts}))

    def test_no_page_reaches_an_outside_host_for_fonts_or_styles(self):
        """DEP-07: the portal's and the builder's pages, and the styles they load, name no outside host, and the
        page's policy allows fonts and styles only from the portal itself (closed networks; no address sent out)."""
        outside = re.compile(r"""(?:href|src)\s*=\s*["']?(?:https?:)?//|@import\s+(?:url\()?["']?(?:https?:)?//|"""
                             r"""url\(\s*["']?(?:https?:)?//""", re.I)
        files = [helpers.PLATFORM / "ui" / "index.html", helpers.PLATFORM / "e2e" / "page" / "index.html"]
        files += sorted((helpers.PLATFORM / "ui" / "css").glob("*.css"))
        for f in files:
            text = f.read_text(encoding="utf-8")
            self.assertIsNone(outside.search(text), f"{f.name} loads something from another host")
            self.assertNotIn("fonts.g", text, f.name)
        policy = directives(content_policy(b"<html></html>"))
        self.assertEqual(policy.get("font-src"), ["'self'", "data:"])
        self.assertEqual(policy.get("style-src"), ["'self'", "'unsafe-inline'"])
        status, text, _ = self.portal.call("/")
        self.assertEqual(status, 200)
        self.assertIsNone(outside.search(text), "the served page links no outside host")


# ============================================================
# The HTTP layer (SEC-75): lengths, slow clients, the connection cap, what a 500 says
# ============================================================

class ConnectionBacklogTests(unittest.TestCase):
    def test_new238_a_burst_of_connections_waiting_to_be_accepted_is_not_refused(self):
        """A screen asks for dozens of files at once; while the server is busy they wait in the system's line,
        which must hold more than the default 5 (the rest were refused and the screen never finished loading)."""
        import socket
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        server = make_server(Router(), tmp.name, port=0)         # listening, nothing accepted yet: a busy server
        self.addCleanup(server.server_close)
        socks = []
        self.addCleanup(lambda: [s.close() for s in socks])
        for _ in range(40):
            s = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=2)
            socks.append(s)
        self.assertEqual(len(socks), 40, "all waiting, none refused")


class HttpHardeningTests(unittest.TestCase):
    def setUp(self):
        import qeip.web as web
        self._tmp = tempfile.TemporaryDirectory()
        helpers.write(Path(self._tmp.name) / "index.html", "<!doctype html><title>t</title>")
        router = self.router = Router()
        router.add("GET", "/api/ok", lambda req: {"ok": True})
        router.add("POST", "/api/echo", lambda req: {"got": req.json()})

        def broken(req):
            raise RuntimeError("could not open C:\\Users\\someone\\private\\file.json")
        router.add("GET", "/api/broken", broken)
        with mock.patch.object(web, "REQUEST_TIMEOUT_S", 1):
            self.server = make_server(router, self._tmp.name, port=0, max_connections=3)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def raw(self, data, wait=5):
        """Sends bytes as they are; the status line answered, or "" when the server closed without one."""
        import socket
        with socket.create_connection(("127.0.0.1", self.port), timeout=wait) as s:
            s.sendall(data)
            try:
                got = s.recv(4096)
            except TimeoutError:
                return "still open"
        return got.decode("latin-1").split("\r\n", 1)[0]

    def post(self, length_headers, body=b""):
        head = "".join(f"{k}: {v}\r\n" for k, v in {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json",
                                                    **MARK}.items())
        return self.raw(f"POST /api/echo HTTP/1.1\r\n{head}{length_headers}\r\n".encode() + body)

    def test_a_caller_that_is_gone_before_the_answer_is_no_server_fault(self):
        """NEW-185 (the ConnectionAbortedError noise of test_ui_flows): a caller that closes its connection before
        the answer is written - a page that moved on, a browser shut down - gets nothing and costs the server no
        error trace and no second answer tried on the dead socket; the server answers the next caller."""
        import socket
        import struct
        gone, ready = threading.Event(), threading.Event()

        def slow(req):
            ready.set()
            gone.wait(10)
            time.sleep(0.2)
            return {"big": "x" * 3_000_000}
        self.router.add("GET", "/api/slow", slow)
        errors = []
        with mock.patch.object(self.server, "handle_error", lambda *a: errors.append(a)), \
                self.assertNoLogs("valiqe.request", level="ERROR"):
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
            sock.sendall(f"GET /api/slow HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n\r\n".encode())
            self.assertTrue(ready.wait(10))
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))     # closed with a reset
            sock.close()
            gone.set()
            deadline = time.monotonic() + 10
            while self.server._slots._value < self.server.max_connections and time.monotonic() < deadline:
                time.sleep(0.05)
        self.assertEqual(errors, [], "no unhandled error from the dead socket")
        self.assertEqual(self.server._slots._value, self.server.max_connections, "its thread ended")
        self.assertIn(" 200 ", self.raw(f"GET /api/ok HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n\r\n".encode()))

    def test_a_content_length_that_is_not_one_whole_number_is_refused(self):
        started = time.time()
        for headers in ("Content-Length: -1\r\n", "Content-Length: 12abc\r\n", "Content-Length: 1e3\r\n",
                        "Content-Length: 2\r\nContent-Length: 2\r\n"):
            self.assertIn(" 400 ", self.post(headers, b"{}"), headers)
        self.assertIn(" 411 ", self.post("Transfer-Encoding: chunked\r\n", b"2\r\n{}\r\n0\r\n\r\n"))
        self.assertLess(time.time() - started, 4, "answered at once: no thread waits on the body")
        self.assertIn(" 200 ", self.post("Content-Length: 2\r\n", b"{}"))

    def test_a_slow_client_is_cut_off(self):
        started = time.time()
        self.assertEqual(self.raw(b"GET /api/ok HTTP/1.1\r\nHost: 127.0.0.1\r\n"), "", "headers never ended: closed")
        self.assertIn(self.post("Content-Length: 50\r\n", b"{"), ("", ),
                      "a body never sent in full: closed, not handled")
        self.assertLess(time.time() - started, 4.5)

    def test_connections_over_the_cap_are_refused_at_once_and_served_again_after(self):
        import socket
        idle = [socket.create_connection(("127.0.0.1", self.port), timeout=5) for _ in range(3)]
        try:
            time.sleep(0.2)
            with socket.create_connection(("127.0.0.1", self.port), timeout=0.9) as extra:    # answered on accept
                self.assertIn(" 503 ", extra.recv(4096).decode("latin-1"))
        finally:
            for s in idle:
                s.close()
        time.sleep(0.3)
        self.assertIn(" 200 ", self.raw(f"GET /api/ok HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n\r\n".encode()))

    def test_a_server_error_says_nothing_of_what_went_wrong_and_logs_it(self):
        import contextlib
        import io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/broken", timeout=10)
                self.fail("a 500 was expected")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 500)
                body = json.loads(exc.read())
                exc.close()
        self.assertNotIn("private", json.dumps(body))
        self.assertNotIn("RuntimeError", json.dumps(body))
        self.assertIn(body["reference"], body["error"])
        self.assertIn(f"[{body['reference']}]", err.getvalue())
        self.assertIn("private", err.getvalue(), "the details are in the server's log")


# ============================================================
# Every route has a rule, and the rule refuses
# ============================================================

class RouteRuleTests(unittest.TestCase):
    """Signed-in portal: ann (platform administrator) and cal, whose role in Default may only view the Command
    Center."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        helpers.write(cls.paths.ui / "index.html", "<!doctype html><title>t</title>")
        cls._clock, auth_mod.time = auth_mod.time, Clock()
        cls.portal = Portal(cls.paths)
        admin = cls.portal.first_admin()
        status, body, _ = cls.portal.call("/api/roles", "POST", {"name": "Watcher", "permissions": ["cc.view"]},
                                          cookie=admin)
        assert status == 200, body
        cls.watcher = body["created"]
        cls.cal = cls.portal.user(admin, "cal", "default", role=cls.watcher)
        cls.build_job = cls.portal.p.store.create_job("build", app="demo")
        cls.portal.p.store.update_job(cls.build_job, status="DONE")

    @classmethod
    def tearDownClass(cls):
        cls.portal.close()
        auth_mod.time = cls._clock
        cls._repo.__exit__(None, None, None)

    def test_every_route_has_a_rule_and_a_stranger_is_asked_to_sign_in(self):
        routes = self.portal.routes()
        self.assertGreater(len(routes), 200, "read from the router")
        missing = [f"{m} {pattern}" for m, pattern in routes if rule_for(m, pattern) is None]
        self.assertEqual(missing, [], "a route without a rule")
        wrong = []
        for method, pattern in routes:
            if rule_for(method, pattern) == "open":
                continue
            status, body, _ = self.portal.call(sample(pattern, {}), method, {} if method != "GET" else None)
            if status != 401:
                wrong.append(f"{method} {pattern}: {status} {str(body)[:60]}")
        self.assertEqual(wrong, [], "every route but the open ones needs a session")

    def test_every_route_refuses_whom_its_rule_refuses(self):
        values = {"pid": "default", "job_id": self.build_job, "app": "demo", "test": "t1"}
        wrong, tried = [], 0
        for method, pattern in self.portal.routes():
            need = rule_for(method, pattern)
            if need in ("open", "signed", "member", "cc.view"):
                continue
            tried += 1
            status, body, _ = self.portal.call(sample(pattern, values), method, {} if method != "GET" else None,
                                               cookie=self.cal)
            if status != 403:
                wrong.append(f"{method} {pattern} ({need}): {status} {str(body)[:60]}")
        self.assertGreater(tried, 150)
        self.assertEqual(wrong, [])
        self.assertEqual(self.portal.call("/api/alerts", cookie=self.cal)[0], 200, "what the role holds")


# ============================================================
# Two writers of one file
# ============================================================

WRITER = '''
import sys
sys.path.insert(0, sys.argv[1])
from qeip.config import update_json


def change(data):
    data["total"] = data.get("total", 0) + 1
    data[sys.argv[3]] = data.get(sys.argv[3], 0) + 1


for _ in range(int(sys.argv[4])):
    update_json(sys.argv[2], change)
'''


class ConcurrentWriterTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()

    def tearDown(self):
        self._repo.__exit__(None, None, None)

    def test_processes_and_threads_updating_one_file_lose_no_change(self):
        script = self.paths.repo / "writer.py"
        script.write_text(WRITER, encoding="utf-8")
        target = self.paths.data / "shared.json"
        rounds = 30
        procs = [subprocess.Popen([sys.executable, str(script), str(helpers.PLATFORM), str(target), f"p{n}", str(rounds)])
                 for n in range(3)]

        def change(data):
            data["total"] = data.get("total", 0) + 1
            data["thread"] = data.get("thread", 0) + 1

        thread = threading.Thread(target=lambda: [update_json(target, change) for _ in range(rounds)])
        thread.start()
        codes = [p.wait(timeout=120) for p in procs]
        thread.join(120)
        self.assertEqual(codes, [0, 0, 0])
        self.assertEqual(read_json(target), {"total": 4 * rounds, "p0": rounds, "p1": rounds, "p2": rounds,
                                             "thread": rounds})

    def test_concurrent_requests_writing_one_file_lose_no_change(self):
        names = [f"c{n}" for n in range(8)]
        for name in names:
            helpers.write(self.paths.tests_dir / name / "test_case.json", {"objective": name, "steps": []})
        portal = Portal(self.paths)
        try:
            results = {}

            def assign(name):
                results[name] = portal.call(f"/api/testcases/{name}/app", "POST", {"app": "demo"})[0]

            def create(n):
                results[f"Team {n}"] = portal.call("/api/projects", "POST", {"name": f"Team {n}", "workspace": False})[0]

            threads = [threading.Thread(target=assign, args=(name,)) for name in names]
            threads += [threading.Thread(target=create, args=(n,)) for n in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(120)
            # Every request answers 200, also while another one replaces the projects document (BUG-51), and what each
            # wrote is kept.
            done = {k for k, v in results.items() if v == 200}
            self.assertEqual(set(results), set(names) | {f"Team {n}" for n in range(6)}, "every request answered")
            self.assertEqual(done, set(results), results)
            self.assertEqual({k: v for k, v in read_json(self.paths.data / "test_apps.json").items() if k in names},
                             {name: "demo" for name in names}, "every test's application was kept")
            projects = {p["name"] for p in portal.call("/api/projects")[1]["projects"]}
            self.assertTrue({k for k in done if k.startswith("Team ")} <= projects, projects)
        finally:
            portal.close()

    # BUG-51: on Windows a shared JSON file is read while another thread replaces it, and replaced while it is
    # read: both wait the moment out (config.py read_json / write_json) instead of failing.
    @unittest.skipUnless(os.name == "nt", "the replace-while-open failure is Windows'")
    def test_a_shared_file_is_read_while_another_writer_replaces_it(self):
        from qeip.config import write_json
        target = self.paths.data / "projects_like.json"
        write_json(target, {"n": 0})
        errors, finished = [], threading.Event()

        def writer():
            try:
                for n in range(60):
                    try:
                        write_json(target, {"n": n})
                    except OSError as exc:
                        errors.append(f"write: {exc.__class__.__name__}")
            finally:
                finished.set()

        def reader():
            end = time.time() + 60
            while not finished.is_set() and time.time() < end:
                try:
                    read_json(target)
                except (OSError, ValueError) as exc:
                    errors.append(f"read: {exc.__class__.__name__}")

        threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(90)
        self.assertEqual(sorted(set(errors)), [], f"{len(errors)} failed reads or writes")


# ============================================================
# Cancelling a job as it starts
# ============================================================

class JobCancelRaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "db.sqlite")
        self.runner = JobRunner(self.store, Path(self.tmp.name) / "logs")
        self.marker = Path(self.tmp.name) / "ran"

    def tearDown(self):
        self.runner.stop()
        self.store.close()
        self.tmp.cleanup()

    def status(self, job_id):
        return self.store.get_job(job_id)["status"]

    def test_a_job_cancelled_while_its_process_starts_ends_cancelled(self):
        real = subprocess.Popen
        seen = {}
        marker = str(self.marker)

        def popen(argv, *args, **kwargs):
            proc = real(argv, *args, **kwargs)
            if isinstance(argv, list) and marker in argv and "proc" not in seen:
                job = next(j for j in self.store.active_jobs() if marker in (j.get("command") or []))
                seen.update(proc=proc, job=job["id"], cancelled=self.runner.cancel(job["id"]))
            return proc

        code = "import sys, time; time.sleep(30); open(sys.argv[1], 'w').close()"
        with mock.patch.object(jobs_mod.subprocess, "Popen", popen):
            job_id = self.runner.submit("build", [sys.executable, "-c", code, marker], cwd=self.tmp.name)
            self.assertTrue(wait_for(lambda: "proc" in seen and job_id not in self.runner._procs
                                     and self.status(job_id) not in ("QUEUED", "RUNNING")))
        self.assertEqual((seen["job"], seen["cancelled"]), (job_id, True))
        self.assertIsNotNone(seen["proc"].wait(timeout=20), "its process was stopped")
        job = self.store.get_job(job_id)
        self.assertEqual(job["status"], "CANCELLED")
        self.assertNotEqual(job["exit_code"], 0)
        self.assertFalse(self.marker.exists(), "its command never finished")

    # BUG-50: a job cancelled after its lane picked it but before it started stays cancelled when another job
    # ends in between (that end no longer clears its cancel mark, and the lane reads its status before starting).
    def test_a_job_cancelled_before_it_starts_stays_cancelled_when_another_job_ends_meanwhile(self):
        self.runner._ensure_lane = lambda kind: None          # the lanes are driven by hand, in this order
        code = "import sys; open(sys.argv[1], 'w').close()"
        later = self.runner.submit("run", [sys.executable, "-c", code, str(self.marker)], cwd=self.tmp.name)
        other = self.runner.submit("check", [sys.executable, "-c", "print(1)"], cwd=self.tmp.name)
        picked = self.store.get_job(later)                    # the pipeline lane has picked it ...
        self.assertTrue(self.runner.cancel(later))            # ... it is cancelled ...
        self.runner._run(self.store.get_job(other))           # ... the check lane's job ends meanwhile ...
        self.assertEqual(self.status(other), "DONE")
        self.runner._run(picked)                              # ... and the pipeline lane goes on with it
        self.assertEqual(self.status(later), "CANCELLED")
        self.assertFalse(self.marker.exists(), "its command never ran")


# ============================================================
# Whose an event is (SEC-31)
# ============================================================

class EventProjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "db.sqlite")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_an_event_is_its_requests_project_else_its_jobs_else_defaults(self):
        mark = PROJECT.set("team-x")
        try:
            job = self.store.create_job("build", app="shop")
            self.store.event("readiness", "asked in Team X")
        finally:
            PROJECT.reset(mark)
        self.store.event("job_finished", "a job of Team X ended", ref={"job": job})     # the runner: no request
        self.store.event("job_finished", "from before projects")
        shown = lambda project: sorted(e["message"] for e in self.store.project_events(project))
        self.assertEqual(shown("team-x"), ["a job of Team X ended", "asked in Team X"])
        self.assertEqual(shown("default"), ["from before projects"])
        self.assertEqual(shown(None), ["from before projects"], "no project chosen: Default's, not every event (NEW-76)")
        self.assertEqual(len(shown(ALL_PROJECTS)), 3, "every event, named on purpose")
        self.assertEqual([e["message"] for e in self.store.project_events("team-x", {"kind": "readiness"})],
                         ["asked in Team X"])


# ============================================================
# A restart on the same data folder
# ============================================================

class RestartTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        with_pipeline_code(self.paths)
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        helpers.write(self.paths.crawl_configs / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/"})
        helpers.write(self.paths.tests_dir / "t2" / "test_case.json", {"objective": "o", "steps": [{"step": 1, "action": "Open"}]})
        self._clock, auth_mod.time = auth_mod.time, Clock()
        self.portal = Portal(self.paths)

    def tearDown(self):
        if self.portal:
            self.portal.close()
        auth_mod.time = self._clock
        self._repo.__exit__(None, None, None)

    def test_a_queued_job_survives_a_restart_in_its_project_and_a_running_one_is_failed(self):
        p = helpers.choose_framework(self.portal.p)
        p.app_data.assign("t2", "shop")
        admin = self.portal.first_admin()
        self.portal.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=admin)
        self.portal.call("/api/projects/team-b", "PUT", {"apps": ["shop"], "frameworks": ["chosen"]}, cookie=admin)
        bob = self.portal.user(admin, "bob", "team-b")
        running = p.store.create_job("build", app="demo")     # holds the pipeline lane: the next build waits
        p.store.update_job(running, status="RUNNING", started_at=time.time())
        status, body, _ = self.portal.call("/api/build", "POST", {"app": "shop", "tests": ["t2"]}, cookie=bob)
        self.assertEqual(status, 200, body)
        queued = body["jobs"][0]
        time.sleep(1)
        self.assertEqual(p.store.get_job(queued)["status"], "QUEUED")

        self.portal.close()
        self.portal = None
        self.portal = Portal(self.paths)                       # the same data folder
        p = self.portal.p
        self.assertEqual(p.store.get_job(running)["status"], "FAILED", "a running job cannot be re-attached")
        self.assertTrue(wait_for(lambda: p.store.get_job(queued)["status"] not in ("QUEUED", "RUNNING"), 90),
                        "the queued build ran after the restart")
        job = p.store.get_job(queued)
        self.assertIn("orchestrator stub", Path(job["log_path"]).read_text(encoding="utf-8"))
        self.assertEqual(job["project"], "team-b", "it is still Team B's")
        status, got, _ = self.portal.call(f"/api/jobs/{queued}", cookie=bob)
        self.assertEqual((status, got.get("id")), (200, queued), "bob still sees his build after the restart")
        kinds = {(r["kind"], (r.get("ref") or {}).get("job")) for r in p.store.rows("events", limit=200)}
        self.assertIn(("job_requeued", queued), kinds)
        self.assertIn(("job_lost", running), kinds)


if __name__ == "__main__":
    unittest.main()
