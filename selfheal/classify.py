"""
Classify: why a step failed, by deterministic rules (no model).

The kinds (a script that passed before is failing now):

    1a  flow        the element is gone and the page is not the page the
                    step passed on: the application's flow changed - a
                    person confirms a new flow, else it is a bug
    1b  locator     the element is still there under another selector
                    (healed), or the selector matched nothing / several
                    on the page the step passed on
    1c  timing      a slow page or a flaky one: the element came late, a
                    timeout with nothing else wrong
    1d  bug         the page shows an error, the server answered 500 or
                    404, or a check failed with errors on the page
    1e  data        the page or the message says the test data is used
                    up, expired or refused
    1f  infra       the environment: network, DNS, connection refused, a
                    gateway (502 / 503 / 504), the browser crashed or
                    closed - environment=True (config retry runs the test
                    again)
    1g  auth        the sign-in: the server answered 401 / 403, the page
                    says the session expired, or the test was sent to a
                    sign-in page it did not pass on
    1h  overlay     a popup, banner or dialog covers the element (one
                    selfheal could not close - config overlays)
    1i  expected    a check failed on an element that is there, and the
                    page shows no error: the value changed - on purpose
                    (update the expected value) or a bug, a person says
    1j  context     the element is in a frame, a new tab or a shadow root
                    the selector does not reach
    1k  order       the test passed after another test and runs after a
                    different one now: it depends on what an earlier test
                    left (data, a signed-in session, a page)
    5   code        the script itself: a keyword or variable missing,
                    wrong arguments, an import that fails
    unknown         none of the above

Facts the engine knows (all optional): element_found (the step's
selector matched one element), healed, waited (the element appeared
after the extra wait), page_changed (the page differs from the
baseline's), is_check (an assertion), page_text (the page's text), and
the page's facts (page.facts(): what it can tell beyond its text):

    status          the page's own HTTP status (navigation)
    failed          [{"url", "status"}] requests the page made that failed (4xx, 5xx)
    errors          the page's uncaught script errors and console errors
    login           the page has a password field and a sign-in address
    in_frame        the selector matches an element inside a frame
    pages           how many pages (tabs) the test's browser has more than when the test began
    shadow          the page has shadow roots and the selector is an XPath (it does not enter them)
    order_changed   {"before", "now"}: the test that ran before it when it passed, and now
    missing_value   {"value", "url"}: the value the step acts on (a record reference, a number)
                    is on no element of the page (match.py) - test data, never healed to another

Usage:
    from selfheal.classify import classify
    kind = classify(message, config, element_found=False, page_changed=True, facts={"status": 401})
    kind -> {"kind": "1g", "name": "sign-in or session", "reason": "...", "environment": False}
"""

import re


# ============================================================
# Kinds
# ============================================================

FLOW, LOCATOR, WAIT, BUG, DATA, INFRA, AUTH, OVERLAY, EXPECTED, CONTEXT, ORDER, CODE, UNKNOWN = (
    "1a", "1b", "1c", "1d", "1e", "1f", "1g", "1h", "1i", "1j", "1k", "5", "unknown")
NAMES = {FLOW: "flow change", LOCATOR: "locator change", WAIT: "slow or flaky page",
         BUG: "application bug", DATA: "test data", INFRA: "environment (infrastructure)",
         AUTH: "sign-in or session", OVERLAY: "popup covering the element", EXPECTED: "expected value changed",
         CONTEXT: "frame, tab or shadow DOM", ORDER: "test order", CODE: "code issue", UNKNOWN: "unknown"}
# What may be done about each: healed during the run, or reported for a person.
HEALABLE = (LOCATOR, WAIT, OVERLAY)
# The kinds config retry may run a test again for (retry.kinds names them so).
RETRY_NAMES = {INFRA: "environment", WAIT: "timing", AUTH: "auth"}

