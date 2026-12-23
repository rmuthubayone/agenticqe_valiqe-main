"""
Backup and restore (GAP-20), over the real server in a throwaway repository: platform administrators back up the
database, settings files and pipeline folders into one archive (secrets left out unless asked, and then said so),
list backups, restore one after a confirmation (a backup of the current state first); a project is exported to a
file and imported (a new id on a clash, replaced only when asked). Audited. The real data folder is never used.

Run (agent/intelligence/tests):
    python -m unittest test_backup -v
"""

import base64
import io
import json
import shutil
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

import helpers
from test_identity import Server


class BackupTests(Server):
    def names(self, backup):
        with zipfile.ZipFile(self.p.backups.folder / backup) as z:
            return set(z.namelist())

    def test_a_backup_leaves_secrets_out_unless_asked_and_says_so(self):
        status, body, _ = self.call("/api/backups", "POST", {}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        names = self.names(body["backup"]["name"])
        self.assertIn("database/qeip.sqlite", names)
        self.assertIn("agent/crawl_configs/demo.json", names)
        self.assertIn("agent/input/test_cases/t1/test_case.json", names)
        self.assertNotIn("data/users.json", names, "the users are in the database now (ARC-50)")
        self.assertNotIn("agent/crawl_configs/demo.secrets.json", names)
        self.assertFalse(body["backup"]["secrets"])
        self.assertIn("left out", body["message"])
        for word in ("password hashes", "sessions", "settings", "pipeline folders", "sensitive"):    # UX-31
            self.assertIn(word, body["message"])
        with zipfile.ZipFile(self.p.backups.folder / body["backup"]["name"]) as z:
            notes = json.loads(z.read("manifest.json"))["contents"]
        self.assertIn("password hashes", notes, "the backup's own notes say what is inside")
        status, body, _ = self.call("/api/backups", "POST", {"secrets": True}, cookie=self.admin)
        self.assertIn("agent/crawl_configs/demo.secrets.json", self.names(body["backup"]["name"]))
        self.assertIn("holds the secrets", body["message"])
        listed = self.call("/api/backups", cookie=self.admin)[1]["backups"]
        self.assertEqual([b["secrets"] for b in listed], [True, False], "newest first, each says so")
        self.assertEqual(len(self.audit("backup_made")), 2)

    def test_the_agent_env_file_is_in_a_backup_only_when_secrets_are_asked_for(self):    # BUG-122
        (self.paths.agent / ".env").write_text("TOKEN=abc\n", encoding="utf-8")
        plain = self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]
        self.assertNotIn("agent/.env", self.names(plain))
        name = self.call("/api/backups", "POST", {"secrets": True}, cookie=self.admin)[1]["backup"]["name"]
        self.assertIn("agent/.env", self.names(name))
        (self.paths.agent / ".env").unlink()
        self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
        self.assertEqual((self.paths.agent / ".env").read_text(encoding="utf-8"), "TOKEN=abc\n")

    def test_a_job_queued_during_a_backup_starts_only_after_it(self):    # BUG-123
        import sys
        import threading
        import time
        self.p.backups.runner = self.p.runner
        seen = {}
        real = self.p.store.backup_to

        def copy(path):
            seen["job"] = self.p.runner.submit("check", [sys.executable, "-c", "print(1)"], cwd=str(self.paths.agent))
            threading.Event().wait(1.5)     # (time.sleep is stubbed here) longer than the runner's poll: it would have started by now
            seen["during"] = self.p.store.get_job(seen["job"])["status"]
            return real(path)
        self.p.store.backup_to = copy
        try:
            self.assertEqual(self.call("/api/backups", "POST", {}, cookie=self.admin)[0], 200)
        finally:
            self.p.store.backup_to = real
        self.assertEqual(seen["during"], "QUEUED")
        deadline = time.time() + 15
        while time.time() < deadline and self.p.store.get_job(seen["job"])["status"] != "DONE":
            time.sleep(0.1)
        self.assertEqual(self.p.store.get_job(seen["job"])["status"], "DONE")
        self.assertFalse(self.p.runner._paused)

    def test_a_file_the_backup_cannot_read_is_listed_and_not_counted(self):    # BUG-123
        import time
        from unittest import mock
        real = zipfile.ZipFile.write
        def locked(zf, filename, arcname=None, *a, **k):
            if arcname == "agent/crawl_configs/demo.json":
                raise PermissionError(13, "in use by another program")
            return real(zf, filename, arcname, *a, **k)
        with mock.patch.object(zipfile.ZipFile, "write", locked), mock.patch.object(time, "sleep", lambda s: None):
            status, body, _ = self.call("/api/backups", "POST", {}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        row = body["backup"]
        self.assertEqual([x["name"] for x in row["skipped"]], ["agent/crawl_configs/demo.json"])
        self.assertIn("in use", row["skipped"][0]["error"])
        self.assertIn("Warning", body["message"])
        names = self.names(row["name"])
        self.assertNotIn("agent/crawl_configs/demo.json", names)
        self.assertEqual(row["files"], len(names) - 1, "the count is what was written (the manifest is not counted)")

    def test_a_backup_is_refused_when_the_disk_is_too_full_and_old_manual_ones_are_pruned(self):    # BUG-124
        import os
        import time
        from collections import namedtuple
        from unittest import mock
        Usage = namedtuple("Usage", "total used free")
        with mock.patch("qeip.backup.shutil.disk_usage", lambda p: Usage(10**12, 10**12 - 10**6, 10**6)):
            status, body, _ = self.call("/api/backups", "POST", {}, cookie=self.admin)
        self.assertEqual(status, 400, body)
        self.assertIn("free disk space", json.dumps(body))
        self.assertEqual(self.p.backups.list(), [], "nothing was written")
        self.p.settings.save({"backup.min_free_mb": 0})
        with mock.patch("qeip.backup.shutil.disk_usage", lambda p: Usage(10**12, 10**12, 0)):
            self.assertEqual(self.call("/api/backups", "POST", {}, cookie=self.admin)[0], 200, "0 turns the check off")
        old = [self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"] for _ in range(2)]
        for name in old:        # make them look 100 days old (the listing reads the manifest, so rewrite it)
            path = self.p.backups.folder / name
            with zipfile.ZipFile(path) as z:
                members = {n: z.read(n) for n in z.namelist()}
            manifest = json.loads(members["manifest.json"])
            manifest["created_at"] = time.time() - 100 * 86400
            members["manifest.json"] = json.dumps(manifest).encode()
            with zipfile.ZipFile(path, "w") as z:
                for n, d in members.items():
                    z.writestr(n, d)
        newest = self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]
        gone = self.p.backups.prune_old(90)
        self.assertEqual(sorted(gone), sorted(n for n in old))
        self.assertIn(newest, [b["name"] for b in self.p.backups.list()])

    def test_restore_pauses_the_runner_and_is_refused_while_a_job_runs(self):    # BUG-125
        case = self.paths.agent / "input" / "test_cases" / "t1" / "test_case.json"
        name = self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]
        case.write_text('{"objective": "changed", "steps": []}', encoding="utf-8")
        job = self.p.store.create_job("run", app="demo", title="running now")
        self.p.store.update_job(job, status="RUNNING", started_at=1)
        status, body, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
        self.assertEqual(status, 400, body)
        self.assertIn("running", json.dumps(body))
        self.assertIn("changed", case.read_text(encoding="utf-8"), "nothing was restored")
        self.assertIsNotNone(self.p.store.get_job(job), "the job's row is still there")
        self.assertFalse(self.p.runner._paused, "the runner is running again after a refusal")
        self.p.store.update_job(job, status="DONE", ended_at=2)
        seen = []
        real = self.p.backups._replace
        def watch(target, data):
            seen.append(self.p.runner._paused)
            return real(target, data)
        self.p.backups._replace = watch
        self.assertEqual(self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)[0], 200)
        self.assertTrue(seen and all(seen), "the runner was paused while files were written")
        self.assertFalse(self.p.runner._paused)
        self.assertEqual(list(case.parent.glob("*.restoring")), [])
        self.p.runner._finish("no-such-job")        # a finished job whose row is gone does not raise

    def test_restore_needs_confirmation_keeps_the_current_state_and_puts_everything_back(self):
        case = self.paths.agent / "input" / "test_cases" / "t1" / "test_case.json"
        before = case.read_text(encoding="utf-8")
        name = self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]
        case.write_text('{"objective": "changed", "steps": []}', encoding="utf-8")
        job = self.p.store.create_job("run", app="demo", title="made after the backup")
        self.assertEqual(self.call(f"/api/backups/{name}/restore", "POST", {}, cookie=self.admin)[0], 400)
        self.assertEqual(self.call(f"/api/backups/{name}/restore", "POST", {"confirm": "yes"}, cookie=self.admin)[0], 400)
        self.assertEqual(case.read_text(encoding="utf-8"), '{"objective": "changed", "steps": []}', "nothing yet")
        status, body, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.assertEqual(case.read_text(encoding="utf-8"), before)
        self.assertIsNone(self.p.store.get_job(job), "the database is the backup's")
        safety = body["safety_backup"]
        self.assertIn("agent/input/test_cases/t1/test_case.json", self.names(safety))
        with zipfile.ZipFile(self.p.backups.folder / safety) as z:
            self.assertIn("changed", z.read("agent/input/test_cases/t1/test_case.json").decode())
        self.assertEqual(self.audit("backup_restored")[0]["target"], name)
        # still signed in: the session is in the restored database too
        self.assertEqual(self.call("/api/backups", cookie=self.admin)[0], 200)

    def test_a_restore_brings_back_users_projects_and_tokens_and_the_caches_follow(self):    # ARC-50
        auth = self.p.auth
        auth.create_user("zed", "zed own pass 1", project="default", role="viewer")
        project = self.p.projects.create("Restore Probe")["id"]
        token, row = self.p.access_tokens.create("zed", "default", ["exec.view"], "nightly", allowed=["exec.view"])
        self.assertIn(project, self.p.projects._all())           # the project list is cached now
        name = self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]
        gone = auth._users()                   # the person lost, as a restore must bring back
        gone.pop("zed")
        auth._save_users(gone)
        self.p.store.doc_update("projects", lambda d: d.pop(project) and None)
        self.p.store.doc_update("access_tokens", lambda d: d.clear())
        self.assertNotIn("zed", [u["name"] for u in auth.users()])
        self.assertNotIn(project, self.p.projects._all())
        self.assertIsNone(self.p.access_tokens.find(token))
        status, body, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.assertTrue(auth.login("zed", "zed own pass 1")[0], "the person signs in again")
        self.assertIn(project, self.p.projects._all(), "the cached project list was read again")
        self.assertIsNotNone(self.p.access_tokens.find(token), "the CI token works again")

    def test_settings_a_pending_reset_and_an_mfa_enrolment_survive_backup_wipe_restore(self):    # ARC-50 (4c)
        from qeip import mfa
        auth, store = self.p.auth, self.p.store
        self.settings(auth__password_reset=True, auth__mfa=True, alerts__days=9)
        auth.create_user("bob", "bob own pass 1", email="bob@example.test", project="default", role="viewer")
        sent = []
        auth.mailer, auth.background, auth.link_base = (lambda to, subject, lines: sent.append(" ".join(lines))), False, (lambda: "http://valiqe.test")
        auth.request_reset("bob")
        token = sent[-1].split("#/reset/")[1].split()[0]
        secret = auth.mfa_setup("bob")["secret"]
        auth.mfa_enable("bob", mfa.code_at(secret, mfa.now_step()))
        name = self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]
        # wipe: the documents are emptied or changed after the backup
        self.settings(alerts__days=2)
        store.doc_update("password_resets", lambda d: d.clear())
        store.doc_update("mfa_secrets", lambda d: d.clear())
        self.assertEqual(self.p.settings.get("alerts.days"), 2)
        with self.assertRaises(ValueError):
            auth.reset_password(token, "another long pass 1")
        status, body, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.p.settings.get("alerts.days"), 9, "the settings cache followed the restore")
        self.assertTrue(store.doc_get("mfa_secrets")[0]["bob"]["secret"] == secret, "the enrolment is back")
        self.assertTrue(auth._mfa_accept("bob", mfa.code_at(secret, mfa.now_step() + 1)), "its code works again")
        self.assertEqual(auth.reset_password(token, "another long pass 1"), "bob", "the pending link works again")

    def test_a_restored_document_with_the_same_version_number_is_read_again(self):    # ARC-50
        store = self.p.store
        store.doc_put("probe", {"a": 1})
        from qeip.store import StateDoc
        doc = StateDoc(store, "probe")
        first = doc.stamp()
        # the same version number, other content and time: as a restored database can be
        helpers.raw_exec(store, "UPDATE state_docs SET body = ?, updated = updated + 5 WHERE name = 'probe'", ('{"a": 2}',))
        self.assertNotEqual(doc.stamp(), first)
        # a state read before a restore is not written back after it
        doc.read()
        store.epoch += 1
        from qeip.store import StateConflict
        with self.assertRaises(StateConflict):
            doc.write({"a": 3})
        self.assertEqual(store.doc_get("probe")[0], {"a": 2})

    def test_a_conflict_in_a_request_is_answered_409_and_the_next_try_saves(self):    # ARC-50
        from qeip.store import StateConflict
        real = self.p.store.doc_put
        left = [1]

        def once(name, data, expect=None):
            if name == "users" and left[0]:
                left[0] -= 1
                raise StateConflict("changed")
            return real(name, data, expect=expect)
        self.p.store.doc_put = once
        try:
            status, body, _ = self.call("/api/users", "POST", {"name": "amy", "password": "amy own pass 1"},
                                        cookie=self.admin)
            self.assertEqual(status, 409, body)          # refused once, the handler not run a second time
            self.assertIn("was not saved", body["error"])
            self.assertNotIn("amy", [u["name"] for u in self.p.auth.users()])
            status, body, _ = self.call("/api/users", "POST", {"name": "amy", "password": "amy own pass 1"},
                                        cookie=self.admin)
            self.assertEqual(status, 200, body)          # the person's next try saves

            def always(name, data, expect=None):
                if name == "users":
                    raise StateConflict("changed")
                return real(name, data, expect=expect)
            self.p.store.doc_put = always
            status, body, _ = self.call("/api/users", "POST", {"name": "ben", "password": "ben own pass 1"},
                                        cookie=self.admin)
            self.assertEqual(status, 409, body)
            self.assertIn("Somebody else changed this", body["error"])
        finally:
            self.p.store.doc_put = real
        self.assertNotIn("ben", [u["name"] for u in self.p.auth.users()])

    def test_the_first_project_document_tolerates_another_process_making_it_first(self):    # ARC-50
        from types import SimpleNamespace
        from qeip.projects import Projects
        from qeip.store import StateConflict
        store = self.p.store
        helpers.raw_exec(store, "DELETE FROM state_docs WHERE name = 'projects'")
        real = store.doc_put

        def lose_the_race(name, data, expect=None):
            real(name, {"default": {"name": "Theirs", "members": {}, "settings": {}}})     # the other process wins
            raise StateConflict("made at the same instant")
        store.doc_put = lose_the_race
        try:
            Projects(SimpleNamespace(data=self.paths.data), store)       # no error
        finally:
            store.doc_put = real
        self.assertEqual(store.doc_get("projects")[0]["default"]["name"], "Theirs")

    def test_a_restore_brings_back_every_backed_up_file_and_the_database_as_they_were(self):    # GAP-74
        import hashlib

        def snapshot():
            files = {}
            for root in (self.paths.agent / "input", self.paths.data):
                for f in sorted(root.rglob("*")):
                    rel = f.relative_to(root).parts
                    if f.is_file() and rel[0] not in ("backups", "logs") and f.suffix not in (".sqlite", ".lock", ".db-wal", ".db-shm"):
                        files[f"{root.name}/{'/'.join(rel)}"] = hashlib.sha256(f.read_bytes()).hexdigest()
            return files, sorted(j["id"] for j in self.p.store.list_jobs()) if hasattr(self.p.store, "list_jobs") else None

        before = snapshot()
        self.assertTrue(before[0], "the temporary data folder has files to compare")
        name = self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]
        kept = [f for f in before[0] if f.startswith("input/")]
        self.assertGreaterEqual(len(kept), 2, "a file to change and one to remove")
        victim = self.paths.agent / "input" / kept[0].split("/", 1)[1]
        victim.write_bytes(b"changed after the backup")                 # one file changed
        (self.paths.agent / "input" / kept[-1].split("/", 1)[1]).unlink()   # one file gone
        self.p.store.create_job("run", app="demo", title="made after the backup")
        status, body, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        after = snapshot()
        for rel, digest in before[0].items():
            if rel.startswith("input/"):
                self.assertEqual(after[0].get(rel), digest, f"{rel} is as it was")
        self.assertEqual(after[1], before[1], "the database's jobs are as they were")

    def test_the_per_project_environment_files_are_backed_up_and_restored_new_78(self):
        """NEW-78: config/environments.<project>.json are config/*.json, so a backup keeps them and a restore brings back
        the project's own rows (and removes a change made after the backup)."""
        team = self.call("/api/projects", "POST", {"name": "Team X"}, cookie=self.admin)[1]["id"]
        file = self.paths.config / f"environments.{team}.json"
        helpers.write(file, {"demo": [{"name": "default"}]})
        name = self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]
        self.assertIn(f"config/{file.name}", self.names(name))
        helpers.write(file, {"demo": [{"name": "changed"}]})
        status, body, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        from qeip.config import read_json
        self.assertEqual(read_json(file), {"demo": [{"name": "default"}]})

    def test_restoring_a_backup_from_before_the_per_project_files_brings_its_environment_rows_back_new_78(self):
        from qeip.config import read_json
        config = self.paths.config
        helpers.write(config / "environments.json", {"demo": [{"name": "default"}, {"name": "stage",
                                                                "start_url": "https://old.example.test/"}]})
        for f in config.glob("environments.*.json"):
            f.unlink()                                          # as an installation not upgraded yet
        name = self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]
        self.assertNotIn("config/environments.carried-over.json", self.names(name))
        self.p.apps.env_file_for("demo")                        # the upgrade's copy runs
        self.assertTrue((config / "environments.carried-over.json").exists())
        own = self.p.apps.env_file_for("demo")
        helpers.write(own, {"demo": [{"name": "default"}, {"name": "stage", "start_url": "https://new.example.test/"}]})
        status, body, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.assertTrue((config / "environments.carried-over.json").exists(), "carried over by the restore (NEW-203)")
        self.assertEqual(read_json(own)["demo"][1]["start_url"], "https://old.example.test/",
                         "the project's file holds the restored rows, not today's")
        rows = {e["name"]: e for e in self.p.apps.environments("demo")}
        self.assertEqual(rows["stage"]["start_url"], "https://old.example.test/", "the restored rows, copied again")

    def test_misuse_is_refused(self):
        self.add_user("pam", "project_admin")
        pam = self.chosen_password("pam")
        self.assertEqual(self.call("/api/backups", cookie=pam)[0], 403)
        self.assertEqual(self.call("/api/backups", "POST", {}, cookie=pam)[0], 403)
        self.assertEqual(self.call("/api/projects/default/export", cookie=pam, raw=True)[0], 403)
        self.assertEqual(self.call("/api/backups/..%2F..%2Fusers.json/restore", "POST",
                                   {"confirm": "x"}, cookie=self.admin)[0], 404)
        # a planted archive whose files point outside their folders: those are skipped
        folder = self.p.backups.folder
        folder.mkdir(parents=True, exist_ok=True)
        planted = "valiqe-backup-20260101-000000.zip"
        with zipfile.ZipFile(folder / planted, "w") as z:
            z.writestr("manifest.json", json.dumps({"kind": "valiqe-backup", "schema_version": 0}))
            z.writestr("agent/../../escaped.txt", "x")
            z.writestr("data/backups/platform/other.zip", "x")
            z.writestr("agent/input/planted.txt", "inside")
        status, body, _ = self.call(f"/api/backups/{planted}/restore", "POST", {"confirm": planted}, cookie=self.admin)
        self.assertEqual((status, body["files"]), (200, 1), body)
        self.assertFalse((self.paths.repo.parent / "escaped.txt").exists())
        self.assertFalse((self.paths.repo / "escaped.txt").exists())
        self.assertEqual((self.paths.agent / "input" / "planted.txt").read_text(), "inside")


