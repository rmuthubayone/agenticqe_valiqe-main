"""
Engine: what selfheal does for one step of a test, the same for every
framework. An adapter (selfheal/adapters/...) sees the framework's calls
- a Robot keyword, a Playwright locator's action - and hands each step
that acts on a selector to the engine before it runs, and its result
after:

    1. the selector matches one element          -> runs as written
    2. it matches none: wait as long as the step itself would
       (the framework's timeout)                  -> appeared: runs as written
    3. heal: scan the page, find the element the step meant (match.py:
       code, then the models configured, Claude MCP last when it is on),
       check its selector matches one element (a pick that does not is
       passed to the next layer) -> the step runs with it ("used"; mode
       report: only suggested)
    4. no element found: wait config.wait_retry more (a slow page: 1c)
    5. a flow change a person answered before (flows.py): its steps are
       done again and the step tried again; a missing step a person
       described in plain words is done by Claude on the live page
       (describe.py); with ask on, a person is asked now (ask.py)
    6. still nothing: the step fails now (page.set_timeout: a short
       timeout), not after another full wait, and the failure is classified

A passing step records what it acted on (baseline.py). Each failure or
heal is a record (records.py) with its kind (classify.py); close() writes
the run's report (report.py). More tests failing for the environment than
config.environment_stop_after stops the run (stopped: the adapter skips
the rest).

A step is a dict the adapter fills in:
    suite, test, id         where it is (id: stable from run to run, e.g. the keyword path)
    keyword                 what it does ("Click", "click")
    keywords, naming        the names around it (its wrappers, the call naming the element): evidence
    raw, value              the selector as written and as it runs (variables replaced)
    variable, origin_raw    the variable it is written as, where its value is written
    source, line            the file and line where it is written
    kind                    what it acts on: clickable, editable, selectable, checkable, any
    page                    the adapter's page (selfheal.page)
    absence                 True for a step that may expect no element: left exactly as written
    in_tolerant             True when the framework handles its failure itself: no wait, no heal
and the engine adds: used (the selector to run with), found, healed, reused,
waited, decision, suggested, flow, restore.

Usage:
    engine = Engine(config, adapter="robot", warn=..., console=..., any_page=...)
    engine.open(output_dir); engine.start_test(suite, test, source)
    engine.check(step); ...run the step with step["used"]...; engine.after(step, "PASS" | "FAIL", message)
    counts = engine.end_test(failed, message); engine.close()
"""

import json
import os
import re
import time
from pathlib import Path

from selfheal import classify as kinds
from selfheal import config as settings
from selfheal import flows
from selfheal.baseline import BaselineStore, fingerprint
from selfheal.match import Matcher
from selfheal.page import FramePage, Tabs, frame_of
from selfheal.records import Records, archive_previous


# ============================================================
# Configuration
# ============================================================

FAIL_FAST_S = 0.5
ASK_FILE = "ask.json"
ASK_POLL_S = 0.4
SETTLE_TAB_S = 10.0         # a new tab's page loading, after a move to it
FOUND_AGAIN_S = 5.0
WARN_PREFIX = "selfheal"
FALLBACK = "fallback"           # the layer name of a heal by the framework's own fallback selector


def overlay_words(overlays):
    """A popup's close words, consent words and consent topics (config overlays)."""

    return overlays.get("words") or [], overlays.get("consent_words") or [], overlays.get("consent_topics") or []


def live_check(page):
    """The check of a layer's pick (match.py): None when its selector matches one element on the page now."""

    def check(selector):
        found = page.count(selector)
        if found == 1:
            return None
        return "could not be checked on the page" if found is None else f"matches {found} elements on the page"
    return check


def path_of(url):
    """A URL's address without its query or fragment (two pages are one page when this is the same)."""

    return re.split(r"[?#]", str(url or ""))[0].rstrip("/")


def quiet(message):
    pass


# ============================================================
# Engine
# ============================================================

