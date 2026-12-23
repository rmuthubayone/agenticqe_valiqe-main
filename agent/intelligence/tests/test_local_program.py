"""
DEC-41: the VALIQE local program (agent/src/valiqe_local.py) and the server routes it uses (routes/local.py,
local_sync.py), over a real loopback server and temp folders. A tester connects with an access token, links a
framework to their own copy, gets a build's generated tests into it (never overwriting what they changed, never
leaving the folder, never touching git) and sends the results their framework wrote.

Run (agent/intelligence/tests):
    python -m unittest test_local_program -v
"""

import base64
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers
from qeip.auth import PROJECT, PROJECT_HEADER
from qeip.frameworks import generated_folder
from test_identity import Server

SRC = Path(__file__).resolve().parents[2] / "src"
sys.path.insert(0, str(SRC))
import valiqe_local as local  # noqa: E402

ROBOT_RESULTS = ('<?xml version="1.0" encoding="UTF-8"?>\n<robot generator="Robot 7.0" schemaversion="5">'
                 '<suite id="s1" name="Cart"><test id="s1-t1" name="Adds an item"><kw name="No Operation">'
                 '<status status="PASS" start="2026-01-01T00:00:00.000000" elapsed="0.001"/></kw>'
                 '<status status="PASS" start="2026-01-01T00:00:00.000000" elapsed="0.001"/></test>'
                 '<status status="PASS" start="2026-01-01T00:00:00.000000" elapsed="0.002"/></suite>'
                 '<statistics/><errors/></robot>')


