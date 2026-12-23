"""
The page for Playwright in Python (the sync API): selfheal.page's calls on
a playwright.sync_api Page. Every call uses Playwright's own methods as
they were before selfheal wrapped them (python_hooks.ORIGINAL), so none
of them is checked or healed again. Each fails quietly (None / False).
"""

import time

from selfheal.page import ScriptPage


class Page(ScriptPage):
    frame_hop = "internal:control=enter-frame"         # frame_locator(...).locator(...)

    def __init__(self, page, original):
        self.page = page
        self.original = original            # {method: Playwright's own Locator method}
        self.step_timeout = None
        self.fail_fast = None

    def timeout(self):
        """The step's own timeout (its timeout= argument), else the page's default, in seconds."""

        if self.step_timeout:
            return self.step_timeout
        try:
            return float(self.page._impl_obj._timeout_settings.timeout()) / 1000.0
        except Exception:
            return 30.0

    def strict(self):
        return True                         # Playwright fails an action on a selector matching several elements

    def locator(self, selector):
        return self.page.locator(selector)

    def count(self, selector):
        try:
            return int(self.original["count"](self.locator(selector)))
        except Exception:
            return None

    def wait_attached(self, selector, seconds):
        if seconds <= 0:
            return False
        try:
            self.original["wait_for"](self.locator(selector).first, state="attached", timeout=seconds * 1000)
            return True
        except Exception:
            return False

    def set_timeout(self, seconds):
        """A step that is not healed fails within `seconds`: the hooks pass it as its timeout."""

        earlier, self.fail_fast = self.fail_fast, seconds
        return ("fail_fast", earlier)

    def restore_timeout(self, earlier):
        if earlier is not None:
            self.fail_fast = earlier[1]

    def evaluate(self, selector, script, arg=None):
        try:
            if selector is None:
                return self.page.evaluate(script, arg)
            return self.original["evaluate"](self.locator(selector).first, script, arg)
        except Exception:
            return None

    def screenshot(self, path):
        try:
            self.page.screenshot(path=str(path))
            return path.exists()
        except Exception:
            return False

    def settle(self, seconds):
        try:
            self.page.wait_for_load_state("load", timeout=seconds * 1000)
            return True
        except Exception:
            return False

    def errors(self):
        """The page's uncaught script errors and console errors (python_hooks keeps them per page), newest last."""

        return list(getattr(self.page, "_selfheal_errors", None) or [])

    def page_count(self):
        try:
            return len(self.page.context.pages)
        except Exception:
            return None

    def tab_ids(self):
        """The context's pages, oldest first (the Page objects' ids: Playwright keeps one object per page)."""

        try:
            return [id(page) for page in self.page.context.pages]
        except Exception:
            return None

    def current_tab(self):
        return id(self.page)

    def switch_to(self, tab_id):
        """This step's calls act on that page from now on (the test's code still holds its own page)."""

        try:
            found = next((page for page in self.page.context.pages if id(page) == tab_id), None)
        except Exception:
            found = None
        if found is None:
            return False
        self.page = found
        return True

    def in_frame(self, selector):
        """The frame (its name or address) where the selector matches an element, or None."""

        try:
            for frame in self.page.frames[1:11]:
                if int(self.original["count"](frame.locator(selector))) > 0:
                    return frame.name or frame.url or "an iframe"
        except Exception:
            return None
        return None

    def act(self, step):
        self.last_error = ""
        try:
            target = self.locator(step["selector"])
            if step["action"] == "click":
                self.original["click"](target)
            elif step["action"] == "fill":
                self.original["fill"](target, step.get("value") or "")
            elif step["action"] == "select":
                self.original["select_option"](target, step.get("value") or "")
            elif step["action"] == "press":
                self.original["press"](target, step.get("key") or "Enter")
            elif step["action"] in ("check", "uncheck", "hover"):
                (self.original.get(step["action"]) or getattr(type(target), step["action"]))(target)
            else:
                self.last_error = f"no action {step['action']!r}"
                return False
            time.sleep(0.05)
            return True
        except Exception as error:
            self.last_error = " ".join(str(error).split())[:400]
            return False
