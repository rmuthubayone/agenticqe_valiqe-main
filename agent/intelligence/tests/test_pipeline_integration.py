"""
Pipeline integration tests: agent configuration, applications, commands,
ingestion, triage and pipeline file readers, on a throwaway mini repository.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import json
import os
import tempfile
import time
from types import SimpleNamespace
import unittest
from pathlib import Path

import helpers
from qeip import schema
from qeip.agent_config import AgentConfig, AGENTS
from qeip.apps import Apps
from qeip.commands import CommandBuilder as RealCommandBuilder


class CommandBuilder(RealCommandBuilder):
    """The builder with the project's framework chosen (kind and application: a request names no framework of its own
    here); a request that names none is refused (test_a_build_with_no_framework_chosen_is_refused)."""

    CHOSEN = {"framework_kind": "robot"}

    def build(self, req, *args, **kwargs):
        return super().build({**self.CHOSEN, **req}, *args, **kwargs)

    def run(self, req, *args, **kwargs):
        return super().run({**self.CHOSEN, **req}, *args, **kwargs)
from qeip.config import Settings, read_json
from qeip.ingest import ingest_orchestrator_job, ingest_crawl_job
from qeip.elements import Elements
from qeip.pipeline_files import PipelineFiles, published_dirs
from qeip.store import Store
from qeip.testdata import TestData
from qeip.triage import Triage


class AgentConfigTests(unittest.TestCase):
    def test_defaults_come_from_source_and_module_params_are_not_applied(self):
        with helpers.temp_repo() as paths:
            cfg = AgentConfig(paths)
            planner = next(a for a in cfg.describe() if a["id"] == "planner")
            by_key = {p["key"]: p for p in planner["params"]}
            self.assertEqual(by_key["MODEL"]["default"], "qwen2.5-coder:3b")
            self.assertEqual(by_key["BATCH_STEPS"]["default"], 6)
            self.assertFalse(by_key["MODEL"]["applied"])
            self.assertEqual(by_key["MODEL"]["route"], "module")
            # the stub's locator context differs from the planner's
            self.assertTrue(any("context sizes differ" in w for w in planner["warnings"]))

    def test_every_module_param_exists_in_the_real_pipeline_files(self):
        """The registry must match agent/src (read only): a renamed constant fails here."""
        from qeip.agent_config import read_constants
        real_src = Path(__file__).resolve().parents[2] / "src"
        for agent in AGENTS:
            for p in agent["params"]:
                if p["route"] != "module":
                    continue
                file, name = p["target"].split(":")
                found = read_constants(real_src / file, {name})
                self.assertIn(name, found, f"{agent['id']}.{p['key']} not in {file}")
                value, err = schema.validate(p, found[name])
                self.assertIsNone(err, f"{agent['id']}.{p['key']} = {found[name]!r}: {err}")

    def test_every_module_param_is_a_setting_the_script_reads_through_overrides_for(self):
        """ARC-61: a script reads only the names it lists for overrides_for; the registry must be inside them."""
        import ast
        real_src = Path(__file__).resolve().parents[2] / "src"
        listed = {}
        for agent in AGENTS:
            for p in agent["params"]:
                if p["route"] == "module":
                    file, name = p["target"].split(":")
                    if file not in listed:
                        from qeip.agent_config import source_files        # ARC-60: a script's settings may be in its parts
                        names = set()
                        for part in source_files(real_src / file):
                            for node in ast.walk(ast.parse(part.read_text(encoding="utf-8"))):
                                if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "overrides_for":
                                    names |= {k.value for d in node.args[1:] if isinstance(d, ast.Dict) for k in d.keys}
                        listed[file] = names
                    self.assertIn(name, listed[file], f"{agent['id']}.{p['key']} is not read through overrides_for in {file}")

    def test_save_override_reset_and_validation(self):
        with helpers.temp_repo() as paths:
            cfg = AgentConfig(paths)
            cfg.save("runner", {"parallel": 3})
            self.assertEqual(cfg.effective("runner")["parallel"], 3)
            with self.assertRaises(ValueError) as ctx:
                cfg.save("runner", {"parallel": 99})
            self.assertIn("parallel", ctx.exception.args[0])
            cfg.save("runner", {"parallel": None})
            self.assertEqual(cfg.effective("runner")["parallel"], 1)
            self.assertEqual(read_json(paths.config / "agents.json"), {"orchestrator": {"framework": "shop"}})
            cfg.save("planner", {"BATCH_STEPS": 4})                 # saved, not applied
            self.assertEqual(cfg.effective("planner")["BATCH_STEPS"], 4)
            self.assertIn("BATCH_STEPS = 6", (paths.src / "local_Agent.py").read_text())

    def test_file_route_writes_file_with_backup_and_keeps_comments(self):
        with helpers.temp_repo() as paths:
            cfg = AgentConfig(paths)
            before, after = cfg.save("test_data", {"min_repeated_items": 5,
                                                   "chrome_words": ["masthead", "sidebar"]})
            data = read_json(paths.src / "test_data.json")
            self.assertEqual(data["min_repeated_items"], 5)
            self.assertEqual(data["chrome_words"], ["masthead", "sidebar"])
            self.assertEqual(data["//marker"], "A value between markers is data")
            self.assertEqual(before["min_repeated_items"], 3)
            self.assertEqual(len(list(paths.backups.glob("test_data.*.json"))), 1)
            with self.assertRaises(ValueError):
                cfg.save("test_data", {"marker": None})
            with self.assertRaises(ValueError):
                cfg.save("action_catalog", {"actions": {"NEW": {"words": []}}})

    def test_cache_key_counts_only_applied_params(self):
        with helpers.temp_repo() as paths:
            cfg = AgentConfig(paths)
            key = cfg.cache_key()
            cfg.save("planner", {"MODEL": "other"})                   # module route
            self.assertEqual(cfg.cache_key(), key)


class OverrideRouteTests(unittest.TestCase):
    def test_module_params_applied_when_the_script_reads_overrides(self):
        with helpers.temp_repo() as paths:
            planner = paths.src / "local_Agent.py"
            planner.write_text(planner.read_text() + '\n_SET = overrides_for("local_Agent.py", {})\n')
            cfg = AgentConfig(paths)
            described = {p["key"]: p for a in cfg.describe() if a["id"] == "planner" for p in a["params"]}
            self.assertTrue(described["MODEL"]["applied"])
            # the stub stands alone: the real script's part files (copied into the throwaway source) read overrides
            from qeip.agent_config import source_files
            for part in source_files(paths.src / "locator_agent.py")[1:]:
                part.unlink()
            locator = {p["key"]: p for a in cfg.describe() if a["id"] == "locator" for p in a["params"]}
            self.assertFalse(locator["MODEL"]["applied"], "the stub locator does not read overrides")
            cb = CommandBuilder(paths, cfg, Apps(paths), Settings(paths))
            (_, _, env, params), = cb.build({"tests": "all"})
            self.assertNotIn("QE_AGENT_OVERRIDES", env, "nothing overridden yet")
            key = cfg.cache_key()
            cfg.save("planner", {"MODEL": "qwen2.5:7b", "BATCH_STEPS": 4})
            self.assertNotEqual(cfg.cache_key(), key, "an applied model setting changes the cache key")
            (_, argv, env, params), = cb.build({"tests": "all"}, last_cache_key=key)
            self.assertIn("--fresh", argv)
            data = read_json(env["QE_AGENT_OVERRIDES"])
            self.assertEqual(data, {"local_Agent.py": {"MODEL": "qwen2.5:7b", "BATCH_STEPS": 4}})
            self.assertEqual(params["agent_overrides"], data)
            (_, _, run_env, _), = cb.run({"tests": "all"})
            self.assertEqual(run_env["QE_AGENT_OVERRIDES"], env["QE_AGENT_OVERRIDES"])
            first = env["QE_AGENT_OVERRIDES"]
            cfg.save("planner", {"BATCH_STEPS": 5})
            (_, _, env2, _), = cb.build({"tests": "all"})
            self.assertNotEqual(env2["QE_AGENT_OVERRIDES"], first, "a queued job keeps its own snapshot")
            self.assertEqual(read_json(first)["local_Agent.py"]["BATCH_STEPS"], 4)


class AppsTests(unittest.TestCase):
    def test_list_form_masking_and_save(self):
        with helpers.temp_repo() as paths:
            apps = Apps(paths)
            self.assertEqual(apps.names(), ["demo"])
            form = apps.config_form("demo")
            self.assertEqual(form["values"]["inputs"]["password"], schema.MASK)
            self.assertEqual(form["values"]["workers"], "2")
            apps.save_config("demo", {"inputs": {"search": "hats", "password": schema.MASK},
                                      "limits.max_depth": None, "site.max_pages": 50})
            raw = apps.raw_config("demo")
            self.assertEqual(raw["inputs"], {"search": "hats", "password": "hunter22"})
            self.assertNotIn("limits", raw)
            self.assertEqual(raw["site"]["max_pages"], 50)
            with self.assertRaises(ValueError):
                apps.save_config("demo", {"start_url": None})
            with self.assertRaises(ValueError):
                apps.save_config("demo", {"start_url": "ftp://x"})

    def test_environment_config_is_derived_without_touching_the_app_file(self):
        with helpers.temp_repo() as paths:
            apps = Apps(paths)
            self.assertEqual(apps.environment_config("demo", "default"), paths.crawl_configs / "demo.json")
            apps.save_environments("demo", [
                {"name": "default", "start_url": "https://demo.example.com/"},
                {"name": "qa", "start_url": "https://qa.demo.example.com/"}])
            derived = apps.environment_config("demo", "qa")
            data = read_json(derived)
            self.assertEqual(data["start_url"], "https://qa.demo.example.com/")
            self.assertEqual(data["allowed_domains"], ["qa.demo.example.com"])
            self.assertTrue(Path(data["credentials_file"]).is_absolute())
            self.assertEqual(apps.raw_config("demo")["start_url"], "https://demo.example.com/")
            with self.assertRaises(ValueError):
                apps.save_environments("demo", [{"name": "a", "start_url": "x"}])

    def test_identities_report_presence_never_values(self):
        with helpers.temp_repo() as paths:
            info = Apps(paths).identities("demo")
            text = json.dumps(info)
            self.assertNotIn("a@b.c", text)
            buyer = next(i for i in info["identities"] if i["name"] == "buyer")
            self.assertEqual(buyer["secrets"], [{"key": "buyer.email", "present": True}])
            self.assertFalse(buyer["manual_sign_in"])
            manual = next(i for i in info["identities"] if i["name"] == "manual")
            self.assertTrue(manual["manual_sign_in"])

    def test_create(self):
        with helpers.temp_repo() as paths:
            apps = Apps(paths)
            apps.create("new_app", "https://n.example.com")
            self.assertIn("new_app", apps.names())
            with self.assertRaises(ValueError):
                apps.create("new_app", "https://n.example.com")
            with self.assertRaises(ValueError):
                apps.create("../evil", "https://n.example.com")


class CommandTests(unittest.TestCase):
    def builder(self, paths):
        cfg = AgentConfig(paths)
        return CommandBuilder(paths, cfg, Apps(paths), Settings(paths)), cfg

    def test_test_cases_come_from_the_pipelines_lister(self):
        """The pipeline's find_test_cases (test_case_format.py, the one the orchestrator's batch uses) - never the
        orchestrator itself, which imports the whole pipeline (NEW-198: the first list after a restart)."""
        with helpers.temp_repo() as paths:
            cb, _ = self.builder(paths)
            helpers.write(paths.src / "orchestrator.py", "raise RuntimeError('the pipeline was imported')\n")
            self.assertEqual(sorted(t["name"] for t in cb.test_cases()), ["single", "t1"])
            self.assertEqual(cb.test_case_errors(), [])
            # a lister module without find_test_cases: no tests and an error, not a crash
            helpers.write(paths.src / "test_case_format.py", "X = 1\n")
            os.utime(paths.src / "test_case_format.py", (1, 1))
            self.assertEqual(cb.test_cases(), [])
            self.assertIn("find_test_cases", cb.test_case_errors()[0])

    def test_real_find_test_cases(self):
        """The real pipeline's rule (agent/src, read only) on a throwaway tests folder:
        any JSON file with a steps list is a test, whatever its name; data files are not."""
        from qeip.commands import load_find_test_cases
        find = load_find_test_cases(Path(__file__).resolve().parents[2] / "src")
        with helpers.temp_repo() as paths:
            tc = paths.agent / "input" / "test_cases"
            helpers.write(tc / "Single" / "data_decisions.json", {"decisions": []})
            found, errors = find(tc)
            self.assertEqual(sorted(name for name, _ in found), ["single", "t1"])
            self.assertEqual(errors, [])
            helpers.write(tc / "other" / "t1.json", {"steps": []})
            found, errors = find(tc)
            self.assertTrue(any("t1" in e for e in errors), errors)

    def test_a_build_or_run_with_no_framework_chosen_is_refused(self):
        """RUL-25: no framework is a default - a build or run names the project's framework, or is refused, in a
        sentence that says where to choose it (the project's Frameworks settings)."""
        with helpers.temp_repo() as paths:
            cb, cfg = self.builder(paths)
            for command in (cb.build, cb.run):
                for request in ({"framework_kind": None}, {"app": ""}):
                    with self.subTest(command=command.__name__, request=request):
                        if "app" in request:
                            cfg.save("orchestrator", {"framework": None})      # no application of its own either
                        with self.assertRaises(ValueError) as caught:
                            command({"tests": "all", **request})
                        self.assertIn("No framework is chosen", caught.exception.args[0]["publish_framework"])
                        self.assertIn("Frameworks", caught.exception.args[0]["publish_framework"])
            # chosen: Robot or Playwright, the pipeline is told the framework and its application
            cfg.save("orchestrator", {"framework": "shop"})
            (_, argv, _, params), = cb.build({"tests": "all"})
            self.assertEqual((argv[argv.index("--framework") + 1], argv[argv.index("--framework-targets") + 1]),
                             ("shop", "robot"))
            (_, argv, _, _), = cb.run({"tests": "all", "framework_kind": "playwright", "framework_target": "playwright-ts"})
            self.assertEqual(argv[argv.index("--framework-targets") + 1], "playwright-ts")

    def test_build_commands(self):
        with helpers.temp_repo() as paths:
            cb, cfg = self.builder(paths)
            (title, argv, env, params), = cb.build({"tests": "all"})
            self.assertIn("--tests-dir", argv)
            self.assertEqual(argv[argv.index("--run") + 1], "none")
            self.assertNotIn("--fresh", argv)
            self.assertNotIn("--discard-edits", argv)
            jobs = cb.build({"tests": ["t1", "single"], "fresh": True, "start_at": "plan", "discard_edits": True})
            self.assertEqual(len(jobs), 2)
            self.assertIn("--fresh", jobs[0][1])
            self.assertIn("--discard-edits", jobs[0][1])
            (_, argv, _, _), = cb.build({"tests": "all", "discard_edits": False})
            self.assertNotIn("--discard-edits", argv)
            self.assertEqual(jobs[0][1][jobs[0][1].index("--start-at") + 1], "plan")
            # BUG-104: the testers' data files are reset only when asked for, apart from discarding edits
            self.assertNotIn("--reset-data", jobs[0][1])
            (_, argv, _, params), = cb.build({"tests": "all", "reset_data": True})
            self.assertIn("--reset-data", argv)
            self.assertNotIn("--discard-edits", argv)
            self.assertTrue(params["options"]["reset_data"])
            (_, argv, _, _), = cb.build({"tests": "all", "discard_edits": True})
            self.assertNotIn("--reset-data", argv)
            with self.assertRaises(ValueError):
                cb.build({"tests": "all", "reset_data": "yes please"})
            with self.assertRaises(ValueError):
                cb.build({"tests": ["nope"]})
            with self.assertRaises(ValueError):
                cb.build({"overlap": 50})
            (_, argv, _, params), = cb.build({"tests": "all"}, last_cache_key="different")
            self.assertIn("--fresh", argv)
            self.assertIn("edited", params["fresh_reason"])

    def test_build_end_at(self):
        with helpers.temp_repo() as paths:
            cb, _ = self.builder(paths)
            (_, argv, _, params), = cb.build({"tests": "all"})
            self.assertEqual(params["options"]["end_at"], "run", "default: build, then run")
            self.assertNotIn("--stop-after", argv)
            (_, argv, _, _), = cb.build({"tests": "all", "end_at": "plan"})
            self.assertEqual(argv[argv.index("--stop-after") + 1], "pages", "step 3 ends with Assign pages")
            self.assertEqual(argv[argv.index("--run") + 1], "none")
            (_, argv, _, _), = cb.build({"tests": "all", "end_at": "publish"})
            self.assertNotIn("--stop-after", argv)
            with self.assertRaises(ValueError):
                cb.build({"tests": "all", "start_at": "plan", "end_at": "route"})
            with self.assertRaises(ValueError):
                cb.build({"tests": "all", "end_at": "nowhere"})

    def test_run_commands_use_agent_config_and_request_values(self):
        with helpers.temp_repo() as paths:
            cb, cfg = self.builder(paths)
            cfg.save("runner", {"browser": "headed", "parallel": 4})
            (_, argv, env, _), = cb.run({"tests": "all"})
            self.assertIn("--headed", argv)
            self.assertEqual(env["QE_BROWSER"], "headed")
            self.assertEqual(argv[argv.index("--parallel") + 1], "4")
            self.assertEqual(argv[argv.index("--start-at") + 1], "run")
            (_, argv, _, _), = cb.run({"tests": ["t1"], "mode": "dry", "browser": "headless"})
            self.assertIn("--test-case", argv)
            self.assertEqual(argv[argv.index("--run") + 1], "dry")
            self.assertNotIn("--parallel", argv)

    def test_a_run_job_with_discovery_rounds(self):
        with helpers.temp_repo() as paths:
            cb, _ = self.builder(paths)
            (_, argv, _, _), = cb.run({"tests": ["t1"], "mode": "live", "discover": 3})
            self.assertEqual(argv[argv.index("--discover") + 1], "3")
            (_, argv, _, _), = cb.run({"tests": ["t1"], "mode": "live"})
            self.assertNotIn("--discover", argv, "off unless asked")
            for request in ({"mode": "dry", "discover": 2}, {"parallel": 4, "discover": 2}):
                with self.assertRaises(ValueError) as raised:
                    cb.run({"tests": ["t1"], **request})
                self.assertIn("discover", raised.exception.args[0])

    def test_crawl_commands(self):
        with helpers.temp_repo() as paths:
            cb, _ = self.builder(paths)
            (_, argv, _, params), = cb.crawl({"app": "demo", "mode": "site", "workers": "auto"})
            self.assertIn("--site", argv)
            self.assertEqual(argv[argv.index("--workers") + 1], "auto")
            self.assertTrue(params["out"].endswith("demo"))
            with self.assertRaises(ValueError):
                cb.crawl({"app": "demo", "mode": "page"})
            with self.assertRaises(ValueError):
                cb.crawl({"app": "demo", "workers": "lots"})
            # This run's page limits: passed to the crawler, the config file untouched; empty: the config's.
            cfg = paths.agent / "crawl_configs" / "demo.json"
            before = cfg.read_text(encoding="utf-8")
            (_, argv, _, params), = cb.crawl({"app": "demo", "mode": "site", "max_depth": 10, "max_minutes_per_page": 30,
                                              "max_states_per_page": 50})
            self.assertEqual((argv[argv.index("--max-depth") + 1], argv[argv.index("--max-minutes-per-page") + 1],
                              argv[argv.index("--max-states-per-page") + 1]), ("10", "30", "50"))
            self.assertEqual((params["options"]["max_depth"], params["options"]["max_minutes_per_page"]), (10, 30))
            self.assertEqual(cfg.read_text(encoding="utf-8"), before)
            (_, argv, _, _), = cb.crawl({"app": "demo", "mode": "site", "max_depth": ""})
            self.assertNotIn("--max-depth", argv)
            self.assertNotIn("--max-minutes-per-page", argv)
            # The crawl config's ranges (apps.CONFIG_FIELDS limits.*): depth 0 (scan the page only), half a minute.
            (_, argv, _, _), = cb.crawl({"app": "demo", "mode": "site", "max_depth": 0, "max_minutes_per_page": 0.5,
                                         "max_states_per_page": 1000})
            self.assertEqual((argv[argv.index("--max-depth") + 1], argv[argv.index("--max-minutes-per-page") + 1],
                              argv[argv.index("--max-states-per-page") + 1]), ("0", "0.5", "1000"))
            for bad in ({"max_depth": -1}, {"max_depth": 99}, {"max_minutes_per_page": 0},
                        {"max_minutes_per_page": 2000}, {"max_states_per_page": 1001}):
                with self.assertRaises(ValueError, msg=bad):
                    cb.crawl(dict({"app": "demo", "mode": "site"}, **bad))
            (_, argv, _, _), = cb.sign_in({"app": "demo", "identity": "manual"})
            self.assertIn("--headed", argv)
            with self.assertRaises(ValueError):
                cb.sign_in({"app": "demo", "identity": "ghost"})


REPORT = {
    "run": "live", "seconds": 42.0,
    "stages": {"plan": {"seconds": 10, "status": "OK", "note": "inputs unchanged, capability_plan.json reused"},
               "locate": {"seconds": 12, "status": "OK"}, "run": {"seconds": 20, "status": "OK"}},
    "steps": [{"step": 1, "label": "1", "status": "NOT_REQUIRED", "capability": "Open Application",
               "run": "PASS", "run_message": ""},
              {"step": 2, "label": "2", "status": "NO_MATCH", "capability": "Click Save",
               "run": "FAIL", "run_message": "TimeoutError: waiting for locator('#save')", "reason": "no element"}],
    "robot": {"result": "FAIL", "steps": [{"step": 1}], "step_counts": {"PASS": 1, "FAIL": 1}},
    "outputs": {"suite": "agent/generated/t1/generated_test.robot"},
}


class IngestTests(unittest.TestCase):
    def setUp(self):
        # the supervisor copy imports modules of agent/src; put it on the path as the other classes do
        import sys
        src = str(Path(__file__).resolve().parents[2] / "src")
        if src not in sys.path:
            sys.path.append(src)
            self.addCleanup(sys.path.remove, src)

    def test_build_and_run_ingestion(self):
        with helpers.temp_repo() as paths:
            folder = paths.generated / "t1"
            helpers.write(folder / "run_report.json", dict(REPORT, model_usage={"by_stage_backend": [
                {"stage": "locate", "backend": "local", "model": "qwen", "calls": 7, "failed_calls": 1, "seconds": 12}]}))
            helpers.write(folder / "generated_test.parts.json", {"steps": [{"step": "2", "keyword": "Click Save"}]})
            helpers.write(folder / "generated_test.robot", "*** Test Cases ***\n")
            old = paths.generated / "old"
            helpers.write(old / "run_report.json", REPORT)
            past = time.time() - 3600
            import os
            os.utime(old / "run_report.json", (past, past))
            store = Store(paths.db)
            try:
                job_id = store.create_job("build")
                store.update_job(job_id, started_at=time.time() - 60)
                summary = ingest_orchestrator_job(store, store.get_job(job_id), paths)
                self.assertEqual([t["test"] for t in summary["tests"]], ["t1"], "old reports are not this job's")
                self.assertEqual(summary["tests"][0]["status"], "FAIL")
                self.assertEqual(summary["tests"][0]["located"], 1)
                steps = store.rows("step_outcomes", {"job_id": job_id}, order="step_no")
                self.assertEqual([s["result"] for s in steps], ["PASS", "FAIL"])
                self.assertEqual(steps[1]["keyword"], "Click Save")
                self.assertEqual(steps[1]["locate"], "NO_MATCH")
                models = {m["agent"]: m for m in store.rows("model_calls", {"job_id": job_id})}
                self.assertEqual((models["locate"]["calls"], models["locate"]["failed_calls"]), (7, 1))
                self.assertEqual(list(models), ["locate"], "a stage that made no call has no row")
                self.assertEqual(len(store.rows("stage_outcomes", {"job_id": job_id})), 3)
                self.assertEqual(len(store.rows("artifacts", {"job_id": job_id})), 1)
                self.assertEqual(store.get_job(job_id)["summary"]["totals"], {"FAIL": 1})
            finally:
                store.close()

    def test_a_job_of_named_tests_reads_their_reports_only(self):
        # The build before it in the lane wrote its report within the clock slack of this job's start.
        with helpers.temp_repo() as paths:
            helpers.write(paths.generated / "t1" / "run_report.json", REPORT)
            helpers.write(paths.generated / "before" / "run_report.json", REPORT)
            store = Store(paths.db)
            try:
                job_id = store.create_job("build", params={"tests": ["t1"]})
                store.update_job(job_id, started_at=time.time() + 0.5)
                summary = ingest_orchestrator_job(store, store.get_job(job_id), paths)
                self.assertEqual([t["test"] for t in summary["tests"]], ["t1"])
                every = store.create_job("build", params={"tests": "all"})
                store.update_job(every, started_at=time.time() + 0.5)
                self.assertEqual(sorted(t["test"] for t in ingest_orchestrator_job(
                    store, store.get_job(every), paths)["tests"]), ["before", "t1"])
            finally:
                store.close()

    def test_a_builds_claude_stage_rows_carry_their_cache_tokens(self):
        # BUG-90: the usage view prices cache reads and writes apart from fresh input
        from qeip.ingest import model_rows
        import tempfile
        from pathlib import Path
        report = {"model_usage": {"by_stage_backend": [
            {"stage": "locate", "backend": "claude", "model": "claude", "calls": 1, "prompt_tokens": 1000,
             "output_tokens": 10, "cache_read_tokens": 700, "cache_write_tokens": 20}]}}
        with tempfile.TemporaryDirectory() as tmp:
            rows = model_rows(1, "t", Path(tmp), report)
        detail = [r for r in rows if r["model"] == "claude"][0]["detail"]
        self.assertEqual((detail["cache_read_tokens"], detail["cache_write_tokens"]), (700, 20))

    def test_the_supervisor_and_claude_usage_in_the_summary(self):
        from qeip.ingest import test_summary
        report = {"stages": {"generate": {"status": "OK"}}, "steps": [],
                  "supervisor": {"rounds": 1, "max_rounds": 2, "warnings": ["run: not supervised"], "checks": [
                      {"stage": "locate", "mode": "fix",
                       "findings": [{"step": "31", "kind": "field of another form", "problem": "gift card field",
                                     "fix": {"type": "choose", "key": "cardNumber"}},
                                    {"step": "12", "kind": "wrong element", "problem": "footer link",
                                     "fix": {"type": "no_match"}}],
                       "applied": [{"step": "31", "kind": "field of another form", "result": "chosen"}],
                       "rejected": [{"step": "12", "kind": "wrong element", "result": "undone by you"}]}]},
                  "claude_usage": {"calls": 4, "total_tokens": 21000, "prompt_tokens": 19000, "output_tokens": 2000,
                                   "by_stage": {"locate": {"calls": 1}}}}
        summary = test_summary("Logged_in", report)
        sup = summary["supervisor"]
        self.assertEqual((sup["checks"], sup["findings"], sup["fixed"], sup["rounds"]), (1, 2, 1, 1))
        self.assertEqual([f["outcome"] for f in sup["list"]], ["fixed", "not fixed: undone by you"])
        self.assertEqual(sup["list"][0]["fix"], "choose cardNumber")
        self.assertEqual(sup["list"][0]["id"], "31|choose|cardNumber||", "the id supervisor.undo writes")
        self.assertEqual(sup["warnings"], ["run: not supervised"])
        self.assertEqual((summary["claude"]["calls"], summary["claude"]["total_tokens"]), (4, 21000))
        self.assertIsNone(test_summary("t", {"stages": {}})["supervisor"], "not supervised: none")
        self.assertIsNone(test_summary("t", {"stages": {}})["claude"])

    def test_a_supervisor_fix_is_undone(self):
        import shutil
        from qeip import supervision
        real = Path(__file__).resolve().parents[2] / "src"
        with helpers.temp_repo() as paths:
            for name in ("supervisor.py", "model_backend.py", "model_usage.py", "qe_common.py"):
                shutil.copy(real / name, paths.src / name)
            folder = paths.generated / "Logged_in"
            fix = {"step": "31", "kind": "field of another form", "problem": "gift card field",
                   "fix": {"type": "choose", "key": "cardNumber"}, "result": "chosen"}
            helpers.write(folder / "supervisor" / "locate.json", {"stage": "locate", "applied": [fix]})
            helpers.write(folder / "step_plan.json", {"steps": [], "metadata": {"built_from": {"x": 1}}})

            undone = supervision.undo(paths, "Logged_in", "31", "locate")
            self.assertEqual([(u["step"], u["stage"], u["fix"]) for u in undone],
                             [("31", "locate", "31|choose|cardNumber||")])
            self.assertEqual(supervision.undone(paths, "Logged_in"), ["31|choose|cardNumber||"])
            self.assertNotIn("built_from", read_json(folder / "step_plan.json")["metadata"],
                             "the next build locates again")
            self.assertEqual(supervision.undo(paths, "Logged_in", "12"), [], "no applied fix of step 12")
            with self.assertRaises(KeyError):
                supervision.undo(paths, "NoSuchTest", "1")
            with self.assertRaises(ValueError):
                supervision.undo(paths, "../escape", "1")
            with self.assertRaises(ValueError):
                supervision.undo(paths, "Logged_in", "31", "nowhere")

    def test_failed_build_names_its_steps_and_partial_script(self):
        from qeip.insights import _job_detail
        failure = {"stage": "plan", "stage_number": 4, "stages": 9, "message": "plan failed", "first_step": 3,
                   "steps_not_crawled": [3], "log": "agent/generated/t1/failed/logs/plan.log", "log_tail": [],
                   "steps": [{"step": 3, "text": "Type 4111 in Card number field", "blocking": True,
                              "attempts": "3/3", "cause": "one keyword for two", "fix_in": "pipeline",
                              "suggestion": "rerun", "errors": ["e3"], "not_crawled": True}]}
        report = {"stages": {"plan": {"status": "FAILED"}}, "error": "plan failed", "failure": failure,
                  "partial": {"until_step": 2, "of": 4, "failed_step": 3, "suite": "agent/output/tests/t1.robot"},
                  "steps": [{"step": 1, "status": "MATCH"}, {"step": 2, "status": "MATCH"}]}
        with helpers.temp_repo() as paths:
            helpers.write(paths.generated / "t1" / "run_report.json", report)
            store = Store(paths.db)
            try:
                job_id = store.create_job("build")
                store.update_job(job_id, started_at=time.time() - 60, status="FAILED")
                test = ingest_orchestrator_job(store, store.get_job(job_id), paths)["tests"][0]
                self.assertEqual((test["status"], test["failure"]["first_step"], test["partial"]["until_step"]),
                                 ("ERROR", 3, 2))
                self.assertEqual(test["failure"]["steps"][0]["text"], "Type 4111 in Card number field")
                steps = store.rows("step_outcomes", {"job_id": job_id}, order="step_no")
                self.assertEqual([(s["step_no"], s["locate"]) for s in steps],
                                 [(1, "MATCH"), (2, "MATCH"), (3, "NOT_BUILT")])
                self.assertEqual(steps[2]["message"], "one keyword for two")
                self.assertEqual(_job_detail(store.get_job(job_id)), "t1: plan at step 3, steps 1-2 built")
            finally:
                store.close()

    def test_a_job_log_moved_with_the_data_folder_is_found(self):
        with helpers.temp_repo() as paths:
            store = Store(paths.db)
            try:
                job_id = store.create_job("build", log_path=r"C:\old place\data\logs\x.log")
                logs = Path(paths.db).parent / "logs"
                helpers.write(logs / "x.log", "line")
                self.assertEqual(Path(store.get_job(job_id)["log_path"]), logs / "x.log")
                self.assertEqual(Path(store.list_jobs()[0]["log_path"]), logs / "x.log")
            finally:
                store.close()

    def test_crawl_ingestion_ignores_stale_summary(self):
        with helpers.temp_repo() as paths:
            out = paths.crawl_out / "demo"
            helpers.write(out / "run_summary.json", {"pages": 3, "states": 9})
            store = Store(paths.db)
            try:
                job_id = store.create_job("crawl", params={"out": "agent/output/crawl/demo"})
                store.update_job(job_id, started_at=time.time() - 30)
                self.assertEqual(ingest_crawl_job(store, store.get_job(job_id), paths)["states"], 9)
                job2 = store.create_job("crawl", params={"out": "agent/output/crawl/demo"})
                store.update_job(job2, started_at=time.time() + 3600)
                self.assertIn("note", ingest_crawl_job(store, store.get_job(job2), paths))
            finally:
                store.close()


class TriageTests(unittest.TestCase):
    def test_default_rules(self):
        with helpers.temp_repo() as paths:
            t = Triage(paths)
            items = [
                {"result": "NOT_BUILT"}, {"result": "FAIL", "locate": "NO_MATCH", "message": "x"},
                {"result": "FAIL", "locate": "MATCH", "message": "net::ERR_CONNECTION_REFUSED at https://x"},
                {"result": "FAIL", "locate": "MATCH", "message": "TimeoutError: locator.click: Timeout 30000ms exceeded"},
                {"result": "FAIL", "locate": "MATCH", "message": "strict mode violation: resolved to 2 elements"},
                {"result": "FAIL", "locate": "MATCH", "message": "Text 'USD' (str) should be 'INR' (str)"},
                {"result": "FAIL", "locate": "MATCH", "message": "Did not find option 'XXL'"},
                {"result": "TIMEOUT"},
                {"result": "FAIL", "locate": "MATCH", "message": "something odd"}]
            cats = [c["category"] for c in t.classify(items)]
            self.assertEqual(cats, ["Not automated", "Not automated", "Environment", "Locator broken",
                                    "Locator broken", "Application changed / possible defect", "Test data",
                                    "Run timeout", "Unclassified"])

    def test_rule_validation_and_items(self):
        with helpers.temp_repo() as paths:
            t = Triage(paths)
            with self.assertRaises(ValueError):
                t.save_rules([{"category": "x", "when": {"message": "("}}])
            with self.assertRaises(ValueError):
                t.save_rules([{"category": "x", "when": {"color": "red"}}])
            items = Triage.items_from_steps([{"result": "PASS"}, {"result": "FAIL", "test": "t", "detail": {"label": "2"}}])
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["step"], "2")


