"""
Safety of the publisher (review findings SEC-07, SEC-16): a data sheet or edited file the publisher no longer
writes is moved aside, never deleted; a secret is read with logging off and kept out of the data record.
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import publish_engine as pe  # noqa: E402
import publish_record  # noqa: E402
import publish_writes  # noqa: E402

try:
    from agent.tests import temporary_learning
except ImportError:
    import temporary_learning


class Publisher(unittest.TestCase):

    def setUp(self):
        temporary_learning.use(self)
        try:
            from agent.tests.test_publish_engine import sign_in_model
        except ImportError:
            from test_publish_engine import sign_in_model
        self.folder = Path(tempfile.mkdtemp())
        self.generated, self.apps = self.folder / "generated", self.folder / "Apps"
        for test, model in (("a", sign_in_model("a")), ("b", sign_in_model("b", remember=True))):
            (self.generated / test).mkdir(parents=True)
            (self.generated / test / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def publish(self):
        return pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", ["robot", "playwright-ts"])

    def test_a_data_sheet_no_longer_published_is_moved_aside_not_deleted(self):
        self.publish()
        data = self.apps / "shop" / "Data" / "b.xlsx"
        self.assertTrue(data.exists())
        shutil.rmtree(self.generated / "b")
        _, warnings = self.publish()
        self.assertFalse(data.exists())
        moved = list((self.folder / ".agent" / "removed").rglob("b.xlsx"))
        self.assertEqual(len(moved), 1, "the testers' sheet is kept aside")
        self.assertTrue(any("moved to" in w and "b.xlsx" in w for w in warnings), warnings)
        self.assertFalse((self.apps / "shop" / "Tests" / "generated" / "b.robot").exists(),
                         "an unchanged generated file is deleted")
        self.assertEqual(list((self.folder / ".agent" / "removed").rglob("b.robot")), [])

    def test_a_secret_is_read_with_logging_off_and_kept_out_of_the_data_record(self):
        self.publish()
        test = (self.apps / "shop" / "Tests" / "generated" / "a.robot").read_text(encoding="utf-8")
        off = test.index("Set Log Level    NONE")
        self.assertLess(off, test.index("Get Data    Password"))
        self.assertLess(test.index("Get Data    Password"), test.index("Set Log Level    ${log_level}"))
        record = json.loads((self.apps / "shop" / pe.DATA_RECORD).read_text(encoding="utf-8"))
        # NEW-320: the value is left out of the data file, so the record keeps no value and no digest of it
        self.assertEqual(record["Data/a.xlsx"]["written"]["Password"], "")
        self.assertEqual(record["Data/a.xlsx"]["written"]["User"], "ann", "other values as they were")
        # A second build: nothing changes.
        self.publish()
        again = json.loads((self.apps / "shop" / pe.DATA_RECORD).read_text(encoding="utf-8"))
        self.assertEqual(again["Data/a.xlsx"]["written"]["Password"], record["Data/a.xlsx"]["written"]["Password"])

    def test_same_value_compares_a_secret_by_its_digest(self):
        recorded = pe.recorded_values({"Password": "pw", "User": "ann"})
        self.assertTrue(pe.same_value("pw", recorded["Password"]))
        self.assertFalse(pe.same_value("other", recorded["Password"]))
        self.assertTrue(pe.same_value("ann", recorded["User"]))



class Round22(unittest.TestCase):
    """Round 22 publish findings (BUG-101 ...)."""

    def setUp(self):
        try:
            from agent.tests.test_publish_engine import sign_in_model
        except ImportError:
            from test_publish_engine import sign_in_model
        self.model = sign_in_model
        self.folder = Path(tempfile.mkdtemp())
        self.generated, self.apps = self.folder / "generated", self.folder / "Apps"

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def add(self, test, model=None):
        (self.generated / test).mkdir(parents=True, exist_ok=True)
        (self.generated / test / "generated_test.parts.json").write_text(
            json.dumps(model or self.model(test)), encoding="utf-8")

    def publish(self, targets, **options):
        return pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, **options)

    def test_bug101_two_tests_whose_names_make_one_file_name_get_two_files(self):
        for test in ("Login-1", "Login_1", "login 1"):
            self.add(test)
        _, warnings = self.publish(["playwright-py", "playwright-ts"])
        py = self.apps / "shop" / "playwright-py"
        files = sorted(p.name for p in (py / "tests").glob("test_*.py"))
        self.assertEqual(len(files), 3, files)
        self.assertTrue(any("make one file name" in w and "Login_1" in w for w in warnings), warnings)
        self.assertFalse(any(char.isdigit() and name.endswith(f"_{char}.py") and name != "test_login_1.py"
                             for name in files for char in "23"), "told apart by a word, not a number")
        # Each file is its own test's; the run stage finds the same file the publish wrote.
        import script_publisher
        writer = pe.ScriptWriter(pe.action_map.load("playwright-py"))
        writer.file_names = script_publisher.recorded_test_files(self.apps / "shop", "playwright-py")
        paths = {t: writer.test_path(t) for t in ("Login-1", "Login_1", "login 1")}
        self.assertEqual(len(set(paths.values())), 3)
        for test, path in paths.items():
            self.assertIn(f"Test case: ", (py / path).read_text(encoding="utf-8"))
        self.assertEqual(len(list((self.apps / "shop" / "playwright-ts" / "tests").glob("*.spec.ts"))), 3)
        # The next build keeps each test's file, even when a test that sorts first is added.
        self.add("Login+1")
        self.publish(["playwright-py", "playwright-ts"])
        writer.file_names = script_publisher.recorded_test_files(self.apps / "shop", "playwright-py")
        self.assertEqual({t: writer.test_path(t) for t in paths}, paths)
        self.assertEqual(len(list((py / "tests").glob("test_*.py"))), 4)

    def test_bug101_a_test_named_in_other_letters_keeps_them_in_its_file_name(self):
        self.add("Вход")
        self.add("Выход")
        self.publish(["playwright-py"])
        files = sorted(p.name for p in (self.apps / "shop" / "playwright-py" / "tests").glob("test_*.py"))
        self.assertEqual(files, ["test_вход.py", "test_выход.py"])

    def test_bug101_case_only_names_in_typescript(self):
        # Two test names that differ by capitals only (two build folders where a file system tells capitals apart).
        writer, warnings = pe.ScriptWriter(pe.action_map.load("playwright-ts")), []
        writer.name_test_files(["Sign", "sign"], {}, warnings)
        paths = [writer.test_path(t) for t in ("Sign", "sign")]
        self.assertEqual(len({p.casefold() for p in paths}), 2, paths)
        self.assertTrue(any("make one file name" in w and "no word" not in w for w in warnings), warnings)

    HAZARDS = "# Pay  ${amount} now"         # a leading '#', two spaces, a variable

    def robot_names(self, path):
        from robot.api import TestSuiteBuilder
        from robot.variables import Variables
        suite = TestSuiteBuilder(process_curdir=False).build(str(path))
        # A test's name as a run shows it (Robot resolves its escapes when the test runs).
        return [Variables().replace_string(t.name) for t in suite.tests], [k.name for k in suite.resource.keywords]

    def test_bug103_a_robot_test_name_is_written_as_it_reads(self):
        model = {**self.model("pay"), "test_name": self.HAZARDS}
        self.add("pay", model)
        self.publish(["robot"])
        tests, _ = self.robot_names(self.apps / "shop" / "Tests" / "generated" / "pay.robot")
        self.assertEqual(tests, [self.HAZARDS])
        # The generator's own suite, too.
        import plugin_robot
        suite = self.folder / "suite.robot"
        suite.write_text(plugin_robot.suite_text(model, "pay.json"), encoding="utf-8")
        self.assertEqual(self.robot_names(suite)[0], [self.HAZARDS])

    def test_bug103_a_data_driven_robot_test_template_takes_no_argument_from_its_name(self):
        sets = [{"name": "Gold", "USER": "gold"}, {"name": "Silver", "USER": "silver"}]
        self.add("pay", {**self.model("pay"), "test_name": self.HAZARDS, "data_sets": sets})
        self.publish(["robot", "playwright-ts"])
        tests, keywords = self.robot_names(self.apps / "shop" / "Tests" / "generated" / "pay.robot")
        self.assertEqual(tests, [f"{self.HAZARDS} - Gold", f"{self.HAZARDS} - Silver"])
        self.assertEqual(keywords, ["Pay amount now For Data Set"])
        text = (self.apps / "shop" / "Tests" / "generated" / "pay.robot").read_text(encoding="utf-8")
        self.assertIn("Test Template     Pay amount now For Data Set\n", text)
        spec = (self.apps / "shop" / "playwright-ts" / "tests" / "pay.spec.ts").read_text(encoding="utf-8")
        self.assertIn('"# Pay  ${amount} now"', spec, "a script framework writes the name as a string")

    def test_bug105_a_half_written_model_of_another_test_does_not_stop_a_publish(self):
        self.add("a")
        self.add("b")
        self.publish(["robot", "playwright-ts"])
        app = self.apps / "shop"
        (self.generated / "b" / "generated_test.parts.json").write_text('{"keywords": [', encoding="utf-8")
        (self.generated / "b" / pe.PUBLISHED_MODEL.format(suite="generated_test")).unlink(missing_ok=True)
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, "generated_test",
                                 ["robot", "playwright-ts"], test="a")
        self.assertTrue(any(w.startswith("b: its model could not be read") for w in warnings), warnings)
        for kept in ("Tests/generated/b.robot", "playwright-ts/tests/b.spec.ts", "Data/b.xlsx"):
            self.assertTrue((app / kept).exists(), kept)
        self.assertEqual(list((self.folder / ".agent").rglob("b.*")) if (self.folder / ".agent").exists() else [], [])

    def test_bug105_a_test_is_published_from_its_own_last_published_model_in_another_tests_build(self):
        self.add("a")
        self.add("b")
        self.publish(["robot", "playwright-ts"])
        # b's build writes a new model (a new step) that b's own publish and run have not checked yet.
        self.add("b", self.model("b", remember=True))
        pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", ["robot", "playwright-ts"], test="a")
        app = self.apps / "shop"
        self.assertNotIn("Tick Remember", (app / "Pages" / "Resources" / "ShopLoginPage.resource").read_text(
            encoding="utf-8"))
        self.assertNotIn("tickRemember", (app / "playwright-ts" / "tests" / "b.spec.ts").read_text(encoding="utf-8"))
        # b's own build publishes it.
        pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", ["robot", "playwright-ts"], test="b")
        self.assertIn("Tick Remember", (app / "Pages" / "Resources" / "ShopLoginPage.resource").read_text(
            encoding="utf-8"))

    def addressed(self, test, url):
        model = self.model(test)
        model["data"] = {**model["data"], "APP_URL": url} if url else             {k: v for k, v in model["data"].items() if k != "APP_URL"}
        self.add(test, model)

    def test_bug106_a_test_with_no_address_publishes_only_its_own_application_s_tests(self):
        targets = ["robot", "playwright-py"]
        self.addressed("a", "https://shop.example/login")
        pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="a")
        self.addressed("x", "https://depot.example/login")            # another application's test
        pe.publish("depot", "Depot", self.generated, self.apps, "generated_test", targets, test="x")
        self.addressed("n", None)                                    # a test with no address, built for shop
        pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="n")
        shop = self.apps / "shop"
        self.assertEqual(sorted(p.stem for p in (shop / "Tests" / "generated").glob("*.robot")), ["a", "n"])
        self.assertFalse((shop / "Data" / "x.xlsx").exists())
        self.assertEqual(sorted(p.name for p in (shop / "playwright-py" / "tests").glob("test_*.py")),
                         ["test_a.py", "test_n.py"])

    def test_bug106_a_test_built_on_another_host_stays_in_its_application(self):
        targets = ["robot", "playwright-py"]
        self.addressed("a", "https://shop.example/login")
        pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="a")
        self.addressed("h", "https://staging.shop.example/login")    # shop's test, built on another environment
        pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="h")
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="a")
        shop = self.apps / "shop"
        for kept in ("Tests/generated/h.robot", "playwright-py/tests/test_h.py", "Data/h.xlsx"):
            self.assertTrue((shop / kept).exists(), kept)
        self.assertFalse(any("no longer published" in w for w in warnings), warnings)

    def stopped_publish(self, targets, after):
        """A publish that stops after writing `after` files (a locked file, a full disk)."""
        from unittest import mock
        real, count = publish_writes.write_text, [0]

        def failing(path, text, *args, **kwargs):
            if Path(path).name != pe.MANIFEST:
                count[0] += 1
                if count[0] > after:
                    raise PermissionError(f"{path} is locked")
            return real(path, text, *args, **kwargs)
        # every write of the publish (the engine's and its parts', as when they were one file)
        with mock.patch.object(pe, "write_text", failing), mock.patch.object(publish_writes, "write_text", failing),                 mock.patch.object(publish_record, "write_text", failing), self.assertRaises(PermissionError):
            pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="a")

    def test_bug107_files_a_stopped_publish_wrote_are_not_taken_for_hand_edits(self):
        targets = ["robot", "playwright-js"]
        self.add("a")
        pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="a")
        self.add("a", self.model("a", remember=True))
        self.stopped_publish(targets, after=4)
        # The next build writes yet another model: every file is written, none kept as a hand edit.
        self.add("a", self.model("a", remember=True, extra=("Enter Code",)))
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="a")
        self.assertFalse([w for w in warnings if "edited by hand" in w], warnings)
        self.assertIn("${v0}", (self.apps / "shop" / "Tests" / "generated" / "a.robot").read_text(
            encoding="utf-8"))

    def test_bug107_a_file_that_already_has_the_text_being_published_is_listed_with_it(self):
        targets = ["robot", "playwright-ts"]
        self.add("a")
        pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="a")
        manifest = (self.apps / "shop" / pe.MANIFEST).read_text(encoding="utf-8")
        self.add("a", self.model("a", remember=True))
        pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="a")
        # As if the process had stopped before its list was saved: the old list, the new texts.
        (self.apps / "shop" / pe.MANIFEST).write_text(manifest, encoding="utf-8")
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="a")
        self.assertFalse([w for w in warnings if "edited by hand" in w], warnings)
        self.add("a", self.model("a", remember=True, extra=("Enter Code",)))
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="a")
        self.assertFalse([w for w in warnings if "edited by hand" in w], warnings)
        self.assertIn("v0", (self.apps / "shop" / "playwright-ts" / "tests" / "a.spec.ts").read_text(
            encoding="utf-8"))

    def test_bug108_a_flow_that_calls_another_page_s_method_is_called_method_by_method(self):
        try:
            from agent.tests.test_publish_engine import flow, locator, method
        except ImportError:
            from test_publish_engine import flow, locator, method
        import test_model as m
        model = self.model("a")
        model["locators"].append(locator("SUMMARY", "#summary", page="Orders", kind="link"))
        model["keywords"].insert(0, method("Open Summary", [], m.op("click_as_user", m.loc("SUMMARY")),
                                           page="Orders"))
        model["keywords"][-1] = flow("Sign In", ["USER", "PASSWORD"], [
            ("Enter User", ["USER"]), ("Enter Password", ["PASSWORD"]), ("Click Sign In", []), ("Open Summary", [])])
        self.add("a", model)
        _, warnings = self.publish(["robot", "playwright-ts"])
        robot = (self.apps / "shop" / "Tests" / "generated" / "a.robot").read_text(encoding="utf-8")
        steps = robot[robot.index("# Step 2"):].splitlines()[1:]
        self.assertEqual([line.split("    ")[1] for line in steps],
                         ["ShopLoginPage.Enter User", "ShopLoginPage.Enter Password", "ShopLoginPage.Click Sign In",
                          "ShopOrdersPage.Open Summary"])
        self.assertIn("ShopLoginPage.Enter User    ${user}", robot)
        spec = (self.apps / "shop" / "playwright-ts" / "tests" / "a.spec.ts").read_text(encoding="utf-8")
        self.assertIn("shopOrdersPage.openSummary()", spec)
        self.assertIn("shopLoginPage.enterUser(user)", spec)
        self.assertEqual(spec.count("// Step"), 2, "one comment line per step")
        self.assertFalse(any("left out" in w for w in warnings), warnings)

    def test_bug109_a_flow_a_hand_edited_test_calls_keeps_its_arguments(self):
        targets = ["robot", "playwright-ts"]
        self.add("a")
        pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="a")
        app = self.apps / "shop"
        for relative, note in (("Tests/generated/a.robot", "    # my note"), ("playwright-ts/tests/a.spec.ts", "// my note")):
            lines = (app / relative).read_text(encoding="utf-8").split("\n")
            at = next(i for i, line in enumerate(lines) if line.startswith("a") or "test(" in line) + 1   # inside the test
            lines.insert(at, note)
            (app / relative).write_text("\n".join(lines), encoding="utf-8")
        self.add("b", self.model("b", remember=True))       # its Sign In ticks Remember too
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="b")
        self.assertTrue(any(w.startswith("b: flow 'Sign In' of page Login is called by a test file kept") for w in
                            warnings), warnings)
        self.assertIn("    # my note", (app / "Tests/generated/a.robot").read_text(encoding="utf-8"))
        page_ts = (app / "playwright-ts" / "pages" / "methods" / "ShopLoginPage.ts").read_text(encoding="utf-8")
        self.assertNotIn("withTickRemember", page_ts, "the flow a kept file calls takes no new switch")
        robot_page = (app / "Pages" / "Resources" / "ShopLoginPage.resource").read_text(encoding="utf-8")
        self.assertNotIn("with_tick_remember", robot_page.lower())
        spec_b = (app / "playwright-ts" / "tests" / "b.spec.ts").read_text(encoding="utf-8")
        self.assertNotIn("shopLoginPage.signIn(", spec_b, "b calls a flow of its own")
        self.assertIn("Tick Remember", robot_page)
        # With discard edits every file is written again and the two tests share one flow.
        _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="b",
                                 discard_edits=True)
        self.assertFalse(any("kept as edited by hand" in w for w in warnings), warnings)
        self.assertIn("withTickRemember", (app / "playwright-ts" / "pages" / "methods" / "ShopLoginPage.ts").read_text(
            encoding="utf-8"))

    def test_bug104_discard_edits_keeps_the_testers_data_files(self):
        from argparse import Namespace
        from unittest import mock
        import orchestrator  # noqa: F401  (gives the build stages their settings)
        import stages_publish
        commands = []
        for discard, reset in ((True, False), (False, True)):
            context = {"args": Namespace(framework="shop", discard_edits=discard, reset_data=reset, suite="s",
                                         apps_dir=None, framework_targets="robot"),
                       "out": self.folder / "generated" / "a", "logs": self.folder, "report": {"stages": {"publish": {}}}}
            with mock.patch.object(stages_publish, "run_command", lambda c, s, command, **k: commands.append(command)), \
                    mock.patch.object(stages_publish, "reset_log"), mock.patch.object(stages_publish, "log_lines"):
                stages_publish.stage_publish(context)
        self.assertIn("--discard-edits", commands[0])
        self.assertNotIn("--reset-data", commands[0], "discard edits writes code files again, not the testers' data")
        self.assertIn("--reset-data", commands[1])
        self.assertNotIn("--discard-edits", commands[1])

    def test_bug104_data_written_again_keeps_the_earlier_file_aside(self):
        for extension, data_format in ((".xlsx", "excel"), (".json", "json")):
            with self.subTest(data_format):
                shutil.rmtree(self.apps, ignore_errors=True)
                shutil.rmtree(self.folder / ".agent", ignore_errors=True)
                (self.folder / "config.json").write_text(json.dumps({"TEST_DATA_FORMAT": data_format}),
                                                         encoding="utf-8")
                self.add("a")
                targets = ["robot", "playwright-py"]
                pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="a")
                data = self.apps / "shop" / "Data" / f"a{extension}"
                before = data.read_bytes()
                # Discard edits alone leaves the testers' file as it is.
                pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets, test="a",
                           discard_edits=True)
                self.assertEqual(data.read_bytes(), before)
                self.assertFalse((self.folder / ".agent").exists())
                _, warnings = pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", targets,
                                         test="a", reset_data=True)
                kept = list((self.folder / ".agent" / "removed").rglob(f"a{extension}"))
                self.assertEqual(len(kept), 1, "the earlier data file is kept aside")
                self.assertEqual(kept[0].read_bytes(), before)
                self.assertTrue(data.exists())
                self.assertTrue(any("written again from the test case" in w for w in warnings), warnings)


class ConcurrentPublishes(unittest.TestCase):
    """BUG-85: a publish holds the manifest's file lock, so another process publishing the same application waits."""

    def setUp(self):
        try:
            from agent.tests.test_publish_engine import sign_in_model
        except ImportError:
            from test_publish_engine import sign_in_model
        self.folder = Path(tempfile.mkdtemp())
        self.generated, self.apps = self.folder / "generated", self.folder / "Apps"
        (self.generated / "a").mkdir(parents=True)
        (self.generated / "a" / "generated_test.parts.json").write_text(json.dumps(sign_in_model("a")),
                                                                         encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_bug85_a_publish_waits_while_another_process_holds_the_manifest(self):
        import subprocess
        import time
        released = self.folder / "released"
        holder = (
            "import sys, time; sys.path.insert(0, sys.argv[1]); from safe_files import file_lock\n"
            "from pathlib import Path\n"
            "with file_lock(Path(sys.argv[2])):\n"
            "    print('held', flush=True); time.sleep(1.5)\n"
            "    Path(sys.argv[3]).write_text(repr(time.time()))\n")
        child = subprocess.Popen([sys.executable, "-c", holder, _SRC, str(self.apps / "shop" / pe.MANIFEST),
                                  str(released)], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "held")
            pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", ["robot"])
            done = time.time()
        finally:
            child.wait(timeout=30)
        self.assertTrue(released.exists())
        self.assertGreaterEqual(done, float(released.read_text()), "the publish ran while the other held the lock")
        self.assertIn("Tests/generated/a.robot",
                      json.loads((self.apps / "shop" / pe.MANIFEST).read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
