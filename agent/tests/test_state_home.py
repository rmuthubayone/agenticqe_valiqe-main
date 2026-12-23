"""GAP-94 / ARC-75: QEIP_HOME keeps an installation's own state outside the code tree (opt-in; migration copies)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
import state_home  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "intelligence"))
from qeip import private_files  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.code = self.tmp / "code" / "agent"
        self.code.mkdir(parents=True)
        self.home = self.tmp / "home"
        # a new installation's database is PostgreSQL unless SQLite is chosen on purpose (NEW-81): these tests are about
        # where the files go, so they choose it; DatabaseChoice below tests the choice itself
        self.env = {state_home.HOME_ENV: str(self.home), "QE_DATABASE": "sqlite"}


class Helper(Base):
    def test_without_the_variable_every_file_stays_where_the_code_puts_it(self):
        legacy = {state_home.LAYOUT_ENV: "in-tree"}
        for env in (legacy, {**legacy, state_home.HOME_ENV: ""}, {**legacy, state_home.HOME_ENV: "  "}):
            self.assertIsNone(state_home.home(env))
            self.assertEqual(state_home.config_file("model_config.json", self.code / "model_config.json", env),
                             self.code / "model_config.json")
            self.assertEqual(state_home.config_folder(self.code / "cfg", env), self.code / "cfg")
            self.assertEqual(state_home.crawl_configs(self.code / "cc", env), self.code / "cc")
            self.assertEqual(state_home.data_folder(self.code / "data", env), self.code / "data")
        self.assertFalse(self.home.exists())

    def test_a_config_file_is_copied_once_and_the_old_one_stays(self):
        old = self.code / "model_config.json"
        old.write_text('{"a": 1}', encoding="utf-8")
        new = state_home.config_file("model_config.json", old, self.env)
        self.assertEqual(new, self.home.resolve() / "config" / "model_config.json")
        self.assertEqual(json.loads(new.read_text(encoding="utf-8")), {"a": 1})
        self.assertTrue(old.exists(), "the old file is left readable")
        new.write_text('{"a": 2}', encoding="utf-8")
        old.write_text('{"a": 3}', encoding="utf-8")
        state_home.config_file("model_config.json", old, self.env)
        self.assertEqual(json.loads(new.read_text(encoding="utf-8")), {"a": 2}, "the installation's own copy wins")
        new.unlink()
        state_home.config_file("model_config.json", old, self.env)
        self.assertFalse(new.exists(), "a file deleted on purpose is not copied back")

    def test_an_unedited_copy_follows_an_upgrade_and_an_edited_one_never_changes(self):
        old = self.code / "model_config.json"
        old.write_text('{"a": 1}', encoding="utf-8")
        new = state_home.config_file("model_config.json", old, self.env)
        old.write_text('{"a": 2}', encoding="utf-8")               # an upgrade changes the shipped default
        state_home.config_file("model_config.json", old, self.env)
        self.assertEqual(json.loads(new.read_text(encoding="utf-8")), {"a": 2}, "never edited: takes the new default")
        new.write_text('{"mine": true}', encoding="utf-8")         # the installation edits its copy
        old.write_text('{"a": 3}', encoding="utf-8")
        state_home.config_file("model_config.json", old, self.env)
        self.assertEqual(json.loads(new.read_text(encoding="utf-8")), {"mine": True}, "edited: left alone")
        self.assertEqual(json.loads(old.read_text(encoding="utf-8")), {"a": 3}, "the shipped file is never changed")

    def test_the_config_folder_refreshes_unedited_files_only(self):
        cfg = self.code / "cfg"
        cfg.mkdir()
        (cfg / "a.json").write_text("1", encoding="utf-8")
        (cfg / "b.json").write_text("1", encoding="utf-8")
        target = state_home.config_folder(cfg, self.env)
        (target / "b.json").write_text("mine", encoding="utf-8")
        (cfg / "a.json").write_text("2", encoding="utf-8")
        (cfg / "b.json").write_text("2", encoding="utf-8")
        state_home.config_folder(cfg, self.env)
        self.assertEqual((target / "a.json").read_text(encoding="utf-8"), "2")
        self.assertEqual((target / "b.json").read_text(encoding="utf-8"), "mine")

    def test_a_missing_old_file_gives_the_new_path_and_nothing_is_invented(self):
        new = state_home.config_file("framework.json", self.code / "framework.json", self.env)
        self.assertFalse(new.exists())

    def test_the_config_folder_and_crawl_configs_are_copied_and_data_follows_home(self):
        cfg = self.code / "cfg"
        cfg.mkdir()
        (cfg / "settings.json").write_text("{}", encoding="utf-8")
        (cfg / "users.json").write_text("[]", encoding="utf-8")
        cc = self.code / "cc"
        cc.mkdir()
        (cc / "defaults.json").write_text("{}", encoding="utf-8")
        got = state_home.config_folder(cfg, self.env)
        self.assertEqual(sorted(p.name for p in got.iterdir()), ["settings.json", "users.json"])
        (cfg / "later.json").write_text("{}", encoding="utf-8")
        state_home.config_folder(cfg, self.env)
        self.assertFalse((got / "later.json").exists(), "migration runs once")
        self.assertTrue((state_home.crawl_configs(cc, self.env) / "defaults.json").exists())
        self.assertEqual(state_home.data_folder(self.code / "data", self.env), self.home.resolve() / "data")

    def test_copied_secrets_and_new_folders_are_owner_only(self):
        cfg = self.code / "cfg"
        cfg.mkdir()
        (cfg / "users.json").write_text("[]", encoding="utf-8")
        cc = self.code / "cc"
        cc.mkdir()
        (cc / "site.secrets.json").write_text("{}", encoding="utf-8")
        (cc / "plain.json").write_text("{}", encoding="utf-8")
        (self.code / "x.secrets.json").write_text("{}", encoding="utf-8")
        got = state_home.config_folder(cfg, self.env)
        state_home.config_file("x.secrets.json", self.code / "x.secrets.json", self.env)
        ccn = state_home.crawl_configs(cc, self.env)
        for path in (self.home, got, got / "users.json", ccn / "site.secrets.json",
                     got / "x.secrets.json"):
            self.assertTrue(path.exists(), path)
        # is_private says private for each copied secret; none is looser than owner-only
        for path in (got / "users.json", ccn / "site.secrets.json", got / "x.secrets.json"):
            self.assertTrue(private_files.is_private(path), path)
            self.assertFalse(private_files.looser(path), f"{path} readable by more than its owner")
        for path in (self.home, got):
            self.assertFalse(private_files.looser(path), f"{path} readable by more than its owner")

    def test_a_home_inside_the_code_tree_is_refused(self):
        inside = state_home.REPO_ROOT / "agent" / "state_here"
        for value in (str(inside), str(state_home.REPO_ROOT),
                      str(state_home.REPO_ROOT / "agent" / "src" / ".." / ".." / "x"),
                      str(self.tmp / ".." / ".." / ".." / ".." / ".." / ".." / ".." / ".." / ".." / state_home.REPO_ROOT.relative_to(state_home.REPO_ROOT.anchor) / "agent" / "y")):
            with self.assertRaises(state_home.StateHomeError, msg=value):
                state_home.home({state_home.HOME_ENV: value})
        self.assertFalse(inside.exists())
        self.assertIsNotNone(state_home.home(self.env))

    def _refused(self, env, extra=()):
        with self.assertRaises(SystemExit) as raised:
            state_home.home(env)
        message = str(raised.exception)
        self.assertNotEqual(raised.exception.code, 0)
        self.assertIn("VALIQE cannot start", message)
        self.assertIn(state_home.HOME_ENV, message)
        for word in extra:
            self.assertIn(word, message)

    def test_a_home_that_is_a_file_refuses_the_start(self):
        blocker = self.tmp / "file"
        blocker.write_text("x", encoding="utf-8")
        self._refused({state_home.HOME_ENV: str(blocker)}, (blocker.name,))
        self.assertEqual(blocker.read_text(encoding="utf-8"), "x")

    def test_a_home_that_cannot_be_made_refuses_the_start(self):
        blocker = self.tmp / "file"
        blocker.write_text("x", encoding="utf-8")
        self._refused({state_home.HOME_ENV: str(blocker / "inside")}, (blocker.name,))

    def test_a_home_that_cannot_be_written_refuses_the_start(self):
        folder = self.tmp / "readonly"
        folder.mkdir()
        with mock.patch.object(Path, "write_text", side_effect=PermissionError("access denied")):
            self._refused({state_home.HOME_ENV: str(folder)}, ("access denied",))

    def test_an_invalid_path_refuses_the_start(self):
        self._refused({state_home.HOME_ENV: str(self.tmp) + "/bad" + chr(0) + "name"})

    def test_the_in_tree_layout_still_works_when_it_is_asked_for(self):
        self.assertIsNone(state_home.home({state_home.LAYOUT_ENV: "in-tree"}))


class DefaultHome(Base):
    """DEC-41: no variable means the operating system's default home, unless the checkout keeps the in-tree layout."""

    def _default(self):
        return mock.patch.object(state_home, "os_default", return_value=self.tmp / "default-home")

    def test_the_default_home_is_used_when_nothing_is_set(self):
        with self._default(), mock.patch.object(state_home, "legacy_layout", return_value=False):
            self.assertEqual(state_home.home({}), (self.tmp / "default-home").resolve())
            self.assertEqual(state_home.data_folder(self.code / "data", {"QE_DATABASE": "sqlite"}),
                             (self.tmp / "default-home").resolve() / "data")
        self.assertTrue((self.tmp / "default-home").is_dir())

    def test_the_variable_beats_the_default_and_the_flag_keeps_the_old_layout(self):
        with self._default():
            self.assertEqual(state_home.home(self.env), self.home.resolve())
            self.assertIsNone(state_home.home({state_home.LAYOUT_ENV: "in-tree"}))
        self.assertFalse((self.tmp / "default-home").exists())

    def test_the_real_default_names_the_platform_folder(self):
        text = str(state_home.os_default()).replace("\\", "/")
        self.assertTrue(text.endswith("/VALIQE") if os.name == "nt" else text == "/var/lib/valiqe", text)

    def test_a_checkout_with_an_installation_stays_in_tree_until_the_home_exists(self):
        db = self.tmp / "code" / "agent" / "intelligence" / "data"
        db.mkdir(parents=True)
        (db / "qeip.sqlite").write_text("x")
        with self._default(), mock.patch.object(state_home, "REPO_ROOT", self.tmp / "code"):
            self.assertTrue(state_home.legacy_layout({}))
            self.assertIsNone(state_home.home({}))
            (self.tmp / "default-home").mkdir()                      # the switch: the home was made
            self.assertFalse(state_home.legacy_layout({}))

    def test_an_unwritable_default_home_refuses_the_start(self):
        blocker = self.tmp / "file"
        blocker.write_text("x")
        with mock.patch.object(state_home, "os_default", return_value=blocker / "home"),                 mock.patch.object(state_home, "legacy_layout", return_value=False):
            with self.assertRaises(SystemExit) as raised:
                state_home.home({})
        self.assertIn("QEIP_HOME", str(raised.exception))


