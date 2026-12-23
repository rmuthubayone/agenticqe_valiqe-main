"""
Service health (GAP-104): /api/health stays the open "up" status; /api/health/detail (platform administrators)
checks the database, job runner, scheduler, disk, clean-up and local model, with no secret in the answer.

Run (agent/intelligence/tests):
    python -m unittest test_service_health -v
"""

import json
import threading
import time
import unittest
from collections import namedtuple
from unittest import mock

import helpers  # noqa: F401
from test_identity import Server

NO_MODEL = {"base": "http://127.0.0.1:1", "reachable": False, "installed": [], "running": [], "error": "refused"}
Usage = namedtuple("Usage", "total used free")


class ServiceHealthTests(Server):
    def detail(self, cookie="admin"):
        cookie = self.admin if cookie == "admin" else cookie
        with mock.patch("qeip.service_health.ollama_status", lambda url: NO_MODEL):
            return self.call("/api/health/detail", cookie=cookie)

    def test_the_open_status_is_minimal_and_the_detail_needs_an_administrator(self):
        status, body, _ = self.call("/api/health")
        self.assertEqual((status, body["status"]), (200, "up"))
        self.assertEqual(set(body), {"ok", "status", "time", "checks"}, "nothing else without signing in")
        self.assertTrue(set(body["checks"].values()) <= {"OK", "FAIL"}, "ids and OK/FAIL only (GAP-21)")
        self.assertIn(self.call("/api/health/detail")[0], (401, 403), "not signed in")
        self.call("/api/users", "POST", {"name": "bob", "password": "another long secret 2"}, cookie=self.admin)
        status, _, cookie = self.call("/api/login", "POST", {"name": "bob", "password": "another long secret 2"})
        self.assertEqual(status, 200)
        self.assertEqual(self.detail(cookie.split(";")[0])[0], 403, "a person who is not a platform administrator")

    def test_the_open_check_probes_at_most_once_per_interval(self):
        """GAP-21: a caller who is not signed in cannot make the portal write a file on every call."""
        from qeip import service_health
        service_health._public.clear()
        writes = []
        real = service_health.Path.write_text

        def counted(path, *a, **k):
            writes.append(path.name)
            return real(path, *a, **k)
        with mock.patch.object(service_health.Path, "write_text", counted):
            for _ in range(5):
                self.assertEqual(self.call("/api/health")[0], 200)
            self.assertEqual(len(writes), 1, writes)
            service_health._public[str(self.paths.data)] = (service_health._public[str(self.paths.data)][0] - 11,
                                                            service_health._public[str(self.paths.data)][1])
            self.call("/api/health")
            self.assertEqual(len(writes), 2, "after the interval the probe runs again")

    def test_two_checks_at_once_never_give_a_false_down(self):
        """GAP-21: each probe file has its own name, so one call removing its file cannot fail the other."""
        from qeip import service_health
        names = []
        real = service_health.Path.write_text
        gate = threading.Barrier(2)

        def slow(path, *a, **k):
            names.append(path.name)
            out = real(path, *a, **k)
            try:
                gate.wait(timeout=2)                # both calls have written before either removes
            except threading.BrokenBarrierError:
                pass
            return out
        results = []
        with mock.patch.object(service_health.Path, "write_text", slow):
            def run():
                results.append(service_health._data_folder(self.p)["status"])
            threads = [threading.Thread(target=run) for _ in range(2)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(results, ["OK", "OK"])
        self.assertEqual(len(set(names)), 2, names)

    def test_the_detail_reports_each_part_and_a_missing_model_is_a_warning(self):
        status, body, _ = self.detail()
        self.assertEqual(status, 200, body)
        checks = {c["id"]: c for c in body["checks"]}
        self.assertEqual(set(checks), {"database", "data", "schema", "runner", "scheduler", "disk", "housekeeping", "model", "claude",
                                "paths", "location"})
        self.assertEqual(checks["database"]["status"], "OK")
        self.assertEqual(checks["scheduler"]["status"], "SKIP", "the tests start no background threads")
        self.assertEqual(checks["model"]["status"], "WARN")
        self.assertEqual(body["status"], "degraded")
        text = json.dumps(body)
        for secret in ("a long secret 1", str(self.paths.data), "127.0.0.1:1"):
            self.assertNotIn(secret, text, "no password, path or address in the answer")

    def test_the_claude_check_only_looks_and_reports_ok_or_missing(self):    # GAP-104
        from unittest import mock
        found = {"found": True, "use_api_key": False, "api_key_set": False}
        with mock.patch.object(self.p.model_routing, "describe", return_value={"claude": found}):
            checks = {c["id"]: c for c in self.detail()[1]["checks"]}
        self.assertEqual(checks["claude"]["status"], "OK")
        gone = {"found": False, "use_api_key": True, "api_key_set": False}
        with mock.patch.object(self.p.model_routing, "describe", return_value={"claude": gone}):
            status, body, _ = self.detail()
        self.assertEqual({c["id"]: c["status"] for c in body["checks"]}["claude"], "MISSING")
        self.assertEqual(status, 200, "missing is degraded, not down")
        keyed = {"found": False, "use_api_key": True, "api_key_set": True}
        with mock.patch.object(self.p.model_routing, "describe", return_value={"claude": keyed}):
            self.assertEqual({c["id"]: c["status"] for c in self.detail()[1]["checks"]}["claude"], "OK")
        with mock.patch.object(self.p.model_routing, "describe", side_effect=RuntimeError("x")):
            self.assertEqual({c["id"]: c["status"] for c in self.detail()[1]["checks"]}["claude"], "MISSING")

    def test_a_dead_lane_thread_that_cannot_be_started_again_a_dead_scheduler_and_a_full_disk_are_failures_with_503(self):
        self.p.runner._threads["crawl"] = threading.Thread(target=lambda: None)     # never started: not alive
        done = threading.Thread(target=lambda: None)
        done.start()
        done.join()
        self.p.scheduler.thread = done
        with mock.patch("qeip.service_health.shutil.disk_usage", lambda p: Usage(10**12, 10**12, 10**6)), \
                mock.patch.object(self.p.runner, "revive_lanes", side_effect=RuntimeError("can't start new thread")):
            status, body, _ = self.detail()
        self.assertEqual(status, 503)
        states = {c["id"]: c["status"] for c in body["checks"]}
        self.assertEqual((states["runner"], states["scheduler"], states["disk"]), ("FAIL", "FAIL", "FAIL"))
        self.assertEqual(body["status"], "down")
        self.p.runner._threads.pop("crawl")

    def test_the_health_check_starts_a_stopped_lane_thread_again(self):
        """NEW-315: a lane thread that died is noticed and replaced by the health check; its waiting jobs go on."""
        dead = threading.Thread(target=lambda: None)
        dead.start()
        dead.join()
        self.p.runner._threads["crawl"] = dead
        status, body, _ = self.detail()
        runner = {c["id"]: c for c in body["checks"]}["runner"]
        self.assertEqual(runner["status"], "OK", runner)
        self.assertIn("started again: crawl", runner["detail"])
        self.assertIsNot(self.p.runner._threads["crawl"], dead)
        self.assertTrue(self.p.runner._threads["crawl"].is_alive())
        events = [e for e in self.p.store.rows("events") if e["kind"] == "job_lane_restarted"]
        self.assertEqual(len(events), 1, "the restart is told once")

    def test_a_lane_alive_but_stuck_on_an_error_is_a_failure_not_ok(self):
        """NEW-315: a lane thread that keeps retrying an error before its next job is alive, yet its jobs wait."""
        self.p.runner._lane_trouble["check"] = (time.time() - 40, "RuntimeError: the database connection was lost", 3)
        try:
            status, body, _ = self.detail()
        finally:
            self.p.runner._lane_trouble.pop("check", None)
        runner = {c["id"]: c for c in body["checks"]}["runner"]
        self.assertEqual(runner["status"], "FAIL", runner)
        self.assertIn("lane check cannot go on to its next job", runner["detail"])
        self.assertIn("the database connection was lost", runner["detail"])
        self.assertEqual(status, 503)

    def test_a_broken_database_is_reported_not_raised(self):
        with mock.patch.object(self.p.store, "meta_set", side_effect=OSError("disk I/O error")):
            status, body, _ = self.detail()
        self.assertEqual(status, 503)
        self.assertEqual({c["id"]: c["status"] for c in body["checks"]}["database"], "FAIL")


if __name__ == "__main__":
    unittest.main()
