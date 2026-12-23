"""
Selenium in Python: selfheal wraps WebDriver.find_element and
WebDriverWait.until / until_not, so each element a test finds is checked
and healed before it is looked for (engine.py; the Playwright adapters'
driver.py turns a call into the engine's step) - with no change to the
tests.

    driver.find_element(By.ID, "pay")
        one step: "id:pay" for the engine (page.of_by); healed, the
        element is found with the healed locator (page.to_by)
    WebDriverWait(driver, 10).until(EC.element_to_be_clickable((By.ID, "pay")))
        each find of the condition is one step, checked once per wait,
        with the wait's timeout; a condition that expects no element
        (invisibility_of_element_located, staleness_of, none_of) and
        until_not: left as written
    a find that fails
        recorded when the test fails with it - not a find the test
        catches itself (try / except NoSuchElementException) and passes
    driver.switch_to.frame("pay")
        the finds after it run in the frame (the driver is in it): healed
        there, their records naming the frame ("pay"; frames in frames
        with " >>> " between them) until default_content, or a page loaded

Left as written: find_elements (an empty list may be what the test
expects), a WebElement's own find_element (a search inside an element),
RelativeBy and custom finders, selenium's own finds (switch_to.frame
looking for a frame's name), and a find made while no test is going.

    from selfheal.adapters.selenium_py import hooks
    hooks.install(output_dir="selfheal-output")
    hooks.start_test("tests/test_shop.py", "test_buy"); ...; hooks.end_test(failed, message)
    hooks.close()

(or the pytest plugin: pytest -p selfheal.selenium - selfheal/selenium.py)
"""

import re
import sys
from pathlib import Path

from selfheal import config as settings
from selfheal.adapters.playwright.driver import Driver, source_of
from selfheal.adapters.selenium_py.page import DriverPage, of_by, to_by


# ============================================================
# Configuration
# ============================================================

ORIGINAL = {}                   # selenium's own methods: {name: function}
ABSENT = "absent"               # a find that may expect no element (the call's "state")
# A wait's condition that expects no element: selenium's expected_conditions by name.
ABSENT_CONDITION = re.compile(r"\b(invisibility_of|staleness_of|none_of)")
# A test's failure that is the failed find's (its message), not an assertion after a find the test caught.
FIND_FAILED = re.compile(r"NoSuchElementException|TimeoutException|no such element", re.I)
SKIP_MODULES = ("selenium", "selfheal", "pluggy", "_pytest", "pytest", "unittest")
WARN_PREFIX = "selfheal"


class State:
    driver = None
    waits = []                  # the WebDriverWait calls going on, innermost last
    failed = None               # the step of the last find that failed (recorded if the test fails with it)
    frames = {}                 # a WebDriver session id -> the frames switch_to.frame entered, outermost first
    warned = set()


def warn(message):
    print(f"[{WARN_PREFIX}] {message}", file=sys.stderr)


def warn_once(key, message):
    if key not in State.warned:
        State.warned.add(key)
        warn(message)


def skipped(frame):
    name = str(frame.f_globals.get("__name__") or "")
    return name.split(".")[0] in SKIP_MODULES or "site-packages" in Path(frame.f_code.co_filename).parts


def call_frames(limit=40):
    """[(file, line, function)] of the test's code calling find_element, closest first."""

    found, frame = [], sys._getframe(2)
    while frame is not None and len(found) < limit:
        if not skipped(frame):
            owner = frame.f_locals.get("self")
            name = frame.f_code.co_name
            found.append((frame.f_code.co_filename, frame.f_lineno,
                          f"{type(owner).__name__}.{name}" if owner is not None else name))
        frame = frame.f_back
    return found


def selenium_caller():
    """True when selenium itself calls find_element (switch_to.frame ...), not the test or a wait's condition."""

    name = str(sys._getframe(2).f_globals.get("__name__") or "")
    return name.startswith("selenium.") and not name.startswith("selenium.webdriver.support.")


# ============================================================
# The driver
# ============================================================