class ProjectTransferTests(Server):
    def setUp(self):
        super().setUp()
        status, body, _ = self.call("/api/projects", "POST", {"name": "Shop QA"}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.pid = body["id"]
        self.root = self.p.projects.workspace_root(self.pid)
        helpers.write(self.root / "input" / "test_cases" / "buy" / "test_case.json", {"objective": "o", "steps": []})
        helpers.write(self.root / "crawl_configs" / "shop.secrets.json", {"user": "x"})
        helpers.write(self.root / "output" / "crawl" / "big.json", {"x": 1})

    def export(self):
        status, data, _ = self.call(f"/api/projects/{self.pid}/export", cookie=self.admin, raw=True)
        self.assertEqual(status, 200)
        return data

    def import_(self, data, **body):
        return self.call("/api/projects/import", "POST", {"file": base64.b64encode(data).decode(), **body},
                         cookie=self.admin)

    def test_export_and_import_as_new_then_replace_when_asked(self):
        data = self.export()
        names = set(zipfile.ZipFile(io.BytesIO(data)).namelist())
        self.assertIn("workspace/input/test_cases/buy/test_case.json", names)
        self.assertFalse(any("secrets" in n or n.startswith("workspace/output/") for n in names))
        status, body, _ = self.import_(data)
        self.assertEqual(status, 200, body)
        self.assertNotEqual(body["id"], self.pid, "the id is taken: a new one")
        self.assertEqual((body["name"], body["replaced"]), ("Shop QA imported", False))
        new_root = self.p.projects.workspace_root(body["id"])
        self.assertTrue((new_root / "input" / "test_cases" / "buy" / "test_case.json").is_file())
        # replacing: the old folder is set aside first
        (self.root / "input" / "test_cases" / "buy" / "test_case.json").unlink()
        status, body, _ = self.import_(data, replace=True)
        self.assertEqual((status, body["id"], body["replaced"]), (200, self.pid, True), body)
        self.assertTrue((self.p.projects.workspace_root(self.pid) / "input" / "test_cases" / "buy" /
                         "test_case.json").is_file())
        self.assertTrue(any((self.paths.backups / "projects").iterdir()), "the replaced folder is kept aside")
        self.assertEqual(len(self.audit("project_imported")), 2)
        self.assertEqual(len(self.audit("project_exported")), 1)

    def test_a_bad_file_is_refused(self):
        self.assertEqual(self.import_(b"not a zip")[0], 400)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("manifest.json", json.dumps({"kind": "valiqe-project", "id": "x", "project": {"name": "X"}}))
            z.writestr("workspace/../../../escaped.txt", "x")
        self.assertEqual(self.import_(buf.getvalue())[0], 400)
        self.assertEqual(self.call("/api/projects/import", "POST", {"file": "%%%"}, cookie=self.admin)[0], 400)


class ApprovalMarksOnlyFromAdministratorsTests(Server):
    """NEW-181: "Runs need approval" is the administrators' (NEW-167). A restore or a project import by someone who
    may not decide approvals keeps every environment's mark as it was (the files neither set nor clear it), says so
    and audits it; an administrator's restore or import keeps what the files carry. One rule with the environment
    form (permissions.may_decide_approvals)."""

    STAGE = [{"name": "default"}, {"name": "stage", "start_url": "https://stage.example.test/"},
             {"name": "qa", "start_url": "https://qa.example.test/"}]

    def env_file(self, project="default"):
        return self.paths.config / f"environments.{project}.json"

    def mark(self, marked, project="default"):
        helpers.write(self.env_file(project), {"demo": [dict(e, approval=True) if e["name"] in marked else e
                                                        for e in self.STAGE]})

    def marks(self, project="default"):
        from qeip.config import read_json
        return sorted(e["name"] for e in read_json(self.env_file(project), {})["demo"] if e.get("approval"))

    def backup_with_qa_marked(self):
        self.mark({"qa"})
        name = self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]
        self.mark({"stage"})                                   # today: stage asks for approval, qa does not
        return name

    def test_the_one_rule(self):
        from qeip.permissions import BUILTIN_ROLES, may_decide_approvals
        self.assertTrue(may_decide_approvals(None), "sign-in off")
        self.assertTrue(may_decide_approvals({"platform_admin": True, "perms": []}), "a platform administrator")
        self.assertTrue(may_decide_approvals({"perms": BUILTIN_ROLES["project_admin"]["permissions"]}))
        self.assertFalse(may_decide_approvals({"perms": BUILTIN_ROLES["test_engineer"]["permissions"]}))
        self.assertFalse(may_decide_approvals({"platform_admin": False, "perms": ["exec.view"], "token": {"id": "t"}}),
                         "an access token without the permission")

    def test_a_restore_by_someone_who_may_not_decide_approvals_keeps_every_mark_as_it_was(self):
        name = self.backup_with_qa_marked()
        out = self.p.backups.restore(name, "tess", confirm=name, may_approve=False)
        self.assertEqual(self.marks(), ["stage"], "the backup neither sets qa nor clears stage")
        self.assertEqual(sorted((h["env"], h["mark"]) for h in out["approval_marks_held"]),
                         [("qa", "dropped"), ("stage", "kept")])
        self.assertEqual(self.audit("approval_marks_held")[0]["after"]["environments"], out["approval_marks_held"])

    def test_an_administrators_restore_keeps_what_the_backup_carries(self):
        name = self.backup_with_qa_marked()
        status, body, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
        self.assertEqual((status, body["approval_marks_held"]), (200, []), body)
        self.assertEqual(self.marks(), ["qa"])
        self.assertNotIn("Runs need approval", body["message"])

    def test_misuse_restore_and_import_by_a_non_administrator_are_refused(self):
        name = self.backup_with_qa_marked()
        for who, role in (("tess", "test_engineer"), ("pam", "project_admin")):
            self.add_user(who, role)
            cookie = self.chosen_password(who)
            self.assertEqual(self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=cookie)[0],
                             403, who)
            self.assertEqual(self.call("/api/projects/import", "POST", {"file": ""}, cookie=cookie)[0], 403, who)
        self.assertEqual(self.marks(), ["stage"], "nothing changed")

    def test_an_import_that_clashes_twice_gets_two_word_names_and_no_digits(self):
        """NEW-205: a clashing import is named with a word (never a counter), the answer shows the new name, and
        the project's own id is still a valid one; an older project whose id ends in a number still opens."""
        import re
        from qeip.projects import ID
        _, body, _ = self.call("/api/projects", "POST", {"name": "Shop Words"}, cookie=self.admin)
        pid = body["id"]
        data = self.call(f"/api/projects/{pid}/export", cookie=self.admin, raw=True)[1]
        first = self.p.backups.import_project(data, "tess", may_approve=False)
        second = self.p.backups.import_project(data, "tess", may_approve=False)
        self.assertNotEqual(first["id"], second["id"])
        self.assertNotEqual(first["name"], second["name"])
        for out in (first, second):
            self.assertTrue(ID.fullmatch(out["id"]), out["id"])
            self.assertNotEqual(out["id"], pid)
            self.assertNotEqual(out["name"], "Shop Words")
            self.assertFalse(re.search(r"\d", out["id"].replace(pid, "")), out["id"])
            self.assertFalse(re.search(r"\d", out["name"].replace("Shop Words", "")), out["name"])
            self.assertEqual(self.p.projects.get(out["id"])["name"], out["name"])
        self.assertEqual(self.p.projects.get(pid)["name"], "Shop Words")

    def test_a_project_import_by_someone_who_may_not_decide_approvals_sets_no_mark(self):
        """The export carries the project's environment settings (NEW-193) with their marks; an import by someone who
        may not decide approvals sets none of them (a new project) and keeps a replaced project's as they were. A file
        left behind under the id the import takes is replaced by the carried settings, not taken over."""
        status, body, _ = self.call("/api/projects", "POST", {"name": "Shop QA"}, cookie=self.admin)
        pid = body["id"]
        self.mark({"stage"}, pid)
        data = self.call(f"/api/projects/{pid}/export", cookie=self.admin, raw=True)[1]
        self.mark({"qa"}, f"{pid}-imported")                            # left behind under the id the import will take
        out = self.p.backups.import_project(data, "tess", may_approve=False)
        self.assertEqual(out["id"], f"{pid}-imported")
        self.assertEqual(self.marks(out["id"]), [], "a new project asks for approval nowhere")
        self.assertEqual(out["approval_marks_held"], [{"project": out["id"], "app": "demo", "env": "stage",
                                                       "mark": "dropped"}])
        self.assertEqual(self.audit("approval_marks_held")[0]["target"], out["id"])
        # replacing a project keeps the marks it had, whatever the file
        self.mark({"qa"}, pid)
        out = self.p.backups.import_project(data, "tess", replace=True, may_approve=False)
        self.assertEqual((out["id"], self.marks(pid)), (pid, ["qa"]))
        self.assertEqual(sorted((h["env"], h["mark"]) for h in out["approval_marks_held"]),
                         [("qa", "kept"), ("stage", "dropped")])

    def test_an_administrators_import_keeps_the_mark_and_says_nothing_of_it(self):
        status, body, _ = self.call("/api/projects", "POST", {"name": "Shop QA"}, cookie=self.admin)
        pid = body["id"]
        self.mark({"stage"}, pid)
        data = self.call(f"/api/projects/{pid}/export", cookie=self.admin, raw=True)[1]
        status, body, _ = self.call("/api/projects/import", "POST", {"file": base64.b64encode(data).decode()},
                                    cookie=self.admin)
        self.assertEqual((status, body["approval_marks_held"]), (200, []), body)
        self.assertEqual(self.marks(body["id"]), ["stage"])
        self.assertEqual(body["message"], "Imported as Shop QA imported.")


