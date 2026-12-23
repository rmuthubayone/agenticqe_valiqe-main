"""
Background tasks (ARC-08) and the live stream (ARC-25), on a throwaway repository and server.

ARC-08: a PDF of a screen and a release report's PDF are printed on a worker, never inside the request: the
request answers at once with the task, whose state is visible (QUEUED / RUNNING / DONE / FAILED) to its asker
only; a full queue is refused at once (429). Each test prints what it measured, as test_scale.py does.

ARC-25: GET /api/live is one server-sent-events stream for job state, the person's tasks and the project's
notices, checked as the routes it stands for (GET /api/jobs, GET /api/feed) in the project it names, and again
while it is open; the screens' page allows it (Content-Security-Policy) and, while it is on, an idle portal asks
the server nothing; when it cannot connect, the screens poll as before. The tabs of one browser share one stream.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_live.py -v
"""

import http.client
import json
import threading
import time
import unittest
from unittest import mock

import helpers
from qeip import auth as auth_mod
from qeip import export as export_mod
from qeip import live as live_mod
from qeip import reports as reports_mod
from qeip.auth import PROJECT
from qeip.tasks import Tasks
from test_access_control import Clock, Portal
from test_testcases import with_pipeline_code

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover - the venv has it
    sync_playwright = None


def report(name, **figures):
    shown = ", ".join(f"{k}={v:.3f}" if isinstance(v, float) else f"{k}={v}" for k, v in figures.items())
    print(f"\n  [measured] {name}: {shown}")


