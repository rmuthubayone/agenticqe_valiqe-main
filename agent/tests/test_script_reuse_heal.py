"""
RUL-06: keyword reuse and the run's heal work for a Playwright project as for a Robot framework, from the framework
map: the page methods and flows published in a Playwright project (TypeScript, JavaScript, Python) are read back
(script_index.py) as Robot keywords are (framework_index.py) - offered to the model, and a step on an element a
published method acts on takes that method's name - and a locator whose element no longer shows is healed while the
test runs, in the Playwright runtime (resolve), by the same code as a Robot run's (run_heal.py), and recorded for the
build. Every project is a temp folder; the live runs use a page served here (port 0).

    python -m unittest agent.tests.test_script_reuse_heal -v
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from argparse import Namespace
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from unittest import mock

_TESTS = Path(__file__).resolve().parent
_SRC = _TESTS.parent / "src"
for _path in (str(_SRC), str(_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import framework_index  # noqa: E402
import framework_publisher  # noqa: E402
import run_heal  # noqa: E402
import build_common  # noqa: E402
import run_stage  # noqa: E402
import script_index  # noqa: E402
import script_language  # noqa: E402
from locator_agent import classify_action  # noqa: E402
from model_builder import LOCATED  # noqa: E402
from test_build_languages import NODE, PAGE, SUITE, greeting_model, node_modules  # noqa: E402

TARGETS = ("playwright-ts", "playwright-js", "playwright-py")


def publish(folder, target, site="http://127.0.0.1:1/", expected="Hello Sam"):
    """The greeting test published into a temp project: Apps/home/<the map's folder>/."""

    generated, apps = Path(folder) / "generated", Path(folder) / "Apps"
    (generated / "Greet").mkdir(parents=True, exist_ok=True)
    (generated / "Greet" / f"{SUITE}.parts.json").write_text(json.dumps(greeting_model(site, expected)),
                                                             encoding="utf-8")
    framework_publisher.publish_framework("home", "Home", generated, apps, SUITE, [target], "Greet")
    return apps / "home"


def build_out(folder, site="http://127.0.0.1:1/"):
    """A build's folder as a heal reads it: the model's locators and the located step 3 (Click Go on #go)."""

    out = Path(folder) / "build" / "Greet"
    out.mkdir(parents=True, exist_ok=True)
    (out / "generated_test.parts.json").write_text(json.dumps(greeting_model(site, "Hello Sam")), encoding="utf-8")
    element = {"key": "go", "selector": "#go", "selectors": [{"selector": "#go"}]}
    (out / "step_plan.json").write_text(json.dumps({"steps": [
        {"step": 3, "label": "3", "status": LOCATED, "element": element, "description": "Click Go"}]}),
        encoding="utf-8")
    return out


# ============================================================
# Reuse
# ============================================================

