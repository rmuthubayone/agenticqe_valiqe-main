"""One shared stop for a process tree and one start-time read (BUG-129, DEC-15): the build helper, the job runner
and the scenario runner all use agent/src/process_tree.py. A real child tree is ended; the signals and the
Windows calls are checked with stand-ins so the test runs on any system.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest agent.tests.test_kill_tree -v
"""

import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for folder in (HERE.parent / "src", HERE.parent / "intelligence"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import build_common  # noqa: E402
import process_tree  # noqa: E402
from e2e import groups as scenario_groups  # noqa: E402
from e2e import runner as scenario_runner  # noqa: E402
from qeip import jobs  # noqa: E402

KILL = getattr(signal, "SIGKILL", 9)
TERM = getattr(signal, "SIGTERM", 15)


class Stubborn:
    """A process that ignores TERM: wait() times out until it is killed."""
    pid = 4242

    def wait(self, timeout=None):
        raise subprocess.TimeoutExpired("x", timeout)

    def kill(self):
        pass


def alive(pid):
    if os.name == "nt":
        return process_tree._windows_alive(pid)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class SharedCopies(unittest.TestCase):
    def test_the_three_callers_use_one_function(self):
        self.assertIs(build_common.kill_tree, process_tree.kill_tree)
        self.assertEqual(scenario_runner.kill_tree.__code__, process_tree.kill_tree.__code__)
        self.assertEqual(jobs._kill_tree.__code__, process_tree.kill_pid.__code__)
        self.assertEqual(jobs._process_started.__code__, process_tree.process_started.__code__)


class Signals(unittest.TestCase):
    def sent(self, call):
        sent = []
        with mock.patch.object(process_tree, "_is_windows", lambda: False), \
                mock.patch.object(process_tree, "KILL_GRACE_SECONDS", 0.05), \
                mock.patch.object(signal, "SIGKILL", KILL, create=True), \
                mock.patch.object(signal, "SIGTERM", TERM, create=True), \
                mock.patch("os.getpgid", lambda pid: pid, create=True), mock.patch("os.getpgrp", lambda: -1, create=True), \
                mock.patch("os.killpg", lambda g, s: sent.append(s), create=True):
            call()
        return [s for s in sent if s]       # signal 0 only asks whether the group is still there

    def test_a_process_that_ignores_term_is_killed(self):
        self.assertEqual(self.sent(lambda: process_tree.kill_tree(Stubborn())), [TERM, KILL])

    def test_by_process_id_the_same_order(self):
        self.assertEqual(self.sent(lambda: process_tree.kill_pid(4242, grace=0.05)), [TERM, KILL])

    def test_a_group_that_ends_on_term_is_not_killed(self):
        sent = []

        def gone(g, s):
            sent.append(s)
            if s == 0:
                raise ProcessLookupError
        with mock.patch.object(process_tree, "_is_windows", lambda: False), \
                mock.patch.object(signal, "SIGKILL", KILL, create=True), \
                mock.patch.object(signal, "SIGTERM", TERM, create=True), \
                mock.patch("os.getpgid", lambda p: p, create=True), mock.patch("os.getpgrp", lambda: -1, create=True), \
                mock.patch("os.killpg", gone, create=True):
            process_tree.kill_pid(1)
        self.assertEqual([s for s in sent if s], [TERM])


class OwnGroup(unittest.TestCase):
    def test_a_pid_in_the_callers_own_group_is_signalled_alone(self):
        group, single = [], []
        with mock.patch.object(process_tree, "_is_windows", lambda: False),                 mock.patch.object(signal, "SIGKILL", KILL, create=True),                 mock.patch.object(signal, "SIGTERM", TERM, create=True),                 mock.patch("os.getpgid", lambda p: 77, create=True), mock.patch("os.getpgrp", lambda: 77, create=True),                 mock.patch("os.killpg", lambda g, s: group.append(s), create=True),                 mock.patch("os.kill", lambda p, s: single.append((p, s))):
            process_tree.kill_pid(4242, grace=0.05)
        self.assertEqual(group, [], "never the group the caller is in")
        self.assertEqual([s for p, s in single if s], [TERM, KILL])
        self.assertTrue(all(p == 4242 for p, _ in single))


class WindowsCalls(unittest.TestCase):
    def test_polite_then_forced(self):
        calls = []

        def taskkill(pid, force):
            calls.append(force)
            return 0
        with mock.patch.object(process_tree, "_is_windows", lambda: True), \
                mock.patch.object(process_tree, "_taskkill", taskkill), \
                mock.patch.object(process_tree, "_windows_alive", lambda pid: True):
            process_tree.kill_pid(4242, grace=0.2)
        self.assertEqual(calls, [False, True])

    def test_a_tree_that_ended_politely_is_not_forced(self):
        calls = []
        with mock.patch.object(process_tree, "_is_windows", lambda: True), \
                mock.patch.object(process_tree, "_taskkill", lambda pid, force: calls.append(force) or 0), \
                mock.patch.object(process_tree, "_windows_alive", lambda pid: False):
            process_tree.kill_pid(4242, grace=0.2)
        self.assertEqual(calls, [False])


class RealProcesses(unittest.TestCase):
    def test_a_real_child_tree_ends(self):
        code = ("import subprocess,sys,time;"
                "c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
                "print(c.pid,flush=True);time.sleep(60)")
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True,
                                **scenario_groups.new_group())
        child = int(proc.stdout.readline())
        self.assertTrue(alive(child))
        process_tree.kill_tree(proc, grace=1)
        for _ in range(50):
            if not alive(child):
                break
            time.sleep(0.1)
        self.assertFalse(alive(child))
        self.assertIsNotNone(proc.poll())
        proc.stdout.close()

    def test_the_start_time_of_a_live_process(self):
        before = time.time()
        proc = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"])
        try:
            started = process_tree.process_started(proc.pid)
            self.assertIsNotNone(started)
            self.assertLess(abs(started - before), 30)
            self.assertLessEqual(started, time.time() + 2)
            self.assertEqual(process_tree.process_started(proc.pid), started)    # stable
        finally:
            proc.kill()
            proc.wait()
        self.assertIsNone(process_tree.process_started(0))

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_windows_start_time_spawns_nothing(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"])
        try:
            with mock.patch.object(subprocess, "run", side_effect=AssertionError("spawned")):
                self.assertIsNotNone(process_tree.process_started(proc.pid))
        finally:
            proc.kill()
            proc.wait()

    def test_a_failing_ctypes_read_falls_back(self):
        with mock.patch.object(process_tree, "_is_windows", lambda: True), \
                mock.patch.object(process_tree, "_windows_started", side_effect=OSError), \
                mock.patch.object(process_tree, "_windows_started_powershell", lambda pid: 123.0):
            self.assertEqual(process_tree.process_started(5), 123.0)


if __name__ == "__main__":
    unittest.main()
