"""
NEW-321: a column the test reads that its data row does not have, or a data file that is not there, fails the test
with a message naming the column and the file - never an empty value that types nothing and lets every "contains"
check pass. A cell left empty on purpose is a column the row has: it reads as "" (as Robot's Get Data reads it).

One case table (data/data_reading_cases.json) is run against every runtime, each reading the column with its
framework map's own generated read (the map's "data_line", Robot's "get_data"):

    Playwright Python     script_support/web_common.py       data() -> DataRow
    Playwright JavaScript script_support/js/webCommon.js     data(), missingColumn()
    Playwright TypeScript script_support/ts/webCommon.ts     the same, compiled with the shared Playwright runtime's
                                                             TypeScript (QE_TS_RUNTIME, as test_build_languages)
    Robot Framework       a framework's own data layer       Resources/Data.resource and Libraries/ of the framework
                                                             QE_ROBOT_FRAMEWORK names (copied to a temp folder)

NEW-320: the table's secret cases (a secret column the publish leaves out of the data file, filled from the
git-ignored Data/<test>.secrets.json for the row's own Data Set, else the environment, else a plain stop) run
against the three Playwright runtimes and the Robot application resource's Withheld Secret (robot_runtime), each
runtime's copy of publish_data.secret_entry kept alike by the one table.

Also: the Scenario Builder still finds the columns a published Playwright test reads in its new data line.

    .venv\\Scripts\\python.exe -m unittest agent.tests.test_data_reading -v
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

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import action_map  # noqa: E402
import script_language  # noqa: E402
from publish_data import DATA_RECORD, SECRET_DATA_SUFFIX  # noqa: E402

SUPPORT = _SRC / "script_support"
TABLE = json.loads((Path(__file__).parent / "data" / "data_reading_cases.json").read_text(encoding="utf-8"))
CASES = TABLE["cases"]
SECRET_CASES = TABLE["secret_cases"]
TEST = "login"
TS_RUNTIME = Path(os.environ.get("QE_TS_RUNTIME") or _SRC.parent / "output" / "ts_runtime") / "node_modules"
NODE = shutil.which("node")


def clean_env(**extra):
    """The environment without the machine's QE_ data and secret variables (they would fill columns)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("QE_SECRET_", "QE_DATA_", "QE_ENV"))}
    env.pop("PYTHONIOENCODING", None)
    return {**env, **extra}


def project(root, case):
    """A framework project for one case: config (JSON data), the common data, an application with the case's data."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / "config.json").write_text(json.dumps({"TEST_DATA_FORMAT": "json", "DATA_DELIMITER": ","}),
                                      encoding="utf-8")
    (root / "Test Data").mkdir(parents=True)
    (root / "Test Data" / "Common Test Data.json").write_text(json.dumps({"Data": TABLE["common"]}), encoding="utf-8")
    app = root / "Apps" / "shop"
    (app / "Data").mkdir(parents=True)
    (app / "app.json").write_text("{}", encoding="utf-8")
    if case["rows"] is not None:
        (app / "Data" / f"{TEST}.json").write_text(json.dumps({"Data": case["rows"]}), encoding="utf-8")
    if case.get("secrets") is not None:     # NEW-320: the secret data file, and the record naming its columns
        (app / "Data" / f"{TEST}{SECRET_DATA_SUFFIX}").write_text(json.dumps(case["secrets"]), encoding="utf-8")
    if case.get("withheld"):
        (app / DATA_RECORD).write_text(json.dumps({f"Data/{TEST}.json": {"withheld": case["withheld"]}}),
                                       encoding="utf-8")
    return app


def robot_get_data(data_file):
    """A stand-in for a Robot framework's data layer keyword (the map's get_data), for a run without the framework:
    reads row QE_DATA_ROW of data_file and fails naming the column and the file for a column the row lacks, as the
    framework's does (NEW-321)."""
    get_data = action_map.load("robot-web")["layout"]["get_data"]
    return ["*** Keywords ***", get_data, "    [Arguments]    ${column}",
            f"    ${{path}}=    Set Variable    {Path(data_file).as_posix()}",
            "    ${row}=    Evaluate    json.loads(pathlib.Path($path).read_text(encoding='utf-8'))['Data']"
            "[int(os.environ.get('QE_DATA_ROW') or 1) - 1]    modules=json,os,pathlib",
            f"    IF    $column not in $row    Fail    Column '${{column}}' is not in {Path(data_file).name}",
            "    RETURN    ${row}[${column}]", ""]


