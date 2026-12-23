"""
The Scenario Builder's security and safety rules (review findings SEC-03, 08, 10, 11, 12, 17, 25, 26, BUG-42):
run options that load code are refused, a step's files stay in its framework, secret columns follow one rule
(also in the report library and the page), the copies kept in Results hide secrets, people without the test-data
permission see secrets hidden, Data flow's Set does not overwrite rows that differ, column names never become
formulas, the .access folder is kept out of git, results open sandboxed, and another site's page cannot write.

Run (from agent/intelligence/tests):
    ..\\..\\..\\.venv\\Scripts\\python.exe -m unittest test_e2e_security
"""

import json
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import helpers
import test_e2e_engine  # noqa: F401  (sets E2E_PROJECT before the e2e package is first imported)
import e2e.config  # noqa: E402
from e2e import datasheet, options, secret_columns
from e2e.planner import StepPlan, inside
from e2e.runner import mask_step_files
from e2e.server import download, sees_secrets
from qeip.web import ApiError, check_request_origin
from qeip import auth as auth_mod

UI = Path(__file__).resolve().parents[1] / "ui" / "js" / "views" / "e2e" / "shared.js"


class RunOptions(unittest.TestCase):
    def test_choosing_options_are_taken(self):
        self.assertEqual(options.run_options("-i smoke --exclude slow -v HEADLESS:False --dryrun -LDEBUG --test=A"),
                         ["-i", "smoke", "--exclude", "slow", "-v", "HEADLESS:False", "--dryrun", "-LDEBUG", "--test=A"])
        self.assertEqual(options.run_options(""), [])

    def test_options_that_load_code_or_move_output_are_refused(self):
        for text in ("--listener evil.py", "--pythonpath C:/x", "--prerunmodifier m.py", "--variablefile v.py",
                     "--outputdir C:/elsewhere", "--output x.xml", "-A args.txt", "--argumentfile a.txt",
                     "other_suite.robot", "-i smoke ../../other.robot", "--parser p.py"):
            with self.assertRaises(ValueError, msg=text):
                options.run_options(text)

    def test_a_value_is_needed(self):
        with self.assertRaises(ValueError):
            options.run_options("-i")


class SecretColumns(unittest.TestCase):
    SECRETS = ["Password", "user_password", "loginPassword", "Client Secret", "AccessToken", "API Key", "api-key",
               "PIN", "PinCode", "CVV", "Security Code", "CardNumber", "pwd", "Passcode"]
    PLAIN = ["Passenger Name", "Passport Number", "Bypass Code", "Username", "Spinner", "Pinned", "Compass", "Tokyo"]

    def test_whole_words_only(self):
        for name in self.SECRETS:
            self.assertTrue(secret_columns.is_secret(name), name)
        for name in self.PLAIN:
            self.assertFalse(secret_columns.is_secret(name), name)
        self.assertEqual(secret_columns.masked("Password", "x"), "***")
        self.assertEqual(secret_columns.masked("Password", ""), "")
        self.assertEqual(secret_columns.masked("Passenger Name", "Ann"), "Ann")

    def test_the_report_library_and_the_page_keep_the_same_rule(self):
        import sys
        sys.path.insert(0, str(Path(secret_columns.__file__).parent / "robot"))
        import ExecutionReport
        self.assertEqual(ExecutionReport.SECRET.pattern, secret_columns.SECRET_WORDS.pattern)
        for name in self.SECRETS + self.PLAIN:
            self.assertEqual(ExecutionReport.secret_column(name), secret_columns.is_secret(name), name)
        js = UI.read_text(encoding="utf-8")
        found = re.search(r"const SECRET_WORDS = /(.+)/;", js)
        self.assertIsNotNone(found)
        self.assertEqual(found.group(1), secret_columns.SECRET_WORDS.pattern)
        self.assertIn('.replace(/([a-z0-9])([A-Z])/g, "$1 $2")', js)
        self.assertIn('.replace(/[^A-Za-z0-9]+/g, " ").trim().toLowerCase()', js)
        self.assertNotIn("pass(word)?", js, "no older copy of the rule is left on the page")


