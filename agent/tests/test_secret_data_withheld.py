"""
NEW-320: a secret written in a test case (a password column) is never published where git would commit it: the
framework's data file, its record, scripts and locators hold no secret value in any framework. Each row's own value
goes to Data/<test>.secrets.json beside the data file, which the Data folder's .gitignore keeps out of git, and every
runtime reads it for the row it runs (Python, JavaScript, TypeScript, Robot Framework): data sets keep their own
values, two tests of one run keep theirs. A run on a machine without that file takes the environment's
QE_SECRET_<COLUMN>, else stops with a plain message naming it - also for a secret named only by its variable - and
never types an empty password.

    .venv\\Scripts\\python.exe -m unittest agent.tests.test_secret_data_withheld -v
"""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import publish_data  # noqa: E402

try:
    from agent.tests.test_publish_engine import sign_in_model
    from agent.tests.test_data_reading import robot_get_data
except ImportError:
    from test_publish_engine import sign_in_model
    from test_data_reading import robot_get_data

SECRET, OTHER, BASE = "Hunter2-Pw-91", "Wrong-Pw-2", "Base-Pw-123"
TARGETS = ("playwright-ts", "playwright-js", "playwright-py", "robot")
MESSAGE = "The secret value of data column 'Password' is not given: set QE_SECRET_PASSWORD"
NODE = shutil.which("node")
GIT = shutil.which("git")
TS_RUNTIME = Path(os.environ.get("QE_TS_RUNTIME") or Path(_SRC).parent / "output" / "ts_runtime") / "node_modules"


def model(test="a", **data):
    made = sign_in_model(test)
    made["data"].update({"PASSWORD": SECRET, **data})
    return made


def clean_env(**extra):
    """The environment without the machine's QE_ data and secret variables (they would fill columns)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("QE_SECRET_", "QE_DATA_", "QE_ENV"))}
    env.pop("PYTHONIOENCODING", None)
    return {**env, **extra}


def text_of(path):
    path = Path(path)
    if path.suffix == ".xlsx":
        from openpyxl import load_workbook
        return "\n".join(str(cell.value) for sheet in load_workbook(path) for row in sheet.iter_rows() for cell in row
                         if cell.value is not None)
    return path.read_bytes().decode("utf-8", errors="replace")


def squeezed(text):
    """text in lower case, letters and digits only: a value as a tag or a data record's step words write it too."""
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


class Framework(unittest.TestCase):
    """A framework folder in a temp folder (JSON data files when json), published into."""

    json_data = False

    def setUp(self):
        import publish_engine
        self.engine, self.folder = publish_engine, Path(tempfile.mkdtemp())
        self.generated, self.apps = self.folder / "generated", self.folder / "Apps"
        self.app = self.apps / "shop"
        self.addCleanup(shutil.rmtree, self.folder, True)
        if self.json_data:
            (self.folder / "config.json").write_text('{"TEST_DATA_FORMAT": "json"}', encoding="utf-8")

    def publish(self, made, targets=TARGETS, test="a", **options):
        (self.generated / test).mkdir(parents=True, exist_ok=True)
        (self.generated / test / "generated_test.parts.json").write_text(json.dumps(made), encoding="utf-8")
        return self.engine.publish("shop", "Shop", self.generated, self.apps, "generated_test", list(targets),
                                   **options)

    def secret_file(self, test="a"):
        return self.app / "Data" / f"{test}{publish_data.SECRET_DATA_SUFFIX}"

    def record(self):
        return json.loads((self.app / publish_data.DATA_RECORD).read_text(encoding="utf-8"))

    def committed(self):
        """Every text of the files git would commit in the framework's folder - Apps, .agent (what a publish moved
        aside) and the rest; a workbook's cells included -, tracked or not ignored; the build's own output
        (generated/: its test models) is no part of the framework."""
        subprocess.run([GIT, "init", "-q", str(self.folder)], check=True, capture_output=True)
        listed = subprocess.run([GIT, "-C", str(self.folder), "ls-files", "--others", "--cached", "--exclude-standard",
                                 "-z", "--", ".", ":(exclude)generated"], check=True, capture_output=True, text=True,
                                encoding="utf-8").stdout
        files = [self.folder / name for name in listed.split("\0") if name]
        self.assertTrue(files)
        return files, "\n".join(text_of(f) for f in files)


