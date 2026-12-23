"""
NEW-77: the learning measure. A job that replays built tests twice (learning off, then on), a stored measure per run,
the Learning section of Build trend, a schedule that is off by default and refuses cleanly. The replay itself is not run
here (it needs the local model): its finish step reads a small fake evaluation, the same shape replay_builds.evaluate()
writes.

Run (agent/intelligence/tests):
    python -m unittest test_learning_measure -v
"""

import json
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers
from qeip import auth, learning_measure, permissions
from qeip.api import Platform
from qeip.commands import load_pipeline_module
from qeip.config import SETTINGS_FIELDS
from qeip.usage import MODEL_KINDS, QuotaReached
from test_identity import Server

SRC = Path(__file__).resolve().parents[2] / "src"
DAY = 86400
NR = "not recorded"


def cell(before, after, difference=None):
    return {"before": before, "after": after,
            "difference": difference if difference is not None else (NR if NR in (before, after) else after - before)}


def evaluation(compared=True):
    """The shape of replay_builds.evaluate(): two tests, one of which recorded no Claude cost and no corrections."""
    full = {"plan": {"understood": cell(5, 5), "corrections_held": cell(0, 2), "mistakes_repeated": cell(2, 0),
                     "local_calls": cell(6, 5), "claude_calls": cell(3, 1), "claude_tokens": cell(300, 100)},
            "locate": {"located": cell(4, 5), "corrections_held": cell(1, 1), "mistakes_repeated": cell(1, 1),
                       "claude_calls": cell(2, 1), "claude_tokens": cell(200, 50)}}
    thin = {"plan": {"understood": cell(3, 3), "corrections_held": cell(NR, NR), "mistakes_repeated": cell(NR, NR),
                     "claude_calls": cell(NR, NR), "claude_tokens": cell(NR, NR), "local_calls": cell(4, 4)}}
    return {"settings": {"differences": [] if compared else ["supervise: off -> fix"], "not_recorded": [],
                         "compared": compared, "varied": ["learning_store.py LEARNING: off -> on"]},
            "tests": {"t1": full, "t2": thin} if compared else {},
            "total": {"plan": {"understood": {"before": 8, "after": 8, "difference": 0, "tests": 2}}},
            "not_recorded": ["t2 plan claude_calls (before)"], "only_in_one": [], "reused_cost": []}


class Fixture(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.p = Platform(self.paths, start_threads=False)
        self.addCleanup(self._repo.__exit__, None, None, None)
        self.addCleanup(self.p.close)
        self.lm = self.p.learning_measure
        self.sent = []
        self._runner = self.p.runner
        self.addCleanup(setattr, self.p, "runner", self._runner)            # restored before the platform closes
        self.p.runner = self.stub = _Runner(self.sent)
        self.p.publish_target = lambda value=None: {"name": "Fw", "kind": "playwright", "target": "playwright-ts",
                                                    "root": str(self.paths.repo / "fw"), "active": True}
        self.files = {"t1": "/cases/t1/test_case.json", "t2": "/cases/t2/test_case.json",
                      "t3": "/cases/t3/test_case.json", "t4": "/cases/t4/test_case.json"}
        self.crawls = {"demo": "/crawls/demo"}                 # "shop" has no crawl
        self.owned = {"demo": {"t1", "t2", "t3"}, "shop": {"t4"}}
        self.p.commands.test_cases = lambda: [{"name": n, "file": f} for n, f in self.files.items()]
        self.p.app_data.owned = lambda app: self.owned.get(app)
        self.p.app_data.source = lambda app: {"folder": self.crawls[app]} if app in self.crawls else None
        self.p.apps.names = lambda *a, **k: ["demo", "shop"]
        self.src_store = load_pipeline_module(SRC / "learning_store.py")
        self.lm._learning_store = lambda: self.src_store

    def built(self, tests, app="demo", at=None, status="DONE", project=None):
        mark = auth.PROJECT.set(project) if project else None
        try:
            job = self.p.store.create_job("build", app=app, title="b", command=["x"], params={"tests": tests})
        finally:
            if mark:
                auth.PROJECT.reset(mark)
        fields = {"status": status, "started_at": at or time.time(), "ended_at": (at or time.time()) + 5,
                  "summary": {"tests": [{"test": t} for t in tests]}}
        self.p.store.update_job(job, **fields)
        return job

    def fixes(self, *statuses, app="demo", project="default"):
        """Records of the application app of the project project (as a build of the Default project writes them)."""
        folder = self.lm.store_folder()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "fixes.jsonl").write_text("".join(
            json.dumps({"id": f"r{i}", "test": "t1", "stage": "plan", "status": s, "answer": "a", "corrected": "c",
                        "app": app, "project": project}) + "\n"
            for i, s in enumerate(statuses)), encoding="utf-8")

    def learning_job(self, folder, tests=("t1", "t2"), ended=None, fixes=3):
        job = self.p.store.create_job("learning", app="demo", title="m", command=["x"], params={
            "tests": list(tests), "skipped": [{"test": "t3", "why": "no crawl of demo"}], "results": str(folder),
            "fixes": fixes})
        self.p.store.update_job(job, status="DONE", ended_at=ended or time.time())
        return self.p.store.get_job(job)

    def finish(self, compared=True, **kw):
        folder = self.paths.repo / f"replay{len(self.p.store.measures('default'))}{time.time_ns()}"
        folder.mkdir(parents=True)
        (folder / learning_measure.EVALUATION).write_text(json.dumps(evaluation(compared)), encoding="utf-8")
        (folder / "learning-on").mkdir()
        (folder / "learning-on" / "replay_settings.json").write_text(
            json.dumps({"learning_store": {"verified": 7}}), encoding="utf-8")
        job = self.learning_job(folder, **kw)
        self.lm.finish(job)
        return job, folder


