"""
The Robot Framework listener: self-healing for any suite that uses the
Browser library, with no change to the suite.

    robot --listener selfheal.Listener Tests/
    robot --listener "selfheal.Listener;config=selfheal.json;mode=report" Tests/
    (or ROBOT_OPTIONS="--listener selfheal.Listener" for every run)

For each call of a Browser keyword that takes a selector (at any depth:
inside the framework's own keywords too), before it runs:

    1. the selector matches one element          -> runs as written
    2. it matches none: wait as long as the keyword itself would
       (the framework's Browser timeout)          -> appeared: runs as written
    3. heal: scan the page, find the element the step meant (match.py:
       code, then the models configured, Claude MCP last when it is on),
       check its selector matches one element (a pick that does not is
       passed to the next layer), put it in the call's selector argument -> the step runs
       healed; a WARN in the log, the test tagged "healed" (mode report:
       the selector is only suggested)
    4. no element found: wait config.wait_retry more (a slow page: 1c)
    5. a flow change a person answered before (flows.py): its steps are
       done again and the step tried again; a missing step a person
       described in plain words (the report's "Describe the missing step")
       is done by Claude on the live page (describe.py), its steps kept;
       with ask on (config "ask", or ask=on), a person is asked now
       (ask.py): they do the new steps in the test's browser, recorded,
       or describe them, and the step goes on
    6. still nothing: the keyword runs with a short timeout - it fails
       now, not after another full wait - and the failure is classified

On SeleniumLibrary, the steps after Select Frame (until Unselect Frame, or
a page loaded) run in that frame: they are healed there, and their
records name the frame (the Select Frame locators, " >>> " between them).

A passing step records what it acted on (baseline.py), so a later heal
compares the page with the element itself, not only its old selector.
Each failure or heal is a record (records.py) with its kind
(classify.py); the run's report is written at the end (report.py).
More tests failing for the environment than config.environment_stop_after
skips the rest of the run.

What a step goes through is the engine's (selfheal/engine.py), the same
for every framework. The listener sees Robot's side: which keywords take
a selector, the wrappers a selector is passed through (where its value
is written), a TRY or a tolerant keyword around the call, and the call's
arguments - rewritten with the selector the engine says to use.

Modes (config "mode" or mode=...): off, learn (baselines only), report
(classify, suggest, never change a step), heal. The last layer, Claude
MCP (on by default), on or off for one run: mcp=on / mcp=off (config "chain").
The run's records and report go to <Robot's output dir>/selfheal, or to
<output>/selfheal with output=<folder> (a platform giving each run its own).
"""

import re
import time

from robot.api import logger
from robot.libraries.BuiltIn import BuiltIn, RobotNotRunningError

from selfheal import config as settings
from selfheal.adapters.robot_browser.browser import Page, is_browser
from selfheal.adapters.robot_browser.selenium import SeleniumPage, is_selenium


def page_for(instance):
    """The selfheal page of a Browser library or a SeleniumLibrary instance, or None for another library."""

    if is_browser(instance):
        return Page(instance)
    if is_selenium(instance):
        return SeleniumPage(instance)
    return None
from selfheal.engine import FAIL_FAST_S, WARN_PREFIX, Engine, live_check, path_of  # noqa: F401 (importable here)


# ============================================================
# Configuration
# ============================================================

SINGLE_VARIABLE = re.compile(r"^\$\{([^{}]+)\}$")
PARENT_FAILED = re.compile(r"^Parent suite (setup|teardown) failed", re.I)
NAMED_SELECTOR = re.compile(r"^selector=", re.I)
NAMED_LOCATOR = re.compile(r"^locator=", re.I)          # SeleniumLibrary's argument name
HEALED_TAG = "selfheal:healed"
FLOW_TAG = "selfheal:flow"
BDD_PREFIX = re.compile(r"^(Given|When|Then|And|But)\s+", re.I)
RETRIED_TAG = "selfheal:retried"            # an attempt that failed and was run again (config retry)
NO_RETRY_TAG = "selfheal:no-retry"          # a test selfheal never runs again
FRAMEWORK_RETRY = re.compile(r"^(test|task):retry\(\d+\)$", re.I)   # RetryFailed retries it itself
SELECT_FRAME, UNSELECT_FRAME = "selectframe", "unselectframe"          # SeleniumLibrary's (keyword_key)


def arguments_of(call_args, spec):
    """{argument name (keyword_key): the raw value the call passed} of a user keyword call."""

    names = list(spec.positional) + list(spec.named_only)
    keys = {settings.keyword_key(name): name for name in names}
    found, position = {}, 0
    for arg in (str(a) for a in call_args):
        name, _, value = arg.partition("=")
        if _ and settings.keyword_key(name) in keys and not name.startswith(("$", "@", "&", "%")):
            found[settings.keyword_key(name)] = value
        elif position < len(spec.positional):
            found[settings.keyword_key(spec.positional[position])] = arg
            position += 1
    return found


