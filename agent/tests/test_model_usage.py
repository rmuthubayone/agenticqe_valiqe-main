"""
Tests of the local model's token log (model_usage.py) and of the agents
that write it: the locator, the plan agent and the task names, each
answered by a fake Ollama (no model needed).

    python -m unittest discover -s agent\\tests -p "test_model_usage.py"
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import model_usage  # noqa: E402


def ollama_answer(response, prompt_tokens=1200, output_tokens=40):
    """An Ollama /api/generate answer, durations in nanoseconds."""

    return {
        "model": "qwen2.5-coder:3b", "response": response, "done": True, "done_reason": "stop",
        "prompt_eval_count": prompt_tokens, "eval_count": output_tokens,
        "total_duration": 9_500_000_000, "load_duration": 1_000_000_000,
        "prompt_eval_duration": 7_000_000_000, "eval_duration": 1_500_000_000,
    }


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class UsageLogTestCase(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.log = Path(self._tmp.name) / "logs" / "model_usage.jsonl"
        self._env = mock.patch.dict(os.environ, {model_usage.LOG_ENV: str(self.log),
                                                 model_usage.STAGE_ENV: "locate",
                                                 model_usage.BUILD_ENV: "b1"})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def lines(self):
        return model_usage.read(self.log)


class TestModelUsage(UsageLogTestCase):

    def test_a_stage_total_keeps_cache_reads_and_writes_apart(self):
        # BUG-90: the usage view prices the cache apart, so the build's stage totals must carry it
        answer = {**ollama_answer("{}"), "backend": "claude", "cache_read_tokens": 900, "cache_write_tokens": 50}
        model_usage.record(answer, "locator", "filter")
        model_usage.record(answer, "locator", "filter")
        group = model_usage.claude_usage(self.log)["by_stage"]["locate"]
        self.assertEqual((group["cache_read_tokens"], group["cache_write_tokens"]), (1800, 100))

    def test_one_line_per_call_with_its_tokens_and_seconds(self):
        model_usage.record(ollama_answer("{}"), "locator", "filter", steps=[3, 4], attempt=1)
        line, = self.lines()
        self.assertEqual((line["stage"], line["agent"], line["purpose"], line["build"], line["steps"], line["attempt"]),
                         ("locate", "locator", "filter", "b1", ["3", "4"], 1))
        self.assertEqual((line["prompt_tokens"], line["output_tokens"], line["total_tokens"]), (1200, 40, 1240))
        self.assertEqual((line["seconds"], line["load_seconds"], line["prompt_seconds"], line["output_seconds"]),
                         (9.5, 1.0, 7.0, 1.5))
        self.assertEqual(line["model"], "qwen2.5-coder:3b")

    def test_sol_a_summary_counts_failed_calls_per_stage_and_backend(self):
        model_usage.record(ollama_answer("{}", 1000, 50), "locator", "filter")
        cut = dict(ollama_answer("{}", 400, 20), done_reason="length")
        model_usage.record(cut, "locator", "decide")
        with mock.patch.dict(os.environ, {model_usage.STAGE_ENV: "plan"}):
            model_usage.record(dict(ollama_answer("{}", 10, 5), backend="claude"), "plan", "plan batch")
        summary = model_usage.summarize(self.log, "b1")
        self.assertEqual((summary["calls"], summary["failed_calls"]), (3, 1))
        rows = {(r["stage"], r["backend"]): (r["calls"], r["failed_calls"], r["total_tokens"])
                for r in summary["by_stage_backend"]}
        self.assertEqual(rows, {("locate", "local"): (2, 1, 1470), ("plan", "claude"): (1, 0, 15)})

    def test_summary_per_stage_and_purpose_of_one_build(self):
        model_usage.record(ollama_answer("{}", 1000, 50), "locator", "filter")
        model_usage.record(ollama_answer("{}", 400, 20), "locator", "decide")
        with mock.patch.dict(os.environ, {model_usage.STAGE_ENV: "plan"}):
            model_usage.record(ollama_answer("{}", 3000, 600), "plan", "plan batch")
        with mock.patch.dict(os.environ, {model_usage.BUILD_ENV: "b0"}):
            model_usage.record(ollama_answer("{}", 99999, 1), "locator", "filter")   # an earlier build

        summary = model_usage.summarize(self.log, "b1")
        self.assertEqual((summary["calls"], summary["prompt_tokens"], summary["output_tokens"], summary["total_tokens"]),
                         (3, 4400, 670, 5070))
        self.assertEqual(summary["largest_prompt"], 3000)
        self.assertEqual({name: group["calls"] for name, group in summary["by_stage"].items()}, {"locate": 2, "plan": 1})
        self.assertEqual(summary["by_purpose"]["locator filter"]["prompt_tokens"], 1000)
        self.assertEqual(model_usage.summarize(self.log)["calls"], 4, "no build: every line")
        self.assertIsNone(model_usage.summarize(self.log, "never"))
        self.assertIn("3 calls", model_usage.summary_lines(summary)[0])

    def test_logging_never_stops_an_agent(self):
        with mock.patch.dict(os.environ, {model_usage.LOG_ENV: self._tmp.name}):    # a folder, not a file
            model_usage.record(ollama_answer("{}"), "locator", "filter")
        model_usage.record({"response": "{}"}, "locator", "filter")                # no counts: zeros
        self.assertEqual(self.lines()[0]["total_tokens"], 0)


class TestAgentsLogTheirCalls(UsageLogTestCase):

    def test_locator_logs_each_attempt_with_its_round_and_steps(self):
        import locator_agent

        client = locator_agent.QwenClient()
        answers = [ollama_answer("not json", 800, 5), ollama_answer('{"selected_key": "pay"}', 820, 9)]
        client.session = mock.Mock()
        client.session.post.side_effect = lambda url, json=None, timeout=None: FakeResponse(
            {} if "prompt" not in json else answers.pop(0))
        with mock.patch("builtins.print"):
            answer = client.ask("prompt", {"type": "object"}, 64, purpose="decide", steps=[7])

        self.assertEqual(answer, {"selected_key": "pay"})
        lines = self.lines()
        self.assertEqual([(l["agent"], l["purpose"], l["steps"], l["attempt"], l["prompt_tokens"]) for l in lines],
                         [("locator", "decide", ["7"], 1, 800), ("locator", "decide", ["7"], 2, 820)],
                         "the rejected answer's tokens count too")

    def test_plan_agent_and_task_names_log_their_calls(self):
        import keyword_groups
        import local_Agent

        with mock.patch.object(local_Agent.requests, "post",
                               side_effect=lambda url, json=None, timeout=None: FakeResponse(
                                   ollama_answer('{"pages": []}', 2500, 300) if "prompt" in json else {})):
            local_Agent.call_llm("prompt", attempt=2, steps=[1, 2, 3])
        with mock.patch("requests.post", return_value=FakeResponse(ollama_answer('{"name": "Ship Order"}', 300, 6))):
            self.assertEqual(keyword_groups.ask_model("prompt"), "Ship Order")

        plan, name = self.lines()
        self.assertEqual((plan["agent"], plan["purpose"], plan["attempt"], plan["steps"], plan["output_tokens"]),
                         ("plan", "plan batch", 2, ["1", "2", "3"], 300))
        self.assertEqual((name["agent"], name["purpose"], name["prompt_tokens"]), ("generator", "task name", 300))

    def test_task_names_use_the_shared_time_limit_and_record_a_failed_call(self):
        # ARC-37: the task names' local call is the shared one (model_backend.ollama_call): the model config's
        # timeout, and a call that gets no answer in the usage log.
        import keyword_groups
        import model_backend
        import requests

        config = model_backend.load_config(Path(self._tmp.name) / "none.json")
        config["local"].update(timeout_s=42, retries=0)
        limits = []

        def post(url, json=None, timeout=None):
            limits.append(timeout)
            raise requests.exceptions.Timeout("slow")

        with mock.patch.object(model_backend, "load_config", return_value=config), \
                mock.patch("requests.post", side_effect=post):
            with self.assertRaises(ValueError):
                keyword_groups.ask_model("prompt")
        self.assertEqual(limits, [42])
        failed = self.lines()
        self.assertEqual([(l["agent"], l["purpose"][:6]) for l in failed], [("generator", "failed")])


class TestDecisionTrace(UsageLogTestCase):
    """ARC-53: each call's line carries a prompt hash and its outcome, never the prompt's text."""

    def test_an_answered_and_a_failed_call_log_hash_and_outcome_without_the_prompt(self):
        import model_backend
        import requests

        config = model_backend.load_config(Path(self._tmp.name) / "none.json")
        config["local"].update(retries=0)
        prompt = "SECRETWORD find the Apply button for pin 4321"
        body = {"model": "m", "prompt": prompt}
        with mock.patch("requests.post", return_value=FakeResponse(ollama_answer("{}"))):
            answer = model_backend.ollama_call(requests.post, "http://x", body, "locator", config)
        model_usage.record(answer, "locator", "filter")
        with mock.patch("requests.post", side_effect=requests.exceptions.ConnectionError("down")):
            with self.assertRaises(ValueError):
                model_backend.ollama_call(requests.post, "http://x", body, "locator", config)
        ok, bad = self.lines()
        self.assertEqual((ok["outcome"], bad["outcome"]), ("ok", "error"))
        self.assertEqual(ok["prompt_hash"], model_usage.prompt_hash(prompt))
        self.assertEqual(bad["prompt_hash"], ok["prompt_hash"])
        self.assertEqual(len(ok["prompt_hash"]), 16)
        raw = self.log.read_text(encoding="utf-8")
        self.assertNotIn("SECRETWORD", raw)
        self.assertNotIn("4321", raw)


class TestOrchestratorStages(unittest.TestCase):

    def test_a_stage_process_logs_into_the_tests_log_with_its_stage_and_build(self):
        import orchestrator

        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp) / "logs"
            logs.mkdir()
            context = {"logs": logs, "report": {"stages": {}}, "build": "build-7"}
            stage_code = (f"import sys; sys.path.insert(0, {_SRC!r}); import model_usage; "
                          "model_usage.record({'prompt_eval_count': 500, 'eval_count': 25}, 'locator', 'filter')")
            with mock.patch("builtins.print"):
                orchestrator.run_command(context, "locate", [sys.executable, "-c", stage_code])

            summary = model_usage.summarize(logs / orchestrator.MODEL_USAGE_FILE, "build-7")
            self.assertEqual((summary["calls"], summary["total_tokens"]), (1, 525))
            self.assertEqual(list(summary["by_stage"]), ["locate"])


if __name__ == "__main__":
    unittest.main()
