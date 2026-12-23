"""
Playwright (Python) runtime of the generated tests in Apps/<app>/playwright-py/:
the browser session and the action layer the page classes use (the Web ...
keywords of Resources/Web/Web.resource, in Python).

    with session() as page:                 a browser, a new context, a page
        home = ShopHomePage(page)           a page class (pages/*.py)
        home.open_application()

The selectors are the locator files' own (Playwright selectors, iframes
joined with >>>), so they behave as in the Robot tests.

Written by agent/src/framework_publisher.py from
agent/src/script_support/ - do not edit the published copy by hand.
"""

import json
import os
import re
import time
import weakref
from pathlib import Path
from contextlib import contextmanager

from web_common import (
    RESULTS_DIR, TIMEOUT_MS, app_url, channel_of, current_browser, fallback_selectors, headless, launch_args, viewport_of,
    overlay_controls, selector_chain, is_secret, remember_secret, record_typed_secret,
    regex_escape, session_path, should_be, should_compare, should_contain, should_not_contain, number_in,
    split_frames, start_path, upload_path, value_only,
    wait_until, masked, screenshots_disabled,
)

# What the browser itself shows a test, one record per browser context (every page class of the test shares it): the
# tab the test is in and those it came from, the alert box made ready for the next step, the downloads seen.
_BROWSING = weakref.WeakKeyDictionary()


def _secret_field(element):
    """Whether a field takes a secret: a password field, or its selector names one (the shared rule)."""

    if is_secret(str(element).split(" selector=", 1)[-1]):     # the selector, not the page's address
        return True
    try:
        return str(element.first.get_attribute("type", timeout=1000) or "").lower() == "password"
    except Exception:
        return False


def _browsing(start):
    context = start.context
    state = _BROWSING.get(context)
    if state is None:
        state = _BROWSING[context] = {"current": start, "previous": [], "dialog": None, "downloads": None}
    return state


# Where the element's centre is and what is on top of it there
# (robot_generator.SPOT_SCRIPT): itself, a neighbour inside its own box, part (a spot of it that shows), other.
SPOT_SCRIPT = ""            # filled in when published
COVER_CHECKS = 20
COVER_PAUSE_S = 0.5
REVEAL_WAIT_MS = 1000       # a pre-action's element: how long it may take to show before its control is clicked
OPTION_WAIT_S = 10          # a list's options may load after it shows: how long to wait for the asked one
OPTION_PAUSE_S = 0.25
OPTION_LABELS = "el => el.options ? Array.from(el.options).map(o => String(o.label || o.text || '')) : null"


def choose_option(labels, wanted):
    """The option a user means by the text: its exact text, else the one option that begins with it (a name followed
    by a rate or a note), else the one that holds it - always as whole words. Returns (the option's own text or None,
    why none is chosen, whether waiting for more options cannot change it)."""

    def norm(text):
        return " ".join(str(text).split())

    def word(text, i):
        return 0 <= i < len(text) and text[i].isalnum()

    asked = norm(wanted)
    for label in labels:
        if norm(label) == asked:
            return label, "", True
    low = asked.lower()
    if not low:
        return None, "no option text was given", True
    same = [label for label in labels if norm(label).lower() == low]
    if len(same) == 1:
        return same[0], "", True

    def at(label, start):
        text = norm(label).lower()
        i = text.find(low)
        while i >= 0:
            if start and i > 0:
                return False
            if not word(text, i - 1) and not word(text, i + len(low)):
                return True
            i = text.find(low, i + 1)
        return False

    for start, how in ((True, "begin with"), (False, "hold")):
        fits = [label for label in labels if at(label, start)]
        if len(fits) == 1:
            return fits[0], "", True
        if len(fits) > 1:
            return None, f"{len(fits)} options {how} '{asked}': " + ", ".join(f"'{norm(f)}'" for f in fits), True
    shown = ", ".join(f"'{norm(label)}'" for label in labels if norm(label)) or "none"
    return None, f"no option is '{asked}' or begins with it; the options: {shown}", False
