"""
Unit tests of the replay harness (replay_builds.py), beside test_model_limits.py: the build command
and settings it writes, model call totals from the usage logs, the decisions read back from step
plans and the comparison of two replays. No build is run: the process runner is faked.

    python -m unittest agent.tests.test_unit_replay_builds -v
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import build_common  # noqa: E402
import replay_builds as rb  # noqa: E402


def write_plan(folder, test, steps):
    path = Path(folder) / test / "step_plan.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"steps": steps}), encoding="utf-8")


def write_usage(folder, test, rows, under="logs"):
    path = Path(folder) / test / under / "model_usage.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(row if isinstance(row, str) else json.dumps(row) + "\n" for row in rows), encoding="utf-8")



def fake_process(fake):
    """The builds' process runner (build_common.run_process, the one way a stage command runs: replay_builds.build
    goes through run_logged) replaced by fake(command, stdout, stderr, env) -> exit code; no command is run."""

    def run(command, log, timeout=None, env=None, cwd=None):
        return fake(command, log, log, env)
    return mock.patch.object(build_common, "run_process", side_effect=run)


class TreePython(unittest.TestCase):
    def test_a_posix_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            own = Path(tmp) / ".venv" / "bin" / "python"
            own.parent.mkdir(parents=True)
            own.write_text("", encoding="utf-8")
            self.assertEqual(rb.tree_python(tmp), own)

    def test_windows_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            for part in (("Scripts", "python.exe"), ("bin", "python")):
                path = Path(tmp, ".venv", *part)
                path.parent.mkdir(parents=True)
                path.write_text("", encoding="utf-8")
            self.assertEqual(rb.tree_python(tmp).name, "python.exe")

    def test_a_folder_named_python_is_not_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".venv" / "bin" / "python").mkdir(parents=True)
            self.assertEqual(rb.tree_python(tmp), Path(sys.executable))


class Commands(unittest.TestCase):
    def test_build_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            command = rb.build_command(tmp, "cases/t1.json", "out", "crawl", "")
            self.assertEqual(command[0], str(Path(sys.executable)))
            self.assertEqual(command[1], str(Path(tmp) / "agent" / "src" / "orchestrator.py"))
            self.assertEqual(command[2:], ["--test-case", "cases/t1.json", "--run", "none",
                                           "--out", str(Path("out") / "t1"), "--output-dir", "out",
                                           "--scans-dir", "crawl"],
                             "the interim files in the replay's folder, never the tree's own generated folder")
            named = rb.build_command(tmp, "cases/Some test/test_case.json", "out", "crawl", "")
            self.assertEqual(named[named.index("--out") + 1], str(Path("out") / "Some test"),
                             "a test_case.json is named by its folder, as the orchestrator names it")
            with_framework = rb.build_command(tmp, "t.json", "o", "c", "fw", "playwright-ts")
            self.assertEqual(with_framework[-4:], ["--framework", "fw", "--framework-targets", "playwright-ts"])
            self.assertIn("none", with_framework, "never runs against the application")

    def test_a_replay_publishes_into_its_own_folder_and_the_framework_map_is_named_not_assumed(self):
        """NEW-77: the replay never writes into the project's framework (the orchestrator's default Apps folder), and
        the framework map it builds for is the one named (--framework-target), whatever the framework."""
        with tempfile.TemporaryDirectory() as tmp:
            command = rb.build_command(tmp, "t.json", "o", "c", "fw", "robot")
            self.assertEqual(command[command.index("--apps-dir") + 1], str(Path("o") / rb.APPS_FOLDER))
            self.assertEqual(command[-4:], ["--framework", "fw", "--framework-targets", "robot"])
            self.assertNotIn("--apps-dir", rb.build_command(tmp, "t.json", "o", "c", ""), "no framework: nothing to publish")
            with self.assertRaises(ValueError):          # never a framework assumed by name
                rb.build_command(tmp, "t.json", "o", "c", "fw")
            with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rb.main(["learning", "--tree", tmp, "--out", tmp, "--crawl", "c", "--framework", "fw", "t.json"])
            for name in ("build", "learning", "rules"):      # the option is on every command that builds
                shown = io.StringIO()
                with redirect_stdout(shown), self.assertRaises(SystemExit):
                    rb.main([name, "--help"])
                self.assertIn("--framework-target", shown.getvalue(), name)

    def test_overrides_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = rb.overrides_file(Path(tmp) / "new", "fix")
            settings = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(list(settings), ["supervisor.py"])
        self.assertEqual(settings["supervisor.py"], {f"SUPERVISE_{stage}": "fix" for stage in rb.STAGES})

    def test_build_runs_each_case_with_the_settings(self):
        seen = []

        def fake_call(command, stdout, stderr, env):
            seen.append((command, env["QE_AGENT_OVERRIDES"], env["PYTHONIOENCODING"]))
            stdout.write("built\n")
            return 0 if len(seen) == 1 else 3

        with tempfile.TemporaryDirectory() as tmp:
            with fake_process(fake_call), redirect_stdout(io.StringIO()) as out:
                done = rb.build(tmp, tmp, "off", ["a/t1.json", "b/t2.json"], "crawl", "")
            summary = json.loads((Path(tmp) / "replay_summary.json").read_text(encoding="utf-8"))
            log = (Path(tmp) / "t1.build.log").read_text(encoding="utf-8")
            self.assertTrue(log.startswith("$ ") and log.endswith("built\n"), "the command line, then its output")
        self.assertEqual({name: entry["code"] for name, entry in done.items()}, {"t1": 0, "t2": 3})
        self.assertEqual(summary["t2"]["code"], 3)
        self.assertIsNone(done["t1"]["models"])
        self.assertEqual(seen[0][1], str(Path(tmp) / "overrides.json"))
        self.assertEqual(seen[0][2], "utf-8")
        self.assertIn("t1: exit 0", out.getvalue())
        self.assertIn("0 model calls", out.getvalue())


class ModelCalls(unittest.TestCase):
    def test_only_the_tests_own_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_usage(tmp, "t1", [{"stage": "plan", "total_tokens": 10, "seconds": 1.0},
                                    "not json\n",
                                    {"total_tokens": 5, "seconds": 0.5}])
            write_usage(tmp, "t1", [{"stage": "plan", "total_tokens": 999}], under="other")
            write_usage(tmp, "t10", [{"stage": "plan", "total_tokens": 999}])
            calls = rb.model_calls(tmp, "t1")
        self.assertEqual((calls["calls"], calls["total_tokens"], calls["seconds"]), (2, 15, 1.5))
        self.assertEqual(set(calls["by_stage"]), {"plan", "-"}, "a call without a stage is '-'")
        self.assertEqual(set(calls["by_backend"]), {"local"}, "without a backend: the local model")
        self.assertEqual(calls["failed_calls"], 0)
        # The local model's failed calls are never logged: not recorded, not 0 (Claude's are logged).
        self.assertEqual(calls["failed_calls_by_backend"], {"local": rb.NOT_RECORDED, "claude": 0})


class Decisions(unittest.TestCase):
    def test_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_plan(tmp, "t1", [{"step": 1, "page": "Home", "element": {"key": "save"}, "scan": 2},
                                   {"step": 2, "label": "2.1"}])
            self.assertEqual(rb.decisions(tmp), {"t1": {"1": ("Home", "save", 2), "2.1": (None, None, None)}})
            self.assertEqual(rb.decisions(Path(tmp) / "none"), {})

    def test_compare(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            write_plan(a, "t1", [{"step": 1, "page": "Home", "element": {"key": "save"}},
                                 {"step": 2, "page": "Application"}, {"step": 3, "page": "Cart"}])
            write_plan(b, "t1", [{"step": 1, "page": "Home", "element": {"key": "save2"}},
                                 {"step": 2, "page": "Cart"}, {"step": 4, "page": "Cart"}])
            write_plan(a, "only_a", [])
            lines = rb.compare(a, b)
        self.assertEqual(lines[0], "t1: 3 steps, 2 decided differently, no page 1 -> 0")
        self.assertEqual(lines[1], "    step 1: ('Home', 'save', None) -> ('Home', 'save2', None)")
        self.assertEqual(lines[2], "    step 2: ('Application', None, None) -> ('Cart', None, None)")
        self.assertEqual(len(lines), 3, "a test in one replay only is not compared")

    def test_main_compare_prints(self):
        with tempfile.TemporaryDirectory() as a:
            write_plan(a, "t1", [{"step": 1, "page": "Home"}])
            with redirect_stdout(io.StringIO()) as out:
                rb.main(["compare", a, a])
        self.assertEqual(out.getvalue().strip(), "t1: 1 steps, 0 decided differently, no page 0 -> 0")

    def test_main_rejects_an_unknown_supervise_mode(self):
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            rb.main(["build", "--tree", ".", "--out", "o", "--crawl", "c", "--supervise", "maybe", "t.json"])


# ============================================================
# Evaluation (RUL-13): quality and cost per stage, before / after / difference
# ============================================================

def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def write_build(folder, test, located, placed, usage, plan_seconds=2.0, reuse=None, not_automated=0, report=True):
    """One test's build folder: 4 steps, `located` of them found and `placed` on a page; usage rows."""

    steps = [{"step": i, "capability": f"Do {i}", "action_type": "CLICK" if i != 4 else "UNKNOWN",
              "status": "MATCH" if i <= located else "NO_MATCH", "page": "Form" if i <= placed else "Application"}
             for i in range(1, 5)]
    write_json(Path(folder) / test / "step_plan.json", {"steps": steps})
    if report:
        plan = {"seconds": plan_seconds, "status": "OK"}
        if reuse is not None:
            plan["framework_reuse"] = [{"step": n} for n in range(reuse)]
        write_json(Path(folder) / test / "run_report.json",
                   {"build": "b2", "model_usage": None,
                    "stages": {"plan": plan, "locate": {"seconds": 5.0, "status": "OK"},
                               "pages": {"seconds": 1.0, "status": "OK", "note": "reused"}}})
    parts = {"steps": [{"step": i, "keyword": f"Do {i}", **({"not_automated": "NO_MATCH"} if i <= not_automated else {})}
                       for i in range(1, 5)]}
    write_json(Path(folder) / test / "generated_test.parts.json", parts)
    if usage is not None:
        write_usage(folder, test, usage)


