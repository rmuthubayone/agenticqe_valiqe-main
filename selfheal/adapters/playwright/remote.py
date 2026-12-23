"""
The engine for one Playwright (JavaScript / TypeScript) worker: started by
js/register.js in each worker (python -m selfheal serve-playwright) and
spoken to over its stdin and stdout, one JSON object a line. What the
step goes through is the driver's and the engine's (driver.py,
engine.py); the page it looks at is the worker's, asked over the same
pipe (RemotePage).

The same pipe serves the Java and .NET adapters (adapters/java,
adapters/dotnet): each test process starts one engine and opens it with
its own adapter name; a WebDriver's pages (Selenium for Java) are opened
with page "selenium" (RemoteSeleniumPage: the scan's selectors as
WebDriver locators).

The worker asks (a request; one at a time, each answered):
    {"id", "method": "open", "params": {"output_dir", "root", "mode"?, "adapter"?, "archive"?, "page"?}}
    {"id", "method": "start_test", "params": {"suite", "test", "source", "attempt"}}
    {"id", "method": "before", "params": {"page", "method", "selector", "state"?, "assertion"?, "negated"?,
                                          "timeout_s", "functions", "source", "line"}}
        -> {"token", "used", "fail_fast_ms", "healed", "note"}   run the action with "used"
    {"id", "method": "after", "params": {"token", "passed", "message"}} -> true or {"note"}
    {"id", "method": "end_test", "params": {"failed", "message"}} -> {"heals", "reused", ...}
    {"id", "method": "close", "params": {"write_report"}}
    answered {"id", "result"} or {"id", "error"}

While it answers "before", the engine asks the page (a call; the worker
answers it before anything else):
    {"call", "op": count | wait | evaluate | screenshot | settle | act | errors | pages | in_frame, "page",
     "params"}
    answered {"reply": call, "result"} or {"reply": call, "error"}

Everything else selfheal prints goes to stderr: stdout is the pipe's.
"""

import json
import os
import sys
import time
from pathlib import Path

from selfheal import config as settings
from selfheal.adapters.playwright.driver import Driver
from selfheal.adapters.robot_browser.selenium import to_selenium
from selfheal.page import ScriptPage


# ============================================================
# The pipe
# ============================================================

class Link:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.calls = 0

    def send(self, message):
        self.writer.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.writer.flush()

    def read(self):
        line = self.reader.readline()
        if not line:
            raise EOFError("the worker closed the pipe")
        return json.loads(line)

    def call(self, page, op, **params):
        """The worker's answer to a page call; raises RuntimeError with its error."""

        self.calls += 1
        number = self.calls
        self.send({"call": number, "op": op, "page": page, "params": params})
        while True:
            message = self.read()
            if message.get("reply") == number:
                if message.get("error"):
                    raise RuntimeError(message["error"])
                return message.get("result")


