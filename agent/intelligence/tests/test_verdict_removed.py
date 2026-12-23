"""
The release verdict (GO / NO-GO / NOT ASSESSABLE, the release-readiness page, its history and its settings) is gone,
and an installation that still holds its settings starts, upgrades and saves cleanly.

Run (agent/intelligence/tests):
    python -m unittest test_verdict_removed -v
"""

import importlib
import json
import time
import unittest

import helpers
import test_auth
from qeip import config, permissions
from qeip.api import Platform

OLD = {"release.min_built_pct": 90, "release.min_pass_rate": 80, "release.max_run_age_hours": 12,
       "release.max_flaky": 2, "release.min_coverage": 40}


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()

    def tearDown(self):
        self._repo.__exit__(None, None, None)

    def test_no_verdict_setting_is_offered_and_the_report_days_stay(self):
        keys = {f["key"] for f in config.SETTINGS_FIELDS}
        self.assertFalse(keys & set(OLD), "no rule setting of the verdict")
        self.assertIn("release.report_days", keys)
        self.assertFalse([f for f in config.SETTINGS_FIELDS if "readiness" in str(f.get("group", "")).lower()])
        self.assertEqual(next(f for f in config.SETTINGS_FIELDS if f["key"] == "release.report_days")["group"], "Reports")

    def test_an_installation_holding_the_old_keys_starts_reads_and_saves(self):
        p = Platform(self.paths, start_threads=False)
        try:
            p.settings._change(lambda raw: raw.setdefault("release", {}).update(
                {k.split(".", 1)[1]: v for k, v in OLD.items()}))
            p.close()
            p = Platform(self.paths, start_threads=False)                 # the next start
            self.assertEqual(p.settings.get("release.report_days"), 14, "the setting that stays keeps its default")
            self.assertFalse(set(p.settings.values()) & set(OLD))
            before, after = p.settings.save({"flaky.min_runs": 7, "release.min_pass_rate": 99, "release.max_flaky": None})
            self.assertEqual(after, {"flaky.min_runs": 7}, "retired keys in a save are ignored, no error")
            self.assertEqual(p.settings.get("flaky.min_runs"), 7)
            self.assertEqual(p.settings.raw()["release"]["min_pass_rate"], 80, "the stored value stays, unused")
        finally:
            p.close()


class ProjectSettingsTests(test_auth.PortalCase):
    def test_a_project_holding_old_keys_saves_its_settings_and_keeps_them_stored(self):
        admin = self.first_admin()
        status, project, _ = self.call("/api/projects", "POST", {"name": "Old team"}, cookie=admin)
        self.assertEqual(status, 200, project)
        pid = project["id"]
        self.p.projects.update(pid, settings={**OLD, "flaky.min_runs": 4})
        status, body, _ = self.call(f"/api/projects/{pid}", cookie=admin)
        self.assertEqual(status, 200)
        self.assertFalse({f["key"] for f in body["options"]["fields"]} & set(OLD), "none offered on the screen")
        # what the screen sends back: the whole set it was given, old keys included
        sent = {**OLD, "flaky.min_runs": 5}
        status, body, _ = self.call(f"/api/projects/{pid}/settings", "PUT", {"settings": sent}, cookie=admin)
        self.assertEqual(status, 200, body)
        status, body, _ = self.call(f"/api/projects/{pid}", "PUT", {"settings": sent}, cookie=admin)
        self.assertEqual(status, 200, body)
        stored = self.p.projects.get(pid)["settings"]
        self.assertEqual(stored["flaky.min_runs"], 5)
        self.assertEqual({k: stored[k] for k in OLD}, OLD, "the old values stay on disk, unused")