class Publishing(Framework):

    def row(self, test="a"):
        import framework_data
        return framework_data.data_row(self.apps, "shop", test)

    @unittest.skipUnless(GIT, "git is not installed")
    def test_nothing_git_would_commit_holds_the_secret_and_a_plain_column_is_untouched(self):
        for target in TARGETS:
            with self.subTest(target=target):
                shutil.rmtree(self.apps, ignore_errors=True)
                shutil.rmtree(self.folder / ".git", ignore_errors=True)
                _, warnings = self.publish(model(), [target])
                files, text = self.committed()
                self.assertNotIn(SECRET, text, "data file, record, scripts, locators, resources")
                self.assertNotIn(self.secret_file(), files, "the secret data file is git-ignored")
                self.assertNotIn(SECRET, json.dumps(warnings), "the build report's publish notes")
                self.assertEqual(json.loads(self.secret_file().read_text(encoding="utf-8")),
                                 {"Data": [{"Password": SECRET}]}, "the run's value, beside the data file")
                self.assertEqual(self.row()["Password"], "", "the column stays: the run fills it")
                self.assertEqual(self.row()["User"], "ann", "a column that is no secret is written as before")
                self.assertEqual(self.record()["Data/a.xlsx"]["withheld"], ["Password"])
                self.assertTrue(any("Data/a.secrets.json" in w and "QE_SECRET_PASSWORD" in w for w in warnings),
                                warnings)

    @unittest.skipUnless(GIT, "git is not installed")
    def test_each_data_set_keeps_its_own_secret_out_of_git(self):
        made = model(PASSWORD=BASE)
        made["data_sets"] = [{"name": "Right", "Password": SECRET}, {"name": "Wrong", "Password": OTHER},
                             {"name": "Base", "User": "bob"}]
        _, warnings = self.publish(made)
        self.assertEqual(json.loads(self.secret_file().read_text(encoding="utf-8")),
                         {"Data": [{"Data Set": "Right", "Password": SECRET}, {"Data Set": "Wrong", "Password": OTHER},
                                   {"Data Set": "Base", "Password": BASE}]},
                         "an entry per data set, named as its data file row is, each its own value")
        _, text = self.committed()
        for value in (SECRET, OTHER, BASE):
            self.assertNotIn(value, text)
        self.assertFalse([w for w in warnings if "tests of their own" in w or "different secret" in w], warnings)

    def test_a_secret_named_only_by_its_variable_is_left_out_and_recorded(self):
        made = model()
        made["columns"] = {"USER": "User", "PASSWORD": "Login code word"}
        self.publish(made, ["playwright-py"])
        self.assertEqual(self.row()["Login code word"], "")
        self.assertEqual(self.record()["Data/a.xlsx"]["withheld"], ["Login code word"],
                         "the runtimes learn from the record which columns the publish left out")
        self.assertEqual(json.loads(self.secret_file().read_text(encoding="utf-8")),
                         {"Data": [{"Login code word": SECRET}]})

    def test_a_test_without_a_secret_writes_no_secret_file_and_an_old_one_goes(self):
        self.publish(model(), ["playwright-py"])
        data_file = self.app / "Data" / "a.xlsx"
        self.assertTrue(self.secret_file().is_file())
        self.assertIsNone(publish_data.secret_rows({"USER": "User"}, {"USER": "ann"}), "no secret column: no file")
        self.assertEqual(publish_data.write_secret_data(data_file, None), [])
        self.assertFalse(self.secret_file().exists(), "nothing secret left beside the data file")
        ignore = (self.app / "Data" / ".gitignore").read_text(encoding="utf-8")
        (self.app / "Data" / ".gitignore").write_text("# the testers' own\nnotes.txt\n" + ignore, encoding="utf-8")
        self.publish(model(), ["playwright-py"])
        self.assertEqual((self.app / "Data" / ".gitignore").read_text(encoding="utf-8").splitlines(),
                         ["# the testers' own", "notes.txt", publish_data.SECRET_DATA_IGNORE],
                         "a .gitignore's own lines stay; the line is written once")

    def test_a_kept_data_file_with_a_plain_secret_is_left_and_said(self):
        self.publish(model(), ["playwright-ts"])
        from openpyxl import load_workbook
        path = self.app / "Data" / "a.xlsx"
        book = load_workbook(path)
        headers = [c.value for c in book["Data"][1]]
        book["Data"].cell(row=2, column=headers.index("Password") + 1, value="typed-by-a-tester")
        book.save(path)
        _, warnings = self.publish(model(), ["playwright-ts"])
        self.assertEqual(self.row()["Password"], "typed-by-a-tester", "a tester's file is never rewritten")
        self.assertTrue(any("Password holds a secret value in plain text" in w for w in warnings), warnings)

    def test_reset_data_writes_the_file_again_without_the_secret(self):
        """How a republish cleans a file published before NEW-320: reset_data writes it again, the value left out."""
        self.publish(model(), ["playwright-ts"])
        self.publish(model(), ["playwright-ts"], reset_data=True)
        self.assertEqual(self.row()["Password"], "")
        self.assertIn(SECRET, self.secret_file().read_text(encoding="utf-8"))

    def plain_data_file(self, test="a", targets=("playwright-ts",), made=None):
        """A framework published before NEW-320: its data file holds the password in plain text."""
        self.publish(made or model(test), list(targets), test=test)
        path = next((self.app / "Data").glob(f"{test}.*[nx]"))
        if path.suffix == ".json":
            content = json.loads(path.read_text(encoding="utf-8"))
            content["Data"][0]["Password"] = SECRET
            path.write_text(json.dumps(content), encoding="utf-8")
        else:
            from openpyxl import load_workbook
            book = load_workbook(path)
            headers = [c.value for c in book["Data"][1]]
            book["Data"].cell(row=2, column=headers.index("Password") + 1, value=SECRET)
            book.save(path)
        self.assertIn(SECRET, text_of(path))
        return path

    def assert_out_of_git(self, why):
        files, text = self.committed()
        self.assertNotIn(SECRET, text, why)
        aside = list((self.folder / ".agent" / "removed").rglob("*.*"))
        self.assertTrue([f for f in aside if f.name != ".gitignore"], "kept aside on this machine, never lost")
        self.assertFalse([f for f in aside if f in files], "nothing moved aside is committed")

    @unittest.skipUnless(GIT, "git is not installed")
    def test_a_data_file_written_again_is_moved_aside_out_of_git(self):
        self.plain_data_file()
        _, warnings = self.publish(model(), ["playwright-ts"], reset_data=True)
        self.assertTrue([w for w in warnings if "the earlier file moved to" in w], warnings)
        self.assert_out_of_git("reset_data: the earlier data file")

    @unittest.skipUnless(GIT, "git is not installed")
    def test_a_workbook_copy_kept_before_a_column_is_added_is_out_of_git(self):
        self.plain_data_file()
        _, warnings = self.publish(model(CITY="Pune"), ["playwright-ts"])
        self.assertTrue([w for w in warnings if "the previous copy is in" in w], warnings)
        self.assert_out_of_git("the workbook's copy before it was rewritten")

    @unittest.skipUnless(GIT, "git is not installed")
    def test_a_data_file_no_longer_published_is_moved_aside_out_of_git(self):
        self.publish(model("b"), ["playwright-ts"], test="b")
        self.plain_data_file()
        shutil.rmtree(self.generated / "a")
        _, warnings = self.publish(model("b"), ["playwright-ts"], test="b")
        self.assertTrue([w for w in warnings if "Data/a.xlsx is no longer published: moved to" in w], warnings)
        self.assert_out_of_git("a test no longer in the application")

    @unittest.skipUnless(GIT, "git is not installed")
    def test_a_script_edited_by_hand_and_written_again_is_moved_aside_out_of_git(self):
        self.publish(model(), ["playwright-ts"])
        script = self.app / "playwright-ts" / "tests" / "a.spec.ts"
        script.write_text(script.read_text(encoding="utf-8") + f"\n// typed by a tester: {SECRET}\n",
                          encoding="utf-8")
        _, warnings = self.publish(model(), ["playwright-ts"], discard_edits=True)
        self.assertTrue([w for w in warnings if "was edited by hand: written again" in w], warnings)
        self.assert_out_of_git("the person's file, kept aside")

    @unittest.skipUnless(GIT, "git is not installed")
    def test_a_copy_an_earlier_publish_moved_aside_goes_out_of_git_on_a_republish(self):
        """How a republish cleans a framework published before NEW-320: a data file a publish then moved aside, the
        password in it in plain text and nothing ignoring it, is out of git after the next publish of any test."""
        self.publish(model(), ["playwright-ts"])
        earlier = self.folder / ".agent" / "removed" / "20260101-000000" / "shop" / "Data" / "a.json"
        earlier.parent.mkdir(parents=True)
        earlier.write_text(json.dumps({"Data": [{"User": "ann", "Password": SECRET}]}), encoding="utf-8")
        files, _ = self.committed()
        self.assertIn(earlier, files, "as a publish before NEW-320 left it")
        shutil.rmtree(self.folder / ".git")
        self.publish(model("b"), ["playwright-ts"], test="b")
        files, text = self.committed()
        self.assertNotIn(SECRET, text)
        self.assertNotIn(earlier, files)
        self.assertTrue(earlier.is_file(), "kept on this machine, never lost")

    def test_the_robot_test_reads_the_withheld_value_with_logging_off(self):
        self.publish(model(), ["robot"])
        lines = (self.app / "Tests" / "generated" / "a.robot").read_text(encoding="utf-8").splitlines()
        off = lines.index("    ${log_level}=    Set Log Level    NONE")
        read = lines.index("    ${password}=    Get Data    Password")
        withheld = lines.index("    ${password}=    Withheld Secret    Get Data    a    Password    ${password}"
                               "    PASSWORD    QE_DATA_PASSWORD    QE_SECRET_PASSWORD")
        on = lines.index("    Set Log Level    ${log_level}")
        self.assertLess(off, read)
        self.assertLess(read, withheld)
        self.assertLess(withheld, on)
        self.assertIn("\nWithheld Secret\n", (self.app / "Shop.resource").read_text(encoding="utf-8"),
                      "the keyword the line calls is in the application resource the test imports")