class RemotePage(ScriptPage):
    """The worker's page (selfheal.page), each call asked over the pipe."""

    frame_hop = "internal:control=enter-frame"         # frameLocator(...).locator(...)

    def __init__(self, link, page_id, timeout_s=None):
        self.link, self.page_id = link, page_id
        self.step_timeout = timeout_s
        self.fail_fast = None

    def ask(self, op, **params):
        return self.link.call(self.page_id, op, **params)

    def timeout(self):
        return float(self.step_timeout or 30.0)

    def strict(self):
        return True

    def count(self, selector):
        try:
            found = self.ask("count", selector=selector)
            return int(found) if found is not None else None
        except Exception:
            return None

    def wait_attached(self, selector, seconds):
        if seconds <= 0:
            return False
        try:
            return bool(self.ask("wait", selector=selector, ms=int(seconds * 1000)))
        except Exception:
            return False

    def set_timeout(self, seconds):
        earlier, self.fail_fast = self.fail_fast, seconds
        return ("fail_fast", earlier)

    def restore_timeout(self, earlier):
        if earlier is not None:
            self.fail_fast = earlier[1]

    def evaluate(self, selector, script, arg=None):
        try:
            return self.ask("evaluate", selector=selector, script=script, arg=arg)
        except Exception:
            return None

    def screenshot(self, path):
        try:
            return bool(self.ask("screenshot", path=str(path))) and path.exists()
        except Exception:
            return False

    def settle(self, seconds):
        try:
            return bool(self.ask("settle", ms=int(seconds * 1000)))
        except Exception:
            return False

    def errors(self):
        try:
            return self.ask("errors") or []
        except Exception:
            return []

    def page_count(self):
        try:
            return self.ask("pages")
        except Exception:
            return None

    def tab_ids(self):
        try:
            return self.ask("tabs")
        except Exception:
            return None

    def current_tab(self):
        return self.page_id

    def switch_to(self, tab_id):
        """This step's calls act on that page from now on (the test's code still holds its own page)."""

        if tab_id not in (self.tab_ids() or []):
            return False
        self.page_id = tab_id
        return True

    def in_frame(self, selector):
        try:
            return self.ask("in_frame", selector=selector)
        except Exception:
            return None

    def act(self, step):
        self.last_error = ""
        try:
            done = self.ask("act", step=step)
            if done is True:
                return True
            self.last_error = str(done or "")
            return False
        except Exception as error:
            self.last_error = str(error)[:400]
            return False


def as_webdriver(selector):
    """A scanned selector as a WebDriver locator the Java side runs (css=#pay, xpath=//a, id=pay), or None.
    The same as SeleniumLibrary's (to_selenium), written with "=": what selectors.evidence reads."""

    found = to_selenium(selector)
    if not found:
        return None
    strategy, value = found.split(":", 1)
    return f"{strategy}={value}"


def as_webdriver_all(selectors):
    return [{**entry, "selector": as_webdriver(entry.get("selector"))} for entry in selectors or []
            if isinstance(entry, dict) and as_webdriver(entry.get("selector"))]


class RemoteSeleniumPage(RemotePage):
    """
    A WebDriver's page (Selenium for Java), asked over the pipe: a
    locator is css=, xpath= or id= (as_webdriver), the first element it
    matches is used (not strict), frames are not entered, and the wait is
    the driver's implicit wait (none: 0).
    """

    frame_hop = None

    def timeout(self):
        return float(self.step_timeout) if self.step_timeout is not None else 0.0

    def strict(self):
        return False

    def scan(self):
        found = super().scan()
        for element in (found or {}).get("elements") or []:
            for owner in (element, element.get("element") or {}):
                if owner.get("selectors"):
                    owner["selectors"] = as_webdriver_all(owner["selectors"])
        return found

    def describe(self, selector):
        found = super().describe(selector)
        if found and (found.get("profile") or {}).get("selectors"):
            found["profile"]["selectors"] = as_webdriver_all(found["profile"]["selectors"])
        return found


class SeleniumDriver(Driver):
    """
    The driver for WebDriver steps (Selenium for Java): a selector written
    as a By call is named by what the call is assigned to (static final By
    CHECKOUT = By.id("checkout-old"): CHECKOUT) - evidence, as a locator
    file's key is for a selector written as a string.
    """

    def prepare(self, step):
        super().prepare(step)
        if step.get("variable"):
            return
        from selfheal.editors import code_locator
        from selfheal.locators import assigned_name

        place = code_locator.locate({"old": step.get("value"), "adapter": self.adapter, "source": step.get("source"),
                                     "line": step.get("line"), "root": str(self.root)}, self.config)
        if "error" in place:
            return
        try:
            text = Path(place["file"]).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return
        offset = sum(len(line) + 1 for line in text.split("\n")[:place["line"] - 1]) + place["column"]
        name = assigned_name(text, offset)
        if name:
            step["variable"] = step["locator_name"] = name


# ============================================================
# Serving one worker
# ============================================================

