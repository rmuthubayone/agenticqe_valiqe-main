"""
Describe: a missing step a person wrote in plain words, done on the live
page by Claude through selfheal's tools, which finds each element's
selector. The steps it did are kept as a flow answer (flows.py), so
Accept writes them as Robot code and later runs do them again without
Claude.

A person writes it in the report (selfheal review: "Describe the missing
step") or on the ask page; it is kept in <state_dir>/flows.json as
{"answer": "described", "text", ...} under the failing step's key. When
a run reaches that step and its element is not there:

    1. the page is scanned; Claude Code (providers.claude_mcp's command,
       model and account) gets the person's words, the failing step and
       the page's elements, best matching the words first
    2. it works with find_elements, element_details, do_step (one click,
       fill, select or key press on an element of the scan, done here on
       the live page, which is scanned again) and finish or give_up
    3. done when the failing step's element is on the page: the steps
       done, each with its element's best selector (selectors.best), are
       the answer's steps, the person's words its documentation

Claude acts only on elements of the scan through those four actions: it
never opens an address or runs a script, and the run refuses an action
the description does not ask for (Doer.outside: describe.guarded_words,
values not in the description). At most describe.max_steps
steps; the run waits at most describe.timeout_s.

Usage:
    describer = Describer(config); describer.available() -> None or why not
    result = describer.resolve(text, step, page)
    result -> {"ok", "steps", "name", "reason", "usage", "trail"}
"""

import re
import time

from selfheal import config as settings
from selfheal import flows
from selfheal.match import case_elements, ranked
from selfheal.page import Tabs
from selfheal.selectors import best


# ============================================================
# Configuration
# ============================================================

from selfheal.flows import ACTIONS  # noqa: E402  (click, fill, select, press, check, uncheck, hover)
SETTLE_S = 30.0             # an action's page loading
SETTLE_START_S = 0.4        # before it: a click's new page starts loading
GOAL_WAIT_S = 3.0           # the failing step's element, after each action
TOP = 12                    # elements shown in the first prompt


def plain(text):
    """Lower-case words, punctuation as spaces: "Delete-all!" -> "delete all"."""

    return " ".join(re.sub(r"[^\w$@.{}+-]+|(?<!\w)[.-]|[.-](?!\w)", " ", str(text or "").lower()).split())


def elements_of(scan, text):
    """The scan's elements, those whose words are the description's first: (ranking, the tools' element list)."""

    ranking, _ = ranked({"naming": text, "value": "", "kind": "any"}, scan or {})
    return ranking, case_elements(ranking)


def keyword_name(name):
    """A Robot keyword name from what Claude gave: words only, Title Case; '' when none."""

    words = re.sub(r"[^\w\s]", " ", str(name or "")).split()[:8]
    return " ".join(w[:1].upper() + w[1:] for w in words)


# ============================================================
# The actions, on the live page
# ============================================================

class Doer:
    """The run's side of do_step: each action Claude asks for, done on the page, the page scanned again."""

    def __init__(self, page, target, text, max_steps, guarded=()):
        self.page, self.target, self.text, self.max_steps = page, target, text, max_steps
        self.guarded = [plain(w) for w in guarded or () if plain(w)]
        self.steps = []
        self.by_key = {}
        self.tabs = Tabs(page)      # a step that opens a tab: the next ones are done there (SH-19)

    def scan(self):
        scan = self.page.scan()
        ranking, elements = elements_of(scan, self.text) if scan else ([], [])
        self.by_key = {candidate["key"]: candidate for candidate in ranking}
        return elements

    def goal(self, wait=GOAL_WAIT_S):
        """True when the failing step's element is on the page."""

        if not self.page.wait_attached(self.target, wait):
            return False
        count = self.page.count(self.target)
        return count == 1 or bool(count and not self.page.strict())

    def outside(self, profile, action, value):
        """
        Why the action is not one the person described (None: it is): its
        element is named with a guarded word (describe.guarded_words) the
        description does not have, or the value to type or choose is not in
        the description. Words on the page never widen what Claude may do.
        """

        said = f" {plain(self.text)} "
        attributes = profile.get("attributes") or {}
        named = [profile.get(f) for f in flows.NAME_FIELDS] + [attributes.get("aria-label"), attributes.get("value")]
        name = f" {plain(' '.join(str(n or '') for n in named)).replace('-', ' ')} "
        words_said = said.replace("-", " ")
        for word in self.guarded:
            if f" {word} " in name and f" {word} " not in words_said:
                return (f"refused: the element is named '{word}', which the person's description does not ask "
                        "for. Do only the steps described, or give_up")
        if action in ("fill", "select") and plain(value) and f" {plain(value)} " not in said:
            return ("refused: that value is not in the person's description. Type or choose only values the "
                    "description gives, or give_up")
        return None

    def act(self, request):
        """{"key", "action", "value", "key_name"} -> {"ok", "why"} or {"ok", "done", "page", "goal", "elements"}."""

        if len(flows.element_steps(self.steps)) >= self.max_steps:
            return {"ok": False, "why": f"the limit of {self.max_steps} steps is used"}
        action = request.get("action")
        if action not in ACTIONS:
            return {"ok": False, "why": f"the action is one of {', '.join(ACTIONS)}"}
        candidate = self.by_key.get(str(request.get("key")))
        if candidate is None:
            return {"ok": False, "why": "no such element on the page now (it changed: use find_elements again)"}
        outside = self.outside(candidate["profile"], action, request.get("value"))
        if outside:
            return {"ok": False, "why": outside}
        selector = best(candidate["selectors"])
        if not selector:
            return {"ok": False, "why": "that element has no usable unique selector: choose another"}
        count = self.page.count(selector)
        if count != 1:
            return {"ok": False, "why": f"its selector {selector} matches {count if count is not None else 'no'} "
                                        "elements on the page"}
        profile = candidate["profile"]
        step = {"action": action, "selector": selector, "name": flows.name_of(profile), "page": self.page.where(),
                "fingerprint": flows.fingerprint(profile)}
        if action in ("fill", "select"):
            step["value"] = "" if request.get("value") is None else str(request["value"])
            step["secret"] = str(profile.get("type") or "").lower() == "password"
        if action == "press":
            step["key"] = str(request.get("key_name") or "Enter")
        if not self.page.act(step):
            error = getattr(self.page, "last_error", "")
            return {"ok": False, "why": f"the {action} on {selector} could not be done"
                                        + (f": {error}" if error else "")}
        self.steps.append(step)
        time.sleep(SETTLE_START_S)
        moved = self.tabs.follow()
        if moved:
            self.steps.append({"action": flows.TAB, "to": moved, "selector": "", "name": "", "page": {}})
        self.page.settle(SETTLE_S)
        goal = self.goal()
        elements = self.scan()
        done = f"{action} {step['name'] or selector}" + (f" = {step['value']!r}" if "value" in step and
                                                        not step.get("secret") else "")
        if moved:
            done += " (it opened a new tab: the page is that tab now)" if moved == "new" else \
                " (its tab closed: the page is the first tab again)"
        return {"ok": True, "done": done, "page": self.page.where(), "goal": goal, "elements": elements}