class TestRunsNeverMakeTheDefaultHome(Base):
    """A test run must never create the operating system's default home (it once did, on a real machine)."""

    def test_under_a_test_run_the_default_home_is_not_made_and_state_stays_in_tree(self):
        self.assertTrue(state_home.under_test())
        real = state_home._real_default()
        existed = real.exists()
        with mock.patch.object(state_home, "legacy_layout", return_value=False),                 mock.patch.object(state_home, "_warn") as warned:
            self.assertIsNone(state_home.home({}))
        self.assertEqual(real.exists(), existed, "the real default home was not made")
        self.assertTrue(warned.called)

    def test_new272_a_test_naming_the_real_home_fails_and_a_directly_run_test_file_counts_as_a_test(self):
        real = state_home._real_default()
        with self.assertRaises(state_home.StateHomeError):
            state_home.home({state_home.HOME_ENV: str(real)})
        self.assertEqual(state_home.home(self.env), self.home.resolve(), "a temporary home is fine")
        fake_main = mock.Mock(__file__=str(self.tmp / "test_direct.py"))
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.dict(sys.modules, {"__main__": fake_main}):
            os.environ.pop("VALIQE_TESTING", None)
            self.assertTrue(state_home.under_test())
            fake_main.__file__ = str(self.tmp / "server.py")
            sys.modules.pop("pytest", None)
            self.assertFalse(state_home.under_test(), "a program that only has unittest loaded is not a test")

    def test_new272_the_shared_helper_gives_a_test_a_temporary_home(self):
        from agent.tests import temporary_home
        home = temporary_home.use(self)
        self.assertEqual(state_home.home(), home.resolve())
        self.assertNotEqual(home.resolve(), state_home._real_default().resolve())
        import api_app_settings
        self.assertEqual(api_app_settings.config_file().parent.parent, home.resolve(),
                         "the settings project_settings reads are in the temporary home")

    def test_the_same_holds_without_the_variable_a_plain_unittest_import_is_not_enough(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VALIQE_TESTING", None)
            self.assertTrue(state_home.under_test(), "unittest is loaded and run as the main program")


class DataFolder(Base):
    """DEC-41: the code tree's data folder (database, users, logs) is copied into <home>/data once."""

    def make_old(self):
        import sqlite3
        old = self.code / "data"
        (old / "logs").mkdir(parents=True)
        (old / "logs" / "a.log").write_text("x")
        db = sqlite3.connect(str(old / "qeip.sqlite"))
        db.execute("CREATE TABLE t(a)")
        db.execute("INSERT INTO t VALUES (1)")
        db.commit()
        db.close()
        return old

    def test_the_legacy_data_is_copied_once_and_recorded(self):
        old = self.make_old()
        target = state_home.data_folder(old, self.env)
        self.assertEqual(target, self.home.resolve() / "data")
        self.assertTrue((target / "qeip.sqlite").is_file())
        self.assertTrue((target / "logs" / "a.log").is_file())
        self.assertTrue((old / "qeip.sqlite").is_file(), "the original stays")
        self.assertIn("data/*", json.loads((self.home / state_home.MARKER).read_text()))
        (target / "logs" / "a.log").write_text("changed")
        state_home.data_folder(old, self.env)
        self.assertEqual((target / "logs" / "a.log").read_text(), "changed", "not copied again")

    def test_a_database_in_use_is_refused_with_a_plain_message(self):
        import sqlite3
        old = self.make_old()
        busy = sqlite3.connect(str(old / "qeip.sqlite"))
        busy.execute("BEGIN EXCLUSIVE")
        try:
            with self.assertRaises(state_home.StateHomeError) as caught:
                state_home.data_folder(old, self.env)
            self.assertIn("stop the portal", str(caught.exception))
            self.assertFalse((self.home / "data" / "qeip.sqlite").exists())
        finally:
            busy.rollback()
            busy.close()
        state_home.data_folder(old, self.env)                          # stopped: it works
        self.assertTrue((self.home / "data" / "qeip.sqlite").is_file())


class InitFromFolders(Base):
    """DEC-41 Q1 prep: --init copies the data and the settings from the folders it is given (copy only)."""

    def setUp(self):
        super().setUp()
        self.tree = self.tmp / "tree"
        (self.tree / "agent" / "intelligence" / "data").mkdir(parents=True)
        (self.tree / "agent" / "intelligence" / "data" / "own.txt").write_text("old solution", encoding="utf-8")
        (self.tree / "agent" / "intelligence" / "config").mkdir(parents=True)
        self.data = self.tmp / "other-data"
        (self.data / "logs").mkdir(parents=True)
        (self.data / "users.json").write_text("new solution", encoding="utf-8")
        self.settings = self.tmp / "other-settings"
        self.settings.mkdir()
        (self.settings / "settings.json").write_text('{"a": 1}', encoding="utf-8")

    def init(self, *args, **kwargs):
        with mock.patch.object(state_home, "REPO_ROOT", self.tree):
            return state_home.init_home(*args, environ=self.env, **kwargs)

    def test_the_given_folders_are_copied_and_the_sources_stay(self):
        self.init(self.data, self.settings)
        self.assertEqual((self.home / "data" / "users.json").read_text(encoding="utf-8"), "new solution")
        self.assertFalse((self.home / "data" / "own.txt").exists(), "the code tree's own data was not used")
        self.assertEqual((self.home / "config" / "settings.json").read_text(encoding="utf-8"), '{"a": 1}')
        self.assertTrue((self.data / "users.json").is_file())
        self.assertTrue((self.settings / "settings.json").is_file())
        self.assertTrue((self.tree / "agent" / "intelligence" / "data" / "own.txt").is_file())

    def test_without_the_options_the_code_trees_folders_are_the_source(self):
        self.init()
        self.assertEqual((self.home / "data" / "own.txt").read_text(encoding="utf-8"), "old solution")

    def test_a_source_that_is_not_a_folder_is_refused_and_nothing_is_copied(self):
        with self.assertRaises(SystemExit) as raised:
            self.init(self.tmp / "missing")
        self.assertIn("--from-data", str(raised.exception))
        with self.assertRaises(SystemExit):
            self.init(self.data, self.tmp / "missing")
        self.assertFalse((self.home / "data" / "users.json").exists())

    def test_the_command_line_takes_the_options(self):
        result = subprocess.run([sys.executable, str(SRC / "state_home.py"), "--init", "--help"], capture_output=True,
                                text=True, timeout=60)
        self.assertIn("--from-data", result.stdout)
        self.assertIn("--from-settings", result.stdout)


class Reporting(Base):
    def test_a_problem_reaches_stderr_and_the_log_of_the_home(self):
        import io
        from contextlib import redirect_stderr
        buffer = io.StringIO()
        with redirect_stderr(buffer):
            state_home._warn("something is wrong", self.home)
        self.assertIn("something is wrong", buffer.getvalue())
        self.assertIn("something is wrong", (self.home / "data" / "logs" / "state_home.log").read_text())

    def test_a_settings_file_that_cannot_be_brought_forward_is_reported_not_swallowed(self):
        import io
        from contextlib import redirect_stderr
        (self.code / "framework.json").write_text(json.dumps({"a": 1}))
        mine = state_home.config_file("framework.json", self.code / "framework.json", self.env)
        mine.write_text("{ not json")
        (self.code / "framework.json").write_text(json.dumps({"a": 1, "b": 2}))
        buffer = io.StringIO()
        with redirect_stderr(buffer):
            state_home.config_file("framework.json", self.code / "framework.json", self.env)
        self.assertIn("could not be brought forward", buffer.getvalue())


class WorkspaceFolders(Base):
    """DEC-41: input, output, generated and learning live in <home>/workspace; the code folder is only read."""

    def test_the_folders_are_copied_once_and_the_originals_stay(self):
        for name in ("input", "output", "generated", "learning"):
            (self.code / name).mkdir()
            (self.code / name / "f.txt").write_text(name)
        ws = state_home.workspace_folder(self.code, self.env)
        self.assertEqual(ws, self.home.resolve() / "workspace")
        for name in ("input", "output", "generated", "learning"):
            self.assertEqual((ws / name / "f.txt").read_text(), name)
            self.assertTrue((self.code / name / "f.txt").exists())
        (ws / "input" / "f.txt").write_text("mine")
        state_home.workspace_folder(self.code, self.env)
        self.assertEqual((ws / "input" / "f.txt").read_text(), "mine")

    def test_without_a_home_it_is_the_code_folder(self):
        self.assertEqual(state_home.workspace_folder(self.code, {state_home.LAYOUT_ENV: "in-tree"}), self.code)

    def test_a_run_with_a_read_only_code_folder_writes_only_in_the_home(self):
        """The pipeline's workspace and the portal's paths resolve into the home; nothing is made in the code folder."""
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import workspace, model_builder, concrete_steps, state_home, "
                "qe_common, learning_store; print(workspace.workspace_dir()); print(workspace.interim_file('suite')); "
                "print(workspace.generated_dir()); print(learning_store.store_dir()); print(state_home.env_file())")
        run = subprocess.run([sys.executable, "-I", "-c", code, str(SRC)], capture_output=True, text=True,
                             timeout=120,
                             # the run's own home decides where it writes: no test guard's learning folder either
                             env={**{k: v for k, v in os.environ.items()
                                     if k not in ("QE_WORKSPACE", "QE_LEARNING_DIR")}, **self.env})
        self.assertEqual(run.returncode, 0, run.stderr[-600:])
        lines = [Path(l).resolve() for l in run.stdout.splitlines()[-5:]]
        ws = (self.home / "workspace").resolve()
        self.assertEqual(lines[0], ws)
        for line in lines[1:4]:
            self.assertIn(ws, line.parents, line)
        self.assertEqual(lines[4].parent, self.home.resolve() / "config")

    def test_the_portal_paths_follow_the_home(self):
        from qeip.config import Paths
        repo = self.tmp / "repo"
        (repo / "agent" / "src").mkdir(parents=True)
        shutil.copy2(SRC / "state_home.py", repo / "agent" / "src" / "state_home.py")
        (repo / "agent" / "input" / "test_cases").mkdir(parents=True)
        with mock.patch.dict(os.environ, self.env):
            paths = Paths(repo)
        ws = self.home.resolve() / "workspace"
        self.assertEqual((paths.tests_dir, paths.output, paths.generated), (ws / "input" / "test_cases", ws / "output",
                                                                            ws / "generated"))
        self.assertEqual(paths.data, self.home.resolve() / "data")
        self.assertTrue((paths.tests_dir).is_dir(), "copied from the code tree")
        self.assertFalse((repo / "agent" / "output").exists(), "the code folder got nothing new")