CODE_PATTERNS = re.compile(
    r"No keyword with name|Variable '[^']*' not found|Resolving variable|Importing (?:library|resource|variable)"
    r"|Resource file .* does not exist|expected \d+(?: to \d+)? arguments?, got|Invalid argument specification"
    r"|Non-existing (?:variable|setting)|Keyword name cannot be empty|Multiple keywords with name"
    r"|got multiple values for argument|missing value for argument|Invalid selector|Unexpected token"
    r"|is not a valid selector|SyntaxError|is not a function|Cannot read propert(?:y|ies) of (?:undefined|null)"
    r"|NameError|AttributeError: '", re.I)
CRASH_PATTERNS = re.compile(
    r"Target (?:page, context or browser|closed)|has been closed|Browser closed|browser has disconnected"
    r"|Target crashed|Page crashed|Protocol error|Connection closed|socket hang up|ECONNRESET"
    r"|Could not connect to the playwright process|grpc|worker process exited|Executable doesn't exist", re.I)
OVERLAY_PATTERNS = re.compile(
    r"intercepts pointer events|Other element would receive the click|element click intercepted"
    r"|is obscured|covered by", re.I)
FRAME_PATTERNS = re.compile(r"Frame was detached|frame got detached|Execution context was destroyed", re.I)
LOCATOR_PATTERNS = re.compile(
    r"waiting for (?:locator|selector)|strict mode violation|resolved to \d+ elements|element is not attached"
    r"|element is not visible|element is not enabled|element is outside of the viewport|No element found"
    r"|Could not find element|not found|did not match any elements|no such element|Unable to locate element", re.I)
ASSERTION_PATTERNS = re.compile(
    r"\bshould (?:not )?(?:be|contain|start with|end with|match|validate|equal)\b|!=|\bnot greater\b"
    r"|\bnot less\b|does not contain|does not match|\bExpected\b.*\b(?:Received|but (?:was|got))\b"
    r"|toHave\w+|toBe\w*|toContain\w*|expected to (?:have|be|contain|match)|Actual value:|AssertionError"
    r"|assert ", re.I)
TIMEOUT_PATTERNS = re.compile(r"Timeout \d+ms exceeded|TimeoutError|timed out|Navigation timeout", re.I)
GATEWAY = (502, 503, 504)
SIGN_IN = (401, 403, 407)


# ============================================================
# Facts
# ============================================================

def found_word(text, wordlist):
    """The first of the words (lower case) the text holds, or None."""

    text = str(text or "").lower()
    return next((word for word in wordlist or [] if word and word in text), None)


def result(kind, reason, environment=False):
    return {"kind": kind, "name": NAMES[kind], "reason": reason, "environment": environment}


def short(url):
    """A request's address without its query, shortened for a reason."""

    url = re.split(r"[?#]", str(url or ""))[0]
    return url if len(url) <= 80 else "..." + url[-77:]


def statuses(facts):
    """[(status, what)]: the page's own status, then the requests that failed, newest last."""

    found = []
    if isinstance(facts.get("status"), int) and facts["status"] >= 400:
        found.append((facts["status"], "the page"))
    for request in facts.get("failed") or []:
        try:
            found.append((int(request.get("status")), f"a request ({short(request.get('url'))})"))
        except (TypeError, ValueError):
            continue
    return found


def first_status(facts, wanted):
    """'the page answered 503' for the first status in wanted, or None."""

    for status, what in statuses(facts):
        if wanted(status):
            return f"{what} answered {status}"
    return None


# ============================================================
# Classify
# ============================================================

