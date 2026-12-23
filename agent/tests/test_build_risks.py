"""
Build risks of the orchestrator (TST-02): when a model stage's answer is reused and when it is made again, the
models' usage totals (local model and Claude, failed calls included), a batch of tests where one crashes, and
the parallel (pabot) run's command. No model, Robot run, browser or network: every process is faked.

The publisher's risks (name clashes, class collisions, data rows, escaping) are in test_build_risks_publish.py.

    python -m unittest agent.tests.test_build_risks -v
"""

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import model_backend  # noqa: E402
import model_usage  # noqa: E402
import orchestrator  # noqa: E402


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def no_overrides():
    """The environment with no agent settings file (QE_AGENT_OVERRIDES) named."""

    env = dict(os.environ)
    env.pop(orchestrator.OVERRIDES_ENV, None)
    return mock.patch.dict(os.environ, env, clear=True)


# ============================================================
# Stage reuse: Find elements (locate) and Identify pages (route)
# ============================================================

class LocateReuse(unittest.TestCase):
    """A model stage is reused while its inputs are the same; each input that changes makes it run again, alone."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.code = tmp / "code"
        for name in orchestrator.MODEL_STAGE_CODE:
            (self.code / name).parent.mkdir(parents=True, exist_ok=True)
            (self.code / name).write_text(f"# {name}\nVALUE = 1\n", encoding="utf-8")
        (self.code / "crawler.py").write_text("# not an input of the stage\n", encoding="utf-8")
        out = tmp / "out"
        (out / "logs").mkdir(parents=True)
        self.test_case = tmp / "case.json"
        write_json(self.test_case, {"objective": "o", "steps": [{"step": 1, "action": "Click the Save button"}]})
        self.paths = {"plan": out / "capability_plan.json", "merged": out / "merged_elements.json",
                      "step_plan": out / "step_plan.json", "bound": out / "test_case.bound.json",
                      "expanded": out / "test_case.expanded.json"}
        write_json(self.paths["plan"], {"test_mapping": [{"step": 1, "capability": "click"}]})
        write_json(self.paths["merged"], {"elements": [{"key": "save", "role": "button"}]})
        self.out, self.runs, self.fresh = out, 0, False
        self.overrides = tmp / "overrides.json"
        self._patches = [mock.patch.object(orchestrator, "CODE_DIR", self.code),
                         mock.patch.object(orchestrator, "model_stage", self.fake_model_stage),
                         no_overrides()]
        for patch in self._patches:
            patch.start()
        self.first = self.build()

    def tearDown(self):
        for patch in reversed(self._patches):
            patch.stop()
        self._tmp.cleanup()

    def fake_model_stage(self, context, stage, command, **kwargs):
        self.runs += 1
        write_json(context["paths"]["step_plan"], {"steps": [{"step": 1, "status": "MATCH"}]})
        context["report"]["stages"].setdefault(stage, {})["status"] = "OK"
        return 0

    def build(self):
        """One build's locate stage: (ran the model, its report entry)."""

        context = {"paths": self.paths, "test_case_file": self.test_case, "data_test_case": None,
                   "logs": self.out / "logs", "out": self.out, "report": {"stages": {}},
                   "args": SimpleNamespace(fresh=self.fresh)}
        before = self.runs
        with redirect_stdout(io.StringIO()):
            orchestrator.stage_locate(context)
        return self.runs > before, context["report"]["stages"]["locate"]

    def assert_reruns_then_reuses(self, reasons):
        ran, entry = self.build()
        self.assertTrue(ran, "the stage runs again")
        self.assertEqual(entry.get("rerun"), reasons)
        ran, entry = self.build()
        self.assertFalse(ran, "the build after it reuses the new answer")
        self.assertEqual(entry.get("note"), "reused")

    def test_the_first_build_runs_and_the_next_one_reuses(self):
        self.assertEqual(self.first, (True, self.first[1]))
        self.assertEqual(self.first[1]["rerun"], ["no earlier result"])
        ran, entry = self.build()
        self.assertFalse(ran)
        self.assertEqual((entry["status"], entry["note"]), ("OK", "reused"))
        self.assertEqual(self.runs, 1)

    def test_a_changed_test_case_runs_it_again(self):
        write_json(self.test_case, {"objective": "o", "steps": [{"step": 1, "action": "Click the Cancel button"}]})
        self.assert_reruns_then_reuses(["the test case changed"])

    def test_a_changed_code_file_the_stage_keys_on_runs_it_again(self):
        (self.code / "qe_common.py").write_text("# qe_common.py\nVALUE = 2\n", encoding="utf-8")
        self.assert_reruns_then_reuses(["code changed: qe_common.py"])

    def test_a_code_file_the_stage_does_not_key_on_changes_nothing(self):
        (self.code / "crawler.py").write_text("# changed\nX = 2\n", encoding="utf-8")
        ran, entry = self.build()
        self.assertFalse(ran)
        self.assertEqual(entry["note"], "reused")

    def test_a_setting_of_the_stage_runs_it_again_and_a_setting_of_another_file_does_not(self):
        write_json(self.overrides, {"orchestrator.py": {"RUN_TIMEOUT_S": 60}})
        with mock.patch.dict(os.environ, {orchestrator.OVERRIDES_ENV: str(self.overrides)}):
            ran, _ = self.build()
            self.assertFalse(ran, "a setting of a file the stage does not run")
            write_json(self.overrides, {"locator_agent.py": {"MAX_ROUNDS": 3}})
            self.assert_reruns_then_reuses(["the agent settings of the stage changed"])
            write_json(self.overrides, {"locator_agent.py": {"MAX_ROUNDS": 4}})
            self.assert_reruns_then_reuses(["the agent settings of the stage changed"])

    def test_changed_crawl_elements_run_it_again(self):
        write_json(self.paths["merged"], {"elements": [{"key": "save", "role": "button"}, {"key": "x", "role": "link"}]})
        self.assert_reruns_then_reuses(["the merged scans changed"])

    def test_fresh_always_runs_it_again(self):
        self.fresh = True
        ran, entry = self.build()
        self.assertTrue(ran)
        self.assertEqual(entry["rerun"], ["--fresh: asked to run it again"])