class StepFiles(unittest.TestCase):
    def test_a_step_runs_only_files_of_its_own_framework(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Web-Framework"
            (root / "Tests").mkdir(parents=True)
            fw = SimpleNamespace(root=root, name="Web")
            plan = StepPlan(step=None, framework=fw, kind="test")
            self.assertEqual(inside(fw, "Tests/a.robot", plan, "test suite"), (root / "Tests" / "a.robot").resolve())
            self.assertEqual(plan.errors, [])
            for name in ("../Other/b.robot", str(Path(tmp) / "elsewhere.robot"), "Tests/../../x.robot"):
                plan = StepPlan(step=None, framework=fw, kind="test")
                self.assertIsNone(inside(fw, name, plan, "test suite"), name)
                self.assertIn("outside the framework folder", plan.errors[0])

    def test_the_copies_kept_in_results_hide_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            step = Path(tmp) / "01-login"
            helpers.write(step / "variables.json", {"ENV": "qa", "Login Password": "hunter22"})
            (step / "outputs.jsonl").write_text(
                json.dumps({"column": "Order", "value": "A1"}) + "\n" + json.dumps({"column": "Token", "value": "t0k"})
                + "\n", encoding="utf-8")
            datasheet.write_sheet(step / "Data" / "login.json", [{"User": "ann", "Password": "hunter22"}])
            datasheet.write_sheet(step / "Data" / "login.xlsx", [{"User": "ann", "Password": "hunter22"}])
            mask_step_files(step)
            everything = "".join(p.read_text(encoding="utf-8") for p in step.rglob("*.json*"))
            self.assertNotIn("hunter22", everything)
            self.assertNotIn("t0k", everything)
            self.assertIn("A1", everything)
            self.assertIn("qa", everything)
            self.assertEqual(datasheet.read_rows(step / "Data" / "login.xlsx"), [{"User": "ann", "Password": "***"}])


class Sheets(unittest.TestCase):
    def test_column_names_never_become_formulas(self):
        import openpyxl
        with tempfile.TemporaryDirectory() as tmp:
            target = datasheet.write_sheet(Path(tmp) / "d.xlsx", [{"=1+1": "=2+2", "B": "x"}])
            sheet = openpyxl.load_workbook(target)[datasheet.SHEET]
            self.assertEqual([c.data_type for c in sheet[1]], ["s", "s"])
            self.assertEqual(sheet["A2"].data_type, "s")

    def test_secrets_hidden_from_a_person_without_the_test_data_permission(self):
        self.assertTrue(sees_secrets(SimpleNamespace(user=None)), "sign-in off: as before")
        self.assertTrue(sees_secrets(SimpleNamespace(user={"perms": ["asb.view", "asb.testdata"]})))
        self.assertTrue(sees_secrets(SimpleNamespace(user={"perms": [], "platform_admin": True})))
        self.assertFalse(sees_secrets(SimpleNamespace(user={"perms": ["asb.view", "asb.run"]})))


class SecretsInTheEditor(unittest.TestCase):
    """SCN-C: no example for a secret column, a view-only person gets no first-row value, a reference stays."""

    def test_the_data_defaults_hold_no_value_of_a_secret_column(self):
        from unittest import mock
        from e2e import server
        scenario_rows = [{"Login Password": "hunter22", "Card Number": "4111111111111111", "CVV": "123",
                          "Gift Card Number": "777", "PIN": "9999", "City": "Oslo"}]
        with (tempfile.TemporaryDirectory() as tmp,
              mock.patch("e2e.server.settings.load_scenario"),
              mock.patch("e2e.runner.data_needs", return_value=(None, scenario_rows, {})),
              mock.patch.object(server.Studio, "config", return_value={}),
              mock.patch.object(server.Studio, "frameworks", return_value={}),
              mock.patch("e2e.server.scenario_path", return_value=Path(tmp) / "S.json")):
            for reveal in (True, False):        # whoever looks: the editor, a view-only person
                answer = server.Studio().test_data("S", reveal)
                self.assertEqual(answer["defaults"], {"City": "Oslo"}, reveal)
                for value in ("hunter22", "4111111111111111", "777", "9999"):
                    self.assertNotIn(value, json.dumps(answer), reveal)

    def test_a_reference_is_no_value_but_a_typed_secret_is_hidden(self):
        self.assertEqual(secret_columns.masked("Password", "{{secret:Portal Password}}"), "{{secret:Portal Password}}")
        self.assertEqual(secret_columns.masked("Password", "hunter22"), secret_columns.MASK)
        self.assertEqual(secret_columns.masked("Password", "{{x}} and hunter22"), secret_columns.MASK)
        self.assertEqual(secret_columns.masked("Gift Card Number", "123"), secret_columns.MASK)

    def test_what_the_data_flow_shows_hides_a_secret_argument_and_variable(self):
        from e2e import workbook
        for name, value in (("Card Number", "4111111111111111"), ("Security Code", "987")):
            self.assertEqual(str(workbook.masked(name, value)), secret_columns.MASK)


class RunLogsHideSecrets(unittest.TestCase):
    """RES-A: after a step and after the run, the values it was given as secrets are gone from the log, the output
    and the report the run wrote (the people who open Results never see them)."""

    def fake_plan(self):
        return SimpleNamespace(
            sheet={"Login Password": "hunter22xx", "City": "Oslo", "Card Number": "4111111111111111"},
            variables={"Gift Card PIN": "98765432", "Region": "north"},
            secret_variables={"api": "tok-from-env-1", "other": "<secret>"},
            usage=SimpleNamespace(secrets=["Portal Password"]),
            framework=SimpleNamespace(secret=lambda name: "fw-secret-77" if name == "Portal Password" else None))

    def test_a_steps_and_a_runs_text_files_lose_the_secret_values(self):
        from e2e.runner import Runner
        said = []
        me = SimpleNamespace(say=said.append)
        with tempfile.TemporaryDirectory() as tmp:
            step = Path(tmp) / "step1"
            step.mkdir()
            files = {
                "log.html": "Fill Text  #pw  hunter22xx / 4111111111111111 / 98765432 in Oslo (north)",
                "step1/output.xml": '<arg>hunter22xx</arg><arg>tok-from-env-1</arg><arg>fw-secret-77</arg>',
            }
            for name, text in files.items():
                (Path(tmp) / name).write_text(text, encoding="utf-8")
            Runner.hide_secrets(me, step, self.fake_plan())          # a step: its own folder
            self.assertNotIn("hunter22xx", (step / "output.xml").read_text(encoding="utf-8"))
            self.assertIn("hunter22xx", (Path(tmp) / "log.html").read_text(encoding="utf-8"), "outside the step")
            Runner.hide_secrets(me, Path(tmp))                        # the run: what the steps made known
            text = "".join(p.read_text(encoding="utf-8") for p in Path(tmp).rglob("*.*"))
            for value in ("hunter22xx", "4111111111111111", "98765432", "tok-from-env-1", "fw-secret-77"):
                self.assertNotIn(value, text)
            for plain in ("Oslo", "north", "Fill Text"):
                self.assertIn(plain, text)
            self.assertEqual(said, [])

    def test_a_failure_to_hide_is_said_never_raised(self):
        from unittest import mock
        from e2e.runner import Runner
        said = []
        with mock.patch.object(secret_columns, "shared", side_effect=OSError("disk")):
            self.assertEqual(Runner.hide_secrets(SimpleNamespace(say=said.append), "x"), [])
        self.assertTrue(said and "could not hide" in said[0])

    def test_the_portal_hides_a_framework_runs_log_html_too(self):
        from qeip.playwright_results import mask_result_files
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "log.html").write_text("<td>Fill Text  #pw  Tr0ub4dor&amp;3</td>", encoding="utf-8")
            (Path(tmp) / "results.json").write_text('{"m": "Tr0ub4dor&3"}', encoding="utf-8")
            (Path(tmp) / "browser").mkdir()     # a framework's own log in a folder below (Robot Browser's)
            (Path(tmp) / "browser" / "playwright-log.txt").write_text("fill Tr0ub4dor&3", encoding="utf-8")
            self.assertEqual(sorted(mask_result_files(tmp, ["Tr0ub4dor&3", "true"])),
                             ["browser/playwright-log.txt", "log.html", "results.json"])
            self.assertNotIn("Tr0ub4dor", "".join(p.read_text(encoding="utf-8") for p in Path(tmp).rglob("*") if p.is_file()))