class EnvironmentSettingsTravelTests(Server):
    """NEW-193: a project's export and import carry its environment settings (config/environments.<id>.json), a secret
    only by its reference; an import writes that one project's file; a restore puts back the projects it restores and
    sets aside the files of projects the restored platform does not have."""

    ROWS = {"shop": [{"name": "default"},
                     {"name": "stage", "start_url": "https://stage.example.test/", "approval": True,
                      "identities": {"buyer": {"username": "ann", "password": "${secret:shop_pw}",
                                               "api_token": "plain-value-123"}}}]}

    def file(self, pid):
        return self.paths.config / f"environments.{pid}.json"

    def project(self, name):
        status, body, _ = self.call("/api/projects", "POST", {"name": name}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        return body["id"]

    def test_export_and_import_carry_the_settings_with_secrets_by_reference_only(self):
        from qeip.config import read_json
        pid = self.project("Shop QA")
        helpers.write(self.file(pid), self.ROWS)
        data = self.call(f"/api/projects/{pid}/export", cookie=self.admin, raw=True)[1]
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            carried = json.loads(z.read("environments.json"))
        self.assertNotIn(b"plain-value-123", data, "a value under a secret-looking name never leaves")
        buyer = carried["shop"][1]["identities"]["buyer"]
        self.assertEqual((buyer["username"], buyer["password"]), ("ann", "${secret:shop_pw}"), "references stay")
        status, body, _ = self.call("/api/projects/import", "POST", {"file": base64.b64encode(data).decode()},
                                    cookie=self.admin)
        self.assertEqual(status, 200, body)
        rows = read_json(self.file(body["id"]))
        self.assertEqual(rows["shop"][1]["start_url"], "https://stage.example.test/")
        self.assertTrue(rows["shop"][1]["approval"], "an administrator's import keeps the mark")
        self.assertEqual(rows["shop"][1]["identities"]["buyer"]["password"], "${secret:shop_pw}")
        self.assertNotIn("plain-value-123", json.dumps(rows))

    def test_misuse_an_import_touches_no_other_projects_file_and_brings_in_no_secret_value(self):
        pid, other = self.project("Shop QA"), self.project("Store QA")
        helpers.write(self.file(pid), self.ROWS)
        helpers.write(self.file(other), {"store": [{"name": "default", "approval": True}]})
        helpers.write(self.paths.config / "environments.default.json", {"demo": [{"name": "default"}]})
        before = {p: self.file(p).read_bytes() for p in (other, "default")}
        data = self.call(f"/api/projects/{pid}/export", cookie=self.admin, raw=True)[1]
        # a hand-made file: settings naming another project and a literal secret value
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(buf, "w") as z:
            for item in src.namelist():
                if item != "environments.json":
                    z.writestr(item, src.read(item))
            z.writestr("environments.json", json.dumps({"shop": [{"name": "default", "password": "hunter2",
                                                                  "approval": True}]}))
        for replace in (False, True):
            out = self.p.backups.import_project(buf.getvalue(), "tess", replace=replace, may_approve=False)
            self.assertNotIn("hunter2", self.file(out["id"]).read_text(encoding="utf-8"))
            self.assertFalse(any(r.get("approval") for r in json.loads(self.file(out["id"]).read_text(
                encoding="utf-8"))["shop"] if r["name"] == "default"), "a non-administrator's import sets no mark")
        for p, raw in before.items():
            self.assertEqual(self.file(p).read_bytes(), raw, f"project {p}'s file is untouched")
        # a file whose settings are not {application: [environments]} is refused before anything is written
        bad = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(bad, "w") as z:
            z.writestr("manifest.json", src.read("manifest.json"))
            z.writestr("environments.json", json.dumps({"shop": "not a list"}))
        with self.assertRaises(ValueError):
            self.p.backups.import_project(bad.getvalue(), "ann")

    # ---- NEW-203: each backup shape keeps every project's environment settings ----

    def names(self, backup):
        with zipfile.ZipFile(self.p.backups.folder / backup) as z:
            return set(z.namelist())

    def own_app(self, pid, app="shop"):
        helpers.write(self.p.projects.workspace_root(pid) / "crawl_configs" / f"{app}.json",
                      {"start_url": f"https://{app}.example.test/"})

    def before_the_per_project_files(self, shared):
        """The installation as before NEW-78's copy ran: the one shared file, no project's own file, no marker."""
        for f in self.paths.config.glob("environments.*.json"):
            f.unlink()
        helpers.write(self.paths.config / "environments.json", shared)

    def backup(self):
        return self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]

    def set_aside(self, name, pid):
        return self.paths.backups / "environments" / Path(name).stem / self.file(pid).name

    def test_an_old_single_file_backup_is_carried_over_and_other_projects_keep_their_files_new_203(self):
        from qeip.config import read_json
        shop, bank = self.project("Shop QA"), self.project("Bank QA")
        self.own_app(shop)
        self.before_the_per_project_files({"shop": [{"name": "default"},
                                                    {"name": "stage", "start_url": "https://old.example.test/"}],
                                           "ghost": [{"name": "default"}]})       # no project has it: Default's
        name = self.backup()
        self.assertFalse({"config/environments.carried-over.json", self.file(shop).name} & self.names(name))
        self.p.apps.env_file_for(project="default")         # the upgrade's copy runs
        helpers.write(self.file(shop), {"shop": [{"name": "default"}, {"name": "stage", "approval": True,
                                                                       "start_url": "https://new.example.test/"}]})
        helpers.write(self.file(bank), {"bank": [{"name": "qa", "start_url": "https://bank.example.test/"}]})
        later = self.project("Later QA")                    # made after the backup
        helpers.write(self.file(later), {"shop": [{"name": "default", "start_url": "https://later.example.test/"}]})
        bank_raw = self.file(bank).read_bytes()
        out = self.p.backups.restore(name, "tess", confirm=name, may_approve=False)
        stage = read_json(self.file(shop))["shop"][1]
        self.assertEqual(stage["start_url"], "https://old.example.test/", "the backup's rows, carried over again")
        self.assertTrue(stage.get("approval"), "NEW-181: a non-administrator's restore keeps today's mark")
        self.assertEqual({h["project"] for h in out["approval_marks_held"]}, {shop}, "only the restored files")
        self.assertEqual(self.file(bank).read_bytes(), bank_raw, "a project the backup has no rows for keeps its file")
        self.assertEqual(read_json(self.file("default")), {"ghost": [{"name": "default"}]},
                         "an application no project has goes to Default only")
        self.assertTrue((self.paths.config / "environments.carried-over.json").exists())
        self.assertEqual(out["environments_set_aside"], [later])
        self.assertEqual(read_json(self.set_aside(name, later))["shop"][0]["start_url"], "https://later.example.test/",
                         "a project made after the backup: its file kept aside, not deleted")

    def test_a_backup_made_before_the_carry_over_ran_keeps_every_projects_file_new_203(self):
        shop = self.project("Shop QA")
        self.own_app(shop)
        self.before_the_per_project_files({})               # a new installation: nothing read its environments yet
        name = self.backup()
        self.assertNotIn("config/environments.carried-over.json", self.names(name))
        helpers.write(self.p.apps.env_file_for(project=shop), {"shop": [{"name": "stage",
                                                                         "start_url": "https://shop.example.test/"}]})
        helpers.write(self.file("default"), {"demo": [{"name": "default"}]})
        later = self.project("Later QA")
        helpers.write(self.file(later), {"shop": [{"name": "default"}]})
        raw = {p: self.file(p).read_bytes() for p in (shop, "default")}
        status, body, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        for p, data in raw.items():
            self.assertEqual(self.file(p).read_bytes(), data, f"project {p} keeps its environment settings")
        self.assertEqual(body["environments_set_aside"], [later])
        self.assertTrue(self.set_aside(name, later).is_file(), "a project made after the backup: kept aside")

    def test_a_per_project_backup_without_the_marker_puts_back_only_its_own_files_new_203(self):
        from qeip.config import read_json
        shop, bank = self.project("Shop QA"), self.project("Bank QA")
        self.p.apps.env_file_for(project="default")         # the per-project files are in use
        helpers.write(self.file(shop), {"shop": [{"name": "stage", "start_url": "https://old.example.test/"}]})
        (self.paths.config / "environments.carried-over.json").unlink()   # a backup that holds no marker
        name = self.backup()
        self.assertIn("config/environments.json", self.names(name))
        helpers.write(self.file(shop), {"shop": [{"name": "stage", "start_url": "https://new.example.test/"}]})
        helpers.write(self.file(bank), {"bank": [{"name": "qa"}]})        # no file of it in the backup
        bank_raw = self.file(bank).read_bytes()
        status, body, _ = self.call(f"/api/backups/{name}/restore", "POST", {"confirm": name}, cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.assertEqual(read_json(self.file(shop))["shop"][0]["start_url"], "https://old.example.test/")
        self.assertEqual(self.file(bank).read_bytes(), bank_raw, "a project the backup has no file of keeps its own")

    def test_a_restore_touches_only_the_projects_it_restores(self):
        from qeip.config import read_json
        self.p.apps.env_file_for(project="default")         # the per-project files are in use (NEW-78's copy done)
        kept = self.project("Kept QA")
        helpers.write(self.file(kept), {"shop": [{"name": "stage", "approval": True}]})
        quiet = self.project("Quiet QA")                    # no environment file in the backup
        name = self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]
        helpers.write(self.file(kept), {"shop": [{"name": "stage"}]})
        helpers.write(self.file(quiet), {"shop": [{"name": "qa", "approval": True}]})
        later = self.project("Later QA")                    # made after the backup
        helpers.write(self.file(later), {"shop": [{"name": "default", "approval": True}]})
        quiet_raw = self.file(quiet).read_bytes()
        out = self.p.backups.restore(name, "tess", confirm=name, may_approve=False)
        self.assertEqual(self.file(quiet).read_bytes(), quiet_raw, "a project the backup has no file of: untouched")
        self.assertEqual(read_json(self.file(kept)), {"shop": [{"name": "stage"}]},
                         "a non-administrator's restore keeps the mark as it was (cleared today)")
        self.assertEqual({h["project"] for h in out["approval_marks_held"]}, {kept})
        self.assertFalse(self.file(later).exists(), "a project the restored platform does not have")
        self.assertEqual(out["environments_set_aside"], [later])
        aside = self.paths.backups / "environments" / Path(name).stem / self.file(later).name
        self.assertEqual(read_json(aside), {"shop": [{"name": "default", "approval": True}]}, "kept aside, not lost")
        # a project made later under that id starts without the old settings
        self.assertEqual(self.project("Later QA"), later)
        self.assertEqual(self.p.apps.project_environments(later), {})


