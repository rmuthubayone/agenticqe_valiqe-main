"""
The listener's calls into the Browser library: Python calls on the
library's instance, so none of them shows as a keyword in the log or
starts the listener again. Each one fails quietly (None / False): a
heal that cannot look at the page leaves the step as it was written.
The scan and the other scripts run in the page are selfheal.page's.

Usage:
    page = Page(browser_instance)
    page.count("#x"); page.wait_attached("#x", 10.0); page.scan()
"""

from datetime import timedelta

from selfheal.page import ScriptPage


BROWSER_CLASS = "Browser.browser.Browser"


def is_browser(instance):
    """True for the Browser library's instance (also when imported under another name)."""

    try:
        from Browser import Browser
        return isinstance(instance, Browser)
    except ImportError:
        return False


class Page(ScriptPage):
    frame_hop = ">>>"                   # "iframe >>> #pay": the Browser library's way into a frame

    def __init__(self, browser):
        self.browser = browser
        self.last_error = ""

    def timeout(self):
        """The framework's own timeout for element keywords, in seconds."""

        try:
            return float(self.browser.timeout) / 1000.0
        except (AttributeError, TypeError, ValueError):
            return 10.0

    def strict(self):
        try:
            return bool(self.browser.strict_mode)
        except AttributeError:
            return True

    def count(self, selector):
        """How many elements the selector matches now, or None when it cannot be asked (no page, bad selector)."""

        try:
            return int(self.browser.get_element_count(selector))
        except Exception:
            return None

    def wait_attached(self, selector, seconds):
        """True when the selector matches an element within `seconds`."""

        from Browser.utils.data_types import ElementState

        if seconds <= 0:
            return False
        try:
            self.browser.wait_for_elements_state(selector, ElementState.attached, timeout=timedelta(seconds=seconds))
            return True
        except Exception:
            return False

    def set_timeout(self, seconds):
        """Sets the Browser timeout; returns the one before it (for the restore), or None."""

        try:
            return self.browser.set_browser_timeout(timedelta(seconds=seconds))
        except Exception:
            return None

    def restore_timeout(self, earlier):
        if earlier is None:
            return
        try:
            self.browser.set_browser_timeout(earlier)
        except Exception:
            pass

    def evaluate(self, selector, script, arg=None):
        try:
            if arg is None:
                return self.browser.evaluate_javascript(selector, script)
            return self.browser.evaluate_javascript(selector, script, arg=arg)
        except Exception:
            return None

    def screenshot(self, path):
        """Saves a screenshot of the page to path (.png); True when written."""

        try:
            self.browser.take_screenshot(filename=str(path.with_suffix("")), fullPage=False)
            return path.exists()
        except Exception:
            return False

    def settle(self, seconds):
        """After an action: waits (at most `seconds`) for the page it may have opened to load; True when loaded."""

        from Browser.utils.data_types import PageLoadStates

        try:
            self.browser.wait_for_load_state(PageLoadStates.load, timeout=timedelta(seconds=seconds))
            return True
        except Exception:
            return False

    def errors(self):
        """The page's uncaught script errors and console errors (the Browser library keeps them), newest last."""

        found = []
        try:
            found += [f"{e.get('name') or 'Error'}: {e.get('message')}" for e in self.browser.get_page_errors(last=5)
                      if isinstance(e, dict)]
        except Exception:
            pass
        try:
            found += [f"console: {e.get('text')}" for e in self.browser.get_console_log(last=20)
                      if isinstance(e, dict) and e.get("type") == "error"]
        except Exception:
            pass
        return found

    def page_count(self):
        try:
            return len(self.browser.get_page_ids())
        except Exception:
            return None

    follows_tabs = True                 # the library's active page: the suite's next keywords run there

    def tab_ids(self):
        """The ids of the context's pages (Get Page Ids), oldest first."""

        from Browser.utils.data_types import SelectionType

        try:
            return list(self.browser.get_page_ids(SelectionType.ALL, SelectionType.CURRENT, SelectionType.CURRENT))
        except Exception:
            return None

    def current_tab(self):
        from Browser.utils.data_types import SelectionType

        try:
            return (self.browser.get_page_ids(SelectionType.CURRENT, SelectionType.CURRENT,
                                              SelectionType.CURRENT) or [None])[0]
        except Exception:
            return None

    def switch_to(self, tab_id):
        try:
            self.browser.switch_page(tab_id)
            return True
        except Exception as error:
            self.last_error = " ".join(str(error).split())[:400]
            return False

    def in_frame(self, selector):
        """The frame where the selector matches an element ('iframe >>> selector' reaches into it), or None."""

        frames = self.count("iframe") or 0
        for index in range(min(frames, 10)):
            frame = f"iframe >> nth={index}"
            if self.count(f"{frame} >>> {selector}"):
                return self.evaluate(frame, "(e) => e.name || e.id || e.src || 'an iframe'") or f"iframe {index + 1}"
        return None

    def act(self, step):
        """Does a step a person showed or described (flows.py's step); True when it ran. When it did not,
        last_error says why (the Browser library's message)."""

        self.last_error = ""
        try:
            if step["action"] == "click":
                self.browser.click(step["selector"])
            elif step["action"] == "fill":
                self.browser.fill_text(step["selector"], step.get("value") or "")
            elif step["action"] == "select":
                from Browser.utils.data_types import SelectAttribute
                self.browser.select_options_by(step["selector"], SelectAttribute.value, step.get("value") or "")
            elif step["action"] == "press":
                self.browser.press_keys(step["selector"], step.get("key") or "Enter")
            elif step["action"] == "check":
                self.browser.check_checkbox(step["selector"])
            elif step["action"] == "uncheck":
                self.browser.uncheck_checkbox(step["selector"])
            elif step["action"] == "hover":
                self.browser.hover(step["selector"])
            else:
                self.last_error = f"no action {step['action']!r}"
                return False
            return True
        except Exception as error:
            self.last_error = " ".join(str(error).split())[:400]
            return False