class Server:
    def __init__(self, link):
        self.link = link
        self.driver = None
        self.steps = {}
        self.tokens = 0
        self.page_class = RemotePage

    def warn(self, message):
        print(f"[selfheal] {message}", file=sys.stderr, flush=True)

    def open(self, output_dir=None, root=None, mode=None, adapter=None, archive=False, page=None):
        """adapter: the records' (default playwright-ts); archive: an earlier run's records moved to the history
        first (a runner with one engine and no reporter: Java, .NET); page "selenium": the pages are WebDrivers."""

        config = settings.load(os.environ.get("SELFHEAL_CONFIG") or None)
        if mode or os.environ.get("SELFHEAL_MODE"):
            config["mode"] = mode or os.environ["SELFHEAL_MODE"]
        settings.validate(config)
        self.page_class = RemoteSeleniumPage if page == "selenium" else RemotePage
        # Each worker has its own records file; the run's earlier records are archived once (the reporter; in Java
        # and .NET the first engine of the run, with archive).
        made = SeleniumDriver if page == "selenium" else Driver
        self.driver = made(config, output_dir or "selfheal-output", adapter=adapter or "playwright-ts",
                           warn=self.warn, console=self.warn, archive=bool(archive), root=root)
        return {"mode": self.driver.mode, "actions": sorted(self.driver.actions)}

    def start_test(self, suite, test, source=None, attempt=None):
        self.driver.start_test(suite, test, source, attempt)
        return True

    def before(self, page, method, selector, **call):
        if not self.driver.checked(method, selector):
            return {"token": None, "used": selector, "fail_fast_ms": None, "healed": False}
        remote = self.page_class(self.link, page, call.get("timeout_s"))
        step = self.driver.before(remote, {"method": method, "selector": selector, **call})
        self.tokens += 1
        self.steps[self.tokens] = step
        return {"token": self.tokens, "used": step["used"], "healed": bool(step.get("healed")),
                "fail_fast_ms": int(remote.fail_fast * 1000) if remote.fail_fast else None,
                "note": step.pop("note", None)}

    def after(self, token, passed, message=""):
        """True; or {"note"}: the failure's kind, for the test's annotations."""

        step = self.steps.pop(token, None)
        if step is not None:
            self.driver.after(step, passed, message)
            if step.get("note"):
                return {"note": step["note"]}
        return True

    def end_test(self, failed, message=""):
        counts = self.driver.end_test(failed, message)
        return {k: counts[k] for k in ("heals", "reused", "flowed", "stop")}

    def close(self, write_report=False):
        if self.driver is not None:
            self.driver.close(write_report=write_report)
        return True

    def handle(self, message):
        method, params = message.get("method"), message.get("params") or {}
        if method not in ("open", "start_test", "before", "after", "end_test", "close"):
            raise ValueError(f"no method {method!r}")
        if method != "open" and self.driver is None:
            raise ValueError("the run is not open")
        return getattr(self, method)(**params)


def serve(reader=None, writer=None, server_class=Server):
    """Answers one worker until it closes the pipe (see the module docstring). Returns 0.
    server_class: another adapter's server on the same pipe (adapters/cypress/remote.py)."""

    if reader is None and writer is None:
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", newline="\n")     # the worker writes UTF-8, whatever the OS
            except (AttributeError, ValueError):
                pass
    writer = writer or sys.stdout
    if writer is sys.stdout:
        sys.stdout = sys.stderr             # anything printed is not the pipe's
    link = Link(reader or sys.stdin, writer)
    server = server_class(link)
    while True:
        try:
            message = link.read()
        except (EOFError, ValueError):
            break
        if "id" not in message:
            continue                        # a late reply nobody waits for
        started = time.time()
        try:
            link.send({"id": message["id"], "result": server.handle(message)})
        except Exception as error:          # an engine error is the worker's to report, never a crash here
            link.send({"id": message["id"], "error": f"{type(error).__name__}: {error}",
                       "seconds": round(time.time() - started, 3)})
    server.close()
    return 0
