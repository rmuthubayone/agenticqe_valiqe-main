"""
ARC-55 follow-up: the reference reader and the page-name health probe read the local model's name and address from
the model config and send their calls through model_backend.ollama_call. A fake post stands in for the server.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

_AGENT = Path(__file__).resolve().parent.parent
for _folder in (_AGENT / "src", _AGENT / "reference" / "reader"):
    if str(_folder) not in sys.path:
        sys.path.insert(0, str(_folder))

import constructor_agent  # noqa: E402
import model_backend  # noqa: E402
import model_usage  # noqa: E402
import page_names  # noqa: E402
import reference_apps  # noqa: E402
import reference_index  # noqa: E402

URL = "http://127.0.0.1:5/api/generate"


class Answer:
    status_code = 200

    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class ReferenceLocalModel(unittest.TestCase):
    def setUp(self):
        for breaker in (model_backend.BREAKER, model_backend.API_BREAKER):   # ARC-55: one per process; a test's timeouts must not open it for the next
            breaker.reset()
            self.addCleanup(breaker.reset)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.log = Path(self._tmp.name) / "usage.jsonl"
        env = mock.patch.dict(os.environ, {model_usage.LOG_ENV: str(self.log), model_usage.BUILD_ENV: "b1"})
        env.start()
        self.addCleanup(env.stop)
        self.config = model_backend.load_config(Path(self._tmp.name) / "none.json")
        self.config["local"].update(url=URL, model="cfg-model", embed_model="cfg-embed", timeout_s=7,
                                    retries=0, retry_wait_s=0)
        patch = mock.patch.object(model_backend, "load_config", return_value=self.config)
        patch.start()
        self.addCleanup(patch.stop)
        self.calls = []

    def post_with(self, body, error=None):
        def post(url, json=None, timeout=None):
            self.calls.append((url, json, timeout))
            if error:
                raise error
            return Answer(body)
        patched = mock.patch.object(requests, "post", post)
        patched.start()
        self.addCleanup(patched.stop)

    def test_the_constructor_asks_the_config_address_with_the_config_time_limit(self):
        self.post_with({"response": '{"steps": []}', "done_reason": "stop"})
        self.assertEqual(constructor_agent.ask_model("p", {}, 2, model="cfg-model"), [])
        url, body, timeout = self.calls[0]
        self.assertEqual((url, body["model"], timeout), (URL, "cfg-model", 7))

    def test_the_application_naming_call_goes_through_the_shared_call(self):
        self.post_with({"response": '{"names": ["x"]}'})
        candidates = [{"name": "n", "tests": 1, "examples": ["e"]}]
        self.assertEqual(reference_apps.ask_model(candidates, [], model="cfg-model"), ["x"])
        self.assertEqual(self.calls[0][0], URL)
        self.assertIn("prompt_hash", model_backend.ollama_call(requests.post, URL, {"prompt": "q"}, "t", self.config))

    def test_embeddings_use_the_servers_embed_address_from_the_config(self):
        self.post_with({"embeddings": [[3.0, 4.0]]})
        self.assertEqual(reference_index.embed(["a"], "cfg-embed"), [[0.6, 0.8]])
        self.assertEqual(self.calls[0][0], "http://127.0.0.1:5/api/embed")
        self.assertEqual(self.calls[0][1]["model"], "cfg-embed")

    def test_a_failed_call_is_a_value_error_in_the_usage_log_and_trips_the_breaker(self):
        self.config["local"].update(breaker_timeouts=1, breaker_cooldown_s=60)

        class ConnectTimeout(Exception):
            pass

        self.post_with({}, error=ConnectTimeout("slow"))
        saved, model_backend.BREAKER = model_backend.BREAKER, model_backend.Breaker()
        self.addCleanup(setattr, model_backend, "BREAKER", saved)
        with self.assertRaises(ValueError):
            constructor_agent.ask_model("p", {}, 1, model="cfg-model")
        failed = [line for line in model_usage.read(self.log) if line.get("done_reason") == "error"]
        self.assertEqual(len(failed), 1)
        with self.assertRaises(ValueError) as refused:           # the breaker is open: no second post
            reference_apps.ask_model([{"name": "n", "tests": 1, "examples": []}], [], model="cfg-model")
        self.assertEqual(len(self.calls), 1)
        self.assertIn("skipped", str(refused.exception))

    def test_the_reference_reader_hides_a_value_by_the_one_shared_secret_rule(self):
        """Card numbers, security codes and gift card numbers count as secrets there, as everywhere (not only a
        password or PIN)."""
        for text in ("Enter the card number", "Type the CVV", "Gift card number", "the password", "the PIN"):
            self.assertEqual(constructor_agent.safe_value("4111", {"text": text, "data": ""}), ("<PASSWORD>", True), text)
        self.assertEqual(constructor_agent.safe_value("Alice", {"text": "Enter the passenger name"}), ("Alice", False))
        self.assertFalse(hasattr(constructor_agent, "SECRET_WORDS"), "no second copy of the rule")

    def test_the_model_names_are_the_configs_and_no_file_spells_the_address(self):
        import local_model
        self.assertEqual((local_model.model_name(), local_model.embed_model_name()), ("cfg-model", "cfg-embed"))
        for name in ("constructor_agent.py", "reference_apps.py", "reference_index.py", "local_model.py"):
            self.assertNotIn("11434", (_AGENT / "reference" / "reader" / name).read_text(encoding="utf-8"), name)
        self.assertNotIn("11434", (_AGENT / "src" / "page_names.py").read_text(encoding="utf-8"))

    def test_the_page_name_health_probe_asks_the_configured_server(self):
        seen = []

        class Reply:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def urlopen(url, timeout=None):
            seen.append(url)
            return Reply()

        with mock.patch("urllib.request.urlopen", urlopen):
            self.assertIsNone(page_names.model_running("page_names"))
        self.assertEqual(seen, ["http://127.0.0.1:5/api/tags"])


if __name__ == "__main__":
    unittest.main()
