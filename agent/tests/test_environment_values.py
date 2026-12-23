"""
The environment's credentials and test data reach the test (GAP-22): VALIQE starts a run on an application's
environment with QE_SECRET_<COLUMN> / QE_DATA_<COLUMN>; every framework's runtime reads them over its data file
(Playwright Python web_common.data, TypeScript / JavaScript webCommon data), and a Robot run of the pipeline gets them
through a variable file (environment_values.py), never on its command line. Without them, everything as before.

    .venv\\Scripts\\python.exe -m unittest agent.tests.test_environment_values -v
"""

import importlib.util
import json
import os
import re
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

import environment_values  # noqa: E402

SUPPORT = Path(_SRC) / "script_support"
ROW = {"User Name": "file-user", "Password": "file-pass", "Row": "r", "City": "Pune"}
ENV = {"QE_SECRET_PASSWORD": "env-pass", "QE_DATA_USER_NAME": "env-user", "QE_DATA_ROW": "1"}
EMPTY_PASSWORD = {**ROW, "Password": ""}        # NEW-17: a column the test case leaves empty: the environment fills it


def clean_environ(**extra):
    """os.environ without any QE_SECRET_ / QE_DATA_ variable of the machine, plus extra."""
    base = {k: v for k, v in os.environ.items() if not k.startswith(("QE_SECRET_", "QE_DATA_"))}
    return mock.patch.dict(os.environ, {**base, **extra}, clear=True)


class EnvironmentValues(unittest.TestCase):
    def test_names_test_data_first_then_the_credential_as_fallback_and_reserved_names(self):
        with clean_environ(QE_SECRET_PASSWORD="s", QE_DATA_PASSWORD="d", QE_DATA_ROW="3"):
            self.assertEqual(environment_values.environment_value("Password"), ("d", False))
            self.assertIsNone(environment_values.environment_value("Row"), "the data set number is not a value")
            self.assertEqual(environment_values.get_variables("PASSWORD=QE_SECRET_PASSWORD", "X=QE_DATA_ROW",
                                                              "Y=PATH"), {"PASSWORD": "s"})
        with clean_environ(QE_SECRET_PASSWORD="s"):
            self.assertEqual(environment_values.environment_value("Password"), ("s", True))
            self.assertEqual(environment_values.environment_value("Password", own="mine"), None,
                             "NEW-17: the test case's own value first: the credential is only the fallback")
            self.assertEqual(environment_values.environment_value("Password", own=""), ("s", True))

    def test_the_one_rule_for_where_a_value_comes_from(self):
        source = {"QE_SECRET_PASSWORD": "x", "QE_SECRET_LOGIN_PW": "y"}
        rule = environment_values.credential_fallback
        self.assertEqual(rule("password", {"password": "mine"}, source), ("case", None))
        self.assertEqual(rule("password", {"password": ""}, source), ("environment", "QE_SECRET_PASSWORD"))
        self.assertEqual(rule("password", {"other"}, source), ("environment", "QE_SECRET_PASSWORD"))
        self.assertEqual(rule("password", {"password"}, source), ("case", None), "a name the case carries")
        self.assertEqual(rule("login.pw", set(), source), ("environment", "QE_SECRET_LOGIN_PW"))
        self.assertEqual(rule("token", set(), source), (None, None))