class Engine:
    def __init__(self, config, adapter="robot", warn=None, console=None, any_page=None, prepare_heal=None,
                 root=None):
        self.config = config
        # The adapter's evidence looked up only when a step is healed: step -> None.
        self.prepare_heal = prepare_heal
        # Where the project's selectors are written (locators.py), read when the first step is healed.
        self.root = root
        self.finder = None
        self.adapter = adapter
        self.mode = config["mode"]
        self.warn = warn or quiet
        self.console = console or quiet
        self.any_page = any_page or (lambda: None)
        self.store = BaselineStore(config["state_dir"], config.get("baseline"))
        self.flows = flows.FlowStore(config["state_dir"])
        self.matcher = Matcher(config)
        self.records = None
        self.output_dir = None
        self.environment_failures = 0
        self.stopped = False
        # Healed this run: {old value: healed selector} - every later use of the old value (a wrapper using its
        # selector in several calls, the next tests) takes the healed one at once.
        self.healed_values = {}
        self.reorder = None             # a flow change's steps, watched for in the test's next calls (SH-19)
        self.retried = {}               # test -> the attempt after which it was run again (config retry)
        self.previous = None            # the test that ended before this one (classify: test order)
        # The BDD step running now ({"text": "When I pay", "keyword", "feature", "line"}; set by a BDD adapter):
        # its words are evidence of what the step's element is, and a flow change can be written as a step.
        self.gherkin = None
        self.warned = set()
        self.start_test(None, None)

    # -------------------------------------------------------- the run

    def open(self, output_dir, archive=True):
        """The run's records in output_dir (once); an earlier run's moved to its history first (archive)."""

        if self.records is not None:
            return
        self.output_dir = output_dir
        if archive:
            archived = archive_previous(output_dir or ".")
            if archived is not None:
                self.console(f"{WARN_PREFIX}: the previous run's report moved to {archived.parent}")
        self.records = Records(output_dir or ".")

    def close(self, write_report=True):
        if self.mode == "off":
            return
        self.store.save()
        if write_report and self.records is not None and self.records.file.exists():
            try:
                from selfheal import report
                report.write(self.output_dir or ".", self.config)
            except Exception as error:      # a report that cannot be written never fails the run
                self.console(f"{WARN_PREFIX}: the report could not be written: {error}")
                return
            self.auto_accept()

    def auto_accept(self):
        """Config accept.auto: the run's heals written into the script now, without a person (review.auto_accept)."""

        if not self.config["accept"]["auto"]:
            return
        try:
            from selfheal.review import auto_accept
            done = auto_accept(self.output_dir or ".", self.config)
        except Exception as error:          # never fails the run: the proposals stay for a person
            self.console(f"{WARN_PREFIX}: nothing was accepted automatically: {error}")
            return
        for line in done["lines"]:
            self.console(f"{WARN_PREFIX}: {line}")

    # -------------------------------------------------------- tests

    def start_test(self, suite, test, suite_source=None, attempt=None):
        """A test begins. attempt: the framework's own count (Playwright's retry + 1); else the engine's - a test
        it had run again (config retry) is on its next attempt."""

        self.suite, self.test, self.suite_source = suite, test, suite_source
        self.attempt = attempt or self.retried.get(test, 0) + 1
        self.failure = None             # the test's failure kind, once recorded
        self.heals = 0
        self.reused = 0
        self.flowed = 0
        self.reused_values = []         # the old values whose heal (made in an earlier test) this test used
        self.recorded = False
        self.pages_before = None        # the browser's pages (tabs) at the test's first step: a new tab is a fact
        self.reorder = None
        self.notes = []                 # what selfheal did or found in the test, a line each (the framework's report)
        self.matcher.new_test()

    def end_test(self, failed, message, parent_failed=False, can_retry=False):
        """
        The test's end: an unrecorded failure recorded; {"heals", "reused",
        "flowed", "stop", "retry"} - stop: the environment failed for too
        many tests now (the adapter skips the rest: stopped); retry: run the
        test again ({"attempt", "next", "of", "wait", "why"}; can_retry: the
        adapter can, config retry allows it), else None.
        """

        counts = {"heals": self.heals, "reused": self.reused, "flowed": self.flowed, "stop": False, "retry": None,
                  "notes": self.notes, "kind": None}
        if self.mode == "off":
            return counts
        if failed and not self.recorded and not parent_failed:
            self.record_failure(None, message, {})
        counts["kind"] = self.failure if failed else None
        if failed and can_retry:
            counts["retry"] = self.retry_of()
        if not failed and self.test is not None:
            self.store.passed_after(self.suite, self.test, self.previous)
        if not counts["retry"]:
            self.previous = self.test
        if self.records is not None and (self.heals or self.reused or self.flowed or self.attempt > 1
                                          or counts["retry"]):
            # What Accept without a person asks (config accept.require_passed): did the test pass with the heal?
            # And a test run again: on which attempt it passed (the report).
            self.records.test({"test": self.test, "suite": self.suite, "failed": bool(failed),
                               "reused": self.reused_values, "attempt": self.attempt,
                               "retry": bool(counts["retry"])})
        limit = self.config["environment_stop_after"]
        if limit and self.environment_failures >= limit and not self.stopped:
            self.stopped = True
            counts["stop"] = True
            self.warn(f"{WARN_PREFIX}: {self.environment_failures} tests failed for the environment: "
                      "the rest of the run is skipped")
        return counts

    # -------------------------------------------------------- before a step runs

    def check(self, step):
        """The step checked and healed before it runs (see the module docstring); step["used"] is what it runs with."""

        step.setdefault("used", step["value"])
        if self.gherkin and not step.get("gherkin"):
            step["gherkin"] = dict(self.gherkin)
        for name, value in (("healed", False), ("waited", False), ("found", None), ("restore", None)):
            step.setdefault(name, value)
        if self.mode == "learn":
            return step

        page = step["page"]
        frame = frame_of(step["value"], getattr(page, "frame_hop", None))
        if frame:
            # A step in a frame: its scan, address and text are the frame's; a selector found there runs with the
            # frame part before it (page.FramePage). The matcher reads the part inside the frame.
            page = step["page"] = FramePage(page, frame)
            step["frame"], step["inner"] = frame, page.inner(step["value"])
        if self.pages_before is None:
            try:
                self.pages_before = page.page_count() or 0
            except Exception:
                self.pages_before = 0
        if self.reorder is not None and step is not self.reorder["step"]:
            self.reordered(step)
        if step.get("absence"):
            return step                     # the element may be meant to be gone: left exactly as written
        healed = self.healed_values.get(step["value"])
        if healed and self.mode == "heal" and page.count(healed) == 1:
            step["used"] = healed
            step["found"], step["reused"] = True, True
            self.reused += 1
            if step["value"] not in self.reused_values:
                self.reused_values.append(step["value"])
            return step
        if step.get("in_tolerant"):
            step["tolerated"] = True
            return step                     # the framework handles this call's failure itself: as written
        count = page.count(step["value"])
        if count == 1 or (count and count > 1 and not page.strict()):
            step["found"] = True
            self.uncover(step)
            return step
        if count is None:
            return step                     # nothing to ask (no page yet, a selector Playwright refuses)
        if count == 0 and page.wait_attached(step["value"], page.timeout()):
            if page.count(step["value"]) == 1 or not page.strict():
                step["found"] = True
                return step
        step["found"] = False
        self.heal(step)
        return step

    def retry_of(self):
        """
        Whether the failed test is run again (config retry): its failure is
        one of retry.kinds and attempts are left. A test run again does not
        count against environment_stop_after unless its last attempt fails.
        """

        retry, failure = self.config["retry"], self.failure or {}
        kind = kinds.RETRY_NAMES.get(failure.get("kind"))
        if self.stopped or not retry["times"] or kind is None or self.test is None:
            return None
        if kind not in retry["kinds"] or self.attempt > retry["times"]:
            return None
        if failure.get("environment"):
            self.environment_failures -= 1
        self.retried[self.test] = self.attempt
        return {"attempt": self.attempt, "next": self.attempt + 1, "of": retry["times"] + 1,
                "wait": settings.seconds(retry["wait"]), "why": f"{kind}: {failure.get('reason')}"}

    def uncover(self, step):
        """
        A popup, banner or dialog covering the element a click or fill acts
        on (config overlays): closed with its close button (else Escape)
        before the step runs, and recorded (1h). One that stays is left to the
        step: its failure is classified with it.
        """

        overlays = self.config["overlays"]
        if self.mode != "heal" or not overlays["dismiss"] or step.get("kind") not in (
                "clickable", "editable", "selectable", "checkable"):
            return
        page = step["page"]
        covered = page.covered(step["value"], *overlay_words(overlays))
        if not covered:
            return
        from selfheal.page import CLOSE_SELECTOR
        how = f"its '{covered['close']}' button" if covered.get("close") else "Escape"
        if covered.get("close"):
            page.act({"action": "click", "selector": CLOSE_SELECTOR})
        else:
            page.act({"action": "press", "selector": "body", "key": "Escape"})
        page.settle(1.0)
        still = page.covered(step["value"], *overlay_words(overlays))
        if still:
            step["covered"] = f"{covered['cover']} (closing it with {how} did not work)"
            return
        self.warn(f"{WARN_PREFIX}: a popup ({covered['cover']}) covered {step['value']} in '{self.test}': "
                  f"closed with {how}")
        self.note(step, f"closed a popup ({covered['cover']}) over {step['value']} with {how}")
        self.record(step, kinds.result(kinds.OVERLAY, f"a popup ({covered['cover']}) covered the element: closed "
                                                      f"with {how}"), healed=False, message="")

    def heal(self, step):
        """The heal path (steps 3-6 of the module docstring)."""

        page = step["page"]
        try:
            self.written(step)
            if self.prepare_heal:
                self.prepare_heal(step)
        except Exception:                   # evidence that cannot be looked up: the heal goes on without it
            pass
        baseline = self.store.step(self.suite, self.test, step["id"]) or \
            self.store.same_value(self.suite, self.test, step["value"])
        where = page.where()
        step["where"] = where
        known_page = (baseline or {}).get("page") or {}
        step["page_changed"] = bool(known_page.get("url")) and path_of(known_page.get("url")) != path_of(where.get("url"))

        fallback = self.fallback_of(step)
        if fallback:
            # The framework's own fallback (written with the selector, in its group) matches: the element it would
            # use when the primary fails - used now, so the framework's fallback and the heal agree (SH-11).
            step["decision"] = {"key": None, "selector": fallback, "score": None, "by": FALLBACK,
                                "reason": f"the selector is stale and the fallback written with it"
                                          f"{' (' + step['locator_name'] + ')' if step.get('locator_name') else ''} "
                                          "matches one element", "candidates": [], "asked": [], "usage": []}
            if self.mode == "heal":
                self.use(step, fallback)
                return
            step["suggested"] = step["page"].full(fallback) if step.get("frame") else fallback
        elif step["page_changed"]:
            # Not the page this selector was seen on: the flow moved on (or changed) - no element here is it.
            step["decision"] = {"key": None, "reason": "the page is not the one the step passed on "
                                f"({path_of(known_page.get('url'))})", "candidates": [], "asked": [], "usage": []}
        elif self.heals >= self.config["max_heals_per_test"]:
            step["limit"] = True
        else:
            scan = page.scan()
            step["scan"] = scan
            decision = self.matcher.find(step, scan, baseline, where, live_check(page)) if scan else \
                {"key": None, "reason": "the page could not be scanned", "candidates": [], "asked": [], "usage": []}
            step["decision"] = decision
            if decision.get("selector") and page.count(decision["selector"]) == 1:
                if self.mode == "heal":
                    self.use(step, decision["selector"])
                    return
                step["suggested"] = page.full(decision["selector"]) if step.get("frame") else decision["selector"]
            elif decision.get("selector"):
                decision["reason"] += f"; its selector {decision['selector']} does not match one element"

        if page.wait_attached(step["value"], settings.seconds(self.config["wait_retry"])):
            step["waited"] = True
            self.record(step, kinds.result(kinds.WAIT, "the element appeared after a longer wait"), healed=False,
                        message="")
            return
        if self.mode == "heal" and not step.get("limit") and self.flow_change(step):
            return
        # It fails: now, not after another full wait.
        step["restore"] = page.set_timeout(FAIL_FAST_S)

    def fallback_of(self, step):
        """The first other selector of the step's group (its fallbacks, written with it) matching one element now."""

        for member in step.get("group") or []:
            if isinstance(member, str) and member.strip() and member != step["value"] \
                    and step["page"].count(member) == 1:
                return member
        return None

    def written(self, step):
        """
        Where the step's selector is written in the project's files
        (locators.py), whatever the framework: its name there
        (step["locator_name"]: a locator file's key, a constant's name) is
        evidence of what the element is, and step["group"] the other
        selectors written for the same element (its fallbacks).
        """

        from selfheal.locators import Finder
        from selfheal.selectors import alternatives

        if self.finder is None:
            self.finder = Finder(self.root or os.getcwd(), self.config)
        inner = [step["inner"]] + alternatives(step["inner"]) if step.get("inner") else []
        for value in dict.fromkeys([step["value"]] + alternatives(step["value"]) + inner):
            name, group = self.finder.named(value)
            if name or group:
                step["locator_name"], step["group"] = name, group
                return

    def use(self, step, selector):
        """The healed selector: the step runs with it (in a frame: with the frame part before it)."""

        if step.get("frame"):
            selector = step["page"].full(selector)
        step["used"] = selector
        step["healed"] = True
        self.healed_values[step["value"]] = selector
        self.heals += 1
        decision = step["decision"]
        self.warn(f"{WARN_PREFIX}: healed {step['keyword']} in '{self.test}': {step['value']} -> {selector} "
                  f"(by {decision['by']}: {decision['reason']})")
        self.note(step, f"healed {step['keyword']}: {step['value']} -> {selector} (by {decision['by']})")
        self.record(step, kinds.result(kinds.LOCATOR, "the element was found under another selector"), healed=True,
                    message="")

    # -------------------------------------------------------- a flow change: a person's answer

    def flow_change(self, step):
        """
        True when the step's element is on the page after the new steps a
        person showed - done again from an earlier answer, or shown now
        (ask on). A "bug" or "not needed" answer leaves it failing (False),
        its kind taken from the answer.
        """

        where = step.get("where") or step["page"].where()
        key = flows.key_of(step["value"], where.get("url"))
        saved = self.flows.get(key)
        if saved:
            step["flow"] = {**saved, "key": key, "replayed": True}
            if saved.get("answer") == "described":
                if self.described(step, key, saved):
                    return True
            elif saved.get("answer") != "steps":
                return False
            else:
                tabs = self.replay(step["page"], saved)
                if tabs and self.found_again(step):
                    return self.passed_in_tab(step, tabs)
                if tabs:
                    tabs.back()
                step["flow"]["replay_failed"] = True
        if not self.config["ask"]["enabled"]:
            return False
        return self.ask(step, key, where)

    def replay(self, page, saved):
        """
        Does the saved steps again, a move to another tab too (SH-19);
        their Tabs (page.Tabs: where they ended), or None when one cannot
        be done (an element missing, a secret to type, no new tab).
        """

        steps = saved.get("steps") or []
        if not flows.element_steps(steps):
            return None
        tabs = Tabs(page)
        for flow_step in steps:
            if flow_step.get("action") == flows.TAB:
                if not tabs.move(flow_step.get("to"), page.timeout()):
                    tabs.back()
                    return None
                page.settle(SETTLE_TAB_S)
                continue
            if flow_step.get("secret"):
                # Never kept: from its environment variable (config flow.secret_env), or the step cannot be done.
                value = os.environ.get(flows.env_of(flow_step, self.config))
                if value is None:
                    self.warn_once(("secret", flows.env_of(flow_step, self.config)),
                                   f"{WARN_PREFIX}: a flow step types a secret: set "
                                   f"{flows.env_of(flow_step, self.config)} to replay it")
                    tabs.back()
                    return None
                flow_step = {**flow_step, "value": value}
            if not page.wait_attached(flow_step["selector"], page.timeout()) or not page.act(flow_step):
                tabs.back()
                return None
        return tabs

    def passed_in_tab(self, step, tabs):
        """
        The new steps done and the step's element found: True. When they
        end in a new tab the framework does not follow (Playwright: the
        test's code holds its page), the step still runs in the test's
        page: False - the failure is recorded with the answer, whose
        Accept writes the move to the new tab into the code.
        """

        if tabs.current == tabs.start or getattr(step["page"], "follows_tabs", False):
            self.flow_passed(step)
            return True
        tabs.back()
        step["flow"]["tab_left"] = ("the new steps end in a new tab, but the test's code still holds its first "
                                    "page: Accept writes the move to the new tab")
        self.warn(f"{WARN_PREFIX}: {step['flow']['tab_left']} ({step['keyword']} in '{self.test}')")
        return False

    def found_again(self, step):
        page = step["page"]
        if page.wait_attached(step["value"], min(page.timeout(), FOUND_AGAIN_S)):
            count = page.count(step["value"])
            if count == 1 or (count and not page.strict()):
                step["found"] = True
                return True
        return False

    def described(self, step, key, saved, keep_failed=True):
        """
        A missing step a person described in words, done by Claude on the
        live page (describe.py); True when the step's element is there
        after it. The steps done become the saved answer ("steps", the
        words kept). One that cannot be done stays "described" with the
        reason (keep_failed), so the next run tries again.
        """

        from selfheal.describe import Describer

        describer = Describer(self.config)
        why = describer.available()
        if why:
            step["flow"] = {**saved, "key": key, "error": f"a described step needs {describer.provider}: {why}"}
            return False
        self.console(f"\n{WARN_PREFIX}: '{self.test}' - Claude does the step described: {saved.get('text')}")
        result = describer.resolve(saved.get("text") or "", step, step["page"])
        decision = step.setdefault("decision", {"key": None, "reason": "", "candidates": [], "asked": [], "usage": []})
        decision["asked"] = list(decision.get("asked") or []) + [f"{describer.provider} (described step)"]
        if result["usage"]:
            decision["usage"] = list(decision.get("usage") or []) + [result["usage"]]
        decision["trail"] = result["trail"]
        tabs = result.get("tabs")
        if result["ok"] and not flows.element_steps(result["steps"]):
            return True                     # the element came while it looked: nothing to keep
        if result["ok"]:
            answer = {"answer": "steps", "steps": result["steps"], "name": result["name"],
                      "optional": bool(saved.get("optional")), "text": saved.get("text"), "described": True,
                      "test": self.test, "source": step["source"], "line": step["line"], "page": step.get("where"),
                      "gherkin": step.get("gherkin")}
            self.flows.save(key, answer)
            step["flow"] = {**answer, "key": key, "replayed": False}
            if tabs:
                return self.passed_in_tab(step, tabs)
            self.flow_passed(step)
            return True
        if tabs:
            tabs.back()
        self.warn(f"{WARN_PREFIX}: the step described for {step['keyword']} in '{self.test}' was not done: "
                  f"{result['reason']}")
        if keep_failed:
            self.flows.save(key, {**{k: v for k, v in saved.items() if k not in ("at", "error")},
                                  "error": result["reason"]})
        step["flow"] = {**saved, "key": key, "error": result["reason"], "tried": result["steps"], "replayed": False}
        return False

    def flow_passed(self, step):
        flow = step["flow"]
        self.flowed += 1
        how = "done again from an earlier answer" if flow.get("replayed") else \
            "described by a person and done by Claude" if flow.get("described") else "shown by a person"
        self.warn(f"{WARN_PREFIX}: {len(flow.get('steps') or [])} new step(s) {how} before {step['keyword']} "
                  f"in '{self.test}'")
        self.note(step, f"{len(flow.get('steps') or [])} new step(s) {how} before {step['keyword']}")
        entry = self.record(step, kinds.result(kinds.FLOW, f"a flow change: the new steps {how}"), healed=False,
                            message="")
        steps = flow.get("steps") or []
        if entry and steps and steps == flows.element_steps(steps) and step.get("source") and step.get("line"):
            # Are they the test's own next calls? Then the failing call has only moved (reordered()).
            self.reorder = {"step": step, "record": entry["id"], "flow": entry.get("flow") or flow,
                            "source": step["source"], "line": step["line"], "steps": steps, "lines": []}

    def reordered(self, step):
        """
        A flow change's steps watched for in the test's next calls (SH-19):
        when the calls right after the failing one, in its file, act on the
        same elements as the steps (flows.same_element), in order, the step
        had only moved - the record says so (flow "reorder"), and Accept
        moves the failing call after them instead of writing the steps
        again. Any other call ends the watch.
        """

        pending = self.reorder
        expected = pending["steps"][len(pending["lines"])]
        line = step.get("line")
        if step.get("source") != pending["source"] or not line or line <= (pending["lines"] or [pending["line"]])[-1] \
                or not self.same_as(step, expected):
            self.reorder = None
            return
        pending["lines"].append(line)
        if len(pending["lines"]) < len(pending["steps"]):
            return
        self.reorder = None
        if self.records is not None:
            reorder = {"after": pending["lines"][-1], "lines": pending["lines"]}
            self.records.amend(pending["record"], {"flow": {**pending["flow"], "reorder": reorder}})
            self.note(pending["step"], f"the new steps are the test's own next calls: {pending['step']['keyword']} "
                                       f"now comes after line {reorder['after']}")

    def same_as(self, step, expected):
        """True when the call acts on the flow step's element: its element now, else the one its baseline learned."""

        mine = None
        page = step["page"]
        if page.count(step["value"]) == 1:
            found = page.describe(step["value"])
            mine = fingerprint(found["profile"]) if found else None
        if mine is None:
            mine = (self.store.step(self.suite, self.test, step.get("id")) or {}).get("fingerprint")
        if mine and expected.get("fingerprint"):
            return flows.same_element(mine, expected["fingerprint"])
        return expected.get("selector") in (step.get("value"), step.get("used"))

    def ask(self, step, key, where):
        """Asks the person watching (ask.py) and waits for the answer; True when the step can run now."""

        from selfheal.ask import Ask

        page = step["page"]
        shot = self.records.path_for("shots", ".png") if self.records is not None else None
        shot = shot if shot and page.screenshot(shot) else None
        baseline = self.store.step(self.suite, self.test, step["id"]) or \
            self.store.same_value(self.suite, self.test, step["value"]) or {}
        question = {"test": self.test, "keyword": step["keyword"], "selector": step["value"],
                    "variable": step.get("variable"), "keywords": step.get("keywords"),
                    "expected": (baseline.get("page") or {}).get("url"), "now": where.get("url"),
                    "reason": (step.get("decision") or {}).get("reason")}
        asking = Ask(question, shot)
        ask_settings = self.config["ask"]
        url = asking.start(ask_settings.get("port") or 0, ask_settings.get("open_browser", True))
        ask_file = Path(self.output_dir or ".") / "selfheal" / ASK_FILE
        ask_file.parent.mkdir(parents=True, exist_ok=True)
        ask_file.write_text(json.dumps({"url": asking.base_url, "open": url, "token": asking.token, "test": self.test,
                                        "step": step["id"]}), encoding="utf-8")
        self.console(f"\n{WARN_PREFIX}: '{self.test}' waits for you - {step['keyword']} {step['value']}: {url}")
        beacon = asking.beacon_url              # its own token: the test's page sees this address (SEC-94)
        page.stop_recording()
        events = {}
        tabs = Tabs(page)
        deadline = time.time() + settings.seconds(ask_settings["timeout"])
        try:
            while time.time() < deadline:
                moved = tabs.follow()               # a tab the person opened: recorded there from now on
                if moved:
                    event = flows.tab_event(moved, time.time() * 1000)
                    events[event["id"]] = event
                page.record(beacon)                 # again on each page the person opens
                for event in page.recorded() + asking.events():
                    if isinstance(event, dict) and event.get("id"):
                        events[event["id"]] = page.own_event(event)
                steps = flows.steps_of(list(events.values()))
                asking.update(steps, suggested=flows.suggested_name(steps, where.get("title")))
                given = asking.answer()
                if given is None:
                    time.sleep(ASK_POLL_S)
                    continue
                answer = {"answer": given["answer"], "steps": [], "name": "", "optional": False, "test": self.test,
                          "source": step["source"], "line": step["line"], "page": where, "gherkin": step.get("gherkin")}
                if given["answer"] == "described":
                    page.stop_recording()
                    asking.update(steps, note="Claude is doing the steps you described on the test's page...")
                    if self.described(step, key, {**answer, "text": given["text"], "optional": given["optional"]},
                                      keep_failed=False):
                        return True
                    asking.update(steps, note=f"Not done: {step['flow'].get('error')}. Describe it again, or do "
                                              "the steps in the test's browser.")
                    continue
                if given["answer"] == "steps":
                    if not self.found_again(step):
                        asking.update(steps, note="The step's element is still not on the page: do the remaining "
                                                  "steps in the test's browser, then Continue.")
                        continue
                    if not flows.element_steps(steps):
                        return True             # nothing done: the page only needed time
                    answer.update(steps=steps, name=given["name"] or flows.suggested_name(steps, where.get("title")),
                                  optional=given["optional"])
                    self.flows.save(key, answer)
                    step["flow"] = {**answer, "key": key, "replayed": False}
                    return self.passed_in_tab(step, tabs)
                if given["answer"] in ("bug", "not_needed"):
                    self.flows.save(key, answer)
                    step["flow"] = {**answer, "key": key, "replayed": False}
                return False
            self.warn(f"{WARN_PREFIX}: no answer in {ask_settings['timeout']}: the step fails")
            return False
        finally:
            page.stop_recording()
            if not getattr(page, "follows_tabs", False):
                tabs.back()
            asking.close()
            ask_file.unlink(missing_ok=True)

    # -------------------------------------------------------- after it ran

    def after(self, step, status, message):
        """The step's result: "PASS" (its element learned) or "FAIL" (the test's failure, classified)."""

        page = step["page"]
        page.restore_timeout(step.get("restore"))
        if status == "PASS":
            if self.config["learn_on_pass"] and step.get("found") is not False:
                self.learn(step)
            return
        if status == "FAIL" and not self.recorded and not step.get("tolerated"):
            self.record_failure(step, message, {"element_found": step.get("found")})

    def learn(self, step):
        # Only an element still on the page: one the click removed (or a page left) is not waited for -
        # the profile call would wait the framework's whole timeout.
        if step["page"].count(step["used"]) != 1:
            return
        found = step["page"].describe(step["used"])
        if not found:
            return
        self.store.learn(self.suite, self.test, step["id"], {
            "selector": step["raw"], "value": step["used"], "keyword": step["keyword"],
            "source": step["source"], "line": step["line"], "fingerprint": fingerprint(found["profile"]),
            "page": {"url": found.get("url"), "title": found.get("title")},
        })

    # -------------------------------------------------------- records

    def record_failure(self, step, message, facts):
        """A failing step (or test, step None) classified and recorded, once per test."""

        page = (step or {}).get("page") or self.any_page()
        text = page.text() if page else ""
        found = self.facts_of(step, page)
        answered = ((step or {}).get("flow") or {}).get("answer")
        if answered == "bug":
            kind = kinds.result(kinds.BUG, "a person said the step's failure is an application bug")
        elif answered == "not_needed":
            kind = kinds.result(kinds.FLOW, "a person said the step is no longer needed")
        else:
            kind = kinds.classify(message, self.config, element_found=facts.get("element_found"),
                                  healed=False, waited=False, page_changed=(step or {}).get("page_changed"),
                                  page_text=text, facts=found)
        if kind["environment"]:
            self.environment_failures += 1
        self.failure = kind
        self.note(step, f"failure: {kind['kind']} {kind['name']} - {kind['reason']}")
        self.record(step or {}, kind, healed=False, message=message, page=page, facts=found)

    def facts_of(self, step, page):
        """What the page and the run tell about a failure beyond its message (classify.py's facts)."""

        found = {}
        if page is not None:
            try:
                found = page.facts((step or {}).get("value"), self.pages_before)
            except Exception:           # a page that cannot be asked: the message alone decides
                found = {}
        if (step or {}).get("covered"):
            found["covered"] = step["covered"]
        missing_value = ((step or {}).get("decision") or {}).get("missing_value")
        if missing_value:
            found["missing_value"] = missing_value
        if self.test is not None:
            before = self.store.passed_after_of(self.suite, self.test)
            if before is not None and before != (self.previous or ""):
                found["order_changed"] = {"before": before, "now": self.previous}
        return found

    def record(self, step, kind, healed, message, page=None, facts=None):
        page = page or step.get("page")
        shot = scan_file = None
        if self.records is not None and page is not None:
            shot = self.records.path_for("shots", ".png")
            shot = shot if page.screenshot(shot) else None
            if step.get("scan"):                # kept for healed steps too: a heal can be checked again
                scan_file = self.records.path_for("scans", ".json")
                scan_file.write_text(json.dumps(step["scan"], ensure_ascii=False), encoding="utf-8")
        decision = step.get("decision") or {}
        entry = {
            "suite": self.suite, "test": self.test, "step": step.get("id"), "keyword": step.get("keyword"),
            "keywords": step.get("keywords"), "kind": kind["kind"], "kind_name": kind["name"],
            "reason": kind["reason"], "environment": kind["environment"], "healed": healed,
            "old": step.get("value"), "new": step.get("used") if healed else step.get("suggested"),
            "raw": step.get("origin_raw") or step.get("raw"), "variable": step.get("variable"),
            "position": step.get("position"), "locator_name": step.get("locator_name"),
            "group": step.get("group") or None,
            "source": step.get("source"), "line": step.get("line"), "page": step.get("where"),
            "page_changed": step.get("page_changed"), "limit": step.get("limit", False),
            "flow": step.get("flow"),
            "decision": {k: decision.get(k) for k in ("key", "selector", "score", "by", "reason", "candidates",
                                                      "asked", "usage", "element", "rejected", "trail")}
            if decision else None,
            "message": " ".join(str(message or "").split())[:1000],
            "shot": str(Path(shot).relative_to(self.records.folder)) if shot else None,
            "scan": str(Path(scan_file).relative_to(self.records.folder)) if scan_file else None,
            "mode": self.mode, "suite_source": self.suite_source, "root": os.getcwd(), "adapter": self.adapter,
            "attempt": self.attempt, "facts": facts or None, "frame": step.get("frame"),
            "gherkin": step.get("gherkin"), "library": step.get("library"),
        }
        if self.records is not None:
            entry = self.records.add(entry)
        if message:                         # a failure: the test's one failure record
            self.recorded = True
        return entry

    def note(self, step, text):
        """A line for the framework's own report (a Playwright annotation, a JUnit property); the step keeps its
        last one (the adapter reads it after the step)."""

        self.notes.append(text)
        if step is not None:
            step["note"] = text

    def warn_once(self, key, message):
        if key not in self.warned:
            self.warned.add(key)
            self.warn(message)
