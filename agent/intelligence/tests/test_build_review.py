"""Build review (qeip/build_review.py): a build judged by its run, its risks, why it failed;
builds use the application's latest crawl; the stage warnings kept as risks (ingest); why
the plan ran again; the history filtered, the trend, the form's quick picks, build again."""

import json
import time
import unittest
from pathlib import Path

import helpers
from qeip.api import Platform
from qeip.build_review import BuildReview
from qeip.ingest import build_risks, method_edits, model_summary, run_failure, stage_summary, test_summary
from qeip.frameworks import agent_module
from qeip.store import Store

NO_ELEMENT_MARK = agent_module("template_check").NO_ELEMENT_MARK        # what the warning's maker starts it with

RISKY_REPORT = {
    "steps": [{"step": 1, "status": "MATCH"}, {"step": 2, "status": "MATCH"}],
    "steps_not_crawled": [29, 30],
    "stages": {
        "generate": {"status": "OK", "warnings": [
            NO_ELEMENT_MARK + "REWARD_OPTION_ITEM (div.select >> text=\"${reward_option}\") fits no element on the 26 scans of its page type 'Checkout': no value of the test data"]},
        "plan": {"status": "OK", "warnings": ["step 2: added check named by code \"Verify Application\""]},
        "publish": {"status": "OK", "warnings": []},
    },
    "model_usage": {"calls": 38, "total_tokens": 67965, "seconds": 120,
                    "by_stage": {"plan": {"calls": 20}, "locate": {"calls": 18}},
                    "by_backend": {"local": {"calls": 34}, "claude": {"calls": 4}}},
}


def finish(store, job_id, status, summary=None, **fields):
    store.update_job(job_id, status=status, summary=summary or {}, started_at=1.0, ended_at=2.0, **fields)


class MarkedLinesInTheBuildReview(unittest.TestCase):
    """NEW-263: each risk line is told by the mark its single maker writes first (template_check.NO_ELEMENT_MARK,
    method_merge.MARKS), never by its words: the lines come from the real makers and a reworded line keeps its kind."""

    RESULT = {"kept": [], "updated": [], "added": [], "added_by_person": [], "removed": [], "clashes": [],
              "renamed": [], "restored": [], "outside": False}

    def merge_lines(self, **fields):
        from qeip.frameworks import agent_module
        return agent_module("method_merge").describe("pages/Home.ts", dict(self.RESULT, **fields))

    def kinds(self, lines, stage="publish"):
        report = {"stages": {stage: {"status": "OK", "warnings": lines}}}
        return [r["kind"] for r in test_summary("t1", report)["risks"]]

    def test_each_merge_line_is_its_kind_through_ingest_into_the_review_rows(self):
        cases = {"kept_method_gone": {"removed": ["oldCheck"]}, "edit_clash": {"clashes": ["a new method may need an import"]},
                 "renamed_both": {"renamed": [("searchFor", "findFor")]}}
        for kind, fields in cases.items():
            with self.subTest(kind):
                lines = self.merge_lines(**fields)
                self.assertEqual(self.kinds(lines), [kind], lines)
                self.assertEqual(self.kinds(["WARNING: " + line for line in lines]), [kind])
                self.assertEqual(self.kinds([line.replace("kept", "held").replace("both", "two") for line in lines]), [kind],
                                 "the words after the mark are not read")
        for fields in ({"kept": ["a"]}, {"updated": ["a"]}, {"added": ["a"]}, {"added_by_person": ["a"]},
                       {"restored": ["a"]}, {"outside": True}):
            lines = self.merge_lines(**fields)
            self.assertEqual(self.kinds(lines), [], lines)                  # information, not a risk
        self.assertEqual(self.kinds(["publish: words alone: you wrote one with the name of a new generated one"]), [])

    def test_a_selector_that_fits_no_element_is_told_by_its_mark(self):
        import json
        import tempfile
        from qeip.frameworks import agent_module
        template_check = agent_module("template_check")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "memo-a"
            (folder / "scans").mkdir(parents=True)
            (folder / "crawl_report.json").write_text(json.dumps(
                {"label": "portal_memo-a", "page_type": "portal_memo", "entry_url": "http://x/a"}), encoding="utf-8")
            (folder / "scans" / "1.scan.json").write_text(json.dumps({"elements": []}), encoding="utf-8")
            _, warnings = template_check.check_locators(
                [{"name": "SIZE_ITEM", "selector": 'role=link[name="${size}"s]', "pages": ["portal_memo-a"]}],
                Path(tmp), data={"SIZE": "7"})
        self.assertEqual(len(warnings), 1)
        self.assertTrue(warnings[0].startswith(template_check.NO_ELEMENT_MARK), warnings)
        self.assertEqual(self.kinds(warnings, "generate"), ["no_element"])
        self.assertEqual(self.kinds([warnings[0].replace("fits no element", "matches nothing")], "generate"), ["no_element"])
        self.assertEqual(self.kinds(["X fits no element on the 3 scans of its page type"], "generate"), [],
                         "words without the mark are not a risk")