class OwnValues(Base):
    """DEC-26 / BUG-126: the shipped defaults are neutral; an installation's own values live in its home and win."""

    ROOT = Path(__file__).resolve().parents[2]

    def test_the_shipped_defaults_name_nothing_of_a_machine_or_a_demo_framework(self):
        framework = json.loads((self.ROOT / "agent" / "framework.json").read_text(encoding="utf-8"))
        self.assertNotIn("framework_dir", framework)
        text = json.dumps([framework, json.loads((self.ROOT / "agent" / "api_test_config.json").read_text(encoding="utf-8")),
                           json.loads((self.ROOT / "agent" / "intelligence" / "config" / "settings.json")
                                      .read_text(encoding="utf-8"))])
        for word in ("Demo", "C:/", "Vignesh", "Shop Automation", '".."'):
            self.assertNotIn(word, text, word)

    def test_todays_values_move_into_the_home_and_an_upgrade_never_replaces_them(self):
        (self.code / "framework.json").write_text(json.dumps(
            {"framework_dir": "../Demo/Robot Framework", "publish": {"tests": "Tests/Own"}}), encoding="utf-8")
        mine = state_home.config_file("framework.json", self.code / "framework.json", self.env)
        self.assertEqual(json.loads(mine.read_text(encoding="utf-8"))["framework_dir"], "../Demo/Robot Framework")
        (self.code / "framework.json").write_text(json.dumps(                       # the upgrade: a neutral default
            {"publish": {"tests": "Tests", "pages": "Resources/pages"}, "new_key": 1}), encoding="utf-8")
        mine = state_home.config_file("framework.json", self.code / "framework.json", self.env)
        got = json.loads(mine.read_text(encoding="utf-8"))
        self.assertEqual(got["framework_dir"], "../Demo/Robot Framework")           # the installation's value wins
        self.assertEqual(got["publish"]["tests"], "Tests/Own")
        self.assertEqual((got["new_key"], got["publish"]["pages"]), (1, "Resources/pages"))   # only new keys arrive

    def test_a_relative_framework_folder_in_the_home_still_points_where_it_did(self):
        import qe_common
        top = self.tmp / "code"
        (top / "agent").mkdir(exist_ok=True)
        (top / "agent" / "framework.json").write_text(json.dumps({"framework_dir": "../Fw"}), encoding="utf-8")
        with mock.patch.dict(os.environ, {**self.env, "QE_FRAMEWORK_DIR": ""}), mock.patch.object(state_home, "REPO_ROOT", top):
            mine = state_home.config_file("framework.json", top / "agent" / "framework.json")
            self.assertEqual(qe_common.framework_dir(mine), (self.tmp / "Fw").resolve())


