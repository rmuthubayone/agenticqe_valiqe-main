"""GAP-94 / ARC-75: the portal's folders follow QEIP_HOME when it is set, and are unchanged when it is not."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (puts qeip on the path)
from qeip.config import Paths


class StateHome(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo = self.tmp / "repo"
        (self.repo / "agent" / "intelligence" / "config").mkdir(parents=True)
        (self.repo / "agent" / "crawl_configs").mkdir(parents=True)
        (self.repo / "agent" / "intelligence" / "config" / "settings.json").write_text('{"port": 9}', encoding="utf-8")
        (self.repo / "agent" / "crawl_configs" / "app.json").write_text('{"app": "x"}', encoding="utf-8")
        (self.repo / "agent" / "framework.json").write_text('{}', encoding="utf-8")
        self.home = self.tmp / "home"

    def paths(self, **env):
        clean = {k: v for k, v in os.environ.items() if k != "QEIP_HOME"}
        # a new installation's database is PostgreSQL unless SQLite is chosen on purpose (these tests are about folders)
        with mock.patch.dict(os.environ, {"QE_DATABASE": "sqlite", **clean, **env}, clear=True):
            return Paths(self.repo, platform_root=self.repo / "agent" / "intelligence")

    def test_unset_nothing_moves(self):
        p = self.paths()
        self.assertEqual(p.config, (self.repo / "agent" / "intelligence" / "config").resolve())
        self.assertEqual(p.data, (self.repo / "agent" / "intelligence" / "data").resolve())
        self.assertEqual(p.crawl_configs, self.repo.resolve() / "agent" / "crawl_configs")
        self.assertFalse(self.home.exists())

    def test_set_config_data_and_crawl_configs_live_in_the_home_and_existing_files_are_copied(self):
        p = self.paths(QEIP_HOME=str(self.home))
        home = self.home.resolve()
        self.assertEqual((p.config, p.data, p.crawl_configs), (home / "config", home / "data", home / "crawl_configs"))
        self.assertEqual(json.loads((p.config / "settings.json").read_text(encoding="utf-8")), {"port": 9})
        self.assertTrue((p.crawl_configs / "app.json").exists())
        self.assertTrue((self.repo / "agent" / "intelligence" / "config" / "settings.json").exists(), "old stays")
        self.assertTrue((home / "config" / "framework.json").exists(), "framework.json is read from the home")

    def test_the_workspace_folders_follow_the_home_and_a_setting_at_its_shipped_value_follows_them(self):
        """DEC-41: input/, output/, generated/ move to <home>/workspace (copied once); the test cases folder setting,
        still at its shipped value, means that folder, not the code tree's."""
        import functools
        from types import SimpleNamespace
        from qeip.commands import CommandBuilder as Commands
        (self.repo / "agent" / "input" / "test_cases").mkdir(parents=True)
        (self.repo / "agent" / "input" / "test_cases" / "t.json").write_text("{}", encoding="utf-8")
        p = self.paths(QEIP_HOME=str(self.home))
        ws = self.home.resolve() / "workspace"
        self.assertEqual((p.tests_dir, p.output, p.generated), (ws / "input" / "test_cases", ws / "output", ws / "generated"))
        self.assertTrue((p.tests_dir / "t.json").exists(), "copied from the code tree")
        self.assertTrue((self.repo / "agent" / "input" / "test_cases" / "t.json").exists(), "the original stays")
        stub = SimpleNamespace(paths=p, settings=SimpleNamespace(get=lambda key: {"paths.tests_dir": "agent/input/test_cases",
                                                                                  "paths.scans_dir": "elsewhere/pages"}[key]))
        stub._folder_setting = functools.partial(Commands._folder_setting, stub)
        self.assertEqual(Commands.tests_dir(stub), p.tests_dir)
        self.assertEqual(Commands.scans_dir(stub), p.resolve("elsewhere/pages"), "a setting the admin changed wins")

    def test_the_rule_files_the_agent_configuration_screens_edit_follow_the_home(self):
        from types import SimpleNamespace
        from qeip.agent_config import AgentConfig
        (self.repo / "agent" / "src").mkdir(parents=True)
        (self.repo / "agent" / "src" / "test_data.json").write_text('{"x": 1}', encoding="utf-8")
        (self.repo / "agent" / "src" / "agent_x.py").write_text("", encoding="utf-8")
        p = self.paths()
        before = AgentConfig._file_path(SimpleNamespace(paths=p), "test_data.json")
        self.assertEqual(before, p.src / "test_data.json", "unset: where it always was")
        with mock.patch.dict(os.environ, {"QEIP_HOME": str(self.home), "QE_DATABASE": "sqlite"}):
            p = Paths(self.repo, platform_root=self.repo / "agent" / "intelligence")
            after = AgentConfig._file_path(SimpleNamespace(paths=p), "test_data.json")
            other = AgentConfig._file_path(SimpleNamespace(paths=p), "agent_x.py")
        self.assertEqual(after, self.home.resolve() / "config" / "test_data.json")
        self.assertEqual(json.loads(after.read_text(encoding="utf-8")), {"x": 1})
        self.assertEqual(other, p.src / "agent_x.py", "only the rule files move")

    def test_the_data_flag_still_wins_and_a_second_start_changes_nothing(self):
        other = self.tmp / "elsewhere"
        p = Paths(self.repo, platform_root=self.repo / "agent" / "intelligence", data_dir=other)
        self.assertEqual(p.data, other.resolve())
        with mock.patch.dict(os.environ, {"QEIP_HOME": str(self.home), "QE_DATABASE": "sqlite"}):
            first = Paths(self.repo, platform_root=self.repo / "agent" / "intelligence", data_dir=other)
            (first.config / "settings.json").write_text('{"port": 10}', encoding="utf-8")
            again = Paths(self.repo, platform_root=self.repo / "agent" / "intelligence", data_dir=other)
        self.assertEqual(first.data, other.resolve())
        self.assertEqual(json.loads((again.config / "settings.json").read_text(encoding="utf-8")), {"port": 10})


if __name__ == "__main__":
    unittest.main()