class SeleniumDriver(Driver):
    """The Playwright adapters' driver (driver.py), for Selenium's finds."""

    def absent(self, method, state=None, assertion=None, negated=False):
        return state == ABSENT

    def prepare(self, step):
        """When a step is healed: the name its By locator is written under in the code (CHECKOUT = (By.ID,
        "checkout")) is evidence of what the element is."""

        super().prepare(step)
        if not step.get("variable"):
            from selfheal.editors.selenium_locator import name_of
            step["variable"] = name_of(step["value"], self.root, self.config)


# ============================================================
# Wrapped calls
# ============================================================

def frame_of(web_driver, page):
    """The frame the driver is in (what switch_to.frame was given), or None in the page itself."""

    entered = State.frames.get(getattr(web_driver, "session_id", None))
    if entered and page.top():
        entered.clear()                     # a page loaded, or another window: out of the frame
    return " >>> ".join(entered or []) or None


def check(driver, web_driver, selector, wait):
    """The find's step, checked and healed (driver.before), and its page."""

    frames = call_frames()
    source, line = source_of(frames, skip=())          # the frames are the test's code already
    page = DriverPage(web_driver, ORIGINAL, strategy=to_by(selector)[0])
    step = driver.before(page, {
        "method": "find_element", "selector": selector, "state": ABSENT if wait and wait["absent"] else None,
        "timeout_s": wait["timeout"] if wait else None, "functions": [name for _, _, name in frames],
        "source": source, "line": line, "frame": frame_of(web_driver, page),
    })
    return {"step": step, "page": page, "ok": False}


def find(original, web_driver, entry, wait):
    """The find run with the locator to use; its result given to the engine (a failure: at the test's end)."""

    step, page = entry["step"], entry["page"]
    by, value = to_by(step["used"])
    fast = page.fail_fast is not None and page.implicit_wait() > page.fail_fast
    if fast:
        web_driver.implicitly_wait(page.fail_fast)
    try:
        result = original(web_driver, by, value)
    except Exception:
        entry["ok"] = False
        if wait is None:
            State.failed = step
        raise
    finally:
        if fast:
            web_driver.implicitly_wait(page.implicit)
    entry["ok"] = True
    if wait is None:
        passed(step)
    return result


def passed(step):
    """The step's element was found: learned (engine.after); selfheal's own failure never reaches the test."""

    try:
        State.driver.after(step, True)
    except Exception as error:
        warn_once("error", f"{type(error).__name__}: {error}")


def wrap_find(original):
    def find_element(self, by="id", value=None):
        driver = State.driver
        selector = of_by(by, value)
        if driver is None or driver.current is None or driver.mode == "off" or selector is None \
                or selenium_caller():
            return original(self, by, value)
        wait = State.waits[-1] if State.waits else None
        entry = wait["steps"].get(selector) if wait is not None else None
        if entry is None:
            try:
                entry = check(driver, self, selector, wait)
            except Exception as error:          # selfheal never stops a run: the find runs as written
                warn_once("error", f"{type(error).__name__}: {error}")
                return original(self, by, value)
            if wait is not None:
                wait["steps"][selector] = entry     # checked once per wait: the next polls use what it found
        return find(original, self, entry, wait)
    find_element.__selfheal__ = True
    find_element.__wrapped__ = original
    return find_element


def condition_name(method):
    return str(getattr(method, "__qualname__", "") or type(method).__name__)


def wrap_until(original, negated):
    def until(self, method, message=""):
        if State.driver is None or State.driver.current is None:
            return original(self, method, message)
        wait = {"timeout": float(getattr(self, "_timeout", 0) or 0), "steps": {},
                "absent": negated or bool(ABSENT_CONDITION.search(condition_name(method)))}
        State.waits.append(wait)
        try:
            result = original(self, method, message)
        except Exception:
            State.waits.remove(wait)
            settle(wait, False)
            raise
        State.waits.remove(wait)
        settle(wait, True)
        return result
    until.__selfheal__ = True
    until.__wrapped__ = original
    return until