class ApiAside(unittest.TestCase):
    @unittest.skipUnless(GIT, "git is not installed")
    def test_api_tests_kept_aside_before_a_publish_are_out_of_git_too(self):
        import api_cases
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / "api" / "tests").mkdir(parents=True)
        (folder / "api" / "tests" / "test_login.py").write_text(f"PASSWORD = '{SECRET}'\n", encoding="utf-8")
        target = api_cases.keep_copy(folder / "api" / "tests")
        self.assertTrue((target / "test_login.py").is_file(), "kept on this machine")
        subprocess.run([GIT, "init", "-q", str(folder)], check=True, capture_output=True)
        listed = subprocess.run([GIT, "-C", str(folder), "ls-files", "--others", "--cached", "--exclude-standard"],
                                check=True, capture_output=True, text=True).stdout
        self.assertEqual(listed, "", "the one aside rule (publish_data.aside): nothing moved aside is committed")


class PublishedWords(Framework):
    """NEW-320: a secret value quoted in the test case's own words (a step, its objective, title, tags or
    preconditions) is hidden in every file the publish writes, in every framework, as the build report hides it."""

    def check(self, change, values=(SECRET,), **data):
        """change(model) puts the value in one way in; nothing git would commit holds it, in any framework: the
        text each framework's committed files hold."""
        texts = []
        for target in TARGETS:
            with self.subTest(target=target):
                shutil.rmtree(self.apps, ignore_errors=True)
                shutil.rmtree(self.folder / ".git", ignore_errors=True)
                made = model(**data)
                change(made)
                self.publish(made, [target])
                _, text = self.committed()
                for value in values:
                    self.assertNotIn(squeezed(value), squeezed(text), "also in lower case or as a tag writes it")
                texts.append(text)
        self.assertTrue([t for t in texts if "********" in t], "the words stay, the value hidden")
        return texts

    @unittest.skipUnless(GIT, "git is not installed")
    def test_a_step_quoting_the_password(self):
        def change(made):
            made["steps"][1]["ops"][0] = self.comment(f"Step 2: sign in as ann with password '{SECRET}'")
        for text in self.check(change):
            self.assertIn("Step 2: sign in as ann with password '********'", text)

    @unittest.skipUnless(GIT, "git is not installed")
    def test_a_page_method_or_flow_holding_a_step_that_quotes_the_password(self):
        def change(made):
            made["keywords"][2]["ops"].insert(0, self.comment(f"Step 2: type {SECRET}"))
            made["keywords"][-1]["ops"].insert(0, self.comment(f"Step 2: sign in with {SECRET}"))
        self.check(change)

    @unittest.skipUnless(GIT, "git is not installed")
    def test_the_objective(self):
        self.check(lambda made: made.update(documentation=f"Sign in with {SECRET} and see the account"))

    @unittest.skipUnless(GIT, "git is not installed")
    def test_the_title(self):
        self.check(lambda made: made.update(test_name=f"Sign in with {SECRET}"))

    @unittest.skipUnless(GIT, "git is not installed")
    def test_the_tags_and_preconditions(self):
        self.check(lambda made: made.update(tags=[f"pw {SECRET}"],
                                            preconditions=[f"an account whose password is {SECRET}"]))

    @unittest.skipUnless(GIT, "git is not installed")
    def test_a_data_sets_own_password_in_a_step(self):
        def change(made):
            made["data_sets"] = [{"name": "Right", "Password": SECRET}, {"name": "Wrong", "Password": OTHER}]
            made["steps"][1]["ops"][0] = self.comment(f"Step 2: sign in with {SECRET} or {OTHER}")
        self.check(change, (SECRET, OTHER, BASE), PASSWORD=BASE)

    @unittest.skipUnless(GIT, "git is not installed")
    def test_a_short_or_number_only_secret_never_cuts_a_step_number_or_an_id(self):
        def change(made):
            made["steps"][0]["ops"][0] = self.comment("Step 1: open order 148210 at 10:48:21.148215, PIN '482'")
            made["steps"][1]["ops"][0] = self.comment("Step 2: type 4821 and the PIN 482")
        for text in self.check(change, (), PASSWORD="4821", PIN="482"):
            self.assertIn("Step 1: open order 148210 at 10:48:21.148215, PIN '********'", text)
            self.assertIn("Step 2: type ******** and the PIN 482", text, "a short value hides only quoted or whole")

    @staticmethod
    def built_ops(step):
        """The ops the model builder writes for a Verify step (model_builder.keyword_ops), on the page's PASS field."""
        import model_builder
        ops, _ = model_builder.keyword_ops("VERIFY", [step], [], model_builder.Locators(), [])
        return [{**op, "args": [{"loc": "PASS"} if "loc" in arg else arg for arg in op["args"]]} for op in ops]

    def check_page_method(self, ops, words):
        """ops the build wrote put in the page's "Enter Password" method: no committed file of any framework - its
        page file, the names record keyed by the method's body - holds the value; the words around it stay."""
        def change(made):
            made["keywords"][2]["ops"][:0] = ops
        for text in self.check(change):
            self.assertIn(words, text)

    @unittest.skipUnless(GIT, "git is not installed")
    def test_a_fail_op_quoting_the_password_in_a_steps_reason(self):
        # A Verify step that names the password and finds no element: its fail message quotes the step's reason.
        ops = self.built_ops({"step": 3, "status": "NO_MATCH",
                              "reason": f"'{SECRET}' is on no recorded page: no check is generated"})
        self.assertEqual([op["op"] for op in ops], ["fail"])
        self.assertIn(SECRET, ops[0]["args"][0]["text"], "the build's own op holds it; the publish hides it")
        self.check_page_method(ops, "No element located. step 3: NO_MATCH - '********' is on no recorded page")

    @unittest.skipUnless(GIT, "git is not installed")
    def test_a_check_of_the_text_the_step_wrote(self):
        element = {"tag": "div", "text": "Signed in", "attributes": {"id": "banner"},
                   "selectors": [{"selector": "#banner", "type": "css"}]}
        import model_builder
        ops = self.built_ops({"step": 3, "status": model_builder.LOCATED, "action_type": "VERIFY", "element": element,
                              "expected_value": SECRET, "description": f'Verify "{SECRET}" is shown'})
        self.assertEqual(ops, [{"op": "text_should_contain", "args": [{"loc": "PASS"}, {"text": SECRET}]}])
        self.check_page_method(ops, "********")

    def test_a_calls_method_name_variables_and_selectors_are_code_and_kept(self):
        import test_model as m
        made = model(PASSWORD="enter_password")
        made["keywords"][-1]["ops"].append(m.op("call", m.text("enter_password"), m.text("enter_password")))
        made["keywords"][2]["ops"].append(m.op("fill", m.raw(m.text("enter_password")), m.var("enter_password")))
        hidden = publish_data.hide_secret_text(made)
        call, fill = hidden["keywords"][-1]["ops"][-1], hidden["keywords"][2]["ops"][-1]
        self.assertEqual(call["args"], [{"text": "enter_password"}, {"text": "********"}], "a value, not the name")
        self.assertEqual(fill, made["keywords"][2]["ops"][-1])

    @unittest.skipUnless(GIT, "git is not installed")
    def test_a_republish_cleans_a_framework_published_before_the_fix(self):
        made = model()
        made["steps"][1]["ops"][0] = self.comment(f"Step 2: sign in with {SECRET}")
        made["documentation"] = f"Sign in with {SECRET}"
        with mock.patch.object(self.engine, "hide_secret_text", lambda model: model):
            self.publish(made)
        _, before = self.committed()
        self.assertIn(SECRET, before, "as a publish before NEW-320 wrote it")
        shutil.rmtree(self.folder / ".git", ignore_errors=True)
        _, warnings = self.publish(made)
        _, after = self.committed()
        self.assertNotIn(squeezed(SECRET), squeezed(after), "every script, page and flow written again")
        self.assertNotIn(SECRET, json.dumps(warnings))

    def test_the_model_the_publish_reads_is_hidden_and_its_data_kept(self):
        made = model()
        made["documentation"] = f"with {SECRET}"
        hidden = publish_data.hide_secret_text(made)
        self.assertEqual(hidden["documentation"], "with ********")
        self.assertEqual(made["documentation"], f"with {SECRET}", "the build's own model is not changed")
        self.assertEqual(hidden["data"]["PASSWORD"], SECRET, "the data file and the secret data file need it")
        self.assertEqual(hidden["locators"], made["locators"], "code is never masked")
        self.assertEqual(hidden["keywords"], made["keywords"], "a method without a comment is as it was")
        plain = model(PASSWORD="")
        self.assertIs(publish_data.hide_secret_text(plain), plain, "no secret value: the model as it is")

    @staticmethod
    def comment(text):
        import test_model
        return test_model.comment(text)


