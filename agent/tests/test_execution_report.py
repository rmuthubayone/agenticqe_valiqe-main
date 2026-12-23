"""
Tests of the Playwright execution report (agent/src/script_support/ts/executionReport.ts): a small Playwright project
is run with the reporter and its pages checked - the steps (a framework fixture as the setup), the validation points
(read from the source; a failed one from its error), the data read and written, the masking, the index page and the
PDF. Needs Node.js and the shared Playwright runtime (agent/output/ts_runtime, installed by test_pipeline's
TypeScript tests); skipped without them.

    .venv\\Scripts\\python.exe -m unittest agent.tests.test_execution_report -v
"""

import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

AGENT = Path(__file__).resolve().parents[1]
REPORTER = AGENT / "src" / "script_support" / "ts" / "executionReport.ts"
TS_RUNTIME = AGENT / "output" / "ts_runtime"
CLI = TS_RUNTIME / "node_modules" / "@playwright" / "test" / "cli.js"

CONFIG = """import { defineConfig } from '@playwright/test';
export default defineConfig({ testDir: 'tests', outputDir: 'Results/artifacts',
  reporter: [['./executionReport.ts', { formats: ['html', 'pdf'], title: 'Shop' }]], use: { screenshot: 'only-on-failure' } });
"""

FIXTURES = """import { test as base } from '@playwright/test';
export const test = base.extend<{ signedIn: void }>({
  signedIn: async ({ page }, use) => {
    await page.setContent('<label>User <input id=u></label><label>Password <input id=p type=password></label><button>Sign in</button>');
    await page.getByLabel('User').fill('avery');
    await page.getByLabel('Password').fill('S3cret!pw');
    await page.getByRole('button', { name: 'Sign in' }).click();
    await use();
  },
});
export { expect } from '@playwright/test';
"""

SPEC = """import { test, expect } from './fixtures';
import { reportInput, reportOutput, reportCheck, evidence } from '../executionReport';

const testData = { total: 'Total 4711' };

test('order is checked @smoke', async ({ page, signedIn }) => {
  await test.step('Read the data', async () => {
    await reportInput({ Order: '4711', Password: 'S3cret!pw', Email: 'jane.doe@example.com', Environment: 'QA' }, 'orders.json', 'Row 1');
  });
  await test.step('Open the order', async () => {
    await page.setContent('<h1>Order 4711</h1><div id=t>Total 4711</div><a id=l href="/x">Link</a><div id=m>Hi</div>');
    await evidence(page, 'Order page');
  });
  await test.step('Verify the order', async () => {
    await expect(page.locator('#t')).toHaveText('Total 4711');
    await expect(page.locator('#t')).toContainText(testData.total.slice(6));
    await expect(page.getByRole('heading')).toBeVisible();
    await expect(page.locator('#l')).toHaveAttribute('href', '/x');
    await reportCheck('Quantity', '2', '2', true);
  });
  await test.step('Save the order', async () => {
    await reportOutput('Order', '4711');
    await reportOutput('Delivery', '8000123');
  });
  await test.step('Check the message', async () => {
    await expect.soft(page.locator('#m'), 'greeting').toHaveText('Hello S3cret!pw', { timeout: 500 });
  });
});

test('plain calls', async ({ page }) => {
  await page.setContent('<input id=a><button>Go</button>');
  await page.locator('#a').fill('abc');
  await page.getByRole('button', { name: 'Go' }).click();
  await expect(page).toHaveTitle('');
});

test('literal in a check', async ({ page }) => {
  await page.setContent('<input id=password type=password value="Lit3ral-Pw-5150">');
  await expect.soft(page.locator('#password'), 'literal').toHaveValue('Lit3ral-Pw-0000', { timeout: 300 });
});

test('unrecorded secrets', async ({ page }) => {
  await page.setContent('<input id=password type=password><label>API key <input id=k></label><div id=m>Hi</div>');
  await page.fill('#password', 'Unrec0rded-pw');
  await test.step('Enter the key', async () => {
    await page.getByLabel('API key').fill('key-ABC-123456');
  });
  await expect.soft(page.locator('#m'), 'echo').toHaveText('Unrec0rded-pw key-ABC-123456', { timeout: 300 });
  await expect.soft(page.locator('#m'), 'env').toHaveText(process.env.QE_SECRET_PROBE || 'unset', { timeout: 300 });
});
"""


