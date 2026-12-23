"""
selfheal for Selenium in Python (no Robot): a pytest plugin, a unittest
runner, and install() for a script run by neither.

    pytest -p selfheal.selenium tests/
    pytest -p selfheal.selenium --selfheal-config selfheal.json --selfheal-mode report tests/
    (or in conftest.py: pytest_plugins = ["selfheal.selenium"]; unittest suites run by pytest too)

    python -m selfheal.selenium discover -s tests        (unittest's own arguments; settings from
                                                          SELFHEAL_CONFIG, SELFHEAL_OUTPUT, SELFHEAL_MODE)

Each element a test finds (driver.find_element, a WebDriverWait's
condition) is checked and healed before it is looked for
(selfheal/adapters/selenium_py). The run's records and report go to
--selfheal-output (default selfheal-output, in the folder the run starts
in); review them with python -m selfheal review <it>. One selfheal plugin
per run: not this one and selfheal.playwright together.

A script:
    from selfheal.selenium import install, start_test, end_test, close
    install(); start_test("checkout.py", "buy a boot")
    ...  (the script's Selenium code)
    end_test(failed=False, message=""); close()
"""

import inspect
import os
import sys
import unittest

from selfheal.adapters.selenium_py.hooks import State, close, end_test, install, start_test, warn_once  # noqa: F401


# ============================================================
# pytest
# ============================================================

def pytest_addoption(parser):
    group = parser.getgroup("selfheal")
    group.addoption("--selfheal-config", default=None, help="selfheal's settings file (default: selfheal.json)")
    group.addoption("--selfheal-mode", default=None, help="off, learn, report or heal (default: the settings')")
    group.addoption("--selfheal-output", default="selfheal-output",
                    help="where the run's records and report go (default: selfheal-output)")


def pytest_configure(config):
    worker = hasattr(config, "workerinput")         # pytest-xdist: each worker keeps its own records, no archive
    install(config.getoption("--selfheal-config"), config.getoption("--selfheal-output"),
            config.getoption("--selfheal-mode"), archive=not worker)
    config._selfheal_report = not worker


def pytest_runtest_setup(item):
    # pytest-rerunfailures counts its own retries: selfheal records the attempt, never adds one.
    start_test(str(item.path), item.nodeid, str(item.path), getattr(item, "execution_count", None))


try:
    import pytest
    _wrapper = pytest.hookimpl(hookwrapper=True)
except ImportError:                                 # unittest or a script with no pytest
    def _wrapper(function):
        return function


@_wrapper
def pytest_runtest_makereport(item, call):
    """The test's end given to the engine (before its fixtures close the browser); what selfheal did or found kept
    as the test's properties ("selfheal": JUnit XML's <properties>, pytest-html's)."""

    outcome = yield
    try:
        report = outcome.get_result()
        if report.when == "call" or (report.when == "setup" and report.failed):
            counts = end_test(report.failed, str(report.longrepr)[-2000:] if report.failed else "")
            for note in (counts or {}).get("notes") or []:
                item.user_properties.append(("selfheal", note))
    except Exception as error:                      # selfheal never fails a test
        warn_once("makereport", f"{type(error).__name__}: {error}")


def pytest_unconfigure(config):
    close(write_report=getattr(config, "_selfheal_report", True))


# ============================================================
# unittest
# ============================================================

class Result(unittest.TextTestResult):
    """unittest's result, each test given to the engine: its start, and its end with how it went (a failure is
    reported before tearDown closes the browser)."""

    def startTest(self, test):
        super().startTest(test)
        try:
            source = inspect.getsourcefile(type(test))
        except TypeError:
            source = None
        start_test(source or type(test).__module__, test.id(), source)
        self.ended = False

    def end(self, failed, message=""):
        if not getattr(self, "ended", True):
            self.ended = True
            try:
                end_test(failed, message[-2000:])
            except Exception as error:
                warn_once("result", f"{type(error).__name__}: {error}")

    def addError(self, test, err):
        super().addError(test, err)
        self.end(True, self._exc_info_to_string(err, test))

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.end(True, self._exc_info_to_string(err, test))

    def stopTest(self, test):
        self.end(False)
        super().stopTest(test)


def main(argv=None):
    """unittest's command line with selfheal on (python -m selfheal.selenium discover -s tests)."""

    install(os.environ.get("SELFHEAL_CONFIG"), os.environ.get("SELFHEAL_OUTPUT") or "selfheal-output",
            os.environ.get("SELFHEAL_MODE"))
    try:
        program = unittest.main(module=None, argv=["python -m selfheal.selenium"] + list(argv or sys.argv[1:]),
                                testRunner=unittest.TextTestRunner(resultclass=Result), exit=False)
    finally:
        close()
    return 0 if program.result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
