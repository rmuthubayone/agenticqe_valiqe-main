"""
Upgrade and operations (GAP-95 and following): jobs in flight over a restart, maintenance mode, and the rest of the
upgrade path.

Run (agent/intelligence/tests):
    python -m unittest test_upgrade_ops -v
"""

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import helpers  # noqa: F401
from qeip.jobs import JobRunner
from qeip.store import Store
from test_identity import Server


class LostJobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "db.sqlite")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_a_job_left_running_has_its_results_read_by_the_finish_hooks(self):    # GAP-95
        job_id = self.store.create_job("check")
        self.store.update_job(job_id, status="RUNNING")
        runner = JobRunner(self.store, Path(self.tmp.name) / "logs")
        seen = []
        try:
            runner.add_finish_hook("check", lambda job: seen.append((job["id"], job["status"])))
            self.assertEqual(seen, [], "nothing runs before the hooks are added")
            self.assertEqual(runner.read_lost(), [job_id])
            self.assertEqual(seen, [(job_id, "FAILED")])
            self.assertEqual(runner.read_lost(), [], "once")
        finally:
            runner.stop()

    def test_a_queued_job_is_not_read_as_lost(self):
        job_id = self.store.create_job("check")
        runner = JobRunner(self.store, Path(self.tmp.name) / "logs")
        try:
            self.assertEqual(runner.read_lost(), [])
        finally:
            runner.stop()

    def test_drain_holds_new_jobs_and_says_when_it_is_safe_to_stop(self):
        runner = JobRunner(self.store, Path(self.tmp.name) / "logs")
        try:
            self.assertEqual(runner.drain(True), [])
            job = runner.submit("check", [sys.executable, "-c", "print(1)"], cwd=self.tmp.name)
            time.sleep(1.0)
            self.assertEqual(self.store.get_job(job)["status"], "QUEUED", "held while draining")
            runner.drain(True)                                    # twice is still one pause
            runner.drain(False)
            deadline = time.time() + 20
            while time.time() < deadline and self.store.get_job(job)["status"] != "DONE":
                time.sleep(0.1)
            self.assertEqual(self.store.get_job(job)["status"], "DONE", "starts after maintenance ends")
        finally:
            runner.stop()


class MaintenanceRouteTests(Server):
    def test_maintenance_switch_shows_in_health_and_needs_an_administrator(self):    # GAP-95
        status, body, _ = self.call("/api/maintenance", "POST", {"on": True}, cookie=self.admin)
        self.assertEqual((status, body["maintenance"], body["safe_to_stop"]), (200, True, True))
        _, health, _ = self.call("/api/health/detail", cookie=self.admin)
        runner = [c for c in health["checks"] if c["id"] == "runner"][0]
        self.assertEqual(runner["status"], "WARN")
        self.assertIn("maintenance mode", runner["detail"])
        self.assertEqual(self.call("/api/maintenance", "POST", {"on": "yes"}, cookie=self.admin)[0], 400)
        self.assertIn(self.call("/api/maintenance", "POST", {"on": False})[0], (401, 403), "not signed in")
        status, body, _ = self.call("/api/maintenance", "POST", {"on": False}, cookie=self.admin)
        self.assertFalse(body["maintenance"])
        self.assertFalse(self.p.runner._paused)