class _Runner:
    def __init__(self, sent):
        self.sent = sent

    def submit(self, kind, argv, **options):
        self.sent.append((kind, argv, options))
        return self.p_store_job(kind, options)

    def p_store_job(self, kind, options):
        return f"job{len(self.sent)}"


class DigestTests(unittest.TestCase):
    def test_not_recorded_is_stored_as_none_never_zero(self):
        body = learning_measure.digest(evaluation(), ["t1", "t2"], [])
        self.assertTrue(body["compared"])
        thin = body["per_test_sums"]["t2"]
        for figure in ("claude_calls", "corrections_held"):
            self.assertEqual((thin[figure]["off"], thin[figure]["on"], thin[figure]["stages"]), (None, None, []))
        self.assertNotIn(json.dumps(NR), json.dumps(body), "'not recorded' is never kept as a value (only in the left-out notes)")
        self.assertIsNone(body["per_test"]["t2"]["plan"].get("claude_calls"), "a cell with neither side recorded is left out")

    def test_the_headline_adds_up_the_tests_that_recorded_it_and_says_how_many(self):
        head = learning_measure.digest(evaluation(), ["t1", "t2"], [])["headline"]
        self.assertEqual((head["corrections_held"]["off"], head["corrections_held"]["on"], head["corrections_held"]["tests"]), (1, 3, 1))
        self.assertEqual((head["mistakes_repeated"]["off"], head["mistakes_repeated"]["on"]), (3, 1))
        self.assertEqual((head["claude_calls"]["per_test_off"], head["claude_calls"]["per_test_on"]), (5, 2))
        self.assertEqual(head["claude_calls"]["stages"], ["locate", "plan"])
        self.assertEqual(head["claude_tokens"]["difference"], -350)
        self.assertEqual(head["local_calls"]["tests"], 2, "the local model's calls were recorded for both tests")

    def test_a_stage_one_build_did_not_record_is_left_out_of_both_sides_and_named(self):
        """Off 'plan 3 + locate 2' against on 'plan 1' would read as a saving of 4 calls: it is 2, over plan alone."""
        ev = evaluation()
        ev["tests"]["t1"]["locate"]["claude_calls"] = cell(2, NR)
        ev["tests"]["t1"]["generate"] = {"claude_calls": cell(NR, NR)}
        body = learning_measure.digest(ev, ["t1", "t2"], [])
        calls = body["per_test_sums"]["t1"]["claude_calls"]
        self.assertEqual((calls["off"], calls["on"], calls["stages"]), (3, 1, ["plan"]))
        self.assertEqual(calls["left_out"], ["locate not recorded in the learning on build",
                                             "generate not recorded in either build"])
        head = body["headline"]["claude_calls"]
        self.assertEqual((head["off"], head["on"], head["difference"], head["stages"]), (3, 1, -2, ["plan"]))
        for note in calls["left_out"]:
            self.assertIn(note, head["left_out"], "the screen says which stages were left out")
        self.assertEqual(body["headline"]["claude_tokens"]["stages"], ["locate", "plan"])

    def test_two_replays_with_other_settings_store_a_row_without_figures(self):
        body = learning_measure.digest(evaluation(False), ["t1"], [])
        self.assertFalse(body["compared"])
        self.assertEqual(body["warnings"], ["supervise: off -> fix"])
        self.assertTrue(all(v is None for v in body["headline"].values()))