def data_line(framework, name, column):
    """The map's generated read of a column into a variable."""
    return script_language.fill(action_map.load(framework)["files"]["data_line"],
                                {"name": name, "column": json.dumps(column)})


class CaseTable(unittest.TestCase):
    """Each runtime gives each case's value, or fails naming the column and the file."""

    def check(self, runtime, results, cases=CASES):
        self.assertEqual(len(results), len(cases), runtime)
        for case, got in zip(cases, results):
            with self.subTest(runtime=runtime, case=case["name"]):
                if "error" in case:
                    self.assertIn("error", got, f"{runtime}: {case['name']}: read {got.get('value')!r}")
                    for word in case["error"]:
                        self.assertIn(word, got["error"])
                else:
                    self.assertEqual(got, {"value": case["value"]})

    def test_python(self):
        self.check("python", self.python(CASES))
        self.check("python", self.python(SECRET_CASES), SECRET_CASES)

    def test_the_publish_takes_each_rows_secret_entry_as_the_runtimes(self):
        """NEW-320: the publish's copy of the rule (publish_data.secret_entry: what its build report says of a kept
        file's rows) picks, in each secret case whose row leaves the column empty, the entry the runtimes pick: the
        one holding the case's value when the secret file gives it, else none (the environment's value, or a stop)."""
        import publish_data
        for case in [c for c in SECRET_CASES if c.get("secrets") is not None]:
            rows, column = case["rows"], case["column"]
            index = int(case.get("environment", {}).get("QE_DATA_ROW") or 1)
            if rows[index - 1].get(column) != "":
                continue                    # a typed value, or no column: no entry is asked for
            entries = case["secrets"]["Data"]
            expected = case.get("value") if case.get("value") in [e.get(column) for e in entries] else None
            entry = publish_data.secret_entry(entries, rows, index)
            with self.subTest(case=case["name"]):
                self.assertEqual(entry.get(column) if entry else None, expected)

    def python(self, cases):
        results = []
        for case in cases:
            with tempfile.TemporaryDirectory() as folder:
                app = project(folder, case)
                (app / "playwright-py").mkdir()
                shutil.copy(SUPPORT / "web_common.py", app / "playwright-py" / "web_common.py")
                spec = importlib.util.spec_from_file_location("web_common_cases", app / "playwright-py" / "web_common.py")
                web = importlib.util.module_from_spec(spec)
                saved = dict(os.environ)
                try:
                    os.environ.clear()
                    os.environ.update(clean_env(**case.get("environment", {})))
                    spec.loader.exec_module(web)
                    scope = {"values": web.data(TEST)}
                    exec(data_line("playwright-py", "got", case["column"]).strip(), scope)
                    results.append({"value": scope["got"]})
                except (web.MissingData, ValueError) as error:     # ValueError: a secret not given (NEW-320)
                    results.append({"error": str(error)})
                finally:
                    os.environ.clear()
                    os.environ.update(saved)
        return results

    PROBE = r"""
const Module = require("module");
const real = Module._load;
Module._load = function (name, ...rest) {
  if (name === "@playwright/test") return { test: {} };
  if (name === "./executionReport") return { reportInput: async () => {}, reportCheck: async () => {},
                                             isSecret: () => false };
  if (name === "./settings") return { dataDelimiter: () => ",", testDataFormat: () => "json", timeoutMs: () => 1000 };
  return real.call(this, name, ...rest);
};
(async () => {
  for (const job of JSON.parse(require("fs").readFileSync(process.argv[2], "utf-8"))) {
    const web = require(job.module);
    Object.assign(process.env, job.env);
    try {
      const values = await web.data(job.test);
      const read = new Function("values", "missingColumn", job.line + "\nreturn got;");
      console.log(JSON.stringify({ value: read(values, web.missingColumn) }));
    } catch (error) {
      console.log(JSON.stringify({ error: String(error && error.message) }));
    }
    for (const name of Object.keys(job.env)) delete process.env[name];
  }
})();
"""

    def run_node(self, framework, runtime_file, cases=CASES):
        """The cases in one node process, each with its own project and copy of the runtime (runtime_file(support)
        writes it there); a case's environment ({folder}: its project) set for it alone."""
        with tempfile.TemporaryDirectory() as folder:
            jobs = []
            for index, case in enumerate(cases):
                app = project(Path(folder) / f"case{index}", case)
                support = app / framework / "support"
                support.mkdir(parents=True)
                env = {k: v.replace("{folder}", str(app.parent.parent)) for k, v in case.get("environment", {}).items()}
                jobs.append({"module": str(runtime_file(support)), "test": TEST, "env": env,
                             "line": data_line(framework, "got", case["column"])})
            (Path(folder) / "jobs.json").write_text(json.dumps(jobs), encoding="utf-8")
            (Path(folder) / "probe.js").write_text(self.PROBE, encoding="utf-8")
            done = subprocess.run([NODE, str(Path(folder) / "probe.js"), str(Path(folder) / "jobs.json")],
                                  capture_output=True, text=True, encoding="utf-8", timeout=120, env=clean_env(),
                                  cwd=folder)
        self.assertEqual(done.returncode, 0, done.stderr)
        return [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]

    # A scenario step's own data sheet (QE_DATA_FILE, Playwright only) that is not there: the same failure, naming it.
    SHEET_GONE = [{"name": "a scenario's data sheet that is not there", "column": "City", "error": ["step.json"],
                   "rows": [{"Environment": "QA", "Identifier": "DEFAULT", "City": "Pune"}],
                   "environment": {"QE_DATA_FILE": "{folder}/Data/step.json"}}]

    def javascript(self, support):
        return Path(shutil.copy(SUPPORT / "js" / "webCommon.js", support / "webCommon.js"))

    def typescript(self):
        """support -> the TypeScript runtime compiled into support (the shared Playwright runtime's TypeScript)."""
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        compiled = folder / "webCommon.js"
        code = ("const ts = require(process.argv[1]); const fs = require('fs');"
                "const out = ts.transpileModule(fs.readFileSync(process.argv[2], 'utf-8'), {compilerOptions: "
                "{module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true}});"
                "fs.writeFileSync(process.argv[3], out.outputText);")
        done = subprocess.run([NODE, "-e", code, str(TS_RUNTIME / "typescript"), str(SUPPORT / "ts" / "webCommon.ts"),
                               str(compiled)], capture_output=True, text=True, encoding="utf-8", timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        return lambda support: Path(shutil.copy(compiled, support / "webCommon.js"))

    @unittest.skipUnless(NODE, "node is not installed")
    def test_javascript(self):
        self.check("javascript", self.run_node("playwright-js", self.javascript))
        self.check("javascript", self.run_node("playwright-js", self.javascript, SECRET_CASES), SECRET_CASES)
        got = self.run_node("playwright-js", self.javascript, self.SHEET_GONE)
        self.assertIn("step.json", got[0].get("error", ""), got)

    @unittest.skipUnless(NODE and (TS_RUNTIME / "typescript").is_dir(),
                         "node or the shared Playwright runtime's TypeScript (QE_TS_RUNTIME) is not there")
    def test_typescript(self):
        runtime = self.typescript()
        self.check("typescript", self.run_node("playwright-ts", runtime))
        self.check("typescript", self.run_node("playwright-ts", runtime, SECRET_CASES), SECRET_CASES)
        got = self.run_node("playwright-ts", runtime, self.SHEET_GONE)
        self.assertIn("step.json", got[0].get("error", ""), got)

    def robot_framework(self):
        """The Robot framework whose data layer the cases run against (QE_ROBOT_FRAMEWORK), else None."""
        root = Path(os.environ.get("QE_ROBOT_FRAMEWORK") or "")
        needed = [Path("Resources") / "Data.resource"] + [Path("Libraries") / f
                                                          for f in ("DataSource.py", "Excel.py", "Secrets.py")]
        if os.environ.get("QE_ROBOT_FRAMEWORK") and all((root / n).is_file() for n in needed):
            return root, needed
        return None, needed

    def test_robot(self):
        source, needed = self.robot_framework()
        if source is None:
            self.skipTest("no Robot framework data layer: set QE_ROBOT_FRAMEWORK to a framework with "
                          "Resources/Data.resource and Libraries/DataSource.py, Excel.py, Secrets.py")
        get_data = action_map.load("robot-web")["layout"]["get_data"]
        results = []
        for case in CASES:
            with tempfile.TemporaryDirectory() as folder:
                app = project(folder, case)
                for name in needed:                         # a copy: the framework itself is never touched
                    (Path(folder) / name).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(source / name, Path(folder) / name)
                suite = app / "Tests" / "generated" / f"{TEST}.robot"
                suite.parent.mkdir(parents=True)
                suite.write_text("\n".join([
                    "*** Settings ***", "Resource    ../../../../Resources/Data.resource", "Suite Setup    Initialize",
                    "", "*** Test Cases ***", "Read",
                    f"    ${{got}}=    {get_data}    {case['column']}", "    Log To Console    GOT=<${got}>", ""]),
                    encoding="utf-8")
                done = subprocess.run([sys.executable, "-m", "robot", "--output", "NONE", "--log", "NONE", "--report",
                                       "NONE", "--consolecolors", "off", str(suite)], capture_output=True, text=True,
                                      encoding="utf-8", timeout=120, env=clean_env(**case.get("environment", {})),
                                      cwd=folder)
                got = re.search(r"GOT=<(.*?)>", done.stdout)
                if done.returncode == 0 and got:
                    results.append({"value": got.group(1)})
                else:
                    results.append({"error": done.stdout + done.stderr})
        self.check("robot", results)

    def test_robot_withheld_secret(self):
        """The secret cases through the lines a published Robot test reads a secret column with (the map's
        get_data, then its environment block's read_withheld and read_credential, logging off) and the application
        resource's Withheld Secret keyword (robot_runtime.WITHHELD_SECRET); the data layer's Get Data a stand-in
        (robot_get_data)."""
        import robot_runtime
        amap = action_map.load("robot-web")
        get_data, env = amap["layout"]["get_data"], amap["environment"]
        results = []
        for case in SECRET_CASES:
            with tempfile.TemporaryDirectory() as folder:
                app = project(folder, case)
                column, variable = case["column"], "${" + case["column"].lower() + "}"
                key = re.sub(r"[^A-Za-z0-9]+", "_", column).strip("_").upper()
                values = {"variable": variable, "bare": variable[2:-1], "test": TEST, "column": column,
                          "get_data": get_data, "key": key, "variable_key": key,
                          "names": f"QE_DATA_{key}    QE_SECRET_{key}"}
                (app / "Shop.resource").write_text("\n".join(
                    ["*** Keywords ***"] + robot_runtime.WITHHELD_SECRET + [""]
                    + robot_get_data(app / "Data" / f"{TEST}.json")[1:]), encoding="utf-8")
                suite = app / "Tests" / "generated" / f"{TEST}.robot"
                suite.parent.mkdir(parents=True)
                suite.write_text("\n".join([
                    "*** Settings ***", "Resource    ../../Shop.resource", "", "*** Test Cases ***", "Read",
                    "    ${log_level}=    Set Log Level    NONE", f"    {variable}=    {get_data}    {column}",
                    "    " + script_language.fill(env["read_withheld"], values),
                    "    " + script_language.fill(env["read_credential"], values),
                    "    Set Log Level    ${log_level}", f"    Log To Console    GOT=<{variable}>", ""]),
                    encoding="utf-8")
                done = subprocess.run([sys.executable, "-m", "robot", "--output", "NONE", "--log", "NONE", "--report",
                                       "NONE", "--consolecolors", "off", str(suite)], capture_output=True, text=True,
                                      encoding="utf-8", timeout=120, env=clean_env(**case.get("environment", {})),
                                      cwd=folder)
                got = re.search(r"GOT=<(.*?)>", done.stdout)
                results.append({"value": got.group(1)} if done.returncode == 0 and got else
                               {"error": done.stdout + done.stderr})
        self.check("robot", results, SECRET_CASES)


class ScenarioBuilderReadsTheColumns(unittest.TestCase):
    """Interaction: the Scenario Builder's reading of a Playwright spec (which columns a test reads, in which
    variable) finds them in the generated data line, and does not take the row as used another way."""

    def test_the_new_data_line_is_read_as_a_column_read(self):
        sys.path.insert(0, str(_SRC.parent / "intelligence"))
        try:
            from e2e import playwright
        finally:
            sys.path.remove(str(_SRC.parent / "intelligence"))
        for framework, suffix in (("playwright-ts", ".spec.ts"), ("playwright-js", ".spec.js")):
            with self.subTest(framework=framework), tempfile.TemporaryDirectory() as folder:
                spec = Path(folder) / f"buy{suffix}"
                spec.write_text("\n".join(['test("Buy", async ({ page }) => {', '  const values = await data("buy");',
                                           data_line(framework, "productName", "Product Name"),
                                           data_line(framework, "city", "City"), "});", ""]), encoding="utf-8")
                found = playwright.read_spec(spec)
                self.assertEqual(sorted(found.reads), ["City", "Product Name"])
                self.assertEqual(found.names, {"Product Name": "productName", "City": "city"})
                self.assertEqual(found.partial, [])


if __name__ == "__main__":
    unittest.main()