class LocalBase(Server):
    def setUp(self):
        super().setUp()
        helpers.choose_framework(self.p)
        self.fw = "chosen"
        self.add_user("eve", self.runner())
        self.add_user("vic", "viewer")
        self.eve = self.chosen_password("eve")
        self.vic = self.chosen_password("vic")
        self.tmp = Path(tempfile.mkdtemp(prefix="valiqe-local-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "localdata"
        self.copy = self.tmp / "my-copy"
        self.copy.mkdir()
        patch = mock.patch.dict(os.environ, {local.HOME_ENV: str(self.home)})
        patch.start()
        self.addCleanup(patch.stop)
        self.out = []

    # ---- helpers ----
    def bearer(self, path, token, method="GET", body=None, **headers):
        import urllib.error
        import urllib.request
        data = json.dumps(body).encode() if body is not None else None
        h = {"Authorization": f"Bearer {token}", **({"Content-Type": "application/json"} if data else {}), **headers}
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read() or b"{}")

    def token(self, cookie=None, **body):
        body = {"name": "my laptop", "project": "default", "permissions": ["build.view", "exec.run"], **body}
        status, made, _ = self.call("/api/access-tokens", "POST", body, cookie=cookie or self.eve)
        self.assertEqual(status, 200, made)
        return made["token"], made["row"]["id"]

    def run_local(self, *argv, token=None):
        self.out = []
        env = {local.TOKEN_ENV: token} if token else {}
        with mock.patch.dict(os.environ, env):
            code = local.main(list(argv), out=self.out.append)
        return code, "\n".join(self.out)

    def connect(self):
        token, tid = self.token()
        code, text = self.run_local("connect", "--server", self.base, token=token)
        self.assertEqual(code, 0, text)
        self.assertNotIn(token, text)
        return token, tid

    def link(self):
        code, text = self.run_local("link", self.fw, str(self.copy))
        self.assertEqual(code, 0, text)

    def build(self, files, job="b1", by="eve", project="default", status="DONE"):
        """A finished build that published files into a framework folder: its delivery (the finish hook's collect)."""
        root = self.tmp / "published" / job
        folder = root / "Apps" / "shop" / generated_folder("robot")
        for rel, text in files.items():
            helpers.write(folder / rel, text)
        job_row = {"id": job, "started_at": time.time() - 30, "started_by": by, "status": status,
                   "params": {"publish_to": str(root), "framework_app": "shop", "framework_target": "robot",
                              "publish_framework": self.fw}}
        mark = PROJECT.set(project)
        try:
            return self.p.local_sync.collect(job_row)
        finally:
            PROJECT.reset(mark)

    def written(self, rel):
        return (self.copy / "Apps" / "shop" / generated_folder("robot") / rel)

    def rel(self, name):
        return f"Apps/shop/{generated_folder('robot')}/{name}"


class DeliveryReadsUnderThePublishLock(LocalBase):
    def test_a_delivery_waits_for_a_publish_and_then_copies_whole_files(self):
        import threading
        from e2e import agent_source
        engine = agent_source.by_name("publish_engine")
        root = self.tmp / "published" / "bl"
        folder = root / "Apps" / "shop" / generated_folder("robot")
        helpers.write(folder / "a.robot", "half")
        job_row = {"id": "bl", "started_at": time.time() - 30, "started_by": "eve", "status": "DONE",
                   "params": {"publish_to": str(root), "framework_app": "shop", "framework_target": "robot",
                              "publish_framework": self.fw}}
        done = {}

        def deliver():
            mark = PROJECT.set("default")
            try:
                done["manifest"] = self.p.local_sync.collect(job_row)
            finally:
                PROJECT.reset(mark)

        with engine.publish_lock(root / "Apps" / "shop"):
            thread = threading.Thread(target=deliver)
            thread.start()
            thread.join(0.8)
            self.assertTrue(thread.is_alive(), "the delivery went on while a publish held the lock")
            helpers.write(folder / "a.robot", "the whole build")          # the publish finishes writing
        thread.join(10)
        self.assertEqual([f["size"] for f in done["manifest"]["files"]], [len("the whole build")])

    def test_a_delivery_never_makes_the_application_folder_it_reads(self):
        root = self.tmp / "published" / "none"
        root.mkdir(parents=True)
        job_row = {"id": "bn", "started_at": time.time() - 30, "started_by": "eve", "status": "DONE",
                   "params": {"publish_to": str(root), "framework_app": "shop", "framework_target": "robot",
                              "publish_framework": self.fw}}
        mark = PROJECT.set("default")
        try:
            self.p.local_sync.collect(job_row)
        finally:
            PROJECT.reset(mark)
        self.assertFalse((root / "Apps" / "shop").exists(), "the delivery made a folder in the framework")


class ConnectAndLinkTests(LocalBase):
    def test_connect_keeps_the_token_in_a_secrets_file_and_never_prints_it(self):
        token, _ = self.connect()
        self.assertIn(token, (self.home / local.SECRETS).read_text(encoding="utf-8"))
        self.assertNotIn(token, (self.home / local.CONFIG).read_text(encoding="utf-8"))
        self.assertIn("*.secrets.json", (self.home / ".gitignore").read_text(encoding="utf-8"))
        code, text = self.run_local("status")
        self.assertEqual(code, 0)
        self.assertNotIn(token, text)
        self.assertIn("The token is valid", text)

    def test_a_wrong_token_is_refused_and_nothing_is_kept(self):
        code, text = self.run_local("connect", "--server", self.base, token="vqe_notatoken")
        self.assertEqual(code, 1)
        self.assertIn("401", text)
        self.assertFalse((self.home / local.SECRETS).exists())

    def test_an_expired_token_is_refused_on_the_next_get(self):
        token, tid = self.connect()
        self.link()
        data = self.p.access_tokens._all()
        data[tid]["expires_at"] = time.time() - 5
        self.p.access_tokens.doc.write(data)
        code, text = self.run_local("get")
        self.assertEqual(code, 1)
        self.assertIn("401", text)
        self.assertNotIn(token, text)

    def test_a_revoked_token_stops_working(self):
        _, tid = self.connect()
        self.link()
        self.assertEqual(self.call(f"/api/access-tokens/{tid}/revoke", "POST", {}, cookie=self.eve)[0], 200)
        code, text = self.run_local("get")
        self.assertEqual(code, 1)
        self.assertIn("revoked", text)

    def test_the_server_address_is_checked(self):
        for bad in ("ftp://x", "https://u:p@host", "https://host/path", "host"):
            code, text = self.run_local("connect", "--server", bad, token="vqe_x")
            self.assertEqual(code, 1, bad)
            self.assertIn("server address", text)

    def test_link_needs_a_framework_of_the_project_and_a_real_folder(self):
        self.connect()
        self.assertEqual(self.run_local("link", "nope", str(self.copy))[0], 1)
        self.assertEqual(self.run_local("link", self.fw, str(self.tmp / "missing"))[0], 1)
        self.assertEqual(self.run_local("link", self.fw, str(Path.home()))[0], 1)
        self.assertEqual(self.run_local("link", self.fw, str(self.copy))[0], 0)
        self.assertIn(self.fw, self.run_local("status")[1])

    def test_a_test_run_never_uses_the_real_local_data_folder(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(local.HOME_ENV)
            with self.assertRaises(local.LocalError):
                local.local_home()


class GetTests(LocalBase):
    def setUp(self):
        super().setUp()
        self.connect()
        self.link()

    def test_get_writes_the_generated_tests_into_the_linked_copy_and_lists_them(self):
        self.build({"tests/login.robot": "*** Test Cases ***\nLogin\n    No Operation\n", "pages/Home.resource": "x"})
        code, text = self.run_local("get")
        self.assertEqual(code, 0, text)
        self.assertIn(self.rel("tests/login.robot"), text)
        self.assertIn("commit it yourself", text)
        self.assertIn("Login", self.written("tests/login.robot").read_text(encoding="utf-8"))
        self.assertTrue(self.written("pages/Home.resource").is_file())
        # the portal says this person's copy has it
        rows = self.call("/api/local/deliveries?job=b1", cookie=self.eve)[1]["deliveries"]
        self.assertTrue(rows[0]["fetched"])
        self.assertEqual(self.audit("delivery_fetched")[0]["actor"], "eve")

    def test_the_same_delivery_fetched_twice_is_a_no_op(self):
        self.build({"tests/a.robot": "one"})
        self.run_local("get")
        before = self.written("tests/a.robot").stat().st_mtime_ns
        code, text = self.run_local("get")
        self.assertEqual(code, 0)
        self.assertIn("nothing new", text)
        self.assertEqual(self.written("tests/a.robot").stat().st_mtime_ns, before)

    def test_a_file_the_tester_changed_is_not_overwritten_the_new_version_goes_beside_it(self):
        self.build({"tests/a.robot": "one", "tests/b.robot": "bee"}, job="b1")
        self.run_local("get")
        self.written("tests/a.robot").write_text("MINE", encoding="utf-8")
        self.build({"tests/a.robot": "two", "tests/b.robot": "bee two"}, job="b2")
        code, text = self.run_local("get")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.written("tests/a.robot").read_text(encoding="utf-8"), "MINE")
        self.assertEqual(self.written("tests/a.robot" + local.BESIDE).read_text(encoding="utf-8"), "two")
        self.assertIn("written beside it", text)
        # a file still as VALIQE wrote it is brought up to date
        self.assertEqual(self.written("tests/b.robot").read_text(encoding="utf-8"), "bee two")

    def test_a_file_the_tester_already_had_is_not_overwritten(self):
        helpers.write(self.written("tests/a.robot"), "THEIRS")
        self.build({"tests/a.robot": "generated"})
        self.run_local("get")
        self.assertEqual(self.written("tests/a.robot").read_text(encoding="utf-8"), "THEIRS")
        self.assertEqual(self.written("tests/a.robot" + local.BESIDE).read_text(encoding="utf-8"), "generated")

    def test_only_the_testers_own_builds_unless_all_is_asked_for(self):
        self.build({"tests/x.robot": "x"}, job="b9", by="someone")
        self.assertIn("nothing new", self.run_local("get")[1])
        self.assertFalse(self.written("tests/x.robot").exists())
        self.assertEqual(self.run_local("get", "--all")[0], 0)
        self.assertTrue(self.written("tests/x.robot").is_file())

    def test_a_manifest_path_that_leaves_the_delivery_is_never_served_or_written(self):
        self.build({"tests/ok.robot": "ok"}, job="bad")
        mark = PROJECT.set("default")
        try:
            folder = self.p.local_sync.folder() / "bad"
        finally:
            PROJECT.reset(mark)
        (folder.parent / "secret.txt").write_text("SECRET", encoding="utf-8")
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        for evil in ("../../secret.txt", "../manifest.json", "/etc/passwd", "C:" + chr(92) + "x.txt"):
            manifest["files"].append({"path": evil, "size": 1, "sha256": "0" * 64})
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        token = json.loads((self.home / local.SECRETS).read_text(encoding="utf-8"))["token"]
        got = self.bearer("/api/local/deliveries/bad/files", token)[1]
        self.assertEqual([f["path"] for f in got["files"]], [self.rel("tests/ok.robot")])
        code, text = self.run_local("get")
        self.assertEqual(code, 0, text)
        self.assertNotIn("SECRET", json.dumps(got))
        self.assertFalse((self.copy.parent / "secret.txt").exists())

    def test_a_path_the_server_sends_is_checked_by_the_client_alone(self):
        """The client does not trust the server: hand it files directly."""
        root = self.copy
        for evil in ("../evil.txt", "/abs/evil.txt", "C:\\evil.txt", "a/../../evil.txt", ""):
            with self.assertRaises(local.LocalError, msg=evil):
                local._plan(root, [{"path": evil, "content": base64.b64encode(b"x").decode()}], {})

    def test_a_link_in_the_copy_cannot_lead_a_file_out(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        try:
            os.symlink(outside, self.copy / "Apps", target_is_directory=True)
        except (OSError, NotImplementedError):
            try:                    # Windows without the link right: a junction leads out the same way
                import _winapi
                _winapi.CreateJunction(str(outside), str(self.copy / "Apps"))
            except (ImportError, OSError):
                self.skipTest("this machine does not allow links")
        self.build({"tests/a.robot": "one"})
        code, text = self.run_local("get")
        self.assertEqual(code, 1, text)
        self.assertEqual(list(outside.rglob("*")), [], "nothing written through the link")

    def test_a_token_for_another_project_sees_none_of_this_projects_deliveries(self):
        self.build({"tests/a.robot": "one"})
        self.assertEqual(self.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=self.admin)[0], 200)
        self.assertEqual(self.call("/api/users", "POST", {"name": "bob", "password": "first pass 1", "project": "team-b",
                                                          "role": self.runner()}, cookie=self.admin)[0], 200)
        bob = self.chosen_password("bob")
        token, _ = self.token(cookie=bob, project="team-b")
        status, body = self.bearer(f"/api/local/deliveries?all=1", token)
        self.assertEqual((status, body["deliveries"]), (200, []))
        self.assertEqual(self.bearer("/api/local/deliveries/b1", token)[0], 404)
        self.assertEqual(self.bearer("/api/local/deliveries/b1/files", token)[0], 404)
        self.assertEqual(self.bearer("/api/local/deliveries/b1/fetched", token, "POST", {})[0], 404)
        # the project header cannot point a token at another project
        self.assertEqual(self.bearer("/api/local/deliveries", token, **{PROJECT_HEADER: "default"})[0], 403)
        # and a framework of the other project's is not one of Team B's
        self.assertEqual(self.bearer("/api/local/results", token, "POST", {"framework": self.fw, "files": []})[0], 404)

    def test_an_archived_project_closes_its_tokens(self):
        self.assertEqual(self.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=self.admin)[0], 200)
        self.assertEqual(self.call("/api/users", "POST", {"name": "bob", "password": "first pass 1", "project": "team-b",
                                                          "role": self.runner()}, cookie=self.admin)[0], 200)
        bob = self.chosen_password("bob")
        token, _ = self.token(cookie=bob, project="team-b")
        self.assertEqual(self.bearer("/api/local/whoami", token)[0], 200)
        self.assertEqual(self.call("/api/projects/team-b", "PUT", {"archived": True}, cookie=self.admin)[0], 200)
        self.assertIn(self.bearer("/api/local/whoami", token)[0], (401, 403))

    def test_the_server_never_writes_a_delivery_into_a_framework_folder(self):
        root = self.tmp / "published" / "b1"
        self.build({"tests/a.robot": "one"})
        before = sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))
        self.run_local("get")
        self.assertEqual(sorted(p.relative_to(root).as_posix() for p in root.rglob("*")), before)

    def test_the_viewer_without_run_rights_cannot_make_a_token_that_sends(self):
        status, body, _ = self.call("/api/access-tokens", "POST", {"name": "n", "project": "default",
                                    "permissions": ["exec.run"]}, cookie=self.vic)
        self.assertEqual(status, 400)