class WayBackTests(unittest.TestCase):
    """GAP-92: the copy made before an upgrade is checked, has the JSON state beside it, is listed, pruned and put back."""

    def setUp(self):
        from test_schema_upgrade import old_database
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / "data"
        self.path = self.data / "qeip.sqlite"
        old_database(self.path)
        (self.data / "projects.json").write_text('{"old": true}', encoding="utf-8")

    def upgrade(self):
        s = Store(self.path, allow_migrate=True)
        try:
            return s.last_backup
        finally:
            s.close()

    def test_the_copy_is_checked_and_holds_the_state_files(self):
        import zipfile
        from qeip import upgrade
        copy = self.upgrade()
        self.assertIsNone(upgrade.integrity(copy))
        with zipfile.ZipFile(upgrade.state_zip_of(copy)) as z:
            self.assertEqual(z.read("projects.json"), b'{"old": true}')
        self.assertEqual([c["name"] for c in upgrade.copies(self.data)], [copy.name])
        self.assertTrue(upgrade.copies(self.data)[0]["state"])

    def test_a_copy_that_fails_its_check_stops_the_upgrade(self):
        from unittest import mock
        with mock.patch("qeip.upgrade.integrity", return_value="page 3 is damaged"):
            with self.assertRaises(RuntimeError) as caught:
                Store(self.path, allow_migrate=True)
        self.assertIn("integrity check", str(caught.exception))
        self.assertEqual(list(self.data.glob("*.bak")), [], "the bad copy is not left as a way back")

    def test_prune_keeps_the_newest_copies(self):
        from qeip import upgrade
        for stamp in ("20261101-000000", "20261102-000000", "20261103-000000"):
            (self.data / f"qeip.v2-{stamp}.bak").write_bytes(b"x")
            (self.data / f"qeip.v2-{stamp}.state.zip").write_bytes(b"x")
        gone = upgrade.prune(self.data, keep=2)
        self.assertEqual(sorted(gone), ["qeip.v2-20261101-000000.bak", "qeip.v2-20261101-000000.state.zip"])
        self.assertEqual(len(upgrade.copies(self.data)), 2)

    def test_rollback_puts_the_old_database_and_state_back_and_drops_wal_files(self):
        from qeip import upgrade
        from qeip.config import Paths
        copy = self.upgrade()
        (self.data / "projects.json").write_text('{"old": false}', encoding="utf-8")     # the new version changed it
        (self.data / "qeip.sqlite-wal").write_bytes(b"stale")
        (self.data / "qeip.sqlite-shm").write_bytes(b"stale")

        class P:
            data = self.data
        said = upgrade.rollback(P, copy.name)
        self.assertIn("Start the older VALIQE", said)
        self.assertEqual((self.data / "projects.json").read_text(encoding="utf-8"), '{"old": true}')
        self.assertFalse((self.data / "qeip.sqlite-wal").exists() or (self.data / "qeip.sqlite-shm").exists())
        import sqlite3
        db = sqlite3.connect(str(self.path))
        self.assertEqual(db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "1")
        db.close()
        kept = list(self.data.glob("qeip.replaced-*/projects.json"))
        self.assertEqual(len(kept), 1, "what was replaced is kept")

    def test_rollback_refuses_a_damaged_copy_a_missing_one_and_a_path(self):
        from qeip import upgrade
        bad = self.data / "qeip.v1-20261101-000000.bak"
        bad.write_bytes(b"this is not a database" * 100)

        class P:
            data = self.data
        before = self.path.read_bytes()
        for name in (bad.name, "qeip.v9-20261101-000000.bak", "../qeip.sqlite", None):
            with self.assertRaises(ValueError):
                upgrade.rollback(P, name)
        self.assertEqual(self.path.read_bytes(), before, "nothing was changed")


class UpgradeCopiesListedTests(Server):
    def test_the_backups_screen_lists_the_pre_upgrade_copies(self):
        (self.paths.data / "qeip.v1-20261101-000000.bak").write_bytes(b"x")
        _, body, _ = self.call("/api/backups", cookie=self.admin)
        self.assertEqual([c["name"] for c in body["upgrade_copies"]], ["qeip.v1-20261101-000000.bak"])