class PipelineFilesTests(unittest.TestCase):
    def test_result_links_screenshots_and_files(self):
        with helpers.temp_repo() as paths:
            cb = CommandBuilder(paths, AgentConfig(paths), Apps(paths), Settings(paths))
            pf = PipelineFiles(paths, cb)
            results = paths.generated / "t1" / "robot_results"
            helpers.write(paths.generated / "t1" / "run_report.json", {
                "outputs": {"results": str(results)}, "robot": {"result": "FAIL"}, "steps": []})
            helpers.write(results / "log.html", "<html>log</html>")
            helpers.write(results / "output.xml", "<robot/>")
            (results / "browser" / "screenshot").mkdir(parents=True)
            (results / "browser" / "screenshot" / "fail-screenshot-1.png").write_bytes(b"\x89PNG")
            helpers.write(paths.generated / "t1" / "secret.txt", "outside")
            r = pf.result("t1")
            self.assertEqual(sorted(r["links"]), ["log.html", "output.xml"])
            self.assertEqual([(l["label"], l["file"], l["as"]) for l in r["report_links"]],
                             [("Detailed log (HTML)", "log.html", ""), ("output.xml", "output.xml", "file")],
                             "NEW-207: the screen's report links come from the family maps, in their order")
            helpers.write(results / "html" / "index.html", "<html>pw</html>")
            helpers.write(results / "report" / "index.html", "<html>exec</html>")
            self.assertEqual([l["file"] for l in pf.result("t1")["report_links"]],
                             ["report/index.html", "html/index.html", "log.html", "output.xml"])
            self.assertEqual(r["screenshots"][0]["path"], "browser/screenshot/fail-screenshot-1.png")
            self.assertEqual(r["files_url"], "/api/results/t1/files/")
            self.assertNotIn("failed_results", r, "the words come once, from /api/session (NEW-195)")
            data, ctype = pf.result_file("t1", "browser/screenshot/fail-screenshot-1.png")
            self.assertEqual(ctype, "image/png")
            self.assertTrue(pf.result_file("t1", "log.html")[1].startswith("text/html"))
            with self.assertRaises(PermissionError):
                pf.result_file("t1", "../secret.txt")
            with self.assertRaises(KeyError):
                pf.result_file("nope", "log.html")
            with self.assertRaises(FileNotFoundError):
                pf.result_file("t1", "report.html")

    def test_res_b_a_result_older_than_the_suite_build_says_so(self):
        import os
        from unittest import mock
        from qeip import pipeline_files
        with helpers.temp_repo() as paths:
            cb = CommandBuilder(paths, AgentConfig(paths), Apps(paths), Settings(paths))
            pf = PipelineFiles(paths, cb)
            helpers.write(paths.tests_dir / "t1" / "test_case.json", {"objective": "o", "steps": []})
            report = paths.generated / "t1" / "run_report.json"
            helpers.write(report, {"robot": {"result": "FAIL"}, "steps": []})
            at = report.stat().st_mtime
            for built, older in ((at + 100, True), (at - 100, False), (at + 1, False), (None, False)):
                with mock.patch.object(pipeline_files, "published_suites",
                                       return_value=lambda name, b=built: (None, b)):
                    self.assertEqual(pf.result("t1")["older_than_build"], older, built)
                    row = [r for r in pf.tests_overview() if r["name"] == "t1"][0]
                    self.assertEqual(row["last_report"]["older_than_build"], older, built)

    def run_result(self, paths, store, cb, label, started_back):
        """A run that wrote a results folder (a log and a picture) and its report; ingested as a run job."""
        import os
        results = paths.generated / "t1" / "robot_results"
        helpers.write(results / "log.html", f"<html>{label}</html>")
        shot = results / "browser" / f"{label}.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        shot.write_bytes(b"\x89PNG")
        helpers.write(paths.generated / "t1" / "run_report.json", {
            "outputs": {"results": str(results)}, "robot": {"result": "PASS"}, "steps": [], "seconds": 10})
        job = store.create_job("run", params={"tests": ["t1"]})
        store.update_job(job, started_at=time.time() - 5)
        ingest_orchestrator_job(store, store.get_job(job), paths)
        return job, shot

    def test_run_d_each_run_job_keeps_its_own_result_and_opens_it(self):
        with helpers.temp_repo() as paths:
            helpers.write(paths.tests_dir / "t1" / "test_case.json", {"objective": "o", "steps": []})
            cb = CommandBuilder(paths, AgentConfig(paths), Apps(paths), Settings(paths))
            store = Store(paths.db)
            try:
                pf = PipelineFiles(paths, cb, store)
                first, _ = self.run_result(paths, store, cb, "first", 0)
                second, _ = self.run_result(paths, store, cb, "second", 0)
                self.assertTrue(all(t.get("own_result") for t in store.get_job(first)["summary"]["tests"]))
                old = pf.result("t1", first)
                self.assertEqual(old["files_url"], f"/api/results/t1/jobs/{first}/files/")
                self.assertIn(b"first", pf.result_file("t1", "log.html", first)[0])
                self.assertIn(b"second", pf.result_file("t1", "log.html", second)[0])
                self.assertIn(b"second", pf.result_file("t1", "log.html")[0], "no job: the latest, as before")
                # a run job whose folder is gone (before this change, or cleaned up) has none to open
                import shutil
                shutil.rmtree(paths.data / "job_results" / first)
                with self.assertRaises(KeyError):
                    pf.result("t1", first)
                with self.assertRaises(KeyError):
                    pf.result_file("t1", "log.html", first)
                # a job id that is a way out of the folder, or one that never ran: refused, nothing outside is read
                for bad in ("../../generated", "..", "a/b", "nojob"):
                    with self.assertRaises(KeyError):
                        pf.result("t1", bad)
                    with self.assertRaises(KeyError):
                        pf.result_file("t1", "log.html", bad)
                # a build job keeps no result folder of its own
                build = store.create_job("build", params={"tests": ["t1"]})
                store.update_job(build, started_at=time.time() - 5)
                ingest_orchestrator_job(store, store.get_job(build), paths)
                self.assertFalse((paths.data / "job_results" / build).exists())
            finally:
                store.close()

    def test_res_c_screenshots_are_this_runs_newest_first(self):
        import os
        with helpers.temp_repo() as paths:
            cb = CommandBuilder(paths, AgentConfig(paths), Apps(paths), Settings(paths))
            pf = PipelineFiles(paths, cb)
            results = paths.generated / "t1" / "robot_results"
            helpers.write(paths.generated / "t1" / "run_report.json", {
                "outputs": {"results": str(results)}, "robot": {"result": "PASS"}, "steps": [], "seconds": 10})
            now = time.time()
            for name, age in (("older-run.png", 5000), ("this-a.png", 8), ("this-b.png", 2)):
                p = results / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"\x89PNG")
                os.utime(p, (now - age, now - age))
            self.assertEqual([s["name"] for s in pf.result("t1")["screenshots"]], ["this-b.png", "this-a.png"])
            # a report that does not say how long it took cannot say when the run began: nothing is cut
            helpers.write(paths.generated / "t1" / "run_report.json", {
                "outputs": {"results": str(results)}, "robot": {"result": "PASS"}, "steps": []})
            self.assertEqual(len(pf.result("t1")["screenshots"]), 3)

    def test_run_d_old_job_results_are_cleaned_up_with_the_run_results(self):
        from qeip.housekeeping import Housekeeping
        import inspect
        self.assertIn("job_results", inspect.getsource(Housekeeping._run_results))

    def test_run_d_the_copy_leaves_out_big_files_and_says_so(self):
        from qeip import ingest
        with helpers.temp_repo() as paths:
            helpers.write(paths.tests_dir / "t1" / "test_case.json", {"objective": "o", "steps": []})
            cb = CommandBuilder(paths, AgentConfig(paths), Apps(paths), Settings(paths))
            store = Store(paths.db)
            try:
                results = paths.generated / "t1" / "robot_results"
                helpers.write(results / "log.html", "<html>small</html>")
                (results / "video.webm").write_bytes(b"v" * 3000)
                (results / "b.png").write_bytes(b"p" * 600)
                (results / "c.png").write_bytes(b"p" * 600)
                helpers.write(paths.generated / "t1" / "run_report.json", {
                    "outputs": {"results": str(results)}, "robot": {"result": "PASS"}, "steps": []})
                orig = ingest._copy_capped
                ingest._copy_capped = lambda s, t, f, tot: orig(s, t, 2000, 1000)     # bytes, for a small fixture
                try:
                    job = store.create_job("run", params={"tests": ["t1"]})
                    store.update_job(job, started_at=time.time() - 5)
                    ingest_orchestrator_job(store, store.get_job(job), paths)
                finally:
                    ingest._copy_capped = orig
                kept = paths.data / "job_results" / job / "t1" / "results"
                self.assertTrue((kept / "log.html").exists() and (kept / "b.png").exists())
                self.assertFalse((kept / "video.webm").exists())
                self.assertFalse((kept / "c.png").exists(), "beyond the total")
                said = PipelineFiles(paths, cb, store).result("t1", job)["left_out"]
                self.assertEqual({x["path"] for x in said}, {"video.webm", "c.png"})
                # a limit set to 0 means no limit (not the default)
                seen = []
                ingest._copy_capped = lambda s, t, f, tot: seen.append((f, tot)) or orig(s, t, f, tot)
                try:
                    again = store.create_job("run", params={"tests": ["t1"]})
                    store.update_job(again, started_at=time.time() - 5)
                    ingest_orchestrator_job(store, store.get_job(again), paths, SimpleNamespace(get=lambda key: 0))
                finally:
                    ingest._copy_capped = orig
                self.assertEqual(seen, [(0, 0)])
                self.assertTrue((paths.data / "job_results" / again / "t1" / "results" / "video.webm").exists())
            finally:
                store.close()

    def test_run_d_the_copy_limits_are_settings_with_defaults(self):
        from qeip import ingest
        from qeip.config import SETTINGS_FIELDS
        keys = {s["key"]: s["default"] for s in SETTINGS_FIELDS if s["key"].startswith("retention.job_result")}
        self.assertEqual(keys, {"retention.job_result_file_mb": ingest.FILE_MB,
                                "retention.job_result_total_mb": ingest.TOTAL_MB})
        with tempfile.TemporaryDirectory() as tmp:
            source, target, outside = Path(tmp) / "results", Path(tmp) / "kept", Path(tmp) / "outside.txt"
            helpers.write(source / "big.bin", "x" * 5000)
            outside.write_text("not this run's", encoding="utf-8")
            try:
                (source / "link.txt").symlink_to(outside)
            except OSError:                 # no right to make links here: the size part is still checked
                pass
            target.mkdir()
            left = ingest._copy_capped(source, target, 0, 0)      # 0: no limit
            self.assertTrue((target / "big.bin").exists(), "0 means no limit")
            self.assertFalse((target / "link.txt").exists(), "a link to another place is never copied")
            if (source / "link.txt").is_symlink():
                self.assertEqual([x["path"] for x in left], ["link.txt"])

    def make_kept(self, paths, job, test, age_days):
        folder = paths.data / "job_results" / job / test
        helpers.write(folder / "run_report.json", {})
        helpers.write(folder / "results" / "log.html", "x")
        old = time.time() - age_days * 86400
        for p in [folder, *folder.rglob("*")]:
            os.utime(p, (old, old))
        return folder

    def test_run_d_clean_up_keeps_each_tests_newest_and_a_quarantined_test(self):
        from qeip.housekeeping import Housekeeping
        with helpers.temp_repo() as paths:
            store = Store(paths.db)
            try:
                hk = Housekeeping(paths, Settings(paths), store)
                for n in range(25):                        # a busy test: 25 old runs
                    self.make_kept(paths, f"busy{n:02d}", "busy", 200 + n)
                quiet = self.make_kept(paths, "quiet1", "quiet", 300)         # another test, one old run
                held = self.make_kept(paths, "held1", "frail", 400)
                helpers.write(paths.data / "baselines.json",       # an old file stays unused: it keeps nothing
                              {"default": [{"id": "b", "apps": {"a": {"build": {"id": "busy24"}}}}]})
                helpers.write(paths.project_data / "quarantine.json", {"frail": {"reason": "x"}})
                report = {"removed": {}, "errors": [], "freed": 0}
                hk._job_results(time.time(), report)
                left = {f.parent.name for f in (paths.data / "job_results").glob("*/busy")}
                self.assertEqual(len(left), 20, "the newest 20 of that test")
                self.assertTrue(quiet.exists(), "another test's result is not pushed out by the busy one")
                self.assertFalse((paths.data / "job_results" / "busy24" / "busy").exists(),
                                 "a job an old baselines.json names is no longer kept for that")
                self.assertTrue(held.exists(), "a quarantined test")
                self.assertEqual(report["removed"].get("run_results"), 5)
            finally:
                store.close()

    def test_res_c_a_failed_run_with_no_picture_inside_the_time_cut_shows_the_folders_pictures(self):
        with helpers.temp_repo() as paths:
            cb = CommandBuilder(paths, AgentConfig(paths), Apps(paths), Settings(paths))
            pf = PipelineFiles(paths, cb)
            results = paths.generated / "t1" / "robot_results"
            now = time.time()
            for name, age in (("a.png", 9000), ("b.png", 8000)):
                p = results / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"png")
                os.utime(p, (now - age, now - age))
            for result, expect in (("FAIL", ["b.png", "a.png"]), ("PASS", [])):
                helpers.write(paths.generated / "t1" / "run_report.json", {
                    "outputs": {"results": str(results)}, "robot": {"result": result}, "steps": [], "seconds": 10})
                self.assertEqual([s["name"] for s in pf.result("t1")["screenshots"]], expect, result)

    def test_run_c_a_not_built_step_makes_a_pass_partial_through_ingest(self):
        with helpers.temp_repo() as paths:
            helpers.write(paths.generated / "t1" / "run_report.json", dict(
                REPORT, robot={"result": "PASS", "step_counts": {"PASS": 3, "NOT_BUILT": 2}}))
            store = Store(paths.db)
            try:
                job = store.create_job("run", params={"tests": ["t1"]})
                store.update_job(job, started_at=time.time() - 5)
                row = ingest_orchestrator_job(store, store.get_job(job), paths)["tests"][0]
                self.assertEqual(row["ran_of"], {"ran": 3, "total": 5})
            finally:
                store.close()

    def test_result_evidence_documents(self):
        with helpers.temp_repo() as paths:
            cb = CommandBuilder(paths, AgentConfig(paths), Apps(paths), Settings(paths))
            pf = PipelineFiles(paths, cb)
            results = paths.generated / "t1" / "robot_results"
            helpers.write(paths.generated / "t1" / "run_report.json", {
                "outputs": {"results": str(results)}, "robot": {"result": "PASS"}, "steps": []})
            helpers.write(results / "log.html", "<html>log</html>")
            (results / "word").mkdir(parents=True)
            (results / "word" / "evidence.docx").write_bytes(b"PK")
            (results / "word" / "evidence.pdf").write_bytes(b"%PDF")
            helpers.write(results / "notes.txt", "not a document")
            docs = {d["path"]: d["kind"] for d in pf.result("t1")["documents"]}
            self.assertEqual(docs, {"log.html": "HTML", "word/evidence.docx": "Word", "word/evidence.pdf": "PDF"})
            self.assertEqual(pf.result_file("t1", "word/evidence.docx")[1],
                             "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
            self.assertEqual(pf.result_file("t1", "word/evidence.pdf")[1], "application/pdf")
            with self.assertRaises(PermissionError):
                pf.result_file("t1", "../evidence.pdf")

    def test_test_data_and_file_allow_list(self):
        with helpers.temp_repo() as paths:
            cb = CommandBuilder(paths, AgentConfig(paths), Apps(paths), Settings(paths))
            pf = PipelineFiles(paths, cb)
            helpers.write(paths.output / "pages" / "Shop.resource",
                          "*** Keywords ***\nClick Save\n    Click  id=save\nUnused One\n    No Operation\n")
            helpers.write(paths.output / "tests" / "t1.robot", "*** Test Cases ***\nT\n    Click save\n")
            helpers.write(paths.output / "data" / "t1.json", {"PASSWORD": "pw123", "SIZE": "9"})
            data = pf.test_data("t1")
            self.assertEqual(data["values"], {"PASSWORD": schema.MASK, "SIZE": "9"})
            self.assertNotIn("pw123", pf.read_file("agent/output/data/t1.json")["text"])
            with self.assertRaises(PermissionError):
                pf.read_file("agent/src/local_Agent.py")
            with self.assertRaises(PermissionError):
                pf.read_file("agent/output/../src/local_Agent.py")
            with self.assertRaises(PermissionError):
                pf.read_file("agent/crawl_configs/../../../etc")
            with self.assertRaises(FileNotFoundError):
                pf.read_file("agent/output/none.json")

    def test_published_into_a_framework(self):
        """A pipeline that publishes into a framework (agent/framework.json): test data and
        locator fixes use the framework's folders, not the files left in agent/output."""
        with helpers.temp_repo() as paths:
            # publish_paths.py's contract: default_output(config) and layout_for(output, config)
            helpers.write(paths.src / "publish_paths.py", (
                "import json\nfrom pathlib import Path\n"
                "def default_output(config):\n"
                "    return (Path(config).parent / json.loads(Path(config).read_text())['framework_dir']).resolve()\n"
                "def layout_for(output, config):\n"
                "    return json.loads(Path(config).read_text())['publish']\n"
                "def framework_dir(config):\n"
                "    return default_output(config)\n"
                "def test_template(output, target, config):\n"
                "    return Path(output) / layout_for(output, config)['tests'], '{test}.robot'\n"
                "def test_file_name(template, test):\n"
                "    return template.replace('{test}', test)\n"))
            helpers.write(paths.agent / "framework.json", {"framework_dir": "../Framework", "publish": {
                "tests": "Tests/Shop", "pages": "Resources/pages", "data": "Test Data", "common": "Resources/Common.resource",
                "state": ".agent"}})
            fw = (paths.agent / ".." / "Framework").resolve()
            helpers.write(fw / "Tests" / "Shop" / "t1.robot", "*** Test Cases ***\nT\n    Click save\n")
            helpers.write(fw / "Tests" / "Shop" / "single.robot", "*** Test Cases ***\nT\n    No Operation\n")
            helpers.write(fw / "Resources" / "pages" / "Shop.resource",
                          "*** Variables ***\n${SAVE}    id=save\n\n*** Keywords ***\nClick Save\n    Click  ${SAVE}\n"
                          "Verify Total\n    No Operation\n")
            helpers.write(fw / "Resources" / "pages" / "My Cart.resource", "*** Keywords ***\nVerify Total\n    No Operation\n")
            helpers.write(fw / "Tests" / "Shop" / "cart.robot",
                          "*** Settings ***\nResource    ../../Resources/Common.resource\nResource    ../../Resources/pages/My Cart.resource\n"
                          "Resource    ../../Resources/pages/Shop.resource\n\n"
                          "*** Test Cases ***\nT\n    Shop.Click Save\n    ${t}=    My Cart.Verify Total\n")
            helpers.write(fw / "Resources" / "Common.resource", "*** Keywords ***\nWeb Suite Setup\n    No Operation\n")
            helpers.write(fw / "Test Data" / "t1.json", {"SIZE": "9"})
            helpers.write(paths.output / "tests" / "old.robot", "*** Test Cases ***\nT\n    No Operation\n")   # left from before
            self.assertEqual(published_dirs(paths)["tests"], fw / "Tests" / "Shop")

            cb = CommandBuilder(paths, AgentConfig(paths), Apps(paths), Settings(paths))
            self.assertEqual(PipelineFiles(paths, cb).test_data("t1")["values"], {"SIZE": "9"})

            self.assertEqual(TestData(paths, cb).data_file("t1"), fw / "Test Data" / "t1.json")
            self.assertEqual(Elements(paths, cb).resource_file("Shop"), fw / "Resources" / "pages" / "Shop.resource")


if __name__ == "__main__":
    unittest.main()
