"""ARC-50: state that was a JSON file lives in the database (state_docs), written in transactions. The one-time
import of the old files, the way back (the renamed file), the on-request upgrade (GAP-91), and concurrent writers.

Run (from agent/intelligence/tests, E2E_PROJECT set):
    python -m unittest test_state_docs -v
"""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (puts the platform on sys.path)
from qeip import store as store_mod
from qeip.store import SchemaOlder, StateConflict, Store


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        self.db = self.data / "qeip.sqlite"

    def old_database(self, version=9):
        """A database as the release before ARC-50 left it (schema 9); 10: with the users moved only."""
        with mock.patch.object(store_mod, "MIGRATIONS", [m for m in store_mod.MIGRATIONS if m[0] <= version]), \
                mock.patch.object(store_mod, "SCHEMA_VERSION", version):
            Store(self.db).close()


class Import(Folder):
    USERS = {"ann": {"salt": "s", "hash": "h", "platform_admin": True}, "bob": {"salt": "s2", "hash": "h2"}}

    def test_a_new_database_takes_the_users_file_and_keeps_it_renamed(self):
        (self.data / "users.json").write_text(json.dumps(self.USERS), encoding="utf-8")
        s = Store(self.db)
        try:
            self.assertEqual(s.doc_get("users")[0], self.USERS)
        finally:
            s.close()
        self.assertFalse((self.data / "users.json").exists())
        self.assertEqual(json.loads((self.data / "users.json.migrated-to-db").read_text(encoding="utf-8")), self.USERS)

    def test_an_older_database_is_upgraded_only_on_request(self):
        self.old_database()
        (self.data / "users.json").write_text(json.dumps(self.USERS), encoding="utf-8")
        with self.assertRaises(SchemaOlder):
            Store(self.db)
        self.assertTrue((self.data / "users.json").exists(), "refused: nothing was changed")
        s = Store(self.db, allow_migrate=True)
        try:
            self.assertEqual(s.doc_get("users")[0], self.USERS)
        finally:
            s.close()
        self.assertTrue((self.data / "users.json.migrated-to-db").exists())

    def test_a_file_that_is_not_json_stops_the_upgrade_and_stays(self):
        self.old_database()
        (self.data / "users.json").write_text('{"ann": ', encoding="utf-8")
        with self.assertRaises(RuntimeError) as caught:
            Store(self.db, allow_migrate=True)
        self.assertIn("not valid JSON", str(caught.exception))
        self.assertTrue((self.data / "users.json").exists())

    def test_the_import_runs_once(self):
        (self.data / "users.json").write_text(json.dumps(self.USERS), encoding="utf-8")
        Store(self.db).close()
        (self.data / "users.json").write_text(json.dumps({"eve": {}}), encoding="utf-8")   # a stray file later
        s = Store(self.db)
        try:
            self.assertEqual(s.doc_get("users")[0], self.USERS)
        finally:
            s.close()


class AccessImport(Folder):
    def test_projects_roles_and_groups_are_taken_in_with_members_kept(self):
        self.old_database(10)
        files = {"projects": {"default": {"name": "Default", "members": {"ann": "project_admin"}, "settings": {}}},
                 "roles": {"author": {"name": "Author", "permissions": ["build.view"]}},
                 "groups": {"qa": {"name": "QA", "members": ["ann"], "roles": {"default": "viewer"}}}}
        for name, data in files.items():
            (self.data / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
        s = Store(self.db, allow_migrate=True)
        try:
            for name, data in files.items():
                self.assertEqual(s.doc_get(name)[0], data, name)
                self.assertTrue((self.data / f"{name}.json.migrated-to-db").exists(), name)
                self.assertFalse((self.data / f"{name}.json").exists(), name)
        finally:
            s.close()

    def test_a_cached_project_list_follows_a_change_by_another_writer(self):
        from types import SimpleNamespace
        from qeip.projects import Projects
        s = Store(self.db)
        try:
            projects = Projects(SimpleNamespace(data=self.data), s)
            self.assertIn("default", projects._all())
            s.doc_update("projects", lambda d: d["default"].update(name="Renamed"))
            self.assertEqual(projects._all()["default"]["name"], "Renamed")
        finally:
            s.close()


class TokenImport(Folder):
    def test_tokens_are_taken_in_and_the_file_is_kept(self):
        self.old_database(11)
        tokens = {"abc": {"name": "nightly", "hash": "h", "owner": "ann", "project": "default",
                          "permissions": ["exec.run"], "expires_at": 1, "created_at": 1}}
        (self.data / "access_tokens.secrets.json").write_text(json.dumps(tokens), encoding="utf-8")
        s = Store(self.db, allow_migrate=True)
        try:
            self.assertEqual(s.doc_get("access_tokens")[0], tokens)
        finally:
            s.close()
        self.assertTrue((self.data / "access_tokens.secrets.json.migrated-to-db").exists())

    def test_a_use_that_meets_a_concurrent_change_does_not_fail(self):
        from qeip.access_tokens import AccessTokens
        s = Store(self.db)
        try:
            tokens = AccessTokens(self.data, s)
            token, row = tokens.create("ann", "default", ["exec.run"], "ci", allowed=["exec.run"])
            real = s.doc_put

            def conflicting(name, data, expect=None):
                raise StateConflict("changed")
            s.doc_put = conflicting
            tokens.touch(row["id"])               # best effort: no error
            s.doc_put = real
            self.assertIsNotNone(tokens.find(token))
        finally:
            s.close()


class Transactions(Folder):
    def test_concurrent_updates_are_not_lost(self):
        s = Store(self.db)
        try:
            def bump(i):
                for _ in range(20):
                    s.doc_update("counter", lambda d: d.update(n=d.get("n", 0) + 1))
            threads = [threading.Thread(target=bump, args=(i,)) for i in range(6)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(s.doc_get("counter")[0]["n"], 120)
        finally:
            s.close()

    def test_a_stale_write_is_refused(self):
        s = Store(self.db)
        try:
            version = s.doc_put("x", {"a": 1}, expect=0)
            s.doc_put("x", {"a": 2}, expect=version)
            with self.assertRaises(StateConflict):
                s.doc_put("x", {"a": 3}, expect=version)
            with self.assertRaises(StateConflict):
                s.doc_put("x", {"a": 4}, expect=0)
            self.assertEqual(s.doc_get("x")[0], {"a": 2})
        finally:
            s.close()

    def test_a_failing_change_writes_nothing(self):
        s = Store(self.db)
        try:
            s.doc_put("x", {"a": 1})

            def boom(d):
                d["a"] = 99
                raise ValueError("no")
            with self.assertRaises(ValueError):
                s.doc_update("x", boom)
            self.assertEqual(s.doc_get("x")[0], {"a": 1})
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()


class MigratedFileName(Folder):
    def test_a_second_kept_file_takes_a_word_never_a_counter(self):
        """NEW-205: a state file kept beside the database never overwrites an earlier kept one and is not numbered."""
        (self.data / "users.json.migrated-to-db").write_text("{}", encoding="utf-8")
        (self.data / "users.json").write_text(json.dumps({"ann": {"hash": "h"}}), encoding="utf-8")
        Store(self.db).close()
        kept = sorted(p.name for p in self.data.glob("users.json.migrated-to-db*"))
        self.assertEqual(len(kept), 2, kept)
        extra = [k for k in kept if k != "users.json.migrated-to-db"][0]
        self.assertRegex(extra, r"^users\.json\.migrated-to-db\.[a-z]+$")
        self.assertEqual((self.data / "users.json.migrated-to-db").read_text(encoding="utf-8"), "{}", "the older one stays")
