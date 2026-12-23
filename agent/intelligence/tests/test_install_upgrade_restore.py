"""
TST-17: an installation made from the repository in a temp folder, upgraded by pulling a second commit, and
restored from a backup, with the installation's data checked at each step. Slow (clones the repository twice, runs the
portal's command line five times): listed in tools/slow_tests.json. No network: the clones are local and the
installation runs with this test's own Python and its packages.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401  (sets QEIP_LAYOUT=in-tree: a test never makes the default home)

ROOT = Path(__file__).resolve().parents[3]
GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "core.autocrlf=false"]


def git(folder, *args):
    return subprocess.run([*GIT, "-C", str(folder), *args], capture_output=True, text=True, check=True, timeout=300)


class InstallUpgradeRestore(unittest.TestCase):
    def setUp(self):
        cls = self
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        # the origin: the repository as committed (HEAD), a clone of it, to which the upgrade is committed later
        cls.origin = cls.tmp / "origin"
        subprocess.run([*GIT, "clone", "--quiet", "--local", str(ROOT), str(cls.origin)], check=True,
                       capture_output=True, timeout=600)
        # the installation: a clone of the origin at the first commit
        cls.install = cls.tmp / "install"
        subprocess.run([*GIT, "clone", "--quiet", "--local", str(cls.origin), str(cls.install)], check=True,
                       capture_output=True, timeout=600)

    def tearDown(self):
        cls = self
        def writable(func, path, _exc):
            os.chmod(path, 0o700)
            func(path)
        shutil.rmtree(cls.tmp, onerror=writable)

    def run_platform(self, *args, env=None, check=True):
        full = {k: v for k, v in os.environ.items() if k != "QEIP_HOME"}
        full.setdefault("QEIP_LAYOUT", "in-tree")     # never the default home (DEC-41)
        full.update(env or {})
        done = subprocess.run([sys.executable, str(self.install / "agent" / "intelligence" / "run_platform.py"), *args],
                              capture_output=True, text=True, timeout=300, env=full, cwd=str(self.install))
        if check:
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done

    def add_event(self, data, message, env=None):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from qeip.config import Paths; from qeip.store import Store;"
                "p = Paths.discover(data_dir=sys.argv[2]); s = Store(p.db); s.event('note', sys.argv[3]); s.close()")
        full = {k: v for k, v in os.environ.items() if k != "QEIP_HOME"}
        full.setdefault("QEIP_LAYOUT", "in-tree")     # never the default home (DEC-41)
        full.update(env or {})
        # Paths.discover reads the repository the qeip package sits in: the installation
        subprocess.run([sys.executable, "-c", code, str(self.install / "agent" / "intelligence"), str(data), message],
                       check=True, capture_output=True, text=True, timeout=120, env=full)

    @staticmethod
    def messages(data):
        db = sqlite3.connect(str(Path(data) / "qeip.sqlite"))
        try:
            return [r[0] for r in db.execute("SELECT message FROM events ORDER BY id")]
        finally:
            db.close()

    def test_install_upgrade_and_restore_keep_the_data(self):
        data = self.tmp / "install-data"
        version_before = (self.install / "VERSION").read_text(encoding="utf-8").strip()

        # first start on a clean clone: the database is made, one record written
        self.run_platform("migrate", "--data", str(data))
        self.add_event(data, "recorded before the upgrade")
        mine = self.install / "agent" / "intelligence" / "config" / "mine.json"     # the installation's own file
        mine.write_text("kept", encoding="utf-8")
        made = self.run_platform("backup", "--data", str(data)).stdout
        self.assertIn("Backup made", made)

        # the upgrade: a second commit in the origin, pulled into the installation, the database migrated
        (self.origin / "VERSION").write_text("999.0.0\n", encoding="utf-8")
        (self.origin / "agent" / "added_by_the_upgrade.txt").write_text("new", encoding="utf-8")
        git(self.origin, "add", "VERSION", "agent/added_by_the_upgrade.txt")
        git(self.origin, "commit", "--quiet", "-m", "the upgrade")
        git(self.install, "pull", "--quiet", "--ff-only")
        self.assertNotEqual(version_before, (self.install / "VERSION").read_text(encoding="utf-8").strip())
        self.assertTrue((self.install / "agent" / "added_by_the_upgrade.txt").exists())
        self.run_platform("migrate", "--data", str(data))
        self.assertIn("recorded before the upgrade", self.messages(data), "the data survives the upgrade")
        self.assertEqual(mine.read_text(encoding="utf-8"), "kept")

        # a change made after the backup is lost on purpose by restoring; what was backed up comes back
        self.add_event(data, "recorded after the backup")
        mine.write_text("changed", encoding="utf-8")
        name = made.split("Backup made:")[1].split("(")[0].strip()
        self.run_platform("restore", name, "--yes", "--data", str(data))
        self.assertEqual(self.messages(data).count("recorded before the upgrade"), 1)
        self.assertNotIn("recorded after the backup", self.messages(data), "the database is as it was backed up")
        self.assertEqual(mine.read_text(encoding="utf-8"), "kept")

    def test_the_installations_own_config_in_a_state_folder_survives_a_hard_reset_of_the_code(self):
        """GAP-94: QEIP_HOME keeps the settings out of the code tree: git reset --hard and a pull leave them."""
        home = self.tmp / "state-home"
        env = {"QEIP_HOME": str(home), "QE_DATABASE": "sqlite"}      # a new installation: SQLite is chosen on purpose (NEW-81)
        self.run_platform("migrate", env=env)             # first start: the existing config is copied to the home
        settings = home / "config" / "settings.json"
        self.assertTrue(settings.exists(), "config copied to QEIP_HOME on the first start")
        settings.write_text(json.dumps({"mine": True}), encoding="utf-8")
        self.assertTrue((home / "data" / "qeip.sqlite").exists(), "the data folder follows QEIP_HOME")
        git(self.install, "reset", "--hard", "--quiet")
        git(self.install, "pull", "--quiet", "--ff-only")
        self.run_platform("migrate", env=env)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"mine": True})
        self.assertFalse(git(self.install, "status", "--porcelain").stdout.strip(),
                         "nothing of the installation's own state shows as a change of the code")


if __name__ == "__main__":
    unittest.main()
