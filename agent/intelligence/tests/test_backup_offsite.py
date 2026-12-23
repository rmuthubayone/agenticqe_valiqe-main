"""GAP-96: download and upload of a backup (administrators only, audited, checked), the scheduled full backup through
the housekeeping tick, a second target folder, and backup / restore with the server stopped."""

import base64
import contextlib
import io
import json
import tempfile
import time
import unittest
from unittest import mock
import zipfile
from pathlib import Path

import helpers
import run_platform
from test_identity import Server


class Offsite(Server):
    def make(self):
        return self.call("/api/backups", "POST", {}, cookie=self.admin)[1]["backup"]["name"]

    def upload(self, data, cookie=None):
        return self.call("/api/backups/upload", "POST", {"file": base64.b64encode(data).decode()},
                         cookie=cookie or self.admin)

    def test_download_then_upload_gives_a_listed_backup_and_is_audited(self):
        name = self.make()
        status, data, _ = self.call(f"/api/backups/{name}/download", cookie=self.admin, raw=True)
        self.assertEqual(status, 200)
        self.assertEqual(data[:2], b"PK")
        status, body, _ = self.upload(data)
        self.assertEqual(status, 200, body)
        self.assertNotEqual(body["backup"]["name"], name)
        self.assertEqual(len(self.call("/api/backups", cookie=self.admin)[1]["backups"]), 2)
        self.assertEqual(len(self.audit("backup_downloaded")), 1)
        self.assertEqual(len(self.audit("backup_uploaded")), 1)

    def test_a_bad_upload_is_refused_and_writes_nothing(self):
        before = len(list(self.p.backups.folder.glob("*.zip"))) if self.p.backups.folder.is_dir() else 0
        self.assertEqual(self.upload(b"not a zip")[0], 400)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:           # a valid backup shape with a path that escapes
            z.writestr("manifest.json", json.dumps({"kind": "valiqe-backup", "schema_version": 0}))
            z.writestr("database/qeip.sqlite", "x")
            z.writestr("agent/../../escaped.txt", "x")
        status, body, _ = self.upload(buf.getvalue())
        self.assertEqual(status, 400, body)
        self.assertIn("outside", json.dumps(body))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:           # a zip that is not a VALIQE backup
            z.writestr("manifest.json", json.dumps({"kind": "other"}))
        self.assertEqual(self.upload(buf.getvalue())[0], 400)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:           # from a newer database
            z.writestr("manifest.json", json.dumps({"kind": "valiqe-backup", "schema_version": 9999}))
            z.writestr("database/qeip.sqlite", "x")
        self.assertEqual(self.upload(buf.getvalue())[0], 400)
        after = len(list(self.p.backups.folder.glob("*.zip"))) if self.p.backups.folder.is_dir() else 0
        self.assertEqual(after, before)

    def test_a_non_administrator_cannot_download_or_upload(self):
        name = self.make()
        self.add_user("pam", "project_admin")
        pam = self.chosen_password("pam")
        self.assertEqual(self.call(f"/api/backups/{name}/download", cookie=pam, raw=True)[0], 403)
        self.assertEqual(self.upload(b"x", cookie=pam)[0], 403)
        self.assertEqual(self.call(f"/api/backups/..%2Fusers.json/download", cookie=self.admin, raw=True)[0], 404)

    def test_the_housekeeping_tick_makes_the_scheduled_backup_once_a_day_and_copies_it(self):
        second = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(second, ignore_errors=True))
        s = self.p.settings
        hk = self.p.housekeeping
        noon = time.mktime((2026, 11, 25, 12, 0, 0, 0, 0, -1))
        hk.daily(noon)
        self.assertEqual(self.p.backups.list(), [], "off by default: nothing is made")
        s.save({"backup.enabled": True, "backup.time": "02:00", "backup.keep": 2,
                "backup.second_target": str(second)})
        hk.daily(time.mktime((2026, 11, 25, 1, 0, 0, 0, 0, -1)))
        self.assertEqual(self.p.backups.list(), [], "before the time of day")
        hk.daily(noon)
        rows = self.p.backups.list()
        self.assertEqual([r["reason"] for r in rows], ["scheduled"])
        self.assertTrue((second / rows[0]["name"]).is_file(), "copied to the second folder")
        hk.daily(noon + 60)
        self.assertEqual(len(self.p.backups.list()), 1, "once a day")
        for day in (26, 27):                        # keep-count: the oldest scheduled one goes, here and there
            hk.daily(time.mktime((2026, 11, day, 12, 0, 0, 0, 0, -1)))
        names = [r["name"] for r in self.p.backups.list()]
        self.assertEqual(len(names), 2)
        self.assertEqual(len(list(second.glob("valiqe-backup-*.zip"))), 2)

    def test_two_daily_runs_at_once_make_one_scheduled_backup(self):
        import threading
        self.p.settings.save({"backup.enabled": True, "backup.time": "02:00"})
        noon = time.mktime((2026, 11, 25, 12, 0, 0, 0, 0, -1))
        real = self.p.backups.create

        def slow(*args, **kwargs):
            time.sleep(0.5)                     # the window in which a second run would see no backup yet
            return real(*args, **kwargs)
        self.p.backups.create = slow
        self.addCleanup(setattr, self.p.backups, "create", real)
        threads = [threading.Thread(target=self.p.housekeeping.daily, args=(noon,)) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([r["reason"] for r in self.p.backups.list()], ["scheduled"])

    def test_a_second_folder_that_cannot_be_written_does_not_stop_the_backup(self):
        blocker = Path(tempfile.mkdtemp()) / "file"
        blocker.write_text("x")
        self.p.settings.save({"backup.enabled": True, "backup.time": "00:00",
                              "backup.second_target": str(blocker / "sub")})
        row = self.p.backups.scheduled(time.mktime((2026, 11, 25, 12, 0, 0, 0, 0, -1)))
        self.assertIn("copy_error", row)
        self.assertEqual(len(self.p.backups.list()), 1)


class CommandLine(Server):
    def test_backup_and_restore_with_the_server_stopped(self):
        self.p.close()                              # the lock is free: the server is stopped
        patch = mock.patch("qeip.config.Paths.discover", return_value=self.paths)   # the throwaway repository
        patch.start()
        self.addCleanup(patch.stop)
        case = self.paths.agent / "input" / "test_cases" / "t1" / "test_case.json"
        original = case.read_text(encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_platform.main(["backup", "--data", str(self.paths.data)])
        self.assertIn("Backup made:", out.getvalue())
        path = Path(out.getvalue().split("Backup made:")[1].split("  (")[0].strip())
        self.assertTrue(path.is_file())
        case.write_text("{}", encoding="utf-8")
        with self.assertRaises(SystemExit):         # no --yes
            run_platform.main(["restore", str(path), "--data", str(self.paths.data)])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_platform.main(["restore", str(path), "--yes", "--data", str(self.paths.data)])
        self.assertIn("Restored", out.getvalue())
        self.assertEqual(case.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()
