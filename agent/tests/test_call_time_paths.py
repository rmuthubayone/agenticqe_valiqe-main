"""
NEW-286: the installation's files are found when a reader is called, not when its module was imported. Every module
below is imported first; the temporary home is set after (as a test's temporary_home.use or an exported QEIP_HOME
is), and each reader must use that home's file.

Run from the repository root:
    .venv/Scripts/python.exe -m unittest agent.tests.test_call_time_paths -v
"""

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import concrete_steps  # noqa: E402
import crawl_pages  # noqa: E402
import crawl_secrets  # noqa: E402
import dom_pruner  # noqa: E402
import framework_publisher  # noqa: E402
import local_Agent  # noqa: E402
import locator_states  # noqa: E402
import locator_steps  # noqa: E402
import locator_timeline  # noqa: E402
import locator_settings  # noqa: E402
import model_builder  # noqa: E402
import model_usage  # noqa: E402
import publish_paths  # noqa: E402
import recording_reader  # noqa: E402
import scan_merger  # noqa: E402
import step_reading  # noqa: E402
import supervisor  # noqa: E402
import test_case_writer  # noqa: E402
import locator_actions  # noqa: E402
import model_backend  # noqa: E402
import qe_common  # noqa: E402
import state_home  # noqa: E402
import test_case_format  # noqa: E402
import test_data  # noqa: E402
import verify_checks  # noqa: E402
import workspace  # noqa: E402
import framework_index  # noqa: E402
from agent.tests import temporary_home  # noqa: E402

FROZEN = ("model_backend.CONFIG_FILE", "qe_common.ENV_FILE", "qe_common.FRAMEWORK_FILE", "framework_index.FRAMEWORK_FILE",
          "locator_actions.ACTION_CATALOG_FILE", "test_case_format.CATALOG_FILE", "test_case_format.TEST_DATA_CONFIG",
          "test_data.CONFIG_FILE", "test_data.CRAWL_CONFIGS_DIR", "verify_checks.CATALOG_FILE",
          "workspace.SHARED_CONFIGS_DIR", "crawl_pages.DEFAULTS_FILE",
          "concrete_steps.SCANS_DIR", "concrete_steps.GENERATED_DIR", "crawl_secrets.SESSIONS_DIR",
          "dom_pruner.INPUT_FILE", "dom_pruner.OUTPUT_FILE", "local_Agent.DEFAULT_TEST_CASE_FILE",
          "local_Agent.OUTPUT_FILE", "locator_settings.TEST_CASE_FILE", "locator_settings.CAPABILITY_FILE",
          "locator_settings.OUTPUT_FILE", "model_builder.TEST_CASE_FILE", "model_builder.OUTPUT_FILE",
          "model_usage.DEFAULT_LOG", "publish_paths.GENERATED_DIR", "publish_paths.OUTPUT_DIR",
          "recording_reader.RECORDINGS_DIR", "scan_merger.OUTPUT_FILE", "step_reading.CATALOG",
          "test_case_writer.TEST_CASES_DIR")


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")