# ============================================================
# One description, resolved
# ============================================================

class Describer:
    def __init__(self, config):
        self.config = config
        # The layer that does it (describe.provider): Claude Code (claude_mcp) or the Claude API (anthropic_tools).
        self.provider = config["describe"].get("provider") or "claude_mcp"
        self.settings = {**(config["providers"].get(self.provider) or {}),
                         "max_turns": config["describe"]["max_turns"], "timeout_s": config["describe"]["timeout_s"]}

    def model(self):
        if self.provider == "anthropic_tools":
            from selfheal.models.anthropic_api import AnthropicTools
            return AnthropicTools(self.settings)
        from selfheal.models.claude_mcp import ClaudeMcp
        return ClaudeMcp(self.settings)

    def available(self):
        """None, or why a description cannot be done (turned off, no Claude Code)."""

        if not self.config["describe"].get("enabled", True):
            return "describe.enabled is off"
        return self.model().available()

    def resolve(self, text, step, page, popen=None):
        """Does the described steps on the page (see the module docstring)."""

        doer = Doer(page, step["value"], text, int(self.config["describe"]["max_steps"]),
                    self.config["describe"].get("guarded_words", settings.DEFAULTS["describe"]["guarded_words"]))
        elements = doer.scan()
        where = page.where()
        empty = {"usage": {}, "trail": [], "steps": [], "name": "", "ok": False}
        if not elements:
            return {**empty, "reason": "the page could not be scanned"}
        case = {
            "task": "steps", "instruction": text, "max_steps": int(self.config["describe"]["max_steps"]),
            "step": {"keywords": step.get("keywords"), "action": step.get("keyword"), "selector": step.get("value"),
                     "variable": step.get("variable")},
            "page": where, "elements": elements, "top": [{**e["shown"], "score": e["score"]} for e in elements[:TOP]],
        }
        kwargs = {"popen": popen} if popen else {}
        result = self.model().solve(case, None, act=doer.act, **kwargs)
        answer = result.get("answer") or {}
        out = {"usage": result.get("usage") or {}, "trail": result.get("trail") or [], "steps": doer.steps,
               "tabs": doer.tabs}
        if doer.goal(wait=0.5 if answer.get("done") is None else GOAL_WAIT_S):
            name = keyword_name(answer.get("name")) or flows.suggested_name(doer.steps, where.get("title"))
            return {**out, "ok": True, "name": name, "reason": str(answer.get("reason") or "")}
        if answer.get("selected_key") == "NO_MATCH":
            reason = f"Claude could not do it: {answer.get('reason') or 'no reason given'}"
        elif answer.get("done"):
            reason = "Claude finished, but the step's element is not on the page"
        else:
            reason = result.get("error") or "Claude neither finished nor gave up"
        if doer.steps:
            reason += f" (after {len(doer.steps)} step(s) on the page)"
        return {**out, "ok": False, "name": "", "reason": reason}
