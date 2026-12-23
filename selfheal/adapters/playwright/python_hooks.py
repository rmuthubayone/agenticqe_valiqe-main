"""
Playwright in Python (the sync API): selfheal wraps the Locator methods
of config playwright.actions and the expect(locator) assertions, so each
one is checked and healed before it runs (driver.py, engine.py) - with no
change to the tests. A locator inside a frame, and a call made while no
test is going (install(): start_test), run as written.

    from selfheal.adapters.playwright import python_hooks
    driver = python_hooks.install(output_dir="selfheal-output")
    driver.start_test("tests/test_shop.py", "test_buy"); ...; driver.end_test(failed, message)
    python_hooks.close()

(or the pytest plugin: pytest -p selfheal.playwright - selfheal/playwright.py)
"""

import sys
from pathlib import Path

from selfheal import config as settings
from selfheal.adapters.playwright.driver import Driver, source_of
from selfheal.adapters.playwright.python_page import Page


# ============================================================
# Configuration
# ============================================================

ORIGINAL = {}                   # Playwright's own methods: {name: function}, Locator's and LocatorAssertions'
OWN_METHODS = ("count", "wait_for", "evaluate", "click", "fill", "select_option", "press")
SKIP_FILES = ("playwright", "selfheal", "pluggy", "_pytest", "pytest")
WARN_PREFIX = "selfheal"


class State:
    driver = None
    warned = set()


def warn(message):
    print(f"[{WARN_PREFIX}] {message}", file=sys.stderr)


def warn_once(key, message):
    if key not in State.warned:
        State.warned.add(key)
        warn(message)


def call_frames(limit=40):
    """[(file, line, function)] of the test's code calling the locator, closest first."""

    found, frame = [], sys._getframe(2)
    while frame is not None and len(found) < limit:
        file = frame.f_code.co_filename
        parts = set(Path(file).parts)
        if not parts & set(SKIP_FILES) and "site-packages" not in parts:
            name = frame.f_code.co_name
            owner = frame.f_locals.get("self")
            found.append((file, frame.f_lineno, f"{type(owner).__name__}.{name}" if owner is not None else name))
        frame = frame.f_back
    return found


# ============================================================
# Wrapped calls
# ============================================================

class SelfhealError(Exception):
    """selfheal itself failed (never the step): the call runs as written."""


def watch(page):
    """The page's script errors and console errors kept on it (python_page.errors: classify's facts), once."""

    if getattr(page, "_selfheal_errors", None) is not None:
        return
    errors = page._selfheal_errors = []

    def keep(text):
        errors.append(" ".join(str(text).split())[:300])
        del errors[:-20]
    page.on("pageerror", lambda error: keep(f"{getattr(error, 'name', '') or 'Error'}: {getattr(error, 'message', error)}"))
    page.on("console", lambda message: message.type == "error" and keep(f"console: {message.text}"))


def run_step(driver, locator_impl, page, method, call_args, kwargs, run, assertion=None, negated=False):
    """The call checked and healed (driver.before), run with the selector to use (run(target_impl)), its result
    given to the engine (driver.after)."""

    try:
        frames = call_frames()
        source, line = source_of(frames, skip=SKIP_FILES + ("site-packages",))
        timeout = kwargs.get("timeout")
        watch(page)
        selfheal_page = Page(page, ORIGINAL)
        step = driver.before(selfheal_page, {
            "method": method, "selector": locator_impl._selector, "state": kwargs.get("state"),
            "assertion": assertion, "negated": negated, "timeout_s": (timeout / 1000.0) if timeout else None,
            "functions": [name for _, _, name in frames], "source": source, "line": line,
        })
        target = page.locator(step["used"])._impl_obj if step["used"] != step["value"] else locator_impl
    except Exception as error:          # selfheal never stops a run: the call runs as written
        raise SelfhealError(str(error)) from error
    if selfheal_page.fail_fast:
        kwargs["timeout"] = selfheal_page.fail_fast * 1000
    try:
        result = run(target, kwargs)
    except Exception as error:
        driver.after(step, False, " ".join(str(error).split())[:1000])
        raise
    driver.after(step, True)
    return result


def in_main_frame(locator_impl, page):
    try:
        return locator_impl._frame is page.main_frame._impl_obj
    except Exception:
        return False