class ShippedCrawlSetups(Base):
    """DEC-41: only the defaults, the new-application template and the samples ship; an installation's own setups
    stay in its home."""

    ALWAYS = {"defaults.json", "templates/new_application.json", "Sample.json"}

    def test_git_ships_only_the_listed_crawl_setups(self):
        """Git tracks the defaults, the template, the sample and the shipped setups lying in the folder: every file
        there that git does not ignore is tracked, and no secrets file is."""
        root = Path(__file__).resolve().parents[2]

        def git_list(*flags):
            out = subprocess.run(["git", "ls-files", *flags, "--exclude-standard", "agent/crawl_configs"],
                                 capture_output=True, text=True, cwd=root, timeout=60).stdout.split()
            return {p[len("agent/crawl_configs/"):] for p in out}
        tracked = git_list()
        self.assertTrue(self.ALWAYS <= tracked)
        self.assertEqual(tracked, git_list("-c", "-o"), "nothing in the folder is untracked and not ignored")
        self.assertFalse(any(name.endswith(".secrets.json") for name in tracked), "no secrets file is tracked")

    def test_a_setup_that_is_not_shipped_is_copied_to_the_home_and_stays_in_the_code_folder(self):
        (self.code / "crawl_configs").mkdir()
        (self.code / "crawl_configs" / "mine.json").write_text("{}", encoding="utf-8")
        folder = state_home.crawl_configs(self.code / "crawl_configs", self.env)
        self.assertTrue((folder / "mine.json").is_file())
        self.assertTrue((self.code / "crawl_configs" / "mine.json").is_file())


