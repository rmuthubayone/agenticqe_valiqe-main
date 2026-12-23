"""
Run capture (run_capture.py): the Robot listener that captures the page where a test's step failed - scan.json,
screenshot and capture.json - and the page a passing body ended on ("at_end"). The Browser library is a stand-in
here: no browser, no Robot run.

Run (worktree root):
    python -m unittest agent.tests.test_run_capture -v
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import run_capture  # noqa: E402
import secret_values  # noqa: E402

URL = "http://127.0.0.1:9/orders"
SECRET = "Quiet Harbor+7731"


def scan():
    return {"version": 1, "meta": {"url": URL, "title": "Orders"}, "elements": [
        {"key": "next", "element": {"tag": "button", "role": "button", "text": "Next orders"}},
        {"key": "code", "element": {"tag": "input", "role": "textbox", "value": "typed-here",
                                    "attributes": {"type": "password", "value": "typed-here"}}},
        {"key": "note", "element": {"tag": "p", "text": f"Access code {SECRET}"}},
    ]}


class FakeBrowser:
    """The Browser library as run_capture calls it."""

    def __init__(self, popup=None, screenshot_fails=False):
        self.calls = []
        self.popup = popup
        self.screenshot_fails = screenshot_fails

    def get_url(self):
        self.calls.append("get_url")
        return URL

    def evaluate_javascript(self, selector, script, arg=None):
        if script == run_capture._TEXT_PASS_SCRIPT:
            self.calls.append("text_pass")
            return json.dumps([{"key": "status", "element": {"tag": "span", "text": "Pending"}}])
        if script == run_capture._POPUP_SCRIPT.strip():
            self.calls.append("popup")
            return self.popup
        if script == run_capture.CONTROLS_SCRIPT:
            self.calls.append("controls")
            return {"control": "close", "controls": ["close", "sign up"]}
        self.calls.append("scan")
        assert "scanPage" in script, "the scan code is what is run"
        return json.dumps(scan())

    def take_screenshot(self, filename, fullPage=False):
        self.calls.append("screenshot")
        if self.screenshot_fails:
            raise RuntimeError("no page to take")
        Path(filename + ".png").write_bytes(b"\x89PNG fake")


def keyword(kind="KEYWORD", status="PASS", name="Step", message=""):
    return SimpleNamespace(type=kind, status=status, name=name, message=message)


class CaptureCase(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="run_capture_"))
        self.folder = self.tmp / "capture"
        self.saved_secrets = dict(secret_values.SECRETS)
        secret_values.SECRETS.clear()
        secret_values.remember("user.access_code", SECRET)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(run_capture, "CAPTURE_SETTLE_S", 0).start()

    def tearDown(self):
        secret_values.SECRETS.clear()
        secret_values.SECRETS.update(self.saved_secrets)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def listener(self, browser):
        builtin = mock.Mock()
        builtin.return_value.get_library_instance.return_value = browser
        mock.patch("robot.libraries.BuiltIn.BuiltIn", builtin).start()
        listener = run_capture.run_capture(str(self.folder))
        listener.start_test(None, None)
        return listener

    def call(self, listener, result):
        """One call of the test body (or a setup / teardown): started and ended."""

        listener.start_keyword(None, result)
        listener.end_keyword(None, result)

    def record(self):
        return json.loads((self.folder / run_capture.CAPTURE_FILE).read_text(encoding="utf-8"))


class TestFailedStep(CaptureCase):

    def test_the_first_failing_step_is_captured_once(self):
        browser = FakeBrowser()
        listener = self.listener(browser)
        self.call(listener, keyword("SETUP"))
        self.call(listener, keyword(name="Open Orders"))
        self.call(listener, keyword(status="FAIL", name="Click Next",
                                    message=f"Element 'Next'\n   not found   (code {SECRET})"))
        self.call(listener, keyword(status="FAIL", name="Click Back"))     # a later failure: not captured again
        listener.end_test(None, None)
        self.call(listener, keyword("TEARDOWN"))

        record = self.record()
        self.assertEqual((record["keyword"], record["call"], record["url"]), ("Click Next", 1, URL))
        self.assertEqual(record["message"], "Element 'Next' not found (code ${secret:user.access_code})")
        self.assertNotIn("at_end", record)
        self.assertEqual(browser.calls.count("scan"), 1)
        self.assertTrue((self.folder / "screenshot.png").exists())

        written = json.loads((self.folder / run_capture.SCAN_FILE).read_text(encoding="utf-8"))
        text = json.dumps(written)
        self.assertNotIn(SECRET, text)
        self.assertNotIn("typed-here", text, "a password field's value is never written")
        self.assertEqual([e["key"] for e in written["elements"]], ["next", "code", "note", "status"])
        self.assertTrue(written["elements"][-1]["element"]["textPass"], "the page's plain text is read too")

    def test_a_soft_check_failing_inside_its_step_does_not_count(self):
        browser = FakeBrowser()
        listener = self.listener(browser)
        listener.start_keyword(None, keyword(name="Check Orders"))
        self.call(listener, keyword(status="FAIL", name="Should Be Equal"))   # inside the step (run on failure)
        listener.end_keyword(None, keyword(name="Check Orders"))              # the step itself passed
        listener.end_test(None, None)
        record = self.record()
        self.assertTrue(record["at_end"], "the body passed: the page it ended on")
        self.assertIsNone(record["keyword"])

    def test_a_covered_element_names_the_popup_and_its_close_control(self):
        browser = FakeBrowser(popup={"token": "t1", "popup": "newsletter", "control": True})
        listener = self.listener(browser)
        self.call(listener, keyword(status="FAIL", name="Click Next",
                                    message="<div class=promo> intercepts pointer events\nretrying click action"))
        self.assertEqual(self.record()["covered"], {"popup": "newsletter", "control": "close", "consent": False,
                                                    "controls": ["close", "sign up"]})

    def test_no_popup_in_front_says_so(self):
        browser = FakeBrowser(popup={"overlay": True})
        listener = self.listener(browser)
        self.call(listener, keyword(status="FAIL", name="Click Next", message="x intercepts pointer events"))
        covered = self.record()["covered"]
        self.assertEqual((covered["popup"], covered["control"]), (None, None))
        self.assertIn("an overlay", covered["error"])

    def test_a_screenshot_that_fails_keeps_the_scan(self):
        listener = self.listener(FakeBrowser(screenshot_fails=True))
        self.call(listener, keyword(status="FAIL", name="Click Next"))
        self.assertIn("no page to take", self.record()["screenshot_error"])
        self.assertTrue((self.folder / run_capture.SCAN_FILE).exists())

    def test_a_capture_that_fails_says_why(self):
        builtin = mock.Mock()
        builtin.return_value.get_library_instance.side_effect = RuntimeError("Browser library not imported")
        mock.patch("robot.libraries.BuiltIn.BuiltIn", builtin).start()
        listener = run_capture.run_capture(str(self.folder))
        listener.start_test(None, None)
        self.call(listener, keyword(status="FAIL", name="Click Next", message="not found"))
        record = self.record()
        self.assertEqual(record["error"], "RuntimeError: Browser library not imported")
        self.assertFalse((self.folder / run_capture.SCAN_FILE).exists())


class TestPassingBody(CaptureCase):

    def test_a_passing_body_is_captured_before_its_teardown(self):
        browser = FakeBrowser()
        listener = self.listener(browser)
        self.call(listener, keyword(name="Open Orders"))
        self.call(listener, keyword(name="Click Next"))
        listener.start_keyword(None, keyword("TEARDOWN"))       # captured here: the teardown closes the browser
        self.assertEqual(browser.calls.count("scan"), 1)
        listener.end_keyword(None, keyword("TEARDOWN"))
        listener.end_test(None, None)
        self.assertEqual(browser.calls.count("scan"), 1, "once")
        record = self.record()
        self.assertEqual((record["at_end"], record["call"]), (True, 1))

    def test_each_test_is_captured_on_its_own(self):
        browser = FakeBrowser()
        listener = self.listener(browser)
        self.call(listener, keyword(status="FAIL", name="Click Next"))
        listener.end_test(None, None)
        listener.start_test(None, None)
        self.call(listener, keyword(name="Open Orders"))
        listener.end_test(None, None)
        self.assertEqual(browser.calls.count("scan"), 2)
        self.assertTrue(self.record()["at_end"])

    def test_a_test_whose_setup_failed_is_not_captured_as_passed(self):
        """BUG-62: a failing setup counts as a failure: the body that never ran is not captured "at_end", no page
        is scanned, and capture.json says the setup failed (the orchestrator then saves no page for a step)."""
        browser = FakeBrowser()
        listener = self.listener(browser)
        (self.folder).mkdir(parents=True, exist_ok=True)
        (self.folder / run_capture.SCAN_FILE).write_text("{}", encoding="utf-8")       # an earlier test's scan
        self.call(listener, keyword("SETUP", status="FAIL", name="Sign In"))
        listener.start_keyword(None, keyword("TEARDOWN"))
        listener.end_keyword(None, keyword("TEARDOWN"))
        listener.end_test(None, None)
        record = self.record()
        self.assertFalse(record.get("at_end"), record)
        self.assertTrue(record["setup_failed"])
        self.assertIn("Sign In", record["error"])
        self.assertEqual(browser.calls.count("scan"), 0)
        self.assertFalse((self.folder / run_capture.SCAN_FILE).exists(), "no scan of another test is left")


if __name__ == "__main__":
    unittest.main()
