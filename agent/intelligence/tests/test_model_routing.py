"""Model routing, Ollama at 127.0.0.1 and the Agent configuration / Models admin data (AGT-A..C, MOD-A..D)."""

import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

import helpers
from qeip import api as api_mod
from qeip.agent_config import AgentConfig, AGENT_BY_ID
from qeip.apps import CONFIG_FIELDS
from qeip.commands import load_pipeline_module
from qeip.config import Settings
from qeip.model_routing import ModelRouting
from qeip.readiness import is_embedding, loopback, ollama_base


REAL_BACKEND = Path(__file__).resolve().parents[2] / "src" / "model_backend.py"
# The copied model_backend imports its neighbours (model_usage, prompts, secret_values ...) by name: they come from
# the real pipeline folder, put last on the path, so the test runs alone too (it passed only after another module had
# loaded them). Copying them into the temporary folder instead would leave modules pointing at a deleted folder.
if str(REAL_BACKEND.parent) not in sys.path:
    sys.path.append(str(REAL_BACKEND.parent))


def copy_backend(src):
    shutil.copy(REAL_BACKEND, src / "model_backend.py")
    shutil.copy(REAL_BACKEND.with_name("state_home.py"), src / "state_home.py")

MODEL_CONFIG = {
    "claude": {"command": "", "model": "sonnet", "use_api_key": False},
    "local": {"url": "http://localhost:11434/api/generate", "model": "qwen2.5-coder:3b"},
    "activities": {"test_case": {"use": "claude"},
                   "plan": {"use": "local", "escalate_to": "claude"},
                   "locator": {"use": "local", "escalate_to": "claude"},
                   "task_names": {"use": "local"},
                   "triage": {"use": "local", "escalate_to": "claude"},
                   "supervisor": {"use": "claude", "model": "opus"}},
}


class OllamaAddressTests(unittest.TestCase):
    def test_localhost_is_called_at_127_0_0_1(self):
        self.assertEqual(loopback("http://localhost:11434/api/generate"), "http://127.0.0.1:11434/api/generate")
        self.assertEqual(loopback("http://gpu-box:11434/api/generate"), "http://gpu-box:11434/api/generate")
        self.assertEqual(ollama_base("http://localhost:11434/api/generate"), "http://127.0.0.1:11434")
        self.assertEqual(ollama_base(None), "http://127.0.0.1:11434")

    def test_embedding_models_are_recognised(self):
        self.assertTrue(is_embedding("nomic-embed-text:latest", "nomic-bert"))
        self.assertTrue(is_embedding("all-minilm", "bert"))
        self.assertFalse(is_embedding("qwen2.5-coder:3b", "qwen2"))


class ModelRoutingTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        copy_backend(self.paths.src)
        helpers.write(self.paths.src / "keyword_groups.py", 'MODEL = "qwen2.5:3b"\n')
        helpers.write(self.paths.agent / "model_config.json", MODEL_CONFIG)
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        for name in ("QE_MODEL_CONFIG", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
            os.environ.pop(name, None)
        self.cfg = AgentConfig(self.paths)
        self.routing = ModelRouting(self.paths, self.cfg, Settings(self.paths))
        self.backend = load_pipeline_module(self.paths.src / "model_backend.py")

    def tearDown(self):
        self.env.stop()
        self._repo.__exit__(None, None, None)

    def describe(self, cli=None):
        with mock.patch.object(self.backend, "find_claude", lambda command="": cli):
            return self.routing.describe()

    def test_one_row_per_activity_with_the_source_of_its_local_model(self):
        r = self.describe(cli="C:/claude.exe")
        rows = {a["activity"]: a for a in r["activities"]}
        self.assertEqual(set(self.backend.ACTIVITIES), set(rows))
        self.assertEqual((rows["plan"]["use"], rows["plan"]["escalate_to"], rows["plan"]["claude_model"]),
                         ("local", "claude", "sonnet"))
        self.assertIn("Planner", rows["plan"]["local_source"])
        self.assertEqual((rows["task_names"]["local_model"], rows["task_names"]["claude_model"]), ("qwen2.5:3b", None))
        self.assertIn("triage.model", rows["triage"]["local_source"])
        self.assertEqual((rows["supervisor"]["use"], rows["supervisor"]["claude_model"], rows["supervisor"]["local_model"]),
                         ("claude", "opus", None))
        # not in the file: the local model of model_config.json
        self.assertEqual((rows["page_names"]["use"], rows["page_names"]["local_source"]),
                         ("local", "model_config.json local.model"))
        self.assertEqual(r["claude"], {"cli": "C:/claude.exe", "found": True, "command": "", "model": "sonnet",
                                       "timeout_s": 600, "use_api_key": False, "api_key_set": False})
        # task_names uses another local model than the rest
        self.assertTrue(any("different models" in w for w in r["warnings"]))

    def test_a_job_waiting_for_the_claude_limit_shows_when_it_resumes(self):        # DEC-04
        import json
        import time
        folder = self.paths.data / "work" / "j1"
        folder.mkdir(parents=True)
        job = {"id": "j1", "status": "RUNNING"}
        self.assertIsNone(self.routing.claude_wait(job), "no marker: not waiting")
        marker = folder / self.backend.LIMIT_FILE
        marker.write_text(json.dumps({"until": time.time() + 600, "message": "Claude limit reached, resumes at 14:05"}),
                          encoding="utf-8")
        self.assertEqual(self.routing.claude_wait(job)["message"], "Claude limit reached, resumes at 14:05")
        self.assertIsNone(self.routing.claude_wait({**job, "status": "DONE"}), "an ended job is not waiting")
        marker.write_text(json.dumps({"until": time.time() - 7200, "message": "old"}), encoding="utf-8")
        self.assertIsNone(self.routing.claude_wait(job), "a marker a dead job left behind is ignored")
        marker.write_text("{broken", encoding="utf-8")
        self.assertIsNone(self.routing.claude_wait(job))

    def test_dec33_the_routing_knows_every_waiting_job_and_which_kinds_need_claude(self):
        import json
        import time
        for name, until in (("j1", time.time() + 600), ("j2", time.time() - 60)):
            folder = self.paths.data / "work" / name
            folder.mkdir(parents=True)
            (folder / self.backend.LIMIT_FILE).write_text(json.dumps({"until": until, "message": "m", "since": until - 60}),
                                                          encoding="utf-8")
        self.assertEqual([w["message"] for w in self.routing.claude_waits()], ["m"], "only the one not yet reset")
        self.assertFalse(hasattr(self.routing, "remember"), "reading a job's page writes nothing")
        # model_config.json: the build's activities (test_case, supervisor ...) use Claude; triage escalates to it;
        # api_cases is not listed, so it stays on the local model
        self.assertEqual([self.routing.uses_claude(k) for k in ("build", "learning", "triage", "api_cases")],
                         [True, True, True, False])
        local = {**MODEL_CONFIG, "activities": {n: {"use": "local"} for n in MODEL_CONFIG["activities"]}}
        helpers.write(self.paths.agent / "model_config.json", local)
        self.assertEqual([self.routing.uses_claude(k) for k in ("build", "triage")], [False, False])
        helpers.write(self.paths.agent / "model_config.json", {**local, "activities": {**local["activities"], "triage": {"use": "claude"}}})
        self.assertEqual([self.routing.uses_claude(k) for k in ("build", "triage")], [False, True],
                         "only the stage routed to Claude needs it")

    def test_planner_override_is_the_model_shown(self):
        self.cfg.save("planner", {"MODEL": "qwen2.5:3b"})
        rows = {a["activity"]: a for a in self.describe()["activities"]}
        self.assertEqual(rows["plan"]["local_model"], "qwen2.5:3b")

    def test_claude_missing_and_api_key_are_reported_without_the_key(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-secret-value"
        r = self.describe(cli=None)
        self.assertFalse(r["claude"]["found"])
        self.assertTrue(r["claude"]["api_key_set"])
        self.assertTrue(any("CLI was not found" in w for w in r["warnings"]))
        self.assertNotIn("sk-secret-value", repr(r))

    def test_agent_backends(self):
        r = self.describe()
        self.assertEqual(self.routing.agent_backend("supervisor", r)["use"], "claude")
        self.assertEqual(self.routing.agent_backend("planner", r)["activity"], "plan")
        self.assertIsNone(self.routing.agent_backend("crawler", r))

    def test_without_model_backend(self):
        (self.paths.src / "model_backend.py").unlink()
        r = self.routing.describe()
        self.assertEqual((r["file"], r["activities"]), (None, []))
        self.assertIn("not found", r["error"])

    def test_localhost_ollama_url_is_warned(self):
        self.assertTrue(any("127.0.0.1" in w for w in self.cfg.cross_checks("planner")))
        self.cfg.save("planner", {"OLLAMA_URL": "http://127.0.0.1:11434/api/generate"})
        self.assertFalse(any("names localhost" in w for w in self.cfg.cross_checks("planner")))


class CrawlerRunOptionTests(unittest.TestCase):
    def test_run_options_take_the_crawl_config_ranges(self):
        params = {p["key"]: p for p in AGENT_BY_ID["crawler"]["params"]}
        fields = {f["key"]: f for f in CONFIG_FIELDS}
        for key in ("max_depth", "max_minutes_per_page", "max_states_per_page"):
            field = fields[f"limits.{key}"]
            self.assertEqual((params[key]["type"], params[key]["min"], params[key]["max"]),
                             (field["type"], field["min"], field["max"]), key)


class ModelsApiTests(unittest.TestCase):
    """/api/models and /api/agents through the route functions (no server, no network)."""

    STATUS = {"base": "http://127.0.0.1:11434", "reachable": True, "running": [], "error": None,
              "installed": [{"name": "qwen2.5-coder:3b", "embedding": False},
                            {"name": "nomic-embed-text:latest", "embedding": True}]}

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        copy_backend(cls.paths.src)
        helpers.write(cls.paths.agent / "model_config.json", MODEL_CONFIG)
        cls.platform = api_mod.Platform(cls.paths, start_threads=False)
        cls.routes = {}

        class Collect:
            def add(self, method, path, fn):
                cls.routes[(method, path)] = fn
        api_mod.register_routes(Collect(), cls.platform)

    @classmethod
    def tearDownClass(cls):
        cls.platform.close()
        cls._repo.__exit__(None, None, None)

    def call(self, method, path, body=None):
        req = mock.Mock()
        req.json.return_value = body or {}
        return self.routes[(method, path)](req)

    def test_models_lists_every_activity_and_claude(self):
        with mock.patch.object(api_mod, "ollama_status", lambda url: self.STATUS):
            m = self.call("GET", "/api/models")
        rows = {a["activity"]: a for a in m["routing"]["activities"]}
        self.assertTrue(rows["plan"]["installed"])
        self.assertIsNone(rows["supervisor"]["installed"])
        self.assertIn("model", m["routing"]["claude"])

    def test_no_latency_test_for_an_embedding_model(self):
        with mock.patch.object(api_mod, "ollama_status", lambda url: self.STATUS), \
                mock.patch.object(self.platform, "submit_model_probe", lambda model, url: "job1"):
            with self.assertRaises(api_mod.ApiError) as err:
                self.call("POST", "/api/models/test", {"model": "nomic-embed-text"})
            self.assertEqual(err.exception.status, 400)
            self.assertEqual(self.call("POST", "/api/models/test", {"model": "qwen2.5-coder:3b"}), {"jobs": ["job1"]})

    def test_agents_carry_their_backend(self):
        data = self.call("GET", "/api/agents")
        agents = {a["id"]: a for a in data["agents"]}
        self.assertEqual(agents["supervisor"]["backend"]["use"], "claude")
        self.assertEqual(agents["locator"]["backend"]["use"], "local")
        self.assertIsNone(agents["crawler"]["backend"])
        self.assertTrue(data["routing"]["activities"])


if __name__ == "__main__":
    unittest.main()
