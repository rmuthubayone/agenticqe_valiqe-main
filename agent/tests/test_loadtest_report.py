"""The load test's report maths (agent/loadtest/report.py) and its step list."""

import unittest

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "intelligence"))
from agent.loadtest import report
from agent.loadtest.run_loadtest import parse_steps


class ReportMathsTests(unittest.TestCase):
    def test_percentiles_interpolate(self):
        self.assertEqual(report.percentile([10, 20, 30, 40, 50], 50), 30)
        self.assertEqual(report.percentile([1, 2, 3, 4], 50), 2.5)
        self.assertAlmostEqual(report.percentile(list(range(1, 101)), 95), 95.05)
        self.assertEqual(report.percentile([7], 95), 7)
        self.assertIsNone(report.percentile([], 50))

    def test_a_step_counts_errors_and_splits_screens(self):
        reqs = [{"screen": "/a", "ms": 10, "ok": True}, {"screen": "/a", "ms": 30, "ok": True},
                {"screen": "/b", "ms": 100, "ok": False}, {"screen": "/b", "ms": 20, "ok": True}]
        samples = [{"rss_mb": 100, "cpu_pct": 10}, {"rss_mb": 140, "cpu_pct": 30}]
        step = report.summarize_step(2, 1, 5.04, reqs, samples)
        self.assertEqual((step["requests"], step["errors"], step["error_rate"]), (4, 1, 0.25))
        self.assertEqual(step["response"]["median_ms"], 25)
        self.assertEqual(step["response"]["max_ms"], 100)
        self.assertEqual(step["screens"]["/a"]["median_ms"], 20)
        self.assertEqual(step["memory_mb"], {"mean": 120, "max": 140})
        self.assertEqual(step["cpu_pct"], {"mean": 20, "max": 30})

    def test_an_empty_step_has_no_numbers_not_a_crash(self):
        step = report.summarize_step(1, 0, 1, [], [])
        self.assertEqual((step["requests"], step["error_rate"], step["response"]["median_ms"]), (0, 0.0, None))
        self.assertIn("| 1 | 0 | 0 | 0 | - | - | - | - / - |", report.markdown({"steps": [step]}))

    def test_markdown_has_a_row_per_step(self):
        step = report.summarize_step(3, 2, 10, [{"screen": "/", "ms": 12, "ok": True}], [{"rss_mb": 50, "cpu_pct": 5}])
        md = report.markdown({"started": "now", "seconds_per_step": 10, "cpu_count": 4, "steps": [step, step]})
        self.assertEqual(md.count("| 3 | 2 | 1 | 0 | 12.0 | 12.0 | 50 | 5.0 / 5 |"), 2)

    def test_steps_are_users_and_jobs(self):
        self.assertEqual(parse_steps("2:1, 4:2,8"), [(2, 1), (4, 2), (8, 0)])


if __name__ == "__main__":
    unittest.main()


class HarnessTidyTests(unittest.TestCase):
    def test_the_report_says_how_many_jobs_ran_at_once(self):
        md = report.markdown({"started": "now", "max_running_jobs": 3, "steps": []})
        self.assertIn("the portal ran 3 job(s) at once", md)

    def test_the_stand_in_route_is_allowed_and_checked(self):
        from agent.loadtest import portal_standin
        from qeip import permissions
        before = list(permissions.RULES)
        try:
            portal_standin.allow_route()
            self.assertEqual(permissions.rule_for("POST", "/api/loadtest/jobs"), "platform")
        finally:
            permissions.RULES[:] = before

    def test_a_changed_rule_shape_stops_with_a_clear_message(self):
        from agent.loadtest import portal_standin

        class Changed:
            RULES = {"/api/x": "open"}
        with self.assertRaises(SystemExit) as stopped:
            portal_standin.allow_route(Changed)
        self.assertIn("permission rules", str(stopped.exception))

        class Refuses:
            RULES = [("*", "/api/health", "open")]

            @staticmethod
            def rule_for(method, pattern):
                return None
        with self.assertRaises(SystemExit) as stopped:
            portal_standin.allow_route(Refuses)
        self.assertIn("no longer give the stand-in job route", str(stopped.exception))

    def test_clean_up_removes_the_working_folder_only(self):
        import shutil
        import tempfile
        from pathlib import Path
        from agent.loadtest import run_loadtest
        work, keep = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        try:
            (work / "a.txt").write_text("x")
            (keep / "loadtest-report.json").write_text("{}")
            run_loadtest.clean_up(str(work))
            self.assertFalse(work.exists())
            self.assertTrue((keep / "loadtest-report.json").exists())
        finally:
            shutil.rmtree(keep, ignore_errors=True)