class StoredMeasureTests(Fixture):
    def test_a_finished_job_becomes_one_measure_row_with_not_recorded_kept(self):
        self.fixes("verified", "verified", "provisional")
        job, folder = self.finish()
        row = self.p.store.measures("default")[0]
        self.assertEqual((row["project"], row["job_id"], row["tests"], row["app"]), ("default", job["id"], ["t1", "t2"], None))
        self.assertEqual(row["fixes"], 7, "the verified fixes the replay read, from its settings file")
        self.assertIsNone(row["body"]["per_test_sums"]["t2"]["claude_calls"]["on"])
        self.assertEqual(row["body"]["skipped"], [{"test": "t3", "why": "no crawl of demo"}])
        again = self.p.store.get_job(job["id"])
        self.assertEqual(again["summary"]["tests"], 2)
        self.assertFalse(folder.exists(), "the figures are kept, the replay's builds are not")
        self.lm.finish(job)                                     # a second finish stores nothing more
        self.assertEqual(len(self.p.store.measures("default")), 1)

    def test_a_store_that_could_not_be_counted_is_none_not_zero(self):
        job = self.learning_job(self.paths.repo / "x", fixes=None)
        folder = self.paths.repo / "x"
        folder.mkdir()
        (folder / learning_measure.EVALUATION).write_text(json.dumps(evaluation()), encoding="utf-8")
        self.lm.finish(job)
        self.assertIsNone(self.p.store.measures("default")[0]["fixes"])

    def test_every_ending_removes_the_replays_folder_keeping_only_the_row(self):
        for status, compared in (("FAILED", None), ("CANCELLED", None), ("DONE", False)):
            folder = self.paths.repo / f"end-{status}"
            (folder / "learning-off").mkdir(parents=True)
            (folder / "learning-off" / "big.log").write_text("x", encoding="utf-8")
            if compared is not None:
                (folder / learning_measure.EVALUATION).write_text(json.dumps(evaluation(False)), encoding="utf-8")
            job = self.learning_job(folder)
            self.p.store.update_job(job["id"], status=status)
            self.lm.finish(self.p.store.get_job(job["id"]))
            self.assertFalse(folder.exists(), status)
        self.assertEqual(len(self.p.store.measures("default")), 1, "only the one that was compared (not comparable) has a row")
        self.assertFalse(self.p.store.measures("default")[0]["body"]["compared"])

    def test_housekeeping_removes_a_folder_a_stopped_platform_left_and_never_a_live_job_s(self):
        from qeip.housekeeping import Housekeeping
        root = self.p.frameworks.records.folder("learning_measures")
        old, fresh, live = root / "old", root / "fresh", root / "live"
        for folder in (old, fresh, live):
            folder.mkdir(parents=True)
            (folder / "x.log").write_text("x", encoding="utf-8")
        job = self.p.store.create_job("learning", app="demo", title="m", command=["x"], params={})
        from qeip import in_use
        in_use.mark([live], job)
        later = time.time() + 3 * DAY
        import os
        os.utime(fresh, (later, later))
        report = Housekeeping(self.paths, self.p.settings, self.p.store).clean(later)
        self.assertEqual((old.exists(), fresh.exists(), live.exists()), (False, True, True))
        self.assertEqual(report["removed"]["learning_measures"], 1)

    def test_a_job_that_wrote_no_evaluation_stores_nothing_and_says_so(self):
        job = self.learning_job(self.paths.repo / "never")
        self.assertIsNone(self.lm.finish(job))
        self.assertEqual(self.p.store.measures("default"), [])
        self.assertIn("no measure", self.p.store.get_job(job["id"])["summary"]["note"])

    def test_a_measure_belongs_to_its_project(self):
        self.finish()
        self.assertEqual(self.p.store.measures("other"), [])
        mine = self.p.store.measures("default")[0]
        self.assertIsNone(self.p.store.measure_get("other", mine["id"]))
        mark = auth.PROJECT.set("other")
        try:
            self.assertIsNone(self.lm.measure(mine["id"]))
            self.assertIsNone(self.lm.section()["latest"])
        finally:
            auth.PROJECT.reset(mark)


