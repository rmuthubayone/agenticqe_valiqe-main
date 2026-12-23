"""NEW-17: a secret value in page text reaches neither a local model call nor a stage log unmasked."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import build_common  # noqa: E402
import model_backend  # noqa: E402
import secret_values  # noqa: E402

VALUE = "Zq9-hidden-value-77"


class Reply:
    status_code = 200

    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass

    def json(self):
        return {"response": self.text, "done_reason": "stop"}


class SecretMaskingPaths(unittest.TestCase):
    def setUp(self):
        self.saved = (dict(secret_values.SECRETS), set(secret_values.PROMPT_VALUES))
        secret_values.remember("login password", VALUE)
        secret_values.remember_prompt_value(VALUE)

    def tearDown(self):
        secret_values.SECRETS.clear()
        secret_values.SECRETS.update(self.saved[0])
        secret_values.PROMPT_VALUES.clear()
        secret_values.PROMPT_VALUES.update(self.saved[1])

    def test_local_model_prompt_is_masked(self):
        sent = []

        def post(url, json=None, timeout=None):
            sent.append(json["prompt"])
            return Reply("{}")

        model_backend.local_generate(f"The page says the code is {VALUE} today.", None,
                                     config={"local": {"model": "m"}}, post=post)
        self.assertEqual(len(sent), 1)
        self.assertNotIn(VALUE, sent[0])

    def test_agent_call_prompt_is_masked(self):
        sent = []

        def post(url, json=None, timeout=None):
            sent.append(json["prompt"])
            return Reply("{}")

        model_backend.ollama_call(post, "http://127.0.0.1:1/x", {"prompt": f"typed {VALUE}"}, "plan",
                                  config={"local": {}})
        self.assertNotIn(VALUE, sent[0])

    def test_stage_log_is_cleaned(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "stage.log"
            log.write_text("earlier line\n", encoding="utf-8")
            start = log.stat().st_size
            with open(log, "a", encoding="utf-8") as handle:
                handle.write(f"page text: {VALUE}\n")
            build_common.clean_log(log, start)
            text = log.read_text(encoding="utf-8")
        self.assertNotIn(VALUE, text)
        self.assertIn("earlier line", text)

    def test_a_stage_command_that_prints_a_secret_leaves_it_out_of_the_log(self):
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder)
            (logs / "run.log").write_text("earlier line\n", encoding="utf-8")
            context = {"logs": logs, "report": {"stages": {}}}
            code = build_common.run_command(context, "run", [sys.executable, "-c", f"print('shown: {VALUE}')"],
                                            quiet=True)
            text = (logs / "run.log").read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertNotIn(VALUE, text)
        self.assertIn("earlier line", text)
        self.assertIn("shown:", text)

    def test_a_runs_text_files_are_cleaned_of_known_values_in_every_writing(self):
        """RES-A: the application's known values and the run's own are hidden in log, output, report and json files
        (as typed, HTML / XML / JSON escaped), below the folder too; other files and other text stay."""
        tricky = 'p"w&<9>\\x'          # a quote, an ampersand, angle brackets, a backslash
        import html
        import json as _json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "step").mkdir()
            files = {
                "log.html": f"<td>Fill Text  #pw  {VALUE}</td><td>{html.escape(tricky, quote=True)}</td>",
                "step/output.xml": f'<arg>{VALUE}</arg><arg>{html.escape(tricky).replace("&#x27;", "&apos;")}</arg>',
                "step/results.json": _json.dumps({"m": f"typed {VALUE}", "t": tricky}),
                "notes.txt": "the card is 4111-1111-1111-1111 and plain text stays",
                "shot.png": VALUE,                        # not a text file: left as it is
            }
            for name, text in files.items():
                (root / name).write_bytes(text.encode("utf-8"))
            changed = secret_values.redact_files(root, [tricky, "4111-1111-1111-1111"])
            self.assertEqual(sorted(changed), ["log.html", "notes.txt", "step/output.xml", "step/results.json"])
            for name in changed:
                text = (root / name).read_text(encoding="utf-8")
                for value in (VALUE, tricky, html.escape(tricky), "4111-1111-1111-1111"):
                    self.assertNotIn(value, text, name)
            self.assertIn("plain text stays", (root / "notes.txt").read_text(encoding="utf-8"))
            self.assertEqual((root / "shot.png").read_bytes(), VALUE.encode("utf-8"))
            self.assertEqual(_json.loads((root / "step/results.json").read_text(encoding="utf-8"))["m"],
                             "typed ${secret:login password}", "still valid JSON")

    def test_cleaning_a_folder_with_nothing_known_or_nothing_there_changes_nothing(self):
        secret_values.SECRETS.clear()
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "log.html").write_text("x", encoding="utf-8")
            self.assertEqual(secret_values.redact_files(tmp, []), [])
            self.assertEqual(secret_values.redact_files(Path(tmp) / "missing", ["abcdefgh"]), [])
            (Path(tmp) / "bad.log").write_bytes(bytes([255, 254]) + b" abcdefgh")      # not UTF-8: skipped, no error
            self.assertEqual(secret_values.redact_files(tmp, ["abcdefgh"]), [])

    def test_a_link_out_of_the_runs_folder_is_never_followed_to_rewrite_a_file(self):
        """RES-A misuse: a run folder holding a link (a symbolic link, or a Windows directory junction, which needs
        no privilege) to a folder elsewhere: the file there keeps its text."""
        import subprocess
        secret_values.SECRETS.clear()
        with tempfile.TemporaryDirectory() as tmp:
            outside, run = Path(tmp) / "outside", Path(tmp) / "run"
            outside.mkdir()
            run.mkdir()
            (outside / "notes.txt").write_text("the value abcdefgh stays here", encoding="utf-8")
            (run / "log.txt").write_text("typed abcdefgh", encoding="utf-8")
            link = run / "elsewhere"
            try:
                os.symlink(outside, link, target_is_directory=True)
            except (OSError, NotImplementedError):
                if os.name != "nt" or subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                                                     capture_output=True).returncode:
                    self.skipTest("this machine makes no links")
            self.assertEqual(secret_values.redact_files(run, ["abcdefgh"]), ["log.txt"])
            self.assertEqual((outside / "notes.txt").read_text(encoding="utf-8"), "the value abcdefgh stays here")

class EveryLogWriterIsCleaned(unittest.TestCase):
    """NEW-46: every writer of a build log goes through build_common.run_logged (or the crawl log's own redaction):
    a secret value given to the build is in none of the log files, and a short or common value hides no ordinary text."""

    def setUp(self):
        self.saved = dict(secret_values.SECRETS)
        secret_values.remember("login password", VALUE)

    def tearDown(self):
        secret_values.SECRETS.clear()
        secret_values.SECRETS.update(self.saved)

    def run_logged(self, name, append, argument=VALUE):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / name
            log.write_text("earlier line" + chr(10), encoding="utf-8")
            code = build_common.run_logged(log, [sys.executable, "-c", f"print('shown: {VALUE}')", argument],
                                           append=append)
            return code, log.read_text(encoding="utf-8")

    def test_a_supervisor_log_a_concrete_log_and_a_parallel_run_log_are_clean(self):
        """The stage log of run_command, supervisor.log (append), concrete.log and parallel_run.log (new file)."""
        for name, append in (("supervisor.log", True), ("concrete.log", False), ("parallel_run.log", False)):
            code, text = self.run_logged(name, append)
            self.assertEqual(code, 0, name)
            self.assertNotIn(VALUE, text, name)
            self.assertIn("shown:", text, name)
            self.assertEqual("earlier line" in text, append, name)      # appended to, or started again

    def test_the_command_line_written_to_the_log_hides_a_secret_argument(self):
        code, text = self.run_logged("replay.build.log", False, argument="--variable=PASSWORD:" + VALUE)
        self.assertNotIn(VALUE, text)
        self.assertIn("--variable=PASSWORD:", text)

    def test_a_runner_of_the_callers_is_used(self):
        seen = []
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "x.log"

            def runner(command, handle, timeout, env=None, cwd=None):
                seen.append(timeout)
                handle.write(f"out {VALUE}" + chr(10))
                return 3

            code = build_common.run_logged(log, ["tool"], 9, runner=runner)
            text = log.read_text(encoding="utf-8")
        self.assertEqual((code, seen), (3, [9]))
        self.assertNotIn(VALUE, text)

    def test_the_crawl_log_line_hides_a_secret(self):
        import crawl_common
        with tempfile.TemporaryDirectory() as folder:
            saved = crawl_common.RUN.log_file
            crawl_common.RUN.log_file = str(Path(folder) / "crawl.log")
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    crawl_common.log(f"typed {VALUE} into the field")
            finally:
                crawl_common.RUN.log_file = saved
            text = (Path(folder) / "crawl.log").read_text(encoding="utf-8")
        self.assertNotIn(VALUE, text)
        self.assertIn("typed", text)

    def test_a_short_or_common_value_does_not_hide_ordinary_text(self):
        secret_values.remember("pin", "12")
        secret_values.remember("code", "ab")
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "stage.log"
            build_common.run_logged(log, [sys.executable, "-c",
                                          "print('step 12 of 120 on the stable table; typed 12 or 1234')"])
            text = log.read_text(encoding="utf-8")
        self.assertIn("step 12 of 120", text)           # a 2-character value is not cut out of numbers
        self.assertIn("stable table", text)         # nor a 2-letter one out of words

    def test_a_log_is_cleaned_also_when_the_runner_raises(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "x.log"
            log.write_text("earlier" + chr(10), encoding="utf-8")

            def runner(command, handle, timeout, env=None, cwd=None):
                handle.write(f"partial {VALUE}" + chr(10))
                handle.flush()
                raise RuntimeError("the runner broke")

            with self.assertRaises(RuntimeError):
                build_common.run_logged(log, ["tool"], runner=runner)
            text = log.read_text(encoding="utf-8")
        self.assertNotIn(VALUE, text)
        self.assertIn("partial", text)
        self.assertIn("earlier", text)

    def test_no_code_writes_a_command_s_output_to_a_file_except_through_run_logged(self):
        """A writer added later that runs a process into a file of its own is found here, in the pipeline and in the
        portal's job runner. Allowed by name (file:function)."""
        found = []
        skipped = {"scan_page", "node_modules", "tests", "__pycache__"}      # scan_page: a protected copy
        for folder in (Path(_SRC), Path(_SRC).parent / "intelligence" / "qeip", Path(_SRC).parent / "intelligence" / "e2e"):
            for path in sorted(folder.rglob("*.py")):
                if not skipped & set(path.relative_to(folder).parts):
                    found += output_writers(path.read_text(encoding="utf-8"), path.name)
        self.assertEqual([f for f in found if f not in ALLOWED_OUTPUT_WRITERS], [])

    def test_the_scan_catches_each_form_of_writer(self):
        forms = {
            "a bare call": "def f(log):" + chr(10) + "    run_process(['x'], log)",
            "a module call": "def f(log):" + chr(10) + "    build_common.run_process(['x'], log)",
            "a method call": "def f(self, log):" + chr(10) + "    self.run_process(['x'], log)",
            "stdout to a handle": "def f(h):" + chr(10) + "    subprocess.Popen(['x'], stdout=h)",
            "stdout to a file": "def f():" + chr(10) + "    subprocess.run(['x'], stdout=open('a.log', 'w'))",
            "stdout to fh": "def f(fh):" + chr(10) + "    subprocess.call(['x'], stdout=fh, stderr=subprocess.STDOUT)",
            "stderr to a file": "def f(out):" + chr(10) + "    subprocess.run(['x'], stderr=out)",
        }
        for name, source in forms.items():
            self.assertEqual(len(output_writers(source, "sample.py")), 1, name)
        fine = ("def f():" + chr(10) + "    subprocess.Popen(['x'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)"
                + chr(10) + "    subprocess.run(['x'], stdout=subprocess.DEVNULL, stderr=None)")
        self.assertEqual(output_writers(fine, "sample.py"), [])
        inside = "def run_logged(log):" + chr(10) + "    run_process(['x'], log)"
        self.assertEqual(output_writers(inside, "build_common.py"), [])


def output_writers(source, filename):
    """The places (file:function) of a source that run a process into something other than a pipe: any call of
    run_process outside run_logged, and any stdout= / stderr= other than PIPE, DEVNULL, STDOUT or None."""
    import ast
    found = []

    def visit(node, function):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.Call):
            callee = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            bad = callee == "run_process" and function != "run_logged"
            for keyword in node.keywords:
                value = keyword.value
                allowed = (isinstance(value, ast.Attribute) and value.attr in ("PIPE", "DEVNULL", "STDOUT")) or (
                    isinstance(value, ast.Constant) and value.value is None)
                bad = bad or (keyword.arg in ("stdout", "stderr") and not allowed)
            if bad:
                found.append(f"{filename}:{function}")
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(ast.parse(source), "<module>")
    return found


