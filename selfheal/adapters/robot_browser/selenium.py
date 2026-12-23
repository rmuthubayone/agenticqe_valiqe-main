"""
The listener's calls into SeleniumLibrary (SH-17): selfheal.page's calls
on the library's WebDriver, so a Robot suite on SeleniumLibrary is healed
as one on the Browser library is. Each call fails quietly (None / False).

The scan's selectors are Playwright's (role=button[name="Pay"s], #pay);
SeleniumLibrary takes its own locators (css:#pay, xpath://button, id:pay).
Each scanned selector is turned into one SeleniumLibrary takes - CSS as
css:, XPath as xpath:, a button's or link's role and name as an XPath on
its text or label - or left out (to_selenium), so what a heal picks is a
locator the suite's keywords run.

A step after Select Frame runs in that frame: the driver is in it, so
the scan, the page's address and text are the frame's already, and a
locator found there is used as it is (full). The listener names the
frame in the step's record (the Select Frame locators).

Usage:
    page = SeleniumPage(selenium_library_instance)
    page.count("css:#pay"); page.scan()
"""

import json
import re
import time

from selfheal.page import CLOSE_SELECTOR, ScriptPage


SELENIUM_CLASS = "SeleniumLibrary"
ROLE = re.compile(r'^role=([\w-]+)\[name="((?:[^"\\]|\\.)*)"[is]\]$')
ROLE_XPATH = {
    "button": 'self::button or self::input[@type="button" or @type="submit" or @type="reset"] or @role="button"',
    "link": 'self::a[@href] or @role="link"',
    "checkbox": 'self::input[@type="checkbox"] or @role="checkbox"',
    "radio": 'self::input[@type="radio"] or @role="radio"',
    "tab": '@role="tab"', "menuitem": '@role="menuitem"', "option": 'self::option or @role="option"',
    "heading": "self::h1 or self::h2 or self::h3 or self::h4 or self::h5 or self::h6 or @role=\"heading\"",
}


def is_selenium(instance):
    """True for SeleniumLibrary's instance (also when imported under another name)."""

    try:
        from SeleniumLibrary import SeleniumLibrary
        return isinstance(instance, SeleniumLibrary)
    except ImportError:
        return False


def to_selenium(selector):
    """A Playwright-style selector as a SeleniumLibrary locator, or None when it has none."""

    selector = str(selector or "").strip()
    if not selector or selector.startswith(("internal:", "text=", "nth=")) or " >> " in selector:
        return None
    for prefix, strategy in (("css=", "css:"), ("xpath=", "xpath:"), ("id=", "id:")):
        if selector.startswith(prefix):
            return strategy + selector[len(prefix):]
    if selector.startswith(("//", "(//")):
        return "xpath:" + selector
    found = ROLE.match(selector)
    if found:
        role, name = found.group(1), json.loads(f'"{found.group(2)}"')
        if role not in ROLE_XPATH or '"' in name:
            return None
        return (f'xpath://*[({ROLE_XPATH[role]}) and (normalize-space(.)="{name}" or @aria-label="{name}" '
                f'or @value="{name}")]')
    if selector.startswith("role="):
        return None
    return "css:" + selector                    # #id, .class, [data-testid="x"], tag paths


