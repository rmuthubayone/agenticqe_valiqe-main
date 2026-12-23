r"""
When a job ends, in a real browser: NEW-110 - its result card is drawn with its results in, without a refresh
(also when the loaders that read them are slow), and NEW-116 - the notice of its end goes by itself, after 5 s
(7 s for a job that failed or was stopped), waits while the pointer is over it or the keyboard focus is in it, and its
links and close button work before it goes. Skipped when Playwright (with Chromium) is not installed.

Run (repo root):
    .venv\Scripts\python.exe -m unittest discover -s agent\intelligence\tests -p test_job_end_flows.py -v
"""

import threading
import time
import unittest

import helpers
from test_page_scans import make_repo
import test_ui_flows
from test_ui_flows import _BrowserCase, expect, sync_playwright

NOTICE = "#jobNotices .jobnotice"


def setUpModule():
    test_ui_flows.setUpModule()          # the one browser of these tests (test_ui_flows keeps it)


def tearDownModule():
    test_ui_flows.tearDownModule()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class ResultsWithTheEnd(_BrowserCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        cls.start_server()
        cls.release = threading.Event()
        cls.loaded = threading.Event()

        def slow_loader(job):
            if job.get("title") != "Slow results":
                return
            cls.loaded.set()
            cls.release.wait(30)
            cls.p.store.update_job(job["id"], summary={"note": "RESULTS-ARE-IN"})

        cls.p.runner.add_finish_hook("run", slow_loader)     # after the platform's own loaders

    def test_new110_the_result_card_shows_when_the_results_are_in_without_a_refresh(self):
        store = self.p.store
        job = store.create_job("run", app="demo", title="Slow results", command=["x"], params={"tests": "all"})
        store.update_job(job, status="RUNNING", started_at=time.time() - 5)
        self.open(f"#/exec/runs/{job}")
        page = self.page

        def end():
            store.update_job(job, status="DONE", ended_at=time.time(), exit_code=0)
            self.p.runner._finish(job)                       # the loaders run now, one of them slowly

        thread = threading.Thread(target=end)
        thread.start()
        try:
            self.assertTrue(self.loaded.wait(15), "the loaders started")
            self.assertTrue(self.p.runner.finishing(job), "ended, results not in yet")
            self.assertTrue(self.p.store.get_job(job)["status"] == "DONE")
            page.wait_for_timeout(2500)                      # the page looks again while they run
            self.assertNotIn("No results were ingested", page.locator("#page").inner_text(),
                             "no card is drawn from an empty summary")
        finally:
            self.release.set()
            thread.join(30)
        expect(page.locator("#page")).to_contain_text("RESULTS-ARE-IN", timeout=15000)
        self.assertFalse(self.p.runner.finishing(job))
        self.no_script_errors()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class NoticeGoesByItself(_BrowserCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        cls.start_server()

    def setUp(self):
        super().setUp()
        self.page.clock.install()                            # the notice's seconds are the page's own clock
        self.open("#/cc/activity")

    def tell(self, job_id="j1", status="DONE"):
        self.page.evaluate("""([id, status]) => document.dispatchEvent(new CustomEvent('qeip:live-jobs', { detail: {
            moved: true, active: [], ended: [{ id, status, kind: 'build', title: 'Nightly build', mine: true }] } }))""",
                           [job_id, status])
        expect(self.page.locator(NOTICE)).to_have_count(1)

    def count(self):
        return self.page.locator(NOTICE).count()

    def test_a_notice_of_a_job_that_finished_well_goes_after_5_seconds(self):
        self.tell(status="DONE")
        self.page.clock.fast_forward(4900)
        self.assertEqual(self.count(), 1, "still there just before 5 s")
        self.page.clock.fast_forward(200)
        self.assertEqual(self.count(), 0)
        self.no_script_errors()

    def test_a_notice_of_a_job_that_failed_or_was_cancelled_goes_after_7_seconds(self):
        for status in ("FAILED", "CANCELLED"):
            self.tell(job_id=f"j-{status}", status=status)
            self.page.clock.fast_forward(6900)
            self.assertEqual(self.count(), 1, f"{status}: still there just before 7 s")
            self.page.clock.fast_forward(200)
            self.assertEqual(self.count(), 0, status)
        self.no_script_errors()

    def test_the_time_stands_still_while_the_pointer_is_over_it_and_goes_on_when_it_leaves(self):
        self.tell()
        self.page.clock.fast_forward(3000)
        self.page.hover(NOTICE)
        self.page.clock.fast_forward(20000)
        self.assertEqual(self.count(), 1, "held while hovered")
        self.page.mouse.move(2, 2)
        self.page.clock.fast_forward(1000)
        self.assertEqual(self.count(), 1, "what was left (about 2 s: the page's clock also runs by itself) goes on")
        self.page.clock.fast_forward(1500)
        self.assertEqual(self.count(), 0)

    def test_new146_a_notice_that_appears_under_a_pointer_that_does_not_move_is_held(self):
        self.tell(job_id="first")
        box = self.page.locator(NOTICE).bounding_box()
        self.page.clock.fast_forward(6000)
        self.assertEqual(self.count(), 0)
        self.page.mouse.move(box["x"] + 8, box["y"] + box["height"] / 2)      # the pointer rests where the next one comes
        self.tell(job_id="second")
        self.page.clock.run_for(20000)                       # the pointer has not moved since
        self.assertEqual(self.count(), 1, "held while the pointer is over it, though it never moved")
        self.page.mouse.move(2, 2)
        self.page.clock.run_for(5000)
        self.assertEqual(self.count(), 0, "goes once the pointer has left")
        self.no_script_errors()

    def test_the_time_stands_still_while_the_keyboard_focus_is_inside_it(self):
        self.tell()
        self.page.focus(f"{NOTICE} a")
        self.page.clock.fast_forward(20000)
        self.assertEqual(self.count(), 1, "held while focused")
        self.page.evaluate("document.activeElement.blur()")
        self.page.clock.fast_forward(5200)
        self.assertEqual(self.count(), 0, "goes once the focus has left")

    def test_its_link_and_close_button_work_before_it_goes(self):
        self.tell(job_id="j1")
        self.page.click(f"{NOTICE} a")
        self.assertEqual(self.page.evaluate("location.hash"), "#/build/builds/j1")
        self.assertEqual(self.count(), 0, "opening the job closes its notice")
        self.tell(job_id="j2")
        self.page.click(f"{NOTICE} .toast-x")
        self.assertEqual(self.count(), 0, "the x closes it at once")
        self.page.clock.fast_forward(10000)
        self.no_script_errors()

    def test_every_message_that_goes_by_itself_uses_the_one_timing(self):
        self.page.evaluate("import('/js/ui.js').then((m) => m.toast('Saved', 'ok'))")
        expect(self.page.locator("#toasts .toast")).to_have_count(1)
        self.page.clock.fast_forward(4900)
        self.assertEqual(self.page.locator("#toasts .toast").count(), 1)
        self.page.clock.fast_forward(200)
        self.assertEqual(self.page.locator("#toasts .toast").count(), 0, "5 s, as a notice of a job that went well")
        source = (helpers.PLATFORM / "ui" / "js" / "jobnotice.js").read_text(encoding="utf-8")
        self.assertNotIn("setTimeout", source, "the notice code has no timer of its own")


if __name__ == "__main__":
    unittest.main()