# build_common.run_process is the one runner run_logged hands the log to.
ALLOWED_OUTPUT_WRITERS = {"build_common.py:run_process"}


class TheStageLogHidesWhatTheReportHides(unittest.TestCase):
    """NEW-319: a stage log is cleaned with the build report's one value set (secret_values.redact_report): the
    test case's secret data, the QE_SECRET_* values and the credentials' values; before the stage goes on, so the
    failed attempt's copy of the logs is clean; a number secret never cut out of a timestamp or an id."""

    TYPED = "Hunter2-Pass-k9"

    def setUp(self):
        self.saved = (dict(secret_values.SECRETS), set(secret_values.PROMPT_VALUES))
        secret_values.SECRETS.clear()
        secret_values.PROMPT_VALUES.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name) / "out"
        self.logs = self.out / "logs"
        self.logs.mkdir(parents=True)
        # Nothing of the machine's own environment: only the QE_SECRET_* a test sets.
        self.env = mock.patch.dict(os.environ, {k: v for k, v in os.environ.items()
                                                         if not k.startswith("QE_SECRET_")}, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        secret_values.SECRETS.clear()
        secret_values.SECRETS.update(self.saved[0])
        secret_values.PROMPT_VALUES.clear()
        secret_values.PROMPT_VALUES.update(self.saved[1])
        self._tmp.cleanup()

    def stage(self, code, test_case=None, stage="run"):
        """A stage command (python -c code) run as the build runs it; the stage log's text."""
        context = {"logs": self.logs, "report": {"stages": {}}, "test_case": test_case}
        with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(build_common.StageError):
            build_common.run_command(context, stage, [sys.executable, "-c", code], quiet=True)
        return (self.logs / f"{stage}.log").read_text(encoding="utf-8")

    @staticmethod
    def case(**data):
        return {"name": "t", "data": [data], "steps": [{"step": 1, "description": "Open the sign-in page"}]}

    def everything_written(self):
        return "".join(p.read_text(encoding="utf-8", errors="replace") for p in self.out.rglob("*") if p.is_file())

    def test_a_secret_data_column_of_the_test_case(self):
        text = self.stage(f"print('typed {self.TYPED} into the field')", self.case(Password=self.TYPED))
        self.assertNotIn(self.TYPED, text)
        self.assertIn("typed " + secret_values.MASK + " into the field", text)

    def test_a_secret_environment_value(self):
        os.environ["QE_SECRET_LOGIN_PASSWORD"] = self.TYPED
        text = self.stage(f"print('Expected: {self.TYPED}')")
        self.assertNotIn(self.TYPED, text)
        self.assertIn("Expected:", text)

    def test_a_secret_from_the_credentials_file(self):
        credentials = Path(self._tmp.name) / "app.secrets.json"
        credentials.write_text('{"login": {"password": "%s"}}' % self.TYPED, encoding="utf-8")
        secret_values.load_config({"credentials_file": str(credentials)})
        text = self.stage(f"print('typed {self.TYPED}')")
        self.assertNotIn(self.TYPED, text)

    def test_the_failed_attempts_copy_and_every_file_of_the_build(self):
        import build_report
        self.stage(f"print('typed {self.TYPED}'); raise SystemExit(1)", self.case(password=self.TYPED), stage="plan")
        build_report.keep_failed_attempt(self.out, {"stages": {}})
        copy = self.out / build_report.FAILED_DIR / "logs" / "plan.log"
        self.assertTrue(copy.is_file())
        self.assertIn("typed", copy.read_text(encoding="utf-8"))
        self.assertNotIn(self.TYPED, self.everything_written(), "no raw log, spare or copy is left")

    def test_a_secret_split_over_two_writes_of_the_log(self):
        half = len(self.TYPED) // 2
        code = (f"import sys, time; sys.stdout.write('typed {self.TYPED[:half]}'); sys.stdout.flush(); "
                f"time.sleep(0.2); sys.stdout.write('{self.TYPED[half:]} done' + chr(10))")
        text = self.stage(code, self.case(Password=self.TYPED))
        self.assertNotIn(self.TYPED, text)
        self.assertIn("typed " + secret_values.MASK + " done", text)

    def test_an_empty_secret_list_leaves_the_log_as_written(self):
        line = "2026-12-11 10:04:48.4821 step 1 of 12 ok id=48213"
        text = self.stage(f"print({line!r})", self.case(City="Springfield"))
        self.assertIn(line, text)
        self.assertEqual(sorted(p.name for p in self.logs.iterdir()), ["run.log"], "no spare file is left")

    def test_a_number_secret_is_hidden_alone_never_inside_a_timestamp_or_an_id(self):
        line = "2026-12-11 10:04:48.48210 build 20264821: PIN 4821 entered; code '739'; line 7390"
        text = self.stage(f"print({line!r})", self.case(PIN="4821", passcode="739"))
        self.assertIn("2026-12-11 10:04:48.48210 build 20264821:", text, "the timestamp and the id are whole")
        self.assertIn("PIN " + secret_values.MASK + " entered", text)
        self.assertIn("code '" + secret_values.MASK + "'", text, "a short secret: hidden where quoted")
        self.assertIn("line 7390", text)

    def test_the_report_and_the_log_hide_the_same_values(self):
        case = self.case(Password=self.TYPED)
        os.environ["QE_SECRET_TOKEN"] = "tok-5512-abcd"
        text = self.stage(f"print('a {self.TYPED} b tok-5512-abcd c')", case)
        report = secret_values.redact_report({"error": f"a {self.TYPED} b tok-5512-abcd c"}, case)
        self.assertEqual(text.splitlines()[-1], report["error"])


if __name__ == "__main__":
    unittest.main()
