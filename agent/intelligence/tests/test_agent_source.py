"""NEW-276: one loader for the agent/src modules the portal and the Scenario Builder load by file path."""
import os
import sys
import unittest
from pathlib import Path

import helpers  # noqa: F401  (the test layout)
from e2e import agent_source, locks, playwright, secret_columns
from qeip import config, frameworks

SOURCE = Path(__file__).resolve().parents[2] / "src"


class OneLoader(unittest.TestCase):

    def test_a_module_is_loaded_once_by_its_path_under_the_name_it_is_kept_as(self):
        first = agent_source.load("process_tree", "qeip_process_tree")
        self.assertIs(agent_source.load("process_tree", "qeip_process_tree"), first)
        self.assertIs(sys.modules["qeip_process_tree"], first)
        self.assertEqual(Path(first.__file__).resolve(), (SOURCE / "process_tree.py").resolve())

    def test_a_module_that_fails_to_load_is_not_kept(self):
        with self.assertRaises(FileNotFoundError):
            agent_source.load("no_such_module_here", "qeip_no_such_module")
        self.assertNotIn("qeip_no_such_module", sys.modules)

    # NEW-294: a module is in sys.modules while its code runs; a second thread asking for it then (two portal requests
    # at once, the first to hide a secret) waits for the whole module instead of failing on a name not yet defined.
    def _slow_module(self, name):
        import tempfile
        folder = Path(tempfile.mkdtemp())
        file = folder / f"{name}.py"
        file.write_text("import time" + chr(10) + "time.sleep(0.5)" + chr(10) + "VALUE = 1" + chr(10), encoding="utf-8")
        self.addCleanup(sys.modules.pop, name, None)
        return folder, file

    def _while_it_loads(self, name, first):
        import threading
        import time
        thread = threading.Thread(target=first)
        thread.start()
        end = time.time() + 10
        while name not in sys.modules and time.time() < end:
            time.sleep(0.005)
        self.assertIn(name, sys.modules)
        try:
            module = agent_source.load(Path(sys.modules[name].__file__), name)
            return module, getattr(module, "VALUE", None)      # as handed over, before the first thread ends
        finally:
            thread.join(10)

    def test_a_module_asked_for_while_another_thread_loads_it_is_handed_over_whole(self):
        name = "qeip_slow_load_probe"
        _folder, file = self._slow_module(name)
        module, value = self._while_it_loads(name, lambda: agent_source.load(file, name))
        self.assertEqual(value, 1)
        self.assertIs(module, sys.modules[name])

    def test_a_module_asked_for_while_another_thread_imports_it_the_plain_way_is_handed_over_whole(self):
        import importlib
        name = "qeip_slow_import_probe"
        folder, _file = self._slow_module(name)
        sys.path.insert(0, str(folder))
        self.addCleanup(sys.path.remove, str(folder))
        module, value = self._while_it_loads(name, lambda: importlib.import_module(name))
        self.assertEqual(value, 1)
        self.assertIs(module, sys.modules[name])

    # NEW-298: two threads loading through one folder at once: the first to end never takes the folder off sys.path
    # while the other still imports through it, nor the entry a pipeline load keeps on the path.
    def _gated_folder(self):
        import tempfile
        import threading
        import types
        from unittest import mock
        folder = Path(tempfile.mkdtemp()).resolve()
        gate = types.ModuleType("qeip_path_gate_probe")
        gate.events = {n: threading.Event() for n in ("a_in", "a_go", "b_in", "b_go")}
        files = {"qeip_path_a_probe": "g.events['a_in'].set(); g.events['a_go'].wait(10)",
                 "qeip_path_b_probe": "g.events['b_in'].set(); g.events['b_go'].wait(10)" + chr(10)
                                      + "import qeip_path_b_neighbour_probe" + chr(10)
                                      + "VALUE = qeip_path_b_neighbour_probe.VALUE"}
        for name, body in files.items():
            (folder / f"{name}.py").write_text("import qeip_path_gate_probe as g" + chr(10) + body + chr(10), encoding="utf-8")
        (folder / "qeip_path_b_neighbour_probe.py").write_text("VALUE = 1" + chr(10), encoding="utf-8")
        (folder / "qeip_path_pipe_probe.py").write_text("VALUE = 1" + chr(10), encoding="utf-8")
        sys.modules[gate.__name__] = gate
        patch = mock.patch.object(agent_source, "SOURCE", folder)
        patch.start()
        self.addCleanup(patch.stop)

        def clean():
            for name in [*files, gate.__name__, "qeip_path_b_neighbour_probe"]:
                sys.modules.pop(name, None)
            while str(folder) in sys.path:
                sys.path.remove(str(folder))
            agent_source._FIRST.pop(str(folder), None)
            agent_source._MODULES.pop(folder / "qeip_path_pipe_probe.py", None)
        self.addCleanup(clean)
        return folder, gate.events

    def _in_thread(self, name, out, entered):
        import threading

        def run():
            try:
                out[name] = agent_source.by_name(name)
            except BaseException as exc:        # what the thread's request would have answered
                out[name] = exc
        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(entered.wait(10))
        return thread

    def test_a_thread_never_takes_the_folder_off_the_path_while_another_imports_through_it(self):
        folder, events = self._gated_folder()
        out = {}
        first = self._in_thread("qeip_path_a_probe", out, events["a_in"])
        second = self._in_thread("qeip_path_b_probe", out, events["b_in"])
        events["a_go"].set()
        first.join(10)
        events["b_go"].set()                   # now the second one imports a neighbour through the folder
        second.join(10)
        self.assertNotIsInstance(out["qeip_path_b_probe"], BaseException, out["qeip_path_b_probe"])
        self.assertEqual(out["qeip_path_b_probe"].VALUE, 1)
        self.assertEqual(sys.path.count(str(folder)), 1, "the front entry gone, the one kept last stays")
        self.assertNotEqual(sys.path[0], str(folder))

    def test_a_thread_never_takes_out_the_entry_a_pipeline_load_keeps_on_the_path(self):
        folder, events = self._gated_folder()
        out = {}
        first = self._in_thread("qeip_path_a_probe", out, events["a_in"])
        self.assertEqual(agent_source.load(folder / "qeip_path_pipe_probe.py", reload=True).VALUE, 1)
        events["a_go"].set()
        first.join(10)
        self.assertNotIsInstance(out["qeip_path_a_probe"], BaseException, out["qeip_path_a_probe"])
        self.assertIn(str(folder), sys.path, "a pipeline module that imports a neighbour when called still finds it")

    def test_the_portal_code_puts_no_folder_on_the_path_itself(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("qeip/job_outcome.py", "qeip/routes/access.py", "qeip/triage_agent.py", "qeip/frameworks.py",
                     "e2e/planner.py", "qeip/local_sync.py"):
            text = (root / name).read_text(encoding="utf-8")
            # triage_agent's one is its run as a script (the platform package beside it), never a request's
            self.assertEqual(text.count("sys.path."), 1 if name == "qeip/triage_agent.py" else 0, name)

    def test_the_pipeline_loader_is_this_one_with_reload_on_change(self):
        import tempfile
        import time
        from qeip import commands
        folder = Path(tempfile.mkdtemp())
        file = folder / "qeip_one_loader_probe.py"
        file.write_text("VALUE = 1" + chr(10), encoding="utf-8")
        first = commands.load_pipeline_module(file)
        self.assertIs(agent_source.load(file, reload=True), first)
        self.assertIs(commands.load_pipeline_module(file), first)           # unchanged file: the same module
        file.write_text("VALUE = 2" + chr(10), encoding="utf-8")
        later = time.time() + 5
        os.utime(file, (later, later))
        self.assertEqual(commands.load_pipeline_module(file).VALUE, 2)      # changed file: loaded again
        self.assertFalse(hasattr(commands, "_MODULES"))                     # no second loader in commands
        self.assertIs(commands._forget_neighbours, agent_source.forget_neighbours)
        self.assertIs(agent_source.load("process_tree", "qeip_process_tree"),
                      agent_source.load(SOURCE / "process_tree.py", "qeip_process_tree"))

    def test_the_six_places_use_it_and_none_loads_a_file_by_path_itself(self):
        self.assertIs(locks.process_tree, agent_source.load("process_tree", "qeip_process_tree"))
        self.assertIs(playwright.report_data(), agent_source.load("execution_report_data"))
        self.assertIs(secret_columns.shared(), agent_source.load("secret_values"))
        self.assertIs(config.state_home(), agent_source.load("state_home", "qeip_state_home"))
        self.assertIs(frameworks.framework_git(), agent_source.load("framework_git", "qeip_framework_git"))
        self.assertIs(frameworks.selfheal_loading(), agent_source.load("selfheal_loading", "qeip_selfheal_loading"))
        self.assertIsNotNone(frameworks.agent_module("template_check"))
        for name in ("e2e/locks.py", "e2e/playwright.py", "e2e/secret_columns.py", "qeip/config.py", "qeip/frameworks.py"):
            text = (Path(__file__).resolve().parents[1] / name).read_text(encoding="utf-8")
            self.assertNotIn("spec_from_file_location", text, name)


if __name__ == "__main__":
    unittest.main()