class StateVersionTests(unittest.TestCase):
    """GAP-93: the JSON state files carry a version, are migrated in order, and a newer one is refused."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)

    def test_an_unversioned_folder_becomes_the_baseline(self):
        from qeip import state_version
        self.assertEqual(state_version.apply(self.data), [])
        self.assertEqual(state_version.read(self.data), state_version.STATE_VERSION)

    def test_migrations_run_in_order_after_a_copy_and_the_version_follows_each(self):
        import json
        from qeip import state_version
        (self.data / "projects.json").write_text('{"a": 1}', encoding="utf-8")
        (self.data / "state_version.json").write_text('{"version": 1}', encoding="utf-8")

        def two(d):
            data = json.loads((d / "projects.json").read_text(encoding="utf-8"))
            data["two"] = True
            (d / "projects.json").write_text(json.dumps(data), encoding="utf-8")

        def three(d):
            data = json.loads((d / "projects.json").read_text(encoding="utf-8"))
            assert data.get("two"), "runs after two"
            data["three"] = True
            (d / "projects.json").write_text(json.dumps(data), encoding="utf-8")
        done = state_version.apply(self.data, migrations=[(3, "three", three), (2, "two", two)], current=3)
        self.assertEqual(done, ["two", "three"])
        self.assertEqual(json.loads((self.data / "projects.json").read_text(encoding="utf-8")),
                         {"a": 1, "two": True, "three": True})
        self.assertEqual(state_version.read(self.data), 3)
        self.assertEqual(len(list(self.data.glob("qeip.state-v1-*.zip"))), 1, "the old files are kept first")
        self.assertEqual(state_version.apply(self.data, migrations=[(2, "two", two)], current=3), [], "once")

    def test_a_newer_folder_is_refused_and_left_alone(self):
        from qeip import state_version
        (self.data / "state_version.json").write_text('{"version": 99}', encoding="utf-8")
        with self.assertRaises(state_version.StateNewer):
            state_version.apply(self.data)
        self.assertEqual(state_version.read(self.data), 99)
        (self.data / "state_version.json").write_text("not json", encoding="utf-8")
        with self.assertRaises(state_version.StateNewer):
            state_version.apply(self.data)

    def test_the_platform_refuses_to_start_on_newer_state(self):
        helpers_repo = helpers.temp_repo()
        paths = helpers_repo.__enter__()
        try:
            (paths.data / "state_version.json").write_text('{"version": 99}', encoding="utf-8")
            from qeip.platform import Platform
            from qeip import state_version
            with self.assertRaises(state_version.StateNewer):
                Platform(paths, start_threads=False)
        finally:
            helpers_repo.__exit__(None, None, None)


class StateVersionBackupTests(Server):
    def make(self):
        status, body, _ = self.call("/api/backups", "POST", {}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        name = body["backup"]["name"]
        return name, self.p.backups.path_of(name)

    @staticmethod
    def rewrite(path, change):
        import zipfile
        with zipfile.ZipFile(path) as z:
            files = {n: z.read(n) for n in z.namelist()}
        change(files)
        with zipfile.ZipFile(path, "w") as z:
            for n, data in files.items():
                z.writestr(n, data)

    def test_a_backup_records_the_version_and_a_restore_brings_older_files_forward(self):
        import json
        import zipfile
        from qeip import state_version
        name, path = self.make()
        with zipfile.ZipFile(path) as z:
            self.assertEqual(json.loads(z.read("manifest.json"))["state_version"], state_version.STATE_VERSION)
        self.rewrite(path, lambda files: files.update({"data/state_version.json": b'{"version": 0}'}))
        ran = []
        before = state_version.MIGRATIONS[:]
        state_version.MIGRATIONS[:] = [(state_version.STATE_VERSION, "again", lambda d: ran.append(1))]
        try:
            status, out, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
            self.assertEqual(status, 200, out)
            self.assertEqual(ran, [1], "the migration ran after the restore")
        finally:
            state_version.MIGRATIONS[:] = before

    def test_a_restore_runs_the_migrations_on_the_restored_projects_only(self):      # NEW-216
        from qeip import state_version
        name, path = self.make()
        self.p.paths.data.joinpath("workspaces", "later").mkdir(parents=True)        # a project made after the backup
        self.rewrite(path, lambda files: files.update({
            "data/state_version.json": b'{"version": 0}',
            "data/workspaces/early/crawl_configs/a.json": b"{}",
            "config/environments.other.json": b"{}",
            "config/environments.x.secrets.json": b"{}"}))        # not a project: a secrets file's name
        seen = []
        before = state_version.MIGRATIONS[:]
        state_version.MIGRATIONS[:] = [(state_version.STATE_VERSION, "again", lambda d, projects=None: seen.append(projects))]
        try:
            status, out, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
            self.assertEqual(status, 200, out)
        finally:
            state_version.MIGRATIONS[:] = before
        self.assertEqual(seen, [{"early", "other"}], "no later project, no 'x.secrets'")

    def _old_format(self, files, keep_database=True):
        """The backup as an installation from before the per-project settings files made it: one shared file."""
        for n in [n for n in files if n.startswith("config/environments.") or (not keep_database and n.startswith("database/"))]:
            files.pop(n)
        files.update({"config/environments.json": b"{}", "data/state_version.json": b'{"version": 0}'})

    def _restore_seeing_projects(self, name):
        from qeip import state_version
        seen = []
        before = state_version.MIGRATIONS[:]
        state_version.MIGRATIONS[:] = [(state_version.STATE_VERSION, "again", lambda d, projects=None: seen.append(projects))]
        try:
            return self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin), seen
        finally:
            state_version.MIGRATIONS[:] = before

    def test_an_old_format_backup_migrates_every_project_its_database_lists(self):      # NEW-221
        self.p.projects.create("Early project")
        name, path = self.make()                         # its database lists the project; the zip holds none of its files
        self.p.projects.create("Later project")          # made after the backup
        self.rewrite(path, self._old_format)
        (status, out, _), seen = self._restore_seeing_projects(name)
        self.assertEqual(status, 200, out)
        self.assertEqual(len(seen), 1)
        self.assertIn("early-project", seen[0], "a project the backup's database lists")
        self.assertNotIn("later-project", seen[0], "never one made after the backup")
        self.assertEqual(out["migration_left_alone"], [])

    def test_an_old_format_backup_without_a_database_says_which_projects_were_left_alone(self):      # NEW-221
        name, path = self.make()
        (self.p.paths.data / "workspaces" / "kept").mkdir(parents=True)
        self.rewrite(path, lambda files: (self._old_format(files, keep_database=False),
                                          files.update({"data/workspaces/early/crawl_configs/a.json": b"{}"})))
        (status, out, _), seen = self._restore_seeing_projects(name)
        self.assertEqual(status, 200, out)
        self.assertEqual(seen, [{"early"}])
        self.assertEqual(out["migration_left_alone"], ["kept"])

    def test_a_secrets_like_file_name_is_no_project(self):
        from qeip import backup
        for member, ok in (("config/environments.bank.json", True), ("config/environments.x.secrets.json", False),
                           ("config/environments.a/b.json", False), ("config/environments..json", False)):
            self.assertEqual(bool(backup.PROJECT_MEMBER.fullmatch(member)), ok, member)

    def test_a_backup_from_newer_state_files_is_refused(self):
        import json
        name, path = self.make()

        def newer(files):
            manifest = json.loads(files["manifest.json"])
            manifest["state_version"] = 99
            files["manifest.json"] = json.dumps(manifest).encode()
        self.rewrite(path, newer)
        status, out, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
        self.assertEqual(status, 400, out)


class MissingFoldersTests(Server):
    """GAP-98: folders of another machine are listed, after a restore and on the health detail."""

    def gone(self):
        status, body, _ = self.call("/api/paths/check", cookie=self.admin)
        self.assertEqual(status, 200, body)
        return body["missing"]

    def test_nothing_is_missing_on_a_fresh_install(self):
        self.assertEqual(self.gone(), [])

    def test_a_workspace_framework_and_scenario_folder_from_another_machine_are_listed(self):
        import json
        old = "Z:/old-machine/frameworks"
        self.p.settings.save({"frameworks.workspace": old})
        (self.paths.data / "frameworks.json").write_text(
            json.dumps({"added": [{"name": "legacy", "root": "Z:/old-machine/legacy"}]}), encoding="utf-8")
        self.p.frameworks._cache = None
        projects = self.p.store.doc_get("projects")[0]
        next(iter(projects.values()))["scenario_folder"] = "Z:/old-machine/scenarios"
        self.p.store.doc_put("projects", projects)
        self.p.projects._cache = None
        found = {(g["kind"], g["name"]) for g in self.gone()}
        self.assertIn(("workspace", "Frameworks workspace folder"), found)
        self.assertIn(("framework", "legacy"), found)
        self.assertTrue(any(k == "project" for k, _ in found), found)
        _, health, _ = self.call("/api/health/detail", cookie=self.admin)
        check = [c for c in health["checks"] if c["id"] == "paths"][0]
        self.assertEqual(check["status"], "WARN")
        self.assertNotIn("old-machine", json.dumps(health), "the health detail carries a count, no path")
        self.assertIn(self.call("/api/paths/check")[0], (401, 403), "the list needs an administrator")

    def test_a_restore_says_which_folders_are_missing(self):
        self.p.settings.save({"frameworks.workspace": "Z:/old-machine/frameworks"})
        name = self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]
        status, out, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
        self.assertEqual(status, 200, out)
        self.assertEqual([m["kind"] for m in out["missing_paths"]], ["workspace"])
        kinds = [e["kind"] for e in self.p.store.rows("events")]
        self.assertIn("paths_missing", kinds)


class AgentFoldersTests(unittest.TestCase):
    """GAP-100: the folders git ignores are made on a fresh install, with a note, and never touched when they exist."""

    def test_a_fresh_install_gets_the_folders_with_a_readme_and_an_existing_one_is_left_alone(self):
        repo = helpers.temp_repo()
        paths = repo.__enter__()
        try:
            import shutil
            for name in ("input", "output", "reference"):
                shutil.rmtree(paths.agent / name, ignore_errors=True)
            (paths.agent / "input").mkdir()
            (paths.agent / "input" / "mine.txt").write_text("my test case", encoding="utf-8")
            made = paths.ensure_agent_folders()
            self.assertEqual(sorted(made), ["output", "reference"], "input existed: untouched")
            self.assertEqual(sorted(p.name for p in (paths.agent / "input").iterdir()), ["mine.txt"])
            for name in made:
                self.assertTrue((paths.agent / name / "README.md").read_text(encoding="utf-8").startswith("# "))
            self.assertEqual(paths.ensure_agent_folders(), [], "nothing more to make")
        finally:
            repo.__exit__(None, None, None)


class ServerLogTests(unittest.TestCase):
    """GAP-105: the server writes its own rotating log: requests without query, body or secrets; errors with the id."""

    def setUp(self):
        from qeip import server_log
        from qeip.web import Router, make_server
        self.server_log = server_log
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        helpers.write(Path(self.tmp.name) / "index.html", "<!doctype html><title>t</title>")
        router = Router()
        router.add("GET", "/api/ok", lambda req: {"ok": True})
        router.add("GET", "/api/item/{token}", lambda req, token: {"ok": True})
        router.add("POST", "/api/echo", lambda req: {"got": req.json()})

        def broken(req):
            raise RuntimeError("could not open C:\\private\\file.json")
        router.add("GET", "/api/broken", broken)
        self.logfile = server_log.setup(Path(self.tmp.name) / "logs", "INFO")
        self.addCleanup(server_log.close)
        self.server = make_server(router, self.tmp.name, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def get(self, path, **kw):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(self.base + path, **kw)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    def text(self):
        for handler in self.server_log.logging.getLogger("valiqe").handlers:
            handler.flush()
        return self.logfile.read_text(encoding="utf-8")

    def test_a_request_is_logged_by_its_route_without_the_query_the_token_or_the_body(self):
        import json
        self.assertEqual(self.get("/api/ok?password=hunter2")[0], 200)
        self.assertEqual(self.get("/api/item/s3cr3t-token-value")[0], 200)
        self.get("/api/echo", data=json.dumps({"pw": "bodysecret"}).encode(), method="POST",
                 headers={"Content-Type": "application/json", "Authorization": "Bearer headersecret",
                          "Cookie": "session=cookiesecret"})
        log = self.text()
        self.assertRegex(log, r"INFO [0-9a-f]{8} GET /api/ok 200 \d+ms 127\.0\.0\.1 user=-")
        self.assertIn("/api/item/{token} 200", log)
        for secret in ("hunter2", "s3cr3t-token-value", "bodysecret", "headersecret", "cookiesecret"):
            self.assertNotIn(secret, log)

    def test_an_unhandled_error_is_logged_with_the_id_the_caller_got(self):
        import json
        status, body = self.get("/api/broken")
        self.assertEqual(status, 500)
        reference = json.loads(body)["reference"]
        log = self.text()
        self.assertIn(f"ERROR [{reference}] GET /api/broken failed", log)
        self.assertIn("C:\\private\\file.json", log, "the details are in the log, not in the answer")
        self.assertNotIn("private", body.decode())

    def test_the_file_rotates_and_is_attached_once(self):
        import logging.handlers
        handler = [h for h in self.server_log.logging.getLogger("valiqe").handlers
                   if isinstance(h, logging.handlers.RotatingFileHandler)][0]
        self.assertEqual((handler.maxBytes, handler.backupCount), (5 * 1024 * 1024, 5))
        self.assertEqual(self.server_log.setup(Path(self.tmp.name) / "logs", "INFO"), self.logfile)
        self.assertEqual(len(self.server_log.logging.getLogger("valiqe").handlers), 1, "attached once")

    def test_the_cleanup_leaves_the_server_log_alone(self):
        import os
        from qeip.housekeeping import Housekeeping
        old = time.time() - 400 * 86400
        for name in ("server.log", "1234.log"):
            f = Path(self.tmp.name) / "logs" / name
            f.write_text("x", encoding="utf-8")
            os.utime(f, (old, old))

        class Fake:
            logs = Path(self.tmp.name) / "logs"

            @staticmethod
            def rel(path):
                return str(path)
        report = {"removed": {}, "freed": 0, "errors": []}
        hk = Housekeeping.__new__(Housekeeping)
        hk.paths = Fake
        hk.settings = {"retention.log_days": 30}
        hk.days = lambda key, default: 30
        hk._logs(time.time(), report)
        self.assertTrue((Path(self.tmp.name) / "logs" / "server.log").exists())
        self.assertFalse((Path(self.tmp.name) / "logs" / "1234.log").exists(), "a job log that old goes")


class GrowthTests(unittest.TestCase):
    """GAP-106: the agent's output, its .jsonl files, the ledger and a job's log are bounded."""

    def setUp(self):
        from qeip.platform import Platform
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.p = Platform(self.paths, start_threads=False)
        self.hk = self.p.housekeeping
        self.out = Path(self.paths.output)
        self.out.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def age(self, path, days):
        import os
        t = time.time() - days * 86400
        os.utime(path, (t, t))

    def test_old_output_goes_but_test_data_the_jsonl_files_and_new_work_stay(self):
        (self.out / "session-old").mkdir()
        (self.out / "session-old" / "shot.png").write_bytes(b"x")
        (self.out / "session-new").mkdir()
        (self.out / "data").mkdir()
        (self.out / "data" / "values.json").write_text("{}", encoding="utf-8")
        (self.out / "model_usage.jsonl").write_text("{}\n", encoding="utf-8")
        for name in ("session-old", "data", "model_usage.jsonl"):
            self.age(self.out / name, 400)
        report = self.hk.clean()
        self.assertTrue((self.out / "session-old").exists(), "off by default: nothing is removed")
        self.p.settings.save({"retention.output_days": 30})
        report = self.hk.clean()
        self.assertFalse((self.out / "session-old").exists())
        self.assertTrue((self.out / "session-new").exists())
        self.assertTrue((self.out / "data" / "values.json").exists(), "test data values are never removed here")
        self.assertTrue((self.out / "model_usage.jsonl").exists())
        self.assertEqual(report["removed"].get("agent_output"), 1)

    def test_nothing_is_removed_while_a_job_runs(self):
        (self.out / "session-old").mkdir()
        self.age(self.out / "session-old", 400)
        self.p.settings.save({"retention.output_days": 30})
        job = self.p.store.create_job("check")
        self.p.store.update_job(job, status="RUNNING")
        self.hk.clean()
        self.assertTrue((self.out / "session-old").exists())
        self.p.store.update_job(job, status="DONE")
        self.hk.clean()
        self.assertFalse((self.out / "session-old").exists())

    def test_a_jsonl_over_its_cap_keeps_its_newest_whole_lines(self):
        import json
        lines = [json.dumps({"n": i, "pad": "x" * 100}) for i in range(20000)]
        f = self.out / "model_usage.jsonl"
        f.write_text("\n".join(lines) + "\n", encoding="utf-8")
        size = f.stat().st_size
        self.p.settings.save({"retention.jsonl_mb": 1})
        self.hk.clean()
        self.assertLess(f.stat().st_size, 1024 * 1024)
        kept = f.read_text(encoding="utf-8").splitlines()
        self.assertEqual(json.loads(kept[-1])["n"], 19999, "the newest line is kept")
        self.assertTrue(all(json.loads(k) for k in kept), "every kept line is whole")
        self.assertLess(f.stat().st_size, size)

    def test_old_events_and_model_calls_go_and_the_audit_trail_stays(self):
        store = self.p.store
        store.event("old", "an old event")
        with store._lock:
            store._db.execute("UPDATE events SET ts = ?", (time.time() - 400 * 86400,))
            store._db.commit()
        store.event("new", "a new event")
        audit_before = len(store.rows("audit"))
        self.p.settings.save({"retention.ledger_days": 30})
        report = self.hk.clean()
        kinds = {e["kind"] for e in store.rows("events")}
        self.assertNotIn("old", kinds)
        self.assertIn("new", kinds)
        self.assertGreaterEqual(report["removed"]["ledger_rows"], 1)
        self.assertGreaterEqual(len(store.rows("audit")), audit_before)

    def test_a_job_log_stops_at_its_cap_and_says_so(self):
        import io
        from qeip.jobs import copy_masked
        source = io.BytesIO(b"".join(f"line {i}\n".encode() for i in range(1000)))
        log = io.BytesIO()
        log.close = lambda: None
        copy_masked(source, log, lambda b: b, cap=500)
        text = log.getvalue().decode()
        self.assertIn("log full", text)
        self.assertLess(len(text), 700)
        source = io.BytesIO(b"short\n")
        log = io.BytesIO()
        log.close = lambda: None
        copy_masked(source, log, lambda b: b, cap=0)
        self.assertEqual(log.getvalue(), b"short\n", "no cap, no note")

    def test_the_storage_screen_lists_the_agents_output(self):
        areas = {a["area"] for a in self.hk.usage()["areas"]}
        self.assertIn("agent_output", areas)


class BackendWatchTests(Server):
    """GAP-107: the model services are looked at on a timer; a change is an event and an alert, Claude is never called."""

    def watch(self, model_up=True, claude_found=True):
        from unittest import mock
        found = {"found": claude_found, "use_api_key": False, "api_key_set": False}
        status = {"reachable": model_up, "installed": ["m"] if model_up else [], "running": [], "base": "x"}
        return (mock.patch("qeip.service_health.ollama_status", lambda url: status),
                mock.patch.object(self.p.model_routing, "describe", return_value={"claude": found}))

    def run_check(self, **kw):
        a, b = self.watch(**kw)
        with a, b:
            return self.p.backend_watch.check()

    def kinds(self):
        return [e["kind"] for e in self.p.store.rows("events")]

    def test_a_first_look_that_finds_everything_fine_says_nothing(self):
        rows = self.run_check()
        self.assertEqual({r["id"]: r["status"] for r in rows}, {"model": "OK", "claude": "OK"})
        self.assertNotIn("backend_down", self.kinds())

    def test_going_down_and_coming_back_are_events_once_each(self):
        self.run_check()
        self.run_check(model_up=False)
        self.run_check(model_up=False)                       # still down: nothing new
        self.assertEqual(self.kinds().count("backend_down"), 1)
        self.run_check()
        self.assertEqual(self.kinds().count("backend_up"), 1)
        self.run_check(claude_found=False)
        self.assertEqual(self.kinds().count("backend_down"), 2)

    def test_a_restart_does_not_repeat_the_alert(self):
        self.run_check(model_up=False)
        self.p.backend_watch.rows = []
        self.run_check(model_up=False)
        self.assertEqual(self.kinds().count("backend_down"), 1, "the last state is kept in the database")

    def test_the_alert_goes_only_to_projects_that_said_yes_and_never_calls_claude(self):
        from unittest import mock
        pid = self.p.projects.list()[0]["id"]
        sent = []
        self.p.alerts.save(pid, {"events": {"backend_down": {"webhook": True}},
                                 "webhook": {"url": "https://hooks.example.com/x"}})
        with mock.patch.object(self.p.alerts, "_send_webhook", lambda *a: sent.append(a[1]) or "x"):
            self.run_check()
            self.run_check(model_up=False)
        self.assertEqual(len(sent), 1)
        self.assertIn("Local model is not available", sent[0])
        a, b = self.watch()
        import subprocess
        with a, b, mock.patch.object(subprocess, "run", side_effect=AssertionError("Claude was called")), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("Claude was called")):
            self.p.backend_watch.check()

    def test_the_timer_looks_only_when_the_interval_has_passed_and_can_be_switched_off(self):
        a, b = self.watch()
        with a, b:
            self.assertIsNotNone(self.p.backend_watch.tick(1000000.0))
            self.assertIsNone(self.p.backend_watch.tick(1000000.0 + 60), "inside the interval")
            self.assertIsNotNone(self.p.backend_watch.tick(1000000.0 + 601))
            self.p.settings.save({"monitor.backend_minutes": 0})
            self.assertIsNone(self.p.backend_watch.tick(2000000.0), "off")

    def test_the_last_look_is_served_to_members(self):
        a, b = self.watch()
        with a, b:
            status, body, _ = self.call("/api/backends", cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.assertEqual({r["id"] for r in body["backends"]}, {"model", "claude"})
        self.assertIn(self.call("/api/backends")[0], (401, 403))


if __name__ == "__main__":
    unittest.main()
