"""
TST-16: every test of a run is timed (timing.py). Named test_0_ so discovery imports it first: the timer is in place
before any module's tests run, also for the modules that do not import helpers.

Run (agent/intelligence/tests):
    python -m unittest test_0_timing -v
"""

import io
import os
import unittest
from unittest import mock

import timing


class Probe(unittest.TestCase):
    def test_nothing(self):
        pass


class TimingTests(unittest.TestCase):
    def setUp(self):
        # the probe never writes to the real durations file a run names in QEIP_TEST_DURATIONS
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.probe_file = os.path.join(self._tmp.name, "probe_durations.txt")

    def check(self, took, **env):
        result, out = unittest.TestResult(), io.StringIO()
        env = {"QEIP_TEST_DURATIONS": self.probe_file, **env}
        with mock.patch.dict(os.environ, {k: str(v) for k, v in env.items()}):
            verdict = timing.check(Probe("test_nothing"), took, result, out)
        return verdict, out.getvalue(), result

    def test_probe_lines_never_reach_the_real_durations_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            real = os.path.join(tmp, "real.txt")
            with mock.patch.dict(os.environ, {"QEIP_TEST_DURATIONS": real}):
                self.check(1000.0, QEIP_TEST_SLOW_S=60, QEIP_TEST_LIMIT_S=900)
                self.assertEqual(os.environ["QEIP_TEST_DURATIONS"], real)
            self.assertFalse(os.path.exists(real))

    def test_a_quick_test_says_nothing(self):
        verdict, out, result = self.check(1.0, QEIP_TEST_SLOW_S=60)
        self.assertEqual((verdict, out, result.failures), (None, "", []))

    def test_a_slow_test_names_itself_and_still_passes(self):
        verdict, out, result = self.check(75.0, QEIP_TEST_SLOW_S=60, QEIP_TEST_LIMIT_S=900)
        self.assertEqual(verdict, "slow")
        self.assertIn("SLOW TEST", out)
        self.assertIn("Probe.test_nothing: 75s", out)
        self.assertEqual(result.failures, [])

    def test_a_test_over_the_limit_fails_with_its_time(self):
        verdict, out, result = self.check(1000.0, QEIP_TEST_SLOW_S=60, QEIP_TEST_LIMIT_S=900)
        self.assertEqual(verdict, "limit")
        self.assertEqual(len(result.failures), 1)
        self.assertIn("over the 900s limit", result.failures[0][1])
        self.assertEqual(self.check(1000.0, QEIP_TEST_LIMIT_S=0)[2].failures, [], "0 switches the limit off")

    def test_slow_tests_are_listed_in_the_durations_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "durations.txt")
            self.check(80.0, QEIP_TEST_SLOW_S=60, QEIP_TEST_DURATIONS=path)
            self.check(2.0, QEIP_TEST_SLOW_S=60, QEIP_TEST_DURATIONS=path)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read().count("SLOW TEST"), 1)

    def test_every_test_case_in_the_process_is_timed(self):
        self.assertTrue(getattr(unittest.TestCase.run, "_qeip_timed", False))
        seen = []
        with mock.patch.object(timing, "check", lambda test, took, result, out=None: seen.append(test.id())):
            Probe("test_nothing").run(unittest.TestResult())
        self.assertEqual(seen, [Probe("test_nothing").id()])


if __name__ == "__main__":
    unittest.main()
