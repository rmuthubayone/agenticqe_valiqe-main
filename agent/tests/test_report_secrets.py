"""
Secrets in build reports (review finding SEC-70): run_report.json's error, traceback and failure cause, the line
printed for an error, an error snapshot's HTML, and a short secret quoted in a text. The Python runtime's twin of the
execution report's masking (SEC-103: a value typed into a secret field is masked in what the run prints; the
TypeScript report is checked in test_execution_report). One misuse test per way in.

    python -m unittest agent.tests.test_report_secrets -v
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import secret_values  # noqa: E402

TYPED = "Tr0ub4dor&3"           # a password the test case types
KNOWN = "s3cret-from-credentials"
ENV = "env-only-Secret-99"


def build(error, steps=None):
    """(report returned, report saved, printed) of a build whose stages raise error."""

    import orchestrator
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        case = tmp / "t1.json"
        case.write_text(json.dumps({"objective": "o", "steps": steps or [
            {"step": 1, "action": "Open the page"},
            {"step": 2, "action": "Enter the password", "data": TYPED}]}), encoding="utf-8")
        out = tmp / "generated" / "t1"
        args = mock.MagicMock(start_at="expand", run="none", suite="t1", fresh=False, stop_after=None,
                              framework_targets="robot")
        printed = io.StringIO()
        with mock.patch.dict(os.environ, {"QE_APP_INDEX": "0", "QE_SECRET_TOKEN": ENV}), \
                mock.patch.dict(secret_values.SECRETS, {"login.password": KNOWN}), \
                mock.patch.object(orchestrator, "run_stages", side_effect=error), \
                mock.patch.object(orchestrator, "build_partial", lambda *a, **k: None), \
                contextlib.redirect_stdout(printed):
            report = orchestrator.run_test(case, out, lambda source: ([], tmp / "crawl"), args)
        saved = (out / "run_report.json").read_text(encoding="utf-8")
    return report, saved, printed.getvalue()


class BuildReport(unittest.TestCase):
    def assert_hidden(self, *texts):
        for text in texts:
            for value in (TYPED, KNOWN, ENV):
                self.assertNotIn(value, text)

    def test_an_unexpected_error_and_its_traceback_keep_no_secret(self):
        report, saved, printed = build(RuntimeError(f"could not type {TYPED} / {KNOWN} / {ENV}"))
        self.assertIn("traceback", json.loads(saved))
        self.assertIn("unexpected error", json.loads(saved)["error"])
        self.assert_hidden(saved, printed, json.dumps(report))
        self.assertIn("${secret:login.password}", saved)
        self.assertIn(secret_values.MASK, saved)

    def test_a_stage_error_and_its_failure_cause_keep_no_secret(self):
        import orchestrator
        report, saved, printed = build(orchestrator.StageError(f"step 2: no field took '{TYPED}' ({KNOWN}, {ENV})"))
        self.assertIn("step 2", json.loads(saved)["error"])
        self.assert_hidden(saved, printed, json.dumps(report))

    def test_a_secret_named_data_field_is_hidden_too(self):
        report, saved, _ = build(RuntimeError("bad value 9876-5432"),
                                 steps=[{"step": 1, "action": "Fill the form", "Card Number": "9876-5432"}])
        self.assertNotIn("9876-5432", saved)

    def test_plain_data_stays(self):
        _, saved, _ = build(RuntimeError("no product Blue Shirt"),
                            steps=[{"step": 1, "action": "Search", "data": "Blue Shirt"}])
        self.assertIn("Blue Shirt", saved)


class ShortSecrets(unittest.TestCase):
    def test_a_short_secret_quoted_in_a_text_is_hidden(self):
        with mock.patch.dict(secret_values.SECRETS, {"pin": "482"}):
            text = secret_values.redact_text("typed '482' into PIN; step 482 of 900")
            self.assertEqual(text, "typed '${secret:pin}' into PIN; step 482 of 900")
            self.assertEqual(secret_values.redact({"value": "482"}), {"value": "${secret:pin}"})

    def test_a_short_test_value_quoted_is_masked(self):
        masked = secret_values.mask_values({"error": 'fill("#pin", "739") failed after 739 ms'}, {"739"})
        self.assertEqual(masked["error"], 'fill("#pin", "********") failed after 739 ms')


class TypedIntoPasswordField(unittest.TestCase):
    def test_a_value_typed_into_a_password_field_is_masked_in_received_text(self):
        """NEW-22 misuse: a literal typed into a password-type field, named by no secret word, is quoted in a
        Playwright Expected/Received error; the written error hides it. Text typed elsewhere stays shown."""
        with mock.patch.dict(secret_values.SECRETS, {}, clear=True):
            secret_values.remember_typed("plain-Hunter42", "PASSWORD")
            secret_values.remember_typed("blue shoes", "text")
            error = 'Expected: ""\nReceived: "plain-Hunter42"\nfilled "blue shoes"'
            text = secret_values.redact_text(error)
            self.assertNotIn("plain-Hunter42", text)
            self.assertNotIn("plain-hunter42", secret_values.redact_text(error.lower()))
            self.assertIn('"blue shoes"', text)
            secret_values.remember_typed("plain-Hunter42", "password")
            self.assertEqual(len(secret_values.SECRETS), 1, "a value typed twice is kept once")


class ErrorSnapshot(unittest.TestCase):
    PAGE = ('<html><head><meta name="csrf-token" content="CSRF123456"><meta name="description" content="Shop">'
            '</head><body><form><input type="hidden" name="__RequestVerificationToken" value="RVT987654">'
            "<input value='typed-pass-1' type=password name=pw><input name=\"api_key\" value=\"AK-1\">"
            '<input name="city" value="Springfield"><input type="HIDDEN" value=SESSIONX9></form></body></html>')

    def test_hidden_password_and_secret_named_values_are_blanked(self):
        html = secret_values.clean_html(self.PAGE)
        for value in ("CSRF123456", "RVT987654", "typed-pass-1", "AK-1", "SESSIONX9"):
            self.assertNotIn(value, html)
        self.assertIn('value="Springfield"', html)
        self.assertIn('content="Shop"', html)
        self.assertIn("type=password", html)

    def test_the_crawler_writes_its_snapshot_cleaned(self):
        import crawler
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import crawl_patch
        with tempfile.TemporaryDirectory() as tmp, \
                crawl_patch.object(crawler, "page_screenshot", lambda *a, **k: None), \
                mock.patch.dict(secret_values.SECRETS, {"login.password": KNOWN}):
            page = SimpleNamespace(content=lambda: self.PAGE + f"<p>{KNOWN}</p>")
            fake = SimpleNamespace(page=page, snapshots=0, out=Path(tmp), config={},
                                 _pictures_allowed=lambda: True)
            self.assertIsNotNone(crawler.PageCrawl._snapshot(fake, "failed"))
            written = "".join(p.read_text(encoding="utf-8") for p in Path(tmp).rglob("*.html"))
        self.assertIn("Springfield", written)
        for value in ("CSRF123456", "RVT987654", "typed-pass-1", KNOWN):
            self.assertNotIn(value, written)


class PythonRuntimeTyping(unittest.TestCase):
    """SEC-103: a value typed by BasePage.fill into a password field, or a field whose selector names a secret, is
    masked in what the run prints after, recorded in a data column or not."""

    PROBE = """
