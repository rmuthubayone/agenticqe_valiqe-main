"""
TST-16: a slow test names itself, and a test far over its time fails loudly instead of stretching the run.

Installed once per process (helpers imports it; so does test_0_timing, which discovery imports first, so a full run
covers the modules that do not use helpers). Every test's own time (setUp, the test, tearDown) is measured:
  - at QEIP_TEST_SLOW_S seconds or more (default 60) a line "SLOW TEST <id>: <n>s" goes to the real stderr, and to
    the file QEIP_TEST_DURATIONS names when set (one line per slow test, appended);
  - at QEIP_TEST_LIMIT_S seconds or more (default 1800; 0 switches it off) the test also fails with its time, so a
    run that crawls says which test did it.
"""

import os
import sys
import time
import unittest

DEFAULT_SLOW_S = 60.0
DEFAULT_LIMIT_S = 1800.0


def _seconds(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def check(test, took, result, out=None):
    """Report one finished test's time; returns "limit", "slow" or None."""
    slow, limit = _seconds("QEIP_TEST_SLOW_S", DEFAULT_SLOW_S), _seconds("QEIP_TEST_LIMIT_S", DEFAULT_LIMIT_S)
    if took < slow and not (limit and took >= limit):
        return None
    line = f"SLOW TEST {test.id()}: {took:.0f}s"
    print(line, file=out or sys.__stderr__, flush=True)
    durations = os.environ.get("QEIP_TEST_DURATIONS")
    if durations:
        try:
            with open(durations, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
    if limit and took >= limit and result is not None:
        error = AssertionError(f"{test.id()} took {took:.0f}s, over the {limit:.0f}s limit (QEIP_TEST_LIMIT_S): "
                               "something it runs is waiting")
        result.addFailure(test, (AssertionError, error, None))
        return "limit"
    return "slow"


def install():
    """Time every TestCase in this process (once)."""
    if getattr(unittest.TestCase.run, "_qeip_timed", False):
        return
    plain = unittest.TestCase.run

    def run(self, result=None):
        start = time.monotonic()
        try:
            return plain(self, result)
        finally:
            check(self, time.monotonic() - start, result)
    run._qeip_timed = True
    unittest.TestCase.run = run


install()
