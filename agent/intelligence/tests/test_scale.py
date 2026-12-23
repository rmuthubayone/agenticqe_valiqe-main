"""
Load and scale (TST-06): the portal with many test cases, a long history and many people at once, on a
throwaway repository and server. Each test prints what it measured (seconds, requests a second), so a run
is also a small benchmark; the limits are generous, to catch work that grows out of hand, not to time a
machine.

Sizes grow with QEIP_SCALE (default 1: about 1,000 test cases, 60,000 step rows, 16 people x 20 requests;
QEIP_SCALE=5 for a heavier run).

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_scale.py -v
"""

import json
import os
import statistics
import threading
import time
import unittest
import urllib.error
import urllib.request

import helpers
from qeip import readiness as readiness_mod
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server
from test_testcases import with_pipeline_code

SCALE = max(1, int(os.environ.get("QEIP_SCALE", "1") or 1))
TESTS = 1000 * SCALE
JOBS = 300 * SCALE
STEPS_PER_TEST = 10
STEP_ROWS = 60000 * SCALE
PEOPLE = 16
REQUESTS_EACH = 20 * SCALE


def report(name, **figures):
    shown = ", ".join(f"{k}={v:.3f}" if isinstance(v, float) else f"{k}={v}" for k, v in figures.items())
    print(f"\n  [scale x{SCALE}] {name}: {shown}")


class ScaleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = paths = cls._repo.__enter__()
        with_pipeline_code(paths)
        helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
        cls.seeded = len(list(paths.tests_dir.glob("*/*.json")) + list(paths.tests_dir.glob("*.json")))
        start = time.perf_counter()
        for n in range(TESTS):
            group = paths.tests_dir / f"group_{n % 20:02d}"
            group.mkdir(parents=True, exist_ok=True)
            (group / f"case_{n:05d}.json").write_text(json.dumps({
                "objective": f"Check order {n} on https://demo.example.com/",
                "steps": [{"step": i + 1, "action": f"Click Save {i}"} for i in range(STEPS_PER_TEST)]}),
                encoding="utf-8")
        cls.made_s = time.perf_counter() - start
        cls.platform = Platform(paths, start_threads=False)
        store = cls.platform.store
        cls.job_ids = []
        for j in range(JOBS):
            cls.job_ids.append(store.create_job("build", app="demo", title=f"Build {j}", command=["x"],
                                                params={"tests": "all"}))
        per_job = max(1, STEP_ROWS // JOBS)
        start = time.perf_counter()
        for j, job in enumerate(cls.job_ids):
            rows = [{"job_id": job, "test": f"case_{(j * 7 + i // STEPS_PER_TEST) % TESTS:05d}",
                     "step_no": i % STEPS_PER_TEST + 1, "step_text": "Click Save", "action": "CLICK",
                     "locate": "button:Save", "keyword": "Click", "result": "PASS" if i % 9 else "FAIL",
                     "message": ""} for i in range(per_job)]
            store.add_rows("step_outcomes", rows)
        cls.history_s = time.perf_counter() - start
        router = Router()
        register_routes(router, cls.platform)
        cls.server = make_server(router, paths.ui, port=0)
        cls.platform.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.platform.port}"
        cls._probe, cls._ollama = readiness_mod.http_probe, readiness_mod.ollama_status
        readiness_mod.http_probe = lambda url, timeout=0: (200, 0.1, None)
        readiness_mod.ollama_status = lambda url: {"base": "http://localhost:11434", "reachable": False,
                                                   "installed": [], "running": [], "error": "offline (test)"}
        report("setup", test_cases=TESTS, files_s=cls.made_s, step_rows=per_job * JOBS, history_s=cls.history_s)

    @classmethod
    def tearDownClass(cls):
        readiness_mod.http_probe, readiness_mod.ollama_status = cls._probe, cls._ollama
        cls.server.shutdown()
        cls.server.server_close()
        cls.platform.close()
        cls._repo.__exit__(None, None, None)

    def get(self, path):
        req = urllib.request.Request(self.base + path, headers={"X-Requested-With": "test"})
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            with exc:
                exc.read()
                status = exc.code
        return status, time.perf_counter() - start

    # ---------------- many test cases ----------------

    def test_thousands_of_test_cases_are_listed_once_then_from_the_cache(self):
        commands = self.platform.commands
        commands.__dict__.pop("_listed", None)
        start = time.perf_counter()
        first = commands.test_cases()
        cold = time.perf_counter() - start
        start = time.perf_counter()
        again = commands.test_cases()
        warm = time.perf_counter() - start
        report("test case list", tests=len(first), cold_s=cold, warm_s=warm)
        self.assertEqual(len(first), TESTS + self.seeded)
        self.assertEqual(len(again), len(first))
        self.assertLess(cold, 30.0 * SCALE, "listing grows out of hand")
        self.assertLess(warm, max(1.0, cold / 3), "the second list comes from the cache (ARC-07)")

    def test_the_test_case_screen_answers_with_thousands_of_tests(self):
        self.get("/api/testcases")                       # warm the cache, as a person reopening the screen does
        times = [self.get("/api/testcases")[1] for _ in range(3)]
        status, _ = self.get("/api/testcases")
        report("GET /api/testcases", tests=TESTS, median_s=statistics.median(times), max_s=max(times))
        self.assertEqual(status, 200)
        self.assertLess(statistics.median(times), 10.0 * SCALE)

    # ---------------- a long history ----------------

    def test_a_builds_steps_are_read_quickly_from_a_long_history(self):
        job = self.job_ids[len(self.job_ids) // 2]
        times = []
        for _ in range(5):
            status, seconds = self.get(f"/api/jobs/{job}/steps")
            self.assertEqual(status, 200)
            times.append(seconds)
        status, list_s = self.get("/api/jobs?limit=200")
        report("job steps from history", step_rows=STEP_ROWS, median_s=statistics.median(times), jobs_list_s=list_s)
        self.assertEqual(status, 200)
        self.assertLess(statistics.median(times), 2.0, "a build's steps are found by index, not by a full scan")

    # ---------------- many people at once ----------------

    def test_many_people_at_once_while_results_are_written(self):
        # BUG-49: the test case list keeps each test's summary with its file's modified time and finds the
        # published suites once per request, so 16 people at once do not wait behind each other.
        paths = ["/api/jobs?limit=50", "/api/testcases", "/api/context", f"/api/jobs/{self.job_ids[0]}/steps",
                 "/api/apps"]
        times, failures, lock = [], [], threading.Lock()
        stop = threading.Event()
        written = [0]

        def person(n):
            for i in range(REQUESTS_EACH):
                status, seconds = self.get(paths[(n + i) % len(paths)])
                with lock:
                    times.append(seconds)
                    if status >= 500 or status == 0:
                        failures.append((paths[(n + i) % len(paths)], status))

        def writer():                                   # a run's results arriving meanwhile
            job = self.job_ids[-1]
            while not stop.is_set():
                self.platform.store.add_rows("step_outcomes", [{"job_id": job, "test": "case_00000", "step_no": 1,
                                                                "result": "PASS"}] * 20)
                written[0] += 20
                time.sleep(0.01)

        writing = threading.Thread(target=writer)
        writing.start()
        start = time.perf_counter()
        people = [threading.Thread(target=person, args=(n,)) for n in range(PEOPLE)]
        for t in people:
            t.start()
        for t in people:
            t.join(timeout=600)
        wall = time.perf_counter() - start
        stop.set()
        writing.join()
        times.sort()
        p95 = times[int(len(times) * 0.95) - 1]
        report("many people", people=PEOPLE, requests=len(times), per_second=len(times) / wall,
               median_s=statistics.median(times), p95_s=p95, rows_written=written[0])
        self.assertEqual(failures, [])
        self.assertEqual(len(times), PEOPLE * REQUESTS_EACH)
        self.assertGreater(written[0], 0, "writes went on while people read (ARC-08)")
        self.assertLess(p95, 15.0, "no request waits behind the others for long")

    # ---------------- a long queue ----------------

    def test_a_long_queue_is_listed_quickly(self):
        """With one job at a time on the server (ARC-02) work waits in the queue: hundreds of waiting jobs are
        listed (the job tray asks every few seconds) without slowing down."""
        store = self.platform.store
        queued = [store.create_job("run", app="demo", title=f"Run {n}", command=["x"], params={"tests": "all"})
                  for n in range(200 * SCALE)]
        start = time.perf_counter()
        active = store.active_jobs()
        active_s = time.perf_counter() - start
        status, tray_s = self.get("/api/jobs?status=queued&limit=50")
        report("long queue", queued=len(queued), active_jobs_s=active_s, tray_s=tray_s)
        self.assertGreaterEqual(len(active), len(queued))
        ids = [j["id"] for j in active]
        self.assertEqual([i for i in ids if i in set(queued)], queued, "oldest first")
        self.assertEqual(status, 200)
        self.assertLess(active_s, 2.0)


if __name__ == "__main__":
    unittest.main()