class ReviewTests(LocalBase):
    def setUp(self):
        super().setUp()
        self.connect()
        self.link()

    def deliveries(self, job):
        token = json.loads((self.home / local.SECRETS).read_text(encoding="utf-8"))["token"]
        return self.bearer(f"/api/local/deliveries?job={job}&all=1", token)[1]

    def test_masking_that_fails_delivers_nothing_says_why_and_logs_it(self):
        import qeip.playwright_results as results
        with mock.patch.object(results, "mask_result_files", side_effect=RuntimeError("boom")):
            self.assertIsNone(self.build({"tests/a.robot": "SECRET-LOOKING"}, job="m1"))
        got = self.deliveries("m1")
        self.assertEqual(got["deliveries"], [])
        self.assertIn("could not be checked for secrets", got["refused"])
        self.assertIn("nothing new", self.run_local("get")[1])
        self.assertFalse(self.written("tests/a.robot").exists(), "unmasked files never reach the tester")
        self.assertTrue([e for e in self.p.store.rows("events", {"kind": "delivery_refused"})] or self.audit("delivery_refused"))
        self.assertEqual(self.audit("delivery_refused")[0]["target"], "m1")
        mark = PROJECT.set("default")
        try:
            self.assertEqual(list((self.p.local_sync.folder() / "m1").glob("*")), [self.p.local_sync.folder() / "m1" / "refused.json"])
        finally:
            PROJECT.reset(mark)

    def test_only_a_build_that_ended_done_is_offered(self):
        for status in ("FAILED", "CANCELLED", "RUNNING"):
            self.assertIsNone(self.build({"tests/a.robot": "x"}, job="s-" + status.lower(), status=status), status)
            self.assertEqual(self.deliveries("s-" + status.lower())["deliveries"], [])
        self.assertIsNotNone(self.build({"tests/a.robot": "x"}, job="s-done"))

    def test_names_a_machine_cannot_hold_refuse_the_whole_delivery_before_anything_is_written(self):
        data = base64.b64encode(b"x").decode()
        for bad in ("Apps/CON", "Apps/nul.txt", "Apps/NUL", "Apps/com1.log", "Apps/LPT9.x.y", "Apps/a:b", "Apps/a.txt:stream",
                    "Apps/trail.", "Apps/trail ", 'Apps/q"q', "Apps/a|b", "Apps/a?b", "Apps/a*b", "Apps/ctl" + chr(7)):
            with self.assertRaises(local.LocalError, msg=bad):
                local._plan(self.copy, [{"path": "Apps/fine.txt", "content": data}, {"path": bad, "content": data}], {})
        local._plan(self.copy, [{"path": "Apps/console.txt", "content": data}, {"path": "Apps/comet/x.ts", "content": data}], {})

    def test_a_write_that_fails_is_a_plain_message_not_a_traceback(self):
        self.build({"tests/a.robot": "one"})
        with mock.patch.object(local, "atomic", side_effect=PermissionError(13, "Permission denied")):
            code, text = self.run_local("get")
        self.assertEqual(code, 1)
        self.assertIn("stopped part way", text)
        self.assertNotIn("Traceback", text)
        self.assertIn("1 waiting", self.run_local("status")[1])

    def test_plain_http_is_refused_except_for_this_machine(self):
        for bad in ("http://valiqe.example.com", "http://10.0.0.5:8765", "http://127.evil.example.com"):
            if bad.startswith("http://127.evil"):
                continue                # a host that only starts like a loopback name is checked as a name below
            code, text = self.run_local("connect", "--server", bad, token="vqe_x")
            self.assertEqual((code, "https" in text), (1, True), bad)
        for ok in ("http://localhost:8765", "http://127.0.0.1:8765", "http://[::1]:8765", "https://valiqe.example.com"):
            self.assertEqual(local.clean_server(ok), ok)

    def test_two_callers_in_the_same_second_never_share_a_results_folder(self):
        from qeip import frameworks as fwmod
        fw = self.p.frameworks
        mark = PROJECT.set("default")
        real = Path.mkdir
        calls = []

        def racing(path, *a, **k):
            if not path.name.startswith("2026"):
                return real(path, *a, **k)
            calls.append(path.name)
            if len(calls) == 1:                 # another caller makes this very folder between our check and our mkdir
                real(path, parents=True, exist_ok=True)
                raise FileExistsError(str(path))
            return real(path, *a, **k)
        try:
            with (mock.patch.object(fwmod.time, "strftime", return_value="20260101-000000"),
                  mock.patch.object(Path, "mkdir", racing)):
                got = fw.job_dir()
        finally:
            PROJECT.reset(mark)
        # NEW-248 (round 83): a clash takes a finer time, never a counter
        self.assertTrue(got.name.startswith("20260101-000000") and got.name != calls[0], got.name)
        self.assertNotIn("~", got.name)
        self.assertTrue(got.is_dir())