import playwright_support as s, web_common as w

class Field:
    def __init__(self, selector, kind=None):
        self.selector, self.kind, self.first = selector, kind, self
    def __str__(self):
        return f"<Locator frame=<Frame name= url='http://127.0.0.1/reset-password'> selector='{self.selector}'>"
    def get_attribute(self, name, timeout=None):
        return self.kind
    def fill(self, value):
        pass

page = s.BasePage.__new__(s.BasePage)
page.resolve = lambda target, wait=True: target
page.fill(Field('#pw', 'password'), 'Typed-Pw-1')
page.fill(Field('internal:label="API Key"i'), 'key-445566')
page.fill(Field('#email'), 'plain.user@example.org')
print(w.masked('error: got Typed-Pw-1 key-445566 plain.user@example.org'))
"""

    def test_a_typed_secret_is_masked_in_what_the_run_prints(self):
        support = Path(_SRC) / "script_support"
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("web_common.py", "playwright_support.py"):
                shutil.copy(support / name, Path(tmp) / name)
            env = {k: v for k, v in os.environ.items() if not k.startswith("QE_")}
            env["PYTHONIOENCODING"] = "utf-8"
            out = subprocess.run([sys.executable, "-c", self.PROBE], cwd=tmp, capture_output=True, text=True,
                                 env=env, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("Typed-Pw-1", out.stdout)
        self.assertNotIn("key-445566", out.stdout)
        self.assertIn("plain.user@example.org", out.stdout, "a field on a page whose address names a secret is not one")


if __name__ == "__main__":
    unittest.main()
