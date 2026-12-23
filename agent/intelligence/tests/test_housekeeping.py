"""
Housekeeping (retention): what is deleted from data/, what is always kept.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import helpers
from qeip import in_use
from qeip.config import SETTINGS_FIELDS
from qeip.api import Platform

DAY = 86400


def age(path, days):
    t = time.time() - days * DAY
    os.utime(path, (t, t))


class HousekeepingTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.p = Platform(self.paths, start_threads=False)
        self.hk = self.p.housekeeping

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def scan(self, status, days, **extra):
        item = self.p.page_scans.new_item("demo", "default", "https://demo.example.com/", **extra)
        helpers.write(self.p.page_scans.root / item["id"] / "page" / "crawl_report.json", {"finished": True})
        item.update(status=status, created_at=time.time() - days * DAY)
        self.p.page_scans._write(item)
        return item["id"]

    def test_scans_sessions_and_files(self):
        root = self.p.page_scans.root
        pending_old = self.scan("pending", 90)
        saved_old = self.scan("saved", 40)
        discarded_new = self.scan("discarded", 2)
        failed_old = self.scan("failed", 40)
        lost = self.scan("scanning", 0.1)          # 2.4 hours
        recrawl_running = self.scan("recrawl", 40)
        job = self.p.store.create_job("crawl", app="demo", title="r", command=["x"])
        self.p.store.update_job(job, status="RUNNING")
        item = self.p.page_scans._read(recrawl_running)
        self.p.page_scans._write(dict(item, recrawl_job=job))

        rec = self.paths.data / "recordings"
        old_session, busy_session, new_session = rec / "s-old", rec / "s-busy", rec / "s-new"
        for s in (old_session, busy_session, new_session):
            helpers.write(s / "session.json", {})
        for s in (old_session, busy_session):
            age(s / "session.json", 30)
            age(s, 30)
        rjob = self.p.store.create_job("record", app="demo", title="rec", command=["x"],
                                       params={"session": str(busy_session)})
        self.p.store.update_job(rjob, status="RUNNING")
        in_use.mark([busy_session], rjob)
        age(busy_session, 30)

        backups = self.paths.backups
        for name, days in (("demo.20260101-000000.json", 200), ("demo.20260201-000000.json", 150),
                           ("settings.20260101-000000.json", 200)):
            helpers.write(backups / name, {})
            age(backups / name, days)
        helpers.write(self.paths.exports / "old.pdf", "x")
        age(self.paths.exports / "old.pdf", 60)
        helpers.write(self.paths.logs / "1.log", "x")
        age(self.paths.logs / "1.log", 60)

        report = self.hk.clean()
        left = {p.parent.name for p in root.glob("*/item.json")}
        self.assertEqual(left, {pending_old, discarded_new, lost, recrawl_running},
                         "a pending scan, a recent one, a lost one and one whose re-crawl runs stay")
        self.assertNotIn(saved_old, left)
        self.assertNotIn(failed_old, left)
        self.assertEqual(self.p.page_scans._read(lost)["status"], "scanning", "lost only after some hours")
        self.assertEqual({s.name for s in rec.iterdir()}, {"s-busy", "s-new"})
        self.assertEqual(sorted(f.name for f in backups.iterdir() if f.is_file()),
                         ["demo.20260201-000000.json", "settings.20260101-000000.json"],
                         "the newest backup of each file is kept however old")
        self.assertFalse((self.paths.exports / "old.pdf").exists())
        self.assertFalse((self.paths.logs / "1.log").exists())
        self.assertEqual(report["removed"], {"logs": 1, "page_scans": 2, "recordings": 1, "exports": 1, "backups": 1,
                                             "run_results": 0, "deleted": 0, "scenario_results": 0, "removed_copies": 0})
        self.assertGreater(report["freed"], 0)
        self.assertTrue(self.p.store.rows("events", {"kind": "housekeeping"}))

        # a scan still "scanning" hours later with no job: failed, kept until it ages out
        self.hk.clean(now=time.time() + 7 * 3600)
        self.assertEqual(self.p.page_scans._read(lost)["status"], "failed")

    def test_a_projects_old_recording_sessions_go_and_journey_tries_stay(self):
        """SEC-52: sessions are kept by project (data/by_project/<project>/recordings/<id>)."""
        own = self.paths.data / "by_project" / "team-a" / "recordings"
        older = self.paths.data / "recordings"
        for home in (own, older):
            helpers.write(home / "s-old" / "session.json", {})
            helpers.write(home / "tries" / "demo" / "j.json", {"reached": True})
            for f in (home / "s-old" / "session.json", home / "s-old", home / "tries"):
                age(f, 30)
        report = self.hk.clean()
        for home in (own, older):
            self.assertFalse((home / "s-old").exists(), home)
            self.assertTrue((home / "tries" / "demo" / "j.json").exists(), "a try is not a session")
        self.assertEqual(report["removed"]["recordings"], 2)

    def test_in_use_marker_protects_only_while_its_job_lives(self):
        """BUG-91, DEC-31: a folder is busy by a live marker, not by its name."""
        rec = self.paths.data / "recordings"
        folders = {n: rec / n for n in ("live", "ended", "gone", "unmarked")}
        for f in folders.values():
            helpers.write(f / "session.json", {})
        live = self.p.store.create_job("record", title="a", command=["x"], params={"session": str(folders["live"])})
        ended = self.p.store.create_job("record", title="b", command=["x"], params={"session": str(folders["ended"])})
        gone = self.p.store.create_job("record", title="c", command=["x"], params={"session": str(folders["gone"])})
        # the name matches a running job but no marker was written: not protected any more
        unmarked = self.p.store.create_job("record", title="d", command=["x"],
                                           params={"session": str(folders["unmarked"])})
        for j in (live, ended, gone, unmarked):
            self.p.store.update_job(j, status="RUNNING")
        for name, job in (("live", live), ("ended", ended), ("gone", gone)):
            in_use.mark([folders[name]], job)
        self.p.store.update_job(ended, status="DONE")                   # its job ended: the marker is stale
        self.p.store.update_job(gone, status="FAILED")                  # lost with a crash: stale too
        for f in folders.values():
            for part in (f / "session.json", f / in_use.MARKER, f):
                if part.exists():
                    age(part, 30)
        self.hk.clean()
        self.assertEqual({s.name for s in rec.iterdir()}, {"live"})

    def test_a_job_leaves_its_marker_while_it_runs_and_none_after(self):
        folder = self.paths.data / "recordings" / "s-job"
        job = self.p.runner.submit("record", [__import__("sys").executable, "-c", "import time; time.sleep(30)"],
                                   cwd=self.paths.repo, params={"session": str(folder)})
        self.assertTrue((folder / in_use.MARKER).is_file(), "written when the job is queued")
        self.assertTrue(self.hk._busy(folder))
        deadline = time.time() + 20
        while self.p.store.get_job(job)["status"] != "RUNNING" and time.time() < deadline:
            time.sleep(0.1)
        self.assertTrue((folder / in_use.MARKER).is_file())
        self.p.runner.cancel(job)
        deadline = time.time() + 30
        while (folder / in_use.MARKER).exists() and time.time() < deadline:
            time.sleep(0.2)
        self.assertFalse((folder / in_use.MARKER).exists(), "removed when the job ends, also cancelled")
        self.assertFalse(self.hk._busy(folder))

    # BUG-91
    def test_the_daily_clean_up_runs_a_full_audit_check_and_renews_the_checkpoint(self):     # DEC-36
        for i in range(3):
            self.p.store.audit("config_saved", f"t{i}")
        report = self.hk.clean()
        self.assertEqual(report["audit_check"]["ok"], True)
        self.assertGreaterEqual(report["audit_check"]["rows"], 3, "every record, not only the new ones")
        self.assertTrue((self.paths.data / "audit_checkpoint.json").exists())
        self.p.store.audit("config_saved", "later")
        self.assertEqual(self.hk.clean()["audit_check"]["rows"], self.p.store.verify_audit(full=True)["rows"])

    def test_a_session_written_deep_inside_an_old_looking_folder_is_not_old(self):
        rec = self.paths.data / "recordings"
        helpers.write(rec / "s-active" / "steps" / "late" / "step.json", {})
        helpers.write(rec / "s-stale" / "steps" / "early" / "step.json", {})
        for f in (rec / "s-stale" / "steps" / "early" / "step.json", rec / "s-stale" / "steps" / "early",
                  rec / "s-stale" / "steps", rec / "s-stale"):
            age(f, 30)
        age(rec / "s-active", 30)                         # the folder itself looks old: only its depths are new
        self.hk.clean()
        self.assertTrue((rec / "s-active").exists(), "a session still written to is kept")
        self.assertFalse((rec / "s-stale").exists())

    def test_old_crawl_history_downloads_and_sessions_go_the_newest_good_result_stays(self):
        """GAP-75: a page's earlier crawl versions, kept downloads and saved sign-ins have an age limit."""
        out = self.paths.crawl_out / "demo"
        history = self.paths.crawl_out / "demo.history"
        helpers.write(out / "home" / "crawl_report.json", {"finished": True})
        helpers.write(out / "cart" / "crawl_report.json", {"finished": False, "error": "HTTP 500"})
        for page, version, finished in (("home", "20250101-000000-01", True), ("home", "20250102-000000-01", True),
                                        ("cart", "20250101-000000-01", True), ("cart", "20250102-000000-01", False),
                                        ("gone", "20250101-000000-01", True)):
            helpers.write(history / page / version / "crawl_report.json", {"finished": finished})
        today = time.strftime("%Y%m%d-%H%M%S-01")
        helpers.write(history / "home" / today / "crawl_report.json", {"finished": True})
        helpers.write(out / "downloads" / "document.pdf", "x")
        helpers.write(out / "downloads" / "new.pdf", "x")
        helpers.write(out / "downloads" / ".gitignore", "*")
        age(out / "downloads" / "document.pdf", 40)
        age(out / "downloads" / ".gitignore", 40)
        sessions = self.paths.sessions
        helpers.write(sessions / "demo_member.json", {"cookies": []})
        helpers.write(sessions / "demo_buyer.json", {"cookies": []})
        age(sessions / "demo_member.json", 2)

        job = self.p.store.create_job("crawl", app="demo", title="c", command=["x"])
        self.p.store.update_job(job, status="RUNNING")
        report = self.hk.clean()
        self.assertTrue((sessions / "demo_member.json").exists(), "never while a crawl runs: it may use it")
        self.p.store.update_job(job, status="DONE")
        self.assertEqual(self.hk.clean()["removed"]["sign_in_sessions"], 1)
        left = {f"{p.name}/{v.name}" for p in history.iterdir() for v in p.iterdir()}
        self.assertEqual(left, {f"home/{today}", "cart/20250101-000000-01",
                                "gone/20250101-000000-01"},
                         "old versions go; a page whose current crawl failed (or that is gone) keeps its newest "
                         "finished one")
        self.assertTrue((out / "home" / "crawl_report.json").exists(), "the current results are never touched")
        self.assertEqual(sorted(f.name for f in (out / "downloads").iterdir()), [".gitignore", "new.pdf"])
        self.assertEqual(sorted(f.name for f in sessions.iterdir()), ["demo_buyer.json"])
        self.assertEqual((report["removed"]["crawl_history"], report["removed"]["crawl_downloads"]), (3, 1))
        self.assertIn("crawl_outputs", [a["area"] for a in self.hk.usage()["areas"]])

    def test_old_crawl_backups_health_generated_and_step_rows_go_recent_ones_stay(self):
        """GAP-106: the rest of the growing areas, by age, never a recent item, never while a job runs."""
        old = time.time() - 400 * DAY
        ws = self.paths.workspace
        spots = {"backups": ws / "input" / "crawl_backups", "generated": self.paths.generated}
        for name, root in spots.items():
            for kind, when in (("old", old), ("new", time.time())):
                f = root / f"{kind}_item" / "a.txt"
                helpers.write(f, "x")
                os.utime(f, (when, when))
                os.utime(f.parent, (when, when))
        health = self.paths.data / "crawl_health"
        for kind, when in (("old", old), ("new", time.time())):
            helpers.write(health / f"{kind}.json", "{}")
            os.utime(health / f"{kind}.json", (when, when))
        self.p.settings.save({"retention.generated_days": 30, "retention.step_days": 30})
        self.p.store.add_rows("step_outcomes", [{"job_id": "j", "test": "t", "recorded_at": old},
                                               {"job_id": "j", "test": "t", "recorded_at": time.time()}])
        report = self.hk.clean()
        for name, root in spots.items():
            self.assertFalse((root / "old_item").exists(), name)
            self.assertTrue((root / "new_item").exists(), name)
        self.assertFalse((health / "old.json").exists())
        self.assertTrue((health / "new.json").exists())
        self.assertEqual(len(self.p.store.rows("step_outcomes")), 1)
        self.assertEqual(report["removed"]["step_rows"], 1)

    def test_old_build_snapshots_from_earlier_versions_are_left_alone(self):
        """NEW-79: builds no longer keep snapshots; the folders of earlier versions are user data, never removed."""
        old = time.time() - 400 * DAY
        f = self.paths.data / "builds" / "jold" / "a.txt"
        helpers.write(f, "x")
        os.utime(f, (old, old))
        os.utime(f.parent, (old, old))
        self.hk.clean()
        self.assertTrue(f.exists())
        self.assertNotIn("retention.build_snapshot_days", [f["key"] for f in SETTINGS_FIELDS])

    def test_a_linked_crawl_health_folder_is_not_cleaned(self):
        """GAP-106 rework: a junction in place of a project's crawl_health folder is skipped, its target kept."""
        import subprocess
        old = time.time() - 400 * DAY
        target = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, target, True)
        f = target / "old.json"
        helpers.write(f, "{}")
        os.utime(f, (old, old))
        link = self.paths.data / "by_project" / "p1" / "crawl_health"
        link.parent.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                      capture_output=True).returncode == 0
            else:
                os.symlink(target, link)
                made = True
        except OSError:
            made = False
        if not made:
            self.skipTest("a junction cannot be made here")
        self.hk.clean()
        self.assertTrue(f.exists())

    def test_old_items_stay_while_a_job_runs(self):
        old = time.time() - 400 * DAY
        f = self.paths.data / "builds" / "j1" / "a.txt"
        helpers.write(f, "x")
        os.utime(f, (old, old))
        os.utime(f.parent, (old, old))
        job = self.p.store.create_job("crawl", app="demo", title="r", command=["x"])
        self.p.store.update_job(job, status="RUNNING")
        self.hk.clean()
        self.assertTrue(f.exists())

    def test_readiness_names_withheld_secrets_never_values(self):
        """GAP-102: the Readiness screen line lists names only; a name in jobs.secret_names is no longer withheld."""
        os.environ["ZZ_SERVICE_PASSWORD"] = "hunter2-value"
        try:
            check = self.p.readiness._withheld()
            self.assertEqual(check["status"], "WARN")
            self.assertIn("ZZ_SERVICE_PASSWORD", check["detail"])
            self.assertNotIn("hunter2-value", str(check))
            self.p.settings.save({"jobs.secret_names": "zz_service_password"})
            self.assertNotIn("ZZ_SERVICE_PASSWORD", self.p.readiness._withheld()["detail"])
        finally:
            del os.environ["ZZ_SERVICE_PASSWORD"]

    def test_settings_usage_and_daily(self):
        self.p.settings.save({"retention.scan_days": 1})
        gone = self.scan("discarded", 2)
        usage = self.hk.usage()
        self.assertIn("page_scans", [a["area"] for a in usage["areas"]])
        self.assertGreater(usage["total"], 0)
        self.assertIsNone(self.hk.daily(), "already cleaned today when the platform started")
        self.assertIsNotNone(self.hk.daily(now=time.time() + DAY))
        self.assertFalse((self.p.page_scans.root / gone).exists())
        self.assertEqual(self.hk.usage()["last"]["removed"]["page_scans"], 1)

    def test_old_run_results_and_deleted_items_go_the_newest_and_busy_stay(self):
        runs = self.paths.data / "suite_runs"
        for i in range(23):
            helpers.write(runs / f"2026010{i:02d}" / "output.xml", "<robot/>")
            age(runs / f"2026010{i:02d}", 200 - i)            # 00 oldest ... 22 newest
        busy = self.p.store.create_job("suite", title="run", command=["x"], params={"results": "data/suite_runs/202601000"})
        self.p.store.update_job(busy, status="RUNNING")
        in_use.mark([runs / "202601000"], busy)
        age(runs / "202601000", 200)
        helpers.write(self.paths.data / "deleted" / "test_cases" / "old-case" / "case.json", {})
        helpers.write(self.paths.data / "deleted" / "test_cases" / "new-case" / "case.json", {})
        age(self.paths.data / "deleted" / "test_cases" / "old-case", 120)
        report = self.hk.clean()
        left = sorted(f.name for f in runs.iterdir())
        self.assertEqual(len(left), 21, "the newest 20 and the busy one")
        self.assertIn("202601000", left, "a run a job still writes is never removed")
        self.assertEqual(report["removed"]["run_results"], 2)
        self.assertFalse((self.paths.data / "deleted" / "test_cases" / "old-case").exists())
        self.assertTrue((self.paths.data / "deleted" / "test_cases" / "new-case").exists())
        self.assertEqual(report["removed"]["deleted"], 1)

    def test_scenario_builder_results_go_only_when_turned_on(self):
        folder = self.paths.repo / "Scenarios Home"
        helpers.write(folder / "frameworks.json", {"frameworks": {}})
        (folder / "Scenarios").mkdir(parents=True)
        runs = []
        for n in range(23):
            run = folder / "Results" / f"Login-202601{n:02d}"
            helpers.write(run / "log.html", "x")
            age(run, 400 - n)
            runs.append(run)
        helpers.write(folder / "Results" / "Deleted Scenarios" / "old.json", {})
        age(folder / "Results" / "Deleted Scenarios", 900)
        self.p.settings.save({"scenario.project": str(folder)})
        self.hk.clean()
        self.assertTrue(all(r.is_dir() for r in runs), "off by default: nothing in a scenario folder is removed")
        self.p.settings.save({"retention.scenario_result_days": 30})
        report = self.hk.clean()
        self.assertEqual(report["removed"]["scenario_results"], 3, "the newest 20 stay whatever their age")
        self.assertEqual([r.is_dir() for r in runs[:3]], [False] * 3)
        self.assertTrue(all(r.is_dir() for r in runs[3:]))
        self.assertTrue((folder / "Results" / "Deleted Scenarios").is_dir())

    def test_a_workspaces_deleted_items_age_out_too(self):
        project = self.p.projects.create("Team W", "")
        old = self.paths.data / "workspaces" / project["id"] / "data" / "deleted" / "test_cases" / "t1"
        helpers.write(old / "test_case.json", {})
        age(old, 200)
        self.hk.clean()
        self.assertFalse(old.exists())

    def test_old_dated_copies_under_a_frameworks_agent_removed_folder_go(self):
        """NEW-37: <framework>/.agent/removed/<stamp> ages out like deleted items; a recent one and the rest stay."""
        root = self.paths.repo / "Fw"
        helpers.write(root / "a.robot", "*** Test Cases ***\nT\n    Log    x\n")
        self.p.frameworks.add(str(root))
        old, new = root / ".agent" / "removed" / "20200101-000000", root / ".agent" / "removed" / "20991231-000000"
        for copy in (old, new):
            helpers.write(copy / "app" / "page.py", "x")
        helpers.write(root / ".agent" / "publish.json", {})
        age(old, 200)
        report = self.hk.clean()
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertTrue((root / ".agent" / "publish.json").exists(), "only the removed copies")
        self.assertEqual(report["removed"]["removed_copies"], 1)

    def _framework_with_removed(self):
        root = self.paths.repo / "FwL"
        helpers.write(root / "a.robot", "*** Test Cases ***\nT\n    Log    x\n")
        self.p.frameworks.add(str(root))
        return root

    def test_a_removed_folder_that_is_a_junction_is_left_alone_with_what_it_points_to(self):
        """NEW-37: .agent/removed as a junction, and a junction entry inside it: nothing behind the link is deleted."""
        import subprocess
        root = self._framework_with_removed()
        target = self.paths.repo / "elsewhere"
        helpers.write(target / "20200101-000000" / "keep.txt", "x")
        age(target / "20200101-000000", 200)
        (root / ".agent").mkdir(parents=True, exist_ok=True)
        link = root / ".agent" / "removed"
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        if made.returncode != 0 or not link.exists():
            self.skipTest("a junction cannot be made here")
        self.hk.clean()
        self.assertTrue((target / "20200101-000000" / "keep.txt").exists(), "removed itself a junction")
        link.rmdir()
        link.mkdir()
        inside = link / "20200101-000000"
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(inside), str(target)], capture_output=True)
        if made.returncode != 0:
            self.skipTest("a junction cannot be made here")
        self.hk.clean()
        self.assertTrue((target / "20200101-000000" / "keep.txt").exists(), "followed a junction entry")

    def test_an_entry_in_removed_whose_name_is_not_a_stamp_stays(self):
        root = self._framework_with_removed()
        odd, stamped = root / ".agent" / "removed" / "notes", root / ".agent" / "removed" / "20200101-000000"
        for item in (odd, stamped):
            helpers.write(item / "x.txt", "x")
            age(item, 200)
        self.hk.clean()
        self.assertTrue(odd.exists(), "not a stamp")
        self.assertFalse(stamped.exists())

    def test_prefixed_and_suffixed_stamp_copies_go_by_their_stamp(self):
        """NEW-42: keep_copy names <name>-<stamp> and <name>-<stamp>-<n>; the age is the stamp's, not the folder's."""
        root = self._framework_with_removed()
        base = root / ".agent" / "removed"
        gone = [base / "tests-20250101-120000", base / "tests-20250101-120000-2", base / "cases-20250101-120000"]
        stay = [base / "tests-20991231-120000", base / "tests-notastamp", base / "tests-20250101-12"]
        for item in gone + stay:
            helpers.write(item / "x.txt", "x")       # a fresh folder: only the stamp says it is old
        self.hk.clean()
        for item in gone:
            self.assertFalse(item.exists(), item.name)
        for item in stay:
            self.assertTrue(item.exists(), item.name)

    def test_a_daily_database_copy_is_made_and_old_copies_go(self):
        self.p.settings.save({"retention.db_backups": 2})
        folder = self.paths.backups / "db"
        for stamp in ("20200101", "20200102", "20200103"):
            helpers.write(folder / f"qeip-{stamp}.sqlite", "old")
        report = self.hk.clean()
        copies = sorted(f.name for f in folder.glob("qeip-*.sqlite"))
        self.assertEqual(len(copies), 2)
        self.assertEqual(copies[-1], time.strftime("qeip-%Y%m%d.sqlite"))
        import sqlite3
        db = sqlite3.connect(str(folder / copies[-1]))
        try:
            self.assertGreaterEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)
        finally:
            db.close()
        self.assertEqual(report["errors"], [])

    def profile(self, path, days):
        """A browser profile last used days ago: its cookies in Default/Network, a deep cache file."""
        for f in ("Default/Network/Cookies", "Default/Cache/Cache_Data/f_000001", "Local State"):
            helpers.write(path / f, "x")
        for p in [path / "Default/Cache/Cache_Data/f_000001", path / "Default/Cache/Cache_Data",
                  path / "Default/Cache", path / "Default/Network/Cookies", path / "Default/Network",
                  path / "Local State", path / "Default", path]:
            age(p, days)
        return path

    def test_recorder_sign_ins_unused_for_the_retention_are_removed_never_one_in_use(self):
        # SEC-111: an application's signed-in browser profile does not stay on disk for ever
        data = self.paths.data
        old = self.profile(data / "recorder_profiles" / "old-app", 40)
        fresh = self.profile(data / "recorder_profiles" / "fresh-app", 40)
        age(fresh / "Default" / "Network" / "Cookies", 1)                       # signed in again yesterday
        os.utime(fresh / "Default" / "Network", (time.time() - 40 * DAY, time.time() - 40 * DAY))
        busy = self.profile(data / "by_project" / "p1" / "recorder_profiles" / "busy-app", 40)
        queued = self.profile(data / "by_project" / "p1" / "recorder_profiles" / "queued-app", 40)
        project_old = self.profile(data / "by_project" / "p1" / "recorder_profiles" / "other-app", 40)
        for profile, status in ((busy, "RUNNING"), (queued, "QUEUED")):
            job = self.p.store.create_job("record", app=profile.name, title="rec",
                                          command=["py", "page_recorder.py", "--profile",
                                                   self.paths.rel(profile) if profile is busy else str(profile)])
            self.p.store.update_job(job, status=status)
        ended = self.p.store.create_job("record", app="old-app", title="rec", command=["py", "--profile", str(old)])
        self.p.store.update_job(ended, status="SUCCEEDED")        # an ended job does not keep it
        report = self.hk.clean()
        self.assertEqual(report["removed"].get("recorder_profiles"), 2, report)
        self.assertFalse(old.exists())
        self.assertFalse(project_old.exists())
        for kept in (fresh, busy, queued):
            self.assertTrue(kept.is_dir(), kept)
        # the setting: a shorter retention removes the one used yesterday, never the one in use
        self.p.settings.save({"retention.profile_days": 1})
        age(fresh / "Default" / "Network" / "Cookies", 2)
        self.hk.clean()
        self.assertFalse(fresh.exists())
        self.assertTrue(busy.is_dir() and queued.is_dir())
        with self.assertRaises(ValueError):
            self.p.settings.save({"retention.profile_days": 0})

    def test_a_profile_given_as_profile_equals_x_is_in_use_too(self):
        """NEW-23: --profile=X protects the profile as --profile X does."""
        data = self.paths.data
        busy = self.profile(data / "recorder_profiles" / "eq-app", 40)
        job = self.p.store.create_job("record", app="eq-app", title="rec",
                                      command=["py", "page_recorder.py", f"--profile={busy}"])
        self.p.store.update_job(job, status="RUNNING")
        self.hk.clean()
        self.assertTrue(busy.is_dir())

    def test_the_start_up_clean_up_of_a_running_portal_is_off_the_start_up_path(self):
        # BUG-91: a slow clean-up must not hold the start; with no threads it still runs in place
        import threading
        release, started, done = threading.Event(), threading.Event(), []
        class Slow:
            def daily(self):
                started.set()
                release.wait(5)
                done.append(1)
        fake = type("P", (), {"housekeeping": Slow(), "store": self.p.store})()
        try:
            Platform.first_clean(fake, True)
            self.assertTrue(started.wait(5))
            self.assertEqual(done, [], "the start returned while the clean-up still runs")
        finally:
            release.set()
        for _ in range(100):
            if done:
                break
            time.sleep(0.05)
        done.clear()
        Platform.first_clean(fake, False)
        self.assertEqual(done, [1], "without threads the clean-up ran in place")


if __name__ == "__main__":
    unittest.main()