class RouteReuse(unittest.TestCase):
    """Identify pages is reused while the crawl files it reads are the same; a change in one routes again."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.crawl = tmp / "crawl"
        self.session = tmp / "sessions" / "member.json"
        write_json(self.session, {"cookies": []})
        for page in ("home", "account"):
            write_json(self.crawl / page / "crawl_report.json",
                       {"label": f"app_{page}", "entry_url": f"https://site.example/{page}", "identity": "member",
                        "session_file": str(self.session)})
            write_json(self.crawl / page / "states.json", [{"n": 1, "scan": "scans/1.scan.json"}])
            write_json(self.crawl / page / "transitions.json", [])
            write_json(self.crawl / page / "scans" / "1.scan.json", {"elements": []})
        test_case = tmp / "case.json"
        write_json(test_case, {"objective": "o", "steps": [{"step": 1, "action": "Click the Save button"}]})
        (tmp / "logs").mkdir()
        self.context = {"corrections_file": tmp / "data_decisions.json", "data_config": {"kinds": ["text"]},
                        "paths": {"checks": tmp / "no_checks.json"}, "test_case_file": test_case,
                        "library": self.crawl, "args": SimpleNamespace(fresh=False), "report": {"stages": {}},
                        "logs": tmp / "logs"}
        self.route = tmp / "route.json"
        with mock.patch.dict(os.environ, {"QE_APP_INDEX": "0"}):
            write_json(self.route, {"metadata": {"built_from": orchestrator.route_inputs(self.context)}})

    def tearDown(self):
        self._tmp.cleanup()

    def why(self):
        """[] when the route is reused, else why it runs again."""

        self.context["report"] = {"stages": {}}
        with mock.patch.dict(os.environ, {"QE_APP_INDEX": "0"}), redirect_stdout(io.StringIO()):
            orchestrator.reused(self.context, "route", self.route, orchestrator.route_inputs(self.context))
        return self.context["report"]["stages"]["route"].get("rerun") or []

    def test_nothing_changed_reuses_the_route(self):
        self.assertEqual(self.why(), [])
        self.assertEqual(self.context["report"]["stages"]["route"]["note"], "reused")

    def test_each_crawl_file_the_route_reads_routes_again(self):
        for name in orchestrator.CRAWL_FILES:
            with self.subTest(file=name):
                path = self.crawl / "account" / name
                original, stat = path.read_text(encoding="utf-8"), path.stat()
                path.write_text(original + "\n", encoding="utf-8")
                self.assertEqual(self.why(), ["the crawl changed"])
                path.write_text(original, encoding="utf-8")
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                self.assertEqual(self.why(), [], "the same file again: the route is reused")

    def test_a_new_crawled_page_routes_again(self):
        write_json(self.crawl / "orders" / "crawl_report.json", {"label": "app_orders",
                                                                  "entry_url": "https://site.example/orders"})
        self.assertEqual(self.why(), ["the crawl changed"])

    def test_a_signed_in_session_saved_again_routes_again(self):
        self.session.write_text(json.dumps({"cookies": [{"name": "sid", "value": "v"}]}), encoding="utf-8")
        self.assertEqual(self.why(), ["the crawl changed"])

    def test_a_scan_file_the_route_does_not_read_changes_nothing(self):
        write_json(self.crawl / "home" / "scans" / "1.scan.json", {"elements": [{"key": "x"}]})
        self.assertEqual(self.why(), [])

    def test_changed_data_settings_route_again(self):
        self.context["data_config"] = {"kinds": ["text", "amount"]}
        self.assertEqual(self.why(), ["the test data settings changed"])


# ============================================================
# Model usage: by stage, local model and Claude, failed calls
# ============================================================

def ollama(prompt_tokens, output_tokens, seconds=2.0):
    return {"model": "local-model", "response": "{}", "done": True, "done_reason": "stop",
            "prompt_eval_count": prompt_tokens, "eval_count": output_tokens,
            "total_duration": int(seconds * 1e9)}


def claude_reply(result='{"ok": true}', input_tokens=300, cached=200, output_tokens=20, subtype="success",
                 is_error=False):
    return {"type": "result", "subtype": subtype, "is_error": is_error, "result": result, "duration_ms": 1500,
            "usage": {"input_tokens": input_tokens, "cache_read_input_tokens": cached, "output_tokens": output_tokens},
            "modelUsage": {"claude-sonnet-test": {"outputTokens": output_tokens}}}


def cli(stdout, returncode=0, stderr=""):
    """A fake subprocess.run of the Claude Code CLI answering stdout."""

    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, returncode, stdout=stdout, stderr=stderr)
    return run


def timed_out(command, **kwargs):
    raise subprocess.TimeoutExpired(command, kwargs.get("timeout"))


class UsageTotals(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.log = Path(self._tmp.name) / "logs" / "model_usage.jsonl"
        self._env = mock.patch.dict(os.environ, {model_usage.LOG_ENV: str(self.log), model_usage.BUILD_ENV: "b1",
                                                 model_usage.STAGE_ENV: "plan"})
        self._env.start()
        self.config = model_backend.load_config(Path(self._tmp.name) / "no_model_config.json")
        self.config["claude"]["command"] = sys.executable          # found; never started (run is faked)

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def stage(self, name):
        return mock.patch.dict(os.environ, {model_usage.STAGE_ENV: name})

    def claude(self, run, activity="locator"):
        return model_backend.claude_generate("prompt", {"type": "object"}, activity, self.config, run=run)

    def make_calls(self):
        """plan: 2 local + 1 Claude that answered; locate: 1 local + 4 Claude calls that failed."""

        model_usage.record(ollama(1000, 100), "plan", "plan batch")
        model_usage.record(ollama(800, 80), "plan", "plan batch")
        answer = self.claude(cli(json.dumps(claude_reply())), activity="plan")
        model_usage.record(answer, "plan", "plan batch")                  # the agent logs an answer it got
        with self.stage("locate"):
            model_usage.record(ollama(500, 50), "locator", "filter")
            failures = [cli(json.dumps(claude_reply(result="error text", input_tokens=400, cached=0, output_tokens=5,
                                                    subtype="error_during_execution", is_error=True))),
                        cli(json.dumps(claude_reply(result="not json", input_tokens=600, cached=0, output_tokens=7))),
                        cli("", returncode=1, stderr="the CLI stopped"),
                        timed_out]
            for run in failures:
                with self.assertRaises(model_backend.ClaudeError):
                    self.claude(run)

    def test_a_failed_claude_call_is_logged_with_done_reason_error_and_the_tokens_it_spent(self):
        self.make_calls()
        failed = [line for line in model_usage.read(self.log) if line.get("done_reason") == "error"]
        self.assertEqual(len(failed), 4)
        self.assertTrue(all(line["backend"] == "claude" and line["stage"] == "locate" and line["build"] == "b1"
                            and line["purpose"].startswith("failed: ") for line in failed), failed)
        self.assertEqual([(line["prompt_tokens"], line["output_tokens"]) for line in failed],
                         [(400, 5), (600, 7), (0, 0), (0, 0)], "an answer that was not JSON spent its tokens too")

    def test_totals_by_stage_and_by_backend_count_the_failed_calls(self):
        self.make_calls()
        summary = model_usage.summarize(self.log, "b1")
        self.assertEqual(summary["calls"], 8)
        self.assertEqual({name: group["calls"] for name, group in summary["by_backend"].items()},
                         {"local": 3, "claude": 5})
        self.assertEqual(summary["by_backend"]["local"]["total_tokens"], 1100 + 880 + 550)
        self.assertEqual(summary["by_backend"]["claude"]["total_tokens"], 520 + 405 + 607)
        self.assertEqual({name: group["calls"] for name, group in summary["by_stage"].items()},
                         {"plan": 3, "locate": 5})
        self.assertEqual(summary["by_stage"]["plan"]["total_tokens"], 1100 + 880 + 520)
        self.assertEqual(summary["by_stage"]["locate"]["prompt_tokens"], 500 + 400 + 600)
        self.assertEqual(summary["total_tokens"], sum(g["total_tokens"] for g in summary["by_stage"].values()))
        lines = model_usage.summary_lines(summary)
        self.assertTrue(any(line.strip().startswith("claude: 5 calls") for line in lines), lines)
        self.assertTrue(any(line.strip().startswith("local: 3 calls") for line in lines), lines)

    def test_the_claude_usage_of_a_build_lists_every_call_failed_ones_too(self):
        self.make_calls()
        with mock.patch.dict(os.environ, {model_usage.BUILD_ENV: "b0"}):
            self.claude(cli(json.dumps(claude_reply())), activity="plan")         # answered: not logged here
            with self.assertRaises(model_backend.ClaudeError):
                self.claude(timed_out)                                           # an earlier build's
        usage = model_usage.claude_usage(self.log, "b1")
        self.assertEqual((usage["calls"], usage["prompt_tokens"], usage["output_tokens"]), (5, 1500, 32))
        self.assertEqual({name: group["calls"] for name, group in usage["by_stage"].items()}, {"plan": 1, "locate": 4})
        self.assertEqual(len(usage["list"]), 5)
        self.assertEqual(model_usage.claude_usage(self.log)["calls"], 6, "no build: every build's")
        self.assertIn("5 call(s)", model_usage.claude_usage_lines(usage)[0])


class Response:
    """A fake requests answer of the local model's server."""

    def __init__(self, body=None, status=200):
        self.status_code, self.body = status, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self.body


