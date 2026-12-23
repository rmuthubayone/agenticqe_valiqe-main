"""
ARC-55: every local model call goes through model_backend - one place for the model's name and address, one time
limit, retry and failure log, a circuit breaker after consecutive timeouts, and the keep-alive from the config.
Fake posts and a fake clock: no network, no Ollama.

    python -m unittest agent.tests.test_model_breaker
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import keyword_groups  # noqa: E402
import local_Agent  # noqa: E402
import locator_agent  # noqa: E402
import model_backend  # noqa: E402
import model_usage  # noqa: E402


class ReadTimeout(Exception):
    """Named as the HTTP library's timeout is (the backend tells a timeout by the name)."""


class Answer:
    status_code = 200

    def __init__(self, body=None):
        self.body = body or {"response": "{}", "prompt_eval_count": 1, "eval_count": 1}

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class Server:
    """A fake post: answers in order (an exception is raised), counts the calls."""

    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), []

    def __call__(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        outcome = self.outcomes.pop(0) if self.outcomes else Answer()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def config(**local):
    base = model_backend.load_config(Path(tempfile.gettempdir()) / "no_such_model_config.json")
    base["local"].update({"retries": 0, "retry_wait_s": 0, **local})
    return base


class Breaker(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.saved = model_backend.BREAKER
        model_backend.BREAKER = model_backend.Breaker(self.clock)
        self.folder = tempfile.TemporaryDirectory()
        os.environ[model_usage.LOG_ENV] = str(Path(self.folder.name) / "usage.jsonl")

    def tearDown(self):
        model_backend.BREAKER = self.saved
        del os.environ[model_usage.LOG_ENV]
        self.folder.cleanup()

    def ask(self, server, cfg=None, how="generate"):
        cfg = cfg or config()
        if how == "generate":
            return model_backend.local_generate("p", {"type": "object"}, cfg, post=server, activity_name="plan")
        return model_backend.ollama_call(server, "http://x/api/generate", {"model": "m", "prompt": "p"}, "locator", cfg)

    def test_three_timeouts_in_a_row_make_further_calls_fail_at_once_with_a_clear_message(self):
        for how in ("generate", "call"):
            model_backend.BREAKER.reset()
            server = Server(*[ReadTimeout("slow")] * 3)
            for _ in range(3):
                with self.assertRaisesRegex(model_backend.LocalError, "did not answer"):
                    self.ask(server, how=how)
            before = len(server.calls)
            with self.assertRaisesRegex(model_backend.LocalError, r"skipped for \d+s more: it timed out 3 times in a row"):
                self.ask(server, how=how)
            self.assertEqual(len(server.calls), before, "the server is not called while the breaker is open")
            lines = [json.loads(line) for line in
                     Path(os.environ[model_usage.LOG_ENV]).read_text(encoding="utf-8").splitlines()]
            self.assertTrue(any("skipped" in (line.get("purpose") or "") for line in lines), "the refusal is logged")
            Path(os.environ[model_usage.LOG_ENV]).unlink()

    def test_after_the_cool_down_one_trial_call_closes_or_reopens_the_breaker(self):
        cfg = config(breaker_timeouts=2, breaker_cooldown_s=30)
        server = Server(ReadTimeout("slow"), ReadTimeout("slow"))
        for _ in range(2):
            with self.assertRaises(model_backend.LocalError):
                self.ask(server, cfg)
        self.clock.now += 29
        with self.assertRaisesRegex(model_backend.LocalError, "skipped"):
            self.ask(server, cfg)
        self.clock.now += 2                                           # the cool-down is over
        server.outcomes = [ReadTimeout("still slow")]
        with self.assertRaisesRegex(model_backend.LocalError, "did not answer"):
            self.ask(server, cfg)                                     # the trial call, and it times out
        with self.assertRaisesRegex(model_backend.LocalError, "skipped"):
            self.ask(server, cfg)                                     # open again at once
        self.clock.now += 31
        server.outcomes = [Answer()]
        self.assertEqual(self.ask(server, cfg)["response"], "{}")     # the trial answers: closed
        self.assertEqual(self.ask(server, cfg)["response"], "{}")
        self.assertEqual(model_backend.BREAKER.timeouts, 0)

    def test_only_one_trial_call_is_out_at_a_time(self):
        cfg = config(breaker_timeouts=1, breaker_cooldown_s=5)
        with self.assertRaises(model_backend.LocalError):
            self.ask(Server(ReadTimeout("slow")), cfg)
        self.clock.now += 6
        model_backend.BREAKER.before(cfg["local"])                    # a trial call starts and has not answered
        with self.assertRaisesRegex(model_backend.LocalError, "trial call"):
            self.ask(Server(), cfg)

    def test_an_answer_or_another_failure_does_not_count_as_consecutive_timeouts(self):
        server = Server(ReadTimeout("a"), ReadTimeout("b"), Answer(), ReadTimeout("c"), ReadTimeout("d"))
        for expected_error in (True, True, False, True, True):
            if expected_error:
                with self.assertRaises(model_backend.LocalError):
                    self.ask(server)
            else:
                self.ask(server)
        self.assertEqual(model_backend.BREAKER.timeouts, 2)           # not 4: the answer reset it
        self.assertEqual(self.ask(Server())["response"], "{}")        # still closed
        # a refused connection is not a timeout
        model_backend.BREAKER.reset()
        refused = Server(*[ConnectionError("refused")] * 5)
        for _ in range(5):
            with self.assertRaisesRegex(model_backend.LocalError, "could not be reached"):
                self.ask(refused)
        self.assertEqual(len(refused.calls), 5)

    def test_a_limit_of_zero_turns_the_breaker_off(self):
        cfg = config(breaker_timeouts=0)
        server = Server(*[ReadTimeout("slow")] * 6)
        for _ in range(6):
            with self.assertRaisesRegex(model_backend.LocalError, "did not answer"):
                self.ask(server, cfg)
        self.assertEqual(len(server.calls), 6)

    def test_the_unload_is_under_the_same_breaker_and_time_limit(self):
        cfg = config(breaker_timeouts=1, timeout_s=7)
        server = Server(ReadTimeout("slow"))
        with self.assertRaises(ReadTimeout):
            model_backend.local_unload(server, "http://x", "m", cfg)
        self.assertEqual(server.calls[0]["timeout"], 7)
        with self.assertRaisesRegex(model_backend.LocalError, "skipped"):
            model_backend.local_unload(server, "http://x", "m", cfg)
        self.assertEqual(len(server.calls), 1)

    def test_keep_alive_comes_from_the_config(self):
        server = Server()
        self.ask(server, config(keep_alive="10m"))
        self.assertEqual(server.calls[0]["json"]["keep_alive"], "10m")
        server = Server()
        self.ask(server)
        self.assertEqual(server.calls[0]["json"]["keep_alive"], 0)
        self.assertEqual(model_backend.keep_alive(config(keep_alive="2m")), "2m")


class OnePlace(unittest.TestCase):
    def test_the_agents_read_the_local_model_and_address_from_the_model_config(self):
        cfg = model_backend.load_config()
        for module in (local_Agent, locator_agent, keyword_groups):
            self.assertEqual((module.MODEL, module.OLLAMA_URL), (cfg["local"]["model"], cfg["local"]["url"]), module.__name__)

    def test_a_model_config_that_names_another_model_changes_all_three(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "model_config.json"
            path.write_text(json.dumps({"local": {"model": "another-model:7b", "url": "http://127.0.0.1:9/api/generate"}}),
                            encoding="utf-8")
            code = ("import sys; sys.path.insert(0, sys.argv[1]); import local_Agent, locator_agent, keyword_groups; "
                    "print([(m.MODEL, m.OLLAMA_URL) for m in (local_Agent, locator_agent, keyword_groups)])")
            done = subprocess.run([sys.executable, "-c", code, _SRC], capture_output=True, text=True, timeout=120,
                                  env={**os.environ, model_backend.CONFIG_ENV: str(path)})
            self.assertEqual(done.stdout.strip(),
                             str([("another-model:7b", "http://127.0.0.1:9/api/generate")] * 3), done.stderr[-300:])

    def test_the_keyword_name_and_plan_calls_go_through_the_shared_backend(self):
        seen = []
        real = model_backend.ollama_call

        def spy(post, url, body, activity_name, config=None):
            seen.append(activity_name)
            return real(post, url, body, activity_name, config)

        server = Server(Answer({"response": '{"name": "Sign In"}', "prompt_eval_count": 1, "eval_count": 1}))
        with mock.patch.object(model_backend, "ollama_call", spy), mock.patch("requests.post", server), \
                mock.patch.object(keyword_groups, "record_model_usage"), \
                mock.patch.object(model_backend, "backend_for", return_value=model_backend.LOCAL):
            keyword_groups.ask_model("name it")
        self.assertEqual(seen, ["generator"])


if __name__ == "__main__":
    unittest.main()
