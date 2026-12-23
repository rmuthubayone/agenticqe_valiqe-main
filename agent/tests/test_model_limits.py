"""
Model calls bounded in time and measured (ARC-15, ARC-16): a model stage running too long is stopped and the build
fails there; a failed Claude call is in the usage log with its time and tokens; the replay harness uses its tree's
own Python and reports each build's model calls.

    python -m unittest agent.tests.test_model_limits -v
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import model_backend  # noqa: E402
import model_usage  # noqa: E402
import orchestrator  # noqa: E402
import replay_builds  # noqa: E402


def cli(stdout, code=0, stderr=""):
    return lambda command, **kwargs: subprocess.CompletedProcess(command, code, stdout, stderr)


class Folder(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        config = self.folder / "model_config.json"
        config.write_text("{}", encoding="utf-8")
        self._env = mock.patch.dict(os.environ, {model_backend.CONFIG_ENV: str(config),
                                                 model_usage.LOG_ENV: str(self.folder / "usage.jsonl")})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()


class FailedClaudeCalls(Folder):
    def setUp(self):
        super().setUp()
        self._find = mock.patch.object(model_backend, "find_claude", return_value="claude")
        self._find.start()

    def tearDown(self):
        self._find.stop()
        super().tearDown()

    def test_an_error_answer_is_logged_with_its_tokens(self):
        reply = json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": True, "result": "too long",
                            "usage": {"input_tokens": 1200, "cache_read_input_tokens": 300, "output_tokens": 40}})
        with self.assertRaises(model_backend.ClaudeError):
            model_backend.claude_generate("p", {}, "locator", run=cli(reply))
        [line] = model_usage.read(self.folder / "usage.jsonl")
        self.assertEqual((line["backend"], line["agent"], line["done_reason"]), ("claude", "locator", "error"))
        self.assertEqual((line["prompt_tokens"], line["output_tokens"]), (1500, 40))
        self.assertTrue(line["purpose"].startswith("failed: Claude answered with an error"))

    def test_a_crashed_cli_and_a_timeout_are_logged_with_their_time(self):
        with self.assertRaises(model_backend.ClaudeError):
            model_backend.claude_generate("p", {}, "plan", run=cli("", 1, "not logged in"))

        def hangs(command, **kwargs):
            raise subprocess.TimeoutExpired(command, kwargs.get("timeout"))

        with self.assertRaises(model_backend.ClaudeError):
            model_backend.claude_generate("p", {}, "plan", run=hangs)
        lines = model_usage.read(self.folder / "usage.jsonl")
        self.assertEqual([line["done_reason"] for line in lines], ["error", "error"])
        self.assertEqual(model_usage.summarize(self.folder / "usage.jsonl")["calls"], 2,
                         "failed calls count in the build's model calls")


class ModelStageLimit(Folder):
    def context(self):
        logs = self.folder / "logs"
        logs.mkdir(exist_ok=True)
        return {"logs": logs, "report": {"stages": {}}, "build": "b1"}

    def test_a_stage_running_too_long_is_stopped_and_fails_the_build(self):
        context = self.context()
        with mock.patch.object(orchestrator, "MODEL_STAGE_TIMEOUT_S", 1):
            with self.assertRaises(orchestrator.StageError) as raised:
                orchestrator.model_stage(context, "plan", [sys.executable, "-c", "import time; time.sleep(30)"])
        self.assertIn("plan ran longer than 1 s", str(raised.exception))
        self.assertEqual(context["report"]["stages"]["plan"]["status"], orchestrator.RUN_TIMEOUT)

    def test_a_stage_within_the_limit_runs_as_before(self):
        context = self.context()
        code = orchestrator.model_stage(context, "locate", [sys.executable, "-c", "print('ok')"])
        self.assertEqual((code, context["report"]["stages"]["locate"]["status"]), (0, "OK"))


class Replay(unittest.TestCase):
    def test_its_trees_own_python_else_this_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(replay_builds.tree_python(tmp), Path(sys.executable))
            own = Path(tmp) / ".venv" / "Scripts" / "python.exe"
            own.parent.mkdir(parents=True)
            own.write_text("", encoding="utf-8")
            self.assertEqual(replay_builds.tree_python(tmp), own)

    def test_each_builds_model_calls_by_stage_and_backend(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "t1" / "logs" / "model_usage.jsonl"
            log.parent.mkdir(parents=True)
            rows = [{"stage": "plan", "backend": "local", "prompt_tokens": 900, "output_tokens": 50, "total_tokens": 950,
                     "seconds": 4.0},
                    {"stage": "locate", "backend": "claude", "prompt_tokens": 300, "output_tokens": 20,
                     "total_tokens": 320, "seconds": 9.0, "done_reason": "error"}]
            log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            calls = replay_builds.model_calls(tmp, "t1")
            self.assertEqual((calls["calls"], calls["total_tokens"], calls["failed_calls"]), (2, 1270, 1))
            self.assertEqual(calls["by_stage"]["plan"]["total_tokens"], 950)
            self.assertEqual(calls["by_backend"]["claude"]["calls"], 1)
            self.assertIsNone(replay_builds.model_calls(tmp, "t2"))


if __name__ == "__main__":
    unittest.main()
