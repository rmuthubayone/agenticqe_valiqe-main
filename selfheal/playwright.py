"""
selfheal for Playwright in Python: a pytest plugin, and install() for a
script that is not run by pytest.

    pytest -p selfheal.playwright tests/
    pytest -p selfheal.playwright --selfheal-config selfheal.json --selfheal-mode report tests/
    (or in conftest.py: pytest_plugins = ["selfheal.playwright"])

Each test's locator actions and expect(locator) assertions are checked and
healed before they run (selfheal/adapters/playwright). The run's records
and report go to --selfheal-output (default selfheal-output, in the folder
the run starts in); review them with python -m selfheal review <it>.

A script:
    from selfheal.playwright import install, close
    driver = install(); driver.start_test("checkout.py", "buy a boot")
    ...  (the script's Playwright code)
    driver.end_test(failed=False, message=""); close()
"""

from selfheal.adapters.playwright.python_hooks import State, close, install  # noqa: F401


def pytest_addoption(parser):
    group = parser.getgroup("selfheal")
    group.addoption("--selfheal-config", default=None, help="selfheal's settings file (default: selfheal.json)")
    group.addoption("--selfheal-mode", default=None, help="off, learn, report or heal (default: the settings')")
    group.addoption("--selfheal-output", default="selfheal-output",
                    help="where the run's records and report go (default: selfheal-output)")


def pytest_configure(config):
    if hasattr(config, "workerinput"):          # pytest-xdist: each worker keeps its own records, no archive
        install(config.getoption("--selfheal-config"), config.getoption("--selfheal-output"),
                config.getoption("--selfheal-mode"), archive=False)
        config._selfheal_report = False
        return
    install(config.getoption("--selfheal-config"), config.getoption("--selfheal-output"),
            config.getoption("--selfheal-mode"))
    config._selfheal_report = True


def pytest_runtest_setup(item):
    if State.driver is not None:
        # pytest-rerunfailures counts its own retries: selfheal records the attempt, never adds one.
        State.driver.start_test(str(item.path), item.nodeid, str(item.path),
                                getattr(item, "execution_count", None))


try:
    import pytest
    _wrapper = pytest.hookimpl(hookwrapper=True)
    _optional = pytest.hookimpl(optionalhook=True)      # a plugin's hook (pytest-bdd): fine when it is not there
except ImportError:                             # a script with no pytest: install() / close() only
    def _wrapper(function):
        return function
    _optional = _wrapper


@_wrapper
def pytest_runtest_makereport(item, call):
    """The test's end given to the engine; what selfheal did or found kept as the test's properties ("selfheal":
    JUnit XML's <properties>, pytest-html's)."""

    outcome = yield
    try:
        end_of(item, outcome.get_result())
    except Exception as error:                  # selfheal never fails a test
        from selfheal.adapters.playwright.python_hooks import warn_once
        warn_once("makereport", f"{type(error).__name__}: {error}")


def end_of(item, report):
    driver = State.driver
    if driver is None or driver.current is None:
        return
    if report.when == "call" or (report.when == "setup" and report.failed):
        message = str(report.longrepr)[-2000:] if report.failed else ""
        counts = driver.end_test(report.failed, message)
        for note in (counts or {}).get("notes") or []:
            item.user_properties.append(("selfheal", note))


def gherkin_of(keyword, text, feature, line):
    return {"text": f"{str(keyword or '').strip()} {text}".strip(), "keyword": str(keyword or "").strip(),
            "feature": str(feature) if feature else None, "line": line}


@_optional
def pytest_bdd_before_step(request, feature, scenario, step, step_func):
    """pytest-bdd: the Gherkin step running now - its words are evidence of the element (SH-13)."""

    if State.driver is not None:
        State.driver.engine.gherkin = gherkin_of(getattr(step, "keyword", ""), getattr(step, "name", ""),
                                                 getattr(feature, "filename", None), getattr(step, "line_number", None))


@_optional
def pytest_bdd_after_step(request, feature, scenario, step, step_func, step_func_args):
    if State.driver is not None:
        State.driver.engine.gherkin = None


@_optional
def pytest_bdd_step_error(request, feature, scenario, step, step_func, step_func_args, exception):
    if State.driver is not None:
        State.driver.engine.gherkin = None


def pytest_unconfigure(config):
    close(write_report=getattr(config, "_selfheal_report", True))