def same_settings(*folders, **changes):
    settings = rb.settings_of("off", "crawl", "", {"supervisor.py": {}}, env={"QE_LOCAL_MODEL": "qwen", **changes})
    for folder in folders:
        write_json(Path(folder) / rb.SETTINGS_FILE, settings)


LOCAL = {"stage": "plan", "backend": "local", "model": "qwen", "total_tokens": 100, "seconds": 2.0, "build": "b2"}
CLAUDE = {"stage": "locate", "backend": "claude", "model": "c", "total_tokens": 50, "seconds": 4.0, "build": "b2"}


class Evaluate(unittest.TestCase):

    def test_local_failed_calls_are_not_recorded_unless_the_log_holds_one(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            same_settings(a, b)
            write_build(a, "t1", 1, 1, [LOCAL, CLAUDE])
            # The after build's log holds a local failure line (stage locate): its local failures are recorded.
            write_build(b, "t1", 1, 1, [LOCAL, CLAUDE, dict(LOCAL, stage="locate", done_reason="error")])
            result = rb.evaluate(a, b)
            lines = rb.evaluation_lines(result)
        t1 = result["tests"]["t1"]
        self.assertEqual(t1["plan"]["local_failed_calls"],
                         {"before": rb.NOT_RECORDED, "after": 0, "difference": rb.NOT_RECORDED}, "never 0 unlogged")
        self.assertEqual(t1["locate"]["local_failed_calls"]["after"], 1)
        self.assertEqual(t1["locate"]["claude_failed_calls"], {"before": 0, "after": 0, "difference": 0},
                         "Claude's failed calls are logged: 0 is a figure")
        self.assertIn("t1 plan local_failed_calls (before)", result["not_recorded"])
        self.assertNotIn("t1 plan local_failed_calls (after)", result["not_recorded"])
        self.assertTrue(any(line.startswith("Not recorded (") and "t1 plan local_failed_calls (before)" in line
                            for line in lines))
        self.assertNotIn("local_failed_calls", result["total"].get("plan", {}))

    def test_quality_and_cost_per_stage_before_after_and_difference(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            same_settings(a, b)
            old_run = dict(LOCAL, build="b1", total_tokens=999)          # an earlier build in the same log: left out
            write_build(a, "t1", located=2, placed=1, usage=[LOCAL, LOCAL, CLAUDE, old_run], reuse=0)
            write_build(b, "t1", located=3, placed=3, usage=[LOCAL, dict(CLAUDE, done_reason="error")], reuse=1,
                        plan_seconds=1.5, not_automated=1)
            result = rb.evaluate(a, b)
        self.assertTrue(result["settings"]["compared"])
        t1 = result["tests"]["t1"]
        self.assertEqual(t1["plan"]["understood"], {"before": 3, "after": 3, "difference": 0}, "UNKNOWN: not understood")
        self.assertEqual(t1["plan"]["reused_keywords"], {"before": 0, "after": 1, "difference": 1})
        self.assertEqual(t1["locate"]["located"], {"before": 2, "after": 3, "difference": 1})
        self.assertEqual(t1["pages"]["placed"], {"before": 1, "after": 3, "difference": 2})
        self.assertEqual(t1["pages"]["stage_reused"]["difference"], "same")
        self.assertEqual(t1["generate"]["automated"], {"before": 4, "after": 3, "difference": -1})
        self.assertEqual(t1["plan"]["local_calls"], {"before": 2, "after": 1, "difference": -1})
        self.assertEqual(t1["plan"]["local_tokens"], {"before": 200, "after": 100, "difference": -100})
        self.assertEqual(t1["plan"]["seconds"], {"before": 2.0, "after": 1.5, "difference": -0.5})
        self.assertEqual(t1["locate"]["claude_failed_calls"], {"before": 0, "after": 1, "difference": 1})
        self.assertEqual(t1["locate"]["claude_seconds"], {"before": 4.0, "after": 4.0, "difference": 0.0})
        self.assertEqual(result["total"]["locate"]["located"]["difference"], 1)
        self.assertEqual(result["total"]["plan"]["local_tokens"], {"before": 200, "after": 100, "difference": -100,
                                                                    "tests": 1})

    def test_a_build_marked_as_logging_local_failures_records_zero_not_unrecorded(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            same_settings(a, b)
            write_build(a, "t1", 1, 1, [LOCAL, CLAUDE])
            write_build(b, "t1", 1, 1, [LOCAL, CLAUDE])
            (Path(b) / rb.LOGGED_MARK).write_text("x", encoding="utf-8")
            plan = rb.evaluate(a, b)["tests"]["t1"]["plan"]
        self.assertEqual(plan["local_failed_calls"],
                         {"before": rb.NOT_RECORDED, "after": 0, "difference": rb.NOT_RECORDED})
        with tempfile.TemporaryDirectory() as tmp:
            write_usage(tmp, "t1", [LOCAL])
            self.assertEqual(rb.model_calls(tmp, "t1")["failed_calls_by_backend"]["local"], rb.NOT_RECORDED)
            (Path(tmp) / rb.LOGGED_MARK).write_text("x", encoding="utf-8")
            self.assertEqual(rb.model_calls(tmp, "t1")["failed_calls_by_backend"]["local"], 0)

    def test_a_figure_not_recorded_is_said_and_listed_never_zero(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            same_settings(a, b)
            write_build(a, "t1", located=2, placed=2, usage=None, report=False)     # an older build: no report
            write_build(b, "t1", located=2, placed=2, usage=[LOCAL])
            result = rb.evaluate(a, b)
            lines = rb.evaluation_lines(result)
        plan = result["tests"]["t1"]["plan"]
        self.assertEqual(plan["local_calls"], {"before": rb.NOT_RECORDED, "after": 1, "difference": rb.NOT_RECORDED})
        self.assertEqual(plan["seconds"]["before"], rb.NOT_RECORDED)
        self.assertEqual(plan["understood"]["difference"], 0, "the step plan is there: recorded")
        self.assertIn("t1 plan local_calls (before)", result["not_recorded"])
        self.assertTrue(any(line.startswith("Not recorded (") and "t1 plan seconds (before)" in line for line in lines))
        self.assertNotIn("local_calls", result["total"].get("plan", {}), "a total only over figures both recorded")

    def test_runs_with_other_settings_are_refused_unless_asked_then_warned_loudly(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            same_settings(a)
            same_settings(b, QE_LOCAL_MODEL="other")
            write_build(a, "t1", 1, 1, [LOCAL])
            write_build(b, "t1", 1, 1, [LOCAL])
            refused = rb.evaluate(a, b)
            with redirect_stdout(io.StringIO()) as out:
                code = rb.main(["evaluate", a, b])
            allowed = rb.evaluate(a, b, allow_different=True)
            lines = rb.evaluation_lines(allowed)
        self.assertFalse(refused["settings"]["compared"])
        self.assertEqual(refused["tests"], {})
        self.assertEqual(code, 2)
        self.assertIn("NOT BUILT WITH THE SAME SETTINGS", out.getvalue())
        self.assertIn("QE_LOCAL_MODEL: qwen -> other", out.getvalue())
        self.assertTrue(allowed["tests"])
        self.assertTrue(lines[0].startswith("WARNING:") and lines[-1].startswith("WARNING:"), "first and last")

    def test_settings_not_recorded_are_refused(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            same_settings(a)
            result = rb.evaluate(a, b)
        self.assertFalse(result["settings"]["compared"])
        self.assertEqual(result["settings"]["not_recorded"], [str(Path(b) / rb.SETTINGS_FILE)])

    def test_the_models_called_are_a_setting_too(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            same_settings(a, b)
            write_build(a, "t1", 1, 1, [LOCAL])
            write_build(b, "t1", 1, 1, [dict(LOCAL, model="bigger")])
            differences, missing = rb.settings_differences(a, b)
        self.assertEqual((differences, missing), (["models called: local: qwen -> local: bigger"], []))

    def test_build_keeps_its_settings_and_never_a_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"QE_LOCAL_MODEL": "qwen", "ANTHROPIC_API_KEY": "sk-secret", "PATH": "x", "QE_STAGE": "plan"}
            with mock.patch.dict(os.environ, env), fake_process(lambda command, stdout, stderr, env: 0), \
                    redirect_stdout(io.StringIO()):
                rb.build(tmp, tmp, "fix", ["t1.json"], "crawl", "")
            settings = json.loads((Path(tmp) / rb.SETTINGS_FILE).read_text(encoding="utf-8"))
        self.assertEqual(settings["supervise"], "fix")
        self.assertEqual(settings["environment"]["QE_LOCAL_MODEL"], "qwen")
        self.assertEqual(settings["environment"]["ANTHROPIC_API_KEY"], "(set)")
        self.assertNotIn("QE_STAGE", settings["environment"])
        self.assertNotIn("PATH", settings["environment"])


APP = "Shop"        # the application a learning replay builds for (its --framework): only its corrections count
DRAFT = {"key": "draftLink", "tag": "a", "role": "link", "text": "Save draft", "section": {"role": "contentinfo"}}
SAVE = {"key": "saveButton", "tag": "button", "role": "button", "text": "Save", "section": {"role": "dialog",
                                                                                           "label": "Edit"}}


class Learning(unittest.TestCase):
    """The measure of learning (RUL-07): learning off, then on, with the same settings; stubbed builds (no model):
    the "on" build decides as its prompt's verified correction says, at the cost of a longer prompt."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.store, self.out = root / "store", root / "replay"
        import learning_store
        self.learning_store = learning_store
        # A correction of another test's step, verified by its passing run; and one of t1 itself.
        for test, step in (("other", "Click Save in the Edit dialog of the profile"), ("t1", "Click Save")):
            rid = learning_store.record_fix(test, "1|choose|saveButton||", "locate", {"step": step, "action": "Click"},
                                            "a link 'Save draft' in contentinfo", "button 'Save' in dialog 'Edit'",
                                            folder=self.store, app=APP)
            learning_store.verify([rid], {"build": "b0", "run": "live"}, folder=self.store, app=APP)
        # NEW-322: another application's correction of the same step and label is never shown or measured here
        rid = learning_store.record_fix("another", "1|choose|saveButton||", "locate",
                                        {"step": "Click Save in the Edit dialog of the account", "action": "Click"},
                                        "a link 'Save draft' in contentinfo", "button 'Save' in dialog 'Payee'",
                                        folder=self.store, app="Bank")
        learning_store.verify([rid], {"build": "b0", "run": "live"}, folder=self.store, app="Bank")
        self.seen, self.prompts = [], {}

    def tearDown(self):
        self._tmp.cleanup()

    def fake_build(self, command, stdout, stderr, env):
        overrides = json.loads(Path(env["QE_AGENT_OVERRIDES"]).read_text(encoding="utf-8"))
        mode = overrides[rb.LEARNING_FILE]["LEARNING"]
        self.seen.append((mode, overrides, env.get(self.learning_store.DIR_ENV)))
        out = Path(command[command.index("--output-dir") + 1]) / Path(command[command.index("--test-case") + 1]).stem
        # The locate prompt as the build's process would make it with these settings (the stand-in model then
        # answers as a verified correction in its prompt says).
        import locator_agent
        step = {"step": 1, "action": "Click", "action_type": "CLICK", "description": "Click Save in the Edit dialog"}
        with mock.patch.multiple(self.learning_store, LEARNING=mode, HOLD_OUT_TEST=True, MEANING="off"),                 mock.patch.dict(os.environ, {self.learning_store.DIR_ENV: env[self.learning_store.DIR_ENV],
                                             self.learning_store.TEST_ENV: out.name,
                                             # as the orchestrator gives its stages the build's --framework APP
                                             self.learning_store.APP_ENV: command[command.index("--framework") + 1]}):
            self.prompts[mode] = locator_agent.build_decide_prompt(step, [DRAFT, SAVE])
        chosen = SAVE if "right: button 'Save' in dialog 'Edit'" in self.prompts[mode] else DRAFT
        write_json(out / "step_plan.json", {"steps": [{"step": 1, "label": "1", "action": "Click",
                                                       "action_type": "CLICK", "capability": "Save Edit",
                                                       "description": "Click Save in the Edit dialog",
                                                       "status": "MATCH", "selected_key": chosen["key"],
                                                       "element": chosen, "page": "Editor"}]})
        write_json(out / "merged_elements.json", {"elements": [DRAFT, SAVE]})
        write_json(out / "run_report.json", {"build": "b", "stages": {"locate": {"seconds": 3.0, "status": "OK"}}})
        write_usage(out.parent, out.name, [{"stage": "locate", "backend": "local", "model": "qwen", "build": "b",
                                            "total_tokens": 900 if mode == "on" else 700, "seconds": 2.0}])
        return 0

    def test_both_modes_are_built_alike_and_compared(self):
        with fake_process(self.fake_build), \
                redirect_stdout(io.StringIO()):
            result = rb.learning("tree", self.out, "off", ["cases/t1.json"], "crawl", APP, store=self.store,
                                 framework_target="robot")
        lines = rb.evaluation_lines(result)
        self.assertEqual([mode for mode, _, _ in self.seen], ["off", "on"])
        self.assertNotIn("CORRECTED EARLIER ANSWERS", self.prompts["off"])
        self.assertIn("- step: Click Save in the Edit dialog of the profile [Click]", self.prompts["on"])
        self.assertNotIn("- step: Click Save [Click]", self.prompts["on"], "the test's own correction is held out")
        self.assertNotIn("Payee", self.prompts["on"], "NEW-322: another application's correction is never shown")
        self.assertEqual(result["settings"]["differences"], [])
        self.assertEqual(json.loads((self.out / "learning-on" / rb.SETTINGS_FILE).read_text(encoding="utf-8"))
                         ["learning_store"]["verified"], 2, "the replay's application's verified corrections only")
        off, on = self.seen[0][1], self.seen[1][1]
        self.assertEqual(off[rb.LEARNING_FILE], {"LEARNING": "off", "HOLD_OUT_TEST": True})
        self.assertEqual(on[rb.LEARNING_FILE], {"LEARNING": "on", "HOLD_OUT_TEST": True})
        self.assertEqual(off["supervisor.py"], on["supervisor.py"])
        self.assertEqual({store for _, _, store in self.seen}, {str(self.store.resolve())})
        self.assertTrue(result["settings"]["compared"])
        self.assertEqual(result["settings"]["differences"], [])
        self.assertEqual(result["settings"]["varied"], ["LEARNING: off -> on"])
        self.assertIn("Varied on purpose (the only setting allowed to differ): LEARNING: off -> on", lines)
        locate = result["tests"]["t1"]["locate"]
        self.assertEqual(locate["corrections_held"], {"before": 0, "after": 1, "difference": 1})
        self.assertEqual(locate["mistakes_repeated"], {"before": 1, "after": 0, "difference": -1})
        self.assertEqual(locate["local_tokens"], {"before": 700, "after": 900, "difference": 200}, "the cost")
        self.assertEqual(result["tests"]["t1"]["plan"]["corrections_held"]["after"], rb.NOT_RECORDED,
                         "no plan correction of t1: not recorded, never 0")

    def test_any_other_difference_still_refuses_the_comparison(self):
        with fake_process(self.fake_build), \
                redirect_stdout(io.StringIO()):
            rb.build("tree", self.out / "a", "off", ["cases/t1.json"], "crawl", APP, learning="off", store=self.store,
                     framework_target="robot")
            rid = self.learning_store.record_fix("t2", "x", "locate", {"step": "s"}, "a", "b", folder=self.store,
                                                 app=APP)
            self.learning_store.verify([rid], {"build": "b"}, folder=self.store, app=APP)       # the store changed between
            rb.build("tree", self.out / "b", "off", ["cases/t1.json"], "crawl", APP, learning="on", store=self.store,
                     framework_target="robot")
        changed = rb.evaluate(self.out / "a", self.out / "b", varied=(rb.LEARNING_SWITCH,))
        self.assertFalse(changed["settings"]["compared"])
        self.assertTrue(any(d.startswith("learning_store:") for d in changed["settings"]["differences"]))
        unvaried = rb.evaluate(self.out / "a", self.out / "b")
        self.assertTrue(any('"LEARNING": "off"' in d for d in unvaried["settings"]["differences"]),
                        "the switch differs unless it is the one varied")


    def test_another_applications_corrections_are_no_difference_and_not_measured(self):
        """NEW-322: a replay stays per application - a correction of another application, verified between the two
        builds, is no difference in the store's settings, and evaluate measures only the replay's application's."""
        with fake_process(self.fake_build), redirect_stdout(io.StringIO()):
            rb.build("tree", self.out / "a", "off", ["cases/t1.json"], "crawl", APP, learning="off", store=self.store,
                     framework_target="robot")
            rid = self.learning_store.record_fix("t1", "2|choose|other||", "locate", {"step": "Click Save"}, "a", "b",
                                                 folder=self.store, app="Bank")
            self.learning_store.verify([rid], {"build": "b"}, folder=self.store, app="Bank")
            rb.build("tree", self.out / "b", "off", ["cases/t1.json"], "crawl", APP, learning="on", store=self.store,
                     framework_target="robot")
        result = rb.evaluate(self.out / "a", self.out / "b", varied=(rb.LEARNING_SWITCH,), store=self.store)
        self.assertTrue(result["settings"]["compared"], result["settings"])
        mine = [r["id"] for r in self.learning_store.app_records(APP, self.store) if r["test"] == "t1"]
        with mock.patch.object(rb, "learned", wraps=rb.learned) as learned:
            rb.evaluate(self.out / "a", self.out / "b", varied=(rb.LEARNING_SWITCH,), store=self.store)
        measured = {r["id"] for call in learned.call_args_list for r in call.args[2]}
        self.assertNotIn(rid, measured, "another application's correction of the same test is not measured")
        self.assertTrue(set(mine) <= measured)

    def test_a_replay_of_one_project_measures_only_that_projects_corrections(self):
        """Review of NEW-322: projects that share the agent's folders share one store and can build one application
        name; a replay names its project (--project, QE_LEARNING_PROJECT for its builds) and its store's settings and
        measures are that project's application's only."""
        made = {}
        for project, fix in (("alpha", "3|choose|alpha||"), ("beta", "4|choose|beta||")):
            made[project] = self.learning_store.record_fix("t1", fix, "locate", {"step": "Click Save"}, "a", project,
                                                           folder=self.store, app=APP, project=project)
            self.learning_store.verify([made[project]], {"build": "b"}, folder=self.store, app=APP, project=project)
        alpha, beta = (rb.store_state(self.store, APP, p) for p in ("alpha", "beta"))
        self.assertEqual((alpha["verified"], beta["verified"]), (1, 1))
        self.assertNotEqual(alpha["verified_sha256"], beta["verified_sha256"])
        with fake_process(self.fake_build), redirect_stdout(io.StringIO()):
            rb.build("tree", self.out / "a", "off", ["cases/t1.json"], "crawl", APP, learning="off", store=self.store,
                     framework_target="robot", project="alpha")
            rb.build("tree", self.out / "b", "off", ["cases/t1.json"], "crawl", APP, learning="on", store=self.store,
                     framework_target="robot", project="alpha")
        settings = json.loads((self.out / "a" / rb.SETTINGS_FILE).read_text(encoding="utf-8"))
        self.assertEqual(settings["environment"].get(self.learning_store.PROJECT_ENV), "alpha", "its builds' project")
        self.assertEqual(settings["learning_store"]["verified"], 1)
        with mock.patch.object(rb, "learned", wraps=rb.learned) as learned:
            result = rb.evaluate(self.out / "a", self.out / "b", varied=(rb.LEARNING_SWITCH,), store=self.store)
        self.assertTrue(result["settings"]["compared"], result["settings"])
        measured = {r["id"] for call in learned.call_args_list for r in call.args[2]}
        self.assertIn(made["alpha"], measured)
        self.assertNotIn(made["beta"], measured, "another project's correction of the same application is not measured")
        with mock.patch.object(rb, "learning", return_value={"settings": {"compared": True}}) as replay, \
                mock.patch.object(rb, "evaluation_lines", return_value=[]), redirect_stdout(io.StringIO()):
            rb.main(["learning", "--tree", "tree", "--out", str(self.out), "--crawl", "crawl", "--framework", APP,
                     "--framework-target", "robot", "--project", "beta", "cases/t1.json"])
        self.assertEqual(replay.call_args.args[-1], "beta", "the command line's project reaches the builds")

    def test_a_learning_replay_names_its_application(self):
        with self.assertRaises(ValueError):
            rb.learning("tree", self.out, "off", ["cases/t1.json"], "crawl", "  ", store=self.store)
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            rb.main(["learning", "--tree", "tree", "--out", str(self.out), "--crawl", "crawl", "cases/t1.json"])


class Rules(unittest.TestCase):
    """The measure of the hand-written rule blocks (RUL-08): every rule on, then each block off from a copy of the
    "on" builds; stubbed builds (no model): a build decides by the switch it is given, as the stage would."""

    ELEMENTS = {"right": {"key": "saveButton", "tag": "button", "role": "button", "text": "Save"},
                "wrong": {"key": "saveDraft", "tag": "a", "role": "link", "text": "Save draft"}}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.seen = []

    def tearDown(self):
        self._tmp.cleanup()

    def fake_build(self, command, stdout, stderr, env):
        overrides = json.loads(Path(env["QE_AGENT_OVERRIDES"]).read_text(encoding="utf-8"))
        switch = (overrides.get("locator_agent.py") or {}).get("RULE_NAMED_PLACE", True)
        out = Path(command[command.index("--out") + 1])
        crawl = command[command.index("--scans-dir") + 1]
        self.seen.append((out.parent.name, out.name, crawl, overrides))
        seeded = (out / "step_plan.json").exists()
        chosen = self.ELEMENTS["right" if switch else "wrong"]
        write_json(out / "step_plan.json", {"steps": [{"step": 1, "label": "1", "action_type": "CLICK",
                                                       "capability": "Save", "description": "Click Save",
                                                       "status": "MATCH", "element": chosen, "page": "Editor"}]})
        build = f"b{len(self.seen)}"
        stages = {"route": {"seconds": 0, "status": "OK", "note": "reused"} if seeded else
                  {"seconds": 7.0, "status": "OK"}, "locate": {"seconds": 3.0, "status": "OK"}}
        write_json(out / "run_report.json", {"build": build, "stages": stages})
        rows = [{"stage": "locate", "backend": "local", "model": "qwen", "build": build,
                 "total_tokens": 500 if switch else 800, "seconds": 2.0}]
        if not seeded:
            rows.append({"stage": "route", "backend": "local", "model": "qwen", "build": build, "total_tokens": 40,
                         "seconds": 1.0})
        log = out / "logs" / "model_usage.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as handle:
            handle.write("".join(json.dumps(row) + "\n" for row in rows))
        return 0

    def test_each_block_off_against_all_on(self):
        cases = self.root / "cases.json"
        write_json(cases, [{"test_case": "a/t1.json", "crawl": "crawl-one"},
                           {"test_case": "b/Second/test_case.json", "crawl": "crawl-two"}])
        reference = self.root / "earlier"
        import run_repair
        write_json(reference / "t1" / "proven_elements.json", {"steps": {"1": {
            "text": "Click Save", "key": "saveButton", "identity": run_repair.identity_of(self.ELEMENTS["right"])}}})
        with fake_process(self.fake_build), redirect_stdout(io.StringIO()):
            code = rb.main(["rules", "--tree", "tree", "--out", str(self.root / "replay"), "--cases", str(cases),
                            "--blocks", "named_place", "--reference", str(reference),
                            "--json", str(self.root / "rules.json")])
        report = json.loads((self.root / "rules.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual([(folder, test, crawl) for folder, test, crawl, _ in self.seen],
                         [("rules-on", "t1", "crawl-one"), ("rules-on", "Second", "crawl-two"),
                          ("rules-off-named_place", "t1", "crawl-one"),
                          ("rules-off-named_place", "Second", "crawl-two")], "each test with its own crawl")
        self.assertNotIn("locator_agent.py", self.seen[0][3], "all on: no switch set, the defaults")
        self.assertEqual(self.seen[2][3]["locator_agent.py"], {"RULE_NAMED_PLACE": False})
        self.assertEqual(self.seen[0][3]["supervisor.py"], self.seen[2][3]["supervisor.py"])
        block = report["blocks"]["named_place"]
        evaluation, summary = block["evaluation"], block["summary"]
        self.assertTrue(evaluation["settings"]["compared"], evaluation["settings"]["differences"])
        self.assertEqual(evaluation["settings"]["varied"], ["RULE_NAMED_PLACE: not recorded -> False"])
        t1 = evaluation["tests"]["t1"]
        self.assertEqual(t1["locate"]["proven_steps"], {"before": 1, "after": 1, "difference": 0})
        self.assertEqual(t1["locate"]["correct"], {"before": 1, "after": 0, "difference": -1}, "the proven element")
        self.assertEqual(t1["locate"]["located"]["difference"], 0, "located either way: only the proof tells")
        self.assertEqual(evaluation["tests"]["Second"]["locate"]["correct"]["before"], rb.NOT_RECORDED,
                         "no proof for that test: not recorded, never 0")
        self.assertEqual(t1["route"]["local_tokens"], {"before": 40, "after": 40, "difference": 0},
                         "a reused stage costs what it cost in the 'on' build")
        self.assertEqual(t1["locate"]["local_tokens"], {"before": 500, "after": 800, "difference": 300})
        self.assertIn("t1 route", evaluation["reused_cost"])
        self.assertTrue(summary["quality_loss"])
        self.assertEqual(summary["lower_with_the_rule_off"], {"t1": ["locate.correct 1 -> 0", "locate.wrong 0 -> 1"]})
        self.assertEqual(summary["quality_on_off"]["locate.correct"], [1, 0])
        self.assertTrue(any("saveButton" in line and "saveDraft" in line for line in summary["steps_decided_otherwise"]))
        lines = rb.rules_lines(report)
        self.assertIn("Block named_place (locator_agent.py RULE_NAMED_PLACE off): QUALITY LOWER with it off",
                      lines)

    def test_an_unknown_block_is_refused(self):
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            rb.main(["rules", "--tree", "t", "--out", "o", "--crawl", "c", "--blocks", "no_such_rule", "x.json"])
        self.assertEqual(rb.rule_blocks(["link_landing", "named_place"]), ["named_place", "link_landing"])

    def test_a_group_switches_its_blocks_off_together_in_one_build(self):
        cases = self.root / "cases.json"
        write_json(cases, [{"test_case": "a/t1.json", "crawl": "crawl-one"}])
        with fake_process(self.fake_build), redirect_stdout(io.StringIO()):
            code = rb.main(["rules", "--tree", "tree", "--out", str(self.root / "replay"), "--cases", str(cases),
                            "--blocks", "named_place+link_landing+step_phrases",
                            "--json", str(self.root / "rules.json")])
        report = json.loads((self.root / "rules.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual([folder for folder, *_ in self.seen],
                         ["rules-on", "rules-off-named_place+link_landing+step_phrases"], "one build for the group")
        self.assertEqual(self.seen[1][3]["locator_agent.py"], {"RULE_NAMED_PLACE": False, "RULE_LINK_LANDING": False})
        self.assertEqual(self.seen[1][3]["qe_common.py"], {"RULE_STEP_PHRASES": False})
        evaluation = report["blocks"]["named_place+link_landing+step_phrases"]["evaluation"]
        self.assertTrue(evaluation["settings"]["compared"], "the group's switches are the settings varied")
        self.assertEqual(len(evaluation["settings"]["varied"]), 3)
        self.assertTrue(report["blocks"]["named_place+link_landing+step_phrases"]["summary"]["steps_decided_otherwise"])
        self.assertEqual(rb.rule_blocks(["link_landing", "named_place+value_cell"]),
                         ["link_landing", "named_place+value_cell"])
        with self.assertRaises(ValueError):
            rb.rule_blocks(["named_place+no_such_rule"])

    def test_keep_on_takes_the_on_builds_as_they_are(self):
        cases = self.root / "cases.json"
        write_json(cases, [{"test_case": "a/t1.json", "crawl": "crawl-one"}])
        args = ["rules", "--tree", "tree", "--out", str(self.root / "replay"), "--cases", str(cases),
                "--blocks", "link_landing", "--keep-on"]
        with fake_process(self.fake_build), redirect_stdout(io.StringIO()):
            rb.main(args)
            self.assertEqual([f for f, *_ in self.seen], ["rules-on", "rules-off-link_landing"],
                             "no 'on' builds yet: built")
            self.seen.clear()
            code = rb.main(args[:-2] + ["value_cell", "--keep-on", "--json", str(self.root / "rules.json")])
        self.assertEqual([f for f, *_ in self.seen], ["rules-off-value_cell"], "the 'on' builds kept, not built again")
        report = json.loads((self.root / "rules.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertTrue(report["blocks"]["value_cell"]["evaluation"]["settings"]["compared"])

    def test_a_page_text_check_moved_onto_another_element_than_the_proven_one_is_a_loss(self):
        """'located' and 'correct' do not move when a check of the page's text becomes a match on an element the
        live run did not prove: 'wrong' does, and it is a loss."""
        import run_repair
        proof = {"steps": {"1": {"text": "Verify the total is 5", "identity": run_repair.identity_of(
            self.ELEMENTS["right"])}}}
        on = [{"label": "1", "description": "Verify the total is 5", "status": "PAGE_TEXT", "element": None}]
        off = [dict(on[0], status="MATCH", element=self.ELEMENTS["wrong"])]
        write_json(self.root / "proof.json", proof)
        before, after = (rb.proven(steps, self.root / "proof.json") for steps in (on, off))
        self.assertEqual((before, after), ({"proven_steps": 1, "correct": 0, "wrong": 0},
                                           {"proven_steps": 1, "correct": 0, "wrong": 1}))
        result = {"total": {}, "settings": {"compared": True}, "tests": {"t1": {"locate": {
            figure: {"before": before[figure], "after": after[figure],
                     "difference": rb.difference(before[figure], after[figure])} for figure in before}}}}
        summary = rb.block_summary(result, [])
        self.assertTrue(summary["quality_loss"])
        self.assertEqual(summary["lower_with_the_rule_off"], {"t1": ["locate.wrong 0 -> 1"]})

    def test_a_proven_step_that_leaves_a_wrong_element_is_no_loss(self):
        """With the rule on, a proven step is on another element than the one a passing live run proved; with it off
        the step is not located. 'located', 'placed' and 'automated' fall, but 'wrong' falls with them: nothing was
        lost, a wrong element was dropped. A proven step that loses its right element still is a loss."""
        import run_repair
        identity = run_repair.identity_of(self.ELEMENTS["right"])
        reference = self.root / "earlier"
        write_json(reference / "t1" / "proven_elements.json", {"steps": {
            label: {"text": "Click Save", "identity": identity} for label in ("1", "2", "3")}})
        step = {"action_type": "CLICK", "capability": "Save", "description": "Click Save", "page": "Editor"}
        right = dict(step, status="MATCH", element=self.ELEMENTS["right"])
        wrong = dict(step, status="MATCH", element=self.ELEMENTS["wrong"])
        gone = dict(step, status="NO_MATCH", element=None, page="")
        builds = {"on": [dict(wrong, label="1"), dict(right, label="2"), dict(gone, label="3")],
                  "dropped": [dict(gone, label="1"), dict(right, label="2"), dict(gone, label="3")],
                  "lost": [dict(wrong, label="1"), dict(gone, label="2"), dict(gone, label="3")],
                  "entered": [dict(wrong, label="1"), dict(right, label="2"), dict(wrong, label="3")]}
        for name, steps in builds.items():
            folder = self.root / name / "t1"
            write_json(folder / "step_plan.json", {"steps": steps})
            write_json(folder / "run_report.json", {"stages": {"locate": {"seconds": 1.0, "status": "OK"}}})
            write_json(self.root / name / rb.SETTINGS_FILE, {"settings": {"x": 1}})

        def summary(off):
            with mock.patch.object(rb, "settings_differences", return_value=([], [])):
                result = rb.evaluate(self.root / "on", self.root / off, reference=reference)
            return result, rb.block_summary(result, [])

        result, dropped = summary("dropped")
        self.assertEqual(result["left_wrong"], {"t1": ["1"]})
        self.assertEqual(result["tests"]["t1"]["locate"]["located"]["difference"], -1)
        self.assertFalse(dropped["quality_loss"], dropped["lower_with_the_rule_off"])
        self.assertIn("locate.wrong 1 -> 0", dropped["better_with_the_rule_off"]["t1"])
        self.assertIn("locate.located 2 -> 1 (a wrong element dropped)", dropped["better_with_the_rule_off"]["t1"])
        result, lost = summary("lost")
        self.assertEqual(result["left_wrong"], {})
        self.assertTrue(lost["quality_loss"])
        self.assertEqual(lost["lower_with_the_rule_off"]["t1"][:2], ["locate.located 2 -> 1", "locate.correct 1 -> 0"])
        self.assertIn("  better in t1: locate.located 2 -> 1 (a wrong element dropped); locate.wrong 1 -> 0; "
                      "pages.placed 2 -> 1 (a wrong element dropped); locate: step(s) 1 no longer on a wrong element",
                      rb.rules_lines({"on": "x", "blocks": {"b": {"switch": "s", "summary": dropped}}}))
        result, entered = summary("entered")
        self.assertEqual(result["entered_wrong"], {"t1": ["3"]})
        self.assertEqual(entered["lower_with_the_rule_off"], {"t1": ["locate.wrong 1 -> 2"]})
        self.assertEqual(entered["better_with_the_rule_off"], {}, "located on a wrong element: nothing gained")

    def test_a_copied_build_counts_only_its_own_calls(self):
        """The orchestrator's report names no build: an "off" build started from a copy of the "on" one appends to
        the copied log, and only its own (latest) build's calls are its cost."""
        folder = self.root / "off" / "t1"
        log = folder / "logs" / "model_usage.jsonl"
        log.parent.mkdir(parents=True)
        rows = [{"stage": "locate", "backend": "local", "build": "20260101-on", "total_tokens": 500, "seconds": 2.0}] * 3
        rows += [{"stage": "locate", "backend": "local", "build": "20260102-off", "total_tokens": 900, "seconds": 3.0}] * 2
        log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        write_json(folder / "run_report.json", {"stages": {"locate": {"seconds": 4.0, "status": "OK"}}})
        lines = rb.usage_lines(folder, rb._json(folder / "run_report.json"))
        self.assertEqual(len(lines), 2, "the copied build's three calls are not this build's")
        self.assertEqual(rb.cost(lines, "locate")["local_tokens"], 1800)

    def test_every_block_names_a_switch_that_is_on_by_default(self):
        import locator_agent
        import qe_common
        modules = {"locator_agent.py": locator_agent, "qe_common.py": qe_common}
        for block, (file, switch) in rb.RULE_BLOCKS.items():
            self.assertIs(getattr(modules[file], switch), True, block)


if __name__ == "__main__":
    unittest.main()