class Server(unittest.TestCase):
    """The Scenario Builder edition (VALIQE's server, qeip/editions.py): headers, sandboxed results, refused writes
    from another site, Set on rows."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        work = Path(self._tmp.name)
        helpers.write(work / "Web-Framework" / "Tests" / "a.robot", "*** Test Cases ***\nA\n    No Operation\n")
        self.folder = work / "E2E"
        helpers.write(self.folder / "frameworks.json", {"frameworks": {"Web": {"path": "../Web-Framework"}}})
        helpers.write(self.folder / "Scenarios" / "Flow.json", {"name": "Flow", "steps": []})
        helpers.write(self.folder / "Results" / "Flow-20261109-101010" / "log.html", "<html>log</html>")
        helpers.write(self.folder / "config.json", {"TEST_DATA_FORMAT": "json"})
        self._was = e2e.config.PROJECT
        e2e.config.use_project(self.folder)
        self._sleep = auth_mod.time.sleep
        auth_mod.time.sleep = lambda s: None
        self.builder = helpers.BuilderEdition(self.folder)
        self.server = self.builder.server
        self.host = f"127.0.0.1:{self.server.server_address[1]}"
        self.base = f"http://{self.host}"

    def tearDown(self):
        auth_mod.time.sleep = self._sleep
        self.builder.close()
        e2e.config.use_project(self._was)
        self._tmp.cleanup()

    def call(self, path, method="GET", body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        sent = {"Content-Type": "application/json"} if data else {}
        sent.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=sent)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read(), exc.headers

    def test_scn_c_typed_secrets_are_hidden_from_who_may_not_see_them_from_the_audit_and_the_data_flow(self):
        """SCN-C: a keyword step's secret argument (by the name the keyword declares), a secret variable and a secret
        data value typed into a scenario are hidden from a person who may not see secrets; saving that hidden copy
        keeps the stored values; the audit of a save keeps none of them; the data flow shows them hidden."""
        from e2e import server, workbook
        from qeip import audit_feed
        mask = secret_columns.MASK
        helpers.write(Path(self._tmp.name) / "Web-Framework" / "Resources" / "Login.resource",
                      "*** Keywords ***\nSign In\n    [Arguments]    ${user}    ${password}\n    No Operation\n")
        helpers.write(self.folder / "Scenarios" / "Flow.json", {"name": "Flow", "steps": [
            {"id": "s1", "framework": "Web", "keyword": "Sign In", "args": ["bob", "hunter22xx"],
             "variables": {"Gift Card PIN": "98765432"}, "data": {"Card Number": "4111111111111111"}}]})
        studio = server.Studio()
        shown = studio.get("Flow", reveal=False)
        item = shown["items"][0]
        self.assertEqual((item["args"], item["variables"], item["data"]),
                         (["bob", mask], {"Gift Card PIN": mask}, {"Card Number": mask}))
        self.assertEqual(studio.get("Flow")["items"][0]["args"], ["bob", "hunter22xx"], "who may see them, sees them")
        studio.save("Flow", {"scenario": shown, "updated": shown["updated"]})     # the hidden copy saved as it is
        stored = (self.folder / "Scenarios" / "Flow.json").read_text(encoding="utf-8")
        for value in ("hunter22xx", "98765432", "4111111111111111"):
            self.assertIn(value, stored, "hiding never overwrites a stored secret")
        self.assertNotIn(mask, stored)
        # a save through the server is audited with the secrets hidden (the audit is a log)
        full = studio.get("Flow")
        status, body, _ = self.call("/api/e2e/scenarios/Flow", "PUT", {"scenario": full, "updated": full["updated"]},
                                    headers={"X-Requested-With": "fetch"})
        self.assertEqual(status, 200, body)
        audited = json.dumps(audit_feed.feed(self.builder.platform.store, limit=50)["rows"])
        self.assertIn("scenario_", audited)
        for value in ("hunter22xx", "98765432", "4111111111111111"):
            self.assertNotIn(value, audited)
        # the data flow names the argument and shows it hidden
        content = json.loads(stored)
        fields, rows, _ = workbook.scenario_to_builder(content)
        for n, row in enumerate(rows, 1):
            row.setdefault("_row", n)
        needs = workbook.state_of(fields, rows, e2e.config.load_frameworks(self.folder / "frameworks.json"),
                                  e2e.config.settings())["Needs"][1]
        now = {n["Item"]: n["Now"] for n in needs if n["Step ID"] == "s1"}
        self.assertEqual((now.get("password"), now.get("user")), (mask, "bob"), now)

    def test_every_response_carries_the_security_headers(self):
        status, _, headers = self.call("/api/e2e/scenarios")
        self.assertEqual(status, 200)
        self.assertEqual((headers["X-Content-Type-Options"], headers["X-Frame-Options"], headers["Referrer-Policy"]),
                         ("nosniff", "SAMEORIGIN", "same-origin"))

    def test_a_result_page_opens_sandboxed(self):
        status, _, headers = self.call("/api/e2e/results/Flow-20261109-101010/log.html")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Security-Policy"], "sandbox allow-scripts allow-popups")

    def test_the_access_folder_is_kept_out_of_git(self):
        self.assertEqual((self.folder / ".access" / ".gitignore").read_text(encoding="utf-8"), "*\n")

    def test_a_write_from_another_site_is_refused(self):
        status, body, _ = self.call("/api/e2e/scenarios/Flow/copy", "POST", headers={"Origin": "https://evil.example.com",
                                                                                "X-Requested-With": "fetch"})
        self.assertEqual(status, 403, body)
        status, body, _ = self.call("/api/e2e/scenarios/Flow/copy", "POST")          # a plain form or link: no header
        self.assertEqual(status, 403, body)
        self.assertEqual(self.call("/api/e2e/scenarios/Flow/copy", "POST", headers={"Origin": self.base,
                                                                                 "X-Requested-With": "fetch"})[0], 200)
        self.assertEqual(self.call("/api/e2e/scenarios/Flow/copy", "POST", headers={"X-Requested-With": "fetch"})[0], 200)

    def test_write_refusal_rules(self):
        """VALIQE's one rule for both editions (qeip/web.py check_request_origin)."""
        def refused(method, headers, bearer_ok=None):
            try:
                check_request_origin(method, headers, bearer_ok)
            except ApiError as exc:
                return exc.status
            return None
        same = {"Host": "127.0.0.1:1", "Origin": "http://127.0.0.1:1", "Content-Type": "application/json"}
        self.assertIsNone(refused("POST", same))
        self.assertIsNone(refused("GET", {"Origin": "https://x"}))
        self.assertEqual(refused("POST", {**same, "Origin": "null"}), 403)
        self.assertEqual(refused("DELETE", {"Host": "127.0.0.1:1"}), 403)
        self.assertIsNone(refused("DELETE", {"Host": "127.0.0.1:1", "X-Requested-With": "fetch"}))
        # an Authorization header is no mark by itself (SEC-55): only a valid token on a route that takes one
        bearer = {"Host": "127.0.0.1:1", "Authorization": "Bearer t"}
        self.assertEqual(refused("DELETE", bearer), 403)
        self.assertEqual(refused("DELETE", bearer, lambda: False), 403)
        self.assertIsNone(refused("DELETE", bearer, lambda: True))

    def test_a_token_call_naming_another_site_is_refused_with_sign_in_off_too(self):
        """SEC-64: a bearer token and no cookie skips only the JSON/mark check, never the Origin check."""
        def refused(headers, **kw):
            try:
                check_request_origin("POST", headers, None, token_call=True, **kw)
            except ApiError as exc:
                return exc.status
            return None
        base = {"Host": "127.0.0.1:1", "Authorization": "Bearer t"}
        self.assertIsNone(refused(base), "a pipeline names no site")
        self.assertIsNone(refused({**base, "Origin": "http://127.0.0.1:1"}), "its own page")
        self.assertEqual(refused({**base, "Origin": "https://evil.example"}), 403)
        self.assertEqual(refused({**base, "Origin": "null"}), 403)
        self.assertEqual(refused({**base, "Origin": "http://127.0.0.1:2"}), 403, "same host, other port")
        self.assertEqual(refused({"Origin": "https://evil.example", "Host": "127.0.0.1:1"}), 403,
                         "a route that takes only a token, no header")

    def test_a_malformed_origin_or_referer_is_refused_with_403_not_a_crash(self):
        """NEW-40: urlparse raises ValueError on 'http://[bad'; every way in (Origin, Referer, token call) gives 403."""
        def refused(headers, **kw):
            try:
                check_request_origin("POST", headers, None, **kw)
            except ApiError as exc:
                return exc.status
            return None
        base = {"Host": "127.0.0.1:1", "Content-Type": "application/json"}
        self.assertIsNone(refused({"Origin": "http://[::1]:8765", "Host": "[::1]:8765", "Content-Type": "application/json"}),
                          "a valid IPv6 origin is allowed")
        self.assertEqual(refused({"Origin": "http://[::1]:8765", "Host": "127.0.0.1:1", "Content-Type": "application/json"}), 403)
        for bad in ("http://[bad", "http://[::1"):
            self.assertEqual(refused({**base, "Origin": bad}), 403, bad)
            self.assertEqual(refused({**base, "Referer": bad}), 403, bad)
            self.assertEqual(refused({**base, "Origin": bad}, token_call=True), 403, bad)
            self.assertEqual(refused({**base, "Referer": bad}, token_call=True), 403, bad)

    def test_run_options_that_load_code_are_refused_before_anything_starts(self):
        status, body, _ = self.call("/api/e2e/scenarios/Flow/run", "POST", {"options": "--listener evil.py"})
        self.assertEqual(status, 400, body)
        self.assertIn("--listener", json.loads(body)["error"])
        self.assertEqual(self.builder.platform.store.list_jobs(kind="e2e"), [], "no run started")

    def test_set_does_not_overwrite_rows_that_differ(self):
        sheet = self.folder / "Test Data" / "Flow.json"
        datasheet.write_sheet(sheet, [{"Customer": "A", "N": "1"}, {"Customer": "B", "N": "2"},
                                     {"Customer": "", "N": "3"}])
        status, body, _ = self.call("/api/e2e/scenarios/Flow/testdata/set", "POST", {"column": "Customer", "value": "C"})
        self.assertEqual(status, 409, body)
        self.assertEqual(json.loads(body)["detail"]["changing"], 2)
        self.assertEqual([r["Customer"] or "" for r in datasheet.read_rows(sheet)], ["A", "B", ""], "nothing written")
        status, body, _ = self.call("/api/e2e/scenarios/Flow/testdata/set", "POST",
                                    {"column": "Customer", "value": "C", "all_rows": True})
        self.assertEqual(status, 200, body)
        self.assertEqual([r["Customer"] for r in datasheet.read_rows(sheet)], ["C", "C", "C"])
        # one value in every row (or empty rows): set without asking
        self.assertEqual(self.call("/api/e2e/scenarios/Flow/testdata/set", "POST", {"column": "Customer", "value": "D"})[0], 200)

    def test_a_downloaded_sheet_hides_secrets_when_asked(self):
        sheet = self.folder / "Test Data" / "Flow.json"
        datasheet.write_sheet(sheet, [{"User": "ann", "Password": "hunter22"}])
        self.assertIn(b"hunter22", download("Flow.json").body)
        hidden = download("Flow.json", reveal=False).body
        self.assertNotIn(b"hunter22", hidden)
        self.assertIn(b"ann", hidden)


class PortalResults(unittest.TestCase):
    def test_the_portal_serves_scenario_results_sandboxed(self):
        from qeip.e2e_bridge import E2EBuilder
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            helpers.write(folder / "Results" / "R" / "log.html", "<html>log</html>")
            helpers.write(folder / "Results" / "R" / "run.json", {"rows": []})
            builder = E2EBuilder.__new__(E2EBuilder)
            builder.project = lambda: folder
            builder.store = SimpleNamespace(list_jobs=lambda **kw: [])     # no portal job: the folder's own run
            page = builder.result_file("R/log.html")
            self.assertEqual(page.headers["Content-Security-Policy"], "sandbox allow-scripts allow-popups")
            self.assertEqual(page.headers["X-Content-Type-Options"], "nosniff")
            self.assertNotIn("Content-Security-Policy", builder.result_file("R/run.json").headers)


if __name__ == "__main__":
    unittest.main()
