"""
The page for Selenium in Python: selfheal.page's calls on a WebDriver -
the SeleniumLibrary page's (robot_browser/selenium.py), on the driver
itself. Every find uses WebDriver's own find_elements as it was before
selfheal wrapped it (hooks.ORIGINAL), with the driver's implicit wait
off, so none of them is checked again or waits.

A By locator is one string for the engine, the way SeleniumLibrary
writes it - (By.ID, "pay") is "id:pay", (By.CSS_SELECTOR, "#pay")
"css:#pay" (of_by) - and back (to_by). The scan's selectors become such
strings (to_selenium); a plain "#pay" is "id:pay" for a step written
with By.ID, '[name="q"]' "name:q" for one written with By.NAME, so a heal
keeps the strategy the code writes when it can.

Usage:
    page = DriverPage(driver, hooks.ORIGINAL, strategy="id")
    page.count("id:pay"); page.scan()
"""

import re

from selfheal.adapters.robot_browser.selenium import SeleniumPage, to_selenium


# ============================================================
# By locators as strings
# ============================================================

STRATEGIES = {"id": "id", "name": "name", "css selector": "css", "xpath": "xpath", "link text": "link",
              "partial link text": "partial link", "tag name": "tag", "class name": "class"}
BY_OF = {prefix: by for by, prefix in STRATEGIES.items()}
PREFIX = re.compile(r"^(id|name|css|xpath|link|partial link|tag|class):")
PLAIN_ID = re.compile(r"^css:#([A-Za-z_][\w-]*)$")
PLAIN_NAME = re.compile(r'^css:(?:[a-z]+)?\[name="([^"\\]+)"\]$')


def of_by(by, value):
    """(By.ID, "pay") as "id:pay"; None for a strategy selfheal does not read (RelativeBy, a custom finder)."""

    if not isinstance(by, str) or not isinstance(value, str) or by not in STRATEGIES:
        return None
    return f"{STRATEGIES[by]}:{value}"


def to_by(selector):
    """"id:pay" as ("id", "pay"); a selector with no strategy (selfheal's own CSS: html, body) as CSS."""

    selector = str(selector or "")
    found = PREFIX.match(selector)
    if found:
        return BY_OF[found.group(1)], selector[found.end():]
    return "css selector", selector


def to_driver(selector, strategy=None):
    """A scanned selector as a locator string (to_selenium), in the step's own strategy when it says the same:
    #pay as id:pay for a step written with By.ID."""

    found = to_selenium(selector)
    if not found:
        return None
    if strategy == "id" and PLAIN_ID.match(found):
        return "id:" + PLAIN_ID.match(found).group(1)
    if strategy == "name" and PLAIN_NAME.match(found):
        return "name:" + PLAIN_NAME.match(found).group(1)
    return found


# ============================================================
# The page
# ============================================================

class DriverPage(SeleniumPage):
    def __init__(self, driver, original, strategy=None):
        self.web_driver = driver
        self.original = original            # {"find_elements": WebDriver's own, ...}
        self.strategy = strategy            # the step's own By strategy ("id", "css selector" ...)
        self.step_timeout = None            # the step's WebDriverWait timeout, when it is in one
        self.fail_fast = None
        self.implicit = None                # the driver's implicit wait, read once
        self.last_error = ""

    @property
    def driver(self):
        return self.web_driver

    def implicit_wait(self):
        if self.implicit is None:
            try:
                self.implicit = float(self.web_driver.timeouts.implicit_wait or 0)
            except Exception:
                self.implicit = 0.0
        return self.implicit

    def timeout(self):
        """The step's own wait: its WebDriverWait's timeout, else the driver's implicit wait (0: a find that
        matches nothing fails at once)."""

        return self.step_timeout if self.step_timeout is not None else self.implicit_wait()

    def elements(self, selector):
        by, value = to_by(selector)
        waits = self.implicit_wait() > 0
        if waits:
            self.web_driver.implicitly_wait(0)
        try:
            return self.original["find_elements"](self.web_driver, by, value)
        finally:
            if waits:
                self.web_driver.implicitly_wait(self.implicit)

    def set_timeout(self, seconds):
        """A step that is not healed fails within `seconds`: the hooks run its find with this implicit wait."""

        earlier, self.fail_fast = self.fail_fast, seconds
        return ("fail_fast", earlier)

    def restore_timeout(self, earlier):
        if earlier is not None:
            self.fail_fast = earlier[1]

    def locator_of(self, selector):
        return to_driver(selector, STRATEGIES.get(self.strategy))
