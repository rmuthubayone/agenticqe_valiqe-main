"""
ARC-15 / ARC-16: the model calls the plan and locator agents make themselves (not through model_backend's
generate) have the shared time limit and bounded retry, and a failed one is in the usage log with its stage.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import local_Agent  # noqa: E402
import locator_agent  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
import model_backend  # noqa: E402
import model_usage  # noqa: E402


class ConnectTimeout(Exception):
    """Named as the HTTP library names its timeouts."""


class Response:
    status_code = 200

    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class DirectCalls(unittest.TestCase):
    def setUp(self):
        for breaker in (model_backend.BREAKER, model_backend.API_BREAKER):   # ARC-55: one per process; a test's timeouts must not open it for the next
            breaker.reset()
            self.addCleanup(breaker.reset)
        self._tmp = tempfile.TemporaryDirectory()
        self.log = Path(self._tmp.name) / "model_usage.jsonl"
        env = mock.patch.dict(os.environ, {model_usage.LOG_ENV: str(self.log), model_usage.BUILD_ENV: "b1"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self._tmp.cleanup)
        config = model_backend.load_config(Path(self._tmp.name) / "none.json")
        config["local"].update(timeout_s=7, retry_wait_s=0)
        patch = mock.patch.object(model_backend, "load_config", return_value=config)
        patch.start()
        self.addCleanup(patch.stop)

    def failed(self):
        return [line for line in model_usage.read(self.log) if line.get("done_reason") == "error"]

    def test_a_locator_call_has_the_shared_time_limit_and_a_timeout_is_a_failed_call(self):
        seen = []

        def post(url, json=None, timeout=None):
            seen.append(timeout)
            raise ConnectTimeout("read timed out")

        client = locator_agent.QwenClient()
        client.unloaded = True
        client.session.post = post
        with crawl_patch.object(locator_agent, "UNLOAD_EVERY_CALL", False), \
                crawl_patch.object(locator_agent, "MAX_ATTEMPTS", 1):
            with self.assertRaisesRegex(ValueError, "did not answer in 7s"):
                client.ask("p", {"type": "object"}, 50, purpose="x")
        self.assertEqual(seen, [7], "the shared timeout_s, no retry of a timeout by default")
        failed = self.failed()
        self.assertEqual(len(failed), 1)
        self.assertEqual((failed[0]["backend"], failed[0]["agent"]), ("local", "locator"))

    def test_a_plan_call_that_cannot_reach_the_model_is_retried_and_each_failure_logged(self):
        seen = []

        def post(url, json=None, timeout=None):
            seen.append(timeout)
            raise ConnectionError("refused")

        with mock.patch.object(local_Agent, "unload_model"), mock.patch.object(local_Agent.requests, "post", post):
            with self.assertRaises(ValueError):
                local_Agent.call_llm("p", {"type": "object"}, attempt=1)
        self.assertEqual(seen, [7, 7], "1 + retries tries under the shared limit")
        self.assertEqual([line["agent"] for line in self.failed()], ["plan", "plan"])


if __name__ == "__main__":
    unittest.main()