class IngestRiskTests(unittest.TestCase):
    def test_risks_are_the_warnings_that_predict_a_failing_run(self):
        risks = build_risks(RISKY_REPORT)
        self.assertEqual([r["kind"] for r in risks], ["not_crawled", "no_element"])
        self.assertEqual(risks[0]["steps"], [29, 30])
        self.assertIn("REWARD_OPTION_ITEM", risks[1]["text"])
        self.assertEqual(build_risks({"stages": {"plan": {"warnings": ["step 2: added check named by code"]}}}), [],
                         "information is not a risk")

    def test_summary_keeps_risks_model_calls_and_the_runs_failure(self):
        report = dict(RISKY_REPORT, robot={"result": "FAIL", "step_counts": {"PASS": 1, "FAIL": 1},
                                            "failure": {"label": "24", "keyword": "Click Reward Option",
                                                        "message": "TimeoutError: waiting for locator"}})
        s = test_summary("t1", report)
        self.assertEqual(len(s["risks"]), 2)
        self.assertEqual(s["model"]["by_backend"], {"local": 34, "claude": 4})
        self.assertEqual(s["run_failure"], {"label": "24", "keyword": "Click Reward Option",
                                            "message": "TimeoutError: waiting for locator"})
        self.assertIsNone(run_failure({}))
        self.assertIsNone(model_summary({}))

    def test_dec25_the_publish_lists_per_file_the_methods_kept_and_updated(self):
        from qeip.frameworks import agent_module
        merge = agent_module("method_merge")
        warnings = (merge.describe("pages/Login.ts", dict(
            MarkedLinesInTheBuildReview.RESULT, kept=["signIn", "<b>openLogin</b>"], updated=["enterUser"], outside=True,
            removed=["oldCheck"], renamed=[("searchFor", "findFor")], restored=["openLogin"]))
            + merge.describe("pages/Home.ts", dict(MarkedLinesInTheBuildReview.RESULT, clashes=[
                "lines outside the methods before the first method: the new generation changed them too; yours are kept",
                "a new method may need an import your header does not have"]))
            + merge.describe("tests/a.spec.ts", dict(MarkedLinesInTheBuildReview.RESULT, added_by_person=["mine"])))
        report = {"stages": {"publish": {"warnings": ["WARNING: " + w for w in warnings]}}}
        files = {f["file"]: f for f in method_edits(report)}
        self.assertEqual(files["pages/Login.ts"]["kept"], ["signIn", "<b>openLogin</b>"])      # plain text: the page escapes it
        self.assertEqual((files["pages/Login.ts"]["updated"], files["pages/Login.ts"]["outside"]), (["enterUser"], True))
        self.assertEqual(files["tests/a.spec.ts"]["added"], ["mine"])
        self.assertEqual(files["pages/Login.ts"]["renamed"], ["findFor (you renamed searchFor; both are kept)"])
        self.assertEqual(files["pages/Login.ts"]["restored"], ["openLogin"])
        self.assertEqual(method_edits({"stages": {"publish": {"warnings": ["WARNING: pages/Login.ts: updated: enterUser"]}}}),
                         [], "a merge line without its mark is not read")
        self.assertEqual(sorted(r["kind"] for r in build_risks(report)),
                         ["edit_clash", "edit_clash", "kept_method_gone", "renamed_both"])
        self.assertEqual(test_summary("t1", report)["method_edits"], method_edits(report))
        self.assertEqual(method_edits({}), [])

    def test_summary_keeps_each_stages_time_and_why_it_ran_again(self):
        stages = stage_summary({"stages": {
            "plan": {"seconds": 174.2, "status": "OK", "rerun": ["the test case changed"]},
            "locate": {"seconds": 0, "status": "OK", "note": "reused"}}})
        self.assertEqual(stages["plan"], {"seconds": 174.2, "status": "OK", "reused": False,
                                          "rerun": ["the test case changed"]})
        self.assertTrue(stages["locate"]["reused"])
        self.assertIsNone(stage_summary({}))


class BuildReviewTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.store = Store(self.paths.data / "review.sqlite")
        self.review = BuildReview(self.store)

    def tearDown(self):
        self.store.close()
        self._repo.__exit__(None, None, None)

    def build(self, status="DONE", tests=("t1",), log=None, summary=None, end_at="run"):
        log_path = None
        if log is not None:
            log_path = self.paths.data / "logs" / f"b{len(self.store.list_jobs(limit=500))}.log"
            helpers.write(log_path, log)
        job = self.store.create_job("build", app="demo", title="Build", log_path=log_path,
                                    params={"tests": list(tests), "options": {"end_at": end_at}})
        if summary is None and status == "DONE":
            summary = {"tests": [test_summary(t, RISKY_REPORT) for t in tests]}
        finish(self.store, job, status, summary)
        return job

    def run_after(self, build, status="DONE", result="PASS", counts=None, failure=None, log=None, checked=None):
        log_path = None
        if log is not None:
            log_path = self.paths.data / "logs" / f"r{build}.log"
            helpers.write(log_path, log)
        job = self.store.create_job("run", app="demo", title="Run", log_path=log_path, params={"after_build": build})
        t = {"test": "t1", "status": result, "run": result, "step_counts": counts or {"PASS": 2}}
        if failure:
            t["run_failure"] = failure
        if checked:
            t["checked"] = checked
        finish(self.store, job, status, {"tests": [t]})
        return job

    def verdict(self, build):
        return self.review.review(self.store.get_job(build))

    def test_a_build_is_judged_by_its_run(self):
        passed = self.build()
        self.run_after(passed)
        self.assertEqual(self.verdict(passed)["state"], "passed")

        failed = self.build()
        self.run_after(failed, status="FAILED", result="FAIL", counts={"PASS": 23, "FAIL": 1, "NOT RUN": 12},
                       failure={"label": "24", "keyword": "Click Reward Option", "message": "TimeoutError"})
        v = self.verdict(failed)
        self.assertEqual(v["state"], "run_failed")
        self.assertIn("step 24 Click Reward Option: TimeoutError", v["tests"][0]["text"])

        partial = self.build()
        self.run_after(partial, counts={"PASS": 3, "NOT RUN": 18, "NOT BUILT": 15})
        self.assertEqual(self.verdict(partial)["state"], "partial", "PASS with 3 of 36 steps run is not a pass")
        self.assertIn("3 of 36", self.verdict(partial)["tests"][0]["text"])

        alone = self.build(end_at="publish")
        self.assertEqual((self.verdict(alone)["state"], self.verdict(alone)["tests"][0]["text"]),
                         ("built", "built · not run (the build ended at publish)"))

    def test_new247_a_test_passed_once_waits_for_its_second_pass_and_a_later_failure_says_what_varied(self):
        once = self.build()
        self.run_after(once, checked={"state": "checked once", "ready": False})
        text = self.verdict(once)["tests"][0]["text"]
        self.assertIn("checked once: its next run, or its first scenario run, is the second pass", text)
        twice = self.build()
        self.run_after(twice, checked={"state": "checked twice", "ready": True})
        self.assertTrue(self.verdict(twice)["tests"][0]["text"].endswith("· checked twice"))
        later = self.build()
        self.run_after(later, status="FAILED", result="FAIL", counts={"PASS": 2, "FAIL": 1},
                       failure={"label": "3", "keyword": "Click Owner Account", "message": "TimeoutError"},
                       checked={"state": "failed on a later run", "ready": False, "passed_before": True,
                                "step": "3", "varying": ["41"]})
        self.assertIn("step 3 Click Owner Account (passed before; varied: 41): TimeoutError",
                      self.verdict(later)["tests"][0]["text"])
        summary = test_summary("t1", {"run_result": {"result": "PASS"}, "checked": {"state": "checked once"}})
        self.assertEqual(summary["checked"], {"state": "checked once"})

    def test_where_a_run_failed_comes_from_its_steps_or_its_log(self):
        by_row = self.build()
        run = self.run_after(by_row, status="FAILED", result="FAIL")
        self.store.add_rows("step_outcomes", [{"job_id": run, "test": "t1", "step_no": 10, "step_text": "Click Continue",
                                               "result": "FAIL", "message": "TimeoutError: button", "detail": {"label": "10"}}])
        self.assertIn("step 10 Click Continue: TimeoutError: button", self.verdict(by_row)["tests"][0]["text"])

        by_log = self.build()
        self.run_after(by_log, status="FAILED", result="FAIL", counts={"PASS": 36},
                       log="  Robot (live): FAIL - steps: 36 pass\n    failed at: Click Reward Option - TimeoutError: rewards list\n")
        self.assertIn("failed at Click Reward Option: TimeoutError: rewards list", self.verdict(by_log)["tests"][0]["text"],
                      "every step PASS, the log says where Robot failed")

    def test_why_a_build_failed_in_words(self):
        crashed = self.build("FAILED", log="Stages: prune -> plan\n  [plan] ... ok (3.0s)\nTraceback (most recent call last):\n"
                                           "FileNotFoundError: [Errno 2] No such file or directory: 'x.json'\n")
        self.assertIn("crashed: FileNotFoundError", self.verdict(crashed)["tests"][0]["text"])
        blocked = self.build("FAILED", summary={"tests": [{"test": "t1", "status": "ERROR", "failed_stages": ["plan"],
                                                           "error": "plan failed (exit 1); see plan.log"}]},
                             log="  [plan] ... FAILED at plan\n    plan: BLOCKING step 25 failed in 3 attempt(s) - the model's keyword name shares no word\n")
        v = self.verdict(blocked)
        self.assertEqual(v["state"], "failed")
        self.assertIn("failed at Plan steps: step 25 failed in 3 attempt(s)", v["tests"][0]["text"])
        never = self.build("FAILED", log="Agentic QE orchestrator\nStages: prune -> run\n")
        self.assertIn("stopped before its first stage", self.verdict(never)["tests"][0]["text"])
        self.assertIn("no log", self.verdict(self.build("FAILED"))["tests"][0]["text"])
        self.assertEqual(self.verdict(self.build("CANCELLED"))["state"], "cancelled")

    def test_risks_of_older_builds_come_from_their_log(self):
        old = self.build(summary={"tests": [{"test": "t1", "status": "BUILT", "steps": 2, "located": 2}]},
                         log="  Scans : 21 - crawl x: 21 states on the test's route; WARNING steps in no crawled state: [29, 30]\n"
                             "    generate warning: " + NO_ELEMENT_MARK + "ADDRESS_ITEM (text=${address}) fits no element on the 3 scans of its page type 'Checkout'\n"
                             "    pages warning: capability \"Open\" placed on 'Home'\n"
                             "  Model : 38 calls, 58271 prompt + 9694 output tokens (plan 23386)\n")
        risks = self.verdict(old)["tests"][0]["risks"]
        self.assertEqual([r["kind"] for r in risks], ["not_crawled", "no_element"])
        self.assertEqual(self.verdict(old)["tests"][0]["quality"]["model"]["calls"], 38)

    def test_stage_times_and_why_the_plan_ran_again(self):
        new = self.build(summary={"tests": [dict(test_summary("t1", RISKY_REPORT), stages={
            "plan": {"seconds": 170.0, "status": "OK", "reused": False, "rerun": ["code changed: qe_common.py"]}})]})
        self.assertEqual(self.verdict(new)["tests"][0]["quality"]["stages"]["plan"],
                         {"seconds": 170.0, "reused": False, "rerun": ["code changed: qe_common.py"]})
        old = self.build(summary={"tests": [{"test": "t1", "status": "BUILT", "steps": 2, "located": 2}]},
                         log="  [prune] ... ok (all 21 scans already pruned)\n"
                             "  [plan] runs again: the test case changed\n  [plan] ... ok (173.9s)\n"
                             "  [locate] ... ok (inputs unchanged, step_plan.json reused)\n")
        stages = self.verdict(old)["tests"][0]["quality"]["stages"]
        self.assertEqual(stages["plan"], {"seconds": 173.9, "reused": False, "rerun": ["the test case changed"]})
        self.assertEqual((stages["locate"]["reused"], stages["prune"]["reused"]), (True, True))

    def test_history_filters_by_test_verdict_and_words(self):
        failed = self.build()
        self.run_after(failed, status="FAILED", result="FAIL", failure={"label": "24", "keyword": "Click Reward Option",
                                                                        "message": "TimeoutError"})
        passed = self.build()
        self.run_after(passed)
        other = self.build(tests=("t2",))
        h = self.review.history(app="demo", test="t1", verdict="run_failed")
        self.assertEqual(([b["id"] for b in h["jobs"]], h["total"]), ([failed], 1), "t1's builds whose run failed")
        self.assertEqual(h["counts"], {"run_failed": 1, "passed": 1}, "counts before the verdict filter")
        self.assertEqual(h["tests"], ["t1", "t2"])
        self.assertEqual([b["id"] for b in self.review.history(app="demo", q="reward option")["jobs"]], [failed])
        page = self.review.history(app="demo", limit=2, offset=2)
        self.assertEqual(([b["id"] for b in page["jobs"]], page["total"]), ([failed], 3), "newest first, paged")
        self.assertIn(other, [b["id"] for b in self.review.history(app="demo", status="DONE")["jobs"]])

    def test_trend_per_day(self):
        for result in ("PASS", "FAIL"):
            build = self.build(summary={"tests": [dict(test_summary("t1", RISKY_REPORT), seconds=200, stages={
                "plan": {"seconds": 150.0, "reused": result == "FAIL", "rerun": None if result == "FAIL" else ["the test case changed"]},
                "locate": {"seconds": 40.0, "reused": False}})]})
            self.run_after(build, status="DONE" if result == "PASS" else "FAILED", result=result)
        self.build("FAILED")
        periods = self.review.trend(app="demo")["periods"]
        self.assertEqual(len(periods), 1, "every job here started on the same day")
        day = periods[0]
        self.assertEqual((day["builds"], day["passed"], day["run_failed"], day["failed"], day["pass_share"]), (3, 1, 1, 1, 50.0))
        self.assertEqual((day["median_seconds"], day["stage_median"]["plan"], day["stage_median"]["locate"]), (200, 150.0, 40.0))
        self.assertEqual((day["plan_ran"], day["plan_reused"], day["plan_reasons"]), (1, 1, {"the test case changed": 1}))
        self.assertEqual((day["local_calls"], day["claude_calls"]), (38, None))

    def ledger(self, job, stage="plan", backend="local", calls=4, failed=1, tokens=400, seconds=8.0, steps=()):
        self.store.add_rows("model_calls", [{"job_id": job, "test": "t1", "agent": stage, "model": "q", "calls": calls,
                                             "failed_calls": failed, "seconds": seconds,
                                             "detail": {"backend": backend, "recorded": True,
                                                        "prompt_tokens": tokens, "output_tokens": 0}}])
        self.store.add_rows("step_outcomes", [{"job_id": job, "test": "t1", "step_no": i, "locate": loc}
                                              for i, loc in enumerate(steps, 1)])

    def test_sol_b_two_builds_sharing_one_later_run_are_not_both_passed(self):
        first, second = self.build(), self.build()
        self.run_after(second)           # one run, started after the second build only
        day = self.review.trend(app="demo")["periods"][0]
        self.assertEqual((day["builds"], day["passed"], day["with_run"]), (2, 1, 1), "the first build has no run of its own")
        self.assertEqual(day["pass_share"], 100.0)
        self.assertNotEqual(self.verdict(first)["state"], "passed")

    def test_sol_b_steps_found_and_model_use_per_stage_narrowed_by_application(self):
        b = self.build()
        self.ledger(b, "plan", "local", 4, 1, 400, 8.0, steps=["NOT_REQUIRED", "MATCH", "NO_MATCH"])
        self.ledger(b, "locate", "claude", 2, 2, 200, 5.0)
        other = self.store.create_job("build", app="other", title="Build", params={"tests": ["z"]})
        finish(self.store, other, "DONE", {"tests": [{"test": "z", "status": "BUILT", "seconds": 1}]})
        self.ledger(other, "plan", "local", 50, 0, 1, 1.0, steps=["MATCH"])
        t = self.review.trend(app="demo", by="week")["total"]
        self.assertEqual((t["steps_need"], t["steps_located"], t["steps_located_share"]), (2, 1, 50.0))
        self.assertEqual({(r["stage"], r["backend"]): (r["calls"], r["failed"], r["tokens"], r["seconds"]) for r in t["model"]},
                         {("plan", "local"): (4, 1, 400, 8.0), ("locate", "claude"): (2, 2, 200, 5.0)},
                         "the other application's builds, steps and calls are left out")
        self.assertEqual(t["model_totals"], {"calls": 6, "failed": 3, "tokens": 600, "seconds": 13.0})
        self.assertEqual(self.review.trend(app="demo")["periods"][0]["model_totals"]["calls"], 6)
        self.assertEqual(self.review.trend(app="other")["total"]["model_totals"]["calls"], 50)
        self.assertEqual(self.review.trend()["total"]["model_totals"]["calls"], 56, "no filter: every application of the project")

    def test_sol_b_another_projects_builds_and_calls_never_appear(self):
        from qeip.auth import PROJECT
        mine = self.build()
        self.ledger(mine, calls=3, failed=0, steps=["MATCH"])
        mark = PROJECT.set("team-w")
        try:
            theirs = self.build()
            self.ledger(theirs, calls=70, failed=7, steps=["NO_MATCH", "NO_MATCH"])
            ours = self.review.trend(app="demo")["total"]
            self.assertEqual((ours["builds"], ours["model_totals"]["calls"], ours["steps_need"]), (1, 70, 2))
        finally:
            PROJECT.reset(mark)
        mark = PROJECT.set("default")
        try:
            t = self.review.trend(app="demo")["total"]
            self.assertEqual((t["builds"], t["model_totals"]["calls"], t["steps_need"]), (1, 3, 1))
        finally:
            PROJECT.reset(mark)

    def test_sol_b_model_figures_equal_the_usage_screens_for_the_same_period(self):
        p = Platform(self.paths, start_threads=False)
        try:
            b = p.store.create_job("build", app="demo", title="Build", params={"tests": ["t1"]})
            finish(p.store, b, "DONE", {"tests": [{"test": "t1", "status": "BUILT", "seconds": 1}]})
            p.store.update_job(b, started_at=time.time() - 60, ended_at=time.time())
            own, self.store = self.store, p.store
            self.ledger(b, "plan", "local", 4, 1, 400, 8.0)
            self.ledger(b, "locate", "claude", 2, 2, 200, 5.0)
            trend = {(r["stage"], r["backend"]): (r["calls"], r["failed"], r["tokens"], r["seconds"])
                     for r in p.build_review.trend(app="demo")["total"]["model"]}
            screen = {(r["stage"], r["backend"]): (r["calls"], r["failed"], r["tokens"], r["seconds"])
                      for r in p.usage.usage("default", days=30)["by_stage"]}
            self.assertEqual(trend, screen)
            self.assertEqual(len(trend), 2)
        finally:
            self.store = own
            p.close()

    def test_new79_a_build_compared_with_the_previous_has_numbers_risks_and_steps_but_no_code_or_hand_edit_diff(self):
        """NEW-79: the code comparison and the kept-hand-edits list are gone; the rest of the comparison stays."""
        def built(steps):
            job = self.build()
            self.store.add_rows("step_outcomes", [{"job_id": job, "test": "t1", "step_no": n, "step_text": text,
                                                   "locate": "MATCH", "keyword": text, "detail": {"label": str(n)}}
                                                  for n, text in enumerate(steps, 1)])
            return job
        first = built(["Click Save"])
        second = built(["Click Save", "Enter Keyword"])
        c = self.review.compare(self.store.get_job(second), "t1")
        self.assertEqual(c["previous"]["id"], first)
        self.assertEqual([(s["step"], s["change"]) for s in c["steps"]], [(2, "added")])
        self.assertEqual(sorted(c), ["findings", "numbers", "previous", "risks", "steps", "test", "this"])
        self.assertIsNone(self.review.compare(self.store.get_job(first), "t1")["previous"])

    def test_new279_the_review_says_what_the_publish_wrote_and_which_other_tests_to_look_at(self):
        callers = agent_module("publish_engine").CALLERS
        report = {"stages": {"publish": {
            "written": ["playwright-ts/tests/a.spec.ts", "Data/a.xlsx"],
            "warnings": [f"WARNING: {callers['updated']}b: playwright-ts/tests/b.spec.ts: its calls of P.signIn take "
                         f"the new form",
                         f"WARNING: {callers['look']}P.signIn and may need an update: c (its file was edited by hand)"]}}}
        summary = test_summary("t1", report)
        self.assertEqual(summary["publish"], {
            "written": ["playwright-ts/tests/a.spec.ts", "Data/a.xlsx"],
            "callers": ["b: playwright-ts/tests/b.spec.ts: its calls of P.signIn take the new form"],
            "look": ["These tests use P.signIn and may need an update: c (its file was edited by hand)"]})
        self.assertEqual([r["kind"] for r in summary["risks"]], ["callers_look"], "a caller to look at is a risk")
        self.assertIsNone(test_summary("t1", {"stages": {"publish": {"warnings": []}}})["publish"],
                          "a build from before the publish kept its files: nothing said")
        job = self.build(summary={"tests": [summary]})
        self.assertEqual(self.verdict(job)["tests"][0]["publish"], summary["publish"])
        page = (Path(__file__).resolve().parents[1] / "ui" / "js" / "views" / "buildreview.js").read_text(encoding="utf-8")
        self.assertIn("publishSummary(t.publish)", page)
        self.assertIn("callers_look:", page)

    def test_new79_the_your_edits_and_the_build_card_still_has_its_data_and_its_page_code(self):
        """DEC-25 stays: a build's review carries each test's method_edits, and the page still draws that card; the
        hand-edits card and the code diff are gone from the page."""
        merge = agent_module("method_merge")
        report = {"stages": {"publish": {"warnings": merge.describe("pages/Login.ts", dict(
            MarkedLinesInTheBuildReview.RESULT, kept=["signIn"]))}}}
        job = self.build(summary={"tests": [test_summary("t1", report)]})
        self.assertEqual(self.verdict(job)["tests"][0]["method_edits"][0]["kept"], ["signIn"])
        page = (Path(__file__).resolve().parents[1] / "ui" / "js" / "views" / "buildreview.js").read_text(encoding="utf-8")
        self.assertIn("Your edits and the build", page)
        self.assertIn("methodEdits(t.method_edits)", page)
        for gone in ("Hand edits this build kept", "Generated code", "hand_edits", "d.files"):
            self.assertNotIn(gone, page)

    def test_quick_picks_of_the_build_form(self):
        self.run_after(self.build(), status="FAILED", result="FAIL")
        tests = {"t1": {"published": "x.robot"}, "t2": {"published": None}}
        picks = self.review.picks(tests, app="demo", flagged={"t1": [{"page": "home"}], "gone": []})
        self.assertEqual(picks, {"run_failed": ["t1"], "not_built": ["t2"], "flagged": {"t1": [{"page": "home"}]}})

    def test_timeline_and_the_latest_risks_of_a_test(self):
        first = self.build()
        self.run_after(first, status="FAILED", result="FAIL", failure={"label": "3", "keyword": "Click", "message": "x"})
        second = self.build()
        self.run_after(second)
        tl = self.review.timeline("t1", app="demo")
        self.assertEqual([b["build"] for b in tl["builds"]], [second, first])
        self.assertEqual((tl["passed"], tl["run_failed"]), (1, 1))
        latest = self.review.latest_risks({"t1"}, app="demo")
        self.assertEqual(latest["t1"]["build"], second)
        self.assertEqual(len(latest["t1"]["risks"]), 2)