def classify(message, config, element_found=None, healed=False, waited=False, page_changed=None,
             is_check=False, page_text="", facts=None):
    """The failure's kind (see the module docstring)."""

    message = " ".join(str(message or "").split())
    words = config.get("words") or {}
    facts = facts or {}

    if healed:
        return result(LOCATOR, "the element was found under another selector")
    if waited:
        return result(WAIT, "the element appeared after a longer wait")
    if CODE_PATTERNS.search(message):
        return result(CODE, f"the script: {CODE_PATTERNS.search(message).group(0)}")

    # The environment: the message, then what the server answered.
    environment = found_word(message, words.get("environment"))
    if environment:
        return result(INFRA, f"the environment: '{environment}'", environment=True)
    if CRASH_PATTERNS.search(message):
        return result(INFRA, f"the browser or its connection: '{CRASH_PATTERNS.search(message).group(0)}'",
                      environment=True)
    gateway = first_status(facts, lambda s: s in GATEWAY)
    if gateway:
        return result(INFRA, f"the environment: {gateway}", environment=True)

    # The sign-in: a 401 / 403, the words of an expired session, a sign-in page the step did not pass on.
    refused = first_status(facts, lambda s: s in SIGN_IN)
    if refused:
        return result(AUTH, f"the sign-in: {refused}")
    auth = found_word(message, words.get("auth")) or found_word(page_text, words.get("auth"))
    if auth:
        return result(AUTH, f"the sign-in: the page or message says '{auth}'")
    if facts.get("login") and page_changed:
        return result(AUTH, "the test was sent to a sign-in page: the session ended or the sign-in failed")

    data = found_word(message, words.get("data")) or found_word(page_text, words.get("data"))
    if data:
        return result(DATA, f"the test data: the page or message says '{data}'")

    if OVERLAY_PATTERNS.search(message) or facts.get("covered"):
        what = facts.get("covered") or OVERLAY_PATTERNS.search(message).group(0)
        return result(OVERLAY, f"something covers the element: {what}")

    bug = found_word(page_text, words.get("bug"))
    if bug:
        return result(BUG, f"the page shows an error: '{bug}'")
    if facts.get("status") == 404:
        return result(BUG, "the page answered 404 (not found)")
    server = first_status(facts, lambda s: s >= 500)
    if server:
        return result(BUG, f"the server failed: {server}")

    checked = is_check or ASSERTION_PATTERNS.search(message)
    if checked and element_found is not False:
        errors = [e for e in facts.get("errors") or [] if e]
        if errors:
            return result(BUG, f"the check failed and the page has errors: {str(errors[0])[:160]}")
        if element_found or not LOCATOR_PATTERNS.search(message):
            return result(EXPECTED, "the check failed on an element that is there and the page shows no error: "
                                    "the value changed - on purpose (update the expected value) or a bug")

    missing = element_found is False or LOCATOR_PATTERNS.search(message)
    if missing or FRAME_PATTERNS.search(message):
        context = context_of(message, facts)
        if context:
            return result(CONTEXT, context)
    if missing and facts.get("missing_value"):
        value = facts["missing_value"]
        return result(DATA, f"the value '{value.get('value')}' the step acts on is not on the page "
                            f"({value.get('url') or 'its address unknown'}): an element showing another value "
                            "is never used in its place")
    if missing:
        order = facts.get("order_changed")
        if order:
            before = f"after '{order['before']}'" if order.get("before") else "first in its run"
            now = f"after '{order['now']}'" if order.get("now") else "first"
            return result(ORDER, f"it passed when it ran {before} and failed running {now}: it may depend on "
                                 "what an earlier test left (data, a session, a page)")
        if page_changed:
            return result(FLOW, "the element is gone and the page is not the one the step passed on")
        return result(LOCATOR, "the selector matched no element (or several), and no similar element was found")
    if TIMEOUT_PATTERNS.search(message):
        return result(WAIT, "a timeout")
    return result(UNKNOWN, message[:200] or "no message")


def context_of(message, facts):
    """Why the selector does not reach the element (a frame, a tab, a shadow root), or None."""

    if facts.get("in_frame"):
        return f"the element is inside a frame ({facts['in_frame']}): the selector does not enter it"
    if FRAME_PATTERNS.search(message):
        return f"the frame the step acted in went away: {FRAME_PATTERNS.search(message).group(0)}"
    if facts.get("pages"):
        return (f"the test's browser opened {facts['pages']} new tab(s): the element may be there, not on the "
                "page the step acts on")
    if facts.get("shadow"):
        return "the page has shadow roots and the selector is an XPath, which does not enter them"
    return None
