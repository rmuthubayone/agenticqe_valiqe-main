"""
DEC-32: the values a generated Playwright test types into password / secret fields never stay in a run's results.
The three runtimes (script_support: web_common.py, js/webCommon.js, ts/webCommon.ts) write each value to a git-ignored
file in the run's results folder; the portal reads it, adds the values to the run's masked set, masks the results and
deletes the file. The tester's local program masks before it sends and never sends the file.

Run (agent/intelligence/tests):
    python -m unittest test_typed_secrets -v
"""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers
from test_local_program import LocalBase, ROBOT_RESULTS, local

SUPPORT = Path(__file__).resolve().parents[2] / "src" / "script_support"
sys.path.insert(0, str(SUPPORT))
sys.path.insert(0, str(SUPPORT.parent))
from e2e.secret_columns import shared  # noqa: E402
from qeip.schema import MASK  # noqa: E402

RULE = shared()
TYPED = "Hunter2-typed"
RESULTS_WITH_VALUE = ROBOT_RESULTS.replace('<kw name="No Operation">', f'<kw name="Fill Text"><arg>{TYPED}</arg>')


def typed_line(value, field="#password"):
    return json.dumps({"field": field, "value": value}) + "\n"


def tree_text(folder):
    return "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in Path(folder).rglob("*") if p.is_file())


class ReadingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="r51c-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_values_are_read_from_the_file_below_the_folder_and_short_ones_left(self):
        helpers.write(self.tmp / "sub" / RULE.TYPED_SECRETS_FILE, typed_line(TYPED) + typed_line("ab") + "not json\n"
                      + typed_line("") + typed_line("1") + json.dumps([1]) + "\n")
        self.assertEqual(RULE.typed_secret_values(self.tmp), {TYPED})
        self.assertEqual(RULE.typed_secret_values(self.tmp / "missing"), set())

    def test_the_file_is_deleted_by_drop(self):
        file = self.tmp / RULE.TYPED_SECRETS_FILE
        helpers.write(file, typed_line(TYPED))
        RULE.drop_typed_secrets(self.tmp)
        self.assertFalse(file.exists())

    def test_the_three_runtimes_and_the_portal_use_the_same_names(self):
        for name in ("web_common.py", "js/webCommon.js", "ts/webCommon.ts"):
            text = (SUPPORT / name).read_text(encoding="utf-8")
            self.assertIn(f'"{RULE.TYPED_SECRETS_FILE}"', text, name)
            self.assertIn(f'"{RULE.TYPED_SECRETS_DIR_VARIABLE}"', text, name)

    def test_a_run_is_told_where_to_write_them_whatever_its_framework(self):
        from qeip.frameworks import typed_secrets_variable
        self.assertEqual(typed_secrets_variable(), RULE.TYPED_SECRETS_DIR_VARIABLE)


class PythonRuntimeTests(unittest.TestCase):
    def test_a_typed_value_goes_to_the_ignored_file_and_never_to_the_output(self):
        folder = Path(tempfile.mkdtemp(prefix="r51c-"))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import web_common as w; "
                "w.record_typed_secret('#password', 'Hunter2-typed'); w.record_typed_secret('#password', 'Hunter2-typed'); "
                "w.record_typed_secret('x', ''); w.record_typed_secret('x', None)")
        env = {**os.environ, RULE.TYPED_SECRETS_DIR_VARIABLE: str(folder)}
        done = subprocess.run([sys.executable, "-c", code, str(SUPPORT)], env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(TYPED, done.stdout + done.stderr)
        lines = (folder / RULE.TYPED_SECRETS_FILE).read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["value"] for line in lines], [TYPED], "once, and no empty value")
        self.assertIn(RULE.TYPED_SECRETS_FILE, (folder / ".gitignore").read_text(encoding="utf-8"))


@unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
class JavaScriptRuntimeTests(unittest.TestCase):
    def test_the_same_record_is_written_by_the_javascript_runtime(self):
        base = Path(tempfile.mkdtemp(prefix="r51c-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        stub = base / "node_modules" / "@playwright" / "test"
        helpers.write(stub / "index.js", "module.exports = { test: {}, expect: () => ({}) };\n")
        script = ("const w = require(process.argv[1]); w.recordTypedSecret('#password', 'Hunter2-typed'); "
                  "w.recordTypedSecret('#password', 'Hunter2-typed'); "
                  "w.recordTypedSecret('Pin', '4821');")
        env = {**os.environ, RULE.TYPED_SECRETS_DIR_VARIABLE: str(base / "out"), "NODE_PATH": str(base / "node_modules")}
        done = subprocess.run(["node", "-e", script, str(SUPPORT / "js" / "webCommon.js")], env=env,
                              capture_output=True, text=True, cwd=str(base))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(TYPED, done.stdout + done.stderr)
        lines = (base / "out" / RULE.TYPED_SECRETS_FILE).read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["value"] for line in lines], [TYPED, "4821"])
        self.assertIn(RULE.TYPED_SECRETS_FILE, (base / "out" / ".gitignore").read_text(encoding="utf-8"))


@unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
class TypeScriptRuntimeTests(unittest.TestCase):
    def test_the_typescript_runtime_writes_the_same_record(self):
        import re
        source = (SUPPORT / "ts" / "webCommon.ts").read_text(encoding="utf-8")
        constants = re.findall(r"^(?:export )?const (?:TYPED_SECRETS_FILE|TYPED_SECRETS_DIR_VARIABLE|RECORDED) .*$", source, re.M)
        function = re.search(r"^export function recordTypedSecret\(.*?^\}\r?\n", source, re.M | re.S)
        self.assertEqual(len(constants), 3)
        self.assertIsNotNone(function)
        base = Path(tempfile.mkdtemp(prefix="r51c-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        call = "recordTypedSecret('#password', 'Hunter2-typed'); recordTypedSecret('#password', 'Hunter2-typed');"
        code = "\n".join(["import * as fs from \"fs\";", "import * as path from \"path\";", *constants,
                          function.group(0).replace("export ", "", 1), call, ""])
        (base / "probe.ts").write_text(code, encoding="utf-8")
        env = {**os.environ, RULE.TYPED_SECRETS_DIR_VARIABLE: str(base / "out")}
        done = subprocess.run(["node", "--no-warnings", "--experimental-strip-types", str(base / "probe.ts")], env=env,
                              capture_output=True, text=True, cwd=str(base))
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = (base / "out" / RULE.TYPED_SECRETS_FILE).read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["value"] for line in lines], [TYPED])
        self.assertIn(RULE.TYPED_SECRETS_FILE, (base / "out" / ".gitignore").read_text(encoding="utf-8"))