# ============================================================
# Listener
# ============================================================

class Listener:
    ROBOT_LISTENER_API_VERSION = 3

    def __init__(self, config=None, mode=None, state_dir=None, ask=None, mcp=None, output=None):
        self.config = settings.load(config)
        self.output = output
        if mode:
            self.config["mode"] = mode
        if state_dir:
            self.config["state_dir"] = state_dir
        settings.apply_state_dir(self.config)       # SELFHEAL_STATE_DIR, when set, wins over the option too
        if ask is not None:
            self.config["ask"]["enabled"] = settings.switch(ask)
        if mcp is not None:
            settings.set_enabled(self.config, "claude_mcp", settings.switch(mcp))
        settings.validate(self.config)
        self.mode = self.config["mode"]
        self.selector_keywords = {settings.keyword_key(k): int(v)
                                  for k, v in self.config["selector_keywords"].items()}
        self.action_kinds = {settings.keyword_key(k): v for k, v in self.config["action_kinds"].items()}
        self.browsers = {}              # owner name -> Browser instance, or None when it is not Browser
        self.frames = {}                # SeleniumLibrary's owner name -> the Select Frame locators it is in now
        self.absence = {settings.keyword_key(k): ([s.lower() for s in v] if v else None)
                        for k, v in self.config["absence_keywords"].items()}
        self.tolerant = {settings.keyword_key(k) for k in self.config["tolerant_keywords"]}
        self.engine = Engine(self.config, adapter="robot", warn=logger.warn, console=logger.console,
                             any_page=self.any_page)
        self.opened = False
        self.reset_test(None, None)

    # -------------------------------------------------------- suites and tests

    def start_suite(self, data, result):
        if not self.opened:
            self.opened = True
            try:
                output_dir = self.output or BuiltIn().get_variable_value("${OUTPUT DIR}")
            except RobotNotRunningError:
                output_dir = None
            # Each run's report is its own: an earlier run's records go to selfheal/history/<time>.
            self.engine.open(output_dir)
        # The suite's setup runs before its tests: its steps (a sign-in, often) are healed and learned too.
        self.suite_context(data, "suite setup")

    def end_suite(self, data, result):
        if data.parent is not None:
            self.suite_context(data.parent, "suite teardown")

    def suite_context(self, suite, part):
        source = getattr(suite, "source", None)
        self.reset_test(suite.full_name, f"{suite.full_name} ({part})", str(source) if source else None)

    def reset_test(self, suite, test, suite_source=None):
        self.test = test
        self.stack = [{"name": "", "index": 0, "children": 0}]
        self.engine.start_test(suite, test, suite_source)

    def start_test(self, data, result):
        source = getattr(data.parent, "source", None)
        self.reset_test(data.parent.full_name, data.full_name, str(source) if source else None)
        # The test as written, before a heal changes its calls: what runs again when it is retried (config retry).
        self.written = data.deepcopy() if self.config["retry"]["times"] and self.mode != "off" else None
        if self.engine.stopped:
            # The environment failed for too many tests: the rest are skipped, not run.
            data.setup = None
            data.teardown = None
            data.body.clear()
            data.body.create_keyword("Skip", args=[f"{WARN_PREFIX}: skipped - {self.engine.environment_failures} "
                                                   "tests failed for the environment (environment_stop_after)"])

    def end_test(self, data, result):
        if self.mode == "off":
            return
        counts = self.engine.end_test(result.status == "FAIL", result.message,
                                      parent_failed=bool(PARENT_FAILED.match(result.message or "")),
                                      can_retry=self.written is not None and not self.retried_elsewhere(result))
        if counts["retry"]:
            self.retry(data, result, counts["retry"])
        if counts["flowed"]:
            result.tags.add(FLOW_TAG)
            note = f"{WARN_PREFIX}: {counts['flowed']} flow change(s) passed with the steps a person showed"
            result.message = f"{note}\n{result.message}" if result.message else note
        if counts["heals"] or counts["reused"]:
            result.tags.add(HEALED_TAG)
            note = f"{WARN_PREFIX}: {counts['heals']} step(s) healed" + (
                f", {counts['reused']} use(s) of a healed selector" if counts["reused"] else "")
            result.message = f"{note}\n{result.message}" if result.message else note
        self.suite_context(data.parent, "suite teardown")

    def retried_elsewhere(self, result):
        """True for a test selfheal leaves to run once: tagged selfheal:no-retry, or retried by the framework
        itself (RetryFailed's test:retry(n) / task:retry(n) tags)."""

        return any(str(tag).lower() == NO_RETRY_TAG or FRAMEWORK_RETRY.match(str(tag)) for tag in result.tags)

    def retry(self, data, result, retry):
        """The test runs again right after this attempt (as written), which is marked SKIP: the run's result is
        the last attempt's."""

        again = self.written
        self.written = None
        logger.console(f"\n{WARN_PREFIX}: '{data.name}' failed for the {retry['why']} - run again in "
                       f"{retry['wait']:g}s (attempt {retry['next']} of {retry['of']})")
        time.sleep(retry["wait"])
        tests = data.parent.tests
        tests.insert(list(tests).index(data) + 1, again)
        note = (f"{WARN_PREFIX}: attempt {retry['attempt']} of {retry['of']} failed ({retry['why']}); "
                "the test was run again")
        result.message = f"{note}\n{result.message}" if result.message else note
        result.status = "SKIP"
        result.tags.add(RETRIED_TAG)

    def close(self):
        self.engine.close()

    # -------------------------------------------------------- keywords

    def start_keyword(self, data, result):
        parent = self.stack[-1]
        frame = {"name": self.frame_name(result), "index": parent["children"], "children": 0, "step": None}
        parent["children"] += 1
        self.stack.append(frame)
        if self.mode == "off" or self.test is None or type(data).__name__ != "Keyword":
            return
        name = str(getattr(data, "name", "") or "")
        if self.engine.gherkin is None and BDD_PREFIX.match(name):
            # Given / When / Then: the step's sentence is evidence of what its element is (SH-13).
            frame["gherkin"] = True
            self.engine.gherkin = {"text": name, "keyword": BDD_PREFIX.match(name).group(1),
                                   "feature": str(data.source) if getattr(data, "source", None) else None,
                                   "line": getattr(data, "lineno", None)}
        if getattr(result, "not_run", False):
            return                          # after a failure Robot passes the rest by: nothing to check or heal
        try:
            frame["select"] = self.select_frame(data, result)
            frame["step"] = self.before(data, result)
        except Exception as error:          # selfheal never stops a run
            self.engine.warn_once("error", f"{WARN_PREFIX}: {type(error).__name__}: {error}")

    def start_user_keyword(self, data, implementation, result):
        """A user keyword's call: its arguments by name, so a selector passed through it is traced (origin)."""

        self.start_keyword(data, result)
        try:
            self.stack[-1]["arguments"] = arguments_of(data.args, implementation.args)
            self.stack[-1]["call"] = {"source": str(data.source) if getattr(data, "source", None) else None,
                                      "line": getattr(data, "lineno", None)}
        except Exception:
            pass

    def end_keyword(self, data, result):
        frame = self.stack.pop() if len(self.stack) > 1 else {}
        if frame.get("gherkin"):
            self.engine.gherkin = None
        if frame.get("select") and result.status == "PASS":
            owner, locator = frame["select"]
            self.frames[owner] = self.frames.get(owner, []) + [locator] if locator else []
        step = frame.get("step")
        if not step:
            return
        try:
            self.engine.after(step, result.status, result.message)
        except Exception as error:
            self.engine.warn_once("error", f"{WARN_PREFIX}: {type(error).__name__}: {error}")

    def frame_name(self, result):
        name = getattr(result, "name", None) or getattr(result, "type", "") or ""
        kind = getattr(result, "type", "")
        return f"{kind.lower()}:{name}" if kind in ("SETUP", "TEARDOWN") else str(name)

    def step_id(self):
        return " > ".join(f"{frame['name']}#{frame['index']}" for frame in self.stack[1:])

    def browser_of(self, owner):
        if owner not in self.browsers:
            try:
                instance = BuiltIn().get_library_instance(owner)
            except Exception:
                instance = None
            self.browsers[owner] = instance if is_browser(instance) or is_selenium(instance) else None
        return self.browsers[owner]

    # -------------------------------------------------------- SeleniumLibrary's frames

    def select_frame(self, data, result):
        """(owner, the frame's locator) of a SeleniumLibrary Select Frame call, (owner, None) of Unselect Frame,
        else None: the frame the next steps run in, once the call passes."""

        key = settings.keyword_key(result.name)
        if key not in (SELECT_FRAME, UNSELECT_FRAME):
            return None
        owner = getattr(result, "owner", None) or getattr(result, "libname", None)
        if not owner or not is_selenium(self.browser_of(owner)):
            return None
        if key == UNSELECT_FRAME or not data.args:
            return owner, None
        try:
            return owner, str(BuiltIn().replace_variables(NAMED_LOCATOR.sub("", str(data.args[0]))))
        except Exception:
            return owner, str(data.args[0])

    def frame_of(self, owner, page):
        """The frame a SeleniumLibrary step runs in (its Select Frame locators), or None in the page itself."""

        if self.frames.get(owner) and page.top():
            self.frames[owner] = []         # a page loaded (Go To, a click), or another window: out of the frame
        return " >>> ".join(self.frames.get(owner) or []) or None

    # -------------------------------------------------------- before a selector keyword runs

    def before(self, data, result):
        """The step of a Browser keyword with a selector, checked and healed before it runs; None for others."""

        owner = getattr(result, "owner", None) or getattr(result, "libname", None)
        key = settings.keyword_key(result.name)
        if not owner or key not in self.selector_keywords:
            return None
        browser = self.browser_of(owner)
        position = self.selector_keywords[key]
        if browser is None or len(data.args) <= position:
            return None

        raw = str(data.args[position])
        named = bool(NAMED_SELECTOR.match(raw))
        try:
            value = BuiltIn().replace_variables(NAMED_SELECTOR.sub("", raw))
        except Exception:
            return None
        if value is None or str(value).strip() in ("", "None"):
            return None                     # a keyword whose selector is optional (Evaluate JavaScript)
        origin_raw, origin, naming = self.origin(raw)
        step = {
            "suite": self.engine.suite, "test": self.test, "id": self.step_id(), "keyword": result.name,
            "keywords": [frame["name"] for frame in self.stack[1:-1] if not frame["name"].startswith(("setup:",
                                                                                                    "teardown:"))],
            # The keyword that says what the element is: the one calling the wrapper(s) with the selector
            # ("Click View Bag & Checkout"), not the test's flow above it ("Order Creation").
            "naming": naming,
            "raw": raw, "value": str(value), "used": str(value), "position": position, "named": named,
            "variable": origin_raw if SINGLE_VARIABLE.match(origin_raw) else None,
            # Where the value is written: the outermost call passing it on (a wrapper's argument traced up).
            "origin_raw": origin_raw,
            "source": origin["source"] if origin else (str(data.source) if getattr(data, "source", None) else None),
            "line": origin["line"] if origin else getattr(data, "lineno", None),
            "kind": self.action_kinds.get(key, "any"),
            "page": page_for(browser),
            "library": "selenium" if is_selenium(browser) else "browser",
        }
        if step["library"] == "selenium":
            step["frame"] = self.frame_of(owner, step["page"])
        if self.mode != "learn":
            step["absence"] = self.expects_absence(key, data.args)
            step["in_tolerant"] = self.tolerated(result)
        self.engine.check(step)
        if step["used"] != step["value"]:
            self.replace(step, data, step["used"])
        return step

    def expects_absence(self, key, args):
        """True for a call that may expect no element (Get Element Count; a wait for hidden or detached)."""

        if key not in self.absence:
            return False
        states = self.absence[key]
        if states is None:
            return True
        given = [str(a) for a in args[1:]]
        named = [a.split("=", 1)[1] for a in given if a.lower().startswith("state=")]
        state = (named or given[:1] or ["visible"])[0]
        try:
            state = str(BuiltIn().replace_variables(state))
        except Exception:
            pass
        return state.lower() in states

    def replace(self, step, data, selector):
        """The call runs with this selector."""

        args = list(data.args)
        args[step["position"]] = f"selector={selector}" if step["named"] else selector
        data.args = tuple(args)
        step["used"] = selector

    def origin(self, raw):
        """
        (the raw value where the selector is written, that call's frame or
        None): ${selector} of a wrapper keyword is followed to what its
        caller passed, up through every wrapper passing it on.
        """

        frames = self.stack[1:-1]
        current, where, at = NAMED_SELECTOR.sub("", raw), None, len(frames)
        for index in range(len(frames) - 1, -1, -1):
            match = SINGLE_VARIABLE.match(current)
            passed = (frames[index].get("arguments") or {}).get(settings.keyword_key(match.group(1))) if match else None
            if passed is None:
                break
            current, where, at = passed, frames[index].get("call"), index
        naming = frames[at - 1]["name"] if at >= 1 else None
        return current, where, naming

    def tolerated(self, result):
        """
        True for a call whose failure the framework handles itself: in a
        TRY, or under a keyword that tolerates or retries a failure (config
        "tolerant_keywords": Run Keyword And Ignore Error, ...).
        """

        node = getattr(result, "parent", None)
        while node is not None:
            if type(node).__name__ == "TryBranch" and getattr(node, "type", "") == "TRY":
                return True
            node = getattr(node, "parent", None)
        return any(settings.keyword_key(frame["name"]) in self.tolerant for frame in self.stack[1:-1])

    # -------------------------------------------------------- a failure outside a selector keyword

    def any_page(self):
        """The page of any Browser library the suite uses, for a failure outside a selector keyword."""

        for instance in self.browsers.values():
            if instance is not None:
                return page_for(instance)
        for name in ("Browser", "SeleniumLibrary"):
            try:
                found = page_for(BuiltIn().get_library_instance(name))
            except Exception:
                found = None
            if found is not None:
                return found
        return None
