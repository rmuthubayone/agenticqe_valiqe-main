"""
DEP-04: Claude through the Claude API (claude.backend "api") beside the Claude Code CLI (the default). A fake HTTP
post: no network, no key of anyone's.

    python -m unittest agent.tests.test_claude_api_backend
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import model_backend  # noqa: E402
import model_usage  # noqa: E402

KEY = "sk-ant-test-0123456789"
OK = {"type": "message", "model": "claude-sonnet-5-5", "content": [{"type": "text", "text": '{"a": 1}'}],
      "usage": {"input_tokens": 10, "output_tokens": 4, "cache_read_input_tokens": 100,
                "cache_creation_input_tokens": 20}}


class Http:
    """A fake post(url, headers, body, timeout): answers in order (an exception is raised)."""

    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), []

    def __call__(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": headers, "body": body, "timeout": timeout})
        outcome = self.outcomes.pop(0) if self.outcomes else (200, OK)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class ReadTimeout(Exception):
    pass


class ApiBackend(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        os.environ[model_usage.LOG_ENV] = str(Path(self.folder.name) / "usage.jsonl")
        self.env = mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": KEY})
        self.env.start()
        self.saved = model_backend.API_BREAKER
        model_backend.API_BREAKER = model_backend.Breaker(label="the Claude API")

    def tearDown(self):
        self.env.stop()
        model_backend.API_BREAKER = self.saved
        del os.environ[model_usage.LOG_ENV]
        self.folder.cleanup()

    def config(self, **claude):
        cfg = model_backend.load_config(Path(self.folder.name) / "none.json")
        cfg["claude"].update({"backend": "api", "retries": 0, "retry_wait_s": 0,
                              "api_key_file": "", **claude})
        cfg["activities"]["test_case"] = {"use": "claude"}
        return cfg

    def ask(self, http, cfg=None, prompt="say"):
        return model_backend.claude_generate(prompt, {"type": "object"}, "test_case", cfg or self.config(), post=http)

    def test_default_backend_stays_the_cli(self):
        cfg = model_backend.load_config(Path(self.folder.name) / "none.json")
        self.assertEqual(model_backend.claude_backend(cfg), "cli")
        http = Http()
        with mock.patch.object(model_backend, "find_claude", return_value=""):
            with self.assertRaises(model_backend.ClaudeError) as ctx:
                model_backend.claude_generate("p", {}, "test_case", cfg, post=http)
        self.assertIn("Claude Code CLI was not found", str(ctx.exception))
        self.assertEqual(http.calls, [])

    def test_request_headers_body_and_cache_control(self):
        http = Http()
        result = self.ask(http)
        call = http.calls[0]
        self.assertEqual(call["url"], "https://api.anthropic.com/v1/messages")
        self.assertEqual(call["headers"], {"x-api-key": KEY, "anthropic-version": "2023-06-01",
                                           "content-type": "application/json"})
        self.assertEqual(call["body"]["model"], "claude-sonnet-5-5")
        self.assertEqual(call["body"]["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertIn("say", call["body"]["messages"][0]["content"])
        self.assertEqual(json.loads(result["response"]), {"a": 1})

    def test_usage_is_recorded_with_cache_tokens(self):
        result = self.ask(Http())
        self.assertEqual((result["prompt_eval_count"], result["eval_count"], result["cache_read_tokens"],
                          result["cache_write_tokens"]), (130, 4, 100, 20))
        model_usage.record(result, "test_case")
        line = json.loads(Path(os.environ[model_usage.LOG_ENV]).read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(line["backend"], "claude")
        self.assertNotIn(KEY, json.dumps(line))

    def test_fenced_json_is_parsed_and_other_text_is_an_error(self):
        fenced = {**OK, "content": [{"type": "text", "text": '```json\n{"b": 2}\n```'}]}
        self.assertEqual(json.loads(self.ask(Http((200, fenced)))["response"]), {"b": 2})
        words = {**OK, "content": [{"type": "text", "text": "no json here"}]}
        with self.assertRaises(model_backend.ClaudeError):
            self.ask(Http((200, words)))

    def test_secrets_are_masked_in_the_request_and_restored(self):
        with mock.patch.dict(os.environ, {"QE_SECRET_PW": "hunter2hunter2"}):
            http = Http()
            self.ask(http, prompt="the password is hunter2hunter2")
        sent = json.dumps(http.calls[0]["body"])
        self.assertNotIn("hunter2hunter2", sent)

    def test_the_key_comes_from_a_secrets_file_and_is_never_in_an_error(self):
        secrets = Path(self.folder.name) / "k.secrets.json"
        secrets.write_text(json.dumps({"anthropic_api_key": "file-key-123"}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            http = Http()
            self.ask(http, self.config(api_key_file=str(secrets)))
            self.assertEqual(http.calls[0]["headers"]["x-api-key"], "file-key-123")
            with self.assertRaises(model_backend.ClaudeError) as ctx:
                self.ask(Http(), self.config(api_key_file=str(Path(self.folder.name) / "absent.json")))
            self.assertIn("no Claude API key", str(ctx.exception))
        with self.assertRaises(model_backend.ClaudeError) as ctx:
            self.ask(Http((401, {"type": "error", "error": {"message": "invalid x-api-key"}})))
        self.assertNotIn(KEY, str(ctx.exception))

    def test_retries_a_busy_answer_then_gives_up(self):
        http = Http((529, {}), (200, OK))
        self.ask(http, self.config(retries=1))
        self.assertEqual(len(http.calls), 2)
        http = Http((529, {}), (529, {}))
        with self.assertRaises(model_backend.ClaudeError):
            self.ask(http, self.config(retries=1))
        self.assertEqual(len(http.calls), 2)
        http = Http((400, {"type": "error", "error": {"message": "bad"}}))      # a wrong request is not retried
        with self.assertRaises(model_backend.ClaudeError):
            self.ask(http, self.config(retries=3))
        self.assertEqual(len(http.calls), 1)

    def test_breaker_opens_after_timeouts(self):
        cfg = self.config(breaker_timeouts=2)
        http = Http(ReadTimeout(), ReadTimeout())
        for _ in range(2):
            with self.assertRaises(model_backend.ClaudeError):
                self.ask(http, cfg)
        with self.assertRaises(model_backend.ClaudeError) as ctx:
            self.ask(http, cfg)
        self.assertIn("the Claude API is skipped", str(ctx.exception))
        self.assertEqual(len(http.calls), 2)

    def test_an_alias_without_an_id_is_refused(self):
        cfg = self.config(api_models={})
        with self.assertRaises(model_backend.ClaudeError) as ctx:
            self.ask(Http(), cfg)
        self.assertIn("api_models", str(ctx.exception))

    def test_failed_calls_reach_the_usage_log(self):
        with self.assertRaises(model_backend.ClaudeError):
            self.ask(Http((500, {})))
        text = Path(os.environ[model_usage.LOG_ENV]).read_text(encoding="utf-8")
        self.assertIn('"error"', text)


if __name__ == "__main__":
    unittest.main()