class FallbackFolderTests(unittest.TestCase):
    """DEC-32 (review): without QE_TYPED_SECRETS_DIR the three runtimes write to the same place, named once (the shared
    results folder name, published into each runtime from its map)."""

    def published(self, target, folder):
        import script_language
        files = script_language.runtime_files(script_language.load(target))
        for rel, text in files.items():
            if rel.endswith((".py", ".js", ".ts")):
                helpers.write(folder / "Apps" / "shop" / ("playwright-" + target.split("-")[-1]) / rel
                              if rel.startswith("support/") else folder / "Apps" / "shop" / ("playwright-" + target.split("-")[-1]) / rel, text)
        return files

    def test_every_runtime_is_published_with_the_same_results_folder(self):
        import framework_git
        import script_language
        for target, name in (("playwright-ts", "support/webCommon.ts"), ("playwright-js", "support/webCommon.js"),
                             ("playwright-py", "web_common.py")):
            text = script_language.runtime_files(script_language.load(target))[name]
            self.assertIn(f'TYPED_SECRETS_FOLDER = "{framework_git.RESULTS_FOLDER}"', text, target)

    def test_python_and_javascript_write_in_the_projects_results_folder_without_the_variable(self):
        import framework_git
        base = Path(tempfile.mkdtemp(prefix="r51c-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if k != RULE.TYPED_SECRETS_DIR_VARIABLE}
        py = base / "py"
        self.published("playwright-py", py)
        done = subprocess.run([sys.executable, "-c", "import web_common as w; w.record_typed_secret('#password', 'Hunter2-typed')"],
                              cwd=str(py / "Apps" / "shop" / "playwright-py"), env={**env, "PYTHONPATH": str(py / "Apps" / "shop" / "playwright-py")},
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue((py / framework_git.RESULTS_FOLDER / RULE.TYPED_SECRETS_FILE).is_file())
        if shutil.which("node"):
            js = base / "js"
            self.published("playwright-js", js)
            helpers.write(js / "node_modules" / "@playwright" / "test" / "index.js", "module.exports = { test: {} };\n")
            script = "require(process.argv[1]).recordTypedSecret('#password', 'Hunter2-typed')"
            done = subprocess.run(["node", "-e", script, str(js / "Apps" / "shop" / "playwright-js" / "support" / "webCommon.js")],
                                  cwd=str(js), env={**env, "NODE_PATH": str(js / "node_modules")}, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue((js / framework_git.RESULTS_FOLDER / RULE.TYPED_SECRETS_FILE).is_file())

    def test_only_fill_puts_a_typed_value_into_a_field_and_every_runtime_records_there(self):
        """The generated actions that type are fill alone (press and press_key take key names): no other typing call
        is in the runtimes, and fill records through the one recorder in all three."""
        import re
        for name in ("ts/basePage.ts", "js/basePage.js", "playwright_support.py"):
            text = (SUPPORT / name).read_text(encoding="utf-8")
            self.assertEqual(len(re.findall(r"\.fill\((?!\"\"\))", text)), 1, name)
            self.assertFalse(re.search(r"pressSequentially|press_sequentially|keyboard\.type|insertText|insert_text|\.type\(", text), name)
            self.assertRegex(text, r"record(TypedSecret|_typed_secret)\(", name)


class LeftoverTests(LocalBase):
    """DEC-32 (review): the file of typed values is not left behind by a job that does not reach the suite hook."""

    def job_with_file(self, kind):
        folder = self.p.frameworks.job_dir()
        helpers.write(folder / RULE.TYPED_SECRETS_FILE, typed_line(TYPED))
        job = self.p.store.create_job(kind, title="r", params={"results": self.p.paths.rel(folder)})
        return job, folder

    def test_a_cancelled_or_failed_job_of_any_kind_leaves_no_file(self):
        for kind, status in (("suite", "CANCELLED"), ("e2e", "FAILED"), ("run", "CANCELLED")):
            job, folder = self.job_with_file(kind)
            self.p.store.update_job(job, status=status, ended_at=time.time())
            self.p.runner._finish(job)
            self.assertFalse(list(folder.rglob(RULE.TYPED_SECRETS_FILE)), kind)

    def test_the_housekeeping_sweep_deletes_what_is_left_and_spares_a_running_jobs_folder(self):
        old, busy = self.p.frameworks.job_dir(), self.p.frameworks.job_dir()
        helpers.write(old / RULE.TYPED_SECRETS_FILE, typed_line(TYPED))
        helpers.write(busy / RULE.TYPED_SECRETS_FILE, typed_line(TYPED))
        with mock.patch.object(type(self.p.housekeeping), "_busy", lambda me, folder: Path(folder) == busy):
            report = self.p.housekeeping.clean()
        self.assertFalse((old / RULE.TYPED_SECRETS_FILE).exists())
        self.assertTrue((busy / RULE.TYPED_SECRETS_FILE).exists(), "a job still writing there is left alone")
        self.assertEqual(report["removed"].get("typed_secrets"), 1)


class PortalTests(LocalBase):
    """A run recorded from a tester's machine goes through the same finish hook as one the server started."""

    def setUp(self):
        super().setUp()
        self.connect()
        self.link()
        self.run_dir = self.copy / ".valiqe-results" / "run-1"
        helpers.write(self.run_dir / "output.xml", RESULTS_WITH_VALUE)
        helpers.write(self.run_dir / "log.html", f"<html>typed {TYPED}</html>")
        helpers.write(self.run_dir / RULE.TYPED_SECRETS_FILE, typed_line(TYPED))

    def spy_on_send(self):
        sent = []
        real = local.Server.call

        def spy(server, path, body=None, method=None):
            if path == "/api/local/results":
                sent.extend(body["files"])
            return real(server, path, body, method)
        return sent, mock.patch.object(local.Server, "call", spy)

    def test_the_local_program_masks_before_it_sends_and_never_sends_the_file(self):
        sent, spy = self.spy_on_send()
        with spy:
            code, text = self.run_local("send")
        self.assertEqual(code, 0, text)
        names = [f["path"] for f in sent]
        self.assertNotIn(RULE.TYPED_SECRETS_FILE, names)
        self.assertIn("output.xml", names)
        for f in sent:
            self.assertNotIn(TYPED, base64.b64decode(f["content"]).decode("utf-8", "replace"), f["path"])
        job = self.p.store.get_job(text.split("run ")[1].split(".")[0])
        self.assertNotIn(TYPED, tree_text(self.p.paths.resolve(job["params"]["results"])), "the server's results copy")
        self.assertEqual([t["status"] for t in job["summary"]["tests"]], ["PASS"], "the run is read as before")

    def test_a_local_run_without_the_variable_has_its_typed_values_masked_and_the_file_never_uploaded(self):
        """DEC-32 (review): the runtimes' fallback is the results folder above the run's own: the local program reads
        it there, masks the upload with it and never sends it."""
        (self.run_dir / RULE.TYPED_SECRETS_FILE).unlink()
        helpers.write(self.run_dir.parent / RULE.TYPED_SECRETS_FILE, typed_line(TYPED))
        sent, spy = self.spy_on_send()
        with spy:
            code, text = self.run_local("send")
        self.assertEqual(code, 0, text)
        self.assertNotIn(RULE.TYPED_SECRETS_FILE, [f["path"] for f in sent])
        for f in sent:
            self.assertNotIn(TYPED, base64.b64decode(f["content"]).decode("utf-8", "replace"), f["path"])
        self.assertTrue((self.run_dir.parent / RULE.TYPED_SECRETS_FILE).exists(), "the tester's own file is not touched")

    def test_an_older_program_that_sends_the_file_has_it_used_and_deleted_by_the_server(self):
        token, _ = self.token()
        files = [{"path": f.name, "content": base64.b64encode(f.read_bytes()).decode()}
                 for f in self.run_dir.iterdir()]
        status, answer = self.bearer("/api/local/results", token, "POST", {"framework": self.fw, "files": files})
        self.assertEqual(status, 200, answer)
        folder = self.p.paths.resolve(self.p.store.get_job(answer["job"])["params"]["results"])
        self.assertNotIn(TYPED, tree_text(folder), "masked in every result file")
        self.assertFalse(list(folder.rglob(RULE.TYPED_SECRETS_FILE)), "the file is deleted after it is read")
        self.assertIn(MASK, (folder / "output.xml").read_text(encoding="utf-8"))

    def test_the_platforms_triage_hides_the_values_the_run_knew_as_secrets(self):
        """TRI-A: the triage screen and its model prompt are given what Platform._run_secret_values knows."""
        with mock.patch.dict(os.environ, {"DEMO_PASSWORD": "env-pass-98765"}):
            job = self.p.store.create_job("run", title="r", params={})
            self.p.store.add_rows("step_outcomes", [{"job_id": job, "test": "T", "step_no": 1, "result": "FAIL",
                                                     "message": "login failed for env-pass-98765", "keyword": "Click"}])
            _, items = self.p.triage_agent.items(f"job:{job}")
        self.assertNotIn("env-pass-98765", json.dumps(items))
        self.assertIn("login failed", items[0]["message"])

    def test_a_short_typed_value_does_not_mask_every_occurrence(self):
        helpers.write(self.run_dir / RULE.TYPED_SECRETS_FILE, typed_line("a") + typed_line("ab"))
        code, text = self.run_local("send")
        self.assertEqual(code, 0, text)
        job = self.p.store.get_job(text.split("run ")[1].split(".")[0])
        shown = (self.p.paths.resolve(job["params"]["results"]) / "output.xml").read_text(encoding="utf-8")
        self.assertIn("Adds an item", shown)
        self.assertNotIn(MASK, shown)


if __name__ == "__main__":
    unittest.main()