class PythonRuntime(unittest.TestCase):
    def load(self, folder, row=None):
        apps = Path(folder) / "Apps" / "shop"
        (apps / "playwright-py").mkdir(parents=True)
        shutil.copy(SUPPORT / "web_common.py", apps / "playwright-py" / "web_common.py")
        (apps / "Data").mkdir()
        (apps / "Data" / "login.json").write_text(json.dumps({"Data": [row or ROW]}), encoding="utf-8")
        spec = importlib.util.spec_from_file_location("web_common_probe", apps / "playwright-py" / "web_common.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_data_takes_the_environments_values_and_falls_back(self):
        with tempfile.TemporaryDirectory() as folder:
            web = self.load(folder)
            with clean_environ(**ENV):
                self.assertEqual(web.data("login"), {**ROW, "User Name": "env-user"},
                                 "a test data override wins; the test case's own password wins over the credential")
            with clean_environ():
                self.assertEqual(web.data("login"), ROW)
        with tempfile.TemporaryDirectory() as folder:
            web = self.load(folder, EMPTY_PASSWORD)
            with clean_environ(**ENV):
                self.assertEqual(web.data("login"), {**EMPTY_PASSWORD, "User Name": "env-user", "Password": "env-pass"},
                                 "NEW-17: the credential is the fallback for a column the case leaves empty")


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class NodeRuntimes(unittest.TestCase):
    PROBE = r"""
const Module = require("module");
const real = Module._load;
Module._load = function (name, ...rest) {
  if (name === "@playwright/test") return { test: {} };
  if (name === "./executionReport") return { reportInput: async (row) => console.log(JSON.stringify({ report: row })),
                                             reportCheck: async () => {}, isSecret: (name) => /pass/i.test(name) };
  if (name === "./settings") return { dataDelimiter: () => ",", testDataFormat: () => "json", timeoutMs: () => 1000 };
  return real.call(this, name, ...rest);
};
const web = require(process.argv[2]);
web.data("login").then((row) => console.log(JSON.stringify({ row })));
"""

    def run_js(self, folder, environ, row=None):
        support = Path(folder) / "Apps" / "shop" / "playwright-js" / "support"
        support.mkdir(parents=True)
        shutil.copy(SUPPORT / "js" / "webCommon.js", support / "webCommon.js")
        data = Path(folder) / "login.json"
        data.write_text(json.dumps({"Data": [row or ROW]}), encoding="utf-8")
        probe = Path(folder) / "probe.js"
        probe.write_text(self.PROBE, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("QE_SECRET_", "QE_DATA_"))}
        env.update(environ, QE_DATA_FILE=str(data), QE_TYPED_SECRETS_DIR=str(Path(folder) / "typed"))
        done = subprocess.run(["node", str(probe), str(support / "webCommon.js")], capture_output=True, text=True,
                              encoding="utf-8", timeout=60, env=env, cwd=folder)
        self.assertEqual(done.returncode, 0, done.stderr)
        return [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]

    def test_javascript_data_takes_the_environments_values_and_masks_a_credential_in_the_report(self):
        with tempfile.TemporaryDirectory() as folder:
            report, result = self.run_js(folder, ENV, EMPTY_PASSWORD)
        self.assertEqual(result["row"], {**ROW, "User Name": "env-user", "Password": "env-pass"})
        self.assertEqual(report["report"]["Password"], "********")
        self.assertEqual(report["report"]["User Name"], "env-user")
        with tempfile.TemporaryDirectory() as folder:
            self.run_js(folder, ENV, EMPTY_PASSWORD)
            typed = (Path(folder) / "typed" / ".typed-secrets.jsonl").read_text(encoding="utf-8")
            self.assertEqual([json.loads(line)["value"] for line in typed.splitlines()], ["env-pass"],
                             "DEC-32: the secret column's value is recorded for the portal to mask; a plain one is not")
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.run_js(folder, {})[1]["row"], ROW, "as before without them")
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.run_js(folder, ENV)[1]["row"], {**ROW, "User Name": "env-user"},
                             "NEW-17: the test case's own password first, the credential only as the fallback")

    def test_typescript_reads_them_the_same_way(self):
        source = (SUPPORT / "ts" / "webCommon.ts").read_text(encoding="utf-8")

        def piece(name):
            found = re.search(rf"^export function {name}\(.*?^\}}\n", source, re.M | re.S)
            self.assertIsNotNone(found, name)
            return found.group(0).replace("export ", "", 1)

        code = [piece("environmentKey"), piece("environmentValue"), piece("withEnvironment"),
                f"console.log(JSON.stringify(withEnvironment({json.dumps(EMPTY_PASSWORD)})));",
                f"console.log(JSON.stringify(withEnvironment({json.dumps(ROW)})));"]
        with tempfile.TemporaryDirectory() as folder:
            probe = Path(folder) / "probe.ts"
            probe.write_text("\n".join(code), encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not k.startswith(("QE_SECRET_", "QE_DATA_"))}
            done = subprocess.run(["node", "--no-warnings", "--experimental-strip-types", str(probe)],
                                  capture_output=True, text=True, encoding="utf-8", timeout=60, env={**env, **ENV})
        self.assertEqual(done.returncode, 0, done.stderr)
        (merged, shown), (own_merged, _) = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual(merged, {**ROW, "User Name": "env-user", "Password": "env-pass"})
        self.assertEqual(shown["Password"], "********")
        self.assertEqual(own_merged["Password"], "file-pass", "NEW-17: the test case's own value first")


