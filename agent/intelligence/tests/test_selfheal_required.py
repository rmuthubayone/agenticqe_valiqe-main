"""
NEW-83: self-healing is REQUIRED on the VALIQE server, and its locator store editor is the ONE editor of a locator
in a framework's file. Run from agent/intelligence/tests:

    python -m unittest test_selfheal_required -v

A server without the package (or with one too old for the editor service) does not start and says so in plain words;
no second editor or second description of where a framework keeps its locators is left in VALIQE.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "agent" / "src"))

import selfheal_loading  # noqa: E402

sys.path.insert(0, str(HERE))
import helpers  # noqa: E402  (SELFHEAL_REPO: a real checkout, else a marker fixture)

REAL_SELFHEAL = Path(os.environ["SELFHEAL_REPO"])


def start(selfheal_folder, data):
    env = {**os.environ, "SELFHEAL_REPO": str(selfheal_folder), "PYTHONUTF8": "1"}
    return subprocess.run([sys.executable, str(REPO / "agent" / "intelligence" / "run_platform.py"), "--data", str(data),
                           "--port", "0"], capture_output=True, text=True, env=env, timeout=120, cwd=str(REPO))


class ServerWithoutSelfHealing(unittest.TestCase):
    def test_a_server_without_the_package_does_not_start_and_says_how_to_install_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = start(Path(tmp) / "nowhere", Path(tmp) / "data")
        self.assertNotEqual(done.returncode, 0)
        message = (done.stderr or "") + (done.stdout or "")
        self.assertIn("VALIQE did not start: Self-healing is not installed on this server", message)
        self.assertIn("docs/DEPLOYMENT.md", message)
        self.assertNotIn("Traceback", message)

    def test_a_package_too_old_for_the_editor_service_does_not_start_either(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / "selfheal-old"
            (old / "selfheal").mkdir(parents=True)
            (old / "selfheal" / "__init__.py").write_text('__version__ = "0.1.0"\n', encoding="utf-8")
            done = start(old, Path(tmp) / "data")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("too old", (done.stderr or "") + (done.stdout or ""))

    @unittest.skipUnless(helpers.real_selfheal(), "needs a real self-healing checkout (SELFHEAL_REPO)")
    def test_the_message_and_the_loader_agree_with_the_real_package(self):
        self.assertIsNone(selfheal_loading.missing(REAL_SELFHEAL))
        editor = selfheal_loading.editor(REAL_SELFHEAL)
        self.assertTrue(callable(editor.write) and callable(editor.find) and callable(editor.read))
        self.assertIn("Self-healing is not installed on this server", selfheal_loading.missing(REAL_SELFHEAL / "x"))
        with self.assertRaises(ValueError) as raised:
            selfheal_loading.editor(REAL_SELFHEAL / "x")
        self.assertIn("selfheal", raised.exception.args[0])


class OneHelperEverywhere(unittest.TestCase):
    """The folder and whether it is usable have one answer (selfheal_loading.locate); the editor is looked up once."""

    def test_locate_gives_the_folder_and_the_plain_reason(self):
        folder, why = selfheal_loading.locate(str(REAL_SELFHEAL))
        self.assertEqual(Path(folder), REAL_SELFHEAL.resolve())
        self.assertIsNone(why)
        _folder, why = selfheal_loading.locate("")
        self.assertTrue(why.startswith("Self-healing is not installed on this server"))

    def test_a_worker_stops_at_start_with_the_portals_message(self):
        sys.path.insert(0, str(REPO / "agent" / "intelligence"))
        from qeip.worker import Worker, WorkerError

        class Settings:
            def __init__(self, folder):
                self.folder = folder

            def get(self, key):
                return self.folder if key == "selfheal.folder" else None

        class Paths:
            def resolve(self, text):
                return Path(text)

        worker = Worker.__new__(Worker)
        worker.paths = Paths()
        worker.settings = Settings("")
        with self.assertRaises(WorkerError) as raised:
            worker.check_selfheal()
        self.assertTrue(str(raised.exception).startswith("Self-healing is not installed on this server"))
        worker.settings = Settings(str(REAL_SELFHEAL))
        worker.check_selfheal()

    def test_the_editor_is_looked_up_once_per_folder_setting(self):
        sys.path.insert(0, str(REPO / "agent" / "intelligence"))
        from qeip.commands import CommandBuilder

        class Settings:
            reads = 0

            def get(self, key):
                Settings.reads += 1
                return str(REAL_SELFHEAL)

        class Fake:
            settings = Settings()
            _editor = None
            looked = 0

            def selfheal_package(self):
                Fake.looked += 1
                return REAL_SELFHEAL

        fake = Fake()
        first = CommandBuilder.selfheal_editor(fake)
        for _ in range(50):
            self.assertIs(CommandBuilder.selfheal_editor(fake), first)
        self.assertEqual(Fake.looked, 1, "the folder is checked once, not for every locator")

    def test_not_installed_refuses_a_run_even_when_a_limit_would_turn_healing_off(self):
        sys.path.insert(0, str(REPO / "agent" / "intelligence"))
        from qeip.commands import CommandBuilder

        class Settings:
            folder = ""

            def get(self, key):
                return {"selfheal.enabled": True, "selfheal.folder": self.folder, "selfheal.config": ""}.get(key)

        class Paths:
            def resolve(self, text):
                return Path(text)

        class Fake:
            settings, paths, python = Settings(), Paths(), sys.executable
            selfheal_package = CommandBuilder.selfheal_package

        limited = {"selfheal": True, "_selfheal_off": "the project's model limit is reached"}
        with self.assertRaises(ValueError) as raised:
            CommandBuilder.selfheal_or_why(Fake(), limited)
        self.assertTrue(raised.exception.args[0]["selfheal"].startswith("Self-healing is not installed on this server"))
        Settings.folder = str(REAL_SELFHEAL)            # installed: the limit only turns healing off
        self.assertEqual(CommandBuilder.selfheal_or_why(Fake(), limited), (None, "the project's model limit is reached"))

    def test_the_package_goes_after_every_other_path_entry(self):
        if not helpers.real_selfheal():
            self.skipTest("needs a real self-healing checkout")
        selfheal_loading.editor(REAL_SELFHEAL)
        key = str(REAL_SELFHEAL.resolve())
        entries = [str(Path(p).resolve()) for p in sys.path if p]
        self.assertIn(key, entries)
        self.assertNotEqual(entries[0], key, "the repository root never shadows another module")

    def test_the_reason_of_an_editors_error_is_never_the_word_none(self):
        sys.path.insert(0, str(REPO / "agent" / "intelligence"))
        from qeip.elements import _reason
        self.assertEqual(_reason(ValueError({"selfheal": "Self-healing is not installed"})), "Self-healing is not installed")
        self.assertEqual(_reason(ValueError({"locator": "no such locator"})), "no such locator")
        self.assertEqual(_reason(ValueError("plain words")), "plain words")
        self.assertNotIn("None", _reason(ValueError({"other": "x"})))


class OneEditorInValiqe(unittest.TestCase):
    """A scan: no second locator editor and no second description of where a framework keeps locators."""

    def sources(self):
        for folder in (REPO / "agent" / "src", REPO / "agent" / "intelligence" / "qeip"):
            for path in folder.rglob("*.py"):
                yield path, path.read_text(encoding="utf-8", errors="replace")

    def test_the_old_editor_is_gone_and_nothing_defines_its_functions(self):
        self.assertFalse((REPO / "agent" / "src" / "locator_edit.py").exists())
        for path, text in self.sources():
            self.assertNotIn("locator_edit", text, f"{path.name} still names the old editor")
            self.assertIsNone(re.search(r"^\s*def (_slot|find_slot)\(", text, re.M),
                              f"{path.name} reads a locator out of a framework's file itself")
            self.assertNotIn("class LocatorNotWritable", text, path.name)

    def test_one_robot_escape_the_generators_call_selfheals_cell(self):
        for path, text in self.sources():
            self.assertNotIn("ROBOT_LINE_ESCAPES", text, path.name)
        if not helpers.real_selfheal():
            self.skipTest("needs a real self-healing checkout")
        import robot_runtime
        import api_test_generator
        cell = selfheal_loading.editor(REAL_SELFHEAL).cell
        BS, NL, TAB = chr(92), chr(10), chr(9)
        for value in ("a", "", " a ", "a  b", "#x", "${v} @{l}", "a" + TAB + "b" + NL + "c", "C:" + BS + "dir"):
            self.assertEqual(robot_runtime.robot_escape(value), cell(value))
            self.assertEqual(api_test_generator.robot_text(value), cell(value))
        self.assertEqual(api_test_generator.robot_text({"a": 1}), cell('{"a":1}'))

    def test_no_framework_map_describes_where_locators_are_kept(self):
        for path in (REPO / "agent" / "src" / "framework_maps").glob("*.json"):
            self.assertNotIn("locator_store", json.loads(path.read_text(encoding="utf-8-sig")), path.name)

    def test_the_elements_service_writes_through_selfheals_editor_only(self):
        text = (REPO / "agent" / "intelligence" / "qeip" / "elements.py").read_text(encoding="utf-8")
        self.assertIn("self.commands.selfheal_editor()", text)
        self.assertEqual(text.count("self._edit().write("), 1, "one write of a locator's value")


if __name__ == "__main__":
    unittest.main()
