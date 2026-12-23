"""
RUL-05: Playwright Python and Playwright JavaScript are built natively, as Playwright TypeScript is - through the same
test model, action maps and publish engine, differing only by their framework maps (framework_maps/playwright-py.json,
playwright-js.json). Each is built end to end - the generate and publish stages, from a recorded build's plans
(fixtures/recorded_build/) - in processes where Robot Framework and the Robot generator cannot be imported, and the code
it writes compiles and loads: python -m py_compile and an import of every file (Python), node --check of every file
(JavaScript), and, where the shared Playwright runtime is installed, each page class required and the spec listed by
Playwright Test.

    python -m unittest agent.tests.test_build_languages -v
"""

import ast
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from argparse import Namespace
from unittest import mock
from pathlib import Path

_TESTS = Path(__file__).resolve().parent
_SRC = _TESTS.parent / "src"
for _path in (str(_SRC), str(_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import action_map  # noqa: E402
import framework_publisher  # noqa: E402
import plugin_script  # noqa: E402
import publish_engine as pe  # noqa: E402
import run_stage  # noqa: E402
import script_language  # noqa: E402
import script_publisher  # noqa: E402
import stages_publish  # noqa: E402
import test_model as m  # noqa: E402
from test_build_neutral import SUITE, TEST, Build  # noqa: E402

# The shared Playwright runtime (node_modules with @playwright/test), installed by the pipeline's tests.
# (QE_TS_RUNTIME: another checkout's, for a worktree that has none.)
TS_RUNTIME = Path(os.environ.get("QE_TS_RUNTIME") or _SRC.parent / "output" / "ts_runtime") / "node_modules"
NODE = shutil.which("node")
LANGUAGE_WORDS = re.compile(r"typescript|javascript|python|playwright-(ts|js|py)|\.spec\.|\.py\b|\.ts\b|\.js\b", re.I)


def build(framework_target):
    """A build of the recorded test for one framework, Robot and the Robot generator refused: (build, error)."""

    tmp = tempfile.TemporaryDirectory()
    built = Build(tmp.name, framework="shop", targets=framework_target)
    try:
        built.run(hidden=("robot", "robot_generator"))
    except Exception as error:          # the stage's error and its log, for the assertion that follows
        return tmp, built, f"{error}\n--- generate.log\n{built.log('generate')[-3000:]}"
    return tmp, built, None


def code_strings(source):
    """The string constants of a module or class's code, its docstrings left out."""

    tree = ast.parse(textwrap.dedent(source))
    docs = {id(node.body[0].value) for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body
            and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
    return [node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs]


def refused(built):
    return built.refused.read_text(encoding="utf-8").strip() if built.refused.exists() else ""


class BuiltNatively:
    """What every script framework's build must show (mixed into one class per framework)."""

    TARGET = None

    @classmethod
    def setUpClass(cls):
        cls.tmp, cls.build, cls.failed = build(cls.TARGET)
        cls.amap = script_language.load(cls.TARGET)
        cls.root = cls.build.apps / "shop" / cls.amap["files"]["folder"]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.assertIsNone(self.failed)

    def files(self, suffix):
        return sorted(p for p in self.root.rglob(f"*{suffix}") if "node_modules" not in p.parts)

    def test_the_build_never_imports_robot_or_the_robot_generator(self):
        self.assertEqual(refused(self.build), "", "imports refused")
        scripts = [Path(command[1]).name for command in self.build.commands]
        self.assertIn("model_builder.py", scripts)
        self.assertIn("framework_publisher.py", scripts)
        self.assertNotIn("robot_generator.py", scripts)
        self.assertFalse((self.build.out / f"{SUITE}.robot").exists())

    def test_nothing_of_another_framework_is_published(self):
        published = [p for p in self.build.apps.rglob("*") if p.is_file()]
        self.assertEqual([p for p in published if p.suffix in (".robot", ".resource")], [])
        others = {script_language.load(t)["files"]["folder"] for t in script_language.script_targets()} - \
            {self.amap["files"]["folder"]}
        self.assertEqual([p for p in published if set(p.relative_to(self.build.apps).parts) & others], [])

    def test_the_page_classes_and_the_test_are_where_the_map_puts_them(self):
        writer = pe.ScriptWriter(self.amap)
        test = self.root / writer.test_path(TEST)
        self.assertTrue(test.is_file(), sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*")))
        pages = [self.root / writer.page_path(c) for c in ("ShopAccountPage", "ShopCatalogPage", "ShopSignInPage")]
        self.assertEqual([p for p in pages if not p.is_file()], [])
        self.assertTrue((self.build.apps / "shop" / "Pages" / "locators" / "ShopCatalogPage.locators.json").is_file())
        code = [test.read_text(encoding="utf-8")] + [p.read_text(encoding="utf-8") for p in pages]
        for text in code:
            self.assertNotIn("${", text, "no Robot cell")
            self.assertNotIn("***", text, "no Robot table")

    def test_one_comment_line_per_step(self):
        writer = pe.ScriptWriter(self.amap)
        text = (self.root / writer.test_path(TEST)).read_text(encoding="utf-8")
        prefix = script_language.language(self.amap).comment("Step ")
        steps = [line.strip() for line in text.splitlines() if line.strip().startswith(prefix)]
        self.assertEqual(len(steps), 12, steps)

    def test_the_build_says_the_frameworks_language(self):
        args = Namespace(framework="shop", framework_targets=self.TARGET)
        self.assertEqual(stages_publish.framework_language(args), self.amap["title"])
        self.assertEqual(run_stage.script_target(args), self.TARGET)
        self.assertIsNone(run_stage.engine_robot_root({"args": args}), "no Robot run")
        spec = run_stage.playwright_spec({"args": Namespace(framework="shop", framework_targets=self.TARGET,
                                                            apps_dir=str(self.build.apps)), "out": self.build.out})
        self.assertTrue(spec.is_file(), spec)


class APlaywrightPythonBuild(BuiltNatively, unittest.TestCase):
    TARGET = "playwright-py"

    def test_the_methods_are_the_python_runtimes(self):
        methods = "\n".join(p.read_text(encoding="utf-8") for p in (self.root / "pages").glob("*.py"))
        for call in ("self.click_as_user(", "self.fill(", "self.select_option(", "self.check_as_user(",
                     "self.get_text(", "self.reveal_for(", 'by="label"'):
            self.assertIn(call, methods)
        self.assertIn("def enter_email_and_display_name(self, email, display_name):", methods, "a flow")
        self.assertIn("        self.click_sign_in()", methods, "a flow calls its page's own methods")
        self.assertNotIn("await", methods)
        self.assertNotIn("this.", methods)

    def test_every_file_compiles(self):
        files = self.files(".py")
        self.assertGreaterEqual(len(files), 6)
        done = subprocess.run([sys.executable, "-m", "py_compile", *map(str, files)], capture_output=True,
                              text=True, encoding="utf-8", timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_test_and_its_pages_import(self):
        # Loaded as a run of the test would load it (its imports: the runtime, the page classes), the test not run.
        test = self.root / pe.ScriptWriter(self.amap).test_path(TEST)
        code = ("import runpy, sys; names = runpy.run_path(sys.argv[1], run_name='load_only'); "
                "print(sorted(n for n in names if n.startswith('test_') or n.startswith('Shop')))")
        done = subprocess.run([sys.executable, "-c", code, str(test)], capture_output=True, text=True,
                              encoding="utf-8", timeout=120, cwd=str(self.root),
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("'test_shop_order'", done.stdout)
        self.assertIn("'ShopCatalogPage'", done.stdout)

    def test_a_dry_run_loads_the_test_with_python_not_robot(self):
        args = Namespace(framework="shop", framework_targets=self.TARGET, apps_dir=str(self.build.apps), run="dry",
                         browser="headless", run_timeout=0, parallel=1, discover=0)
        context = {**self.build.context, "args": args, "report": {"stages": {}}}
        commands = []
        real = run_stage.run_command

        def run_command(context, stage, command, **kwargs):
            commands.append([str(part) for part in command])
            return real(context, stage, command, **kwargs)

        with mock.patch.object(run_stage, "run_command", run_command):
            run_stage.stage_run(context)
        self.assertEqual(context["report"]["run_result"]["result"], "PASS", self.build.log("run"))
        self.assertEqual(commands[0][:2], [sys.executable, "-c"])
        self.assertFalse(any("robot" in part for part in commands[0][:3]))


class APlaywrightJavaScriptBuild(BuiltNatively, unittest.TestCase):
    TARGET = "playwright-js"

    def test_the_methods_are_the_javascript_runtimes(self):
        methods = "\n".join(p.read_text(encoding="utf-8") for p in (self.root / "pages" / "methods").glob("*.js"))
        for call in ("this.clickAsUser(", "this.fill(", "this.selectOption", "this.checkAsUser(", "this.getText(",
                     "this.revealFor(", "module.exports = { ShopCatalogPage };"):
            self.assertIn(call, methods)
        self.assertNotIn(": any", methods, "no TypeScript type")
        self.assertNotIn("import ", methods)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_every_file_is_valid_javascript(self):
        files = self.files(".js")
        self.assertGreaterEqual(len(files), 10)
        for file in files:
            done = subprocess.run([NODE, "--check", str(file)], capture_output=True, text=True, encoding="utf-8",
                                  timeout=60)
            self.assertEqual(done.returncode, 0, f"{file}: {done.stderr}")

    @unittest.skipUnless(NODE and (TS_RUNTIME / "@playwright" / "test").is_dir(),
                         "needs node and the shared Playwright runtime (agent/output/ts_runtime)")
    def test_the_page_classes_load_and_playwright_lists_the_spec(self):
        env = {**os.environ, "NODE_PATH": str(TS_RUNTIME)}
        for page in sorted((self.root / "pages" / "methods").glob("*.js")):
            code = f"const m = require({json.dumps(str(page))}); console.log(Object.keys(m).join(','))"
            done = subprocess.run([NODE, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=60,
                                  env=env)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(done.stdout.strip(), page.stem)
        cli = TS_RUNTIME / "@playwright" / "test" / "cli.js"
        spec = pe.ScriptWriter(self.amap).test_path(TEST)
        done = subprocess.run([NODE, str(cli), "test", "--config", str(self.root / "playwright.config.js"), "--list",
                               spec], capture_output=True, text=True, encoding="utf-8", timeout=120, env=env,
                              cwd=str(self.root))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Shop order", done.stdout)


# ============================================================
# One writer, the languages in data
# ============================================================

class AWithdrawnFrameworkIsRefusedByName(unittest.TestCase):
    """ARC-44: a framework no longer offered (withdrawn_frameworks.json) is no target; asking for it - the publish
    engine, the framework publisher or the build's command - stops with a message naming it, not a crash and not
    silently ignored."""

    def test_asking_for_a_withdrawn_framework_says_it_is_no_longer_offered(self):
        gone = script_language.withdrawn()
        self.assertIn("vibium", gone, "the product owner's decision of 24 Nov 2026")
        for name in gone:
            self.assertNotIn(name, script_language.script_targets())
            self.assertNotIn(name, framework_publisher.TARGETS)
            self.assertFalse((action_map.MAPS_DIR / f"{name}.json").exists(), name)
            for publish in (lambda: framework_publisher.publish_framework("shop", targets=["robot", name]),
                            lambda: pe.publish("shop", targets=[name])):
                with self.assertRaises(ValueError) as raised:
                    publish()
                self.assertIn(f"{name} is no longer offered", str(raised.exception))
                self.assertIn("playwright-py", str(raised.exception), "what to choose instead")
        self.assertIn("unknown framework target(s) nosuch", script_language.not_offered(["nosuch"], pe.TARGETS))
        self.assertEqual(script_language.not_offered(["robot", "playwright"], framework_publisher.TARGETS), "")

    def test_the_commands_say_so_and_stop(self):
        import contextlib
        import io
        name = sorted(script_language.withdrawn())[0]
        with tempfile.TemporaryDirectory() as folder:
            out = io.StringIO()
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as stopped:
                framework_publisher.main(["--app", "shop", "--apps", folder, "--targets", name])
            self.assertEqual(stopped.exception.code, 1)
            self.assertIn(f"ERROR: {name} is no longer offered", out.getvalue())
            self.assertEqual(list(Path(folder).iterdir()), [], "nothing written")
        import orchestrator
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as stopped,                 mock.patch.object(orchestrator, "run_batch", side_effect=AssertionError("ran")):
            orchestrator.main(["--framework", "shop", "--framework-targets", f"playwright-ts,{name}"])
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn(f"{name} is no longer offered", err.getvalue())


class TheLanguagesAreData(unittest.TestCase):

    def test_the_script_frameworks_are_the_maps_with_a_language(self):
        self.assertEqual(script_language.script_targets(), ("playwright-js", "playwright-py", "playwright-ts"))
        self.assertEqual(pe.TARGETS, ("robot", "playwright-js", "playwright-py", "playwright-ts"))
        self.assertEqual(script_language.canonical("playwright"), "playwright-py", "the older name")
        for target in script_language.script_targets():
            amap = action_map.load(target)
            for block in ("language", "files", "runtime", "actions"):
                self.assertIn(block, amap, target)

    def test_every_map_writes_every_action_of_the_model(self):
        language = {"comment", "unsupported", "resolve", "return", "call"}       # what a language writes itself
        for target in script_language.script_targets():
            self.assertEqual(sorted(m.OPS - set(action_map.load(target)["actions"]) - language), [], target)

    def test_the_writer_and_the_plug_in_name_no_language(self):
        sources = {"plugin_script.py": inspect.getsource(plugin_script),
                   "script_language.py": inspect.getsource(script_language),
                   "publish_engine.ScriptWriter": inspect.getsource(pe.ScriptWriter)}
        for name, source in sources.items():
            named = [s for s in code_strings(source) if LANGUAGE_WORDS.search(s)]
            self.assertEqual(named, [], f"{name} names a language: framework differences live in the maps")

    def test_a_change_of_the_map_is_a_change_of_the_code(self):
        # The JavaScript map with a framework's own method and its own layout: nothing else changed.
        own = json.loads(json.dumps(action_map.load("playwright-js")))
        own["framework"] = "customer-js"
        own["actions"]["click_as_user"] = {"*": "await this.clickAsUser({0:target})",
                                           "link": "await this.followLink({0:target})"}
        own["files"]["folder"] = "e2e"
        own["files"]["test"] = "specs/{test}.test.js"
        own["language"]["comment"] = "/* {text} */"
        writer = pe.ScriptWriter(own)
        self.assertEqual(writer.test_path("Shop_order"), "specs/Shop_order.test.js")
        body, _, _ = plugin_script.emit_keyword([], [m.op("comment", m.text("Open the menu")),
                                                     m.op("click_as_user", m.loc("MENU"))],
                                                {"MENU": ("menu", [])}, amap=own, kinds={"MENU": "link"})
        self.assertEqual(body, ["/* Open the menu */", 'await this.followLink(this.locate("menu"));'])

    def test_a_secret_is_filled_without_being_logged_where_the_map_has_a_form_for_it(self):
        """RES-A: a variable named as a secret (the one shared rule) is filled by the map's "fill_secret" form (Robot
        Browser: Fill Secret, the variable by name so the log shows the name); a plain one by "fill"; a map with no
        secret form (the Playwright ones) writes "fill" for both."""
        import plugin_robot
        entries = {"PASSWORD_INPUT": ("passwordInput", []), "NAME_INPUT": ("nameInput", [])}
        robot = action_map.load("robot")
        for variable, keyword, cell in (("password", "Fill Secret", "$password"), ("card_number", "Fill Secret", "$card_number"),
                                        ("cvv", "Fill Secret", "$cvv"), ("gift_card_pin", "Fill Secret", "$gift_card_pin"),
                                        ("name", "Fill Text", "${name}"), ("passenger_name", "Fill Text", "${passenger_name}")):
            lines, _ = plugin_robot.emit_keyword([variable], [m.op("fill", m.loc("PASSWORD_INPUT"), m.var(variable))],
                                                 {}, robot)
            self.assertIn(f"{keyword}    ${{PASSWORD_INPUT}}    {cell}", lines[-1].strip(), variable)
        ts = action_map.load("playwright-ts")
        body, _, _ = plugin_script.emit_keyword(["password"], [m.op("fill", m.loc("PASSWORD_INPUT"), m.var("password"))],
                                                entries, amap=ts)
        self.assertEqual(body, ['await this.fill(this.locate("passwordInput"), password);'])

    def test_one_keyword_in_each_language(self):
        ops = [m.op("fill", m.loc("EMAIL"), m.var("email")),
               m.op("get_text", m.loc("TOTAL"), assign="total"),
               m.op("unsupported", m.text("Drag    x")),
               m.op("return", m.var("total"))]
        entries = {"EMAIL": ("emailInput", []), "TOTAL": ("orderTotal", ["currency"])}
        expected = {
            "playwright-ts": (['await this.fill(this.locate("emailInput"), email);',
                               'let total = await this.getText(this.locate("orderTotal", { currency: currency }));',
                               'throw new Error("No TypeScript form for: Drag    x");', "return total;"],
                              ["email: any"]),
            "playwright-js": (['await this.fill(this.locate("emailInput"), email);',
                               'let total = await this.getText(this.locate("orderTotal", { currency: currency }));',
                               'throw new Error("No JavaScript form for: Drag    x");', "return total;"],
                              ["email"]),
            "playwright-py": (['self.fill(self.locate("emailInput"), email)',
                               'total = self.get_text(self.locate("orderTotal", currency=currency))',
                               'raise NotImplementedError("No Python form for: Drag    x")', "return total"],
                              ["email"]),
        }
        for target, (body, params) in expected.items():
            got_body, got_params, unsupported = plugin_script.emit_keyword(["email"], ops, entries,
                                                                           amap=action_map.load(target))
            self.assertEqual(got_body, body, target)
            self.assertEqual(got_params, params, target)
            self.assertEqual(unsupported, ["Drag    x"], target)

    def test_the_older_python_target_is_built_by_the_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            generated, apps = Path(tmp) / "generated", Path(tmp) / "Apps"
            (generated / "t").mkdir(parents=True)
            model = {"model_version": 1, "test_name": "t", "locators": [
                {"name": "SAVE", "selector": "#save", "pages": ["Home"], "kind": "button"}],
                "keywords": [{"name": "Click Save", "page": "Home", "params": [],
                              "ops": [m.op("click_as_user", m.loc("SAVE"))]}],
                "steps": [{"step": 1, "keyword": "Click Save", "page": "Home", "args": [],
                           "ops": [m.op("comment", m.text("Step 1: Click Save"))]}],
                "data": {"APP_URL": "https://example.com/"}}
            (generated / "t" / f"{SUITE}.parts.json").write_text(json.dumps(model), encoding="utf-8")
            framework_publisher.publish_framework("shop", "Shop", generated, apps, SUITE, ["playwright"])
            page = apps / "shop" / "playwright" / "pages" / "shop_home_page.py"     # the older name keeps its folder
            self.assertIn('self.click_as_user(self.locate("save"))', page.read_text(encoding="utf-8"))
            framework_publisher.publish_framework("shop", "Shop", generated, apps, SUITE, ["playwright-py"])
            self.assertTrue((apps / "shop" / "playwright-py" / "pages" / "shop_home_page.py").exists())
            self.assertFalse((apps / "shop" / "Pages" / "ShopHomePage.resource").exists(), "no Robot keyword read")


class TheJavaScriptRuntimeIsTheTypeScriptOnes(unittest.TestCase):
    """script_support/js/ is the JavaScript form of script_support/ts/: both give the same names, so a test runs the
    same in either."""

    TS_EXPORT = re.compile(r"^export (?:async )?(?:function|const|class|let)\s+(\w+)|^export \{ ([\w, ]+) \} from",
                           re.M)
    JS_EXPORT = re.compile(r"^exports\.(\w+) = (?!void 0)", re.M)
    MEMBER_TS = re.compile(r"^  (?:(?:async|private|protected|public|readonly|static|get)\s+)*(\w+)\s*[(=:;<]", re.M)
    MEMBER_JS = re.compile(r"^    (?:(?:async|static|get)\s+)*(\w+)\s*[(=;]", re.M)

    def exported(self, name):
        ts = (script_publisher.SUPPORT_DIR / "ts" / f"{name}.ts").read_text(encoding="utf-8")
        js = (script_publisher.SUPPORT_DIR / "js" / f"{name}.js").read_text(encoding="utf-8")
        ts_names = set()
        for single, many in self.TS_EXPORT.findall(ts):
            ts_names |= {single} if single else {n.strip() for n in many.split(",")}
        if re.search(r"^export default ", ts, re.M):
            ts_names.add("default")
        return ts, js, ts_names, set(self.JS_EXPORT.findall(js))

    def test_every_module_exports_the_same_names(self):
        for name in ("webCommon", "basePage", "capture", "executionReport", "settings"):
            _, _, ts_names, js_names = self.exported(name)
            self.assertEqual(js_names, ts_names, name)

    def test_the_base_page_has_the_same_methods(self):
        ts, js, _, _ = self.exported("basePage")
        ts_class = ts[ts.index("export class BasePage"):]
        js_class = js[js.index("class BasePage"):]
        # Both read the page of the tab the test is in (GAP-03: a test switches tabs) from the page it started in.
        self.assertIn("get page(): Page", ts_class)
        self.assertIn("get page()", js_class)
        self.assertEqual(set(self.MEMBER_JS.findall(js_class)) - {"constructor"},
                         set(self.MEMBER_TS.findall(ts_class)) - {"constructor"})

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_runtime_fills_a_pattern_value_as_the_typescript_one_does(self):
        code = (f"const w = require({json.dumps(str(script_publisher.SUPPORT_DIR / 'js' / 'webCommon.js'))});"
                "const t = 'role=checkbox[name=/{{plan_type_pattern}}/i] >> visible=true >> nth=0';"
                "for (const v of ['Standard Basic', 'A/B (2)']) console.log(JSON.stringify("
                "w.fill(t, { plan_type_pattern: w.regexEscape(v) })));")
        env = {**os.environ, "NODE_PATH": str(TS_RUNTIME)}
        done = subprocess.run([NODE, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=60,
                              env=env)
        if done.returncode and "@playwright/test" in done.stderr:
            self.skipTest("needs the shared Playwright runtime (agent/output/ts_runtime)")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines(), [
            json.dumps("role=checkbox[name=/Standard Basic/i] >> visible=true >> nth=0"),
            json.dumps(r"role=checkbox[name=/A\/B \(2\)/i] >> visible=true >> nth=0")])


class ThePythonRuntimeReadsThePublishedLayout(unittest.TestCase):
    """The publish engine writes Pages/locators/<page>.locators.json and, for a framework set to JSON data,
    Data/<test>.json: the Python runtime reads both, as the TypeScript one does."""

    def test_locators_and_json_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Apps" / "shop"
            folder = app / "playwright-py"
            folder.mkdir(parents=True)
            shutil.copy(script_publisher.SUPPORT_DIR / "web_common.py", folder / "web_common.py")
            (app / "Pages" / "locators").mkdir(parents=True)
            (app / "Pages" / "locators" / "ShopHomePage.locators.json").write_text(
                json.dumps({"save": {"name": "Save", "primary": "#save", "fallbacks": []}}), encoding="utf-8")
            (app / "Data").mkdir()
            (app / "Data" / "t.json").write_text(json.dumps({"Data": [
                {"Environment": "", "Identifier": "", "Email": "user@example.com"}]}), encoding="utf-8")
            code = ("import sys; sys.path.insert(0, sys.argv[1]); import web_common as w; "
                    "print(w.locator_entry('ShopHomePage', 'save')['primary']); print(w.data('t')['Email'])")
            done = subprocess.run([sys.executable, "-c", code, str(folder)], capture_output=True, text=True,
                                  encoding="utf-8", timeout=60, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(done.stdout.split(), ["#save", "user@example.com"])


def node_modules():
    """A node_modules folder with Playwright Test (and exceljs), else None."""

    if (TS_RUNTIME / "@playwright" / "test").is_dir():
        return TS_RUNTIME
    from test_playwright_runner import _playwright_install
    return _playwright_install()


PAGE = ("<html><head><title>Home</title></head><body><label>Name <input id=n></label>"
        "<button id=go onclick=\"document.getElementById('out').textContent = 'Hello ' + "
        "document.getElementById('n').value\">Go</button><p id=out></p></body></html>")


def greeting_model(site, expected):
    """A test of the local page: open it, enter a name, click Go, check the greeting (expected: its name)."""

    return {"model_version": 1, "test_name": "Greet", "test_case": "greet.json", "data": {"APP_URL": site,
                                                                                           "NAME": "Sam"},
            "locators": [{"name": "NAME_INPUT", "selector": "#n", "pages": ["Home"], "kind": "textbox"},
                         {"name": "GO_BUTTON", "selector": "#go", "pages": ["Home"], "kind": "button"},
                         {"name": "GREETING", "selector": "#out", "pages": ["Home"], "kind": "text"}],
            "keywords": [
                {"name": "Open Home", "page": "Home", "params": ["url"], "ops": [m.op("open")]},
                {"name": "Enter Name", "page": "Home", "params": ["name"],
                 "ops": [m.op("fill", m.loc("NAME_INPUT"), m.var("name"))]},
                {"name": "Click Go", "page": "Home", "params": [], "ops": [m.op("click_as_user", m.loc("GO_BUTTON"))]},
                {"name": "Verify Greeting", "page": "Home", "params": [],
                 "ops": [m.op("text_should_contain", m.loc("GREETING"), m.text(expected))]}],
            "steps": [
                {"step": 1, "keyword": "Open Home", "page": "Home", "args": ["APP_URL"],
                 "ops": [m.op("comment", m.text("Step 1: Open the home page"))]},
                {"step": 2, "keyword": "Enter Name", "page": "Home", "args": ["NAME"],
                 "ops": [m.op("comment", m.text("Step 2: Enter the name"))]},
                {"step": 3, "keyword": "Click Go", "page": "Home", "args": [],
                 "ops": [m.op("comment", m.text("Step 3: Click Go"))]},
                {"step": 4, "keyword": "Verify Greeting", "page": "Home", "args": [], "check": True,
                 "ops": [m.op("comment", m.text("Step 4: Verify the greeting"))]}]}


@unittest.skipUnless(NODE and node_modules(), "needs node and an installed Playwright Test")
class LiveRunsOfALocalPage(unittest.TestCase):
    """The same test model built as JavaScript and as Python runs in a real browser against a page served here
    (port 0): each in its own language - Playwright Test for JavaScript, Python for Python - and Robot in neither."""

    @classmethod
    def setUpClass(cls):
        from functools import partial
        from http.server import HTTPServer, SimpleHTTPRequestHandler
        import threading
        cls.folder = Path(tempfile.mkdtemp())
        site = cls.folder / "site"
        site.mkdir()
        (site / "index.html").write_text(PAGE, encoding="utf-8")
        class Quiet(SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

        cls.server = HTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(site)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.site = f"http://127.0.0.1:{cls.server.server_port}/"
        cls.link = None

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        if cls.link and cls.link.exists():
            os.rmdir(cls.link) if os.name == "nt" else cls.link.unlink()   # the link only, never what it points to
        shutil.rmtree(cls.folder, ignore_errors=True)

    def publish(self, name, target, expected, **extra):
        generated, apps = self.folder / name / "generated", self.folder / name / "Apps"
        (generated / "Greet").mkdir(parents=True)
        (generated / "Greet" / f"{SUITE}.parts.json").write_text(
            json.dumps({**greeting_model(self.site, expected), **extra}), encoding="utf-8")
        framework_publisher.publish_framework("home", "Home", generated, apps, SUITE, [target], "Greet")
        return apps

    def test_the_javascript_test_runs_with_playwright_test(self):
        import playwright_runner as runner
        apps = self.publish("js", "playwright-js", "Hello Sam")
        project = apps / "home" / "playwright-js"
        type(self).link = project / "node_modules"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(self.link), str(node_modules())], check=True,
                           capture_output=True)
        else:
            self.link.symlink_to(node_modules(), target_is_directory=True)
        results = self.folder / "js-results"
        argv, env, cwd = runner.plan(project / "tests" / "Greet.spec.js", "live", "headless", None, results)
        self.assertEqual(Path(argv[argv.index("--config") + 1]).name, "playwright.config.js")
        done = subprocess.run(argv, cwd=cwd, env={**os.environ, **env}, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=240)
        parts = self.folder / "js.parts.json"
        parts.write_text(json.dumps(greeting_model(self.site, "Hello Sam")), encoding="utf-8")
        report = runner.read(results / runner.REPORT_FILE, parts, "live", "run.log")
        self.assertEqual(report["result"], "PASS", done.stdout[-3000:] + done.stderr[-2000:])
        self.assertEqual([s["status"] for s in report["steps"]], ["PASS"] * 4)

    def run_python(self, name, expected, discover=0, **extra):
        apps = self.publish(name, "playwright-py", expected, **extra)
        out = self.folder / name / "build" / "Greet"
        (out / "logs").mkdir(parents=True)
        args = Namespace(framework="home", framework_targets="playwright-py", apps_dir=str(apps), run="live",
                         browser="headless", run_timeout=0, parallel=1, discover=discover)
        paths = {"suite": self.folder / name / "generated" / "Greet" / SUITE, "results": out / "results"}
        context = {"args": args, "out": out, "logs": out / "logs", "report": {"stages": {}}, "paths": paths}
        with mock.patch.dict(os.environ, {"QE_TIMEOUT_MS": "3000"}):
            run_stage.stage_run(context)
        return context["report"]["run_result"], (out / "logs" / "run.log").read_text(encoding="utf-8", errors="replace")

    def test_the_python_test_runs_with_python(self):
        report, log = self.run_python("py", "Hello Sam")
        self.assertEqual(report["result"], "PASS", log[-3000:])
        self.assertIn("PASS  test_greet", log)
        self.assertNotIn("robot", log.splitlines()[0].lower())
        # GAP-77: each step's result, read from the runtime's step() as a TypeScript run's are
        self.assertEqual([(s["step"], s["status"]) for s in report["steps"]],
                         [(1, "PASS"), (2, "PASS"), (3, "PASS"), (4, "PASS")])

    def test_a_python_run_notes_its_preconditions_and_shoots_a_passed_check(self):
        report, log = self.run_python("py-hooks", "Hello Sam", preconditions=["The home page is up"])
        self.assertEqual(report["result"], "PASS", log[-3000:])
        self.assertIn("PRECONDITION  The home page is up", log)
        records = [json.loads(line) for line in (self.folder / "py-hooks" / "build" / "Greet" / "results" /
                                                 run_stage.PYTHON_STEPS_FILE).read_text(encoding="utf-8").splitlines()]
        self.assertIn({"precondition": "The home page is up"}, records)
        shots = [r for r in records if "screenshot" in r]
        self.assertEqual([r["name"] for r in shots], ["Step 4: Verify the greeting"], "after the check passed")
        self.assertTrue(Path(shots[0]["screenshot"]).is_file())

    def test_a_python_discovery_run_captures_the_failing_page(self):
        report, log = self.run_python("py-discover", "Hello Nobody", discover=1)
        self.assertEqual(report["result"], "FAIL", log[-3000:])
        capture = self.folder / "py-discover" / "build" / "Greet" / run_stage.CAPTURE_DIR / "run"
        record = json.loads((capture / "capture.json").read_text(encoding="utf-8"))
        self.assertEqual((record["keyword"], record["call"]), ("Verify Greeting", 3), record)
        self.assertTrue((capture / "screenshot.png").is_file())
        self.assertFalse(any("captures no page" in w for w in report["warnings"]))

    def test_a_failing_python_check_is_the_runs_failure(self):
        report, log = self.run_python("py-fails", "Hello Nobody")
        self.assertEqual(report["result"], "FAIL", log[-3000:])
        self.assertEqual(report["failure"]["test"], "test_greet")
        self.assertIn("Hello Nobody", report["failure"]["message"])
        self.assertEqual([s["status"] for s in report["steps"]], ["PASS", "PASS", "PASS", "FAIL"])
        self.assertEqual(report["failure"]["keyword"], "Verify Greeting", "the failing step's call")


class APythonRunsResult(unittest.TestCase):

    def test_the_result_is_the_tests_pass_or_fail(self):
        self.assertEqual(run_stage.python_report(0, "PASS  test_t\n", "live", "run.log")["result"], "PASS")
        failed = run_stage.python_report(1, "WARN: check: late\nFAIL  test_t: AssertionError: Title 'A' does not "
                                            "contain 'B'\n", "live", "run.log")
        self.assertEqual(failed["result"], "FAIL")
        self.assertEqual(failed["failure"]["test"], "test_t")
        self.assertIn("does not contain", failed["failure"]["message"])
        self.assertEqual(failed["warnings"], ["WARN: check: late"])

    def test_a_test_that_could_not_start_is_an_error_not_a_failure(self):
        # BUG-114: a traceback before main() is not the application failing.
        output = "Traceback (most recent call last):\n  File t.py, line 1\nModuleNotFoundError: No module named x\n"
        report = run_stage.python_report(1, output, "live", "run.log")
        self.assertEqual((report["result"], report["failed_tests"]), ("ERROR", 0))
        self.assertIn("ModuleNotFoundError", report["failure"]["message"])

    def test_its_steps_come_from_the_runs_step_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            steps, parts = Path(tmp) / "steps.jsonl", Path(tmp) / "t.parts.json"
            parts.write_text(json.dumps({"steps": [{"step": 1, "keyword": "Open Home"},
                                                   {"step": 2, "keyword": "Read Total", "assign": "TOTAL"},
                                                   {"step": 3, "keyword": "Verify Total"},
                                                   {"step": 4, "keyword": "Click Done"}]}), encoding="utf-8")
            steps.write_text("\n".join(json.dumps(r) for r in [
                {"precondition": "signed in"},
                {"step": "1", "keyword": "Open Home", "status": "PASS", "message": ""},
                {"step": "2", "keyword": "Read Total", "status": "PASS", "message": "", "value": "42"},
                {"step": "3", "keyword": "Verify Total", "status": "FAIL", "message": "Total is 42, not 41"}]),
                encoding="utf-8")
            failed = run_stage.python_report(1, "FAIL  test_t: AssertionError: Total is 42, not 41\n", "live",
                                             "run.log", steps, parts)
        self.assertEqual([s["status"] for s in failed["steps"]], ["PASS", "PASS", "FAIL", "NOT RUN"])
        self.assertEqual((failed["steps"][1]["value"], failed["steps"][1]["variable"]), ("42", "TOTAL"))
        self.assertEqual(failed["failure"]["keyword"], "Verify Total")


class ThePythonMapGivesWhatTheOthersGive(unittest.TestCase):
    """GAP-77: the Python map has the blocks the TypeScript and JavaScript maps have - a step wrapper naming the step,
    hooks, a screenshot after a check - and pins the Playwright release VALIQE was built with."""

    def test_its_blocks(self):
        maps = {t: script_language.load(t) for t in ("playwright-ts", "playwright-js", "playwright-py")}
        for target, amap in maps.items():
            files = amap["files"]
            with self.subTest(target=target):
                self.assertIn("{step}", files["step_call"])
                self.assertIn("{keyword}", files["step_call"])
                self.assertTrue(files.get("screenshot"))
                self.assertTrue((files.get("hooks") or {}).get("precondition"))
        for key in maps["playwright-ts"]["files"]:
            self.assertIn(key, maps["playwright-py"]["files"], key)

    def test_its_requirements_pin_playwright(self):
        files = script_language.runtime_files(script_language.load("playwright-py"))
        self.assertIn(f"playwright=={script_language.playwright_version()}\n", files["requirements.txt"])

    def test_a_published_python_test_names_its_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            generated, apps = Path(tmp) / "generated", Path(tmp) / "Apps"
            (generated / "Greet").mkdir(parents=True)
            model = {**greeting_model("http://127.0.0.1:9/", "Hello Sam"), "preconditions": ["Signed out"]}
            (generated / "Greet" / f"{SUITE}.parts.json").write_text(json.dumps(model), encoding="utf-8")
            framework_publisher.publish_framework("home", "Home", generated, apps, SUITE, ["playwright-py"], "Greet")
            test = (apps / "home" / "playwright-py" / "tests" / "test_greet.py").read_text(encoding="utf-8")
        self.assertIn('step(page, "2", "Enter Name", lambda: ', test)
        self.assertIn('screenshot(page, "Step 4: Verify the greeting")', test)
        self.assertIn('note_preconditions(\n    "Signed out",\n)', test)
        compile(test, "test_greet.py", "exec")


if __name__ == "__main__":
    unittest.main()
