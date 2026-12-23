r"""
Tests for the API test generation: the support library (api_support.py), the
case format and its checks (api_cases.py), layer 2 (api_test_generator.py: the
generated Robot, pytest, Playwright and Playwright Test files run against a
local fake API) and layer 1 (api_requirements.py, the model replaced by
canned answers).

Run with:
    .venv\Scripts\python.exe -m unittest agent.tests.test_api_tests -v
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_SRC, "script_support", "api"))

import api_cases  # noqa: E402
import api_requirements  # noqa: E402
import api_test_generator  # noqa: E402
from api_support import MISSING, ApiError, ApiSession, Response, problems_of, read_path  # noqa: E402

PYTHON = sys.executable
TS_RUNTIME = Path(_SRC).parent / "output" / "ts_runtime"


# ============================================================
# A fake API: sign in, orders (list, create, poll), a masked customer
# ============================================================

class FakeApi(BaseHTTPRequestHandler):
    polls = {}

    def log_message(self, *args):
        pass

    def _answer(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}") if length else {}

    def _signed_in(self):
        return self.headers.get("Authorization", "").startswith("Bearer tok-")

    def do_POST(self):
        body = self._body()
        if self.path == "/api/v1/auth/login":
            if body.get("password") == "pw":
                return self._answer(200, {"accessToken": f"tok-{body.get('username')}"})
            return self._answer(401, {"error": {"code": "INVALID_CREDENTIALS"}})
        if self.path == "/api/v1/orders":
            if not self._signed_in():
                return self._answer(401, {"error": {"code": "UNAUTHENTICATED"}})
            if not self.headers.get("Idempotency-Key"):
                return self._answer(400, {"error": {"code": "IDEMPOTENCY_KEY_REQUIRED"}})
            if float(body.get("amount") or 0) <= 0:
                return self._answer(422, {"error": {"code": "INVALID_AMOUNT"}})
            order = "o-" + self.headers["Idempotency-Key"][:8]
            FakeApi.polls[order] = 0
            return self._answer(202, {"orderId": order, "status": "PENDING"})
        self._answer(404, {"error": {"code": "NOT_FOUND"}})

    def do_GET(self):
        if self.path == "/api/v1/health":
            return self._answer(200, {"status": "UP"})
        if not self._signed_in():
            return self._answer(401, {"error": {"code": "UNAUTHENTICATED"}})
        if self.path == "/api/v1/orders":
            return self._answer(200, {"items": [{"id": "o1", "status": "OPEN", "total": "12.50"},
                                                {"id": "o2", "status": "SHIPPED", "total": "5"}]})
        if self.path.startswith("/api/v1/orders/"):
            order = self.path.rsplit("/", 1)[1]
            FakeApi.polls[order] = FakeApi.polls.get(order, 0) + 1
            return self._answer(200, {"orderId": order, "status": "DONE" if FakeApi.polls[order] >= 3 else "PENDING"})
        if self.path == "/api/v1/customers/me":
            return self._answer(200, {"name": "Ann", "taxId": "***-**-6789"})
        self._answer(404, {"error": {"code": "NOT_FOUND"}})


OPENAPI = {
    "openapi": "3.1.0",
    "paths": {
        "/api/v1/health": {"get": {"summary": "Health", "responses": {"200": {}}}},
        "/api/v1/auth/login": {"post": {
            "summary": "Sign in",
            "requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Login"}}}},
            "responses": {"200": {}, "401": {}}}},
        "/api/v1/orders": {
            "get": {"summary": "List orders", "responses": {"200": {}, "401": {}}},
            "post": {"summary": "Create an order",
                     "parameters": [{"name": "Idempotency-Key", "in": "header", "required": True}],
                     "requestBody": {"content": {"application/json": {"schema": {
                         "type": "object", "properties": {"amount": {}, "note": {}}, "required": ["amount"]}}}},
                     "responses": {"202": {}, "400": {}, "401": {}, "422": {}}}},
        "/api/v1/orders/{order_id}": {"get": {"summary": "One order", "responses": {"200": {}, "404": {}}}},
        "/api/v1/customers/me": {"get": {"summary": "My details", "responses": {"200": {}}}},
    },
    "components": {"schemas": {"Login": {"type": "object", "properties": {"username": {}, "password": {}},
                                         "required": ["username", "password"]}}},
}

LOGIN = {"step": 1, "description": "Sign in.",
         "request": {"method": "POST", "path": "/auth/login", "body": {"username": "{{user}}", "password": "{{password}}"}},
         "expect": {"status": 200, "body": {"accessToken": {"$exists": True}}}, "save": {"token": "accessToken"}}
AUTH = {"Authorization": "Bearer {{token}}"}

CASES = {
    "orders/Create_And_Poll.json": {
        "name": "API-01 An order is created and finishes", "objective": "Verify that an order is created and done.",
        "type": "API", "priority": "P1", "process": "Orders",
        "steps": [LOGIN,
                  {"step": 2, "description": "Create an order.",
                   "request": {"method": "POST", "path": "/orders", "headers": {**AUTH, "Idempotency-Key": "{{uuid:o}}"},
                               "body": {"amount": "12.50", "note": "two  spaces and ${dollar} \\ backslash"}},
                   "expect": {"status": [200, 202], "body": {"orderId": {"$regex": "^o-"}, "status": "PENDING"}},
                   "save": {"order": "orderId"}},
                  {"step": 3, "description": "Wait until it is done.",
                   "request": {"method": "GET", "path": "/orders/{{order}}", "headers": AUTH},
                   "poll": {"until": {"status": "DONE"}, "timeoutSeconds": 10, "intervalSeconds": 0.1},
                   "expect": {"status": 200, "body": {"orderId": "{{order}}"}}}],
        "expected_results": ["The order is DONE."]},
    "orders/List_Matchers.json": {
        "name": "API-02 The order list", "objective": "Verify the list.", "type": "API", "priority": "P2",
        "steps": [LOGIN,
                  {"step": 2, "description": "List orders.",
                   "request": {"method": "GET", "path": "/orders", "headers": AUTH},
                   "expect": {"status": 200, "body": {"items": {"$len": 2}, "items[?status=OPEN]": {"$count": 1},
                                                      "items[?id=o2].status": "SHIPPED", "items[0].total": {"$num": 12.5},
                                                      "items[1].total": {"$num": {"gt": 1, "lt": 10}},
                                                      "items[?status=LOST]": {"$count": 0},
                                                      "items[5]": {"$absent": True}}}}],
        "expected_results": ["Two orders."]},
    "orders/Rejected_Amounts.json": {
        "name": "API-03 Amounts that are refused", "objective": "Verify refused amounts.", "type": "API",
        "priority": "P1",
        "steps": [LOGIN,
                  {"step": 2, "description": "Create an order with the row's amount.",
                   "request": {"method": "POST", "path": "/orders", "headers": {**AUTH, "Idempotency-Key": "{{uuid:k}}"},
                               "body": {"amount": "{{Amount}}"}},
                   "expect": {"status": "{{Status}}", "body": {"error.code": "{{Code}}"}}}],
        "expected_results": ["Each row is refused."]},
    "customers/Masked.json": {
        "name": "API-04 The tax ID is masked", "objective": "Verify masking.", "type": "API", "priority": "P1",
        "steps": [LOGIN,
                  {"step": 2, "description": "Read my details.",
                   "request": {"method": "GET", "path": "/customers/me", "headers": AUTH},
                   "expect": {"status": 200, "body": {"taxId": {"$regex": "6789$"}}, "bodyExcludes": ["123-45-6789"]}}],
        "expected_results": ["Only the last four digits show."]},
}
ROWS = {"orders/Rejected_Amounts.data.json": {"Data": [{"Amount": "0", "Status": "422", "Code": "INVALID_AMOUNT"},
                                                     {"Amount": "-5", "Status": 422, "Code": "INVALID_AMOUNT"}]}}
FAILING = {"orders/Wrong_Status.json": {
    "name": "API-09 Wrong expectation", "objective": "Must fail.", "type": "API", "priority": "P3",
    "steps": [{"step": 1, "description": "Health.", "request": {"method": "GET", "path": "/health"},
               "expect": {"status": 201}}], "expected_results": ["Fails."]}}


def write_tree(root, files):
    for name, data in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")


class ServerMixin:
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}/api/v1"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def project(self, folder, cases=None, targets=None, **settings):
        folder = Path(folder)
        write_tree(folder / "cases", {**CASES, **ROWS, **(cases or {})})
        (folder / "environment.json").write_text(json.dumps({"baseUrl": self.base, "user": "ann", "password": "pw"}))
        (folder / "openapi.json").write_text(json.dumps(OPENAPI))
        return {**api_test_generator.DEFAULTS, "name": "fake", "cases_dir": str(folder / "cases"),
                "output_dir": str(folder / "out"), "environment": str(folder / "environment.json"),
                "openapi": str(folder / "openapi.json"), "targets": targets or list(api_test_generator.TARGETS),
                "timeout_s": 10, "poll_interval_s": 0.1,
                **settings}                             # writes are allowed unless a project turns them off (DEC-06)


# ============================================================
# api_support
# ============================================================

class SupportTests(unittest.TestCase):
    DATA = {"items": [{"id": "a", "status": "OPEN", "n": "4.50"}, {"id": "b", "status": "DONE", "ok": True}],
            "error": {"code": "X"}}

    def test_paths(self):
        self.assertEqual(read_path(self.DATA, "error.code"), "X")
        self.assertEqual(read_path(self.DATA, "items[1].id"), "b")
        self.assertEqual(read_path(self.DATA, "items[?status=DONE].id"), "b")
        self.assertEqual(read_path(self.DATA, "items[?ok=true].id"), "b")
        self.assertEqual(len(read_path(self.DATA, "items[?status=OPEN]")), 1)
        self.assertIs(read_path(self.DATA, "items[?status=LOST].id"), MISSING)
        self.assertIs(read_path(self.DATA, "items[9]"), MISSING)
        self.assertEqual(read_path([{"x": 1}], "[0].x"), 1)

    def test_matchers(self):
        self.assertEqual(problems_of("4.50", {"$num": 4.5}, "n"), [])
        self.assertTrue(problems_of("4.50", {"$num": {"gt": 5}}, "n"))
        self.assertEqual(problems_of([1, 2], {"$len": 2}, "l"), [])
        self.assertEqual(problems_of(MISSING, {"$absent": True}, "x"), [])
        self.assertTrue(problems_of(MISSING, {"$exists": True}, "x"))
        self.assertEqual(problems_of("TXN-1", {"$regex": "^TXN-"}, "r"), [])
        self.assertEqual(problems_of(True, "true", "b"), [])
        self.assertTrue(problems_of("1", "2", "v"))

    def test_values(self):
        api = ApiSession({"baseUrl": "http://h/api", "id": "{{inner}}", "inner": 7, "n": 3}, transport=object())
        self.assertEqual(api.resolve("{{id}}"), 7)                        # typed, and a value naming another
        self.assertEqual(api.resolve("/x/{{n}}/y"), "/x/3/y")
        self.assertEqual(api.resolve("{{uuid:a}}"), api.resolve("{{uuid:a}}"))
        self.assertNotEqual(api.resolve("{{uuid:a}}"), api.resolve("{{uuid:b}}"))
        self.assertEqual(api.url("/p"), "http://h/api/p")
        with self.assertRaisesRegex(ApiError, "no value"):
            api.resolve("{{nope}}")

    def test_expect_names_every_difference(self):
        api = ApiSession({"code": "422"}, transport=object())
        response = Response(400, json.dumps({"error": {"code": "BAD"}, "ssn": "123-45-6789"}))
        with self.assertRaises(ApiError) as caught:
            api.expect(response, status="{{code}}", body={"error.code": "OTHER"}, body_excludes=["123-45-6789"])
        message = str(caught.exception)
        for part in ("status: expected 422, got 400", "error.code: expected 'OTHER'", "must not"):
            self.assertIn(part, message)


# ============================================================
# api_cases
# ============================================================

class CaseCheckTests(unittest.TestCase):
    def setUp(self):
        self.openapi = api_cases.OpenApi(OPENAPI, "/api/v1")
        self.env = {"baseUrl": "http://x/api/v1", "user": "ann", "password": "pw"}

    def test_good_cases_have_no_errors(self):
        for name, case in CASES.items():
            case = dict(case, _rows=ROWS.get(name.replace(".json", ".data.json"), {}).get("Data", []))
            self.assertEqual(api_cases.errors(api_cases.check_case(case, self.env, self.openapi)), [], name)

    def test_errors(self):
        case = {"name": "x", "steps": [
            {"step": 1, "request": {"method": "GET", "path": "/orders/{{order}}"}, "expect": {"status": 200}},
            {"step": 2, "request": {"method": "DELETE", "path": "/orders"}, "expect": {"status": 204}},
            {"step": 3, "request": {"method": "GET", "path": "/nowhere"},
             "expect": {"status": "ok", "body": {"a": {"$bogus": 1}}}}]}
        found = [api_cases.describe(p) for p in api_cases.check_case(case, self.env, self.openapi)]
        text = "\n".join(found)
        self.assertIn("{{order}} is not in the environment", text)
        self.assertIn("NO_MATCH: the API has no DELETE /orders (this path has GET, POST)", text)
        self.assertIn("NO_MATCH: the API has no GET /nowhere", text)
        self.assertIn("unknown matcher $bogus", text)
        self.assertIn("expect.status 'ok'", text)

    def test_warnings(self):
        case = {"name": "x", "steps": [{"step": 1, "request": {"method": "POST", "path": "/orders", "body": {"zzz": 1}},
                                        "expect": {"status": 500}}]}
        found = api_cases.check_case(case, self.env, self.openapi)
        self.assertEqual(api_cases.errors(found), [])
        text = "\n".join(api_cases.describe(p) for p in found)
        for part in ("does not document status 500", "fields the API does not list: zzz",
                     "required body fields left out: amount", "required header Idempotency-Key"):
            self.assertIn(part, text)

    def test_summary(self):
        summary = self.openapi.summary()
        self.assertIn("POST /orders | Create an order | headers: Idempotency-Key* | body: amount*, note | "
                      "responses: 202, 400, 401, 422", summary)
        self.assertIn("POST /auth/login | Sign in | body: username*, password*", summary)


# ============================================================
# Layer 2: the generated frameworks run
# ============================================================

class KeepingWhatIsReplaced(ServerMixin, unittest.TestCase):
    """GAP-78: cases and tests that are replaced are moved aside, not deleted."""

    def test_a_folder_is_moved_aside_dated_and_never_over_an_earlier_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            cases = Path(folder) / "cases"
            cases.mkdir()
            (cases / "A.json").write_text("{}", encoding="utf-8")
            first = api_cases.keep_copy(cases)
            self.assertFalse(cases.exists())
            self.assertEqual(first.parent, Path(folder) / ".agent" / "removed")
            self.assertEqual((first / "A.json").read_text(encoding="utf-8"), "{}")
            cases.mkdir()
            (cases / "B.json").write_text("[]", encoding="utf-8")
            with mock.patch("time.strftime", return_value="20260101-000000"):
                a = api_cases.keep_copy(cases)
                cases.mkdir()
                b = api_cases.keep_copy(cases)
            self.assertNotEqual(a, b)
            self.assertTrue((a / "B.json").is_file())
            self.assertIsNone(api_cases.keep_copy(cases))

    TARGET_FILES = {"pytest": "test_*.py", "playwright": "test_*.py", "robot": "*.robot", "playwright-ts": "*.spec.ts"}

    def edited_project(self, folder, target):
        settings = self.project(folder, targets=[target])
        api_test_generator.generate(settings, log=lambda *_: None)
        out = Path(settings["output_dir"]) / target
        edited = next((out / "tests").rglob(self.TARGET_FILES[target]))
        # a person's line inside the test's method
        import method_merge
        spec = method_merge.spec_for(edited.name)
        text = edited.read_text(encoding="utf-8")
        first = method_merge.parse(text, spec)["methods"]
        name = next(iter(first))
        lines = text.split("\n")
        at = next(i for i, line in enumerate(lines) if first[name][0] == line)
        mine = lines[at + 1:at + 2]
        indent = mine[0][:len(mine[0]) - len(mine[0].lstrip())] if mine else "    "
        lines.insert(at + 1, indent + ("// " if target == "playwright-ts" else "# ") + "PERSON-LINE")
        edited.write_text("\n".join(lines), encoding="utf-8")
        return settings, out, edited, name

    def test_dec25_a_second_generation_keeps_the_edited_method_and_says_so(self):
        for target in self.TARGET_FILES:
            with self.subTest(target=target), tempfile.TemporaryDirectory() as folder:
                settings, out, edited, name = self.edited_project(folder, target)
                report = api_test_generator.generate(settings, log=lambda *_: None)
                self.assertIn("PERSON-LINE", edited.read_text(encoding="utf-8"))
                self.assertTrue([n for n in report["kept_edited"] if edited.name in n and "kept as you edited them" in n
                                 and name in n], report["kept_edited"])
                # a file nobody edited is written again, as ever
                other = next(p for p in (out / "tests").rglob("*") if p.is_file() and p != edited
                             and p.suffix == edited.suffix)
                other.unlink()
                api_test_generator.generate(settings, log=lambda *_: None)
                self.assertTrue(other.exists())

    def test_new274_an_api_build_waits_for_another_publish_into_its_folder(self):
        """One publish at a time into a folder, the API build's too (publish_engine.publish_lock)."""
        import time
        import publish_engine
        with tempfile.TemporaryDirectory() as folder:
            settings = self.project(folder, targets=["pytest"])
            root = Path(settings["output_dir"]) / "pytest"
            held, release = threading.Event(), threading.Event()

            def hold():
                with publish_engine.publish_lock(root):
                    held.set()
                    release.wait(10)

            holder = threading.Thread(target=hold)
            holder.start()
            self.addCleanup(holder.join)
            self.addCleanup(release.set)
            held.wait(5)
            threading.Timer(1.0, release.set).start()
            started = time.monotonic()
            api_test_generator.generate(settings, log=lambda *_: None)
            self.assertGreater(time.monotonic() - started, 0.9, "the API build waited for the other publish")
            self.assertTrue(list((root / "tests").rglob("test_*.py")))

    def test_dec25_discard_edits_writes_it_again_and_keeps_the_edited_file_aside(self):
        for target in self.TARGET_FILES:
            with self.subTest(target=target), tempfile.TemporaryDirectory() as folder:
                settings, out, edited, name = self.edited_project(folder, target)
                report = api_test_generator.generate(settings, log=lambda *_: None, discard_edits=True)
                self.assertNotIn("PERSON-LINE", edited.read_text(encoding="utf-8"))
                kept = list((out / ".agent" / "removed").rglob(edited.name))
                self.assertEqual(len(kept), 1)
                self.assertIn("PERSON-LINE", kept[0].read_text(encoding="utf-8"))

    def test_dec25_output_from_before_the_record_is_kept_aside_once_then_recorded(self):
        with tempfile.TemporaryDirectory() as folder:
            settings, out, edited, name = self.edited_project(folder, "pytest")
            (out / ".generated.json").unlink()                      # an older generator's output: no record
            api_test_generator.generate(settings, log=lambda *_: None)
            kept = list((out / ".agent" / "removed").rglob(edited.name))
            self.assertEqual(len(kept), 1)
            self.assertIn("PERSON-LINE", kept[0].read_text(encoding="utf-8"))
            self.assertTrue((out / ".generated.json").exists())
            self.assertNotIn("PERSON-LINE", edited.read_text(encoding="utf-8"))


