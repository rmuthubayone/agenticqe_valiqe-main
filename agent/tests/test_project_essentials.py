"""
A published Playwright project's essentials (publish_engine.py, framework maps, script_support/): the test case's
tags and priority as the tests' tags (Playwright tags, pytest marks, Robot's Test Tags); hooks of every test (its
preconditions before it, its end captured after it); a page object fixture per page; retries, workers and a project
per browser from config.json; a CI pipeline file (GitHub Actions or Azure DevOps) only when config.json asks.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
_TESTS = str(Path(__file__).resolve().parent)
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import model_builder  # noqa: E402
import publish_engine as pe  # noqa: E402
from test_publish_engine import sign_in_model  # noqa: E402

NODE = shutil.which("node")
TARGETS = ["robot", "playwright-ts", "playwright-js", "playwright-py"]


class Essentials(unittest.TestCase):

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.generated, self.apps = self.folder / "generated", self.folder / "Apps"
        self.app = self.apps / "shop"

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def publish(self, model, settings=None):
        if settings is not None:
            (self.folder / "config.json").write_text(json.dumps(settings), encoding="utf-8")
        (self.generated / "a").mkdir(parents=True, exist_ok=True)
        (self.generated / "a" / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
        return pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", TARGETS)

    def text(self, relative):
        return (self.app / relative).read_text(encoding="utf-8")

    def test_the_test_cases_tags_and_priority_are_the_tests_tags(self):
        _, _, model = model_builder.build_model({"objective": "x", "steps": [], "tags": "Smoke, Regression",
                                                 "priority": "High", "preconditions": "An account exists"},
                                                {"steps": []}, {"steps": []}, {"elements": []})
        self.assertEqual(model["tags"], ["Smoke", "Regression", "priority High"])
        self.assertEqual(model["preconditions"], ["An account exists"])
        self.publish({**sign_in_model("a"), "tags": model["tags"]})
        for spec in ("playwright-ts/tests/a.spec.ts", "playwright-js/tests/a.spec.js"):
            self.assertIn('test("a", { tag: ["@smoke", "@regression", "@priority-high"] }, async', self.text(spec))
        py = self.text("playwright-py/tests/test_a.py")
        self.assertIn("import pytest\n", py)
        self.assertIn("@pytest.mark.smoke\n@pytest.mark.regression\n@pytest.mark.priority_high\ndef test_a():", py)
        self.assertIn("Test Tags         generated    smoke    regression    priority-high",
                      self.text("Tests/generated/a.robot"))

    def test_no_tags_no_tag_option(self):
        self.publish(sign_in_model("a"))
        self.assertIn('test("a", async ({ page, shopLoginPage }) => {', self.text("playwright-ts/tests/a.spec.ts"))
        py = self.text("playwright-py/tests/test_a.py")
        self.assertNotIn("pytest", py.split('"""', 2)[2].split("if __name__")[0])
        self.assertIn("Test Tags         generated\n", self.text("Tests/generated/a.robot"))

    def test_hooks_before_and_after_each_test(self):
        self.publish({**sign_in_model("a"), "preconditions": ["An account exists"]})
        for spec in ("playwright-ts/tests/a.spec.ts", "playwright-js/tests/a.spec.js"):
            text = self.text(spec)
            self.assertIn('test.beforeEach(async ({}, testInfo) => {\n  testInfo.annotations.push({ type: '
                          '"precondition", description: "An account exists" });\n});', text)
            self.assertIn("test.afterEach(async ({ page }) => {\n  await captureEnd(page);\n});", text)
            self.assertEqual(text.count("captureEnd(page)"), 1, "the end is captured by the hook, not the body")
            self.assertLess(text.index("test.afterEach"), text.index('test("a"'))
        self.publish(sign_in_model("a"))
        self.assertNotIn("beforeEach", self.text("playwright-ts/tests/a.spec.ts"))
        conftest = self.text("playwright-py/conftest.py")
        self.assertIn("def page(request):", conftest)
        self.assertIn("    with session(getattr(request.module, \"SESSION\", None), request.node.name) as page:\n"
                      "        yield page", conftest)

    def test_a_page_object_fixture_per_page(self):
        model = sign_in_model("a")
        model["keywords"][3]["page"] = "Home"
        model["locators"][2]["pages"] = ["Home"]
        self.publish(model)
        ts = self.text("playwright-ts/support/fixtures.ts")
        self.assertIn("export const test = base.extend<Pages>({", ts)
        for page_class in ("ShopHomePage", "ShopLoginPage"):
            object_name = page_class[0].lower() + page_class[1:]
            self.assertIn(f"  {object_name}: async ({{ page }}, use) => {{ await use(new {page_class}(page)); }},", ts)
            self.assertIn(f"  {object_name}: {page_class};", ts)
            self.assertIn(f'const {{ {page_class} }} = require("../pages/methods/{page_class}");',
                          self.text("playwright-js/support/fixtures.js"))
        spec = self.text("playwright-ts/tests/a.spec.ts")
        self.assertIn('import { test } from "../support/fixtures";', spec)
        self.assertNotIn("= new Shop", spec, "the test takes its page objects as fixtures")
        conftest = self.text("playwright-py/conftest.py")
        self.assertIn("@pytest.fixture\ndef shop_home_page(page):", conftest)
        self.assertIn("from pages.shop_login_page import ShopLoginPage", conftest)
        compile(conftest, "conftest.py", "exec")
        self.assertIn("shop_login_page = ShopLoginPage(page)", self.text("playwright-py/tests/test_a.py"),
                      "a Python test still runs on its own (python tests/test_a.py)")

    def test_a_ci_file_only_when_config_json_asks(self):
        written, _ = self.publish(sign_in_model("a"))
        self.assertFalse([p for p in written if "/ci/" in Path(p).as_posix()], "off by default")
        _, warnings = self.publish(sign_in_model("a"), {"CI_PIPELINE": "github"})
        github = self.text("playwright-ts/ci/github-actions.yml")
        self.assertIn("working-directory: Apps/shop/playwright-ts", github)
        self.assertIn("      - run: npx playwright test", github)
        self.assertIn("      - run: python -m pytest tests", self.text("playwright-py/ci/github-actions.yml"))
        self.assertFalse((self.app / "playwright-ts" / "ci" / "azure-pipelines.yml").exists())
        self.assertEqual(warnings, [])
        _, warnings = self.publish(sign_in_model("a"), {"CI_PIPELINE": ["azure", "jenkins"]})
        azure = self.text("playwright-js/ci/azure-pipelines.yml")
        self.assertIn("    workingDirectory: Apps/shop/playwright-js", azure)
        self.assertIn("vmImage: ubuntu-latest", azure)
        self.assertTrue(any("CI_PIPELINE 'jenkins'" in w for w in warnings), warnings)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_javascript_files_are_valid(self):
        self.publish({**sign_in_model("a"), "tags": ["smoke"], "preconditions": ["x"]})
        for relative in ("playwright-js/support/fixtures.js", "playwright-js/tests/a.spec.js",
                         "playwright-js/support/settings.js", "playwright-js/playwright.config.js"):
            done = subprocess.run([NODE, "--check", str(self.app / relative)], capture_output=True, text=True,
                                  encoding="utf-8", timeout=60)
            self.assertEqual(done.returncode, 0, f"{relative}: {done.stderr}")

    @unittest.skipUnless(NODE, "node is not installed")
    def test_retries_workers_and_browsers_from_config_json(self):
        self.publish(sign_in_model("a"))
        settings = self.app / "playwright-js" / "support" / "settings.js"
        code = ("const s = require(process.argv[1]); console.log(JSON.stringify("
                "[s.retries(), s.workers() ?? null, s.browsers(), s.fullyParallel(), s.channelOf('firefox')]))")

        def run(config, **env):
            (self.folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
            clean = {k: v for k, v in os.environ.items() if k not in ("CI", "QE_WORKERS", "QE_BROWSER_CHANNEL")}
            done = subprocess.run([NODE, "-e", code, str(settings)], capture_output=True, text=True,
                                  encoding="utf-8", timeout=60, env={**clean, **env})
            self.assertEqual(done.returncode, 0, done.stderr)
            return json.loads(done.stdout)

        # GAP-07: one worker unless a setting says otherwise - the application under test is shared.
        self.assertEqual(run({}), [0, 1, ["chromium"], False, None], "the defaults")
        self.assertEqual(run({}, CI="true")[0], 2)
        self.assertEqual(run({"RETRIES": 1, "CI_RETRIES": 3, "WORKERS": "50%", "BROWSERS": ["chromium", "firefox"],
                              "FULLY_PARALLEL": True, "BROWSER_CHANNEL": "chrome"}),
                         [1, "50%", ["chromium", "firefox"], True, None])
        self.assertEqual(run({"CI_RETRIES": 3, "WORKERS": 4, "BROWSER": "webkit"}, CI="1")[:3], [3, 4, ["webkit"]])
        config = self.text("playwright-ts/playwright.config.ts")
        self.assertIn("  retries: retries(),", config)
        self.assertIn("projects: browsers().map((name) => ({ name, use: { browserName: name, channel: channelOf(name) "
                      "} })),", config)
        self.assertNotIn("workers: 1,", config)
        settings_ts = self.text("playwright-ts/support/settings.ts")
        self.assertIn("  if (!value) return 1;", settings_ts, "TypeScript: one worker by default too")


class PythonEssentials(unittest.TestCase):
    """GAP-07: Playwright Python gets the TypeScript project's essentials from config.json, through its map (conftest,
    requirements) and its runtime (web_common): each test in each browser, a failed test run again, test files side
    by side only when WORKERS says so (one by default)."""

    setUp, tearDown, publish, text = Essentials.setUp, Essentials.tearDown, Essentials.publish, Essentials.text

    PROBE = (
        "import web_common\n"
        "TRIES = []\n\n\n"
        "def test_probe():\n"
        "    TRIES.append(web_common.current_browser())\n"
        "    print('TRY', len(TRIES), TRIES[-1], web_common.channel_of(TRIES[-1]))\n"
        "    if len(TRIES) == 1:\n"
        "        raise AssertionError('the first try fails')\n"
    )

    def env(self, **extra):
        clean = {k: v for k, v in os.environ.items()
                 if k not in ("CI", "QE_WORKERS", "QE_BROWSER_CHANNEL", "PYTEST_ADDOPTS", "PYTHONIOENCODING")}
        return {**clean, "PYTHONIOENCODING": "utf-8", **extra}

    def pytest(self, config, **env):
        (self.folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
        project = self.app / "playwright-py"
        (project / "tests" / "test_probe.py").write_text(self.PROBE, encoding="utf-8")
        return subprocess.run([sys.executable, "-m", "pytest", "tests/test_probe.py", "-q", "-s", "-p",
                               "no:cacheprovider"], capture_output=True, text=True, encoding="utf-8", timeout=120,
                              cwd=str(project), env=self.env(**env))

    def test_retries_and_browsers_under_pytest(self):
        self.publish(sign_in_model("a"))
        self.assertIn("pytest-xdist", self.text("playwright-py/requirements.txt").split())
        done = self.pytest({})
        self.assertIn("1 failed", done.stdout, "no retry by default: " + done.stdout[-2000:] + done.stderr[-2000:])
        self.assertIn("TRY 1 chromium None", done.stdout)
        done = self.pytest({}, CI="true")
        self.assertIn("1 passed", done.stdout, "a CI pipeline: CI_RETRIES (2) " + done.stdout[-2000:])
        done = self.pytest({"RETRIES": 1, "BROWSERS": ["chromium", "firefox"], "BROWSER_CHANNEL": "chrome"})
        self.assertIn("2 passed", done.stdout, done.stdout[-2000:] + done.stderr[-2000:])
        self.assertIn("TRY 1 chromium chrome", done.stdout)
        self.assertIn("TRY 2 chromium chrome", done.stdout, "the failed try run again in its browser")
        self.assertIn("TRY 3 firefox None", done.stdout, "the next browser; a channel is a Chromium browser's")
        done = self.pytest({"RETRIES": 1, "BROWSER": "webkit"})
        self.assertIn("1 passed", done.stdout, done.stdout[-2000:])
        self.assertIn("TRY 2 webkit None", done.stdout)

    def test_workers_one_unless_config_json_says(self):
        self.publish(sign_in_model("a"))
        project = self.app / "playwright-py"
        code = ("import sys, types; sys.path.insert(0, sys.argv[1]); import conftest, web_common\n"
                "seen = []\n"
                "for option in (types.SimpleNamespace(numprocesses=None), types.SimpleNamespace()):\n"
                "    config = types.SimpleNamespace(option=option)\n"
                "    conftest.pytest_cmdline_main(config)\n"
                "    seen.append(getattr(option, 'numprocesses', 'no xdist'))\n"
                "print(web_common.workers(), seen)\n")

        def run(config, **env):
            (self.folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
            done = subprocess.run([sys.executable, "-c", code, str(project)], capture_output=True, text=True,
                                  encoding="utf-8", timeout=120, env=self.env(**env))
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout.strip()

        self.assertEqual(run({}), "1 [None, 'no xdist']", "one at a time by default: the application is shared")
        self.assertEqual(run({"WORKERS": 3}), "3 [3, 'no xdist']")
        self.assertEqual(run({"WORKERS": 3}, QE_WORKERS="2"), "2 [2, 'no xdist']")
        self.assertTrue(run({"WORKERS": "50%"}).split()[0].isdigit())


if __name__ == "__main__":
    unittest.main()
