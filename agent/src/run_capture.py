"""
Run capture: a Robot Framework listener that scans the live page where a
test's step fails, for the orchestrator's discovery runs (--discover):
the page the test could not get past, reached with the test's own
steps and data, becomes a state of the crawl (crawl_scans.save_captured)
and the test is built again from it.

The first step of the test body that fails (a call of the test body:
setup and teardown aside, a soft check that fails inside its step does
not count) is captured once, before the test's teardown closes the
browser: the scan (the crawler's scan code, agent/src/scan_page/, run in
the page through the Browser library's Evaluate JavaScript, as
page_scanner.py runs it through Playwright), a full-page screenshot and
the page's URL. Nothing on the page is clicked or typed. A test whose
body passes has the page it ended on captured the same way ("at_end"),
before its teardown: a partial build's test (the steps before one that
could not be built) ends on the page that step needs.

A step whose element something else covered (Playwright: "... intercepts
pointer events") also gets the popup in front and its close control, found
as the crawler finds them (crawler.py _POPUP_SCRIPT, the application's
popup_words and deny_actions from <folder>/popup_words.json when the
orchestrator wrote it): "covered" {"popup", "control" (named as a
generated click looks for it, None when no control reads like a close),
"controls" (the popup's other controls, for a model to choose from)}.

    <folder>/scan.json         the scan, in the crawler's format
    <folder>/screenshot.png    the page as the test saw it
    <folder>/capture.json      {"url", "keyword", "call" (its place in the test body), "message", "at", "covered"?,
                                "at_end"?, "setup_failed"? (no scan: the body never ran)}

Usage (the orchestrator adds it to a discovery run):
    python -m robot --listener "agent\\src\\run_capture.py;<folder>" ... <suite>.robot
"""

import json
import re
import time
from pathlib import Path

from crawler import _POPUP_SCRIPT, _TEXT_PASS_SCRIPT, _popup_words, add_text_entries, text_pass_options
import secret_values
from page_scanner import RECORDER_VERSION, SCAN_OPTIONS, scan_sources


# ============================================================
# Configuration
# ============================================================

CAPTURE_FILE = "capture.json"
SCAN_FILE = "scan.json"
SCREENSHOT = "screenshot"          # Take Screenshot adds .png
BROWSER = "Browser"                # the Browser library's name in the suite
WORDS_FILE = "popup_words.json"    # {"popup_words", "deny_actions", "text_pass"} of the application's crawl config
COVERED = re.compile(r"intercepts pointer events", re.I)
MAX_CONTROLS = 30
# A step that failed at once (a step not built, a check of an element that is not there) has its page captured
# once the page has had this long since the step began: a page still updating itself (a status it polls) shows
# what it settles on, as a check that waits would have seen it (capture.ts: CAPTURE_SETTLE_MS).
CAPTURE_SETTLE_S = 5.0

# The controls of the popup the crawler's script marked (data-crawler-popup
# / data-crawler-close = token), named as a generated click names them
# (robot_generator.UNCOVER_SCRIPT: aria-label, else its text, else value).
CONTROLS_SCRIPT = (
    '(token) => { const norm = (s) => (s || "").toLowerCase().split(/[ ]+/).join(" ").trim(); '
    "const name = (c) => norm(c.getAttribute(\"aria-label\") || c.innerText || c.value); "
    "const popup = document.querySelector(`[data-crawler-popup=\"${token}\"]`); "
    "const close = document.querySelector(`[data-crawler-close=\"${token}\"]`); "
    "const controls = popup ? Array.from(popup.querySelectorAll("
    "\"button, a, [role=button], input[type=button], input[type=submit]\"))"
    ".filter((c) => c.getClientRects().length).map(name).filter((n) => n && n.length <= 40) : []; "
    "return { control: close ? name(close) || null : null, controls: Array.from(new Set(controls)) }; }"
)


def scan_script(app="app", page_name=None, build="run"):
    """
    The scan as one JavaScript function for Evaluate JavaScript: the scan
    code loaded once (each file in its own scope, as page_scanner.inject
    loads them), then the page scanned; returns the scan as JSON text.
    """

    load = "".join(f"(() => {{\n{source}\n}})();\n" for source in scan_sources())
    args = {"app": app, "page": page_name, "build": build, "role": None, "recorderVersion": RECORDER_VERSION}
    return (
        "() => {\n"
        "if (!(self.__recProfile && self.__agentScanFile)) {\n" + load + "}\n"
        f"const result = self.__recProfile.scanPage({json.dumps(SCAN_OPTIONS)});\n"
        f"return JSON.stringify(self.__agentScanFile.buildScan({{ result, ...{json.dumps(args)} }}).scan);\n"
        "}"
    )


# ============================================================
# Listener
# ============================================================

