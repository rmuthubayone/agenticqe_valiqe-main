"""
RUL-11, the portal's half: a generated script carries one comment per step, and a step's build notes (why it is
not automated, warnings, evidence, unverified pre-actions) go to the build report (orchestrator.add_build_notes).
The portal copies them from the report into the step's record and the build page's step table shows them.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_build_notes.py -v
"""

import json
import tempfile
import threading
from pathlib import Path
import unittest

import helpers
from qeip.ingest import step_rows
from test_testcases import with_pipeline_code

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover - the venv has it
    sync_playwright = None


REPORT = {"steps": [
    {"step": 1, "capability": "Open the start page", "status": "LOCATED", "page": "Home"},
    {"step": 2, "capability": "Click Save", "status": "NOT_FOUND", "page": "Form",
     "notes": ["not automated: NOT_FOUND - no element named Save", "near miss: save_draft \"Save draft\" (role)"],
     "not_automated": "NOT_FOUND"},
]}


class StepRowNotesTests(unittest.TestCase):
    def test_a_steps_build_notes_are_kept_in_its_record(self):
        rows = step_rows("job-1", "t1", REPORT, {"steps": []}, "run_report.json")
        by_label = {r["detail"]["label"]: r for r in rows}
        self.assertEqual(by_label["2"]["detail"]["notes"], REPORT["steps"][1]["notes"])
        self.assertEqual(by_label["2"]["detail"]["not_automated"], "NOT_FOUND")

    def test_a_step_without_notes_has_none(self):
        rows = step_rows("job-1", "t1", REPORT, {"steps": []}, "run_report.json")
        detail = rows[0]["detail"]
        self.assertIsNone(detail["notes"])
        self.assertIsNone(detail["not_automated"])
        self.assertIsNone(detail["proposed"])

    def test_a_fix_not_in_the_code_is_kept_apart_from_the_steps_state(self):
        # NEW-122: the step's state is the published code's; the supervisor's unapplied fix is "proposed".
        proposed = {"status": "MATCH", "element": "codeSent", "reason": "the listed element is the one named "
                                                                      "(not in the code: the fix rounds are used)"}
        report = {"steps": [{"step": 15, "capability": "Verify Shown", "status": "NO_MATCH", "proposed": proposed}]}
        row = step_rows("job-1", "t1", report, {"steps": []}, "run_report.json")[0]
        self.assertEqual(row["locate"], "NO_MATCH")
        self.assertEqual(row["detail"]["proposed"], proposed)

    def test_an_unsettled_step_carries_the_element_its_fix_proposed(self):
        # NEW-177: the record keeps what was proposed (record_unapplied) and the step row joins it to the kept element
        from build_supervision import record_unapplied
        report = {}
        record_unapplied(report, "locate", "unsettled", [
            {"step": "3", "problem": "wrong button", "fix": {"type": "choose", "key": "otherEl"}, "unsettled": True},
            {"step": "4", "problem": "none fits", "fix": {"type": "no_match"}, "unsettled": True}])
        self.assertEqual([f["proposed_element"] for f in report["supervisor"]["not_applied"]], ["otherEl", ""])
        # the build report matches them to the steps (the one rule, build_report.add_step_summary); the step row reads them
        import orchestrator  # noqa: F401  (build_report is a part of it: its names are set there)
        import build_report
        with tempfile.TemporaryDirectory() as folder:
            plan = Path(folder) / "step_plan.json"
            plan.write_text(json.dumps({"steps": [
                {"step": 3, "label": "3", "status": "MATCH", "selected_key": "keptEl", "capability": "Click"},
                {"step": 4, "label": "4", "status": "MATCH", "selected_key": "keptEl", "capability": "Click"}]}), encoding="utf-8")
            build_report.add_step_summary(report, plan)
        rows = step_rows("job-1", "t1", report, {"steps": []}, "run_report.json")
        self.assertEqual(rows[0]["detail"]["proposed"]["proposed_elements"], ["otherEl"])
        self.assertEqual(rows[1]["detail"]["proposed"]["proposed_elements"], [""])

    def test_new208_a_report_in_the_old_shape_gets_its_proposed_elements_on_read(self):
        # a build reported before the build report matched them: steps with "proposed" but no "proposed_elements"
        report = {"supervisor": {"not_applied": [
            {"step": "3", "unsettled": True, "proposed_element": "otherEl"},
            {"step": "4", "unsettled": True, "proposed_element": ""},
            {"step": "5", "unsettled": False, "proposed_element": "settledEl"}]},
                  "steps": [{"step": 3, "label": "3", "proposed": {"element": "keptEl", "unsettled": True}},
                            {"step": 4, "label": "4.1", "proposed": {"element": "keptEl", "unsettled": True}},
                            {"step": 5, "label": "5", "proposed": {"element": "keptEl", "unsettled": True}},
                            {"step": 6, "label": "6", "proposed": {"element": "keptEl", "unsettled": True,
                                                                   "proposed_elements": ["kept"]}}]}
        rows = step_rows("job-1", "t1", report, {"steps": []}, "run_report.json")
        self.assertEqual([r["detail"]["proposed"].get("proposed_elements") for r in rows],
                         [["otherEl"], [""], None, ["kept"]], "a settled fix proposes nothing; a given list stays")
        self.assertNotIn("proposed_elements", report["steps"][0]["proposed"], "the stored report is not changed")


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class BuildPageNotesTests(unittest.TestCase):
    """The build page's step table shows a step's notes (the cell's content, as the page makes it)."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        paths = cls._repo.__enter__()
        with_pipeline_code(paths)
        from qeip.api import Platform, register_routes
        from qeip.web import Router, make_server
        cls.p = Platform(paths, start_threads=False)
        router = Router()
        register_routes(router, cls.p)
        cls.server = make_server(router, helpers.PLATFORM / "ui", port=0)
        cls.p.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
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

    def test_the_step_table_shows_not_automated_and_each_note_escaped(self):
        page = self.browser.new_page()
        try:
            page.goto(f"http://127.0.0.1:{self.p.port}/")
            page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
            cells = page.evaluate("""(details) => import('/js/views/jobs.js').then((m) => details.map((d) => {
                const box = document.createElement('div');
                box.innerHTML = m.buildNotes(d);
                return {text: box.innerText, lines: box.children.length};
            }))""", [{"notes": ["warning: <b>two</b> buttons named Save"], "not_automated": "NOT_FOUND"}, {},
                     {"proposed": {"status": "MATCH", "element": "codeSent", "reason": "rounds <used>"}},
                     {"proposed": {"status": "NO_MATCH", "element": None, "reason": ""}},
                     {"proposed": {"status": "MATCH", "element": "keptEl", "unsettled": True, "reason": "wrong (undoes)",
                                   "proposed_elements": ["otherEl"]}}])
        finally:
            page.close()
        self.assertEqual(cells[2]["text"], "Proposed, not applied: element codeSent (rounds <used>)")
        self.assertEqual(cells[3]["text"], "Proposed, not applied: no element")
        self.assertEqual(cells[4]["text"], "Proposed, not applied: proposed: element otherEl; kept: element keptEl (wrong (undoes))")
        self.assertEqual(cells[0]["lines"], 2)
        self.assertIn("Not automated: NOT_FOUND", cells[0]["text"])
        self.assertIn("warning: <b>two</b> buttons named Save", cells[0]["text"], "a note is text, never markup")
        self.assertEqual(cells[1]["text"], "—")


if __name__ == "__main__":
    unittest.main()