class GeneratorTests(ServerMixin, unittest.TestCase):
    def generate(self, folder, cases=None, targets=None, **settings):
        settings = self.project(folder, cases, targets, **settings)
        report = api_test_generator.generate(settings, log=lambda *_: None)
        return Path(settings["output_dir"]), report

    def run_cmd(self, args, cwd, secrets=True):
        env = {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING" and not k.startswith("QE_SECRET_")}
        if secrets:
            env["QE_SECRET_PASSWORD"] = "pw"            # the run's credential (SEC-92: not in the generated files)
        return subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=600, env=env)

    def test_files_and_report(self):
        with tempfile.TemporaryDirectory() as folder:
            out, report = self.generate(folder, {"orders/Bad.json": {
                "name": "API-10 Bad", "steps": [{"step": 1, "request": {"method": "GET", "path": "/missing"},
                                                 "expect": {"status": 200}}]}})
            self.assertEqual(len(report["generated"]), 4)
            self.assertEqual([s["file"].replace("\\", "/") for s in report["skipped"]], ["orders/Bad.json"])
            for name in ("robot/tests/orders/Create_And_Poll.robot", "robot/resources/ApiKeywords.py",
                         "robot/resources/api_support.py", "robot/environment.json",
                         "pytest/tests/orders/test_create_and_poll.py", "pytest/conftest.py", "pytest/pytest.ini",
                         "playwright/tests/customers/test_masked.py", "playwright/conftest.py",
                         "playwright-ts/tests/orders/Rejected_Amounts.spec.ts", "playwright-ts/support/apiSupport.ts",
                         "playwright-ts/package.json", "README.md", "generation_report.json"):
                self.assertTrue((out / name).exists(), name)
            self.assertFalse((out / "pytest/tests/orders/test_bad.py").exists())
            robot = (out / "robot/tests/orders/Create_And_Poll.robot").read_text(encoding="utf-8")
            self.assertIn("two \ spaces and \\${dollar} \\\\\\\\ backslash", robot)
            self.assertIn("status=200|202", robot)
            python = (out / "pytest/tests/orders/test_create_and_poll.py").read_text(encoding="utf-8")
            self.assertIn("    # 3. Wait until it is done.\n    response = api.send_until(", python)

    def test_pytest_and_playwright_python_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            out, _ = self.generate(folder, targets=["pytest", "playwright"])
            for target in ("pytest", "playwright"):
                result = self.run_cmd([PYTHON, "-m", "pytest", "-q"], out / target)
                self.assertEqual(result.returncode, 0, target + result.stdout[-3000:] + result.stderr[-2000:])
                self.assertIn("5 passed", result.stdout)                    # 4 cases, one with 2 rows

    def test_robot_passes(self):
        with tempfile.TemporaryDirectory() as folder:
            out, _ = self.generate(folder, targets=["robot"])
            result = self.run_cmd([PYTHON, "-m", "robot", "--outputdir", "results", "--console", "dotted", "tests"],
                                  out / "robot")
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            self.assertIn("5 tests, 5 passed, 0 failed", result.stdout)

    def test_a_wrong_expectation_fails_in_each_python_target(self):
        with tempfile.TemporaryDirectory() as folder:
            out, _ = self.generate(folder, FAILING, targets=["robot", "pytest"])
            result = self.run_cmd([PYTHON, "-m", "pytest", "-q"], out / "pytest")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("status: expected 201, got 200", result.stdout)
            result = self.run_cmd([PYTHON, "-m", "robot", "--outputdir", "results", "tests"], out / "robot")
            self.assertIn("6 tests, 5 passed, 1 failed", result.stdout)

    def test_no_generated_folder_keeps_a_secret_value(self):
        """SEC-92: each target's environment.json and the README keep the names, never a secret's value (at any
        depth); the value is read from QE_SECRET_<NAME> when a test uses it."""
        with tempfile.TemporaryDirectory() as folder:
            settings = self.project(folder)
            Path(settings["environment"]).write_text(json.dumps({
                "baseUrl": self.base, "user": "ann", "password": "pw-Very-Secret-1",
                "auth": {"clientId": "app-1", "Client Secret": "cs-Very-Secret-2"}, "API_KEY": "ak-Very-Secret-3"}))
            out = Path(settings["output_dir"])
            api_test_generator.generate(settings, log=lambda *_: None)
            written = [p for p in out.rglob("*") if p.is_file()]
            self.assertEqual(len([p for p in written if p.name == "environment.json"]), 4)
            for path in written:
                text = path.read_text(encoding="utf-8", errors="replace")
                for secret in ("pw-Very-Secret-1", "cs-Very-Secret-2", "ak-Very-Secret-3"):
                    self.assertNotIn(secret, text, path)
            environment = json.loads((out / "pytest" / "environment.json").read_text(encoding="utf-8"))
            self.assertEqual(environment["password"], "${env:QE_SECRET_PASSWORD}")
            self.assertEqual(environment["auth"]["Client Secret"], "${env:QE_SECRET_AUTH_CLIENT_SECRET}")
            self.assertEqual((environment["user"], environment["auth"]["clientId"]), ("ann", "app-1"))

    def test_every_value_of_the_secrets_source_is_a_secret_whatever_its_field_name(self):
        """NEW-17: a value that comes from the application's secrets file is written as the ${env:QE_SECRET_<NAME>}
        reference of its place in that file (the whole dotted path), under a name no secret word covers; a plain value,
        a short one, a number and a boolean stay."""
        with tempfile.TemporaryDirectory() as folder:
            settings = self.project(folder)
            Path(folder, "app.secrets.json").write_text(json.dumps({"login": {"pw": "Odd-Value-77"}, "k": "z9-key",
                                                                    "n": "1", "flag": "true"}))
            Path(settings["environment"]).write_text(json.dumps({
                "baseUrl": self.base, "user": "ann", "k1": "z9-key", "count": 1, "on": True, "short": "1",
                "nested": {"deep_name": "Odd-Value-77"}}))
            out = Path(settings["output_dir"])
            api_test_generator.generate({**settings, "credentials_file": str(Path(folder, "app.secrets.json"))},
                                        log=lambda *_: None)
            environment = json.loads((out / "pytest" / "environment.json").read_text(encoding="utf-8"))
            self.assertEqual(environment["k1"], "${env:QE_SECRET_K}")
            self.assertEqual(environment["nested"]["deep_name"], "${env:QE_SECRET_LOGIN_PW}")
            self.assertEqual((environment["baseUrl"], environment["user"], environment["count"], environment["on"],
                              environment["short"]), (self.base, "ann", 1, True, "1"))
            for path in out.rglob("*"):
                if path.is_file():
                    self.assertNotIn("Odd-Value-77", path.read_text(encoding="utf-8", errors="replace"), path)

    FALLBACK_CASE = {"name": "API-30 Key is sent", "objective": "Verify the key.", "type": "API", "priority": "P2",
                     "steps": [{"step": 1, "description": "Health.", "request": {
                         "method": "GET", "path": "/health", "headers": {"X-Key": "{{apikey}}"}},
                         "expect": {"status": 200}}], "expected_results": ["Fine."]}

    def fallback_project(self, folder, case, credentials=None, rows=None):
        files = {"orders/Key_Sent.json": case}
        if rows:
            files["orders/Key_Sent.data.json"] = {"Data": rows}
        settings = self.project(folder, cases=files, targets=["pytest"])
        Path(settings["cases_dir"], "orders", "Create_And_Poll.json").unlink()      # only the case under test
        for stem in ("List_Matchers",):
            for found in Path(settings["cases_dir"]).rglob(f"{stem}*"):
                found.unlink()
        if credentials is not None:
            Path(folder, "env.secrets.json").write_text(json.dumps(credentials))
            settings["environment_credentials"] = str(Path(folder, "env.secrets.json"))
        return settings

    def test_a_value_the_case_does_not_carry_comes_from_the_portal_environment_as_a_reference(self):
        """NEW-17: the case's own value first, the portal environment's credentials only as the fallback; the
        value is never written (not in a file, the build report, or a log line), and only the names the case
        uses are referenced (another project's credentials in the same file stay out)."""
        secret = "Zq-Odd-Secret-91"
        with tempfile.TemporaryDirectory() as folder:
            settings = self.fallback_project(folder, self.FALLBACK_CASE,
                                             {"apikey": secret, "other_project_token": "Other-Odd-55"})
            lines = []
            report = api_test_generator.generate(settings, log=lines.append)
            environment = json.loads((Path(settings["output_dir"]) / "pytest" / "environment.json").read_text())
            self.assertEqual(environment["apikey"], "${env:QE_SECRET_APIKEY}")
            self.assertNotIn("other_project_token", json.dumps(environment))
            (entry,) = [e for e in report["generated"] if e["file"].endswith("Key_Sent.json")]
            self.assertEqual(entry["from_environment"], ["apikey"])
            self.assertEqual(report["skipped"], [])
            for path in Path(settings["output_dir"]).rglob("*"):
                if path.is_file():
                    text = path.read_text(encoding="utf-8", errors="replace")
                    self.assertNotIn(secret, text, path)
                    self.assertNotIn("Other-Odd-55", text, path)
            self.assertNotIn(secret, chr(10).join(map(str, lines)) + json.dumps(report))

    def test_a_value_the_case_carries_wins_over_the_portal_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = self.fallback_project(folder, self.FALLBACK_CASE, {"apikey": "Zq-Odd-Secret-91"},
                                             rows=[{"apikey": "from-the-case"}])
            report = api_test_generator.generate(settings, log=lambda *_: None)
            environment = json.loads((Path(settings["output_dir"]) / "pytest" / "environment.json").read_text())
            self.assertNotIn("apikey", environment, "the case's data column is the value: nothing is added")
            (entry,) = [e for e in report["generated"] if e["file"].endswith("Key_Sent.json")]
            self.assertNotIn("from_environment", entry)

    def test_a_value_in_neither_is_said_plainly_in_the_report_and_nothing_crashes(self):
        for credentials in (None, {"unrelated": "Odd-Value-12"}):
            with tempfile.TemporaryDirectory() as folder:
                settings = self.fallback_project(folder, self.FALLBACK_CASE, credentials)
                if credentials is None:
                    settings["environment_credentials"] = str(Path(folder, "missing.secrets.json"))
                report = api_test_generator.generate(settings, log=lambda *_: None)
                (entry,) = [e for e in report["skipped"] if e["file"].endswith("Key_Sent.json")]
                self.assertIn("{{apikey}} is not in the environment", entry["errors"][0])
                self.assertIn("the environment's test data or its credentials", entry["errors"][0])      # NEW-268: both places
                self.assertNotIn("Odd-Value-12", json.dumps(report))

    def test_the_older_credentials_file_setting_still_works(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = self.fallback_project(folder, self.FALLBACK_CASE)
            Path(folder, "old.secrets.json").write_text(json.dumps({"apikey": "Zq-Odd-Secret-91"}))
            api_test_generator.generate({**settings, "credentials_file": str(Path(folder, "old.secrets.json"))},
                                        log=lambda *_: None)
            environment = json.loads((Path(settings["output_dir"]) / "pytest" / "environment.json").read_text())
            self.assertEqual(environment["apikey"], "${env:QE_SECRET_APIKEY}")

    def test_a_nested_secret_is_named_the_same_in_the_generated_file_and_the_run_variables(self):
        """NEW-17: one naming and one function: the variable the generated file names is the one the run sets."""
        import secret_values
        data = {"login": {"pw": "Odd-Value-77"}}
        with tempfile.TemporaryDirectory() as folder:
            settings = self.project(folder)
            Path(folder, "app.secrets.json").write_text(json.dumps(data))
            Path(settings["environment"]).write_text(json.dumps({"baseUrl": self.base, "other": "Odd-Value-77"}))
            api_test_generator.generate({**settings, "credentials_file": str(Path(folder, "app.secrets.json"))},
                                        log=lambda *_: None)
            environment = json.loads((Path(settings["output_dir"]) / "pytest" / "environment.json").read_text())
        variable = environment["other"][len("${env:"):-1]
        self.assertEqual(variable, "QE_SECRET_LOGIN_PW")
        self.assertEqual(secret_values.source_variables(data), {variable: "Odd-Value-77"})
        self.assertEqual(secret_values.source_variables({"login.pw": "Odd-Value-77"}), {variable: "Odd-Value-77"},
                         "the portal's flattened form")

    def test_an_environment_file_that_is_a_secrets_file_keeps_no_value_and_a_run_reads_its_base_url(self):
        """NEW-17: the environment file named *.secrets.json is the secrets source itself: every text value is a
        reference, and a session resolves a reference in baseUrl."""
        with tempfile.TemporaryDirectory() as folder:
            settings = self.project(folder)
            secrets = Path(folder, "env.secrets.json")
            secrets.write_text(json.dumps({"baseUrl": self.base, "token_x": "Odd-Value-77"}))
            api_test_generator.generate({**settings, "environment": str(secrets)}, log=lambda *_: None)
            environment = json.loads((Path(settings["output_dir"]) / "pytest" / "environment.json").read_text(
                encoding="utf-8"))
        self.assertEqual(environment["token_x"], "${env:QE_SECRET_TOKEN_X}")
        self.assertEqual(environment["baseUrl"], "${env:QE_SECRET_BASEURL}")
        with mock.patch.dict(os.environ, {"QE_SECRET_BASEURL": "http://host:1/"}):
            session = ApiSession({"baseUrl": environment["baseUrl"]})
            self.assertEqual(session.url("/x"), "http://host:1/x")

    def test_a_case_that_changes_data_runs_by_default(self):
        """DEC-06 (owner): no skip for a case that creates or submits. With nothing set, and with the shipped
        defaults, every case is generated runnable in every target, and the report still lists its writes."""
        shipped = json.loads((Path(_SRC).parent / "api_test_config.json").read_text(encoding="utf-8"))["defaults"]
        self.assertIs(shipped["allow_writes"], True)
        self.assertIs(api_test_generator.DEFAULTS["allow_writes"], True)
        self.assertIsNone(api_test_generator.skip_reason(
            {"steps": [{"step": 1, "request": {"method": "POST", "path": "/orders"}}]}, {}))
        with tempfile.TemporaryDirectory() as folder:
            out, report = self.generate(folder)
            entries = {e["file"].replace("\\", "/"): e for e in report["generated"]}
            self.assertIn("POST /orders", entries["orders/Create_And_Poll.json"]["writes"])
            for name, entry in entries.items():
                self.assertNotIn("generated_skipped", entry, name)
            for path in out.rglob("*"):
                if path.is_file() and path.suffix in (".py", ".robot", ".ts") and "node_modules" not in path.parts:
                    text = path.read_text(encoding="utf-8")
                    self.assertNotIn("changes data (", text, path)
            result = self.run_cmd([PYTHON, "-m", "pytest", "-q", "-rs"], out / "pytest")
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            self.assertIn("5 passed", result.stdout)
            self.assertNotIn("skipped", result.stdout)

    def test_a_project_that_turns_writes_off_gets_its_writing_cases_skipped(self):
        """SEC-93, now a project's own choice (allow_writes: false): a case with a writing request is generated
        skipped, with the reason, in every target; a sign-in named in read_only_requests does not count."""
        with tempfile.TemporaryDirectory() as folder:
            out, report = self.generate(folder, allow_writes=False, read_only_requests=["post   /auth/login"])
            entries = {e["file"].replace("\\", "/"): e for e in report["generated"]}
            self.assertEqual(entries["orders/Create_And_Poll.json"]["writes"], ["POST /orders"])
            self.assertIn("changes data (POST /orders)", entries["orders/Create_And_Poll.json"]["generated_skipped"])
            self.assertNotIn("generated_skipped", entries["orders/List_Matchers.json"])
            result = self.run_cmd([PYTHON, "-m", "pytest", "-q", "-rs"], out / "pytest")
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            self.assertIn("2 passed, 3 skipped", result.stdout)
            self.assertIn("changes data (POST /orders)", result.stdout)
            result = self.run_cmd([PYTHON, "-m", "robot", "--outputdir", "results", "--console", "dotted", "tests"],
                                  out / "robot")
            self.assertIn("5 tests, 2 passed, 0 failed, 3 skipped", result.stdout)
            spec = (out / "playwright-ts/tests/orders/Create_And_Poll.spec.ts").read_text(encoding="utf-8")
            self.assertIn('test.skip(true, "changes data (POST /orders)', spec)
            self.assertIn("generated skipped because they change data", (out / "README.md").read_text(encoding="utf-8"))

    def test_every_way_a_write_comes_in_is_guarded_when_writes_are_off(self):
        """A sign-in not named, a writing method in any letter case, a write in a later step: all skipped."""
        later = {"orders/Later_Write.json": {
            "name": "API-11 Read then cancel", "objective": "o", "type": "API", "priority": "P2",
            "steps": [{"step": 1, "description": "Health.", "request": {"method": "GET", "path": "/health"},
                       "expect": {"status": 200}},
                      {"step": 2, "description": "Cancel.", "request": {"method": "delete", "path": "/orders/o1"},
                       "expect": {"status": 204}},
                      {"step": 3, "description": "Change.", "request": {"method": "Patch", "path": "/orders/o2"},
                       "expect": {"status": 200}}]}}
        with tempfile.TemporaryDirectory() as folder:
            settings = self.project(folder, later, ["pytest"], allow_writes=False, include_with_errors=True)
            report = api_test_generator.generate({**api_test_generator.DEFAULTS, **settings}, log=lambda *_: None)
            entries = {e["file"].replace("\\", "/"): e for e in report["generated"]}
            self.assertEqual(entries["orders/Later_Write.json"]["writes"], ["DELETE /orders/o1", "PATCH /orders/o2"])
            for name, entry in entries.items():
                self.assertIn("generated_skipped", entry, f"{name}: the sign-in is a POST nobody named read-only")

    def test_a_run_without_the_secret_says_which_variable_to_set(self):
        with tempfile.TemporaryDirectory() as folder:
            out, _ = self.generate(folder, targets=["pytest"])
            result = self.run_cmd([PYTHON, "-m", "pytest", "-q"], out / "pytest", secrets=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("set the environment variable QE_SECRET_PASSWORD", result.stdout)

    def test_the_support_library_reads_a_secret_from_the_environment(self):
        session = ApiSession({"password": "${env:QE_SECRET_PROBE_PW}", "body": {"p": "{{password}}"}})
        with mock.patch.dict(os.environ, {"QE_SECRET_PROBE_PW": "from-env"}):
            self.assertEqual(session.resolve("{{body}}"), {"p": "from-env"})
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("QE_SECRET_PROBE_PW", None)
            with self.assertRaisesRegex(ApiError, "QE_SECRET_PROBE_PW"):
                session.resolve("{{password}}")

    @unittest.skipUnless((TS_RUNTIME / "node_modules" / "@playwright" / "test").exists() and shutil.which("npx"),
                         "Playwright Test runtime (agent/output/ts_runtime) not installed")
    def test_playwright_typescript_passes(self):
        import _winapi
        with tempfile.TemporaryDirectory() as folder:
            out, _ = self.generate(folder, targets=["playwright-ts"])
            ts = out / "playwright-ts"
            _winapi.CreateJunction(str(TS_RUNTIME / "node_modules"), str(ts / "node_modules"))
            try:
                check = subprocess.run("npx tsc --noEmit", cwd=ts, shell=True, capture_output=True, text=True,
                                       encoding="utf-8", timeout=600)
                self.assertEqual(check.returncode, 0, check.stdout[-3000:])
                result = subprocess.run("npx playwright test", cwd=ts, shell=True, capture_output=True, text=True,
                                        encoding="utf-8", timeout=600, env={**os.environ, "QE_SECRET_PASSWORD": "pw"})
                self.assertEqual(result.returncode, 0, result.stdout[-3000:])
                self.assertIn("5 passed", result.stdout)
            finally:
                os.rmdir(ts / "node_modules")


# ============================================================
# Layer 1: requirements to cases (the model replaced)
# ============================================================

class OneLanguagePerProject(ServerMixin, unittest.TestCase):
    """RUL-28: a project's API tests are written in its own framework only, the targets chosen from the framework
    maps' "api" blocks; robot and playwright-ts (not on the supported list) only when a project names them."""

    def written(self, folder, targets=None, **settings):
        settings = self.project(folder, None, targets, **settings)
        if targets is None:
            del settings["targets"]                     # the project names none
        report = api_test_generator.generate(settings, log=lambda *_: None)
        out = Path(settings["output_dir"])
        return sorted(p.name for p in out.iterdir() if p.is_dir()), report, out

    def test_a_project_naming_no_targets_gets_its_frameworks_one(self):
        with tempfile.TemporaryDirectory() as folder:
            folders, report, out = self.written(folder)
            self.assertEqual(folders, [api_test_generator.DEFAULT_TARGET])
            self.assertEqual(report["warnings"], [])
            readme = (out / "README.md").read_text(encoding="utf-8")
            self.assertNotIn("Robot", readme)
            self.assertNotIn("TypeScript", readme)
        with tempfile.TemporaryDirectory() as folder:
            folders, _, out = self.written(folder, framework="playwright-py")
            self.assertEqual(folders, ["playwright"])
            pinned = (out / "playwright" / "requirements.txt").read_text(encoding="utf-8")
            self.assertIn(f"playwright=={api_test_generator.requirements('{playwright_version}')}", pinned)
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(SystemExit):
            self.written(folder, framework="playwright-js")

    def test_a_target_off_the_supported_list_is_written_only_when_named_and_said_so(self):
        self.assertEqual(set(api_test_generator.OFFERED), {"pytest", "playwright"})
        self.assertEqual(set(api_test_generator.TARGETS), {"pytest", "playwright", "robot", "playwright-ts"})
        with tempfile.TemporaryDirectory() as folder:
            folders, report, _ = self.written(folder, targets=["robot"])
            self.assertEqual(folders, ["robot"])
            self.assertIn("robot: not on the supported list", report["warnings"][0])

    def test_the_languages_live_in_the_maps_not_in_code(self):
        config = json.loads((Path(api_test_generator.AGENT_DIR) / "api_test_config.json").read_text(encoding="utf-8"))
        self.assertNotIn("targets", config["defaults"], "no list of every language for every project")
        self.assertNotIn("targets", api_test_generator.DEFAULTS)
        source = Path(api_test_generator.__file__).read_text(encoding="utf-8")
        for branch in ('target == "', 'target in ("', "TARGETS = (\""):
            self.assertNotIn(branch, source)


class RequirementTests(ServerMixin, unittest.TestCase):
    DOC = "# Orders\n\nFR-1 A signed-in customer creates an order; it finishes.\n\n## Screens\n\nFR-2 The button is blue.\n"

    def test_split_parts(self):
        with tempfile.TemporaryDirectory() as folder:
            doc = Path(folder) / "req.md"
            doc.write_text(self.DOC + "\n# Other\n\n" + "x " * 200, encoding="utf-8")
            blocks = api_requirements.read_document(doc)
            self.assertIn((1, "Orders"), blocks)
            self.assertEqual(len(api_requirements.split_parts(blocks, 10000, "req.md")), 1)
            parts = api_requirements.split_parts(blocks, 200, "req.md")
            self.assertGreater(len(parts), 1)
            self.assertTrue(all(len(p["text"]) <= 200 for p in parts))

    def test_shared_context_goes_to_the_parts_without_it(self):
        blocks = [(1, "Orders"), (0, "FR-1 orders"), (1, "Users"), (2, "Customers"), (0, "ann / pw"),
                  (1, "Errors"), (0, "E1 bad")]
        context = api_requirements.context_text(blocks, ["users"])
        self.assertEqual(context, "# Users\n## Customers\nann / pw")
        settings = {**api_requirements.REQUIREMENT_DEFAULTS}
        parts = api_requirements.split_parts(blocks, 25, "doc")
        prompts = [api_requirements.build_prompt(p, "GET /x", {}, settings, [], context) for p in parts]
        with_users = [p for p in parts if "# Users" in p["text"]]
        self.assertTrue(with_users)
        for part, prompt in zip(parts, prompts):
            self.assertEqual("SHARED CONTEXT" in prompt, part not in with_users, part["text"])

    def test_cases_checked_fixed_and_written(self):
        good = {"title": "An order is created", "objective": "Verify ...", "requirement": "FR-1", "priority": "P1",
                "process": "Orders", "steps": CASES["orders/Create_And_Poll.json"]["steps"], "expected_results": ["Done."]}
        invented = dict(good, title="Cancel an order", steps=[LOGIN, {"step": 2, "description": "Cancel.",
                        "request": {"method": "POST", "path": "/orders/{{order}}/cancel"}, "expect": {"status": 200}}])
        rows = dict(good, title="Refused amounts", steps=CASES["orders/Rejected_Amounts.json"]["steps"],
                    data=ROWS["orders/Rejected_Amounts.data.json"]["Data"])
        answers = [{"cases": [good, invented, rows], "not_testable": [{"requirement": "FR-2", "reason": "a screen"}]},
                   {"case": invented}]                                  # the fix keeps the invented request
        calls = []

        def fake_generate(prompt, schema, activity):
            calls.append(prompt)
            return {"response": json.dumps(answers[len(calls) - 1]), "prompt_eval_count": 100, "eval_count": 50}

        with tempfile.TemporaryDirectory() as folder:
            settings = ServerMixin.project(self, folder)
            shutil.rmtree(settings["cases_dir"])
            doc = Path(folder) / "req.md"
            doc.write_text(self.DOC, encoding="utf-8")
            settings["requirements"] = [str(doc)]
            with mock.patch("model_backend.generate", fake_generate), mock.patch("model_usage.record"):
                report = api_requirements.run(settings, log=lambda *_: None)
            self.assertEqual(len(calls), 2)
            self.assertIn("POST /orders | Create an order", calls[0])          # the API list
            self.assertIn("FR-1 A signed-in customer", calls[0])               # the requirement
            self.assertIn("user, password", calls[0])                          # environment names, no values
            self.assertNotIn('"pw"', calls[0])
            self.assertIn("NO_MATCH", calls[1])                                # the fix call names the error
            statuses = {c["case"]: c["status"] for c in report["cases"]}
            self.assertEqual(statuses, {"API-01 An order is created": "READY", "API-02 Cancel an order": "NEEDS_REVIEW",
                                        "API-03 Refused amounts": "READY"})
            self.assertEqual(report["not_testable"][0]["requirement"], "FR-2")
            self.assertEqual(report["usage"]["calls"], 2)
            cases = Path(settings["cases_dir"])
            self.assertTrue((cases / "orders" / "Refused_amounts.data.json").exists())
            written = json.loads((cases / "orders" / "Cancel_an_order.json").read_text(encoding="utf-8"))
            self.assertTrue(any("NO_MATCH" in p for p in written["problems"]))
            # Layer 2 takes the READY cases only, and they pass against the API.
            generated = api_test_generator.generate({**settings, "targets": ["pytest"]}, log=lambda *_: None)
            self.assertEqual(len(generated["generated"]), 2)
            env = {**{k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}, "QE_SECRET_PASSWORD": "pw"}
            result = subprocess.run([PYTHON, "-m", "pytest", "-q"], cwd=Path(settings["output_dir"]) / "pytest",
                                    capture_output=True, text=True, timeout=600, env=env)
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            self.assertIn("3 passed", result.stdout)

    def test_new271_environment_names_known_to_the_check_and_the_prompt(self):
        """A {{name}} the environment's test data or credentials answer to is not NEEDS_REVIEW, and the prompt lists
        the names (never the values); a name nothing answers to stays an error."""
        steps = CASES["orders/Create_And_Poll.json"]["steps"]
        using = [dict(s) for s in steps]
        using[0] = {**using[0], "request": {**using[0]["request"], "headers": {"X-Customer": "{{customer_id}}",
                                                                                "X-Key": "{{api_token}}"}}}
        stranger = [dict(s) for s in steps]
        stranger[0] = {**stranger[0], "request": {**stranger[0]["request"], "headers": {"X": "{{nobody_has_it}}"}}}
        base = {"objective": "Verify ...", "requirement": "FR-1", "priority": "P1", "process": "Orders",
                "expected_results": ["Done."]}
        proposed = [dict(base, title="Uses environment values", steps=using),
                    dict(base, title="Uses an unknown value", steps=stranger)]
        calls = []

        def fake_generate(prompt, schema, activity):
            calls.append(prompt)
            return {"response": json.dumps({"cases": proposed, "not_testable": []} if len(calls) == 1
                                           else {"case": proposed[1]}), "prompt_eval_count": 1, "eval_count": 1}

        with tempfile.TemporaryDirectory() as folder:
            settings = ServerMixin.project(self, folder)
            shutil.rmtree(settings["cases_dir"])
            doc = Path(folder) / "req.md"
            doc.write_text(self.DOC, encoding="utf-8")
            creds = Path(folder) / "creds.json"
            creds.write_text(json.dumps({"api_token": "SECRETVALUE"}), encoding="utf-8")
            settings.update(requirements=[str(doc)], environment_credentials=str(creds),
                            test_data={"customer_id": "CUSTVALUE"})
            with mock.patch("model_backend.generate", fake_generate), mock.patch("model_usage.record"):
                report = api_requirements.run(settings, log=lambda *_: None)
        statuses = {c["case"]: c["status"] for c in report["cases"]}
        self.assertEqual(statuses, {"API-01 Uses environment values": "READY",
                                    "API-02 Uses an unknown value": "NEEDS_REVIEW"})
        self.assertIn("customer_id", calls[0])
        self.assertIn("api_token", calls[0])
        self.assertNotIn("CUSTVALUE", calls[0] + calls[1])
        self.assertNotIn("SECRETVALUE", calls[0] + calls[1])
        self.assertIn("customer_id", calls[1])                         # the fix prompt knows them too

    def test_gap78_replace_keeps_reviewed_cases_unless_asked(self):
        proposed = {"title": "Fresh case", "objective": "Verify ...", "requirement": "FR-1", "priority": "P1",
                    "process": "Orders", "steps": CASES["orders/Create_And_Poll.json"]["steps"],
                    "expected_results": ["Done."]}

        def fake_generate(prompt, schema, activity):
            return {"response": json.dumps({"cases": [proposed], "not_testable": []}),
                    "prompt_eval_count": 1, "eval_count": 1}

        for ask, kept in ((False, True), (True, False)):
            with tempfile.TemporaryDirectory() as folder:
                settings = ServerMixin.project(self, folder)
                cases = Path(settings["cases_dir"])
                mine = cases / "orders" / "Create_And_Poll.json"
                data = json.loads(mine.read_text(encoding="utf-8"))
                mine.write_text(json.dumps(dict(data, edited=True)), encoding="utf-8")
                self.assertEqual(api_cases.main(["--mark-reviewed", str(mine)]), 0)      # the way a person marks it
                self.assertEqual(json.loads(mine.read_text(encoding="utf-8"))["status"], "REVIEWED")
                doc = Path(folder) / "req.md"
                doc.write_text(self.DOC, encoding="utf-8")
                settings["requirements"] = [str(doc)]
                lines = []
                with mock.patch("model_backend.generate", fake_generate), mock.patch("model_usage.record"):
                    api_requirements.run(settings, replace=True, replace_reviewed=ask, log=lines.append)
                now = json.loads(mine.read_text(encoding="utf-8")) if mine.exists() else {}
                self.assertEqual(bool(now.get("edited")), kept)
                self.assertEqual(any("reviewed cases kept" in l and "Create_And_Poll" in l for l in lines), kept)
                self.assertTrue((cases / "orders" / "Fresh_case.json").exists())
                self.assertTrue(list((cases.parent / ".agent" / "removed").iterdir()))   # the old set is still copied

    def test_gap78_a_reviewed_mark_can_be_taken_off(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = ServerMixin.project(self, folder)
            cases = Path(settings["cases_dir"])
            self.assertTrue(api_cases.mark_reviewed(cases))
            self.assertTrue(api_requirements.reviewed_cases(cases))
            self.assertEqual(api_cases.main(["--unmark-reviewed", str(cases)]), 0)
            self.assertEqual(api_requirements.reviewed_cases(cases), [])
            with self.assertRaises(SystemExit):
                api_cases.main(["--mark-reviewed", str(cases / "nope")])

    def test_existing_cases_are_kept_without_replace(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = ServerMixin.project(self, folder)
            doc = Path(folder) / "req.md"
            doc.write_text(self.DOC, encoding="utf-8")
            settings["requirements"] = [str(doc)]
            with self.assertRaisesRegex(SystemExit, "--replace"):
                api_requirements.run(settings, log=lambda *_: None)


class WrittenFiles(unittest.TestCase):
    """What a generated test file holds stays one valid cell, comment and name (BUG-102, BUG-112)."""

    def test_bug102_a_robot_cell_holds_newlines_and_tabs_on_its_one_line(self):
        cell = api_test_generator.robot_text("line one" + chr(10) + "two" + chr(9) + "three" + chr(13))
        self.assertEqual(cell, "line one" + chr(92) + "ntwo" + chr(92) + "tthree" + chr(92) + "r")
        self.assertEqual(api_test_generator.robot_text(""), "${EMPTY}")

    def test_bug112_a_case_naming_an_accept_header_or_a_numeric_priority_gives_files_that_compile(self):
        case = {"name": "API-1 Accept */*", "objective": "Sends Accept: */* and checks it", "priority": "1",
                "type": "class", "preconditions": ["the header */* is sent"], "expected_results": ["200 */*"],
                "steps": [{"step": 1, "request": {"method": "GET", "path": "/x"}, "expect": {"status": 200}}]}
        python = api_test_generator.python_test(case, api_test_generator.DEFAULTS)
        compile(python, "test_case.py", "exec")
        self.assertIn("pytest.mark.tag_1", python)
        self.assertIn("pytest.mark.tag_class", python)
        spec = api_test_generator.ts_spec(case, api_test_generator.DEFAULTS, 1)
        header, code = spec.split("\n */\n", 1)
        self.assertNotIn("*/", header, "the comment block ends where it should")
        self.assertTrue(code.lstrip().startswith("import "), code[:80])
        self.assertIn("Accept * /*", header)

    def test_new01_a_tag_named_like_a_pytest_builtin_mark_is_prefixed(self):
        for tag in ("skip", "xfail", "parametrize", "skipif", "usefixtures", "filterwarnings"):
            self.assertEqual(api_test_generator.mark_name(tag), "tag_" + tag)
        self.assertEqual(api_test_generator.mark_name("smoke"), "smoke")
        case = {"name": "API-2", "type": "skip", "steps": [{"step": 1, "request": {"method": "GET", "path": "/x"},
                                                              "expect": {"status": 200}}]}
        python = api_test_generator.python_test(case, api_test_generator.DEFAULTS)
        self.assertIn("pytest.mark.tag_skip", python)
        self.assertNotIn("pytest.mark.skip]", python)
        self.assertNotIn("pytest.mark.skip,", python)


if __name__ == "__main__":
    unittest.main()
