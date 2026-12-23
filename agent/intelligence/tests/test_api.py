"""
API tests: the real server on a free port over a throwaway mini repository.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import json
import threading
import time
import unittest
import urllib.error
import urllib.request

import helpers
from qeip import readiness as readiness_mod
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        helpers.write(cls.paths.ui / "index.html", "<!doctype html><title>t</title>")
        cls.platform = helpers.choose_framework(Platform(cls.paths, start_threads=False))
        router = Router()
        register_routes(router, cls.platform)
        cls.server = make_server(router, cls.paths.ui, port=0)
        cls.platform.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.platform.port}"
        # no network in tests
        cls._probe, cls._ollama = readiness_mod.http_probe, readiness_mod.ollama_status
        readiness_mod.http_probe = lambda url, timeout=0: (200, 0.1, None)
        readiness_mod.ollama_status = lambda url: {"base": "http://localhost:11434", "reachable": False,
                                                   "installed": [], "running": [], "error": "offline (test)"}

    @classmethod
    def tearDownClass(cls):
        readiness_mod.http_probe, readiness_mod.ollama_status = cls._probe, cls._ollama
        cls.server.shutdown()
        cls.server.server_close()
        cls.platform.close()
        cls._repo.__exit__(None, None, None)

    def call(self, path, method="GET", body=None, ctype="application/json"):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": ctype, "X-Requested-With": "test"} if data else {"X-Requested-With": "test"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())

    def raw(self, path, method="GET", headers=None, body=None):
        req = urllib.request.Request(self.base + path, data=body, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.headers
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.headers

    def test_the_audit_exports_as_csv_with_formulas_kept_as_text(self):
        self.platform.store.audit("config_saved", "=cmd|calc", after={"x": 1})
        req = urllib.request.Request(self.base + "/api/audit/export")
        with urllib.request.urlopen(req, timeout=30) as resp:
            text = resp.read().decode("utf-8-sig")
            self.assertIn("text/csv", resp.headers["Content-Type"])
        self.assertIn("'=cmd|calc", text)
        self.assertTrue(text.startswith("time (server),type,action"))

    def test_requests_another_site_could_send_are_refused(self):
        status, headers = self.raw("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual((headers["X-Content-Type-Options"], headers["X-Frame-Options"]), ("nosniff", "SAMEORIGIN"))
        port = self.base.rsplit(":", 1)[1]
        self.assertEqual(self.raw("/api/health", headers={"Host": f"evil.example:{port}"})[0], 403,
                         "a page whose name resolves to this machine (DNS rebinding)")
        self.assertEqual(self.raw("/api/jobs/x/cancel", "POST")[0], 403, "a body-less write with no marker")
        self.assertEqual(self.raw("/api/jobs/x/cancel", "POST",
                                  {"X-Requested-With": "x", "Origin": "https://evil.example"})[0], 403,
                         "a write from another site")
        self.assertNotEqual(self.raw("/api/jobs/x/cancel", "POST",
                                     {"X-Requested-With": "x", "Origin": self.base})[0], 403,
                            "the portal's own page")

    def test_an_image_is_asked_again_and_not_sent_while_the_same(self):
        from qeip.web import Request, image_response
        first = image_response(Request("GET", "/api/image", {}, b""), b"jpg-1", "image/jpeg")
        self.assertEqual((first.status, first.body, first.headers["Cache-Control"]), (200, b"jpg-1", "no-cache"))
        same = image_response(Request("GET", "/api/image", {}, b"", headers={"If-None-Match": first.headers["ETag"]}),
                              b"jpg-1", "image/jpeg")
        self.assertEqual((same.status, same.body), (304, b""))
        # The state replaced: same path, another picture - sent.
        replaced = image_response(Request("GET", "/api/image", {}, b"", headers={"If-None-Match": first.headers["ETag"]}),
                                  b"jpg-2", "image/jpeg")
        self.assertEqual((replaced.status, replaced.body), (200, b"jpg-2"))

    def test_read_endpoints_answer(self):
        for path in ("/api/health", "/api/context", "/api/jobs", "/api/tests", "/api/agents",
                     "/api/apps", "/api/apps/demo/config", "/api/apps/demo/environments",
                     "/api/apps/demo/identities", "/api/settings", "/api/models", "/api/triage",
                     "/api/audit", "/api/ledger", "/api/readiness?app=demo"):
            status, _ = self.call(path)
            self.assertEqual(status, 200, path)

    def test_concrete_steps_routes(self):
        status, body = self.call("/api/testcases/t1/concrete")
        self.assertEqual((status, body["proposals"], body["job"]), (200, None, None))
        self.assertEqual(self.call("/api/testcases/nope/concrete")[0], 404)
        status, body = self.call("/api/testcases/t1/concrete/decide", "POST", {"index": 1, "decision": "accept"})
        self.assertEqual(status, 400, body)                      # nothing proposed yet
        self.assertEqual(self.call("/api/testcases/t1/concrete/save", "POST", {"name": "x"})[0], 400)

    def test_each_application_sees_its_own_tests(self):
        other = self.paths.agent / "crawl_configs" / "other.json"
        helpers.write(other, {"app": "other", "start_url": "https://other.example.com/"})
        data = self.platform.app_data
        try:
            data.assign("t1", "demo")
            data.assign("single", "other")
            names = lambda q: sorted(t["name"] for t in self.call(f"/api/tests{q}")[1])
            self.assertEqual((names("?app=demo"), names("?app=other"), names("")), (["t1"], ["single"], ["single", "t1"]))
            self.assertEqual(self.call("/api/unassigned-testcases")[1], [])
            # "all" under an application leaves the other application's tests out of the batch
            argv = self.platform.commands.build(self.platform._own_tests({"app": "demo", "tests": "all", "framework_kind": "robot"}))[0][1]
            self.assertEqual(argv[argv.index("--exclude") + 1:argv.index("--exclude") + 2], ["single"])
            # ... and so does the run a build ending at "run" queues when it ends (NEW-176), of what it built
            status, body = self.call("/api/build", "POST", {"app": "demo", "tests": "all", "mode": "dry"})
            self.assertEqual(status, 200, body)
            plan = {"req": self.platform._framework_req({"app": "demo", "tests": "all", "mode": "dry"}), "tests": "all"}
            run_id = self.platform._queue_built_pipeline_run({"id": body["jobs"][0]}, plan, ["t1"])
            run = self.call(f"/api/jobs/{run_id}")[1]
            self.assertEqual(run["command"][run["command"].index("--exclude") + 1], "single")
            self.assertNotIn("t1", run["command"][run["command"].index("--exclude"):])
            self.call(f"/api/jobs/{run_id}/cancel", "POST", {})
            with self.assertRaises(ValueError):                  # another application's test, by name
                self.platform._own_tests({"app": "demo", "tests": ["single"]})
            req = self.platform._own_tests({"app": None, "tests": "all", "other_apps": ["--fresh"]})
            self.assertNotIn("other_apps", req, "never taken from a request")
            status, body = self.call("/api/testcases/single/app", "POST", {"app": "demo"})
            self.assertEqual((status, body["app"]), (200, "demo"))
            self.assertEqual(self.call("/api/testcases/single/app", "POST", {"app": "ghost"})[0], 400)
        finally:
            other.unlink()
            data.owners_file.unlink(missing_ok=True)

    def test_static_and_unknown(self):
        with urllib.request.urlopen(self.base + "/") as resp:
            self.assertIn(b"<title>t</title>", resp.read())
        self.assertEqual(self.call("/api/nope")[0], 404)
        self.assertEqual(self.call("/api/jobs/none")[0], 404)
        self.assertEqual(self.call("/api/apps/ghost/config")[0], 404)

    def test_writes_need_json_and_validate(self):
        status, body = self.call("/api/agents/runner", "PUT", {"changes": {"parallel": 1}}, ctype="text/plain")
        self.assertEqual(status, 415)
        status, body = self.call("/api/agents/runner", "PUT", {"changes": {"parallel": 999}})
        self.assertEqual(status, 400)
        self.assertIn("parallel", body["detail"])
        status, _ = self.call("/api/agents/runner", "PUT", {"changes": {"parallel": 2}})
        self.assertEqual(status, 200)
        rows = self.call("/api/audit?kind=config")[1]
        self.assertTrue(any(r["target"] == "agent:runner" for r in rows))
        self.call("/api/agents/runner", "PUT", {"changes": {"parallel": None}})

    def test_file_endpoint_refuses_outside(self):
        self.assertEqual(self.call("/api/file?path=agent/src/local_Agent.py")[0], 403)
        self.assertEqual(self.call("/api/file?path=../../x")[0], 403)

    def test_readiness_never_leaks_secrets(self):
        status, body = self.call("/api/readiness/check?app=demo", "POST", {})        # RDY-B: a check is asked for
        self.assertEqual(status, 200)
        self.assertNotIn("a@b.c", json.dumps(body))
        ids = {c["id"]: c["status"] for c in body["checks"]}
        self.assertEqual(ids["ollama"], "FAIL")
        self.assertEqual(ids["url"], "OK")
        self.assertEqual(ids["identity:buyer"], "WARN")      # no session yet
        groups = {c["id"]: c["group"] for c in body["checks"]}
        self.assertEqual((groups["ollama"], groups["config"], groups["url"], groups["framework"]),
                         ("build", "build", "run", "run"))
        self.assertEqual(body["status"], body["groups"]["run"]["status"], "only Ready to run sets the status")

    def test_rdy_b_opening_shows_the_last_result_and_only_check_again_looks(self):
        calls = []
        probe = readiness_mod.http_probe
        readiness_mod.http_probe = lambda url, timeout=0: calls.append(url) or (200, 0.1, None)
        try:
            events = lambda: [e for e in self.platform.store.rows("events", {"kind": "readiness", "app": "demo"})]
            before = len(events())
            _, first = self.call("/api/readiness?app=demo&env=staging")
            self.assertEqual((first["status"], first["checked_at"], first["checks"], calls), (None, None, [], []),
                             "never checked: opening looks at nothing")
            _, done = self.call("/api/readiness/check?app=demo&env=default", "POST", {})
            self.assertEqual(len(calls), 1)
            _, again = self.call("/api/readiness?app=demo&env=default")
            self.assertEqual((again["checked_at"], again["status"], len(calls)), (done["checked_at"], done["status"], 1),
                             "opening shows the kept result with its time, no new call")
            self.assertEqual(len(events()), before + 1, "the first check is an event")
            self.call("/api/readiness/check?app=demo&env=default", "POST", {})
            self.assertEqual(len(events()), before + 1, "the same status: no event")
            self.assertGreater(self.call("/api/readiness?app=demo&env=default")[1]["checked_at"], done["checked_at"])
            self.assertEqual(self.call("/api/readiness/check?env=default", "POST", {})[0], 400, "no application")
        finally:
            readiness_mod.http_probe = probe

    def test_config_form_masks_secrets(self):
        status, body = self.call("/api/apps/demo/config")
        self.assertNotIn("hunter22", json.dumps(body))

    def test_job_round_trip(self):
        status, body = self.call("/api/build", "POST", {"tests": ["t1"]})
        self.assertEqual(status, 200)
        job_id = body["jobs"][0]
        end = time.time() + 30
        job = None
        while time.time() < end:
            job = self.call(f"/api/jobs/{job_id}")[1]
            # the summary is written by the finish hook, just after the status
            if job["status"] not in ("QUEUED", "RUNNING") and job.get("summary"):
                break
            time.sleep(0.2)
        self.assertEqual(job["status"], "DONE")               # the stub orchestrator prints and exits
        log = self.call(f"/api/jobs/{job_id}/log")[1]
        self.assertIn("orchestrator stub", log["text"])
        self.assertIn("note", job["summary"])                  # stub wrote no run_report.json
        status, body = self.call("/api/build", "POST", {"tests": ["missing"]})
        self.assertEqual(status, 400)

    def test_build_ending_at_run_queues_a_run_after_it(self):
        status, body = self.call("/api/build", "POST", {"tests": ["t1"], "mode": "dry"})
        self.assertEqual(status, 200)
        (build_id,) = body["jobs"]           # NEW-176: its run is queued when it ends, with the tests it built
        plan = self.platform.store.get_job(build_id)["params"]["follow_up"]
        self.assertEqual((plan["job"], plan["tests"], plan["req"]["mode"]), ("pipeline", ["t1"], "dry"))
        for _ in range(100):
            build = self.call(f"/api/jobs/{build_id}")[1]
            if build["status"] not in ("QUEUED", "RUNNING") and build["params"]["follow_up"].get("decided"):
                break
            time.sleep(0.2)
        # the stub orchestrator builds no test: nothing to run, and the build's page says so
        self.assertIn("no test", build["params"]["follow_up"]["note"])
        self.assertEqual(build["then"], [])
        status, body = self.call("/api/build", "POST", {"tests": ["t1"], "end_at": "publish"})
        self.assertEqual(len(body["jobs"]), 1, "ending at publish runs nothing")
        self.assertEqual(self.call(f"/api/jobs/{body['jobs'][0]}")[1]["then"], [])

    def test_the_run_after_a_build_takes_the_build_forms_deny_actions_choice(self):
        # As on the Run form: unticked, the discovery rounds repeat a step the deny actions name (a confirm, a send)
        commands = {}
        for deny in (None, False):
            body = {"tests": ["t1"], "mode": "live", "discover": 2, **({} if deny is None else {"discover_deny": deny})}
            status, out = self.call("/api/build", "POST", body)
            self.assertEqual(status, 200, out)
            commands[deny] = self.call(f"/api/jobs/{out['jobs'][1]}")[1]["command"]   # with rounds: right after the build
        self.assertIn("--discover", commands[None])
        self.assertNotIn("--discover-allow-denied", commands[None], "not unticked: the rounds respect them")
        self.assertIn("--discover-allow-denied", commands[False])


class TemporaryRepositorySource(unittest.TestCase):
    def test_the_test_case_list_answers_in_the_temporary_repository(self):
        """NEW-243: the list imports the API cases module, which needs script_support/api/api_support.py; a missing
        file there was only a log line."""
        with helpers.temp_repo() as paths:
            p = Platform(paths, start_threads=False)
            try:
                router = Router()
                register_routes(router, p)
                server = make_server(router, helpers.PLATFORM / "ui", port=0)
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    url = f"http://127.0.0.1:{server.server_address[1]}/api/testcases"
                    self.assertEqual(urllib.request.urlopen(url, timeout=30).status, 200)
                finally:
                    server.shutdown()
                    server.server_close()
            finally:
                p.close()

    def test_every_real_pipeline_file_is_in_the_temporary_source_folder_unless_the_test_stubs_it(self):
        """NEW-88: a pipeline file added to agent/src later is found by the portal's loaders in a test's temporary
        repository (api_app_settings.py was not, and the environments list answered 500)."""
        from pathlib import Path
        real = Path(helpers.__file__).resolve().parents[2] / "src"
        with helpers.temp_repo() as paths:
            for found in real.glob("*.py"):
                self.assertTrue((paths.src / found.name).is_file(), found.name)
            for found in real.glob("*/**/*"):      # NEW-243: the sub-folders too (the API cases import script_support/api)
                if found.is_file() and "__pycache__" not in found.parts and "node_modules" not in found.parts:
                    self.assertTrue((paths.src / found.relative_to(real)).is_file(), str(found.relative_to(real)))
            self.assertLess((paths.src / "local_Agent.py").stat().st_size, (real / "local_Agent.py").stat().st_size, "a stub stays a stub")


if __name__ == "__main__":
    unittest.main()