class run_capture:
    """The listener (named after its module, so Robot passes it the folder)."""

    ROBOT_LISTENER_API_VERSION = 3

    def __init__(self, folder):
        self.folder = Path(folder)
        self.depth = 0
        self.call = -1
        self.captured = False
        self.failed = False
        self.started = time.monotonic()

    def start_test(self, data, result):
        self.depth, self.call, self.captured, self.failed = 0, -1, False, False

    def start_keyword(self, data, result):
        self.depth += 1
        if self.depth == 1:
            self.started = time.monotonic()
        if self.depth == 1 and result.type == "TEARDOWN":
            self.body_ended()
        elif self.depth == 1 and result.type != "SETUP":
            self.call += 1

    def end_keyword(self, data, result):
        try:
            if self.depth == 1 and result.status == "FAIL" and result.type == "SETUP":
                # The body never ran: no page it ended on, nor a step of it that failed (BUG-62).
                self.failed = self.captured = True
                self.setup_failed(result)
            elif self.depth == 1 and result.status == "FAIL" and result.type != "TEARDOWN":
                self.failed = True
                if not self.captured:
                    self.captured = True
                    left = CAPTURE_SETTLE_S - (time.monotonic() - self.started)
                    if left > 0:
                        time.sleep(left)        # the browser runs on: the page goes on updating itself
                    self.capture(result)
        finally:
            self.depth -= 1

    def end_test(self, data, result):
        self.body_ended()

    def body_ended(self):
        """A body that passed: the page the test ended on, once (before a teardown, else at the test's end)."""

        if not self.captured and not self.failed:
            self.captured = True
            self.capture(None)

    def setup_failed(self, result):
        """
        A failed setup: capture.json says so, with no scan (a scan left by an
        earlier test of the suite removed), so no page is saved for a step.
        """

        self.folder.mkdir(parents=True, exist_ok=True)
        for stale in (SCAN_FILE, SCREENSHOT + ".png"):
            (self.folder / stale).unlink(missing_ok=True)
        message = " ".join(str(result.message).split())[:500]
        record = {"keyword": result.name, "call": -1, "message": message, "setup_failed": True,
                  "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                  "error": f"the test's setup ({result.name}) failed: its steps never ran"}
        (self.folder / CAPTURE_FILE).write_text(json.dumps(secret_values.redact(record), indent=2), encoding="utf-8")

    # -------------------------------------------------------- capture

    def capture(self, result):
        """
        Scans the page, takes its screenshot; a capture that fails says why
        in capture.json. result: the failing keyword, None for the page a
        passing body ended on ("at_end").
        """

        from robot.libraries.BuiltIn import BuiltIn

        self.folder.mkdir(parents=True, exist_ok=True)
        if result is None:
            record = {"keyword": None, "call": self.call, "message": "", "at_end": True}
        else:
            record = {"keyword": result.name, "call": self.call,
                      "message": " ".join(str(result.message).split())[:500]}
        record["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            browser = BuiltIn().get_library_instance(BROWSER)
            record["url"] = browser.get_url()
            scan = json.loads(browser.evaluate_javascript(None, scan_script()))
            scan = self.text_pass(browser, scan)
            # Password fields blanked and the application's known secrets hidden, as a crawl writes a scan.
            scan = secret_values.clean_scan(scan, self.config())
            (self.folder / SCAN_FILE).write_text(json.dumps(scan, ensure_ascii=False), encoding="utf-8")
            try:
                browser.take_screenshot(filename=str(self.folder / SCREENSHOT), fullPage=True)
            except Exception as error:      # the scan is what counts; a screenshot is for a person
                record["screenshot_error"] = str(error)[:200]
            if result is not None and COVERED.search(str(result.message)):      # the whole call log: said late in it
                record["covered"] = self.covering(browser)
        except Exception as error:
            record["error"] = f"{type(error).__name__}: {str(error)[:300]}"
        (self.folder / CAPTURE_FILE).write_text(json.dumps(secret_values.redact(record), indent=2), encoding="utf-8")

    def config(self):
        """The application's crawl config as the orchestrator wrote it (WORDS_FILE), {} without it."""

        try:
            return json.loads((self.folder / WORDS_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def text_pass(self, browser, scan):
        """
        The scan with the page's short plain texts, as the crawler adds them
        (crawler.add_text_pass): a value a step reads or checks - a status, a
        customer number - is no control, and the scan leaves it out.
        """

        config = self.config().get("text_pass") or {}
        if config.get("text_pass", True) is False or not scan.get("elements"):
            return scan
        args, options = {"app": "app", "page": None, "build": "run"}, text_pass_options(config)
        try:
            entries = json.loads(browser.evaluate_javascript(None, _TEXT_PASS_SCRIPT, arg=[args, options]))
        except Exception:       # the scan is what counts
            return scan
        return add_text_entries(scan, entries, options)

    def covering(self, browser):
        """The popup in front and its close control (see the module's docstring), or {"error"}."""

        config = self.config()
        try:
            found = browser.evaluate_javascript(None, _POPUP_SCRIPT.strip(), arg={"words": _popup_words(config)})
            if not found or not found.get("token"):
                return {"popup": None, "control": None, "controls": [],
                        "error": f"no popup in front{': an overlay' if (found or {}).get('overlay') else ''}"}
            named = browser.evaluate_javascript(None, CONTROLS_SCRIPT, arg=found["token"]) or {}
        except Exception as error:
            return {"popup": None, "control": None, "controls": [], "error": f"{type(error).__name__}: {str(error)[:200]}"}
        control = named.get("control") if found.get("control") else None
        return {"popup": found.get("popup"), "control": control, "consent": bool(found.get("consent")),
                "controls": (named.get("controls") or [])[:MAX_CONTROLS]}