class PipelineFiles(Base):
    def test_the_rule_files_the_portal_edits_follow_the_variable(self):
        """test_data.json and action_catalog.json (Test data rules, Action catalog) live in the home when it is set."""
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import test_data, test_case_format, locator_agent, "
                "verify_checks, state_home; print(test_data.state_home.test_data_file()); "
                "print(state_home.test_data_file()); print(state_home.action_catalog_file()); "
                "print(state_home.action_catalog_file()); print(state_home.action_catalog_file())")
        for env, expected in (({}, SRC), (self.env, self.home.resolve() / "config")):
            run = subprocess.run([sys.executable, "-I", "-c", code, str(SRC)], capture_output=True, text=True,
                                 timeout=120, env={**{k: v for k, v in os.environ.items()
                                                      if k != state_home.HOME_ENV}, **env})
            self.assertEqual(run.returncode, 0, run.stderr[-600:])
            lines = [Path(l) for l in run.stdout.splitlines()[-5:]]
            self.assertEqual([l.name for l in lines], ["test_data.json", "test_data.json", "action_catalog.json",
                                                       "action_catalog.json", "action_catalog.json"])
            self.assertEqual({l.parent for l in lines}, {expected})
            if env:
                self.assertTrue(all(l.exists() for l in lines), "copied from the code tree on the first use")

    def test_the_pipelines_config_files_follow_the_variable(self):
        """model_backend, qe_common, framework_index and api_test_generator read their files from the home."""
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import model_backend, qe_common, framework_index, state_home, "
                "api_test_generator as a; print(model_backend.config_file()); print(state_home.framework_file()); "
                "print(state_home.framework_file()); print(a.api_app_settings.config_file())")
        for env, expected in (({}, None), (self.env, self.home.resolve() / "config")):
            run = subprocess.run([sys.executable, "-I", "-c", code, str(SRC)], capture_output=True, text=True,
                                 timeout=120, env={**{k: v for k, v in os.environ.items()
                                                      if k != state_home.HOME_ENV}, **env})
            self.assertEqual(run.returncode, 0, run.stderr[-600:])
            lines = [Path(l) for l in run.stdout.splitlines()[-4:]]
            for line, name in zip(lines, ("model_config.json", "framework.json", "framework.json",
                                          "api_test_config.json")):
                self.assertEqual(line.name, name)
                self.assertEqual(line.parent, expected if expected else SRC.parent)

    def test_the_shared_crawl_configs_are_read_from_the_home(self):
        """GAP-94 (check): every reader of the shared crawl configs takes the installation's copy, not the code tree's."""
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import state_home, workspace; "
                "print(state_home.shared_crawl_configs()); print(state_home.shared_crawl_configs()); "
                "print(workspace.crawl_configs_dir(sys.argv[1] + '/x.py'))")
        for env, expected in (({}, SRC.parent / "crawl_configs"), (self.env, self.home.resolve() / "crawl_configs")):
            run = subprocess.run([sys.executable, "-I", "-c", code, str(SRC)], capture_output=True, text=True,
                                 timeout=120, env={**{k: v for k, v in os.environ.items()
                                                      if k not in (state_home.HOME_ENV, "QE_WORKSPACE")}, **env})
            self.assertEqual(run.returncode, 0, run.stderr[-600:])
            lines = [Path(l) for l in run.stdout.splitlines()[-3:]]
            self.assertEqual({l.resolve() for l in lines}, {expected.resolve()})


