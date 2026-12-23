"""Applications & environments (PORTAL_REVIEW APP-A..F): template, site mode, default env overrides, archive, crawl counts."""

import shutil
import unittest
from pathlib import Path
from unittest import mock

import helpers
from qeip import api as api_mod
from qeip.apps import Apps
from qeip.config import read_json


REAL_TEMPLATE = Path(__file__).resolve().parents[2] / "crawl_configs" / "templates" / "new_application.json"


class CreateTests(unittest.TestCase):
    def test_a_new_app_starts_from_the_json_template(self):
        with helpers.temp_repo() as paths:
            target = paths.crawl_configs / "templates" / "new_application.json"
            target.parent.mkdir(parents=True)
            shutil.copy(REAL_TEMPLATE, target)
            apps = Apps(paths)
            cfg = apps.create("shop", "https://shop.example.com/")
            self.assertEqual((cfg["app"], cfg["start_url"]), ("shop", "https://shop.example.com/"))
            self.assertEqual(read_json(paths.crawl_configs / "shop.json"), cfg)
            self.assertNotIn("//", cfg)
            self.assertTrue(cfg["site"])                                   # site mode by default
            # "pay" alone would block Payment and PayPal
            self.assertNotIn("pay", cfg["deny_actions"])
            self.assertIn("pay now", cfg["deny_actions"])
            self.assertNotIn("site", apps.create("pages_only", "https://p.example.com/", site_mode=False))
            self.assertEqual([a["site_mode"] for a in apps.list() if a["app"] in ("shop", "pages_only")], [False, True])

    def test_the_list_shows_the_display_name_and_keeps_the_id(self):
        with helpers.temp_repo() as paths:
            apps = Apps(paths)
            apps.create("shop_online", "https://shop.example.com/")
            apps.create("shop_clerk", "https://clerk.example.com/")
            apps.save_config("shop_online", {"title": "Shop - Online"})
            listed = {a["app"]: a for a in apps.list()}
            self.assertEqual((listed["shop_online"]["title"], listed["shop_online"]["name"]),
                             ("Shop - Online", "shop_online"))
            self.assertEqual(listed["shop_clerk"]["title"], "shop_clerk")       # none given: the id
            self.assertEqual(apps.config_form("shop_online")["values"]["title"], "Shop - Online")

    def test_without_a_template_only_the_name_and_url(self):
        with helpers.temp_repo() as paths:
            self.assertEqual(Apps(paths).create("bare", "https://b.example.com/"),
                             {"app": "bare", "start_url": "https://b.example.com/"})


class DefaultEnvironmentTests(unittest.TestCase):
    def test_default_follows_the_crawl_config(self):
        with helpers.temp_repo() as paths:
            apps = Apps(paths)
            apps.save_environments("demo", [{"name": "default", "start_url": "https://demo.example.com/"},
                                            {"name": "qa", "start_url": "https://qa.demo.example.com/"}])
            # the config's URL is not stored: default follows the config
            self.assertEqual(read_json(apps.env_file_for("demo"))["demo"][0], {"name": "default"})
            apps.save_config("demo", {"start_url": "https://new.demo.example.com/"})
            default = apps.environment("demo", "default")
            self.assertEqual((default["start_url"], default["follows_config"]), ("https://new.demo.example.com/", True))
            self.assertEqual(apps.environment_config("demo", "default"), apps.config_path("demo"))
            # only default stored and nothing changed: no entry at all
            apps.save_environments("demo", [{"name": "default", "start_url": ""}])
            self.assertNotIn("demo", read_json(apps.env_file_for("demo")))

    def test_a_default_url_other_than_the_config_is_named(self):
        with helpers.temp_repo() as paths:
            apps = Apps(paths)
            apps.save_environments("demo", [{"name": "default", "start_url": "https://old.demo.example.com/"}])
            default = apps.environment("demo", "default")
            self.assertEqual(default["config_start_url"], "https://demo.example.com/")
            self.assertNotIn("follows_config", default)

    def test_other_environments_need_a_url(self):
        with helpers.temp_repo() as paths:
            with self.assertRaises(ValueError) as err:
                Apps(paths).save_environments("demo", [{"name": "default"}, {"name": "qa", "start_url": ""}])
            self.assertIn("1.start_url", err.exception.args[0])