class ConnectTimeout(Exception):
    """Named as the HTTP library names its timeouts."""


class BoundedCalls(unittest.TestCase):
    """ARC-15 / ARC-16: every model call has a time limit and a bounded, configurable retry; a timeout and every
    other failed call (local model or Claude) is in the usage log as a failed call with its seconds."""

    def setUp(self):
        for breaker in (model_backend.BREAKER, model_backend.API_BREAKER):   # ARC-55: one per process; a test's timeouts must not open it for the next
            breaker.reset()
            self.addCleanup(breaker.reset)
        self._tmp = tempfile.TemporaryDirectory()
        self.log = Path(self._tmp.name) / "model_usage.jsonl"
        self._env = mock.patch.dict(os.environ, {model_usage.LOG_ENV: str(self.log), model_usage.BUILD_ENV: "b1",
                                                 model_usage.STAGE_ENV: "discover"})
        self._env.start()
        self.config = model_backend.load_config(Path(self._tmp.name) / "no_model_config.json")
        self.config["claude"]["command"] = sys.executable
        for backend in ("claude", "local"):
            self.config[backend]["retry_wait_s"] = 0

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def failed_lines(self):
        return [line for line in model_usage.read(self.log) if line.get("done_reason") == "error"]

    def test_the_defaults_bound_every_call(self):
        for backend in ("claude", "local"):
            self.assertEqual(model_backend.DEFAULT_CONFIG[backend]["timeout_s"], 600)
            self.assertEqual(model_backend.DEFAULT_CONFIG[backend]["retries"], 1)
            self.assertFalse(model_backend.DEFAULT_CONFIG[backend]["retry_timeouts"])

    def test_a_local_model_that_cannot_be_reached_is_tried_again_then_fails_logged(self):
        calls = []

        def post(url, json=None, timeout=None):
            calls.append(timeout)
            raise ConnectionError("refused")

        with self.assertRaises(ValueError):
            model_backend.local_generate("p", None, self.config, post=post, activity_name="gap_pages")
        self.assertEqual(calls, [600, 600], "1 + retries tries, each with its time limit")
        failed = self.failed_lines()
        self.assertEqual(len(failed), 2)
        self.assertTrue(all(line["backend"] == "local" and line["agent"] == "gap_pages"
                            and line["stage"] == "discover" for line in failed), failed)

    def test_a_local_timeout_is_a_failed_call_and_not_tried_again_by_default(self):
        calls = []

        def post(url, json=None, timeout=None):
            calls.append(timeout)
            raise ConnectTimeout("read timed out")

        self.config["local"]["timeout_s"] = 5
        with self.assertRaisesRegex(ValueError, "did not answer in 5s"):
            model_backend.local_generate("p", None, self.config, post=post)
        self.assertEqual(calls, [5])
        self.assertEqual(len(self.failed_lines()), 1)
        self.config["local"]["retry_timeouts"] = True
        self.config["local"]["retries"] = 2
        self.config["local"]["breaker_timeouts"] = 0     # the retries alone (the breaker's own test: test_model_breaker)
        with self.assertRaises(ValueError):
            model_backend.local_generate("p", None, self.config, post=post)
        self.assertEqual(len(calls), 1 + 3, "retry_timeouts: 1 + retries tries")

    def test_a_retry_that_answers_is_the_answer(self):
        answers = [ConnectionError("reset"), Response({"response": "{}", "prompt_eval_count": 5, "eval_count": 1})]

        def post(url, json=None, timeout=None):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        self.assertEqual(model_backend.local_generate("p", None, self.config, post=post)["response"], "{}")
        self.assertEqual(len(self.failed_lines()), 1, "the try that failed is counted")

    def test_a_cut_off_local_answer_is_a_failed_call_with_its_tokens(self):
        post = lambda url, json=None, timeout=None: Response(  # noqa: E731
            {"response": "{", "done_reason": "length", "prompt_eval_count": 900, "eval_count": 100})
        with self.assertRaisesRegex(ValueError, "cut off"):
            model_backend.local_generate("p", None, self.config, post=post)
        failed = self.failed_lines()
        self.assertEqual((failed[0]["prompt_tokens"], failed[0]["output_tokens"]), (900, 100))

    def test_no_retries_configured_is_one_try(self):
        calls = []

        def post(url, json=None, timeout=None):
            calls.append(1)
            raise ConnectionError("refused")

        self.config["local"]["retries"] = 0
        with self.assertRaises(ValueError):
            model_backend.local_generate("p", None, self.config, post=post)
        self.assertEqual(len(calls), 1)

    def test_claude_that_cannot_start_is_tried_again_and_logged(self):
        calls = []

        def run(command, **kwargs):
            calls.append(kwargs["timeout"])
            raise OSError("not found")

        with self.assertRaisesRegex(model_backend.ClaudeError, "could not start"):
            model_backend.claude_generate("p", None, "locator", self.config, run=run)
        self.assertEqual(calls, [600, 600])
        self.assertEqual([line["backend"] for line in self.failed_lines()], ["claude", "claude"])

    def test_a_claude_timeout_is_logged_once_by_default(self):
        with self.assertRaises(model_backend.ClaudeError):
            model_backend.claude_generate("p", None, "locator", self.config, run=timed_out)
        self.assertEqual(len(self.failed_lines()), 1)

    def test_the_discovery_question_of_a_failed_local_model_is_counted(self):
        """orchestrator.ask_models: a local model that does not answer is a failed call of the build's stage."""

        def post(url, json=None, timeout=None):
            raise ConnectionError("refused")

        logs = Path(self._tmp.name) / "logs"
        with mock.patch.object(model_backend, "load_config", return_value=self.config), \
                mock.patch("requests.post", post), redirect_stdout(io.StringIO()):
            value, backend = orchestrator.ask_models("p", None, "gap_pages_test", "a question", logs, "b2",
                                                     lambda answer: (True, answer))
        self.assertIsNone(value)
        lines = model_usage.read(logs / orchestrator.MODEL_USAGE_FILE)
        self.assertEqual([(l["backend"], l["done_reason"], l["build"]) for l in lines], [("local", "error", "b2")] * 2)