class ConceptGoneTests(test_auth.PortalCase):
    def test_modules_attributes_and_permissions_are_gone(self):
        for name in ("qeip.release", "qeip.release_view"):
            with self.assertRaises(ImportError, msg=name):
                importlib.import_module(name)
        self.assertFalse(hasattr(self.p, "release"))
        self.assertFalse(hasattr(self.p, "release_view"))
        patterns = [row[1] for row in permissions.RULES]
        self.assertFalse([x for x in patterns if x.startswith(("/api/releases", "/api/jobs/{job_id}/promote"))])
        self.assertFalse([x for x in patterns if x.startswith(("/api/release-readiness", "/api/release/"))])

    def test_the_portfolio_and_the_report_render_without_a_verdict(self):
        job = self.p.store.create_job("run", app="demo", title="r", command=["x"], params={"options": {"mode": "live"}})
        self.p.store.update_job(job, status="DONE", started_at=time.time() - 5, ended_at=time.time(),
                                summary={"tests": [{"test": "t1", "status": "PASS", "run": "PASS", "seconds": 5,
                                                    "step_counts": {"PASS": 2}}]})
        admin = self.first_admin()
        status, body, _ = self.call("/api/portfolio", cookie=admin)
        self.assertEqual(status, 200)
        self.assertNotIn("verdict", json.dumps(body).lower())
        text = self.p.reports.report_html("demo")
        self.assertIn("Execution, last", text)
        for gone in ("NO-GO", "NOT ASSESSABLE", "GO WITH CONDITIONS", "verdict"):
            self.assertNotIn(gone, text)

    def test_promotion_and_release_baselines_are_gone_and_old_data_is_left_alone(self):
        for name in ("qeip.baselines",):
            with self.assertRaises(ImportError, msg=name):
                importlib.import_module(name)
        self.assertFalse(hasattr(self.p, "baselines"))
        for gone in ("promote", "promotion", "next_env", "baseline_promotion", "promote_baseline", "remember", "result_of"):
            self.assertFalse(hasattr(self.p.environments, gone), gone)
        admin = self.first_admin()
        job = self.p.store.create_job("run", app="demo", title="r", command=["x"], params={})
        for method, path in (("GET", "/api/releases"), ("POST", "/api/releases"), ("GET", "/api/releases/x"),
                             ("GET", "/api/releases/x/compare/y"), ("POST", "/api/releases/x/promote"),
                             ("GET", "/api/releases/x/promotion"), ("GET", f"/api/jobs/{job}/promotion"),
                             ("POST", f"/api/jobs/{job}/promote")):
            self.assertIn(self.call(path, method, {} if method == "POST" else None, cookie=admin)[0], (403, 404, 405),
                          f"{method} {path}")
        # what an older version left: baselines, a promotion in an approval and in the result sets, old audit rows
        helpers.write(self.paths.data / "baselines.json", {"default": [{"id": "b1", "name": "old", "apps": {}, "tests": {}}]})
        helpers.write(self.paths.data / "environment_runs.json", {
            "results": [{"id": "r1", "project": "default", "kind": "run", "app": "demo", "env": "default", "jobs": [job]}],
            "approvals": [{"id": "a1", "project": "default", "kind": "run", "app": "demo", "env": "qa", "status": "waiting",
                           "asked_by": "x", "asked_at": 1.0, "request": {"app": "demo", "env": "qa"},
                           "promotion": {"baseline": "b1", "app": "demo", "from": "default", "to": "qa"}}]})
        for action in ("result_promoted", "baseline_promoted", "baseline_promotion_requested", "baseline_recorded"):
            self.p.store.audit(action, "old", after={"to": "qa"}, actor="x")
        self.stop()
        self.start()                                                     # a new start over the old files
        admin = self.sign_in("ann", "a long secret 1")
        status, body, _ = self.call("/api/approvals", cookie=admin)
        self.assertEqual((status, [a["id"] for a in body["approvals"]]), (200, ["a1"]), body)
        status, body, _ = self.call("/api/audit", cookie=admin)
        self.assertEqual(status, 200, body)
        self.assertTrue((self.paths.data / "baselines.json").is_file(), "the old file is never deleted")
        # deciding the old approval (one that carries a promotion record) works and keeps the old result sets
        status, body, _ = self.call("/api/approvals/a1/refuse", "POST", {}, cookie=admin)
        self.assertEqual((status, body["status"]), (200, "refused"), body)
        self.assertIn("results", json.loads((self.paths.data / "environment_runs.json").read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
