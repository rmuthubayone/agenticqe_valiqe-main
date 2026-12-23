"""SEC-114: files with password hashes, secrets, sessions, backups or keys are made owner-only when VALIQE writes
them, and the start check tightens looser ones. On Windows nothing is enforced (os.chmod sets only the read-only
flag): there the calls are checked with the rule switched on and chmod recorded; the real modes are checked on
POSIX only.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_private_files -v
"""
import os
import stat
import unittest
from pathlib import Path
from unittest import mock

import helpers
from qeip import private_files
from qeip.api import Platform
from qeip.config import write_json


class Recorded:
    """private_files.restrict switched on and recorded: the paths made owner-only."""

    def __init__(self, case):
        self.paths = []
        for patch in (mock.patch.object(private_files, "ENFORCED", True),
                      mock.patch.object(private_files, "restrict", side_effect=self.restrict)):
            patch.start()
            case.addCleanup(patch.stop)

    def restrict(self, path):
        self.paths.append(Path(path))
        return True

    def names(self):
        return [p.name for p in self.paths]

    def any_named(self, start):
        return any(n.startswith(start) for n in self.names())


class Rules(unittest.TestCase):
    def test_which_files_are_private(self):
        for name in ("users.json.migrated-to-db", "users.json.migrated-to-db.2", "mfa.secrets.json.migrated-to-db",
                     "startup.json", "users.json", "password_resets.json", "mfa.secrets.json", "demo.qa.secrets.json", ".env",
                     "agent.env", "qeip.sqlite", "qeip.sqlite-wal", "qeip.v3-20261101-000000.bak", "audit_waiting.jsonl"):
            self.assertTrue(private_files.is_private(Path("x") / name), name)
        for name in ("settings.json", "projects.json", "demo.json", "secrets.txt", "users.json.bak"):
            self.assertFalse(private_files.is_private(Path("x") / name), name)

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_on_windows_a_file_and_a_folder_become_owner_only_through_icacls(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "users.json"
            f.write_text("{}")
            d = Path(tmp) / "data"
            d.mkdir()
            self.assertTrue(private_files.looser(f), "a temp file inherits more than one account")
            for target in (f, d):
                self.assertTrue(private_files.restrict(target))
                self.assertFalse(private_files.looser(target), target)
            self.assertEqual(f.read_text(), "{}", "the owner still reads it")

    def test_a_missing_icacls_or_a_refusal_changes_nothing_and_never_fails(self):
        with (mock.patch.object(private_files, "ACLS", True),
              mock.patch.object(private_files.subprocess, "run", side_effect=FileNotFoundError)):
            self.assertFalse(private_files.restrict(__file__))
            self.assertFalse(private_files.looser(__file__))
        with (mock.patch.object(private_files, "ACLS", True),
              mock.patch.object(private_files.subprocess, "run", return_value=mock.Mock(returncode=5, stdout=""))):
            self.assertFalse(private_files.restrict(__file__))


class StartCheckCostOnWindows(unittest.TestCase):
    """NEW-89: the Windows start check costs a handful of icacls calls whatever the number of backup files."""
    OWNER = "PC" + chr(92) + "me"

    def layout(self, tmp, n):
        from types import SimpleNamespace
        data = Path(tmp) / "data"
        backups = data / "backups"
        (backups / "platform").mkdir(parents=True)
        files = [backups / "platform" / f"b{i}.zip" for i in range(n)]
        for f in files:
            f.write_text("x")
        return SimpleNamespace(data=data, backups=backups, agent=Path(tmp) / "agent"), files

    def fake_icacls(self, files, explicit=(), inherited_other=()):
        """icacls output as Windows prints it: one block per path for /T, a one-line owner entry for a single path."""
        calls = []
        me, other = self.OWNER, "Everyone"

        def run(cmd, **kw):
            calls.append(list(cmd))
            if "/T" in cmd:
                out = f"{cmd[1]} {me}:(OI)(CI)(F)\n\n"
                for f in files:
                    pad = " " * len(str(f))
                    out += f"{f} {me}:(I)(F)\n"
                    if f in inherited_other:
                        out += f"{pad} {other}:(I)(R)\n"
                    if f in explicit:
                        out += f"{pad} {other}:(R)\n"
                    out += "\n"
                return mock.Mock(returncode=0, stdout=out + "Successfully processed 1 files; Failed processing 0 files\n")
            return mock.Mock(returncode=0, stdout=f"{cmd[1]} {me}:(F)\n\nSuccessfully processed 1 files\n")
        return run, calls

    def secure(self, paths, run):
        with mock.patch.object(private_files, "ACLS", True), mock.patch.object(private_files, "ENFORCED", False), \
                mock.patch.object(private_files, "_owner", return_value=self.OWNER), \
                mock.patch.object(private_files.subprocess, "run", side_effect=run):
            return private_files.secure(paths)

    def test_the_number_of_calls_does_not_grow_with_the_number_of_backup_files(self):
        import tempfile
        counts = []
        for n in (3, 60):
            with tempfile.TemporaryDirectory() as tmp:
                paths, files = self.layout(tmp, n)
                run, calls = self.fake_icacls([str(f) for f in files])
                self.assertEqual(self.secure(paths, run), [])
                counts.append(len(calls))
        self.assertEqual(counts[0], counts[1], counts)
        self.assertLessEqual(counts[1], 6, counts)

    def test_a_backup_with_its_own_looser_entry_is_found_and_tightened_but_inherited_ones_are_not(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            paths, files = self.layout(tmp, 5)
            strs = [str(f) for f in files]
            run, calls = self.fake_icacls(strs, explicit={strs[2]}, inherited_other={strs[3]})
            tightened = self.secure(paths, run)
            self.assertEqual([str(p) for p in tightened], [strs[2]])
            fixing = [c for c in calls if "/inheritance:r" in c]
            self.assertEqual([c[1] for c in fixing], [strs[2]])
            self.assertIn(self.OWNER + ":F", fixing[0])

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_real_icacls_an_explicit_grant_on_one_backup_is_removed_and_the_rest_are_covered_by_the_folder(self):
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            paths, files = self.layout(tmp, 12)
            subprocess.run(["icacls", str(files[4]), "/grant", "Everyone:R"], capture_output=True, check=True)
            self.assertTrue(private_files.looser(files[4]))
            tightened = private_files.secure(paths)
            self.assertIn(files[4], tightened)
            self.assertIn(paths.data, tightened, "the data folder passes owner-only access down to the backups")
            for f in files:
                self.assertFalse(private_files.looser(f), f)
            self.assertEqual(files[0].read_text(), "x", "the owner still reads it")
            self.assertEqual(private_files.secure(paths), [], "a second start finds nothing")


class EveryWayIn(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.addCleanup(self._repo.__exit__, None, None, None)

    def platform(self):
        p = Platform(self.paths, start_threads=False)
        self.addCleanup(p.close)
        return p

    def test_json_files_with_secrets_are_made_owner_only_before_they_are_renamed_into_place(self):
        rec = Recorded(self)
        write_json(self.paths.data / "envs" / "demo.qa.secrets.json", {"password": "x"}, backup_dir=self.paths.backups)
        write_json(self.paths.data / "envs" / "demo.qa.secrets.json", {"password": "y"}, backup_dir=self.paths.backups)
        write_json(self.paths.data / "settings.json", {"a": 1})
        names = rec.names()
        self.assertTrue(any(n.startswith("demo.qa.secrets.json.") and n.endswith(".tmp") for n in names), names)
        self.assertTrue(any(n.startswith("demo.qa.secrets.") and n != "demo.qa.secrets.json" and
                            not n.endswith(".tmp") for n in names), "its backup copy too")
        self.assertFalse(rec.any_named("settings.json"))

    def test_users_mfa_database_backups_and_restores(self):
        rec = Recorded(self)
        p = self.platform()
        self.assertIn("qeip.sqlite", rec.names(), "a new database")
        p.auth.create_user("ann", "a long secret 1", platform_admin=True)
        self.assertFalse((self.paths.data / "users.json").exists(), "password hashes are in the database now (ARC-50)")
        p.settings.save({"auth.mfa": True})
        p.auth.mfa_setup("ann")
        self.assertFalse(rec.any_named("mfa.secrets.json"), "the authenticator secrets are in the database (ARC-50)")
        self.assertIn("ann", p.store.doc_get("mfa_secrets")[0])
        copy = p.store.backup_to(self.paths.backups / "db" / "copy.sqlite")
        self.assertIn(copy, rec.paths, "a copy of the database")
        write_json(self.paths.data / "envs" / "demo.qa.secrets.json", {"password": "x"})
        row = p.backups.create("test", secrets=True)
        self.assertIn(row["name"], rec.names(), "a full backup")
        data = (p.backups.folder / row["name"]).read_bytes()
        uploaded = p.backups.import_file(data, "test")
        self.assertIn(uploaded["name"], rec.names(), "an uploaded backup")
        rec.paths.clear()
        p.backups.restore(uploaded["name"], "test", confirm=uploaded["name"])
        self.assertIn("demo.qa.secrets.json", rec.names(), "a restored secrets file")

    def test_the_start_check_tightens_what_it_finds_and_says_so(self):
        helpers.write(self.paths.data / "password_resets.json", {})
        helpers.write(self.paths.data / "envs" / "demo.qa.secrets.json", {})
        helpers.write(self.paths.agent / ".env", "A=1\n")
        helpers.write(self.paths.data / "page_scans" / "s1" / "users.json", {})       # a bulky folder: not walked
        helpers.write(self.paths.data / "settings.json", {})
        rec = Recorded(self)
        p = self.platform()
        names = [str(x) for x in rec.paths]
        for wanted in (self.paths.data, self.paths.data / "password_resets.json.migrated-to-db", self.paths.data / "envs" / "demo.qa.secrets.json",
                       self.paths.agent / ".env", self.paths.agent / "crawl_configs" / "demo.secrets.json"):
            self.assertIn(str(wanted), names)
        self.assertNotIn(str(self.paths.data / "settings.json"), names)
        self.assertNotIn(str(self.paths.data / "page_scans" / "s1" / "users.json"), names)
        events = p.store.rows("events", {"kind": "file_permissions"})
        self.assertEqual(len(events), 1)
        self.assertIn("readable by this account only", events[0]["message"])

    def test_a_tls_key_others_can_read_is_reported_not_changed(self):
        key = self.paths.repo / "server.key"
        key.write_text("k", encoding="utf-8")
        with mock.patch.object(private_files, "ENFORCED", True):
            looser = bool(key.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO))
            self.assertEqual(bool(private_files.key_warning(key)), looser)
        self.assertEqual(private_files.key_warning(None), "")

    @unittest.skipIf(os.name == "nt", "file modes are POSIX only")
    def test_real_modes_on_posix(self):
        os.chmod(self.paths.data, 0o755) if self.paths.data.exists() else None
        p = self.platform()
        p.auth.create_user("ann", "a long secret 1", platform_admin=True)
        row = p.backups.create("test")
        for f in (self.paths.data / "users.json", self.paths.db, p.backups.folder / row["name"]):
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600, f)
        self.assertEqual(stat.S_IMODE(self.paths.data.stat().st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