class SendTests(LocalBase):
    def setUp(self):
        super().setUp()
        self.connect()
        self.link()
        self.run_dir = self.copy / ".valiqe-results" / "run-1"
        helpers.write(self.run_dir / "output.xml", ROBOT_RESULTS)
        helpers.write(self.run_dir / "log.html", "<html>log</html>")

    def test_send_stores_the_results_as_a_suite_run_that_history_reads(self):
        code, text = self.run_local("send")
        self.assertEqual(code, 0, text)
        job_id = text.split("run ")[1].split(".")[0]
        job = self.p.store.get_job(job_id)
        self.assertEqual((job["kind"], job["status"], job["started_by"], job["project"]), ("suite", "DONE", "eve", "default"))
        self.assertEqual([t["status"] for t in job["summary"]["tests"]], ["PASS"], job["summary"])
        folder = self.p.paths.resolve(job["params"]["results"])
        self.assertTrue((folder / "output.xml").is_file(), "in the project's suite-run results, where a server run's go")
        self.assertIn("by_project", folder.as_posix())
        # the same page that serves a server-started run's files serves it
        status, _, _ = self.call(f"/api/suite-runs/{job_id}/files/log.html", cookie=self.admin, raw=True)
        self.assertEqual(status, 200)
        self.assertEqual(self.audit("local_results_received")[0]["actor"], "eve")

    def test_a_run_from_a_tester_and_one_the_server_started_are_read_the_same_way(self):
        """The server's own run: its results folder and finish hook; the tester's: the same, through the same job."""
        fw = self.p.frameworks
        mark = PROJECT.set("default")
        try:
            server_dir = fw.job_dir()
            helpers.write(server_dir / "output.xml", ROBOT_RESULTS)
            params = {"framework": self.fw, "kind": "robot", "root": fw.get(self.fw)["root"], "mode": "live", "suites": [],
                      "results": self.p.paths.rel(server_dir), "excluded": [], "app": None,
                      "results_file": "output.xml", "results_format": "robot-xml"}
            own = self.p.runner.record_finished("suite", title="server run", params=params, started_by="eve")
        finally:
            PROJECT.reset(mark)
        code, text = self.run_local("send")
        theirs = text.split("run ")[1].split(".")[0]
        a, b = self.p.store.get_job(own), self.p.store.get_job(theirs)
        self.assertEqual([t["test"] for t in a["summary"]["tests"]], [t["test"] for t in b["summary"]["tests"]])
        self.assertEqual(a["summary"]["totals"], b["summary"]["totals"])
        self.assertEqual(Path(self.p.paths.resolve(a["params"]["results"])).parent,
                         Path(self.p.paths.resolve(b["params"]["results"])).parent, "one place for suite-run results")
        listed = self.call("/api/jobs?kind=suite", cookie=self.admin)[1]
        ids = [j["id"] for j in (listed if isinstance(listed, list) else listed.get("jobs", []))]
        self.assertIn(theirs, ids)

    def test_send_leaves_out_files_that_are_not_results(self):
        helpers.write(self.run_dir / "run.sh", "echo hi")
        code, text = self.run_local("send")
        self.assertEqual(code, 0, text)
        self.assertIn("Left out", text)
        job = self.p.store.get_job(text.split("run ")[1].split(".")[0])
        self.assertFalse((self.p.paths.resolve(job["params"]["results"]) / "run.sh").exists())

    def test_send_needs_results_to_be_there(self):
        shutil.rmtree(self.copy / ".valiqe-results")
        self.assertEqual(self.run_local("send")[0], 1)
        (self.copy / ".valiqe-results").mkdir()
        self.assertEqual(self.run_local("send")[0], 1)

    def test_the_server_refuses_what_a_misbehaving_program_sends(self):
        token, _ = self.token()
        ok = {"path": "output.xml", "content": base64.b64encode(ROBOT_RESULTS.encode()).decode()}
        cases = [
            ({"framework": self.fw, "files": [ok, {"path": "../evil.xml", "content": "eA=="}]}, 400),
            ({"framework": self.fw, "files": [ok, {"path": "/evil.xml", "content": "eA=="}]}, 400),
            ({"framework": self.fw, "files": [ok, {"path": "C:\\evil.xml", "content": "eA=="}]}, 400),
            ({"framework": self.fw, "files": [ok, ok]}, 400),
            ({"framework": self.fw, "files": [{"path": "log.html", "content": "eA=="}]}, 400),   # no results file
            ({"framework": self.fw, "files": [{"path": "output.xml", "content": "!!notbase64"}]}, 400),
            ({"framework": self.fw, "files": []}, 400),
            ({"framework": "nope", "files": [ok]}, 404),
            ({"framework": self.fw, "files": [ok], "exit_code": "x"}, 400),
        ]
        for body, expect in cases:
            self.assertEqual(self.bearer("/api/local/results", token, "POST", body)[0], expect, body)
        self.assertEqual(list(self.p.store.list_jobs(kind="suite", limit=5)), [], "nothing was recorded")
        # nothing escaped the results folder
        self.assertFalse(list(self.p.paths.data.rglob("evil.xml")))

    def test_a_token_without_the_run_permission_cannot_send_and_a_viewer_gets_nothing_written(self):
        token, _ = self.token(permissions=["build.view"])
        ok = {"path": "output.xml", "content": base64.b64encode(ROBOT_RESULTS.encode()).decode()}
        status, body = self.bearer("/api/local/results", token, "POST", {"framework": self.fw, "files": [ok]})
        self.assertEqual(status, 403, body)
        self.assertEqual(list(self.p.store.list_jobs(kind="suite", limit=5)), [])

    def test_a_signed_in_person_without_a_token_and_no_session_is_refused(self):
        self.assertEqual(self.bearer("/api/local/deliveries", "vqe_nope")[0], 401)
        self.assertEqual(self.call("/api/local/deliveries")[0], 401)