class BuildReportUsage(unittest.TestCase):
    """run_test's report totals this build's calls only, failed Claude calls included, and saves claude_usage.json."""

    def test_the_build_report_has_its_own_calls_by_stage_and_backend(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            case = tmp / "t1.json"
            write_json(case, {"objective": "o", "steps": [{"step": 1, "action": "Click the Save button"}]})
            out = tmp / "generated" / "t1"
            (out / "logs").mkdir(parents=True)
            earlier = {"build": "an-earlier-build", "stage": "plan", "backend": "claude", "prompt_tokens": 9999,
                       "output_tokens": 1, "total_tokens": 10000}
            (out / "logs" / orchestrator.MODEL_USAGE_FILE).write_text(json.dumps(earlier) + "\n", encoding="utf-8")
            config = model_backend.load_config(tmp / "no_model_config.json")
            config["claude"]["command"] = sys.executable

            def stages(context, todo):
                with orchestrator.usage_logged(context["logs"], context["build"], stage="plan"):
                    model_usage.record(ollama(1000, 100), "plan", "plan batch")
                with orchestrator.usage_logged(context["logs"], context["build"], stage="locate"):
                    model_usage.record(ollama(400, 40), "locator", "filter")
                    with self.assertRaises(model_backend.ClaudeError):
                        model_backend.claude_generate("p", None, "locator", config, run=timed_out)

            args = argparse.Namespace(start_at="expand", run="none", suite="t1", fresh=False, output_dir=str(tmp / "pub"),
                                      framework="Shop", framework_targets="robot", stop_after=None)
            with mock.patch.dict(os.environ, {"QE_APP_INDEX": "0"}), \
                    mock.patch.object(orchestrator, "run_stages", stages), redirect_stdout(io.StringIO()):
                report = orchestrator.run_test(case, out, lambda source: ([], None), args)

            usage = report["model_usage"]
            self.assertEqual(usage["calls"], 3, "the earlier build's line is not this build's")
            self.assertEqual({k: g["calls"] for k, g in usage["by_stage"].items()}, {"plan": 1, "locate": 2})
            self.assertEqual({k: g["calls"] for k, g in usage["by_backend"].items()}, {"local": 2, "claude": 1})
            saved = json.loads((out / orchestrator.CLAUDE_USAGE_FILE).read_text(encoding="utf-8"))
            self.assertEqual((saved["calls"], saved["kind"], saved["test"]), (1, "build", "t1"))
            self.assertEqual(saved["list"][0]["stage"], "locate")
            self.assertEqual(json.loads((out / "run_report.json").read_text(encoding="utf-8"))["model_usage"]["calls"], 3)


# ============================================================
# Batches: one test crashes, the others still build
# ============================================================

def batch_args(tests_dir, out, **changes):
    values = dict(tests_dir=str(tests_dir), out=str(out), exclude=None, overlap=1, parallel=1, run="none",
                  start_at="expand", stop_after=None, suite="generated_test", output_dir=str(Path(out).parent / "pub"),
                  framework="Shop", framework_targets="robot", apps_dir=None, discover=0, fresh=False, browser="headless",
                  run_timeout=0, scans=None, scans_dir=None)
    values.update(changes)
    return argparse.Namespace(**values)


class Batches(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.tests = self.tmp / "tests"
        for name, control in (("t1", "Save"), ("t2", "Cancel"), ("t3", "Close")):
            write_json(self.tests / f"{name}.json",
                       {"objective": "o", "steps": [{"step": 1, "action": f"Click the {control} button"}]})
        write_json(self.tests / "t1_data_decisions.json", {"decisions": []})        # not a test case: no "steps"
        self.out = self.tmp / "generated"
        self.built = []
        self._env = mock.patch.dict(os.environ, {"QE_APP_INDEX": "0"})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def stages(self, deferred=False):
        """A fake run_stages: the 2nd test raises an error no stage expects; the others build (their run deferred)."""

        def run_stages(context, todo):
            name = context["out"].name
            if name == "t2":
                raise RuntimeError("a fault in the 2nd test")
            context["report"]["stages"]["generate"] = {"status": "OK", "seconds": 0}
            if deferred:
                context["report"]["stages"]["run"] = {"status": "DEFERRED", "seconds": 0}
            self.built.append(name)
        return run_stages

    def run_batch(self, args, **patches):
        with mock.patch.object(orchestrator, "run_stages", self.stages(args.parallel > 1)), \
                redirect_stdout(io.StringIO()):
            with mock.patch.multiple(orchestrator, **patches) if patches else nullcontext():
                return orchestrator.run_batch(args, lambda source: ([], None))

    def assert_each_test_reported(self):
        summary = json.loads((self.out / "run_summary.json").read_text(encoding="utf-8"))
        self.assertEqual([(t["test"], t["status"]) for t in summary["tests"]],
                         [("t1", "DONE"), ("t2", "ERROR"), ("t3", "DONE")])
        for name in ("t1", "t2", "t3"):
            report = json.loads((self.out / name / "run_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["test_case"], str(self.tests / f"{name}.json"))
            self.assertIn("model_usage", report)
        t2 = json.loads((self.out / "t2" / "run_report.json").read_text(encoding="utf-8"))
        self.assertTrue(t2["error"].startswith("unexpected error: RuntimeError: a fault in the 2nd test"), t2["error"])
        self.assertTrue(t2["traceback"])

    def test_the_batch_finds_its_tests_and_leaves_other_json_out(self):
        found, errors = orchestrator.find_test_cases(self.tests)
        self.assertEqual(([name for name, _ in found], errors), (["t1", "t2", "t3"], []))
        write_json(self.tests / "more" / "t1.json", {"steps": []})
        found, errors = orchestrator.find_test_cases(self.tests)
        self.assertEqual(len(errors), 1, "two tests of one name would share an output folder")
        self.assertEqual([name for name, _ in orchestrator.find_test_cases(self.tests, skip=["t1"])[0]], ["t2", "t3"])

    def test_a_test_that_raises_mid_batch_does_not_stop_the_others(self):
        code = self.run_batch(batch_args(self.tests, self.out))
        self.assertEqual(self.built, ["t1", "t3"], "the 1st and the 3rd still build")
        self.assertEqual(code, 1, "the batch says a test failed")
        self.assert_each_test_reported()

    def test_tests_built_at_once_one_raising_do_not_stop_the_others(self):
        code = self.run_batch(batch_args(self.tests, self.out, overlap=3))
        self.assertEqual(sorted(self.built), ["t1", "t3"])
        self.assertEqual(code, 1)
        self.assert_each_test_reported()

    def test_the_parallel_run_runs_the_tests_that_built_and_reports_each(self):
        seen = {}

        def run_process(command, log, timeout=None, **kwargs):
            seen["command"], seen["timeout"] = [str(c) for c in command], timeout
            return 1

        apps = self.tmp / "Fw" / "Apps"
        args = batch_args(self.tests, self.out, parallel=2, run="live", framework="Shop", apps_dir=str(apps))
        code = self.run_batch(args, run_process=run_process)
        command = seen["command"]
        suites = [c for c in command if c.endswith(".robot")]
        self.assertEqual([Path(s).name for s in suites], ["t1.robot", "t3.robot"], "the test that crashed is not run")
        self.assertEqual(Path(suites[0]), apps / "Shop" / "Tests" / "generated" / "t1.robot")
        self.assertIn(str((self.tmp / "Fw").resolve()), command)
        self.assertIn(str((self.tmp / "Fw").resolve() / "Libraries"), command)
        self.assertEqual(code, 1)
        for name in ("t1", "t3"):
            report = json.loads((self.out / name / "run_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["stages"]["run"]["status"], "FAILED", "no result for its suite")
            self.assertIn("pabot exit 1", report["stages"]["run"]["note"])
        t2 = json.loads((self.out / "t2" / "run_report.json").read_text(encoding="utf-8"))
        self.assertNotIn("run", t2["stages"])

    def test_a_crash_after_the_build_does_not_stop_the_batch(self):
        """BUG-52: an error raised outside run_test's guard (a discovery round's) is that test's ERROR; the tests
        after it are still built and run_summary.json is written."""

        crawl = self.tmp / "crawl"
        write_json(crawl / "home" / "crawl_report.json", {"label": "app_home", "entry_url": "https://site.example/"})

        def discovery_round(number, report, out, library, test, rounds, logs):
            if test == "t2":
                raise RuntimeError("a fault in the 2nd test's discovery round")
            return {"round": number, "next": None, "why": "the run passed", "result": "PASS"}

        with mock.patch.object(orchestrator, "run_stages", self.stages()), \
                mock.patch.object(orchestrator, "discovery_round", discovery_round), redirect_stdout(io.StringIO()):
            orchestrator.run_batch(batch_args(self.tests, self.out, discover=1), lambda source: ([], crawl))
        self.assertEqual(self.built, ["t1", "t3"])
        summary = json.loads((self.out / "run_summary.json").read_text(encoding="utf-8"))
        self.assertEqual([t["status"] for t in summary["tests"]][1], "ERROR")


# ============================================================
# The parallel run's command (pabot)
# ============================================================

class ParallelCommand(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.apps = self.tmp / "Fw" / "Apps"
        self.reports = {}
        for name, status in (("t1", "DEFERRED"), ("t2", "DEFERRED"), ("t3", None)):
            suite = self.apps / "Shop" / "Tests" / "generated" / f"{name}.robot"
            suite.parent.mkdir(parents=True, exist_ok=True)
            suite.write_text("*** Test Cases ***\nT\n    No Operation\n", encoding="utf-8")
            out = self.tmp / "generated" / name
            out.mkdir(parents=True)
            stages = {"run": {"status": status}} if status else {"plan": {"status": "FAILED"}}
            self.reports[name] = {"stages": stages, "out": str(out),
                                  "outputs": {"final_suite": str(suite), "suite": str(out / "generated_test.robot")}}
        old = self.tmp / "generated" / "robot_results" / "run-20260101-000000"
        old.mkdir(parents=True)
        (old / "output.xml").write_text("<robot/>", encoding="utf-8")
        self.old = old

    def tearDown(self):
        self._tmp.cleanup()

    def run_parallel(self, code, **changes):
        seen = {}

        def run_process(command, log, timeout=None, **kwargs):
            seen["command"], seen["timeout"] = [str(c) for c in command], timeout
            return code

        values = dict(parallel=2, run="live", framework="Shop", apps_dir=str(self.apps), framework_targets="robot",
                      browser="headless", run_timeout=0)
        values.update(changes)
        with mock.patch.object(orchestrator, "run_process", run_process), redirect_stdout(io.StringIO()):
            orchestrator.run_in_parallel(self.reports, SimpleNamespace(**values), self.tmp / "generated")
        return seen

    def test_the_command_carries_each_built_test_and_the_frameworks_paths(self):
        seen = self.run_parallel(1)
        command = seen["command"]
        self.assertEqual(command[:3], [sys.executable, "-m", "pabot.pabot"])
        self.assertEqual(command[command.index("--processes") + 1], "2")
        results = Path(command[command.index("--outputdir") + 1])
        self.assertEqual(results.parent, self.tmp / "generated" / "robot_results")
        self.assertTrue(results.name.startswith("run-"))
        self.assertFalse(self.old.exists(), "an earlier run's results are never read as this run's")
        self.assertEqual(command[command.index("--variable") + 1], "HEADLESS:True")
        framework = (self.tmp / "Fw").resolve()
        paths = [command[i + 1] for i, part in enumerate(command) if part == "--pythonpath"]
        self.assertEqual(paths, [str(framework), str(framework / "Libraries")])
        self.assertEqual(command[-2:], [self.reports["t1"]["outputs"]["final_suite"],
                                        self.reports["t2"]["outputs"]["final_suite"]],
                         "each built test's suite, after the options; the test that did not build is left out")
        self.assertIsNone(seen["timeout"], "no --run-timeout: no limit")

    def test_each_test_gets_its_result_and_its_report(self):
        self.run_parallel(1)
        for name in ("t1", "t2"):
            saved = json.loads((Path(self.reports[name]["out"]) / "run_report.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["stages"]["run"]["status"], "FAILED")
            self.assertEqual(saved["run_result"]["mode"], "live (parallel)")
        self.assertFalse((Path(self.reports["t3"]["out"]) / "run_report.json").exists(), "not run, not rewritten")

    def test_a_run_past_its_timeout_reports_each_test_stopped(self):
        seen = self.run_parallel(None, run_timeout=100)
        self.assertEqual(seen["timeout"], 100, "two tests in two processes: one round")
        for name in ("t1", "t2"):
            report = self.reports[name]
            self.assertEqual(report["stages"]["run"]["status"], orchestrator.RUN_TIMEOUT)
            self.assertEqual(report["run_result"]["result"], orchestrator.RUN_TIMEOUT)
            self.assertTrue((Path(report["out"]) / "run_report.json").exists())

    def test_the_parallel_runs_results_folder_is_the_maps_not_a_literal(self):
        """RUL-25: the folder of the parallel run's results is the build framework's map (files.results)."""
        import batch_runs
        with mock.patch.object(batch_runs, "build_files", lambda a: {"results": "map_results"}):
            seen = self.run_parallel(1)
        results = Path(seen["command"][seen["command"].index("--outputdir") + 1])
        self.assertEqual(results.parent, self.tmp / "generated" / "map_results")

    def test_a_single_process_or_no_run_is_not_a_parallel_run(self):
        self.assertTrue(orchestrator.parallel_run(SimpleNamespace(parallel=2, run="live")))
        self.assertFalse(orchestrator.parallel_run(SimpleNamespace(parallel=1, run="live")))
        self.assertFalse(orchestrator.parallel_run(SimpleNamespace(parallel=4, run="none")))

    def test_a_playwright_build_gets_no_robot_framework_paths(self):
        seen = self.run_parallel(1, framework_targets="playwright-ts")
        self.assertNotIn("--pythonpath", seen["command"])


if __name__ == "__main__":
    unittest.main()