# A popup on top that the crawl closed too is closed with that control
# (robot_generator.UNCOVER_SCRIPT); after a click the page settles as the
# crawler lets it (MARK_SCRIPT, SETTLE_SCRIPT).
UNCOVER_SCRIPT = ""         # filled in when published
MARK_SCRIPT = ""            # filled in when published
SETTLE_SCRIPT = ""          # filled in when published
# A run that heals (the platform's discovery run, agent/src/run_heal.py): the command that finds an element again
# (a JSON list: the program and its first arguments), the scan script's file and how long an element may take to
# show before its step is healed. Unset: nothing is healed.
HEAL_COMMAND_ENV, HEAL_SCRIPTS_ENV, HEAL_WAIT_ENV = "QE_HEAL_COMMAND", "QE_HEAL_SCRIPTS", "QE_HEAL_WAIT_MS"
HEALED = {}                 # each selector healed (or tried and not healed: "") once, for the rest of the run


def heal_wait():
    """The wait (ms) of a run that heals, else None."""
    if not os.environ.get(HEAL_COMMAND_ENV) or not os.environ.get(HEAL_SCRIPTS_ENV):
        return None
    try:
        return float(os.environ.get(HEAL_WAIT_ENV) or 8000)
    except ValueError:
        return 8000.0