def wait_for(cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        found = cond()
        if found:
            return found
        time.sleep(0.05)
    return None


class Events:
    """A live stream read on a thread: the events (name, data) as they come; status and headers of the answer."""

    def __init__(self, port, path="/api/live", cookie=None):
        self.events, self.status, self.headers, self.done = [], None, {}, threading.Event()
        self.conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        headers = {"Cookie": cookie} if cookie else {}
        self.conn.request("GET", path, headers=headers)
        self.sock = self.conn.sock              # the connection lets it go once the answer says it closes
        resp = self.conn.getresponse()
        self.status, self.headers = resp.status, dict(resp.getheaders())
        if self.status != 200:
            self.body = resp.read()
            self.done.set()
            return
        self.resp = resp
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        name, data = None, []
        try:
            while True:
                line = self.resp.fp.readline()
                if not line:
                    break
                line = line.decode("utf-8").rstrip("\r\n")
                if line.startswith("event:"):
                    name = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
                elif line == "" and name:
                    self.events.append((name, json.loads("".join(data)) if data else None))
                    name, data = None, []
        except (OSError, ValueError):
            pass
        finally:
            self.done.set()

    def named(self, name):
        return [d for n, d in self.events if n == name]

    def wait(self, cond, timeout=10):
        return wait_for(lambda: cond(self), timeout)

    def close(self):
        try:
            self.sock.shutdown(2)
        except (OSError, AttributeError):
            pass
        self.sock.close()
        self.conn.close()


class Blocker:
    """A stand-in for printing a PDF that holds until released: (paths, port, route, ...) -> (bytes, path)."""

    def __init__(self, seconds=None):
        self.started, self.release, self.seconds, self.calls = threading.Event(), threading.Event(), seconds, []

    def render(self, paths, port, route, cookie=None, project=None):
        self.calls.append({"route": route, "project": project})
        self.started.set()
        if self.seconds:
            time.sleep(self.seconds)
        else:
            self.release.wait(30)
        out = paths.exports / f"screen-{len(self.calls)}.pdf"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF-1.4 test")
        return out.read_bytes(), out


# ============================================================
# ARC-08: slow work in background tasks
# ============================================================

class BackgroundTaskTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        with_pipeline_code(self.paths)
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        self.portal = Portal(self.paths)
        self.p = self.portal.p

    def tearDown(self):
        self.portal.close()
        self._repo.__exit__(None, None, None)

    def call(self, *args, **kwargs):
        return self.portal.call(*args, **kwargs)

    def test_a_pdf_export_answers_at_once_and_its_task_shows_its_state(self):
        slow = Blocker()
        with mock.patch.object(export_mod, "render_pdf", slow.render):
            started = time.perf_counter()
            status, task, _ = self.call("/api/export/pdf", "POST", {"route": "#/build/builds"})
            answered = time.perf_counter() - started
            self.assertEqual(status, 202, task)
            self.assertIn(task["state"], ("QUEUED", "RUNNING"))
            self.assertTrue(slow.started.wait(10), "the PDF is printed on a worker")
            self.assertEqual(self.call(f"/api/tasks/{task['id']}")[1]["state"], "RUNNING")
            # meanwhile the portal answers other requests
            self.assertEqual(self.call("/api/context")[0], 200)
            self.assertEqual(self.call(f"/api/tasks/{task['id']}/file")[0], 404, "no file before it is done")
            slow.release.set()
            done = wait_for(lambda: (lambda t: t if t["state"] == "DONE" else None)(
                self.call(f"/api/tasks/{task['id']}")[1]))
        self.assertTrue(done, "the task ended")
        status, body, headers = self.call(done["download"])
        self.assertEqual(status, 200)
        self.assertIn("application/pdf", headers["Content-Type"])
        self.assertEqual(body, "%PDF-1.4 test")
        self.assertTrue(self.p.store.rows("audit", {"action": "exported"}), "the export is audited")
        report("PDF export request (the print takes as long as it takes)", answered_s=answered)
        self.assertLess(answered, 2.0, "the request did not wait for the print")

    def test_before_and_after_a_request_waits_for_the_print_no_longer(self):
        """The same 1.5-second print: the old route held the request for it, the task route does not."""
        slow = Blocker(seconds=1.5)
        started = time.perf_counter()
        slow.render(self.paths, 0, "#/x")                     # what the request used to wait for (before)
        before = time.perf_counter() - started
        with mock.patch.object(export_mod, "render_pdf", slow.render):
            started = time.perf_counter()
            status, task, _ = self.call("/api/export/pdf", "POST", {"route": "#/exec/runs"})
            after = time.perf_counter() - started
            self.assertEqual(status, 202)
            wait_for(lambda: self.call(f"/api/tasks/{task['id']}")[1]["state"] == "DONE")
        report("PDF export request, before and after", before_s=before, after_s=after)
        self.assertGreater(before, 1.4)
        self.assertLess(after, 1.0)

    def test_a_failed_print_fails_its_task_with_the_reason(self):
        def broken(*args, **kwargs):
            raise RuntimeError("no browser here")

        with mock.patch.object(export_mod, "render_pdf", broken):
            status, task, _ = self.call("/api/export/pdf", "POST", {"route": "#/build/builds"})
            self.assertEqual(status, 202)
            done = wait_for(lambda: (lambda t: t if t["state"] == "FAILED" else None)(
                self.call(f"/api/tasks/{task['id']}")[1]))
        self.assertIn("no browser here", done["message"])

    def test_a_full_queue_is_refused_at_once(self):
        slow = Blocker()
        with mock.patch.object(export_mod, "render_pdf", slow.render):
            first = self.call("/api/export/pdf", "POST", {"route": "#/a/b"})[1]
            self.assertTrue(slow.started.wait(10))
            for n in range(4):                                 # PDF_QUEUE wait behind the one printing
                self.assertEqual(self.call("/api/export/pdf", "POST", {"route": f"#/a/{n}"})[0], 202)
            started = time.perf_counter()
            status, body, _ = self.call("/api/export/pdf", "POST", {"route": "#/a/z"})
            self.assertEqual(status, 429, body)
            self.assertLess(time.perf_counter() - started, 2.0, "refused at once, not held")
            slow.release.set()
            wait_for(lambda: self.call(f"/api/tasks/{first['id']}")[1]["state"] == "DONE")

    def test_a_task_is_only_its_askers(self):
        tasks = Tasks()
        tasks.define("pdf")
        t = tasks.submit("pdf", lambda: None, owner="ann", project="team-a")
        self.assertIsNotNone(wait_for(lambda: tasks.get(t["id"], "ann", "team-a")))
        self.assertIsNone(tasks.get(t["id"], "bob", "team-a"))
        self.assertIsNone(tasks.get(t["id"], "ann", "team-b"))
        self.assertEqual([x["id"] for x in tasks.of("ann", "team-a")], [t["id"]])
        self.assertEqual(tasks.of("bob", "team-a"), [])
        tasks.close()

    def test_a_task_runs_as_its_asker_in_their_project(self):
        tasks = Tasks()
        tasks.define("pdf")
        seen = {}
        mark = PROJECT.set("team-a")
        try:
            t = tasks.submit("pdf", lambda: seen.update(project=PROJECT.get()), owner="ann", project="team-a")
        finally:
            PROJECT.reset(mark)
        wait_for(lambda: (tasks.get(t["id"], "ann", "team-a") or {}).get("state") == "DONE")
        self.assertEqual(seen["project"], "team-a")
        tasks.close()

    def test_a_release_report_is_written_at_once_and_its_pdf_printed_after(self):
        printing, release = threading.Event(), threading.Event()

        def slow_pdf(html_path):
            printing.set()
            release.wait(30)
            pdf = html_path.with_suffix(".pdf")
            pdf.write_bytes(b"%PDF-1.4 report")
            return pdf, None

        with mock.patch.object(reports_mod.Reports, "write_pdf", staticmethod(slow_pdf)):
            started = time.perf_counter()
            status, body, _ = self.call("/api/reports", "POST", {"app": "demo", "env": "default"})
            answered = time.perf_counter() - started
            self.assertEqual(status, 200, body)
            self.assertTrue(body["name"].endswith(".html"))
            self.assertTrue((self.paths.exports / body["name"]).is_file(), "the HTML is there at once")
            self.assertTrue(printing.wait(10))
            self.assertEqual(self.call(f"/api/tasks/{body['pdf_task']['id']}")[1]["state"], "RUNNING")
            release.set()
            wait_for(lambda: self.call(f"/api/tasks/{body['pdf_task']['id']}")[1]["state"] == "DONE")
        listed = self.call("/api/reports?app=demo")[1]
        self.assertEqual(listed[0]["pdf"], body["name"].replace(".html", ".pdf"))
        report("release report request (its PDF printed after)", answered_s=answered)

    def test_a_scheduled_report_still_prints_its_pdf_itself(self):
        with mock.patch.object(reports_mod.Reports, "write_pdf",
                               staticmethod(lambda path: (None, "no browser here"))):
            path = self.p.reports.write_report("demo", "default")
        self.assertTrue(path.is_file(), "the HTML stands without its PDF")


# ============================================================
# ARC-25: the live stream
# ============================================================

class LiveStreamTests(unittest.TestCase):
    """Sign-in on: ann (platform administrator), bob (Team B, test engineer), cal (Team B, a role without the
    feed), dan (Default)."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = paths = cls._repo.__enter__()
        with_pipeline_code(paths)
        helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
        cls._clock, auth_mod.time = auth_mod.time, Clock()
        cls.portal = portal = Portal(paths)
        cls.p = portal.p
        cls.admin = admin = portal.first_admin()
        assert portal.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=admin)[0] == 200
        no_feed = cls.p.roles.create("Builds only", "", ["build.view"])
        cls.bob = portal.user(admin, "bob", "team-b")
        cls.cal = portal.user(admin, "cal", "team-b", role=no_feed["id"])
        cls.dan = portal.user(admin, "dan", "default")

    @classmethod
    def tearDownClass(cls):
        cls.portal.close()
        auth_mod.time = cls._clock
        cls._repo.__exit__(None, None, None)

    def setUp(self):
        self.streams = []

    def tearDown(self):
        for s in self.streams:
            s.close()

    def open(self, cookie=None, query=""):
        s = Events(self.portal.port, "/api/live" + query, cookie)
        self.streams.append(s)
        return s

    def job(self, project, title):
        mark = PROJECT.set(project)
        try:
            return self.p.store.create_job("build", app="demo", title=title, params={"tests": ["t1"]})
        finally:
            PROJECT.reset(mark)

    def test_a_stranger_is_asked_to_sign_in(self):
        s = self.open()
        self.assertEqual(s.status, 401)

    def test_a_project_one_is_not_member_of_is_refused(self):
        s = self.open(self.dan, "?project=team-b")
        self.assertEqual(s.status, 403)

    def test_a_new_job_is_told_at_once_to_its_project_only(self):
        bob, dan = self.open(self.bob, "?project=team-b"), self.open(self.dan)
        self.assertEqual(bob.status, 200)
        self.assertIn("text/event-stream", bob.headers["Content-Type"])
        self.assertTrue(bob.wait(lambda s: s.named("jobs")), "the jobs are told on connecting")
        self.assertTrue(dan.wait(lambda s: s.named("jobs")))
        started = time.perf_counter()
        job = self.job("team-b", "Team B's build")
        told = bob.wait(lambda s: any(job in [j["id"] for j in d["active"]] and d["moved"] for d in s.named("jobs")))
        report("a new job told on the stream", seconds=time.perf_counter() - started)
        self.assertTrue(told)
        self.p.store.update_job(job, status="DONE", ended_at=time.time())
        self.assertTrue(bob.wait(lambda s: any(e["id"] == job and e["status"] == "DONE"
                                               for d in s.named("jobs") for e in d["ended"])), "its end is told")
        time.sleep(0.5)
        self.assertFalse([d for d in dan.named("jobs") if job in [j["id"] for j in d["active"]]],
                         "another project's job is never told")

    def test_a_job_is_told_as_ones_own_only_to_who_started_it(self):
        """FEA-11: the stream marks the jobs the person started ("mine"), and an ended job says what it was, so the
        screens can tell its starter; who else started a job is never sent."""
        bob, ann = self.open(self.bob, "?project=team-b"), self.open(self.admin, "?project=team-b")
        self.assertTrue(bob.wait(lambda s: s.named("jobs")) and ann.wait(lambda s: s.named("jobs")))
        mark = PROJECT.set("team-b")
        try:
            job = self.p.store.create_job("build", app="demo", title="Bob's long build", params={"tests": ["t1"]},
                                          started_by="bob")
        finally:
            PROJECT.reset(mark)
        row = lambda s: next((j for d in s.named("jobs") for j in d["active"] if j["id"] == job), None)
        self.assertTrue(bob.wait(row) and ann.wait(row))
        self.assertIs(row(bob)["mine"], True)
        self.assertIs(row(ann)["mine"], False)
        self.p.store.update_job(job, status="FAILED", ended_at=time.time())
        ended = lambda s: next((e for d in s.named("jobs") for e in d["ended"] if e["id"] == job), None)
        self.assertTrue(bob.wait(ended) and ann.wait(ended))
        self.assertEqual(ended(bob), {"id": job, "status": "FAILED", "kind": "build", "app": "demo",
                                      "title": "Bob's long build", "result": None, "mine": True})   # a build has no run result (NEW-156)
        self.assertIs(ended(ann)["mine"], False)
        self.assertNotIn("bob", json.dumps(ann.named("jobs")).replace("Bob's long build", ""),
                         "who started it is not told to others")

    def test_a_person_turns_job_end_notices_off_and_on_for_themselves(self):
        """FEA-11: the setting is the person's own, kept with their account and given with their session."""
        cookie = self.portal.sign_in("dan", "dan own pass")
        self.assertEqual(self.portal.call("/api/account/preferences", cookie=cookie)[1],
                         {"preferences": {"job_end_notice": True}}, "on unless turned off")
        status, body, _ = self.portal.call("/api/account/preferences", "PUT",
                                           {"preferences": {"job_end_notice": False}}, cookie=cookie)
        self.assertEqual((status, body), (200, {"preferences": {"job_end_notice": False}}))
        self.assertEqual(self.portal.call("/api/session", cookie=cookie)[1]["user"]["preferences"],
                         {"job_end_notice": False})
        self.assertEqual(self.portal.call("/api/session", cookie=self.bob)[1]["user"]["preferences"],
                         {"job_end_notice": True}, "another person's setting does not change")
        for wrong in ({"job_end_notice": "no"}, {"something_else": True}, {}, None):
            status, body, _ = self.portal.call("/api/account/preferences", "PUT", {"preferences": wrong}, cookie=cookie)
            self.assertEqual(status, 400, (wrong, body))
        self.assertEqual(self.portal.call("/api/account/preferences", "PUT", {"preferences": {"job_end_notice": True}},
                                          cookie=cookie)[1], {"preferences": {"job_end_notice": True}})
        self.assertEqual(self.portal.call("/api/account/preferences", "PUT",
                                          {"preferences": {"job_end_notice": False}})[0], 401, "signed in only")

    def test_notices_go_to_those_who_may_see_the_feed(self):
        bob, cal = self.open(self.bob, "?project=team-b"), self.open(self.cal, "?project=team-b")
        self.assertEqual((bob.status, cal.status), (200, 200), "cal may list jobs")
        bob.wait(lambda s: s.named("jobs"))
        cal.wait(lambda s: s.named("jobs"))
        mark = PROJECT.set("team-b")
        try:
            self.p.store.event("job_finished", "Team B: something worth telling")
        finally:
            PROJECT.reset(mark)
        mark = PROJECT.set("default")
        try:
            self.p.store.event("job_finished", "Default: not Team B's")
        finally:
            PROJECT.reset(mark)
        self.assertTrue(bob.wait(lambda s: s.named("notice")))
        time.sleep(0.5)
        messages = [e["message"] for d in bob.named("notice") for e in d["events"]]
        self.assertIn("Team B: something worth telling", messages)
        self.assertNotIn("Default: not Team B's", messages)
        self.assertEqual(cal.named("notice"), [], "no feed permission: no notices")
        self.assertFalse([r for r in self.p.store.rows("audit", {"action": "request_refused"}) if "feed" in (r["target"] or "")],
                         "the feed probe is not a refused request")

    def test_a_person_hears_of_their_own_tasks_only(self):
        bob, dan = self.open(self.bob, "?project=team-b"), self.open(self.dan)
        bob.wait(lambda s: s.named("jobs"))
        dan.wait(lambda s: s.named("jobs"))
        with mock.patch.object(export_mod, "render_pdf", Blocker(seconds=0.2).render):
            status, task, _ = self.portal.call("/api/export/pdf", "POST", {"route": "#/build/builds"}, cookie=self.bob,
                                               project="team-b")
            self.assertEqual(status, 202, task)
            self.assertTrue(bob.wait(lambda s: any(t["id"] == task["id"] and t["state"] == "DONE"
                                                   for d in s.named("tasks") for t in d["tasks"])))
        self.assertEqual(dan.named("tasks"), [])
        self.assertEqual(self.portal.call(f"/api/tasks/{task['id']}", cookie=self.dan)[0], 404)

    def test_a_session_that_ends_ends_the_stream(self):
        cookie = self.portal.sign_in("bob", "bob own pass")
        with mock.patch.object(live_mod, "RECHECK_S", 0.2), mock.patch.object(live_mod, "BEAT_S", 0.3):
            s = self.open(cookie, "?project=team-b")
            self.assertEqual(s.status, 200)
            s.wait(lambda x: x.named("jobs"))
            self.assertEqual(self.portal.call("/api/logout", "POST", {}, cookie=cookie)[0], 200)
            self.assertTrue(s.done.wait(10), "the stream ended")
        self.assertEqual(s.named("end"), [{"reason": "access"}])

    def test_too_many_streams_of_one_person_are_refused(self):
        # a person of their own: the other tests' streams of dan give their places back only at their next
        # keep-alive, so counting dan here would depend on the order the tests run in
        eve = self.portal.user(self.admin, "eve", "default")
        # a browser gone is noticed at the next keep-alive written (BEAT_S)
        with mock.patch.object(live_mod, "STREAMS_PER_PERSON", 2), mock.patch.object(live_mod, "BEAT_S", 0.3):
            first, second = self.open(eve), self.open(eve)
            self.assertEqual((first.status, second.status), (200, 200))
            first.wait(lambda s: s.named("jobs"))
            second.wait(lambda s: s.named("jobs"))
            third = self.open(eve)
            self.assertEqual(third.status, 429)
            first.close()
            self.assertTrue(wait_for(lambda: self.p.live_streams.count("eve") <= 1, 20), "a closed stream gives its place back")

    def test_a_closing_portal_ends_its_streams(self):
        with helpers.temp_repo() as paths:
            helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
            portal = Portal(paths)
            try:
                s = Events(portal.port)
                self.assertEqual(s.status, 200, "sign-in off: open as before")
                s.wait(lambda x: x.named("jobs"))
                portal.p.store.changes.close()
                self.assertTrue(s.done.wait(10))
                self.assertEqual(s.named("end"), [{"reason": "closing"}])
            finally:
                portal.close()


# ============================================================
# ARC-25: the screens, idle
# ============================================================

IDLE_S = 20


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class IdleRequestsTests(unittest.TestCase):
    """An idle open portal: while the live stream is on it asks nothing; with the stream refused it polls as
    before (fallback). Requests per minute are printed for both."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = paths = cls._repo.__enter__()
        with_pipeline_code(paths)
        from qeip.api import Platform, register_routes
        from qeip.web import Router, make_server
        cls.p = Platform(paths, start_threads=False)
        router = Router()
        register_routes(router, cls.p)
        cls.server = make_server(router, helpers.PLATFORM / "ui", port=0)
        cls.p.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.p.port}/"
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.p.close()
        cls._repo.__exit__(None, None, None)

    def idle(self, route, refuse_stream):
        page = self.browser.new_page()
        problems, asked = [], []
        page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: problems.append(str(e)))
        if refuse_stream:
            page.route("**/api/live*", lambda r: r.fulfill(status=503, body="no stream here"))
        try:
            page.goto(self.base + route)
            page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
            page.wait_for_timeout(3000)              # settled: the stream's first event handled
            on = page.evaluate("import('/js/live.js').then((m) => m.live.on)")
            page.on("request", lambda r: asked.append(r.url) if "/api/" in r.url and "/api/live" not in r.url else None)
            page.wait_for_timeout(IDLE_S * 1000)
            return on, asked, [p for p in problems if "Content Security Policy" in p or "Refused" in p]
        finally:
            page.close()

    def test_an_idle_portal_asks_nothing_while_the_stream_is_on_and_polls_without_it(self):
        figures = {}
        for route in ("#/disc/crawl", "#/build/builds"):
            on, asked, csp = self.idle(route, refuse_stream=False)
            self.assertTrue(on, f"{route}: the live stream connected (the page's policy allows it)")
            self.assertEqual(csp, [], "nothing refused by the page's policy")
            off_on, polled, _ = self.idle(route, refuse_stream=True)
            self.assertFalse(off_on)
            figures[route] = (len(asked) * 60 / IDLE_S, len(polled) * 60 / IDLE_S)
            self.assertGreater(len(polled), 0, f"{route}: without the stream the screens poll (fallback)")
            if route == "#/disc/crawl":            # this screen's polling is the live stream's (jobs list, header)
                self.assertEqual(asked, [], f"{route}: an idle portal with the stream on asks nothing")
        for route, (live_rpm, poll_rpm) in figures.items():
            report(f"idle {route}, requests a minute", stream_on=live_rpm, stream_refused=poll_rpm)

    def test_the_screens_that_followed_jobs_and_the_feed_ask_nothing_while_the_stream_is_on(self):
        """FEA-14: the screens that asked every few seconds for job, crawl or feed state wait for the stream."""
        for route in ("#/ins/feed", "#/disc/recorder", "#/cc/alerts", "#/cc/activity"):
            on, asked, csp = self.idle(route, refuse_stream=False)
            self.assertTrue(on, route)
            self.assertEqual(csp, [], route)
            report(f"idle {route} with the stream on, requests a minute", asked=len(asked) * 60 / IDLE_S)
            self.assertEqual(asked, [], f"{route}: asks nothing while the stream is on")

    def page_at(self, route):
        page = self.browser.new_page()
        problems = []
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.goto(self.base + route)
        page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
        return page, problems

    def test_a_screen_refreshes_when_the_stream_tells_a_job_moved_and_polls_without_it(self):
        """FEA-14: refreshLive / whenAnyJobMoves (ui/js/live.js), the screens' way to follow jobs."""
        page, problems = self.page_at("#/cc/activity")
        try:
            got = page.evaluate("""async () => {
              const m = await import('/js/live.js');
              const tell = (detail) => document.dispatchEvent(new CustomEvent('qeip:live-jobs', { detail }));
              m.live.on = true;
              let n = 0, once = 0, feed = 0;
              const stop = m.refreshLive(() => n++, 600000);
              const stopFeed = m.refreshLive(() => feed++, 600000, { jobs: false, notices: true });
              m.whenAnyJobMoves(() => once++, 600000);
              tell({ moved: false, active: [{ id: 'a', status: 'RUNNING', log_size: 9 }], ended: [] });
              const onlyLog = [n, once];
              tell({ moved: true, active: [], ended: [{ id: 'a', status: 'DONE' }] });
              tell({ moved: true, active: [], ended: [] });
              document.dispatchEvent(new CustomEvent('qeip:live-notice', { detail: { events: [{ id: 1 }] } }));
              stop(); stopFeed();
              tell({ moved: true, active: [], ended: [] });
              m.live.on = false;
              let polled = 0;
              const stopPoll = m.refreshLive(() => polled++, 100);
              await new Promise((r) => setTimeout(r, 450));
              stopPoll();
              return { onlyLog, n, once, feed, polled };
            }""")
            self.assertEqual(got["onlyLog"], [0, 0], "a log that grew is not a move")
            self.assertEqual(got["n"], 2, "each move told refreshes; none after it stopped")
            self.assertEqual(got["once"], 1, "whenAnyJobMoves fires once")
            self.assertEqual(got["feed"], 1, "a feed screen refreshes on a notice, not on jobs")
            self.assertGreaterEqual(got["polled"], 3, "without the stream: polling, as before")
            self.assertEqual(problems, [])
        finally:
            page.close()

    def test_a_job_the_person_started_or_opened_is_told_when_it_ends_elsewhere(self):
        """FEA-11: a notice with a link to the job, for one's own and watched jobs only, not on the job's own
        screen, and not after the person turned the notices off."""
        page, problems = self.page_at("#/cc/activity")
        try:
            tell = """(ended) => document.dispatchEvent(new CustomEvent('qeip:live-jobs',
                        { detail: { moved: true, active: [], ended } }))"""
            notices = "() => [...document.querySelectorAll('#jobNotices .jobnotice')].map((n) => n.textContent)"
            page.evaluate(f"({tell})([{{ id: 'j1', status: 'DONE', kind: 'build', title: 'Nightly build', mine: true }},"
                          f" {{ id: 'j2', status: 'DONE', kind: 'build', title: 'Someone else build', mine: false }}])")
            page.wait_for_selector("#jobNotices .jobnotice", timeout=5000)
            shown = page.evaluate(notices)
            self.assertEqual(len(shown), 1, shown)
            self.assertIn("Nightly build finished", shown[0])
            self.assertEqual(page.get_attribute("#jobNotices .jobnotice a", "href"), "#/build/builds/j1")
            # a job opened while it ran is watched: its end is told too, once
            page.evaluate("localStorage.setItem('qeip.watched', JSON.stringify(['j3']))")
            page.evaluate(f"({tell})([{{ id: 'j3', status: 'FAILED', kind: 'crawl', title: 'Shop crawl', mine: false }}])")
            page.evaluate(f"({tell})([{{ id: 'j3', status: 'FAILED', kind: 'crawl', title: 'Shop crawl', mine: false }}])")
            shown = page.evaluate(notices)
            self.assertEqual([s for s in shown if "Shop crawl failed" in s].__len__(), 1, shown)
            # on the job's own screen: not told there
            page.evaluate("import('/js/jobnotice.js').then((m) => { window.__release = m.watchJob('j4'); })")
            page.evaluate(f"({tell})([{{ id: 'j4', status: 'DONE', kind: 'run', title: 'Open run', mine: true }}])")
            self.assertFalse([s for s in page.evaluate(notices) if "Open run" in s])
            # turned off from a notice (sign-in off: this browser keeps it): nothing more is told
            page.click("#jobNotices .jobnotice button:has-text('Stop these notices')")
            page.evaluate(f"({tell})([{{ id: 'j5', status: 'DONE', kind: 'build', title: 'Later build', mine: true }}])")
            self.assertFalse([s for s in page.evaluate(notices) if "Later build" in s])
            self.assertEqual(page.evaluate("localStorage.getItem('qeip.jobnotice.off')"), "1")
            self.assertEqual(problems, [])
        finally:
            page.close()

    def test_without_sign_in_only_a_job_this_browser_started_is_told_as_its_own(self):
        """FEA-11 follow-up: no job is "mine" on the stream without sign-in (every local job has no starter), and a
        job this browser started (the answer of a start call) is the one it is told of."""
        self.assertIs(live_mod._mine({"started_by": None}, "local", None), False)
        self.assertIs(live_mod._mine({"started_by": "local"}, "local", None), False)
        self.assertIs(live_mod._mine({"started_by": "bob"}, "bob", {"name": "bob"}), True)
        page, problems = self.page_at("#/cc/activity")
        try:
            page.route("**/api/jobs/build", lambda r: r.fulfill(status=200, content_type="application/json",
                                                              body='{"jobs": ["jx"]}'))
            page.evaluate("import('/js/ui.js').then((m) => m.api('/api/jobs/build', { method: 'POST', body: {} }))")
            page.wait_for_function("(localStorage.getItem('qeip.watched') || '').includes('jx')", timeout=5000)
            tell = """(ended) => document.dispatchEvent(new CustomEvent('qeip:live-jobs',
                        { detail: { moved: true, active: [], ended } }))"""
            page.evaluate(f"({tell})([{{ id: 'jx', status: 'DONE', kind: 'build', title: 'Mine', mine: false }},"
                          f" {{ id: 'jy', status: 'DONE', kind: 'build', title: 'Other', mine: false }}])")
            shown = page.evaluate("() => [...document.querySelectorAll('#jobNotices .jobnotice')].map((n) => n.textContent)")
            self.assertEqual(len(shown), 1, shown)
            self.assertIn("Mine finished", shown[0])
            self.assertEqual(problems, [])
        finally:
            page.close()

    def test_a_start_call_that_answers_the_job_as_an_object_is_watched_too(self):
        """ARC-47: {"job": {"id", "status"}} (a start call of concrete steps answers so) is a job this browser started."""
        page, problems = self.page_at("#/cc/activity")
        try:
            page.route("**/api/jobs/build", lambda r: r.fulfill(status=200, content_type="application/json",
                                                              body='{"job": {"id": "jo", "status": "QUEUED"}}'))
            page.evaluate("import('/js/ui.js').then((m) => m.api('/api/jobs/build', { method: 'POST', body: {} }))")
            page.wait_for_function("(localStorage.getItem('qeip.watched') || '').includes('jo')", timeout=5000)
            self.assertEqual(problems, [])
        finally:
            page.close()

    def test_without_the_stream_a_watched_job_that_ended_is_still_told(self):
        """ARC-47: the notice does not need the live stream: while screens poll, the jobs this browser watches are
        asked for now and then, and one that ended shows its notice (with its link) once."""
        page, problems = self.page_at("#/cc/activity")
        try:
            asked = []
            def answer(route):
                asked.append(route.request.url)
                route.fulfill(status=200, content_type="application/json",
                              body='{"id": "jp", "status": "DONE", "kind": "build", "title": "Polled build"}')
            page.route("**/api/jobs/jp", answer)
            page.evaluate("import('/js/live.js').then((m) => { m.live.on = false; })")
            page.evaluate("localStorage.setItem('qeip.watched', JSON.stringify(['jp']))")
            page.wait_for_selector("#jobNotices .jobnotice", timeout=15000)
            shown = page.evaluate("() => [...document.querySelectorAll('#jobNotices .jobnotice')].map((n) => n.textContent)")
            self.assertEqual(len(shown), 1, shown)
            self.assertIn("Polled build finished", shown[0])
            self.assertEqual(page.get_attribute("#jobNotices .jobnotice a", "href"), "#/build/builds/jp")
            page.wait_for_timeout(6000)
            self.assertEqual(len(asked), 1, "told once, then no longer asked for")
            self.assertEqual(problems, [])
        finally:
            page.close()

    def test_the_builder_edition_links_a_notice_to_the_run_itself(self):
        """FEA-11 follow-up: the Scenario Builder edition's notice opens the run (#/runs/<id>), which its runs screen shows."""
        page = (helpers.PLATFORM / "e2e" / "page" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn("startJobNotices({ link: (j) => `#/runs/${encodeURIComponent(j.id)}` })", page)
        screen = (helpers.PLATFORM / "ui" / "js" / "views" / "e2e" / "pages.js").read_text(encoding="utf-8")
        self.assertIn('if (rest && !rest.startsWith("scenario/"))', screen, "a run id after #/runs/ opens that run")

    def test_the_tabs_of_one_browser_share_one_stream(self):
        """A browser keeps six connections to a server at most: three tabs hold one stream between them, and when
        the tab holding it closes another opens it."""
        is_on = "import('/js/live.js').then((m) => m.live.on)"
        with mock.patch.object(live_mod, "BEAT_S", 0.5):
            self.assertTrue(wait_for(lambda: self.p.live_streams.count("local") == 0, 30), "the other tests' streams ended")
            context = self.browser.new_context()
            opened = []
            context.on("request", lambda r: opened.append(r.url) if "/api/live" in r.url else None)
            try:
                tabs = []
                for n in range(3):
                    tab = context.new_page()
                    tab.goto(f"{self.base}?tab={n}#/disc/crawl")
                    tab.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
                    tabs.append(tab)
                self.assertTrue(wait_for(lambda: all(t.evaluate(is_on) for t in tabs), 15), "every tab hears the stream")
                self.assertEqual(len(opened), 1, "one stream for the three tabs")
                self.assertEqual(self.p.live_streams.count("local"), 1)
                tabs[0].close()                                 # the tab that holds it
                # each look asks the tabs first: Playwright hands over the browser's events (a request) only
                # while the test calls it
                self.assertTrue(wait_for(lambda: all([t.evaluate(is_on) for t in tabs[1:]]) and len(opened) == 2
                                         and self.p.live_streams.count("local") == 1, 30),
                                f"another tab took the stream over: opened={opened}, "
                                f"streams={self.p.live_streams.count('local')}")
                report("three tabs of one browser", streams=self.p.live_streams.count("local"), opened=len(opened))
            finally:
                context.close()


if __name__ == "__main__":
    unittest.main()