class StartTests(Fixture):
    def start(self, req, **kw):
        return self.p.submit("learning", req, **kw)

    def test_picked_tests_are_measured_and_the_others_skipped_with_the_reason(self):
        self.built(["t1", "t3", "t4"])
        found = self.lm.cases(None, ["t1", "t2", "t4", "ghost"])
        self.assertEqual([c["test"] for c in found["eligible"]], ["t1"])
        why = {s["test"]: s["why"] for s in found["skipped"]}
        self.assertEqual(why, {"t2": "no stored build: it has not been built in this project",
                               "t4": "not a test case of demo", "ghost": "not a test case of this project"})

    def test_a_test_whose_application_has_no_crawl_is_skipped_for_it(self):
        self.built(["t4"], app="shop")
        found = self.lm.cases(None, ["t4"])
        self.assertEqual((found["eligible"], found["skipped"]), ([], [{"test": "t4", "why": "no crawl of shop"}]))

    def test_the_last_n_built_tests_are_the_newest_built_that_can_be_measured(self):
        self.built(["t1"], at=time.time() - 3 * DAY)
        self.built(["t2"], at=time.time() - 2 * DAY)
        self.built(["t4"], app="shop", at=time.time() - 1 * DAY)         # newest, no crawl: skipped, not counted
        self.built(["t3"], at=time.time() - 1)
        found = self.lm.cases(None, None, 2)
        self.assertEqual([c["test"] for c in found["eligible"]], ["t3", "t2"])
        self.assertEqual([s["test"] for s in found["skipped"]], ["t4"])

    def test_the_job_is_a_replay_of_builds_only_with_the_same_settings_and_nothing_against_the_application(self):
        self.built(["t1", "t2"])
        self.fixes("verified")
        ids = self.start({"last": 5})
        self.assertEqual(ids, ["job1"])
        kind, argv, options = self.sent[0]
        self.assertEqual(kind, "learning")
        self.assertEqual(Path(argv[1]).name, "replay_builds.py")
        self.assertEqual(argv[2], "learning", "the command that builds twice, learning off then on")
        self.assertEqual(argv[argv.index("--supervise") + 1], "off", "no Claude supervisor")
        self.assertEqual(argv[argv.index("--framework-target") + 1], "playwright-ts", "the project's framework map")
        self.assertEqual(argv[argv.index("--store") + 1], str(self.lm.store_folder()))
        folder = Path(options["params"]["results"])
        cases = json.loads((folder / learning_measure.CASES).read_text(encoding="utf-8"))
        self.assertEqual([(c["test_case"], c["crawl"]) for c in cases],
                         [(self.files["t1"], "/crawls/demo"), (self.files["t2"], "/crawls/demo")])
        self.assertEqual(options["params"]["fixes"], 1)
        self.assertNotIn("--run", argv, "never a run: the replay itself builds only")
        self.assertEqual([a["action"] for a in self.p.store.rows("audit")][-1], "job_started")

    def test_nothing_to_measure_is_refused_with_the_reasons(self):
        with self.assertRaises(ValueError) as raised:
            self.start({"tests": ["t1"]})
        self.assertIn("no stored build", raised.exception.args[0]["tests"])
        with self.assertRaises(ValueError) as raised:
            self.start({})
        self.assertIn("tests", raised.exception.args[0])
        self.assertEqual(self.sent, [])

    def test_a_framework_is_needed_and_one_measure_at_a_time(self):
        self.built(["t1"])
        self.p.publish_target = lambda value=None: {"name": "", "kind": None, "root": "x", "active": True}
        with self.assertRaises(ValueError) as raised:
            self.start({"last": 1})
        self.assertIn("framework", raised.exception.args[0])
        self.p.publish_target = lambda value=None: {"name": "Fw", "kind": "robot", "target": None, "root": "x", "active": True}
        self.start({"last": 1})
        self.assertEqual(self.sent[0][1][self.sent[0][1].index("--framework-target") + 1], "robot", "from the map's kind, no framework named in code")
        self.p.store.create_job("learning", app="demo", title="m", command=["x"], params={})
        with self.assertRaises(ValueError) as raised:
            self.start({"last": 1})
        self.assertIn("is running", raised.exception.args[0]["job"])

    def test_a_manual_start_checks_what_the_schedule_checks_a_running_build_too(self):
        self.built(["t1"])
        self.p.store.create_job("build", app="demo", title="b", command=["x"])
        with self.assertRaises(ValueError) as raised:
            self.start({"last": 1})
        self.assertIn("Build", raised.exception.args[0]["job"])
        self.assertEqual(self.sent, [])

    def test_two_starts_at_once_queue_one_job(self):
        import threading
        self.built(["t1"])
        original = self.stub.submit
        gate = threading.Event()

        def slow(kind, argv, **options):
            gate.wait(0.3)                         # a second start arrives while the first is submitting
            job = original(kind, argv, **options)
            self.p.store.create_job("learning", app="demo", title="m", command=["x"], params={})
            return job
        self.stub.submit = slow
        results = []

        def go():
            try:
                results.append(self.start({"last": 1}))
            except ValueError as exc:
                results.append(exc)
        threads = [threading.Thread(target=go) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(sum(isinstance(r, ValueError) for r in results), 1)

    def test_two_measures_started_in_one_second_get_folders_told_apart_by_the_time(self):
        """NEW-205: a clash takes the time to the millisecond, never ~2."""
        import time
        from qeip import learning_measure as lm_mod
        self.built(["t1"])
        clock = mock.Mock(wraps=time)
        clock.strftime = lambda fmt: "20261201-090807"
        root = self.p.frameworks.records.folder("learning_measures")
        (root / "20261201-090807~2").mkdir(parents=True)
        with mock.patch.object(lm_mod, "time", clock):
            self.start({"last": 1})
            self.stub.submit = mock.Mock(return_value=7)
            self.start({"last": 1})
        names = sorted(p.name for p in root.iterdir())
        self.assertEqual(len(names), 3, names)
        self.assertIn("20261201-090807", names)
        import re
        self.assertTrue(any(re.fullmatch(r"\d{8}-\d{6}-\d{3}", n) for n in names), names)

    def test_a_start_that_fails_leaves_no_folder_behind(self):
        self.built(["t1"])
        self.stub.submit = mock.Mock(side_effect=RuntimeError("queue down"))
        with self.assertRaises(RuntimeError):
            self.start({"last": 1})
        root = self.p.frameworks.records.folder("learning_measures")
        self.assertEqual(list(root.iterdir()) if root.exists() else [], [])

    def test_the_framework_map_comes_from_the_one_rule_commands_uses(self):
        from qeip.commands import CommandBuilder
        self.built(["t1"])
        seen = []
        real = CommandBuilder._chosen_framework

        def spy(builder, *args):
            seen.append(args[0].get("publish_framework"))
            return real(builder, *args)
        with mock.patch.object(CommandBuilder, "_chosen_framework", spy):
            self.start({"last": 1})
        self.assertEqual(seen, ["Fw"], "no second copy of the rule in learning_measure.py")
        text = Path(learning_measure.__file__).read_text(encoding="utf-8")
        self.assertNotIn('"robot"', text)

    def test_the_project_model_limit_refuses_it_like_a_build(self):
        self.assertIn("learning", MODEL_KINDS)
        self.built(["t1"])
        job = self.p.store.create_job("build", app="demo", title="b", command=["x"])
        self.p.store.add_rows("model_calls", [{"job_id": job, "test": "t", "agent": "planner", "model": "claude", "calls": 50,
                                               "recorded_at": time.time()}])
        self.p.usage.set_quota("default", {"calls": 5})
        with self.assertRaises(QuotaReached):
            self.start({"last": 1})
        self.assertEqual(self.sent, [])


class SectionTests(Fixture):
    def test_with_no_measure_the_store_and_builds_still_show(self):
        self.fixes("verified", "provisional", "verified", "rejected")
        self.built(["t1"])
        s = self.lm.section()
        self.assertEqual((s["latest"], s["measures"], s["store"]["verified"], s["since"]["builds"]), (None, [], 2, 1))
        self.assertFalse(s["since"]["recorded"], "builds do not record whether examples were shown")
        self.assertFalse(s["baseline"]["too_few"], "nothing measured: no baseline to call")

    def test_records_that_keep_no_application_are_counted_apart_never_as_shown(self):
        """Second review of NEW-322: the screen counted every verified record of the store as the project's."""
        self.fixes("verified", "verified", app=None, project=None)          # written before records kept a scope
        s = self.lm.section()
        self.assertEqual((s["store"]["verified"], s["store"]["unassigned"], self.lm.fixes()), (0, 2, []))

    def test_an_unreadable_store_is_not_recorded_not_zero(self):
        self.lm._learning_store = mock.Mock(side_effect=OSError("gone"))
        s = self.lm.section()
        self.assertIsNone(s["store"]["verified"])
        self.assertIsNone(self.lm.fixes())

    def test_fewer_tests_than_the_threshold_is_too_few_for_a_baseline(self):
        self.finish()
        s = self.lm.section()
        self.assertEqual((s["latest"]["tests"], s["baseline"]["threshold"]), (2, 10))
        self.assertTrue(s["baseline"]["too_few"])
        self.assertEqual(s["baseline"]["message"], "too few test cases to call this a baseline")
        self.p.settings.save({"learning.baseline_cases": 2})
        self.assertFalse(self.lm.section()["baseline"]["too_few"], "the platform setting is the threshold")

    def test_the_trend_is_oldest_first_within_the_period_by_the_build_trends_rule(self):
        self.finish(ended=time.time() - 40 * DAY)
        self.finish(ended=time.time() - 2 * DAY)
        self.finish(ended=time.time() - 1)
        every = self.lm.section(by="day")
        self.assertEqual(len(every["measures"]), 3)
        self.assertEqual([m["at"] for m in every["measures"]], sorted(m["at"] for m in every["measures"]))
        recent = self.lm.section(by="week", days=30)
        self.assertEqual(len(recent["measures"]), 2)
        from qeip.build_review import period_start
        self.assertEqual(recent["measures"][0]["day"], period_start(recent["measures"][0]["at"], "week").isoformat())
        self.assertEqual(recent["latest"]["headline"]["claude_calls"]["per_test_off"], 5)

    def test_builds_since_the_last_measure_say_exactly_which_were_shown_examples_and_which_did_not_record_it(self):
        self.finish(ended=time.time() - 2 * DAY)
        self.built(["t1"], at=time.time() - 3 * DAY)                       # before the measure: not counted
        shown = self.built(["t1", "t2"], at=time.time() - 60)
        none = self.built(["t2"], at=time.time() - 50)
        self.built(["t2"], at=time.time() - 40)                            # an older build: no "examples" recorded
        self.p.store.update_job(shown, summary={"tests": [{"test": "t1", "examples": {"prompts": 3, "ids": 2}},
                                                          {"test": "t2", "examples": {"prompts": 0, "ids": 0}}]})
        self.p.store.update_job(none, summary={"tests": [{"test": "t2", "examples": {"prompts": 0, "ids": 0}}]})
        since = self.lm.section()["since"]
        self.assertEqual((since["builds"], since["recorded"], since["shown"], since["not_recorded"]), (3, 2, 1, 1))
        by_build = {r["build"]: r for r in since["rows"]}
        self.assertEqual((by_build[shown]["shown"], by_build[shown]["recorded"]), (["t1"], True))
        self.assertEqual((by_build[none]["shown"], by_build[none]["recorded"]), ([], True))

    def test_a_build_writes_the_examples_it_was_shown_into_its_report_and_the_summary_keeps_them(self):
        from qeip.ingest import examples_summary
        self.assertIsNone(examples_summary({}), "a build made before: not recorded, never none shown")
        report = {"learning_shown": {"prompts": 3, "stages": {"plan": {"prompts": 1, "ids": ["a"]},
                                                              "locate": {"prompts": 2, "ids": ["a", "b"]}}, "ids": ["a", "b"]}}
        self.assertEqual(examples_summary(report), {"prompts": 3, "ids": 2, "stages": {"plan": 1, "locate": 2}})
        self.assertEqual(examples_summary({"learning_shown": {"prompts": 0, "stages": {}, "ids": []}})["prompts"], 0)


class ScheduleTests(Fixture):
    def setUp(self):
        super().setUp()
        self.built(["t1", "t2"])
        self.fixes("verified")

    def test_it_is_off_by_default_and_a_tick_starts_nothing(self):
        field = next(f for f in SETTINGS_FIELDS if f["key"] == "learning.measure_days")
        self.assertEqual(field["default"], 0)
        self.assertEqual(self.lm.settings(), {"every_days": 0, "tests": 10, "baseline": 10})
        self.assertEqual(self.lm.tick(), {})
        self.assertEqual(self.sent, [])
        self.assertFalse(self.lm.section()["schedule"]["on"])

    def test_every_n_days_it_measures_the_last_built_tests_with_nobody_present(self):
        self.p.settings.save({"learning.measure_days": 7, "learning.measure_tests": 1})
        now = time.time()
        self.assertEqual(self.lm.tick(now), {"default": "job1"})
        kind, argv, options = self.sent[0]
        self.assertEqual(kind, "learning")
        self.assertEqual(options["params"]["tests"], ["t1"], "the last 1 built test")
        self.assertTrue(options["params"]["scheduled"])
        self.assertEqual(self.p.store.rows("audit", {"action": "job_started"})[-1]["actor"], "scheduler")
        self.assertEqual(self.lm.tick(now + 6 * DAY), {}, "not before its days have passed")
        self.p.store.create_job("learning", app="demo", title="m", command=["x"], params={})   # a running one: never twice
        self.assertEqual(self.lm.tick(now + 8 * DAY), {})

    def test_it_refuses_cleanly_at_the_model_limit_and_says_so_once(self):
        self.p.settings.save({"learning.measure_days": 1})
        job = self.p.store.create_job("build", app="demo", title="b", command=["x"])
        self.p.store.update_job(job, status="DONE")
        self.p.store.add_rows("model_calls", [{"job_id": job, "test": "t", "agent": "planner", "model": "claude", "calls": 50,
                                               "recorded_at": time.time()}])
        self.p.usage.set_quota("default", {"calls": 5})
        self.assertEqual(self.lm.tick(), {})
        first = self.lm.refusal()
        self.assertEqual(self.lm.tick(), {})
        self.assertEqual(self.sent, [])
        events = [e for e in self.p.store.rows("events") if e["kind"] == "learning_measure_refused"]
        self.assertEqual(len(events), 1, "said once, not at every look")
        self.assertEqual(self.lm.refusal(), first, "the refused row is not written again for the same reason")
        self.lm.tick()
        self.assertEqual(self.p.store.meta_get(learning_measure.META_REFUSED + "default"), json.dumps(first))
        refused = self.lm.section()["schedule"]["refused"]
        self.assertIn("limit", refused["why"])
        self.p.usage.lift("default", "admin")
        self.assertEqual(self.lm.tick(), {"default": "job1"})
        self.assertIsNone(self.lm.section()["schedule"]["refused"], "cleared once it starts")

    def test_a_restart_does_not_say_it_again_and_a_stored_refusal_is_hidden_once_the_schedule_is_off(self):
        self.p.settings.save({"learning.measure_days": 1})
        self.p.store.create_job("build", app="demo", title="b", command=["x"])
        self.lm.tick()
        again = learning_measure.LearningMeasure(self.p)                    # a restarted platform: nothing remembered
        again.tick()
        events = [e for e in self.p.store.rows("events") if e["kind"] == "learning_measure_refused"]
        self.assertEqual(len(events), 1)
        self.assertIsNotNone(self.lm.section()["schedule"]["refused"])
        self.p.settings.save({"learning.measure_days": 0})
        self.assertIsNone(self.lm.section()["schedule"]["refused"], "a refusal of a schedule that is off is not shown")
        self.assertIsNone(self.lm.refusal())

    def test_it_refuses_cleanly_while_a_build_is_running(self):
        self.p.settings.save({"learning.measure_days": 1})
        self.p.store.create_job("build", app="demo", title="b", command=["x"])
        self.assertEqual(self.lm.tick(), {})
        self.assertEqual(self.sent, [])
        self.assertIn("is running", self.lm.section()["schedule"]["refused"]["why"])
        self.assertIn("Build", self.lm.section()["schedule"]["refused"]["why"])

    def test_a_project_without_built_tests_refuses_with_its_reason(self):
        self.p.settings.save({"learning.measure_days": 1})
        mark = auth.PROJECT.set("other")
        try:
            self.assertEqual(self.lm._tick_project("other", time.time()), None)
            self.assertIn("no test can be measured", self.lm.refusal()["why"])
        finally:
            auth.PROJECT.reset(mark)


class RightsTests(Server):
    """The same rights, project separation and audit as the other build jobs, over the real server."""

    def setUp(self):
        super().setUp()
        for name, role in (("vi", "viewer"), ("ex", self.runner()), ("te", "test_engineer")):
            self.add_user(name, role)
        self.cookies = {n: self.chosen_password(n) for n in ("vi", "ex", "te")}
        self.p.commands.test_cases = lambda: [{"name": "t1", "file": "/c/t1.json"}]

    def test_only_a_role_with_the_build_run_right_can_start_it_but_a_viewer_reads(self):
        status, body, _ = self.call("/api/build/learning/measure", "POST", {"last": 3}, cookie=self.cookies["vi"])
        self.assertEqual(status, 403, body)
        for who in ("vi", "ex", "te"):
            self.assertEqual(self.call("/api/build/learning", cookie=self.cookies[who])[0], 200, who)
        for who in ("ex", "te"):                  # the roles that start builds: past the rights, refused for want of a built test
            status, body, _ = self.call("/api/build/learning/measure", "POST", {"last": 3}, cookie=self.cookies[who])
            self.assertEqual(status, 400, (who, body))
            self.assertIn("no test can be measured", json.dumps(body))
        self.assertEqual(permissions.JOB_PERMS["learning"], "build.run", "stopping it needs the same right")

    def test_the_store_lists_and_counts_only_what_the_projects_builds_are_shown(self):
        """Second review of NEW-322: two projects share one store (projects from before workspaces) and one
        application name; the screen listed and counted every verified record, another project's labels included."""
        store = load_pipeline_module(SRC / "learning_store.py")
        self.p.learning_measure._learning_store = lambda: store
        folder = self.p.learning_measure.store_folder()
        folder.mkdir(parents=True, exist_ok=True)
        beta, empty = (self.p.projects.create(name, workspace=False)["id"] for name in ("Team Beta", "Team Empty"))

        def verified(test, corrected, app, project):
            rid = store.record_fix(test, "f", "locate", {"step": "Click Save"}, "x", corrected, app=app,
                                   project=project, folder=folder)
            store.verify([rid], {"build": "b"}, folder=folder, app=app, project=project)
            return rid

        alpha_id = verified("alpha_login", "button 'Edit'", "Bank", "default")
        beta_id = verified("beta_login", "button 'Payee'", "Bank", beta)
        verified("old_login", "button 'Old'", "", "")                     # kept before records kept a scope
        for project, ids, unassigned in (("default", [alpha_id], 1), (beta, [beta_id], 1), (empty, [], 1)):
            headers = {auth.PROJECT_HEADER: project}
            status, body, _ = self.call("/api/build/learning/fixes", cookie=self.admin, headers=headers)
            self.assertEqual(status, 200, body)
            self.assertEqual(([f["id"] for f in body["fixes"]], body["verified"]), (ids, len(ids)), project)
            listed = json.dumps(body)
            for other in ("alpha_login", "beta_login", "old_login", "'Edit'", "'Payee'", "'Old'"):
                if not any(other in json.dumps(f) for f in body["fixes"]):
                    self.assertNotIn(other, listed, (project, other))
            status, body, _ = self.call("/api/build/learning", cookie=self.admin, headers=headers)
            self.assertEqual(status, 200, body)
            self.assertEqual((body["store"]["verified"], body["store"]["unassigned"]), (len(ids), unassigned), project)

    def test_a_measure_of_one_project_is_not_readable_from_another(self):
        self.p.store.measure_add("default", time.time(), "demo", "j1", ["t1"], 2, {"compared": True, "headline": {}})
        mid = self.p.store.measures("default")[0]["id"]
        self.assertEqual(self.call(f"/api/build/learning/measures/{mid}", cookie=self.cookies["te"])[0], 200)
        self.assertEqual(self.call(f"/api/build/learning/measures/{mid}", cookie=self.cookies["te"],
                                   headers={auth.PROJECT_HEADER: "other"})[0] in (403, 404), True)
        self.assertEqual(self.call("/api/build/learning/measures/99999", cookie=self.cookies["te"])[0], 404)


class SqlAndSettingsTests(unittest.TestCase):
    def test_the_statements_are_named_ones_of_the_queries_file(self):
        text = (Path(learning_measure.__file__).parent / "db" / "sqlite_queries.sql").read_text(encoding="utf-8")
        for name in ("migrate.create_learning_measures", "learning.add", "learning.list", "learning.get", "learning.by_job"):
            self.assertIn(f"-- name: {name}", text)
        self.assertNotRegex(Path(learning_measure.__file__).read_text(encoding="utf-8"), r"\bSELECT\b|\bINSERT\b")

    def test_the_settings_are_a_project_s_own_and_the_schedule_is_off(self):
        from qeip.config import is_project_setting
        for key in ("learning.measure_days", "learning.measure_tests", "learning.baseline_cases"):
            self.assertTrue(is_project_setting(key))
        defaults = {f["key"]: f["default"] for f in SETTINGS_FIELDS if f["key"].startswith("learning.")}
        self.assertEqual(defaults, {"learning.measure_days": 0, "learning.measure_tests": 10, "learning.baseline_cases": 10})

    def test_the_schema_is_upgraded_with_the_table(self):
        from qeip import store as store_mod
        self.assertIn((16, store_mod._m15_learning_measures), store_mod.MIGRATIONS)   # 15 is the request counts (NEW-82)
        self.assertIn("learning", __import__("qeip.jobs", fromlist=["LANES"]).LANES, "a pipeline job: it waits for a build")


if __name__ == "__main__":
    unittest.main()