class BuildScansTests(unittest.TestCase):
    def test_a_build_uses_the_applications_latest_crawl(self):
        with helpers.temp_repo() as paths:
            p = helpers.choose_framework(Platform(paths, start_threads=False))   # RUL-25: a build names its framework
            try:
                p.app_data.assign("t1", "demo")
                self.assertEqual(p.build_scans("demo")["source"], "setting", "no crawl yet: the Settings folder")
                crawl = paths.crawl_out / "demo"
                helpers.write(crawl / "run_summary.json", {"pages": 2, "states": 5})
                helpers.write(crawl / "home" / "crawl_report.json", {"states": 5})   # PF-C: counted from the pages
                scans = p.build_scans("demo")
                self.assertEqual((scans["source"], scans["states"]), ("crawl", 5))
                build_id = p.submit("build", {"app": "demo", "tests": ["t1"], "end_at": "publish"})[0]
                job = p.store.get_job(build_id)
                argv = job["command"]
                self.assertEqual(argv[argv.index("--scans-dir") + 1], str(crawl))
                self.assertEqual(job["params"]["scans_from"], scans["id"])
                typed = p.submit("build", {"app": "demo", "tests": ["t1"], "end_at": "publish", "scans_dir": str(paths.agent)})[0]
                argv = p.store.get_job(typed)["command"]
                self.assertEqual(argv[argv.index("--scans-dir") + 1], str(paths.agent), "a typed folder wins")
                # A run job gets the crawl too: a test whose last build stopped before Identify pages
                # is routed again before it runs - alone, and after a build ending at "run".
                run_id = p.submit("run", {"app": "demo", "tests": ["t1"], "mode": "dry"})[0]
                argv = p.store.get_job(run_id)["command"]
                self.assertEqual(argv[argv.index("--scans-dir") + 1], str(crawl))
                (build_id,) = p.submit("build", {"app": "demo", "tests": ["t1"], "mode": "dry"})
                after = ended_with_its_run(p, build_id)          # NEW-176: queued when the build ends
                argv = p.store.get_job(after)["command"]
                self.assertEqual(argv[argv.index("--scans-dir") + 1], str(crawl))
            finally:
                p.close()

    def test_build_again_with_the_same_tests_and_options(self):
        with helpers.temp_repo() as paths:
            p = helpers.choose_framework(Platform(paths, start_threads=False))   # RUL-25: a build names its framework
            try:
                p.app_data.assign("t1", "demo")
                helpers.write(paths.crawl_out / "demo" / "run_summary.json", {"pages": 2, "states": 5})
                helpers.write(paths.crawl_out / "demo" / "home" / "crawl_report.json", {})
                first = p.submit("build", {"app": "demo", "tests": ["t1"], "start_at": "plan", "fresh": True,
                                           "mode": "dry", "browser": "headed"})
                (build,) = first
                run = ended_with_its_run(p, build)
                again = p.build_again(build, start_at="locate")
                self.assertEqual(len(again), 1, "a build; the run after it is queued when it ends (NEW-176)")
                job = p.store.get_job(again[0])
                self.assertEqual((job["params"]["tests"], job["params"]["options"]["start_at"], job["params"]["fresh"]),
                                 (["t1"], "plan", True), "Find elements runs in Plan steps, elements and pages")
                self.assertEqual(job["command"][job["command"].index("--scans-dir") + 1], str(paths.crawl_out / "demo"),
                                 "the latest crawl, not a typed folder")
                self.assertEqual(p.store.get_job(again[0])["params"]["follow_up"]["req"]["mode"], "dry",
                                 "the run's options too")

                typed = p.submit("build", {"app": "demo", "tests": ["t1"], "end_at": "publish", "scans_dir": str(paths.agent)})[0]
                rebuilt = p.store.get_job(p.build_again(typed)[0])
                self.assertEqual(rebuilt["command"][rebuilt["command"].index("--scans-dir") + 1], str(paths.agent))
                with self.assertRaises(LookupError):
                    p.build_again(run)
            finally:
                p.close()


def ended_with_its_run(p, build_id, built=("t1",)):
    """The build ended DONE having built these tests: its finish hook queues its run (NEW-176); the run's id."""
    p.store.update_job(build_id, status="DONE", summary={"tests": [{"test": t, "status": "BUILT"} for t in built]})
    p._queue_follow_up(p.store.get_job(build_id))
    return p.store.get_job(build_id)["params"]["follow_up"]["queued"]


if __name__ == "__main__":
    unittest.main()