class PublishedMethodsAreReadFromTheMap(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(framework_index.use)

    def index(self, target):
        return script_index.load(publish(Path(self.tmp) / target, target), target)

    def test_every_language_gives_the_methods_as_keywords(self):
        for target in TARGETS:
            with self.subTest(target=target):
                entries = {e["name"]: e for e in self.index(target)}
                self.assertLessEqual({"Open Home", "Enter Name", "Click Go", "Verify Greeting"}, set(entries))
                click = entries["Click Go"]
                self.assertEqual(click["page"], "Home")
                self.assertEqual(click["action_type"], classify_action("Click"))
                self.assertTrue(any(p.match("#go") for p in click["locators"]))
                self.assertFalse(any(p.match("#n") for p in click["locators"]))
                self.assertEqual(entries["Enter Name"]["arguments"], ["name"])
                self.assertEqual(entries["Click Go"]["arguments"], [])
                self.assertEqual(click["tests"], ["Greet"])

    def test_a_step_on_a_published_element_takes_the_published_name(self):
        for target in TARGETS:
            with self.subTest(target=target):
                index = self.index(target)
                action = next(e["action_type"] for e in index if e["name"] == "Click Go")
                scan = Path(self.tmp) / target / "scan.json"
                scan.write_text(json.dumps({"elements": [
                    {"key": "go", "element": {"selectors": [{"selector": "#go"}]}}]}), encoding="utf-8")
                plan = {"test_mapping": [{"capability": "Press Go Button", "source_step": "3",
                                          "action_type": action, "arguments": []}],
                        "pages": [{"components": [{"capabilities": [{"name": "Press Go Button"}]}]}]}
                renames = framework_index.reuse_names(plan, [{"step": "3", "key": "go", "scan": str(scan)}], index,
                                                      texts={"3": "Click the Go button"})
                self.assertEqual(renames, [{"step": "3", "from": "Press Go Button", "to": "Click Go"}])
                self.assertEqual(plan["pages"][0]["components"][0]["capabilities"][0]["name"], "Click Go")
                offered = framework_index.offered_keywords({"3": "Home"}, {}, {"3": action}, index,
                                                           texts={"3": "Click the Go button"})
                self.assertEqual([k["name"] for k in offered["3"]], ["Click Go"])

    def test_the_build_reads_the_project_it_publishes_into(self):
        root = publish(Path(self.tmp) / "ts", "playwright-ts")
        framework_index.use(root, "playwright-ts")
        self.assertIn("Click Go", {e["name"] for e in framework_index.load_index()})
        framework_index.use()
        self.assertNotIn("Click Go", {e["name"] for e in framework_index.load_index()})

    def test_bug111_a_project_asking_by_the_older_name_reuses_its_methods_and_older_locator_files(self):
        older = next(alias for target in TARGETS for alias in script_language.load(target).get("aliases") or ())
        root = publish(Path(self.tmp) / "older", older)
        self.assertTrue((root / older).is_dir(), "published into the folder the older name always had")
        # An existing project's locator files where publish keeps them: the older Pages/<Page>.locators.json.
        for file in (root / "Pages" / "locators").glob("*.locators.json"):
            file.replace(root / "Pages" / file.name)
        publish(Path(self.tmp) / "older", older)
        self.assertEqual(list((root / "Pages" / "locators").glob("*.locators.json")), [])
        args = Namespace(framework="home", framework_targets=older, apps_dir=str(root.parent))
        self.assertEqual(run_stage.reuse_source(args), (root, older))
        framework_index.use(*run_stage.reuse_source(args))
        click = {e["name"]: e for e in framework_index.load_index()}["Click Go"]
        self.assertTrue(any(p.match("#go") for p in click["locators"]), "its elements read from the older file")

    def test_a_robot_build_given_a_framework_reads_that_application(self):
        # ARC-39: a Robot build given a framework reuses the keywords of that framework's application (its page
        # resources and locator files), not the agent's own framework pages.
        root = publish(Path(self.tmp) / "robot", "robot")
        args = Namespace(framework="home", framework_targets="robot", apps_dir=str(root.parent))
        self.assertEqual(run_stage.reuse_source(args), (root, "robot"))
        self.assertEqual(run_stage.reuse_source(Namespace(framework=None)), ())
        framework_index.use(*run_stage.reuse_source(args))
        entries = {e["name"]: e for e in framework_index.load_index()}
        click = entries["Click Go"]
        self.assertEqual(click["page"], "Home")
        self.assertEqual(click["action_type"], classify_action("Click"))
        self.assertTrue(any(p.match("#go") for p in click["locators"]))
        self.assertFalse(any(p.match("#n") for p in click["locators"]))
        self.assertEqual(entries["Enter Name"]["arguments"], ["name"])
        self.assertEqual(click["tests"], ["Greet"])

    def test_the_patterns_are_the_maps(self):
        amap = json.loads(json.dumps(script_language.load("playwright-ts")))
        amap["language"]["locate"] = "this.element({key})"
        with mock.patch.object(script_index.script_language, "load", return_value=amap):
            patterns = script_index.reader("playwright-ts")
        self.assertEqual(patterns["locate"].findall('await this.click(this.element("goButton"));'), ['"goButton"'])


# ============================================================
# Heal: the command a runtime calls
# ============================================================

FOUND = {"element": {"key": "go2", "selector": "#go2", "selectors": [{"selector": "#go2"}]},
         "by": "code", "why": "the button reading Go"}


class TheHealCommand(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.out = build_out(self.tmp)
        self.scan = Path(self.tmp) / "scan.json"
        self.scan.write_text(json.dumps({"elements": []}), encoding="utf-8")

    def record(self):
        return json.loads((self.out / "captures" / run_heal.HEAL_DIR / run_heal.HEALS_FILE).read_text(encoding="utf-8"))

    def test_a_locator_of_the_build_is_healed_and_recorded(self):
        with mock.patch.object(run_heal.run_repair, "find_again", return_value=FOUND) as find:
            answer = run_heal.heal_command(self.out, "#go", self.scan, "Click Go", "http://app/")
        self.assertEqual(find.call_args[0][1], "3")
        self.assertTrue(answer["new"].startswith("#go2"), answer)
        self.assertEqual(answer["label"], "3")
        heal = self.record()["heals"][0]
        self.assertEqual((heal["label"], heal["old"], heal["keyword"], heal["key"]), ("3", "#go", "Click Go", "go2"))
        kept = Path(answer["folder"])
        self.assertTrue((kept / "1.scan.json").is_file() and (kept / run_heal.CAPTURE_FILE).is_file())

    def test_a_locator_built_from_a_value_or_of_no_step_is_not_healed(self):
        with mock.patch.object(run_heal.run_repair, "find_again", return_value=FOUND) as find:
            self.assertIsNone(run_heal.heal_command(self.out, "text=Sam", self.scan)["new"])
            self.assertIsNone(run_heal.heal_command(self.out, "#n", self.scan)["new"])   # no located step
        find.assert_not_called()
        self.assertFalse((self.out / "captures" / run_heal.HEAL_DIR / run_heal.HEALS_FILE).exists())

    def test_a_new_selector_that_does_not_show_is_a_failure(self):
        with mock.patch.object(run_heal.run_repair, "find_again", return_value=FOUND):
            new = run_heal.heal_command(self.out, "#go", self.scan)["new"]
        self.assertTrue(run_heal.Healer(self.out, report=run_heal.say).unshown("#go", new))
        record = self.record()
        self.assertEqual(record["heals"], [])
        self.assertIn("does not show", record["failed"][0]["why"])

    def test_the_command_line_answers_in_json_alone(self):
        with mock.patch.object(run_heal.run_repair, "find_again", return_value=FOUND), \
                mock.patch("sys.stdout") as stdout:
            self.assertEqual(run_heal.main([str(self.out), "heal", "#go", str(self.scan)]), 0)
        printed = "".join(call.args[0] for call in stdout.write.call_args_list)
        self.assertTrue(json.loads(printed)["new"].startswith("#go2"))

    def test_the_run_passes_the_maps_heal_settings(self):
        context = {"args": Namespace(discover=1, run="live", build_settings=build_common.BuildSettings(False, True, True)),
                   "out": self.out}
        if True:
            env = run_stage.script_heal_env(context, "playwright-ts")
            names = script_language.load("playwright-ts")["runtime"]["heal"]
            self.assertEqual(set(env), {names["command"], names["scripts"], names["wait_ms"]})
            self.assertEqual(json.loads(env[names["command"]])[-1], str(self.out.resolve()))
            self.assertIn("scan", json.loads(Path(env[names["scripts"]]).read_text(encoding="utf-8")))
            amap = json.loads(json.dumps(script_language.load("playwright-ts")))
            del amap["runtime"]["heal"]
            with mock.patch.object(run_stage.script_language, "load", return_value=amap):
                self.assertEqual(run_stage.script_heal_env(context, "playwright-ts"), {})   # a map without heal
        off = {"args": Namespace(discover=1, run="live"), "out": self.out}
        self.assertEqual(run_stage.script_heal_env(off, "playwright-ts"), {})               # run_heal off (the default)


# ============================================================
# Heal: live runs in each language
# ============================================================

# The command the runtime calls, with the element search of a discovery round left out: the step's element is
# the scanned page's button with the id go2, found in the scan the runtime took of the live page.
STUB = """
import json, sys
sys.path.insert(0, {src!r})
import run_heal

def find_again(out, label, scan_file):
    text = open(scan_file, encoding="utf-8").read()
    if "go2" not in text:
        return {{"element": None, "why": "not in the scan"}}
    return {{"element": {{"key": "go2", "selector": "#go2", "selectors": [{{"selector": "#go2"}}]}},
            "by": "code", "why": "the scanned button reading Go"}}

run_heal.run_repair.find_again = find_again
sys.exit(run_heal.main())
"""


@unittest.skipUnless(NODE and node_modules(), "needs node and an installed Playwright Test")
class ALocatorIsHealedWhileTheTestRuns(unittest.TestCase):
    """The application changed: the Go button's id is go2, the published locator is #go."""

    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp())
        site = cls.folder / "site"
        site.mkdir()
        (site / "index.html").write_text(PAGE.replace("id=go ", "id=go2 "), encoding="utf-8")

        class Quiet(SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

        cls.server = HTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(site)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.site = f"http://127.0.0.1:{cls.server.server_port}/"
        cls.links = []
        (cls.folder / "stub.py").write_text(STUB.format(src=str(_SRC)), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        for link in cls.links:
            if link.exists():
                os.rmdir(link) if os.name == "nt" else link.unlink()   # the link only, never what it points to
        shutil.rmtree(cls.folder, ignore_errors=True)

    def heal_env(self, out):
        context = {"args": Namespace(discover=1, run="live", build_settings=build_common.BuildSettings(False, True, True)),
                   "out": out}
        if True:
            env = run_stage.script_heal_env(context, "playwright-ts")
        env["QE_HEAL_COMMAND"] = json.dumps([sys.executable, str(self.folder / "stub.py"), str(out.resolve())])
        env["QE_HEAL_WAIT_MS"] = "1500"
        return env

    def run_test(self, target, heal):
        import playwright_runner as runner
        name = f"{target}-{'heal' if heal else 'plain'}"
        root = publish(self.folder / name, target, self.site)
        out = build_out(self.folder / name, self.site)
        writer_folder = script_language.load(target)["files"]["folder"]
        project = root / writer_folder
        env = {**os.environ, "QE_TIMEOUT_MS": "3000", "QE_BROWSER": "headless", "PYTHONIOENCODING": "utf-8",
               **(self.heal_env(out) if heal else {})}
        for key in ("QE_HEAL_COMMAND", "QE_HEAL_SCRIPTS") if not heal else ():
            env.pop(key, None)
        if target == "playwright-py":
            test = next((project / "tests").glob("test_*.py"))
            done = subprocess.run([sys.executable, str(test)], cwd=project, env=env, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=240)
            passed = done.returncode == 0
        else:
            link = project / "node_modules"
            self.links.append(link)
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(node_modules())], check=True,
                               capture_output=True)
            else:
                link.symlink_to(node_modules(), target_is_directory=True)
            results = self.folder / f"{name}-results"
            spec = next((project / "tests").glob("*.spec.*"))
            argv, run_env, cwd = runner.plan(spec, "live", "headless", None, results)
            done = subprocess.run(argv, cwd=cwd, env={**env, **run_env}, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=240)
            parts = self.folder / f"{name}.parts.json"
            parts.write_text(json.dumps(greeting_model(self.site, "Hello Sam")), encoding="utf-8")
            passed = runner.read(results / runner.REPORT_FILE, parts, "live", "run.log")["result"] == "PASS"
        heals = out / "captures" / run_heal.HEAL_DIR / run_heal.HEALS_FILE
        record = json.loads(heals.read_text(encoding="utf-8")) if heals.exists() else {}
        return passed, record, done.stdout[-3000:] + done.stderr[-2000:]

    def test_each_language_heals_the_locator_and_passes(self):
        for target in TARGETS:
            with self.subTest(target=target):
                passed, record, log = self.run_test(target, heal=True)
                self.assertTrue(passed, log)
                self.assertEqual([(h["label"], h["old"]) for h in record.get("heals") or []], [("3", "#go")], log)
                self.assertTrue(record["heals"][0]["new"].startswith("#go2"))

    def test_without_the_heal_the_test_fails_as_before(self):
        passed, record, log = self.run_test("playwright-ts", heal=False)
        self.assertFalse(passed, log)
        self.assertEqual(record, {})


if __name__ == "__main__":
    unittest.main()