class Runs(Framework):
    """A published framework's data read by every runtime, as a run reads it (JSON data files)."""

    json_data = True
    PROBE = r"""
const Module = require("module");
const real = Module._load;
const shown = [];
Module._load = function (name, ...rest) {
  if (name === "@playwright/test") return { test: {} };
  if (name === "./executionReport") return { reportInput: async (row) => { shown.push(row); },
                                             reportCheck: async () => {}, isSecret: (name) => /pass/i.test(name) };
  if (name === "./settings") return { dataDelimiter: () => ",", testDataFormat: () => "json", timeoutMs: () => 1000 };
  return real.call(this, name, ...rest);
};
const web = require(process.argv[2]);
const column = process.argv[4];
(async () => {
  const out = [];
  for (const [test, row] of JSON.parse(process.argv[3])) {
    try { out.push((await web.data(test, row))[column]); } catch (e) { out.push({ error: e.message }); }
  }
  console.log(JSON.stringify({ out, shown }));
})();
"""

    def python(self, reads, column="Password", **env):
        code = ("import json, sys; sys.path.insert(0, sys.argv[1]); import web_common as w\n"
                "out = []\n"
                "for test, row in json.loads(sys.argv[2]):\n"
                "    try:\n"
                "        out.append(w.data(test, row)[sys.argv[3]])\n"
                "    except Exception as error:\n"
                "        out.append({'error': str(error)})\n"
                "print(json.dumps(out))")
        done = subprocess.run([sys.executable, "-c", code, str(self.app / "playwright-py"), json.dumps(reads), column],
                              capture_output=True, text=True, encoding="utf-8", timeout=60,
                              env=clean_env(QE_TYPED_SECRETS_DIR=str(self.folder / "typed"), **env))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.splitlines()[-1])

    def node(self, module, reads, column="Password", shown=False, **env):
        probe = self.folder / "probe.js"
        probe.write_text(self.PROBE, encoding="utf-8")
        done = subprocess.run([NODE, str(probe), str(module), json.dumps(reads), column], capture_output=True,
                              text=True, encoding="utf-8", timeout=60, cwd=self.folder,
                              env=clean_env(QE_TYPED_SECRETS_DIR=str(self.folder / "typed"), **env))
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout.splitlines()[-1])
        return result["shown"] if shown else result["out"]

    def javascript(self, reads, column="Password", **env):
        return self.node(self.app / "playwright-js" / "support" / "webCommon.js", reads, column, **env)

    def typescript(self, reads, column="Password", **env):
        """The published webCommon.ts, compiled beside it with the shared Playwright runtime's TypeScript."""
        compiled = self.app / "playwright-ts" / "support" / "webCommon.js"
        if not compiled.exists():
            code = ("const ts = require(process.argv[1]); const fs = require('fs');"
                    "const out = ts.transpileModule(fs.readFileSync(process.argv[2], 'utf-8'), {compilerOptions: "
                    "{module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true}});"
                    "fs.writeFileSync(process.argv[3], out.outputText);")
            done = subprocess.run([NODE, "-e", code, str(TS_RUNTIME / "typescript"),
                                   str(compiled.with_suffix(".ts")), str(compiled)], capture_output=True, text=True,
                                  encoding="utf-8", timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
        return self.node(compiled, reads, column, **env)

    def typescript_compiled(self):
        self.typescript([])
        return self.app / "playwright-ts" / "support" / "webCommon.js"

    def robot(self, reads, column="Password", **env):
        """Each (test, row) through the published test's own lines for the secret column (logging off), in Robot
        Framework: its Get Data (the framework's data layer, not here) given the data file's cell, then the rest; the
        Withheld Secret keyword's own Get Data (the row's Data Set) a stand-in that reads row QE_DATA_ROW and fails
        on a column the row lacks, as the framework's does."""
        out = []
        for test, row in reads:
            stand_in = robot_get_data(self.app / "Data" / f"{test}.json")
            lines = (self.app / "Tests" / "generated" / f"{test}.robot").read_text(encoding="utf-8").splitlines()
            block = lines[lines.index("    ${log_level}=    Set Log Level    NONE"):
                          lines.index("    Set Log Level    ${log_level}") + 1]
            variable = next(line for line in block if "Withheld Secret" in line).split("=")[0].strip()
            cell = json.loads((self.app / "Data" / f"{test}.json").read_text(encoding="utf-8"))["Data"][row - 1][column]
            block = [f"    {variable}=    Set Variable    {cell or '${EMPTY}'}" if f"Get Data    {column}" in line
                     else line for line in block if line.strip().startswith((variable, "${log_level}", "Set Log"))]
            suite = self.app / "Tests" / "generated" / "probe.robot"
            suite.write_text("\n".join(["*** Settings ***", "Resource    ../../Shop.resource", "",
                                        "*** Test Cases ***", "Probe"] + block +
                                       [f"    Log To Console    GOT=<{variable}>", ""] + stand_in), encoding="utf-8")
            done = subprocess.run([sys.executable, "-m", "robot", "--output", "NONE", "--log", "NONE", "--report",
                                   "NONE", "--consolecolors", "off", str(suite)], capture_output=True, text=True,
                                  encoding="utf-8", timeout=120, env=clean_env(QE_DATA_ROW=str(row), **env))
            got = re.search(r"GOT=<(.*?)>", done.stdout)
            out.append(got.group(1) if done.returncode == 0 and got else {"error": done.stdout})
        return out

    def runtimes(self):
        found = {"python": self.python}
        try:
            import robot  # noqa: F401
            found["robot"] = self.robot
        except ImportError:
            pass
        if NODE:
            found["javascript"] = self.javascript
            if (TS_RUNTIME / "typescript").is_dir():
                found["typescript"] = self.typescript
        return found

    def each(self, check):
        runtimes = self.runtimes()
        for name, runtime in runtimes.items():
            with self.subTest(runtime=name):
                check(runtime)
        return runtimes

    def stops(self, got, message=MESSAGE):
        self.assertIsInstance(got, dict, got)
        self.assertIn(message, got["error"])

    def test_each_data_set_row_types_its_own_secret_in_every_runtime(self):
        made = model(PASSWORD=BASE)
        made["data_sets"] = [{"name": "Right", "Password": SECRET}, {"name": "Wrong", "Password": OTHER}]
        self.publish(made)
        self.each(lambda runtime: self.assertEqual(runtime([("a", 1), ("a", 2)]), [SECRET, OTHER]))
        self.each(lambda runtime: self.assertEqual(runtime([("a", 2)], QE_SECRET_PASSWORD="env-Pw-77"), [OTHER],
                                                   "the test case's own value wins over the environment's (NEW-17)"))

    def edit_rows(self, change, test="a"):
        """A tester's change to the rows of the kept data file (change(rows) -> rows)."""
        path = self.app / "Data" / f"{test}.json"
        content = json.loads(path.read_text(encoding="utf-8"))
        content["Data"] = change(content["Data"])
        path.write_text(json.dumps(content), encoding="utf-8")

    def data_sets(self):
        made = model(PASSWORD=BASE)
        made["data_sets"] = [{"name": "Right", "Password": SECRET}, {"name": "Wrong", "Password": OTHER}]
        self.publish(made)
        return made

    def test_reordered_rows_keep_their_own_secret_in_every_runtime(self):
        made = self.data_sets()
        self.edit_rows(lambda rows: rows[::-1])
        self.each(lambda runtime: self.assertEqual(runtime([("a", 1), ("a", 2)]), [OTHER, SECRET],
                                                   "row 1 is now data set Wrong: its own value, not Right's"))
        _, warnings = self.publish(made)
        self.assertFalse([w for w in warnings if "is no data set" in w], warnings)
        self.each(lambda runtime: self.assertEqual(runtime([("a", 1), ("a", 2)]), [OTHER, SECRET], "republished"))

    def test_a_removed_first_row_gives_the_row_left_its_own_secret(self):
        made = self.data_sets()
        self.edit_rows(lambda rows: rows[1:])
        self.each(lambda runtime: self.assertEqual(runtime([("a", 1)]), [OTHER], "Wrong's own value"))
        self.publish(made)
        self.each(lambda runtime: self.assertEqual(runtime([("a", 1)]), [OTHER], "republished"))

    def test_a_row_inserted_in_the_middle_takes_no_other_rows_secret(self):
        made = self.data_sets()
        self.edit_rows(lambda rows: [rows[0], {**rows[0], "Data Set": "Middle", "Password": ""}, rows[1]])
        _, warnings = self.publish(made)
        self.assertTrue([w for w in warnings if "row 2 (Middle) is no data set" in w and "QE_SECRET_PASSWORD" in w],
                        warnings)
        self.each(lambda runtime: self.check_middle(runtime([("a", 1), ("a", 2), ("a", 3)])))
        self.each(lambda runtime: self.assertEqual(
            runtime([("a", 1), ("a", 2), ("a", 3)], QE_SECRET_PASSWORD="env-Pw-77"), [SECRET, "env-Pw-77", OTHER],
            "the new row takes the environment's value; the others keep their own"))

    def check_middle(self, got):
        self.assertEqual([got[0], got[2]], [SECRET, OTHER])
        self.stops(got[1])

    def test_a_row_added_to_a_one_row_file_leaves_both_rows_without_the_secret(self):
        self.publish(model())
        self.edit_rows(lambda rows: [{**rows[0], "Password": ""}] + rows)
        self.each(lambda runtime: [self.stops(got) for got in runtime([("a", 1), ("a", 2)])])

    def test_two_tests_of_one_run_each_read_their_own_secret(self):
        self.publish(model("a"), test="a")
        self.publish(model("b", PASSWORD=OTHER), test="b")
        self.each(lambda runtime: self.assertEqual(runtime([("a", 1), ("b", 1)]), [SECRET, OTHER]))

    def test_without_its_secret_file_a_run_stops_plainly_or_takes_the_environment(self):
        self.publish(model())
        self.secret_file().unlink()
        self.each(lambda runtime: self.stops(runtime([("a", 1)])[0]))
        self.each(lambda runtime: self.assertEqual(runtime([("a", 1)], QE_SECRET_PASSWORD="env-Pw-77"), ["env-Pw-77"]))
        self.each(lambda runtime: self.assertEqual(runtime([("a", 1)], QE_SECRET_PASSWORD=""), [""],
                                                   "set empty on purpose: an empty password"))

    def test_a_secret_named_only_by_its_variable_stops_too(self):
        made = model()
        made["columns"] = {"USER": "User", "PASSWORD": "Login code word"}
        self.publish(made)
        self.each(lambda runtime: self.assertEqual(runtime([("a", 1)], "Login code word"), [SECRET]))
        self.secret_file().unlink()
        message = "The secret value of data column 'Login code word' is not given: set QE_SECRET_LOGIN_CODE_WORD"
        self.each(lambda runtime: self.stops(runtime([("a", 1)], "Login code word")[0], message))

    def test_a_secret_named_only_by_its_variable_is_masked_in_what_a_run_reports(self):
        made = model()
        made["columns"] = {"USER": "User", "PASSWORD": "Login code word"}
        self.publish(made)
        code = ("import json, sys; sys.path.insert(0, sys.argv[1]); import web_common as w\n"
                "row = w.data('a')\nprint(json.dumps(w.masked('typed ' + row['Login code word'])))")
        done = subprocess.run([sys.executable, "-c", code, str(self.app / "playwright-py")], capture_output=True,
                              text=True, encoding="utf-8", timeout=60,
                              env=clean_env(QE_TYPED_SECRETS_DIR=str(self.folder / "typed")))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout.splitlines()[-1]), "typed ********", "python")
        modules = [self.app / "playwright-js" / "support" / "webCommon.js"] if NODE else []
        if NODE and (TS_RUNTIME / "typescript").is_dir():
            modules.append(self.typescript_compiled())
        for module in modules:
            reported = self.node(module, [("a", 1)], "Login code word", shown=True)
            self.assertNotIn(SECRET, json.dumps(reported), module.parent.parent.name)
            self.assertIn({"User": "ann", "Login code word": "********"},
                          [{k: v for k, v in row.items() if k in ("User", "Login code word")} for row in reported])

    def test_a_secret_the_test_case_leaves_empty_is_typed_empty_or_the_environments(self):
        self.publish(model(PASSWORD=""))
        self.each(lambda runtime: self.assertEqual(runtime([("a", 1)]), [""], "as the test case says"))
        self.each(lambda runtime: self.assertEqual(runtime([("a", 1)], QE_SECRET_PASSWORD="env-Pw-77"), ["env-Pw-77"],
                                                   "an empty column takes the environment's credential (NEW-17)"))

    def test_a_value_a_person_types_into_the_data_file_wins(self):
        self.publish(model())
        path = self.app / "Data" / "a.json"
        rows = json.loads(path.read_text(encoding="utf-8"))
        rows["Data"][0]["Password"] = "typed-here"
        path.write_text(json.dumps(rows), encoding="utf-8")
        self.each(lambda runtime: self.assertEqual(runtime([("a", 1)]), ["typed-here"]))

    def test_a_parallel_run_gives_no_secret_on_its_environment_and_its_log_hides_every_tests(self):
        import orchestrator
        reports, values = {}, {"t1": SECRET, "t2": OTHER}
        for name, value in values.items():
            suite = self.apps / "Shop" / "Tests" / "generated" / f"{name}.robot"
            suite.parent.mkdir(parents=True, exist_ok=True)
            suite.write_text("*** Test Cases ***\nT\n    No Operation\n", encoding="utf-8")
            parts = self.generated / name / "generated_test.parts.json"
            parts.parent.mkdir(parents=True, exist_ok=True)
            parts.write_text(json.dumps(model(name, PASSWORD=value)), encoding="utf-8")
            reports[name] = {"stages": {"run": {"status": "DEFERRED"}}, "out": str(parts.parent),
                             "outputs": {"final_suite": str(suite),
                                         "suite": str(parts.with_name("generated_test.robot"))}}
        seen = {}

        def run_process(command, log, timeout=None, env=None, **kwargs):
            seen["env"] = env
            log.write(f"t1 typed {SECRET} at 2026-12-11 10:00:01; t2 typed {OTHER}\n")
            return 1
        args = SimpleNamespace(parallel=2, run="live", framework="Shop", apps_dir=str(self.apps),
                               framework_targets="robot", browser="headless", run_timeout=0)
        with mock.patch.object(orchestrator, "run_process", run_process), redirect_stdout(io.StringIO()):
            try:
                orchestrator.run_in_parallel(reports, args, self.generated)
            except Exception:                   # reading the (absent) results is not under test
                pass
        self.assertFalse([k for k in (seen.get("env") or {}) if k.startswith("QE_SECRET_")],
                         "each test reads its own value beside its data file: none is put on the run")
        log = (self.generated / "parallel_run.log").read_text(encoding="utf-8")
        self.assertNotIn(SECRET, log)
        self.assertNotIn(OTHER, log)
        self.assertIn("2026-12-11 10:00:01", log, "a timestamp is never cut")