def text_of(page):
    """The page's visible text, one line per tag."""
    return html.unescape(re.sub(r"<[^>]+>", "\n", page))


@unittest.skipUnless(CLI.is_file() and shutil.which("node"), "needs Node.js and agent/output/ts_runtime")
class ExecutionReportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import _winapi
        cls.folder = Path(tempfile.mkdtemp(prefix="execution-report-"))
        (cls.folder / "tests").mkdir()
        shutil.copyfile(REPORTER, cls.folder / "executionReport.ts")
        (cls.folder / "playwright.config.ts").write_text(CONFIG, encoding="utf-8")
        (cls.folder / "tests" / "fixtures.ts").write_text(FIXTURES, encoding="utf-8")
        (cls.folder / "tests" / "order.spec.ts").write_text(SPEC, encoding="utf-8")
        _winapi.CreateJunction(str(TS_RUNTIME / "node_modules"), str(cls.folder / "node_modules"))
        env = {k: v for k, v in os.environ.items() if not k.startswith("EXECUTION_REPORT")}
        env["QE_SECRET_PROBE"] = "Env-Cred-8642"
        cls.run_result = subprocess.run(["node", str(CLI), "test", "--reporter=list,./executionReport.ts"],
                                        cwd=cls.folder, capture_output=True, text=True, encoding="utf-8", env=env,
                                        timeout=300)
        cls.report = cls.folder / "Results" / "report"

    @classmethod
    def tearDownClass(cls):
        junction = cls.folder / "node_modules"
        if junction.exists():
            os.rmdir(junction)
        shutil.rmtree(cls.folder, ignore_errors=True)

    def page(self, name):
        return (self.report / name).read_text(encoding="utf-8")

    def test_pages(self):
        self.assertEqual(self.run_result.returncode, 1, self.run_result.stdout[-2000:] + self.run_result.stderr[-2000:])
        names = sorted(p.name for p in self.report.iterdir() if not p.name.startswith("."))
        self.assertEqual(names, ["index.html", "order - literal in a check.html", "order - order is checked @smoke.html",
                                 "order - plain calls.html", "order - unrecorded secrets.html"],
                         "the command line's reporter has no options: html only, next to the outputDir")
        index = self.page("index.html")
        self.assertEqual(len(re.findall(r'<a href="order%20-%20', index)), 4)
        self.assertIn("Delivery", text_of(index), "the data summary: the values written")

    def test_no_secret_shows(self):
        for page in self.report.glob("*.html"):
            text = page.read_text(encoding="utf-8")
            for secret in ("S3cret!pw", "jane.doe@example.com"):
                self.assertNotIn(secret, text, f"{secret} in {page.name}")

    def test_unrecorded_secrets_are_masked(self):
        """SEC-103: a value typed by a plain fill into a field whose locator or source line names a secret, and a
        QE_SECRET_* value, are masked in step names, hints and errors; the footer says screenshots are not."""
        page = self.page("order - unrecorded secrets.html")
        for secret in ("Unrec0rded-pw", "key-ABC-123456", "Env-Cred-8642"):
            self.assertNotIn(secret, page)
        self.assertIn("Hi", text_of(page), "the value found stays")
        self.assertIn("screenshots are not masked", page)

    def test_a_secret_literal_in_the_statement_of_a_check_is_not_printed(self):
        """BUG-119 / TST-15: the report renders the source statement of a check; a literal secret written in it
        (never recorded by the test) is masked, whichever page shows it."""
        page = self.page("order - literal in a check.html")
        hints = re.findall(r'<div class="hint mono">(.*?)</div>', page, re.S)
        statements = [h for h in hints if "toHaveValue" in h]
        self.assertEqual(len(statements), 1, hints)
        self.assertNotIn("Lit3ral", statements[0])
        self.assertIn("••••", statements[0], "the literal is replaced by the mask")

    def test_steps(self):
        page = self.page("order - order is checked @smoke.html")
        titles = re.findall(r'<div class="title">([^<]*)', page)
        self.assertEqual(titles, ["Setup: signedIn", "Read the data", "Open the order", "Verify the order",
                                  "Save the order", "Check the message"])
        self.assertRegex(page, r'Steps passed</div><div class="value">5 / 6<')
        self.assertRegex(page, r'Screenshots</div><div class="value">2<', "the evidence, and Playwright's at failure")
        self.assertIn("Screenshot at failure", page)
        plain = self.page("order - plain calls.html")
        self.assertIn("order.spec.ts:32 · page.locator(&#39;#a&#39;).fill(&#39;abc&#39;)", plain,
                      "a call outside a test.step: its source line")

    def test_validation_points(self):
        page = self.page("order - order is checked @smoke.html")
        self.assertRegex(page, r'Validations passed</div><div class="value">5 / 6<')
        rows = re.findall(r'<tr class="(pass|fail)-row">(.*?)</tr>', page, re.S)
        cells = [[text_of(c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)] for _, row in rows]
        fields = [c[-4].split("\n")[0] for c in cells]
        self.assertEqual(fields, ["locator('#t')", "locator('#t')", "getByRole('heading')", "locator('#l') · href",
                                  "Quantity", "locator('#m')"])
        expected = [c[-3] for c in cells]
        self.assertEqual(expected[:5], ["Total 4711", "contains testData.total.slice(6)", "visible", "/x", "2"])
        self.assertIn('<span class="expr">contains testData.total.slice(6)</span>', page, "an expression, not a value")
        # the failed soft check: its values from the error, the secret in the value expected masked
        self.assertEqual(rows[-1][0], "fail")
        self.assertEqual((cells[-1][-3], cells[-1][-2]), ("Hello ••••••••", "Hi"))
        self.assertIn("greeting: expect(locator).toHaveText(expected) failed", page)

    def test_data(self):
        page = self.page("order - order is checked @smoke.html")
        text = text_of(page)
        self.assertIn("ja••••@e••••.com", text)
        self.assertEqual(page.count('<span class="tag mask">masked</span>'), 3, "the legend, Password and Email")
        self.assertRegex(page, r"<td>Order</td><td class=\"mono\">4711</td><td class=\"mono\"><b>4711</b>.*?unchanged")
        self.assertRegex(page, r"<td>Delivery</td><td class=\"mono\"><span class=\"hint\">not read</span>.*?written")
        self.assertIn("<dt>Environment</dt><dd>QA</dd>", page, "the environment of the test's data")
        self.assertIn("<dt>Data row</dt><dd>Row 1</dd>", page)

    def test_pdf_and_formats(self):
        out = self.folder / "pdf"
        env = {k: v for k, v in os.environ.items() if not k.startswith("EXECUTION_REPORT")}
        env.update(EXECUTION_REPORT_DIR=str(out), EXECUTION_REPORT="pdf")
        run = subprocess.run(["node", str(CLI), "test", "-g", "plain"], cwd=self.folder, capture_output=True,
                             text=True, encoding="utf-8", env=env, timeout=300)
        self.assertEqual(run.returncode, 0, run.stdout[-2000:] + run.stderr[-2000:])
        self.assertEqual(sorted(p.name for p in out.iterdir() if not p.name.startswith(".")), ["order - plain calls.pdf"],
                         "pdf only: the pages are printed, then removed")
        self.assertTrue((out / "order - plain calls.pdf").read_bytes().startswith(b"%PDF"))
        self.assertEqual(json.loads((out / ".execution-report.json").read_text(encoding="utf-8"))["files"],
                         ["order - plain calls.pdf"])


if __name__ == "__main__":
    unittest.main()