def _heal_call(args):
    import json
    import subprocess
    command = json.loads(os.environ[HEAL_COMMAND_ENV])
    done = subprocess.run(command + list(args), capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    try:
        return json.loads((done.stdout or "").strip().splitlines()[-1]) or {}
    except (IndexError, ValueError):
        return {}


def heal_selector(page, selector):
    """
    A selector whose element no longer shows, healed: the live page scanned and the step's element found again by
    the platform (run_heal.py, which records the heal for the build). The new selector when an element of it shows,
    else None: the step fails as before. Never raises.
    """

    import json
    from pathlib import Path
    if heal_wait() is None:
        return None
    scripts = Path(os.environ[HEAL_SCRIPTS_ENV])
    scan_file = scripts.parent / f"scan.{os.getpid()}.json"
    try:
        code = json.loads(scripts.read_text(encoding="utf-8"))
        scan_file.write_text(str(page.evaluate(code["scan"])), encoding="utf-8")
        answer = _heal_call(["heal", selector, str(scan_file), "", page.url])
        new = answer.get("new")
        if not new:
            return None
        if answer.get("folder"):
            try:
                page.screenshot(path=str(Path(answer["folder"]) / "screenshot.png"), full_page=True)
            except Exception:
                pass
        if page.locator(new).count() > 0:
            return new
        _heal_call(["unshown", selector, new])
    except Exception:
        pass                    # not healed: the step fails as before
    finally:
        try:
            scan_file.unlink()
        except OSError:
            pass
    return None


# ============================================================
# Steps: named in the run's results, the failing one's page captured
# ============================================================
# The Python form of support/capture.ts (the TypeScript runtime). Each step of a generated test runs inside step():
# its result goes to the run's step results (QE_STEP_RESULTS, a JSON line each, when the platform runs the test),
# and when the platform runs it with discovery (QE_CAPTURE_DIR set) the page where a step fails is scanned and
# written down as the crawl writes a page - scan.raw.json, screenshot.png, capture.json - for the next build. A test
# run any other way only prints its steps. Nothing on the page is clicked or typed: the capture reads the page.

CAPTURE_SETTLE_S = 5.0          # a step that failed at once: its page captured once this long has passed
MAX_VALUE = 1000                # a value a step read, as the results keep it (longer is cut)
COVERED = "intercepts pointer events"
_STEPS = weakref.WeakKeyDictionary()     # page -> {"call", "captured", "failed"}


def _state(page):
    if page not in _STEPS:
        _STEPS[page] = {"call": -1, "captured": False, "failed": False}
    return _STEPS[page]


def _clean(message):
    return " ".join(re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", str(message or "")).split())[:500]


def _record(line):
    """One line of the run's step results (QE_STEP_RESULTS), when the platform runs the test."""

    file = os.environ.get("QE_STEP_RESULTS")
    if file:
        with open(file, "a", encoding="utf-8") as out:
            out.write(json.dumps(line, ensure_ascii=False) + "\n")


def _capture(page, call, failure):
    """Scans the page into QE_CAPTURE_DIR (failure: the failing step's keyword and message; None: the page a passing
    test ended on). What cannot be read is said in capture.json ("error"), never raised."""

    folder = Path(os.environ["QE_CAPTURE_DIR"])
    folder.mkdir(parents=True, exist_ok=True)
    record = ({"keyword": failure["keyword"], "call": call, "message": failure["message"]} if failure
              else {"keyword": None, "call": call, "message": "", "at_end": True})
    record["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        try:
            code = json.loads((folder / "scripts.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            code = {}
        record["url"] = page.url
        (folder / "scan.raw.json").write_text(str(page.evaluate(code["scan"])), encoding="utf-8")
        if code.get("text_pass"):
            try:
                entries = page.evaluate(code["text_pass"], code.get("text_pass_args"))
                (folder / "text.raw.json").write_text(entries if isinstance(entries, str)
                                                      else json.dumps(entries or []), encoding="utf-8")
            except Exception:
                pass                    # the scan is what counts
        try:
            page.screenshot(path=str(folder / "screenshot.png"), full_page=True)
        except Exception as error:
            record["screenshot_error"] = _clean(error)[:200]
        if failure and COVERED in failure["message"] and code.get("popup"):
            try:
                found = page.evaluate(code["popup"], code.get("popup_args"))
                named = page.evaluate(code["controls"], found["token"]) if found and found.get("token") else None
                record["covered"] = {"found": found or None, "named": named}
            except Exception as error:
                record["covered"] = {"error": _clean(error)[:200]}
    except Exception as error:
        record["error"] = f"{type(error).__name__}: {_clean(error)[:300]}"
    (folder / "capture.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


def _keep_value(step_id, keyword, value):
    """A step's value (a text, number or yes/no it read) for a scenario's next steps: QE_VALUES_FILE, when set."""

    file = os.environ.get("QE_VALUES_FILE")
    if file and isinstance(value, (str, int, float, bool)):
        with open(file, "a", encoding="utf-8") as out:
            out.write(json.dumps({"test": os.environ.get("QE_TEST", ""), "step": str(step_id), "keyword": keyword,
                                  "value": str(value)}) + "\n")


def step(page, step_id, keyword, body):
    """
    One step of the test: its result in the run's step results ("step", "keyword", "status", "message", "value"),
    and - in a capturing run - the first step that fails has its page captured before the error goes on. The value
    a step returns is kept for a scenario's next steps (QE_VALUES_FILE).
    """

    here = _state(page)
    here["call"] += 1
    call, started = here["call"], time.time()
    line = {"step": str(step_id), "keyword": keyword}
    try:
        value = body()
    except Exception as error:
        message = masked(_clean(error))
        _record({**line, "status": "FAIL", "message": message})
        here["failed"] = True
        if os.environ.get("QE_CAPTURE_DIR") and not here["captured"]:
            here["captured"] = True
            left = CAPTURE_SETTLE_S - (time.time() - started)
            if left > 0:
                time.sleep(left)
            _capture(page, call, {"keyword": keyword, "message": message})
        raise
    kept = {} if value is None or callable(value) or isinstance(value, (dict, list, tuple)) \
        else {"value": masked(str(value))[:MAX_VALUE]}
    _record({**line, "status": "PASS", "message": "", **kept})
    _keep_value(step_id, keyword, value)
    return value


def capture_end(page):
    """The test's end: the page a passing body ended on is captured once (a capturing run only)."""

    here = _state(page)
    if os.environ.get("QE_CAPTURE_DIR") and not here["captured"] and not here["failed"]:
        here["captured"] = True
        _capture(page, here["call"], None)


def screenshot(page, name):
    """A screenshot of the whole page in the results folder: the generated test takes one after each check passes.
    One that cannot be taken is skipped (it never fails the test); none when config.json says DISABLE_SCREENSHOTS."""

    if screenshots_disabled():
        return
    try:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        file = RESULTS_DIR / (re.sub(r"[^\w-]+", "_", str(name)).strip("_")[:80] + ".png")
        page.screenshot(path=str(file), full_page=True)
        _record({"screenshot": str(file), "name": str(name)})
    except Exception:
        pass                            # the test's own result is what counts


def note_preconditions(*texts):
    """The test case's preconditions, noted in the run's results and its output before the test runs."""

    for text in texts:
        print(f"PRECONDITION  {text}")
        _record({"precondition": str(text)})


@contextmanager
def session(saved_session=None, name="test"):
    """A page in a new browser context (signed in from `saved_session` when given); a screenshot on failure."""

    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        name_of_browser = current_browser()          # config.json BROWSER / BROWSERS (web_common.browsers)
        browser = getattr(playwright, name_of_browser).launch(
            headless=headless(), channel=channel_of(name_of_browser), args=launch_args(name_of_browser))
        state = session_path(saved_session)
        size = viewport_of(name_of_browser)          # None: the page is the maximized window
        context = browser.new_context(
            **({"viewport": size} if size else {"no_viewport": True}), storage_state=str(state) if state else None)
        context.set_default_timeout(TIMEOUT_MS)
        page = context.new_page()
        try:
            yield page
            capture_end(page)                       # the page a passing test ended on (a capturing run)
        except BaseException:
            try:
                if not screenshots_disabled():
                    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(RESULTS_DIR / f"{name}-failure.png"), full_page=True)   # the whole page, scrolled
            except Exception:
                pass
            raise
        finally:
            context.close()
            browser.close()


class BasePage:
    """The action layer: elements by locator-file key, actions as the Web ... keywords do them."""

    LOCATORS = ""          # the page's locator file: Pages/<LOCATORS>.locators.json

    def __init__(self, page):
        self._start = page
        self._parts = {}     # id(locate()'s locator): (it, its primary and fallback locators)
        self._picked = {}    # id(locate()'s locator): (it, its frames, its primary selector) - what a heal heals

    @property
    def page(self):
        """The page of the tab the test is in (switch_to_new_tab / switch_to_previous_tab change it for every page
        class)."""
        return _browsing(self._start)["current"]

    # ---------------------------------------------------- elements

    def _locator(self, frames, selector):
        scope = self.page
        for hop in frames:
            scope = scope.frame_locator(hop)
        return scope.locator(selector)

    def locate(self, key, **params):
        """
        The element by its primary selector or a fallback of its locator
        file entry: whichever finds it. An action takes the first of them
        finding exactly one element (resolve), so a fallback that also finds
        another element does not make the primary ambiguous.
        """

        frames, selector = selector_chain(self.LOCATORS, key, **params)
        parts = [self._locator(frames, selector)] + [
            self._locator(frames, fallback) for fallback in fallback_selectors(self.LOCATORS, key, **params)]
        found = parts[0]
        for part in parts[1:]:
            found = found.or_(part)
        if len(parts) > 1:
            self._parts[id(found)] = (found, parts)
        self._picked[id(found)] = (found, frames, selector)
        return found

    def _healed(self, target):
        """
        In a run that heals (heal_wait): a locate()'s element when it shows within the wait, else the element of
        its healed selector (heal_selector), else the element as it was - the action fails as before. An element
        inside an iframe is not healed.
        """

        found, frames, selector = self._picked.get(id(target), (None, None, None))
        wait = heal_wait()
        if found is not target or wait is None or frames:
            return target
        if selector not in HEALED:
            try:
                target.first.wait_for(state="attached", timeout=wait)
                return target
            except Exception:
                HEALED[selector] = heal_selector(self.page, selector) or ""
        return self._locator(frames, HEALED[selector]) if HEALED[selector] else target

    def resolve(self, target, wait=True):
        """
        The element an action takes: once any of its selectors finds something (wait), the primary when it
        finds exactly one element, else the first fallback that does; else all of them, and Playwright's
        strict mode reports what they find.
        """

        if wait:
            target = self._healed(target)
        found, parts = self._parts.get(id(target), (None, None))
        if found is not target:
            return target
        if wait:
            target.first.wait_for(state="attached")
        for part in parts:
            if part.count() == 1:
                return part
        return target

    def raw(self, selector):
        """A selector written in a keyword itself (a page-wide text check)."""
        return self._locator(*split_frames(selector))

    def regex_escape(self, value):
        """A value as literal text inside a regular expression selector."""
        return regex_escape(value)

    def value_only(self, text):
        """The value of a labelled text: 'Order: 123 · Paid' -> '123'."""
        return value_only(text)

    # ---------------------------------------------------- page

    def open(self, path=None):
        """The application at `path`, else at app.json loginPath (where the test data's address pointed)."""
        self.page.goto(app_url(path or start_path()), wait_until=wait_until())

    def wait_for_load(self, state="load"):
        self.page.wait_for_load_state(state)

    def title(self):
        return self.page.title()

    def url(self):
        return self.page.url

    def title_should_contain(self, expected):
        should_contain(self.page.title, expected, "Title")

    def url_should_contain(self, expected):
        should_contain(lambda: self.page.url, expected, "URL")

    def press_key(self, key):
        self.page.keyboard.press(key)

    def go_back(self):
        self.page.go_back()

    def reload(self):
        self.page.reload()

    def fail(self, message):
        raise AssertionError(message)

    # ---------------------------------------------------- actions

    def click(self, target):
        self.resolve(target).click()

    def click_as_user(self, target):
        """A click as a user clicks: at the element's spot when a neighbour inside its own box covers it."""

        target = self.resolve(target)
        target.wait_for(state="visible")
        spot = {"cover": "other"}
        overlays = overlay_controls()
        tried = set()   # each popup control once: one that did not uncover it is not clicked again
        for _ in range(COVER_CHECKS):
            try:
                spot = target.evaluate(SPOT_SCRIPT)
            except Exception:
                spot = {"cover": "other"}
            if spot.get("cover") in ("self", "neighbour"):
                break
            if overlays:
                try:
                    closed = target.evaluate(UNCOVER_SCRIPT, overlays)
                except Exception:
                    closed = ""
                if closed and closed not in tried:
                    tried.add(closed)
                    print(f"closed {closed!r} on top of the element: a popup the crawl closes too")
                    continue
            if spot.get("cover") == "part":
                break   # part of it shows (a chat bubble over its end): clicked there
            time.sleep(COVER_PAUSE_S)
        try:
            mark = self.page.evaluate(MARK_SCRIPT)
        except Exception:
            mark = None
        if spot.get("cover") in ("neighbour", "part"):
            self.page.mouse.click(spot["x"], spot["y"])
        else:
            target.click()
        self.wait_until_settled(mark)

    def wait_until_settled(self, mark=None):
        """After an action, as the crawler waits: its fetch / XHR calls answered, then the page's elements quiet."""

        for _ in range(3):
            try:
                self.page.evaluate(SETTLE_SCRIPT, mark)
                return
            except Exception:
                try:
                    self.page.wait_for_load_state("domcontentloaded", timeout=10000)
                except Exception:
                    pass
                mark = None

    def fill(self, target, value):
        element = self.resolve(target)
        if _secret_field(element):
            remember_secret(value)              # masked in what the run prints from here on (web_common.masked)
            record_typed_secret(target, value)  # and the portal masks it in the run's results (DEC-32)
        element.fill(str(value))

    def clear(self, target):
        self.resolve(target).fill("")

    def check(self, target):
        self.resolve(target).check()

    def uncheck(self, target):
        self.resolve(target).uncheck()

    def check_as_user(self, target):
        """Checks the box as a user does: clicked only while not checked (its label may lie on top of it)."""

        target = self.resolve(target)
        if not target.is_checked():
            self.click_as_user(target)
        if not target.is_checked():
            # The click did not set it (the page's own handler on the label): Space on the box.
            target.focus()
            self.page.keyboard.press("Space")
        if not target.is_checked():
            raise AssertionError("the checkbox is not checked after the click")

    def uncheck_as_user(self, target):
        """Unchecks the box as a user does: clicked only while checked (Space on it when the click did not take)."""

        target = self.resolve(target)
        if target.is_checked():
            self.click_as_user(target)
        if target.is_checked():
            target.focus()
            self.page.keyboard.press("Space")
        if target.is_checked():
            raise AssertionError("the checkbox is still checked after the click")

    def hover(self, target):
        self.resolve(target).hover()

    def focus(self, target):
        self.resolve(target).focus()

    def scroll_to(self, target):
        self.resolve(target).scroll_into_view_if_needed()

    def press(self, target, key):
        self.resolve(target).press(key)

    def upload(self, target, path):
        """The file the test's data names (a bare name: from the Data folder, upload_path)."""
        self.resolve(target).set_input_files(upload_path(path))

    def drag_to(self, source, place):
        """The element dragged and dropped on the place."""
        self.resolve(source).drag_to(self.resolve(place))

    # ---------------------------------------------------- what the browser shows: tabs, alert boxes, downloads

    def switch_to_new_tab(self):
        """The tab the application opened last (waited for when it has not opened yet) becomes the test's."""
        state = _browsing(self._start)
        pages = state["current"].context.pages
        later = [p for p in pages[pages.index(state["current"]) + 1:] if not p.is_closed()]
        opened = later[-1] if later else state["current"].context.wait_for_event("page", timeout=TIMEOUT_MS)
        state["previous"].append(state["current"])
        state["current"] = opened
        try:
            opened.wait_for_load_state()
        except Exception:
            pass
        opened.bring_to_front()

    def switch_to_previous_tab(self):
        """The tab the test was in before it switched becomes the test's again."""
        state = _browsing(self._start)
        back = state["previous"].pop() if state["previous"] else None
        while back is not None and back.is_closed():
            back = state["previous"].pop() if state["previous"] else None
        if back is None:
            raise AssertionError("There is no earlier tab to switch back to")
        state["current"] = back
        back.bring_to_front()

    def dialog_arm(self, action):
        """The browser's next alert, confirm or prompt box is accepted or dismissed, its text kept: made ready before
        the step that opens it."""
        record = {"action": action, "message": None, "handled": False}
        _browsing(self._start)["dialog"] = record

        def handle(dialog):
            record["message"] = dialog.message
            try:
                dialog.dismiss() if record["action"] == "dismiss" else dialog.accept()
            finally:
                record["handled"] = True

        self.page.once("dialog", handle)

    def _handled_dialog(self):
        record = _browsing(self._start)["dialog"]
        if record is None:
            raise AssertionError("No alert box was made ready for this step")
        deadline = time.monotonic() + TIMEOUT_MS / 1000
        while not record["handled"] and time.monotonic() < deadline:
            self.page.wait_for_timeout(100)
        if not record["handled"]:
            raise AssertionError("No alert box opened")
        return record

    def dialog_handled(self):
        """The alert box came and was accepted or dismissed."""
        self._handled_dialog()

    def dialog_text_should_contain(self, expected):
        """The alert box's text holds the value ("": any box)."""
        record = self._handled_dialog()
        if str(expected or "") not in str(record["message"] or ""):
            raise AssertionError(f"The alert box says '{record['message']}', not '{expected}'")

    def download_arm(self):
        """The browser's next download is waited for: made ready before the step that starts it."""
        seen = []
        _browsing(self._start)["downloads"] = seen
        self.page.once("download", lambda download: seen.append(download))

    def download_should_exist(self, name):
        """A file was downloaded, its name holding the value ("": any file)."""
        seen = _browsing(self._start)["downloads"]
        if seen is None:
            raise AssertionError("No download was made ready for this step")
        deadline = time.monotonic() + TIMEOUT_MS / 1000
        while not seen and time.monotonic() < deadline:
            self.page.wait_for_timeout(100)
        if not seen:
            raise AssertionError("No file was downloaded")
        file = seen[0].suggested_filename
        if str(name or "") not in file:
            raise AssertionError(f"The file downloaded is '{file}', not '{name}'")
        failure = seen[0].failure()
        if failure:
            raise AssertionError(f"The download of '{file}' failed: {failure}")

    def select_option(self, target, option, by="label"):
        """Chooses the option as a user reads it (choose_option); a value is chosen exactly."""

        target = self.resolve(target)
        wanted = str(option)
        if by != "label":
            target.select_option(**{by: wanted})
            return
        deadline = time.monotonic() + OPTION_WAIT_S
        while True:
            labels = target.evaluate(OPTION_LABELS)
            if labels is None:
                # Not a list of options: Playwright's own choice.
                target.select_option(label=wanted)
                return
            label, why, final = choose_option(labels, wanted)
            if label is not None:
                target.select_option(label=label)
                return
            if final or time.monotonic() >= deadline:
                raise AssertionError(why)
            time.sleep(OPTION_PAUSE_S)

    # ---------------------------------------------------- reading and checks

    def reveal_for(self, control, target):
        """A pre-action: the control is clicked only while the element is not shown (Robot's Reveal For)."""

        try:
            self.resolve(target, wait=False).wait_for(state="visible", timeout=REVEAL_WAIT_MS)
        except Exception:
            self.click_as_user(control)

    def wait_visible(self, target):
        self.resolve(target).wait_for(state="visible")

    def shown_should_be(self, target):
        """A check: the element is shown within the timeout, expected and found kept for the report."""

        return self.shown_state(target, "shown")

    def hidden_should_be(self, target):
        """A check: the element is gone or hidden within the timeout, expected and found kept for the report."""

        return self.shown_state(target, "hidden")

    def shown_state(self, target, wanted):
        return should_be(lambda: "shown" if self.resolve(target, wait=False).first.is_visible() else "hidden",
                         wanted, "Shown")

    def wait_hidden(self, target):
        self.resolve(target, wait=False).wait_for(state="hidden")

    def wait_time(self, seconds):
        """A time passes: the step names it in seconds ("Wait for 5 seconds")."""
        self.page.wait_for_timeout(float(seconds) * 1000)

    def get_text(self, target):
        """The element's text; a field's value (as Browser's Get Text)."""

        target = self.resolve(target)
        target.wait_for(state="attached")
        if target.evaluate("e => ['input', 'textarea'].includes(e.tagName.toLowerCase())"):
            return target.input_value()
        return target.inner_text()

    def text_should_contain(self, target, expected):
        return should_contain(lambda: self.get_text(target), expected, "Text")

    def text_should_be(self, target, expected):
        return should_be(lambda: self.get_text(target), expected, "Text")

    def selected_labels(self, target):
        return ", ".join(self.resolve(target).evaluate("e => Array.from(e.selectedOptions).map(o => o.label)"))

    def checkbox_state(self, target):
        return self.resolve(target).is_checked()

    # Checks beyond shown and text: a state, a value not shown, a count, a number, an attribute.

    def state_should_be(self, target, state):
        """The element is enabled / disabled / checked / unchecked within the timeout."""

        wanted = str(state)

        def read():
            element = self.resolve(target)
            if wanted in ("enabled", "disabled"):
                return "enabled" if element.is_enabled() else "disabled"
            return "checked" if element.is_checked() else "unchecked"

        return should_be(read, wanted, "State")

    def text_should_not_contain(self, target, expected):
        return should_not_contain(lambda: self.get_text(target), expected, "Text")

    def count_should_be(self, target, how, expected):
        """How many elements the locator finds compares as `how` with the number."""
        return should_compare(lambda: self.resolve(target, wait=False).count(), how, expected, "Count")

    def number_should_be(self, target, how, expected):
        """The first number the element shows compares as `how` with the number."""
        return should_compare(lambda: number_in(self.get_text(target)), how, expected, "Number")

    def attribute_should_be(self, target, name, expected):
        return should_be(lambda: self.resolve(target).get_attribute(name) or "", expected, f"Attribute {name}")

    def attribute_should_contain(self, target, name, expected):
        return should_contain(lambda: self.resolve(target).get_attribute(name) or "", expected, f"Attribute {name}")