class PublishedRobotTest(unittest.TestCase):
    """A Robot test published into a person's framework (Browser library) reads the environment's values through
    the framework map's environment read line, written with logging off; without them, its data file's value."""

    def setUp(self):
        import publish_engine
        try:
            from agent.tests.test_publish_engine import sign_in_model
        except ImportError:
            from test_publish_engine import sign_in_model
        self.engine, self.folder = publish_engine, Path(tempfile.mkdtemp())
        (self.folder / "generated" / "a").mkdir(parents=True)
        (self.folder / "generated" / "a" / "generated_test.parts.json").write_text(
            json.dumps(sign_in_model("a")), encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def published(self):
        self.engine.publish("shop", "Shop", self.folder / "generated", self.folder / "Apps", "generated_test", ["robot"])
        return (self.folder / "Apps" / "shop" / "Tests" / "generated" / "a.robot").read_text(encoding="utf-8")

    def test_the_published_test_reads_the_environment_with_logging_off(self):
        lines = self.published().splitlines()
        reads = [i for i, line in enumerate(lines) if "%{QE_" in line]
        self.assertEqual(sorted(lines[i].strip() for i in reads),
                         ["${password}=    Set Variable    %{QE_DATA_PASSWORD=%{QE_DATA_PASSWORD=${password}}}",
                          "${password}=    Set Variable If    $password == ''    %{QE_SECRET_PASSWORD=%{QE_SECRET_PASSWORD=}}    ${password}",
                          "${user}=    Set Variable    %{QE_DATA_USER=%{QE_DATA_USER=${user}}}",
                          "${user}=    Set Variable If    $user == ''    %{QE_SECRET_USER=%{QE_SECRET_USER=}}    ${user}"],
                         "the test case's own value first (NEW-17): a credential only fills what is still empty")
        off = next(i for i, line in enumerate(lines) if "Set Log Level    NONE" in line)
        back = next(i for i, line in enumerate(lines) if "Set Log Level    ${log_level}" in line)
        self.assertTrue(all(off < i < back for i in reads), "a credential never reaches the log")
        self.assertTrue(all(i > lines.index(next(x for x in lines if "Get Data    User" in x)) for i in reads),
                        "the environment's value is read after the data file's")

    def test_a_variable_named_row_or_file_never_reads_the_reserved_names(self):
        """GAP-58: the read line's variable key is guarded as the column key is (Python skips the same names)."""
        for reserved in ("ROW", "FILE"):
            model = json.loads(json.dumps(self.model_with_extra()).replace('"V0"', f'"{reserved}"'))
            (self.folder / "generated" / "a" / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
            real = self.engine.RobotWriter.test_file

            def bound_to_amount(writer, test, library, classes, columns, *rest):
                return real(writer, test, library, classes, {v: ("Amount" if v == reserved else c)
                                                             for v, c in columns.items()}, *rest)

            with mock.patch.object(self.engine.RobotWriter, "test_file", bound_to_amount):
                text = self.published()
            reads = [line for line in text.splitlines() if "%{QE_DATA_" in line and f"${{{reserved.lower()}}}=" in line]
            self.assertTrue(reads, text)
            for line in reads:
                self.assertNotIn(f"QE_DATA_{reserved}", line)
            self.assert_robot_run_reads_the_column(reserved, reads[0])

    def test_gap61_a_credential_named_like_a_reserved_name_is_still_read_from_the_secret_variable(self):
        """Only the QE_DATA_ names are reserved: a secret column named row or file reads QE_SECRET_ROW / _FILE."""
        import secret_values
        words = tuple(secret_values.secret_words()) + ("row", "file")
        for reserved in ("ROW", "FILE"):
            model = json.loads(json.dumps(self.model_with_extra()).replace('"V0"', f'"{reserved}"'))
            (self.folder / "generated" / "a" / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
            real = self.engine.RobotWriter.test_file

            def bound_to_it(writer, test, library, classes, columns, *rest):
                return real(writer, test, library, classes, {v: (reserved.title() if v == reserved else c)
                                                             for v, c in columns.items()}, *rest)

            with mock.patch.object(self.engine.RobotWriter, "test_file", bound_to_it),                     mock.patch.object(secret_values, "secret_words", return_value=words):
                text = self.published()
            reads = [line.strip() for line in text.splitlines() if f"%{{QE_SECRET_{reserved}" in line]
            self.assertIn(f"Withheld Secret    Get Data    a    {reserved.title()}    ${{{reserved.lower()}}}    {reserved}    "
                          f"QE_SECRET_{reserved}\n", text,
                          "NEW-320: the test case's own value, else the environment's; a missing one stops")
            self.assertEqual(reads, [f"${{{reserved.lower()}}}=    Set Variable If    ${reserved.lower()} == ''"
                                     f"    %{{QE_SECRET_{reserved}=}}    ${{{reserved.lower()}}}"], text)
            self.assertNotIn(f"QE_DATA_{reserved}", text)

    def assert_robot_run_reads_the_column(self, reserved, read_line):
        """Runs the published read line in Robot itself: the variable named like a reserved name gets the column's
        environment value, never the data set row or file the run reads."""
        suite = Path(tempfile.mkdtemp()) / "read.robot"
        self.addCleanup(shutil.rmtree, suite.parent, True)
        name = reserved.lower()
        suite.write_text(chr(10).join(["*** Test Cases ***", "Read", f"    ${{{name}}}=    Set Variable    from the data file",
                                    read_line, f"    Log To Console    GOT=${{{name}}}", ""]), encoding="utf-8")
        env = dict(os.environ, QE_DATA_AMOUNT="from the environment", **{f"QE_DATA_{reserved}": "the reserved name"})
        for gone in ("QE_SECRET_AMOUNT", f"QE_SECRET_{reserved}"):
            env.pop(gone, None)
        done = subprocess.run([sys.executable, "-m", "robot", "--output", "NONE", "--log", "NONE", "--report", "NONE",
                               str(suite)], capture_output=True, text=True, env=env, cwd=suite.parent)
        self.assertIn("GOT=from the environment", done.stdout + done.stderr)

    def model_with_extra(self):
        try:
            from agent.tests.test_publish_engine import sign_in_model
        except ImportError:
            from test_publish_engine import sign_in_model
        return sign_in_model("a", extra=("Enter Amount",))

    def test_a_map_without_an_environment_read_line_reads_the_data_file_only(self):
        load = self.engine.action_map.load
        amap = {k: v for k, v in load("robot-web").items() if k != "environment"}
        # Robot-web's map only: the others (the target's own, which names its writer and files) as they are.
        with mock.patch.object(self.engine.action_map, "load", side_effect=lambda n: amap if n == "robot-web" else load(n)):
            text = self.published()
        self.assertNotIn("%{QE_", text)
        self.assertIn("Get Data    Password", text)

    def robot_reads(self, variable, key, variable_key, cases):
        """What the published read lines (test data override, then credential as the fallback) leave in the variable
        in Robot itself for each (the file's value, the environment's variables)."""
        amap = self.engine.action_map.load("robot-web")["environment"]
        fill = {"variable": variable, "bare": variable[2:-1], "key": environment_values.key(key),
                "variable_key": environment_values.key(variable_key)}
        lines = [script_language_fill(amap[name], fill) for name in ("read", "read_credential")]
        seen = []
        with tempfile.TemporaryDirectory() as folder:
            for own, extra in cases:
                suite = Path(folder) / "probe.robot"
                suite.write_text("*** Test Cases ***\nProbe\n" + f"    {variable}=    Set Variable    {own}\n".replace(
                    "Set Variable    \n", "Set Variable    ${EMPTY}\n") + "".join(f"    {line}\n" for line in lines)
                    + f"    Log To Console    <{variable}>\n", encoding="utf-8")
                env = {k: v for k, v in os.environ.items() if not k.startswith(("QE_SECRET_", "QE_DATA_"))}
                env.pop("PYTHONIOENCODING", None)
                done = subprocess.run([sys.executable, "-m", "robot", "--output", "NONE", "--log", "NONE",
                                       "--report", "NONE", str(suite)], capture_output=True, text=True,
                                      encoding="utf-8", timeout=120, env={**env, **extra})
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                seen.append(re.search(r"<(.*?)>", done.stdout).group(1))
        return seen

    def test_the_read_lines_run_in_robot_framework_with_and_without_the_environment(self):
        """NEW-17: the test case's own value first; a test data override of the environment over it; a credential
        only for a value that is still empty."""
        seen = self.robot_reads("${user_name}", "User name", "User name", [
            ("from the file", {}),
            ("from the file", {"QE_DATA_USER_NAME": "data value"}),
            ("from the file", {"QE_SECRET_USER_NAME": "secret value"}),
            ("", {"QE_SECRET_USER_NAME": "secret value"}),
            ("", {"QE_DATA_USER_NAME": "data value", "QE_SECRET_USER_NAME": "secret value"})])
        self.assertEqual(seen, ["from the file", "data value", "from the file", "secret value", "data value"])

    def test_robot_tries_the_names_in_the_order_the_pipeline_run_does(self):
        """Test data by column, by variable; then, for an empty value, a credential by column, by variable."""
        data = self.robot_reads("${login}", "User name", "LOGIN_ID", [
            ("x", {"QE_DATA_LOGIN_ID": "data by variable"}),
            ("x", {"QE_DATA_LOGIN_ID": "data by variable", "QE_DATA_USER_NAME": "data by column"})])
        self.assertEqual(data, ["data by variable", "data by column"])
        secrets = self.robot_reads("${login}", "User name", "LOGIN_ID", [
            ("", {"QE_SECRET_LOGIN_ID": "secret by variable"}),
            ("", {"QE_SECRET_LOGIN_ID": "secret by variable", "QE_SECRET_USER_NAME": "secret by column"})])
        self.assertEqual(secrets, ["secret by variable", "secret by column"])
        both = {"QE_DATA_USER_NAME": "d", "QE_SECRET_USER_NAME": "s"}
        self.assertEqual(environment_values.environment_variable("User name", "LOGIN_ID", environ=both),
                         "QE_DATA_USER_NAME")
        self.assertEqual(environment_values.environment_variable("User name", "LOGIN_ID", environ=both, own="x"),
                         "QE_DATA_USER_NAME")
        self.assertEqual(environment_values.environment_variable("User name", environ={"QE_SECRET_USER_NAME": "s"},
                                                                 own="x"), None)


def script_language_fill(template, values):
    import script_language
    return script_language.fill(template, values)


if __name__ == "__main__":
    unittest.main()
