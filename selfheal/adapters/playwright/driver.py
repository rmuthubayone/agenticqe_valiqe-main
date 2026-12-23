"""
The Playwright driver: selfheal's engine for a test framework where each
step is a locator's action - Playwright in Python (python_hooks.py, in
the test's own process) and in TypeScript / JavaScript (remote.py: the
JavaScript side sends each action over a pipe). It turns an action into
the engine's step:

    suite, test     the spec file, the test's title path
    id              "<n>:<method>" - the n-th checked action of the test
                    (stable while the flow is the same: a baseline is kept by it)
    keyword         the method (click, fill, expect: to.have.text ...)
    keywords        the functions the call came through, closest first
                    (fillSignInForm, LoginPage.signIn ...); naming: the
                    closest one that is not a plain action: evidence
    variable        the name the selector is written under in the project's
                    files ({"signInButton": {"primary": ...}}, a constant),
                    looked up when a step is healed (selfheal.locators): evidence
    source, line    where the call is (the stack's first frame of the test code)
    kind            what the action acts on (config playwright.actions)
    absence         a wait for hidden / detached, an assertion that may expect
                    no element (config playwright.absence_*): left as written

Usage:
    driver = Driver(config, output_dir, adapter="playwright-ts", warn=..., console=...)
    driver.start_test(suite, test, source); step = driver.before(page, call); ... driver.after(step, ok, message)
    driver.end_test(failed, message); driver.close()
"""

import re
from pathlib import Path

from selfheal.engine import Engine
from selfheal.selectors import words


# ============================================================
# Configuration
# ============================================================

# A function the call passes through that only performs an action (a wrapper): not what names the element.
PLAIN = {"click", "fill", "type", "press", "check", "uncheck", "hover", "focus", "tap", "select", "clear", "locate",
         "locator", "get", "set", "wait", "for", "expect", "should", "be", "as", "user", "do", "run", "act", "element",
         "text", "value", "visible", "contain", "option", "options", "by", "with", "to", "have", "is", "anonymous",
         "async", "object", "fn", "call", "step", "test", "it", "raw", "find", "base", "page", "on", "in", "the"}
TEST_FUNCTION = re.compile(r"^test(?:_|[A-Z]|$)")


def naming_of(functions):
    """The closest function whose name says more than an action (fillSignInForm, not fill / clickAsUser)."""

    for name in functions or []:
        last = str(name).split(".")[-1]
        if TEST_FUNCTION.match(last):
            break                           # the test itself (pytest's test_...): its name is the flow, not the element
        if any(word not in PLAIN and len(word) > 1 for word in words(last)):
            return last
    return None


# ============================================================
# Driver
# ============================================================

class Driver:
    def __init__(self, config, output_dir, adapter="playwright", warn=None, console=None, archive=True, root=None):
        self.config = config
        self.adapter = adapter
        self.settings = config.get("playwright") or {}
        self.actions = self.settings.get("actions") or {}
        self.absence_states = {s.lower() for s in self.settings.get("absence_states") or []}
        self.absence_assertions = {s.lower() for s in self.settings.get("absence_assertions") or []}
        self.root = Path(root or ".").resolve()
        self.engine = Engine(config, adapter=adapter, warn=warn, console=console, any_page=lambda: self.last_page,
                             prepare_heal=self.prepare, root=self.root)
        self.engine.open(output_dir, archive=archive)
        self.last_page = None
        self.current = None
        self.count = 0

    @property
    def mode(self):
        return self.engine.mode

    # -------------------------------------------------------- tests

    def start_test(self, suite, test, source=None, attempt=None):
        """A test begins (its steps are numbered from 1). The same test again (a retry) starts over."""

        self.current = (suite, test)
        self.count = 0
        self.engine.start_test(suite, test, source, attempt)

    def end_test(self, failed, message):
        counts = self.engine.end_test(failed, message)
        self.current = None
        return counts

    def close(self, write_report=True):
        self.engine.close(write_report=write_report)

    # -------------------------------------------------------- a locator's action

    def checked(self, method, selector, state=None, assertion=None):
        """True when this call is one selfheal checks (a method of playwright.actions; in a frame too)."""

        if self.mode == "off" or self.current is None or not selector:
            return False
        return method in self.actions          # a frameLocator's too: the engine heals inside the frame

    def absent(self, method, state=None, assertion=None, negated=False):
        if state and str(state).lower() in self.absence_states:
            return True
        if assertion:
            name = str(assertion).lower()
            return negated or name in self.absence_assertions
        return False

    def before(self, page, call):
        """
        The step for a locator's call, checked and healed (engine.check).
        call: {"method", "selector", "state"?, "assertion"?, "negated"?,
        "timeout_s"?, "functions"?, "source"?, "line"?}. Returns the step:
        its "used" is the selector to run with; "restore" set: fail fast.
        """

        self.last_page = page
        self.count += 1
        method, selector = call["method"], call["selector"]
        functions = [f for f in call.get("functions") or [] if f]
        suite, test = self.current
        keyword = call.get("assertion") and f"expect {call['assertion']}" or method
        step = {
            "suite": suite, "test": test, "id": f"{self.count}:{keyword}", "keyword": keyword,
            "keywords": functions, "naming": naming_of(functions),
            "raw": selector, "value": selector, "used": selector, "origin_raw": selector, "variable": None,
            "source": call.get("source"), "line": call.get("line"),
            "kind": self.actions.get(method, "any"), "page": page,
            "absence": self.absent(method, call.get("state"), call.get("assertion"), call.get("negated")),
        }
        if call.get("gherkin"):
            step["gherkin"] = call["gherkin"]           # a BDD runner's step (cucumber.js): evidence
        if call.get("frame"):
            step["frame"] = call["frame"]               # the frame the driver is in (Selenium's switch_to.frame)
        if call.get("timeout_s"):
            page.step_timeout = float(call["timeout_s"])
        self.engine.check(step)
        return step

    def prepare(self, step):
        """When a step is healed: the name its selector is written under (the engine found it: a locator file's
        key, a constant) is what Playwright code has for a variable."""

        if step.get("locator_name"):
            step["variable"] = step["locator_name"]

    def after(self, step, passed, message=""):
        self.engine.after(step, "PASS" if passed else "FAIL", message or "")


def source_of(frames, skip=("node_modules", "selfheal")):
    """(file, line) of the first stack frame in the test's own code: [(file, line, function)] closest first."""

    for file, line, _ in frames or []:
        if file and not any(part in re.split(r"[\\/]", str(file)) for part in skip):
            return str(file), line
    return None, None