class ReadersFollowTheHomeSetAfterImport(unittest.TestCase):
    def setUp(self):
        self.home = temporary_home.use(self)
        clean = {k: v for k, v in os.environ.items() if k not in ("QE_FRAMEWORK_DIR", "QE_MODEL_CONFIG", "QE_WORKSPACE")}
        patch = mock.patch.dict(os.environ, clean, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def test_no_path_is_frozen_at_import(self):
        for dotted in FROZEN:
            module, name = dotted.split(".")
            self.assertFalse(hasattr(sys.modules[module], name), f"{dotted} is computed when the module is imported")

    def test_model_config(self):
        write(self.home / "config" / "model_config.json", {"claude": {"use_api_key": True}})
        self.assertIs(model_backend.load_config()["claude"]["use_api_key"], True)

    def test_framework_file_and_env_file(self):
        write(self.home / "config" / "framework.json", {"framework_dir": "Elsewhere", "publish": {"tests": "Suites"}})
        self.assertEqual(qe_common.framework_dir().name, "Elsewhere")
        self.assertEqual(qe_common.publish_layout()["tests"], "Suites")
        self.assertEqual(Path(framework_index.pages_folder() or self.home).name, self.home.name, "no folder: None")
        write(self.home / "config" / ".env", "NEW_286_PROBE=from-the-home\n")
        environ = {}
        self.assertEqual(qe_common.load_env_file(environ=environ), ["NEW_286_PROBE"])
        self.assertEqual(environ["NEW_286_PROBE"], "from-the-home")

    def test_action_catalog_readers(self):
        catalog = json.loads(state_home.action_catalog_file().read_text(encoding="utf-8"))   # the home's first copy
        catalog["actions"]["OPEN"]["words"] = [*catalog["actions"]["OPEN"]["words"], "zzprobe"]
        write(self.home / "config" / "action_catalog.json", catalog)
        self.assertIn(("zzprobe", "OPEN"), test_case_format.load_catalog()["words"])
        self.assertEqual(locator_actions.load_action_catalog()["synonyms"].get("zzprobe"), "OPEN")
        catalog["verify_checks"] = {"comparisons": {"probe": ["zzprobe"]}}
        write(self.home / "config" / "action_catalog.json", catalog)
        self.assertIn("zzprobe", verify_checks.load()["comparison_of"])

    def test_abstract_words_follow_the_home_and_the_file(self):
        # NEW-297: abstract_words() takes its words from the one cached reader (locator_actions.action_catalog).
        catalog = json.loads(state_home.action_catalog_file().read_text(encoding="utf-8"))
        catalog["abstract_steps"] = {"flow_verbs": ["ZZ Probe"], "vague_words": ["ZZVague"]}
        write(self.home / "config" / "action_catalog.json", catalog)
        self.assertEqual(concrete_steps.abstract_words(), (["zz probe"], {"zzvague"}))
        catalog["abstract_steps"] = {"flow_verbs": ["zzother"], "vague_words": []}
        write(self.home / "config" / "action_catalog.json", catalog)
        os.utime(self.home / "config" / "action_catalog.json", ns=(1, 2_000_000_000_100_000_000))
        self.assertEqual(concrete_steps.abstract_words(), (["zzother"], set()))
        real = Path.read_text

        def guarded(path, *args, **kwargs):
            self.assertNotEqual(path.name, "action_catalog.json", "a second read of the file")
            return real(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", guarded):
            self.assertEqual(concrete_steps.abstract_words()[0], ["zzother"])

    def test_only_locator_actions_opens_the_catalog_file(self):
        # NEW-297: nothing implemented twice. Every other reader goes through locator_actions.catalog_file_data
        # (or action_catalog); a module asks state_home for the file's place only to name it.
        roots = [Path(locator_actions.__file__).parent, Path(locator_actions.__file__).parents[1] / "intelligence"]
        found = []
        for root in roots:
            for path in root.rglob("*.py"):
                if "tests" in path.parts or path.name in ("locator_actions.py", "state_home.py"):
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                for line in text.splitlines():
                    code = line.split("#")[0]
                    if "action_catalog_file" in code and any(w in code for w in ("read_text", "open(", "json.load")):
                        found.append((path.name, line.strip()))
                if "action_catalog.json" in text and any(
                        f'"action_catalog.json"{x}' in text for x in (").read_text", ", encoding"))                         and path.name not in ("agent_config.py",):
                    found.append((path.name, "opens action_catalog.json"))
        self.assertEqual(found, [])

    def test_action_vocabulary_names_follow_the_home(self):
        # NEW-293: the names the locator modules import by name (sets, mappings, patterns) are views of the
        # catalog in use, not copies taken when they were imported.
        catalog = json.loads(state_home.action_catalog_file().read_text(encoding="utf-8"))
        self.assertNotIn("zzprobe", locator_steps.ACTION_SYNONYMS)
        self.assertIsNone(locator_states.VISIBILITY_PATTERN.search("the zzshown banner"))
        self.assertIsNone(locator_timeline.GO_BACK_PATTERN.search("zzback now"))
        self.assertNotIn("zzprobe", test_data.NO_DATA_ACTIONS)
        catalog["actions"]["OPEN"]["words"] = [*catalog["actions"]["OPEN"]["words"], "zzprobe"]
        catalog["step_words"]["shown_words"] = [*catalog["step_words"]["shown_words"], "zzshown"]
        catalog["step_words"]["go_back_phrases"] = [*catalog["step_words"]["go_back_phrases"], "zzback"]
        write(self.home / "config" / "action_catalog.json", catalog)
        self.assertEqual(locator_steps.ACTION_SYNONYMS["zzprobe"], "OPEN")
        self.assertEqual(locator_steps.classify_action("zzprobe", "zzprobe the page"), "OPEN")
        self.assertIn("zzprobe", local_Agent.ACTION_VERBS)
        self.assertIn("zzshown", locator_states.STEP_WORDS["shown_words"])
        self.assertTrue(locator_states.VISIBILITY_PATTERN.search("is zzshown"))
        self.assertTrue(locator_timeline.GO_BACK_PATTERN.search("zzback now"))
        self.assertIn("zzback", locator_timeline.GO_BACK_WORDS)
        # a file changed in the same home is read again
        catalog["actions"]["OPEN"]["words"] = [w for w in catalog["actions"]["OPEN"]["words"] if w != "zzprobe"]
        write(self.home / "config" / "action_catalog.json", catalog)
        os.utime(self.home / "config" / "action_catalog.json", ns=(1, 2_000_000_000_000_000_000))
        self.assertNotIn("zzprobe", locator_steps.ACTION_SYNONYMS)

    def test_step_reading_shares_the_locators_action_sets(self):
        # NEW-293: step_reading.vocabulary() no longer works the sets out itself; its answer equals the former
        # computation from the catalog file.
        catalog = json.loads(state_home.action_catalog_file().read_text(encoding="utf-8"))
        actions = catalog["actions"]
        element = ({a for a, spec in actions.items() if spec.get("element") == "required"}
                   - {"VERIFY", "WAIT"} - locator_actions.READ_ACTIONS)
        no_element = {a for a, spec in actions.items() if spec.get("element") == "none"}
        reading_element, reading_none, _ = step_reading.vocabulary()
        self.assertEqual(reading_element, element)
        self.assertEqual(reading_none, no_element)
        self.assertEqual(locator_actions.NO_ELEMENT_ACTIONS, no_element)
        self.assertTrue(element and no_element)
        self.assertIs(step_reading.vocabulary()[1], locator_actions.action_catalog()["no_element"])

    def test_test_data_readers(self):
        shipped = json.loads(state_home.test_data_file().read_text(encoding="utf-8"))
        write(self.home / "config" / "test_data.json", {**shipped, "marker": "@@"})
        self.assertEqual(test_case_format.data_markers(), ("@@", "@@"))
        self.assertEqual(test_data.load_config()["open"], "@@")

    def test_shared_crawl_configs_and_defaults(self):
        write(self.home / "crawl_configs" / "defaults.json", {"probe_setting": 7})
        write(self.home / "crawl_configs" / "app.json", {"app": "probe"})
        self.assertEqual(crawl_pages.installed_defaults_file(), (self.home / "crawl_configs" / "defaults.json").resolve())
        self.assertEqual(crawl_pages.with_defaults({"app": "x"})["probe_setting"], 7)
        self.assertEqual(workspace.crawl_configs_dir(Path(_SRC) / "x.py"), (self.home / "crawl_configs").resolve())

    def inside_workspace(self, path):
        self.assertIn((self.home / "workspace").resolve(), Path(path).resolve().parents, str(path))

    def test_workspace_folders(self):
        for path in (workspace.input_dir("pages"), workspace.generated_dir(), workspace.output_dir(),
                     workspace.interim_file("step_plan"), concrete_steps.default_out("t/case.json"),
                     crawl_secrets.sessions_dir(), *dom_pruner.default_files(), model_usage.log_file(),
                     supervisor.findings_log(), recording_reader.recordings_folder({}),
                     model_builder.read_arguments(model_builder.arguments("probe"), []).output,
                     model_builder.read_arguments(model_builder.arguments("probe"), []).test_case):
            self.inside_workspace(path)
        self.assertEqual(workspace.interim_file("step_plan").name, "step_plan.json")
        self.assertIsNone(supervisor.FINDINGS_LOG, "a patched log file only; none: the workspace's")

    def test_a_workspace_set_by_the_run_wins(self):
        with mock.patch.dict(os.environ, {"QE_WORKSPACE": str(self.home / "mine")}):
            self.assertEqual(crawl_secrets.sessions_dir(), (self.home / "mine" / "output" / "sessions").resolve())

    def test_the_publishers_folders(self):
        write(self.home / "config" / "framework.json", {"framework_dir": "Elsewhere"})
        self.assertEqual(framework_publisher.APPS_DIR, framework_publisher.apps_folder())
        self.assertEqual(framework_publisher.APPS_DIR.parent.name, "Elsewhere")
        self.assertEqual(framework_publisher.GENERATED_DIR, workspace.generated_dir())
        self.inside_workspace(framework_publisher.GENERATED_DIR)
        self.assertEqual(publish_paths.default_output(), framework_publisher.apps_folder().parent
                         if publish_paths.publish_config() else workspace.output_dir())
        with self.assertRaises(AttributeError):
            framework_publisher.NO_SUCH_NAME

    def test_step_reading_catalog(self):
        shipped = json.loads(state_home.action_catalog_file().read_text(encoding="utf-8"))
        self.assertEqual(step_reading.outside_browser("zzprobe phrase here"), "")
        write(self.home / "config" / "action_catalog.json",
              {**shipped, "not_automatable": {"phrases": [{"words": "zzprobe phrase", "why": "home says so"}]}})
        self.assertEqual(step_reading.outside_browser("do the zzprobe phrase here"), "home says so")


if __name__ == "__main__":
    unittest.main()