class ArchiveTests(unittest.TestCase):
    def test_archive_and_restore_move_the_config_and_its_files(self):
        with helpers.temp_repo() as paths:
            apps = Apps(paths)
            self.assertEqual(apps.archive("demo"), ["demo.secrets.json", "demo.json"])
            archive = paths.crawl_configs / "Archieve"
            self.assertTrue((archive / "demo.json").exists() and (archive / "demo.secrets.json").exists())
            self.assertNotIn("demo", apps.names())
            self.assertEqual([a["app"] for a in apps.archived()], ["demo"])
            with self.assertRaises(ValueError):                         # an archived name is taken
                apps.create("demo", "https://demo.example.com/")
            apps.restore("demo")
            self.assertIn("demo", apps.names())
            self.assertEqual(apps.identities("demo")["credentials_file"]["exists"], True)
            self.assertEqual(apps.archived(), [])
            with self.assertRaises(KeyError):
                apps.restore("demo")

    def test_a_name_already_in_the_archive_is_not_overwritten(self):
        with helpers.temp_repo() as paths:
            helpers.write(paths.crawl_configs / "Archieve" / "demo.json", {"app": "demo", "old": True})
            with self.assertRaises(ValueError):
                Apps(paths).archive("demo")
            self.assertTrue((paths.crawl_configs / "demo.json").exists())
            self.assertTrue(read_json(paths.crawl_configs / "Archieve" / "demo.json")["old"])


class ApplicationsApiTests(unittest.TestCase):
    """/api/apps and archive through the route functions (no server)."""

    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.platform = api_mod.Platform(self.paths, start_threads=False)
        self.routes = {}
        routes = self.routes

        class Collect:
            def add(self, method, path, fn):
                routes[(method, path)] = fn
        api_mod.register_routes(Collect(), self.platform)

    def tearDown(self):
        self.platform.close()
        self._repo.__exit__(None, None, None)

    def call(self, method, path, *args, body=None):
        req = mock.Mock()
        req.json.return_value = body or {}
        return self.routes[(method, path)](req, *args)

    def crawl(self):
        """A crawl of demo with two pages, one finished, and the crawl job that wrote it."""
        out = self.paths.crawl_out / "demo"
        # run_summary.json is the last full run's; the list counts the page folders, as the map does
        helpers.write(out / "run_summary.json", {"pages": 9, "pages_finished": 9, "states": 99})
        helpers.write(out / "home" / "crawl_report.json", {"page": "home", "finished": True, "states": 5})
        helpers.write(out / "bag" / "crawl_report.json", {"page": "bag", "finished": False, "states": 0})
        job = self.platform.store.create_job("crawl", app="demo", title="Crawl demo", params={"out": self.paths.rel(out)})
        self.platform.store.update_job(job, status="DONE")
        return job

    def test_the_list_counts_the_latest_crawl_like_the_map_and_links_its_job(self):
        job = self.crawl()
        c = next(a for a in self.call("GET", "/api/apps") if a["app"] == "demo")["last_crawl"]
        self.assertEqual((c["pages"], c["failed"], c["states"]), (1, 1, 5))
        self.assertEqual(c["job"], {"id": job, "status": "DONE"})
        # PF-C (review): the Applications column, the portfolio and the KPIs count the crawled pages and states alike
        card = next(a for a in self.platform.app_data.portfolio()["apps"] if a["app"] == "demo")
        kpi = self.platform.insights.kpis("demo")["values"]
        self.assertEqual((c["pages"], c["states"]), (card["pages"], card["states"]))
        self.assertEqual((c["pages"], c["states"]), (kpi["pages"], kpi["states"]))
        self.assertEqual((c["failed"], card["pages_failed"]), (1, 1), "the failed page is its own figure")

    def test_create_with_site_mode_off(self):
        self.call("POST", "/api/apps", body={"app": "shop", "start_url": "https://shop.example.com/", "site_mode": False})
        self.assertNotIn("site", read_json(self.paths.crawl_configs / "shop.json"))

    def test_archive_is_audited_and_refused_while_a_job_runs(self):
        job = self.platform.store.create_job("crawl", app="demo", title="Crawl demo", params={})
        with self.assertRaises(api_mod.ApiError) as err:
            self.call("POST", "/api/apps/{app}/archive", "demo")
        self.assertEqual(err.exception.status, 409)
        self.platform.store.update_job(job, status="DONE")
        self.assertEqual(self.call("POST", "/api/apps/{app}/archive", "demo")["moved"], ["demo.secrets.json", "demo.json"])
        self.assertEqual([a["app"] for a in self.call("GET", "/api/apps-archived")], ["demo"])
        self.call("POST", "/api/apps-archived/{app}/restore", "demo")
        actions = [(r["action"], r["target"]) for r in self.platform.store.rows("audit", limit=10)]
        self.assertIn(("app_archived", "demo"), actions)
        self.assertIn(("app_restored", "demo"), actions)
        with self.assertRaises(api_mod.ApiError):
            self.call("POST", "/api/apps/{app}/archive", "ghost")


if __name__ == "__main__":
    unittest.main()