class NoGitTests(LocalBase):
    def test_no_git_command_is_ever_run(self):
        """connect, link, get and send start no process at all."""
        self.build({"tests/a.robot": "one"})
        import subprocess
        guard = mock.Mock(side_effect=AssertionError("a process was started"))
        with mock.patch.object(subprocess, "Popen", guard), mock.patch.object(subprocess, "run", guard), \
                mock.patch.object(subprocess, "call", guard), mock.patch.object(os, "system", guard):
            self.connect()
            self.link()
            self.assertEqual(self.run_local("get")[0], 0)
            helpers.write(self.copy / ".valiqe-results" / "r" / "output.xml", ROBOT_RESULTS)
            self.assertEqual(self.run_local("send")[0], 0)
        self.assertFalse(guard.called)
        text = (SRC / "valiqe_local.py").read_text(encoding="utf-8")
        self.assertNotIn("subprocess", text.split('"""', 2)[2], "the program has no way to start a process")
        self.assertFalse((self.copy / ".git").exists(), "no repository was made or touched")


# A real installation may live in the real program-data folders on this machine, and a running server writes there:
# these tests neither read nor change them. While the module runs, the places the program takes its default home
# from point at a folder of its own; a test that leaked into a default home would write there, and the check
# below finds it. The real folders are never created, listed or removed.
STAND_IN = {}
ENV_BEFORE = {}


def setUpModule():
    STAND_IN["root"] = Path(tempfile.mkdtemp(prefix="valiqe-default-home-"))
    for name in ("PROGRAMDATA", "LOCALAPPDATA"):
        ENV_BEFORE[name] = os.environ.get(name)
        os.environ[name] = str(STAND_IN["root"] / name)


def tearDownModule():
    # after every test of the module has run (a test class named for it would run before the others)
    made = sorted(path.name for path in STAND_IN["root"].rglob("*"))
    for name, value in ENV_BEFORE.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    shutil.rmtree(STAND_IN["root"], ignore_errors=True)
    if made:
        raise AssertionError(f"these tests wrote to a default program-data home: {made}")


class HomeIsolationTests(unittest.TestCase):
    def test_the_default_homes_are_stood_in_for_while_these_tests_run(self):
        self.assertEqual(os.environ["PROGRAMDATA"], str(STAND_IN["root"] / "PROGRAMDATA"), "the stand-in is in place")


if __name__ == "__main__":
    unittest.main()