class SeleniumPage(ScriptPage):
    frame_hop = None                            # SeleniumLibrary enters a frame with Select Frame: not a selector

    def __init__(self, library):
        self.library = library
        self.last_error = ""

    @property
    def driver(self):
        return self.library.driver

    def full(self, selector):
        """A step in a frame (Select Frame): the driver is in the frame already, the locator runs as it is."""

        return selector

    def inner(self, selector):
        return selector

    def top(self):
        """True when the driver is in the page itself, not in a frame (a page loaded since leaves the frame)."""

        try:
            return self.driver.execute_script("return window.top === window;") is True
        except Exception:
            return None

    def timeout(self):
        try:
            return float(self.library.timeout)
        except (AttributeError, TypeError, ValueError):
            return 5.0

    def strict(self):
        return False                            # SeleniumLibrary acts on the first element a locator matches

    def elements(self, selector):
        return self.library.find_elements(selector)

    def count(self, selector):
        try:
            return len(self.elements(selector))
        except Exception:
            return None

    def wait_attached(self, selector, seconds):
        deadline = time.time() + max(0.0, seconds)
        while True:
            if self.count(selector):
                return True
            if time.time() >= deadline:
                return False
            time.sleep(0.2)

    def set_timeout(self, seconds):
        """SeleniumLibrary does not wait for an element unless an implicit wait is set: it is set short."""

        try:
            earlier = self.library.implicit_wait
            self.driver.implicitly_wait(seconds)
            return ("implicit", earlier)
        except Exception:
            return None

    def restore_timeout(self, earlier):
        if earlier is not None:
            try:
                self.driver.implicitly_wait(earlier[1])
            except Exception:
                pass

    def evaluate(self, selector, script, arg=None):
        """The script (a function's source) run in the page: on the selector's first element when one is given."""

        try:
            if selector is None:
                return self.driver.execute_script(f"return ({script})(arguments[0]);", arg)
            elements = self.elements(selector)
            if not elements:
                return None
            return self.driver.execute_script(f"return ({script})(arguments[0], arguments[1]);", elements[0], arg)
        except Exception:
            return None

    def locator_of(self, selector):
        """A scanned selector as a locator this page runs (to_selenium), or None."""

        return to_selenium(selector)

    def turned(self, selectors):
        found = []
        for entry in selectors:
            locator = self.locator_of(entry.get("selector")) if isinstance(entry, dict) else None
            if locator:
                found.append({**entry, "selector": locator})
        return found

    def scan(self):
        """The page's scan, each element's selectors as SeleniumLibrary locators (locator_of)."""

        found = super().scan()
        for element in (found or {}).get("elements") or []:
            # The selectors are the element's (in its profile), or beside it in older scans: both turned.
            for owner in (element, element.get("element") or {}):
                if owner.get("selectors"):
                    owner["selectors"] = self.turned(owner["selectors"])
        return found

    def own_event(self, event):
        """A step a person did (recorded in the page): its element's selectors as SeleniumLibrary locators."""

        profile = (event or {}).get("profile") if isinstance(event, dict) else None
        if isinstance(profile, dict) and profile.get("selectors"):
            event = {**event, "profile": {**profile, "selectors": self.turned(profile["selectors"])}}
        return event

    def describe(self, selector):
        """The element's profile, its selectors as SeleniumLibrary locators (flows: a step a person did)."""

        found = super().describe(selector)
        if found and (found.get("profile") or {}).get("selectors"):
            found["profile"]["selectors"] = self.turned(found["profile"]["selectors"])
        return found

    def screenshot(self, path):
        try:
            return bool(self.driver.save_screenshot(str(path))) and path.exists()
        except Exception:
            return False

    def settle(self, seconds):
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                if self.driver.execute_script("return document.readyState") == "complete":
                    return True
            except Exception:
                return False
            time.sleep(0.1)
        return False

    def act(self, step):
        self.last_error = ""
        try:
            selector = step["selector"]
            if selector in (CLOSE_SELECTOR, "body"):        # selfheal's own CSS (a popup's close button, Escape)
                selector = "css:" + selector
            element = self.elements(selector)[0]
            action = step["action"]
            if action == "click":
                element.click()
            elif action == "fill":
                element.clear()
                element.send_keys(step.get("value") or "")
            elif action == "select":
                from selenium.webdriver.support.select import Select
                Select(element).select_by_value(step.get("value") or "")
            elif action == "press":
                from selenium.webdriver.common.keys import Keys
                key = str(step.get("key") or "Enter")
                element.send_keys(getattr(Keys, key.upper(), key))
            elif action in ("check", "uncheck"):
                if element.is_selected() != (action == "check"):
                    element.click()
            elif action == "hover":
                from selenium.webdriver.common.action_chains import ActionChains
                ActionChains(self.driver).move_to_element(element).perform()
            else:
                self.last_error = f"no action {action!r}"
                return False
            return True
        except Exception as error:
            self.last_error = " ".join(str(error).split())[:400]
            return False

    def errors(self):
        try:
            return [f"console: {entry.get('message')}" for entry in self.driver.get_log("browser")
                    if entry.get("level") == "SEVERE"][-5:]
        except Exception:
            return []

    def page_count(self):
        try:
            return len(self.driver.window_handles)
        except Exception:
            return None

    def in_frame(self, selector):
        """The frame (its name, id or address) where the selector matches an element, or None: each frame of
        the page the driver is in is entered and left again."""

        try:
            frames = self.elements("css:iframe, frame")[:10]
        except Exception:
            return None
        for index, frame in enumerate(frames):
            try:
                name = frame.get_attribute("name") or frame.get_attribute("id") or frame.get_attribute("src")
                self.driver.switch_to.frame(frame)
            except Exception:
                continue
            found = self.count(selector)            # never raises: None when it cannot be asked
            try:
                self.driver.switch_to.parent_frame()
            except Exception:
                return None
            if found:
                return name or f"iframe {index + 1}"
        return None

    follows_tabs = True                 # the WebDriver's window: the suite's next keywords run there

    def tab_ids(self):
        """The browser's window handles, oldest first."""

        try:
            return list(self.driver.window_handles)
        except Exception:
            return None

    def current_tab(self):
        try:
            return self.driver.current_window_handle
        except Exception:
            return None

    def switch_to(self, tab_id):
        try:
            self.driver.switch_to.window(tab_id)
            return True
        except Exception as error:
            self.last_error = " ".join(str(error).split())[:400]
            return False