class UpgradeAndFirstStartTests(unittest.TestCase):    # TST-17: install, upgrade and restore, each in its own throwaway folder
    def setUp(self):
        self._repos = []

    def tearDown(self):
        for repo in reversed(self._repos):
            repo.__exit__(None, None, None)

    def clean_paths(self):
        """A repository as a fresh clone has it: no data folder, no agent/input, agent/output, agent/reference."""
        repo = helpers.temp_repo()
        self._repos.append(repo)
        paths = repo.__enter__()
        for name in ("input", "output", "reference"):
            shutil.rmtree(paths.agent / name, ignore_errors=True)
        shutil.rmtree(paths.data, ignore_errors=True)
        return paths

    def test_a_failing_migration_keeps_the_copy_and_leaves_the_database_as_it_was(self):
        from unittest import mock
        from qeip import store as store_mod
        folder = Path(tempfile.mkdtemp(prefix="qeip-test-"))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = helpers.old_database(folder / "qeip.sqlite")

        def broken(db):
            db.execute("CREATE TABLE half_done (x INTEGER)")
            raise RuntimeError("the step failed")
        with mock.patch.object(store_mod, "MIGRATIONS", [(2, broken)]):
            with self.assertRaises(RuntimeError) as caught:
                store_mod.Store(path, allow_migrate=True)
        self.assertIn("the step failed", str(caught.exception))
        copies = list(folder.glob("qeip.v1-*.bak"))
        self.assertEqual(len(copies), 1, "the copy made before the upgrade is still there")
        for file in (path, copies[0]):
            db = sqlite3.connect(str(file))
            try:
                self.assertEqual(db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0], "1")
                self.assertEqual([r[0] for r in db.execute("SELECT id FROM jobs")], ["old"], "the data is whole")
                self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name = 'half_done'").fetchone(),
                                  "the failed step was rolled back")
            finally:
                db.close()

    def test_an_older_server_meeting_a_newer_database_refuses_it_and_changes_nothing(self):
        from qeip.platform import Platform
        paths = self.clean_paths()
        first = Platform(paths, start_threads=False)
        first.store.meta_set("schema_version", 999)
        first.close()
        for allow in (False, True):
            with self.assertRaises(RuntimeError) as caught:
                Platform(paths, start_threads=False, allow_migrate=allow)
            self.assertIn("newer", str(caught.exception))
            self.assertIn("999", str(caught.exception))
        db = sqlite3.connect(str(paths.data / "qeip.sqlite"))
        try:
            self.assertEqual(db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0], "999")
        finally:
            db.close()
        self.assertEqual(list(paths.data.glob("*.bak")), [], "no copy and no upgrade was attempted")

    def test_a_backup_from_an_older_schema_is_restored_migrated_and_opens(self):
        from qeip import store as store_mod
        from qeip.platform import Platform
        paths = self.clean_paths()
        p = Platform(paths, start_threads=False)
        try:
            p.auth.create_user("ann", "a long secret 1", platform_admin=True)
            name = p.backups.create(by="ann")["name"]
            old = helpers.old_database(Path(tempfile.mkdtemp(prefix="qeip-test-")) / "old.sqlite")
            self.addCleanup(shutil.rmtree, old.parent, ignore_errors=True)
            source = p.backups.folder / name
            with zipfile.ZipFile(source) as z:
                members = {n: z.read(n) for n in z.namelist()}
            manifest = json.loads(members["manifest.json"])
            manifest["schema_version"] = 1
            members["manifest.json"] = json.dumps(manifest).encode()
            members["database/qeip.sqlite"] = old.read_bytes()
            with zipfile.ZipFile(source, "w") as z:
                for member, data in members.items():
                    z.writestr(member, data)
            self.assertEqual(p.backups.restore(name, confirm=name)["restored"], name)
            self.assertEqual(p.store.schema_version(), store_mod.SCHEMA_VERSION, "migrated forward")
            self.assertEqual(p.store.get_job("old")["kind"], "crawl", "the old data is kept")
        finally:
            p.close()
        reopened = Platform(paths, start_threads=False)       # and it opens again, with no upgrade to ask for
        try:
            self.assertEqual(reopened.store.schema_version(), store_mod.SCHEMA_VERSION)
            self.assertEqual(reopened.store.get_job("old")["kind"], "crawl")
        finally:
            reopened.close()

    def test_a_first_start_on_a_clean_folder_makes_an_admin_and_a_backup_restores_into_a_second_clean_folder(self):
        from qeip.platform import Platform
        paths = self.clean_paths()
        self.assertFalse(paths.data.exists() or (paths.agent / "input").exists())
        p = Platform(paths, start_threads=False)
        try:
            for name in ("input", "output", "reference"):
                self.assertTrue((paths.agent / name).is_dir(), f"agent/{name} was made")
            self.assertEqual(p.auth.users(), [], "no one yet")
            p.auth.create_user("ann", "a long secret 1", platform_admin=True)
            self.assertTrue(p.auth.login("ann", "a long secret 1")[0], "the first administrator signs in")
            helpers.write(paths.agent / "input" / "test_cases" / "t9" / "test_case.json", {"objective": "o", "steps": []})
            made = p.backups.create(by="ann")
            archive = (p.backups.folder / made["name"]).read_bytes()
        finally:
            p.close()
        second = self.clean_paths()
        q = Platform(second, start_threads=False)
        try:
            self.assertEqual(q.auth.users(), [])
            q.backups.import_file(archive, by="ann")
            name = q.backups.list()[0]["name"]
            self.assertTrue(q.backups.restore(name, confirm=name)["database"])
            self.assertEqual([u["name"] for u in q.auth.users()], ["ann"])
            self.assertTrue(q.auth.login("ann", "a long secret 1")[0], "the restored administrator signs in")
            self.assertTrue((second.agent / "input" / "test_cases" / "t9" / "test_case.json").is_file())
        finally:
            q.close()


if __name__ == "__main__":
    unittest.main()


class BackupNameClashTests(unittest.TestCase):
    def test_two_backups_in_one_second_are_told_apart_by_the_time_never_a_counter(self):
        """NEW-205: the second name of a second takes the time to the millisecond; an older -2 name still lists."""
        import re
        import tempfile
        from pathlib import Path
        from unittest import mock
        from qeip import backup as backup_mod
        with tempfile.TemporaryDirectory() as tmp:
            b = object.__new__(backup_mod.Backups)
            b.folder = Path(tmp)
            clock = mock.Mock(wraps=backup_mod.time)
            clock.strftime = lambda fmt: "20261201-090807"
            with mock.patch.object(backup_mod, "time", clock):
                names = []
                for _ in range(3):
                    names.append(b._new_name())
                    (b.folder / names[-1]).write_bytes(b"x")
            self.assertEqual(len(set(names)), 3)
            self.assertEqual(names[0], "valiqe-backup-20261201-090807.zip")
            for n in names[1:]:
                self.assertRegex(n, r"^valiqe-backup-\d{8}-\d{6}-\d{3}\.zip$")
            self.assertTrue(all(backup_mod.NAME.match(n) for n in names + ["valiqe-backup-20261201-090807-2.zip"]))