def wrap_action(name, original):
    def action(self, *args, **kwargs):
        driver = State.driver
        impl = getattr(self, "_impl_obj", None)
        if driver is None or impl is None or not driver.checked(name, getattr(impl, "_selector", None)):
            return original(self, *args, **kwargs)
        try:
            page = self.page
            if not in_main_frame(impl, page):
                return original(self, *args, **kwargs)
        except Exception:
            return original(self, *args, **kwargs)
        from playwright.sync_api._generated import mapping

        def run(target, options):
            return original(mapping.from_impl(target) if target is not impl else self, *args, **options)
        try:
            return run_step(driver, impl, page, name, args, kwargs, run)
        except SelfhealError as error:
            warn_once("error", f"{type(error.__cause__).__name__}: {error.__cause__}")
            return original(self, *args, **kwargs)
    action.__selfheal__ = True
    action.__wrapped__ = original
    return action


def wrap_assertion(name, original):
    negated = name.startswith("not_")
    assertion = "to." + name[len("not_to_") if negated else len("to_"):].replace("_", ".")

    def check(self, *args, **kwargs):
        driver = State.driver
        impl = getattr(self, "_impl_obj", None)
        actual = getattr(impl, "_actual_locator", None)
        if driver is None or actual is None or not driver.checked("expect", getattr(actual, "_selector", None)):
            return original(self, *args, **kwargs)
        from playwright.sync_api._generated import mapping
        try:
            page = mapping.from_impl(actual).page
            if not in_main_frame(actual, page):
                return original(self, *args, **kwargs)
        except Exception:
            return original(self, *args, **kwargs)

        def run(target, options):
            impl._actual_locator = target
            try:
                return original(self, *args, **options)
            finally:
                impl._actual_locator = actual
        try:
            return run_step(driver, actual, page, "expect", args, kwargs, run, assertion=assertion, negated=negated)
        except SelfhealError as error:
            warn_once("error", f"{type(error.__cause__).__name__}: {error.__cause__}")
            return original(self, *args, **kwargs)
    check.__selfheal__ = True
    check.__wrapped__ = original
    return check


def patch():
    """Wraps Playwright's sync Locator methods and LocatorAssertions once."""

    from playwright.sync_api import Locator, LocatorAssertions

    if ORIGINAL:
        return
    for name in OWN_METHODS:
        ORIGINAL[name] = getattr(Locator, name)
    actions = (settings.DEFAULTS["playwright"]["actions"] if State.driver is None
               else State.driver.actions)
    for name in actions:
        method = getattr(Locator, name, None)
        if callable(method) and not getattr(method, "__selfheal__", False):
            ORIGINAL.setdefault(name, method)
            setattr(Locator, name, wrap_action(name, method))
    for name in dir(LocatorAssertions):
        if name.startswith(("to_", "not_to_")):
            method = getattr(LocatorAssertions, name)
            if callable(method) and not getattr(method, "__selfheal__", False):
                ORIGINAL[f"expect.{name}"] = method
                setattr(LocatorAssertions, name, wrap_assertion(name, method))


def unpatch():
    from playwright.sync_api import Locator, LocatorAssertions

    for name, method in list(ORIGINAL.items()):
        owner, _, attribute = name.rpartition(".")
        target = LocatorAssertions if owner == "expect" else Locator
        if getattr(getattr(target, attribute, None), "__selfheal__", False):
            setattr(target, attribute, method)
    ORIGINAL.clear()


# ============================================================
# The run
# ============================================================

def install(config=None, output_dir="selfheal-output", mode=None, root=None, archive=True):
    """selfheal on for this process: Playwright wrapped, a run started (records in output_dir). Returns the driver."""

    loaded = config if isinstance(config, dict) else settings.load(config)
    settings.apply_state_dir(loaded)          # SELFHEAL_STATE_DIR also for a config given ready-made
    if mode:
        loaded["mode"] = mode
    settings.validate(loaded)
    State.driver = Driver(loaded, output_dir, adapter="playwright-py", warn=warn, console=warn, archive=archive,
                          root=root)
    patch()
    return State.driver


def close(write_report=True):
    driver, State.driver = State.driver, None
    if driver is not None:
        driver.close(write_report=write_report)
    unpatch()
