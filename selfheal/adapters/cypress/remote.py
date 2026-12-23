"""
The engine for one Cypress run: started by js/plugin.js in Cypress's Node
process (python -m selfheal serve-cypress) and spoken to over its stdin
and stdout, one JSON object a line - the pipe of the Playwright adapter
(adapters/playwright/remote.py: the same requests and page calls). The
plugin passes each page call to the browser, where js/support.js answers
it on the application's window.

What differs from Playwright's:

    a step          a cy.get and the command after it: "click", "type",
                    "check", "select" ... or "expect" for an assertion
                    (should / and), "get" for anything else (ACTIONS)
    selectors       cy.get takes CSS (jQuery's): the scan's selectors are
                    turned into CSS or left out (to_cypress) - a role and
                    name, a text, an XPath have no cy.get form
    the wait        Cypress has waited its own timeout before the engine is
                    asked: the step's timeout is 0, no second wait
    records         one engine for the run: the earlier run's records are
                    archived when it opens (adapter "cypress")
"""

import os
import re

from selfheal import config as settings
from selfheal.adapters.playwright.driver import Driver
from selfheal.adapters.playwright.remote import RemotePage, Server, serve as serve_pipe


# ============================================================
# Configuration
# ============================================================

# Cypress commands after a cy.get, and what they act on (the kinds as playwright.actions).
ACTIONS = {
    "get": "any", "expect": "any", "click": "clickable", "dblclick": "clickable", "rightclick": "clickable",
    "type": "editable", "clear": "editable", "check": "checkable", "uncheck": "checkable", "select": "selectable",
    "selectFile": "any", "trigger": "any", "focus": "any", "blur": "any", "scrollIntoView": "any",
    "submit": "any", "invoke": "any", "its": "any",
}
NOT_CSS = re.compile(r"^(?:internal:|role=|text=|nth=|xpath=|//|\(//)|>>|:(?:has-text|text|text-is|text-matches|"
                     r"nth-match|left-of|right-of|above|below|near)\(", re.I)


def to_cypress(selector):
    """A scan selector (Playwright's forms) as one cy.get takes - CSS - or None when it has none."""

    selector = str(selector or "").strip()
    if selector.lower().startswith("css="):
        selector = selector[4:].strip()
    elif selector.lower().startswith("id="):
        selector = "#" + selector[3:].strip()
    if not selector or NOT_CSS.search(selector):
        return None
    return selector


def cypress_selectors(entries):
    """A scanned element's selectors, each as cy.get takes it; the others left out."""

    return [{**entry, "selector": to_cypress(entry.get("selector"))} for entry in entries or []
            if isinstance(entry, dict) and to_cypress(entry.get("selector"))]


# ============================================================
# The page
# ============================================================

class CypressPage(RemotePage):
    """The application's window in the Cypress browser, each call asked over the pipe (js/support.js answers)."""

    frame_hop = None                        # cy.get does not enter a frame

    def timeout(self):
        return float(self.step_timeout) if self.step_timeout is not None else 4.0

    def strict(self):
        return False                        # cy.get yields every element it matches

    def scan(self):
        found = super().scan()
        for element in (found or {}).get("elements") or []:
            for owner in (element, element.get("element") or {}):
                if owner.get("selectors"):
                    owner["selectors"] = cypress_selectors(owner["selectors"])
        return found

    def describe(self, selector):
        found = super().describe(selector)
        if found and (found.get("profile") or {}).get("selectors"):
            found["profile"]["selectors"] = cypress_selectors(found["profile"]["selectors"])
        return found


# ============================================================
# Serving the run
# ============================================================

class CypressServer(Server):
    def open(self, output_dir=None, root=None, mode=None):
        config = settings.load(os.environ.get("SELFHEAL_CONFIG") or None)
        if mode or os.environ.get("SELFHEAL_MODE"):
            config["mode"] = mode or os.environ["SELFHEAL_MODE"]
        settings.validate(config)
        # One engine for the whole run: the earlier run's records are archived here.
        self.driver = Driver(config, output_dir or "selfheal-output", adapter="cypress", warn=self.warn,
                             console=self.warn, archive=True, root=root)
        self.driver.actions = dict(ACTIONS)
        return {"mode": self.driver.mode, "actions": sorted(self.driver.actions)}

    def before(self, page, method, selector, **call):
        method = method if method in ACTIONS else "get"
        if not self.driver.checked(method, selector):
            return {"token": None, "used": selector, "fail_fast_ms": None, "healed": False}
        remote = CypressPage(self.link, page, call.get("timeout_s"))
        step = self.driver.before(remote, {"method": method, "selector": selector, **call})
        self.tokens += 1
        self.steps[self.tokens] = step
        return {"token": self.tokens, "used": step["used"], "healed": bool(step.get("healed")),
                "found": step.get("found"), "fail_fast_ms": int(remote.fail_fast * 1000) if remote.fail_fast else None,
                "note": step.pop("note", None)}


def serve(reader=None, writer=None):
    """Answers the Cypress plugin until it closes the pipe. Returns 0."""

    return serve_pipe(reader, writer, server_class=CypressServer)

