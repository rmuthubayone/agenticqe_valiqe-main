"""
Requests first (NEW-198): the portal's background work (the element catalog read ahead after a start, a crawl's graph,
health index and step words made ahead) gives way while a request is answered. Beside one busy background thread,
every file read of a request waited for it: the map's first load after a restart took 47-94 s instead of 1-2 s.

Run (from agent/intelligence/tests):
    ..\\..\\..\\.venv\\Scripts\\python.exe -m unittest test_requests_first -v
"""

import http.client
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers
from qeip import requests_first
from qeip.web import Router, Stream, make_server

MARK = {"X-Requested-With": "test"}


def wait_for(check, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return check()


class GiveWayTests(unittest.TestCase):
    def test_background_work_waits_while_a_request_is_answered_and_goes_on_after(self):
        done = threading.Event()

        def background():
            requests_first.give_way()
            done.set()

        with requests_first.answering():
            worker = threading.Thread(target=background, daemon=True)
            worker.start()
            self.assertFalse(done.wait(0.4), "background work went on while a request was being answered")
        self.assertTrue(done.wait(5), "background work goes on once no request is being answered")

    def test_a_request_never_waits_for_itself_and_the_wait_is_bounded(self):
        with requests_first.answering():
            started = time.perf_counter()
            self.assertEqual(requests_first.give_way(), 0.0)          # this thread is the request
            self.assertLess(time.perf_counter() - started, 0.1)
        waited = []
        with requests_first.answering():
            worker = threading.Thread(target=lambda: waited.append(requests_first.give_way(max_wait=0.3)), daemon=True)
            worker.start()
            worker.join(5)
        self.assertTrue(waited and 0.25 <= waited[0] < 3, f"a portal never idle still lets background work on: {waited}")
        self.assertEqual(requests_first.answering_now(), 0)

    def test_the_catalog_warm_up_reads_no_page_while_a_request_is_answered(self):
        from qeip.elements import Elements
        with helpers.temp_repo() as paths:
            root = paths.crawl_out / "shop"
            for n in range(5):
                helpers.write(root / f"p{n}" / "states.json", [{"state_id": f"s{n}", "n": 1}])
                helpers.write(root / f"p{n}" / "crawl_report.json", {"page": f"p{n}"})
            elements = Elements(paths, None, None, None)
            read = []
            real = Elements._page_items

            def counting(self_, folder):
                read.append(Path(folder).name)
                return real(self_, folder)

            with mock.patch.object(Elements, "_page_items", counting), \
                    mock.patch.object(Elements, "_by_selector", lambda self_: {}):
                with requests_first.answering():
                    warm = threading.Thread(target=elements.warm, args=([root],), daemon=True)
                    warm.start()
                    time.sleep(0.5)
                    self.assertEqual(read, [], "the warm-up read pages while a request was being answered")
                warm.join(10)
            self.assertEqual(read, [f"p{n}" for n in range(5)])


class BudgetTests(unittest.TestCase):
    """NEW-218: under constant requests a background loop still finishes within a bound, and a request is answered beside it."""

    def test_a_way_waits_within_its_total_whatever_the_request_load(self):
        way = requests_first.Way(total=0.6, each=0.2)
        out = []

        def loop():
            started = time.perf_counter()
            for _ in range(200):
                way()
            out.append(time.perf_counter() - started)

        with requests_first.answering():               # a request that never ends
            worker = threading.Thread(target=loop, daemon=True)
            worker.start()
            worker.join(10)
        self.assertTrue(out, "the loop never finished under constant requests")
        self.assertLess(out[0], 3.0)
        self.assertGreaterEqual(out[0], 0.5)

    def test_each_background_loop_finishes_under_constant_requests_and_a_request_is_answered_beside_it(self):
        from qeip.housekeeping import Housekeeping
        from qeip.tasks import Tasks
        stop = threading.Event()
        answered = []

        def requests():                               # constant requests: one is always open
            while not stop.is_set():
                with requests_first.answering():
                    time.sleep(0.01)

        def one_request():                            # a request's own work is never held back by a loop
            started = time.perf_counter()
            with requests_first.answering():
                requests_first.give_way()
            answered.append(time.perf_counter() - started)

        with mock.patch.object(requests_first, "TOTAL_WAIT_S", 0.5), mock.patch.object(requests_first, "MAX_WAIT_S", 0.1):
            threading.Thread(target=requests, daemon=True).start()
            try:
                with helpers.temp_repo() as paths:
                    # the clean-up: 60 old files, each one a turn
                    folder = Path(paths.data) / "aged"
                    folder.mkdir(parents=True, exist_ok=True)
                    for n in range(60):
                        (folder / f"x{n}.log").write_text("x")
                    hk = Housekeeping(paths, mock.MagicMock(), mock.MagicMock())
                    hk._way = requests_first.Way()
                    report = {"removed": {}, "freed": 0, "errors": []}
                    started = time.perf_counter()
                    hk._aged_files(folder, 0, time.time() + 100, "logs", report)
                    self.assertEqual(report["removed"]["logs"], 60)
                    self.assertLess(time.perf_counter() - started, 5.0, "the clean-up was held back by constant requests")
                    one_request()
                    # the tasks (PDF): ten tasks queued, each one's start gives way within its own budget
                    tasks = Tasks()
                    tasks.define("pdf", workers=1, queue=20)
                    ran = []
                    for n in range(10):
                        tasks.submit("pdf", lambda n=n: ran.append(n) or {}, label="t")
                    started = time.perf_counter()
                    self.assertTrue(wait_for(lambda: len(ran) == 10, 20), f"tasks held back: {ran}")
                    self.assertLess(time.perf_counter() - started, 15.0)
                    tasks.close()
                    one_request()
            finally:
                stop.set()
        self.assertEqual(len(answered), 2)
        self.assertTrue(all(t < 0.5 for t in answered), answered)

    def _runner(self, tmp):
        import sys
        from qeip.jobs import JobRunner
        from qeip.store import Store
        store = Store(Path(tmp) / "db.sqlite")
        runner = JobRunner(store, Path(tmp) / "logs")
        quick = [sys.executable, "-c", "print(1)"]
        return store, runner, quick

    def test_a_lane_starts_no_job_and_runs_no_next_finish_hook_while_a_request_is_answered(self):
        with (tempfile.TemporaryDirectory() as tmp,
              mock.patch.object(requests_first, "MAX_WAIT_S", 3.0), mock.patch.object(requests_first, "TOTAL_WAIT_S", 10.0)):
            store, runner, quick = self._runner(tmp)
            ran, held = [], threading.Event()

            def first(job):                         # a request comes in while the job's results are being loaded
                ran.append(("first", time.perf_counter()))

                def request():
                    with requests_first.answering():
                        held.set()
                        time.sleep(0.6)
                threading.Thread(target=request, daemon=True).start()
                held.wait(5)

            runner.add_finish_hook("check", first)
            runner.add_finish_hook("check", lambda job: ran.append(("second", time.perf_counter())))
            try:
                with requests_first.answering():    # between jobs: the lane does not start one
                    job = runner.submit("check", quick, cwd=tmp)
                    time.sleep(0.6)
                    self.assertEqual(store.get_job(job)["status"], "QUEUED", "a job started while a request was answered")
                self.assertTrue(wait_for(lambda: len(ran) == 2, 15), ran)
                self.assertEqual([r[0] for r in ran], ["first", "second"])
                self.assertGreaterEqual(ran[1][1] - ran[0][1], 0.4, "the next finish hook ran while a request was answered")
            finally:
                runner.stop()
                store.close()

    def test_jobs_go_on_under_constant_requests_and_a_request_is_answered_beside_a_busy_lane(self):
        stop = threading.Event()
        answered = []

        def requests():
            while not stop.is_set():
                with requests_first.answering():
                    time.sleep(0.01)

        with (tempfile.TemporaryDirectory() as tmp,
              mock.patch.object(requests_first, "MAX_WAIT_S", 0.1), mock.patch.object(requests_first, "TOTAL_WAIT_S", 0.5)):
            store, runner, quick = self._runner(tmp)
            loaded = []
            for n in range(3):                      # three loaders per job, each one a turn
                runner.add_finish_hook("check", lambda job, n=n: loaded.append((job["id"], n)))
            threading.Thread(target=requests, daemon=True).start()
            try:
                started = time.perf_counter()
                jobs = [runner.submit("check", quick, cwd=tmp) for _ in range(4)]
                started_request = time.perf_counter()
                with requests_first.answering():    # a request's own work is never held back by the lane
                    requests_first.give_way()
                answered.append(time.perf_counter() - started_request)
                self.assertTrue(wait_for(lambda: len(loaded) == 12, 30), f"jobs held back: {loaded}")
                self.assertLess(time.perf_counter() - started, 25.0)
                self.assertTrue(all(store.get_job(j)["status"] == "DONE" for j in jobs))
            finally:
                stop.set()
                runner.stop()
                store.close()
        self.assertTrue(answered and answered[0] < 0.5, answered)

    def test_the_scheduler_check_and_every_background_build_use_the_one_helper(self):
        import re
        base = Path(requests_first.__file__).parent
        for name in ("scheduler", "tasks", "housekeeping", "crawl_graphs", "crawl_health", "elements", "step_words",
                     "jobs"):
            text = (base / f"{name}.py").read_text(encoding="utf-8")
            self.assertIn("requests_first import Way", text, name)
            self.assertNotRegex(text, r"\bgive_way\(", f"{name} waits on its own")


class ServerTests(unittest.TestCase):
    """web.py counts each request while it is answered; a stream kept open (the live events) is not counted."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        helpers.write(Path(self.tmp.name) / "index.html", "<!doctype html><title>t</title>")
        router = helpers.limited(Router())
        router.add("GET", "/api/count", lambda req: {"open": requests_first.answering_now()})
        self.streaming = []

        def chunks():
            self.streaming.append(requests_first.answering_now())
            yield "data: one\n\n"

        router.add("GET", "/api/stream", lambda req: Stream(chunks()))
        self.server = make_server(router, self.tmp.name, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path, headers=MARK)
        body = conn.getresponse().read()
        conn.close()
        return body

    def test_a_request_is_counted_while_answered_and_a_stream_is_not(self):
        self.assertIn(b'"open": 1', self.get("/api/count"))
        self.get("/api/stream")
        self.assertEqual(self.streaming, [0])
        self.assertTrue(wait_for(lambda: requests_first.answering_now() == 0))


if __name__ == "__main__":
    unittest.main()