def settle(wait, ended):
    """A wait's end (ended: it got what it waited for): each step whose element was found passed; one that never
    was failed, when the wait did."""

    for entry in wait["steps"].values():
        if entry["ok"]:
            passed(entry["step"])
        elif not ended:
            State.failed = entry["step"]


def frame_name(reference):
    """What names a frame switch_to.frame was given: its name or id, its number, an element's name or id."""

    if isinstance(reference, str):
        return reference
    if isinstance(reference, int):
        return f"frame {reference}"
    try:
        return reference.get_attribute("name") or reference.get_attribute("id") or "iframe"
    except Exception:
        return "iframe"


def wrap_switch(original, name):
    """switch_to.frame / parent_frame / default_content: the frames the driver is in, kept for the records."""

    def switch(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        try:
            entered = State.frames.setdefault(self._driver.session_id, [])
            if name == "frame":
                entered.append(frame_name(args[0] if args else kwargs.get("frame_reference")))
            elif name == "parent_frame":
                del entered[-1:]
            else:
                entered.clear()
        except Exception:
            pass
        return result
    switch.__selfheal__ = True
    switch.__wrapped__ = original
    return switch


def targets():
    """[(owner class, method name)] of what selfheal wraps."""

    from selenium.webdriver.remote.switch_to import SwitchTo
    from selenium.webdriver.remote.webdriver import WebDriver
    from selenium.webdriver.support.wait import WebDriverWait

    return [(WebDriver, "find_element"), (WebDriverWait, "until"), (WebDriverWait, "until_not"),
            (SwitchTo, "frame"), (SwitchTo, "parent_frame"), (SwitchTo, "default_content")]


def patch():
    """Wraps WebDriver.find_element, WebDriverWait.until / until_not and SwitchTo's frame calls once."""

    from selenium.webdriver.remote.webdriver import WebDriver

    if ORIGINAL:
        return
    ORIGINAL["find_elements"] = WebDriver.find_elements
    for owner, name in targets():
        ORIGINAL[name] = getattr(owner, name)
        if name == "find_element":
            wrapped = wrap_find(ORIGINAL[name])
        elif name.startswith("until"):
            wrapped = wrap_until(ORIGINAL[name], negated=name == "until_not")
        else:
            wrapped = wrap_switch(ORIGINAL[name], name)
        setattr(owner, name, wrapped)


def unpatch():
    for owner, name in targets():
        if getattr(getattr(owner, name, None), "__selfheal__", False):
            setattr(owner, name, ORIGINAL[name])
    ORIGINAL.clear()


# ============================================================
# The run
# ============================================================

def install(config=None, output_dir="selfheal-output", mode=None, root=None, archive=True):
    """selfheal on for this process: Selenium wrapped, a run started (records in output_dir). Returns the driver."""

    loaded = config if isinstance(config, dict) else settings.load(config)
    settings.apply_state_dir(loaded)          # SELFHEAL_STATE_DIR also for a config given ready-made
    if mode:
        loaded["mode"] = mode
    settings.validate(loaded)
    State.driver = SeleniumDriver(loaded, output_dir, adapter="selenium-py", warn=warn, console=warn,
                                  archive=archive, root=root)
    patch()
    return State.driver


def start_test(suite, test, source=None, attempt=None):
    State.failed = None
    State.waits = []
    if State.driver is not None:
        State.driver.start_test(suite, test, source, attempt)


def end_test(failed, message):
    """The test's end: a find that failed recorded first when the test failed with it. Returns the engine's
    counts ({"heals", "notes" ...}), or None."""

    driver, step = State.driver, State.failed
    State.failed = None
    if driver is None or driver.current is None:
        return None
    if failed and step is not None and FIND_FAILED.search(message or ""):
        driver.after(step, False, message)
    return driver.end_test(failed, message)


def close(write_report=True):
    driver, State.driver = State.driver, None
    if driver is not None:
        driver.close(write_report=write_report)
    if ORIGINAL:
        unpatch()