class DatabaseChoice(Base):
    """NEW-81: a NEW installation's database is PostgreSQL by default (stopping with what to set when no details are
    given, never falling back to SQLite by itself); SQLite is chosen on purpose; an installation that already has its
    SQLite file is never asked and keeps it."""

    PG = "postgresql://svc:topsecret@db.example:5432/valiqe"

    def setUp(self):
        super().setUp()
        self.env = {state_home.HOME_ENV: str(self.home)}             # nothing chosen
        from qeip import database
        self.database = database

    def data(self):
        return self.home.resolve() / "data"

    def startup(self):
        return json.loads((self.data() / "startup.json").read_text(encoding="utf-8"))

    def test_nothing_given_stops_with_what_to_set_and_how_to_choose_sqlite_and_makes_no_database(self):
        with self.assertRaises(SystemExit) as caught:
            state_home.data_folder(self.code / "data", self.env)
        message = str(caught.exception)
        for needle in ("PostgreSQL", "storage.database_url", "QE_DATABASE_URL", "storage.database", "sqlite"):
            self.assertIn(needle, message)
        self.assertFalse((self.data() / "qeip.sqlite").exists())
        self.assertFalse((self.data() / "startup.json").exists())
        self.assertNotIn("data/*", state_home._done(self.home.resolve()), "the start is not marked done: it asks again")

    def test_sqlite_is_chosen_on_purpose_and_the_choice_is_kept_for_every_later_start(self):
        state_home.data_folder(self.code / "data", {**self.env, "QE_DATABASE": "sqlite"})
        self.assertEqual(self.startup(), {"storage": {"database": "sqlite"}})
        self.assertEqual(state_home.data_folder(self.code / "data", self.env), self.data())     # nothing asked again

    def test_connection_details_choose_postgresql_and_the_password_goes_to_a_private_file(self):
        with mock.patch.object(self.database, "find_driver", return_value="psycopg"):
            state_home.data_folder(self.code / "data", {**self.env, "QE_DATABASE_URL": self.PG})
        self.assertEqual(self.startup(), {"storage": {"database": "postgresql",
                                                      "database_url": "postgresql://svc@db.example:5432/valiqe"}})
        self.assertNotIn("topsecret", (self.data() / "startup.json").read_text(encoding="utf-8"))
        self.assertEqual(json.loads((self.data() / "database.secrets.json").read_text(encoding="utf-8")),
                         {"password": "topsecret"})
        self.assertFalse((self.data() / "qeip.sqlite").exists(), "no SQLite file is made")

    def test_details_already_in_the_startup_file_count_as_given(self):
        (self.home / "data").mkdir(parents=True)
        (self.home / "data" / "startup.json").write_text(
            json.dumps({"storage": {"database_url": "postgresql://svc@db.example/valiqe"}}), encoding="utf-8")
        with mock.patch.object(self.database, "find_driver", return_value="psycopg"):
            state_home.data_folder(self.code / "data", self.env)
        self.assertEqual(self.startup()["storage"]["database"], "postgresql")

    def test_a_missing_driver_stops_and_says_how_to_install_the_extra_without_the_password(self):
        with mock.patch.object(self.database, "find_driver", return_value=None):
            with self.assertRaises(SystemExit) as caught:
                state_home.data_folder(self.code / "data", {**self.env, "QE_DATABASE_URL": self.PG})
        self.assertIn('pip install ".[postgres]"', str(caught.exception))
        self.assertNotIn("topsecret", str(caught.exception))
        self.assertFalse((self.data() / "database.secrets.json").exists())

    def test_postgresql_chosen_without_an_address_stops(self):
        with self.assertRaises(SystemExit) as caught:
            state_home.data_folder(self.code / "data", {**self.env, "QE_DATABASE": "postgresql"})
        self.assertIn("storage.database_url", str(caught.exception))

    def test_an_existing_installation_with_its_sqlite_file_keeps_it_whatever_is_set(self):
        old = self.code / "data"
        old.mkdir()
        import sqlite3
        lite = sqlite3.connect(str(old / "qeip.sqlite"))
        lite.execute("CREATE TABLE marker (x)")
        lite.commit()
        lite.close()
        original = (old / "qeip.sqlite").read_bytes()
        with mock.patch.object(self.database, "find_driver", return_value="psycopg"):
            target = state_home.data_folder(old, {**self.env, "QE_DATABASE": "postgresql", "QE_DATABASE_URL": self.PG})
        self.assertEqual((target / "qeip.sqlite").read_bytes(), original)
        self.assertFalse((target / "startup.json").exists(), "nothing was chosen for it")
        self.assertFalse((target / "database.secrets.json").exists())

    def test_a_home_that_already_has_its_database_is_left_alone(self):
        (self.home / "data").mkdir(parents=True)
        (self.home / "data" / "qeip.sqlite").write_bytes(b"x")
        state_home.data_folder(self.code / "data", self.env)
        self.assertFalse((self.home / "data" / "startup.json").exists())

    def test_the_in_tree_layout_keeps_the_code_trees_data_folder_and_asks_nothing(self):
        self.assertEqual(state_home.data_folder(self.code / "data", {state_home.LAYOUT_ENV: "in-tree"}), self.code / "data")

    def test_init_makes_the_home_with_the_choice_or_stops(self):
        tree = self.tmp / "tree"
        (tree / "agent" / "intelligence" / "data").mkdir(parents=True)
        (tree / "agent" / "intelligence" / "config").mkdir(parents=True)
        with mock.patch.object(state_home, "REPO_ROOT", tree):
            with self.assertRaises(SystemExit):
                state_home.init_home(environ=self.env)
            state_home.init_home(environ={**self.env, "QE_DATABASE": "sqlite"})
        self.assertEqual(self.startup()["storage"]["database"], "sqlite")


if __name__ == "__main__":
    unittest.main()