class Identity(unittest.TestCase):
    """The publish's rule for which secret entry is a data row's (publish_data.secret_entry): by the row's name."""

    COLUMNS = {"USER": "User", "PASSWORD": "Password"}

    def test_data_sets_that_share_a_name_but_not_a_secret_get_none_and_are_said(self):
        sets = [("Same", {"USER": "a", "PASSWORD": SECRET}), ("Same", {"USER": "b", "PASSWORD": OTHER}),
                ("Twin", {"USER": "c", "PASSWORD": BASE}), ("Twin", {"USER": "d", "PASSWORD": BASE})]
        self.assertEqual(publish_data.secret_rows(self.COLUMNS, {}, sets),
                         {"Data": [{"Data Set": "Twin", "Password": BASE}]}, "the same value twice is one entry")
        lines = publish_data.withheld_lines("Data/a.json", self.COLUMNS, {}, sets)
        self.assertTrue([line for line in lines if "'Same'" in line and "share a name" in line], lines)

    def test_a_row_is_matched_by_its_name_and_position_only_in_a_one_row_file(self):
        entries = [{"Data Set": "Right", "Password": SECRET}, {"Data Set": "Wrong", "Password": OTHER}]
        rows = [{"Data Set": "Wrong"}, {"Data Set": "New"}, {"Data Set": "Right"}]
        self.assertEqual([publish_data.secret_entry(entries, rows, i) for i in (1, 2, 3)],
                         [entries[1], None, entries[0]])
        single = [{"Password": SECRET}]
        self.assertEqual(publish_data.secret_entry(single, [{"User": "a"}], 1), single[0])
        self.assertIsNone(publish_data.secret_entry(single, [{"User": "a"}, {"User": "b"}], 1))
        self.assertIsNone(publish_data.secret_entry(entries, [{"User": "a"}], 1), "a named entry needs the name")
        self.assertIsNone(publish_data.secret_entry([], [{"User": "a"}], 1), "an empty secret file")

    def test_the_robot_keyword_counts_the_rows_of_an_excel_or_json_data_file(self):
        import robot_runtime
        from openpyxl import Workbook
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        book = Workbook()
        book.active.title = "Data"
        for row in (["Data Set", "Password"], ["Right", None], [None, None], ["Wrong", None]):
            book.active.append(row)
        book.save(folder / "x.xlsx")
        (folder / "y.json").write_text(json.dumps({"Data": [{"User": "a"}, {"User": ""}]}), encoding="utf-8")
        count = robot_runtime._DATA_ROWS.replace("$data", "stem")
        for stem, expected in (("x", 2), ("y", 1), ("none", 0)):
            self.assertEqual(eval(count, {"json": json, "os": os, "pathlib": __import__("pathlib")},
                                  {"stem": str(folder / stem)}), expected, stem)


class OneSuffix(unittest.TestCase):
    def test_every_runtime_reads_the_file_the_publish_writes(self):
        support = Path(_SRC) / "script_support"
        suffix = publish_data.SECRET_DATA_SUFFIX
        for path in (support / "web_common.py", support / "ts" / "webCommon.ts", support / "js" / "webCommon.js"):
            text = path.read_text(encoding="utf-8")
            self.assertRegex(text, rf"SECRET_DATA_SUFFIX = \"{re.escape(suffix)}\"", path.name)
            self.assertIn('".generated-data.json"', text, path.name)
        self.assertEqual(publish_data.DATA_RECORD, ".generated-data.json")
        import robot_runtime
        self.assertIn(suffix, "\n".join(robot_runtime.WITHHELD_SECRET))
        import action_map
        self.assertIn(robot_runtime.WITHHELD_SECRET_KEYWORD,
                      action_map.load("robot-web")["environment"]["read_withheld"])


if __name__ == "__main__":
    unittest.main()
