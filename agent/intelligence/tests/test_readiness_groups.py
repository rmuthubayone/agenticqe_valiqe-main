"""
RDY-A / RDY-B: Local readiness in two groups ("Run checks", "Build checks": NEW-166), the runtime judged by the
project's framework map, the last result kept with its time and an event only when the status changes. NEW-166: a
credentials file git does not ignore is a warning saying how to ignore it, and the data files of the built tests are
found where the project's framework keeps them, in every data format.

Run (agent/intelligence/tests):
    python -m unittest test_readiness_groups -v
"""

import json
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers
from qeip import readiness as readiness_mod
from qeip.api import Platform
from qeip.readiness import Readiness, browser_installed, empty_secrets, worst

OK, FAIL = "OK", "FAIL"


def row(name, root, target=None, kind="robot", python="python-not-run"):
    return {"name": name, "root": str(root), "target": target, "kind": kind, "exists": True, "python": python}


class Frameworks:
    def __init__(self, active):
        self._active = active

    def active(self):
        return self._active


class Paths:
    repo = Path(".")

    @staticmethod
    def rel(p):
        return str(p)


class GroupTests(unittest.TestCase):
    def ready(self, active=None):
        r = Readiness(Paths(), mock.Mock(), None, None)
        r.frameworks = Frameworks(active) if active is not None else None
        return r

    def test_only_ready_to_run_sets_the_status(self):
        r = self.ready()
        r.apps.raw_config.side_effect = KeyError("demo")                 # the crawl config: a build check, FAIL
        build_fail = [readiness_mod._check("ollama", "Ollama", FAIL, "down", "build")]
        run_ok = readiness_mod._check("x", "X", OK, "fine")
        with mock.patch.object(Readiness, "_models", return_value=build_fail), \
                mock.patch.object(Readiness, "_framework", return_value=[run_ok]), \
                mock.patch.object(Readiness, "_published", return_value=run_ok), \
                mock.patch.object(Readiness, "_data", return_value=run_ok), \
                mock.patch.object(Readiness, "_disk", return_value=run_ok), \
                mock.patch.object(Readiness, "_withheld", return_value=run_ok), \
                mock.patch.object(Readiness, "_selfheal", return_value=None):
            res = r.run("demo", "default")
            self.assertEqual((res["groups"]["build"]["status"], res["groups"]["run"]["status"], res["status"]),
                             (FAIL, OK, OK), "the models and the crawl config are down; the run status ignores them")
            with mock.patch.object(Readiness, "_data", return_value=readiness_mod._check("data", "D", FAIL, "x")):
                self.assertEqual(r.run("demo", "default")["status"], FAIL, "a run check that fails does set it")
        self.assertEqual(worst(["SKIP"]), OK)

    def test_a_playwright_project_is_never_judged_by_robot_tools(self):
        with helpers.temp_repo() as paths:
            tmp = paths.repo / "fw"
            tmp.mkdir()
            pw = self.ready(row("shop-pw", tmp, "playwright-ts", "playwright"))
            checks = {c["id"]: c for c in pw._framework()}
            self.assertEqual(checks["framework"]["status"], OK)
            self.assertNotIn("robot", json.dumps(checks).lower().replace("playwright", ""),
                             "no Robot, pabot or robot module in a Playwright project's checks")
            self.assertEqual(checks["runtime"]["name"], "Playwright Test (node)")
            self.assertEqual(checks["runtime"]["status"], FAIL, "nothing installed in the empty folder")
            self.assertIn("cli.js", checks["runtime"]["detail"])
            ro = self.ready(row("shop-robot", tmp))
            names = {c["id"]: c["name"] for c in ro._framework()}
            self.assertEqual(names["runtime"], "Robot Framework, pabot, Playwright", "the Robot map's own tools")

    def test_a_missing_framework_and_a_missing_folder_are_run_failures(self):
        none = self.ready()
        none.frameworks = Frameworks(None)
        self.assertEqual([(c["id"], c["status"]) for c in none._framework()], [("framework", FAIL)])
        gone = self.ready(row("old", Path("no-such-folder-here")))
        gone.frameworks._active["exists"] = False
        self.assertEqual([(c["id"], c["status"]) for c in gone._framework()], [("framework", FAIL)])

    def test_an_edited_framework_map_is_read_again(self):
        from qeip import frameworks as fw
        with helpers.temp_repo() as paths:
            maps = paths.repo / "maps"
            maps.mkdir()
            (maps / "x.json").write_text(json.dumps({"framework": "x", "readiness": {"label": "one"}}), encoding="utf-8")
            with mock.patch.object(fw, "MAPS_DIR", maps):
                self.assertEqual(fw.readiness_map("x")["label"], "one")
                (maps / "x.json").write_text(json.dumps({"framework": "x", "readiness": {"label": "two"}}), encoding="utf-8")
                import os
                os.utime(maps / "x.json", (time.time() + 5, time.time() + 5))
                self.assertEqual(fw.readiness_map("x")["label"], "two", "no restart needed")

    def test_the_browser_check_follows_the_playwright_cache(self):
        with helpers.temp_repo() as paths:
            tmp = paths.repo
            self.assertFalse(browser_installed({"PLAYWRIGHT_BROWSERS_PATH": str(tmp / "empty")}))
            (tmp / "cache" / "chromium-1100").mkdir(parents=True)
            self.assertTrue(browser_installed({"PLAYWRIGHT_BROWSERS_PATH": str(tmp / "cache")}))
            self.assertIsNone(browser_installed({"PLAYWRIGHT_BROWSERS_PATH": "0"}))

    def test_secret_columns_with_no_value_are_named_never_their_values(self):
        data = {"Data": [{"Login Password": "", "User": "", "Card Number": "4111", "note": ""}]}
        self.assertEqual(empty_secrets(data), {"Login Password"}, "an empty secret column; the filled one is not named")
        self.assertEqual(empty_secrets({"Data": [{"Password": "${LOGIN_PASSWORD}"}]}), set())


class NamesCredentialsAndDataTests(unittest.TestCase):
    """NEW-166."""

    def test_the_groups_are_run_checks_and_build_checks_named_in_one_place(self):
        self.assertEqual(readiness_mod.GROUPS, {"run": "Run checks", "build": "Build checks"})
        r = Readiness(Paths(), mock.Mock(), None, None)
        r.apps.raw_config.side_effect = KeyError("demo")
        ok = readiness_mod._check("x", "X", OK, "fine")
        with mock.patch.multiple(Readiness, _models=mock.Mock(return_value=[]), _framework=mock.Mock(return_value=[ok]),
                                 _published=mock.Mock(return_value=ok), _data=mock.Mock(return_value=ok),
                                 _disk=mock.Mock(return_value=ok), _withheld=mock.Mock(return_value=ok),
                                 _selfheal=mock.Mock(return_value=None)):
            groups = r.run("demo", "default")["groups"]
        self.assertEqual((groups["run"]["title"], groups["build"]["title"]), ("Run checks", "Build checks"))
        screen = (Path(helpers.PLATFORM) / "ui" / "js" / "views" / "exec.js").read_text(encoding="utf-8")
        self.assertNotIn("Ready to run", screen, "the screen takes the names from the server")

    def test_a_credentials_file_git_does_not_ignore_is_a_warning_saying_how_to_ignore_it(self):
        r = Readiness(Paths(), mock.Mock(), None, None)
        r.apps.identities.return_value = {"identities": [], "credentials_file": None}
        self.assertEqual(r._identities("demo")[0]["status"], "SKIP")
        r.apps.identities.return_value = {
            "identities": [{"name": "buyer", "secrets": [], "env_vars": [], "session": {"exists": True, "age_hours": 1}}],
            "credentials_file": {"path": "agent/crawl_configs/demo.secrets.json", "exists": True, "git_ignored": False}}
        cred = r._identities("demo")[0]
        self.assertEqual(cred["status"], "WARN")
        self.assertIn(".gitignore", cred["detail"])
        self.assertIn("demo.secrets.json", cred["detail"])
        self.assertEqual(worst(c["status"] for c in r._identities("demo")), "WARN", "never a failed overall status")

    def test_the_data_files_are_the_projects_in_every_data_format(self):
        from qeip.built_tests import BuiltTests
        from qeip.testdata import write_sheet
        with helpers.temp_repo() as paths:
            fw = paths.repo / "ws" / "pw"
            (fw / "Apps" / "shop" / "Data").mkdir(parents=True)
            write_sheet(fw / "Apps" / "shop" / "Data" / "t2.xlsx", [{"Environment": "QA", "Login Password": ""}])
            helpers.write(fw / "Apps" / "shop" / "Data" / "t3.json", {"Data": [{"Card Number": "4111"}]})
            other = paths.repo / "ws" / "other"          # another project's framework: never read
            helpers.write(other / "Apps" / "shop" / "Data" / "t4.json", {"Data": [{"Password": ""}]})
            built = BuiltTests(paths)
            built.framework_row = lambda: {"name": "pw", "root": str(fw), "kind": "playwright", "target": "playwright-ts"}
            built.app_folder = lambda app: app
            built.tests_by_app = lambda: {"shop": ["t2", "t3", "t4"]}
            r = Readiness(paths, mock.Mock(), None, mock.Mock(built=built))
            r.tests_overview = lambda app: [{"name": n, "published": "x"} for n in ("t2", "t3", "t4")]
            check = r._data("shop")
            self.assertEqual(check["status"], FAIL)
            self.assertEqual(check["detail"], "secret columns with no value: t2: Login Password",
                             "the Excel file is read; the other project's empty password is not")
            write_sheet(fw / "Apps" / "shop" / "Data" / "t2.xlsx", [{"Environment": "QA", "Login Password": "${PASS}"}])
            check = r._data("shop")
            self.assertEqual((check["status"], check["detail"]),
                             ("WARN", "2 of 3 built tests have a data file; every secret column is filled"))


class LastResultTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.p = Platform(self.paths, start_threads=False)
        self.result = {"status": "OK"}
        self.at = time.time() - 3600
        self.ready = self.p.readiness

        def fake_run(app, env):
            return {"app": app, "env": env, "status": self.result["status"], "checked_at": self.at,
                    "groups": {}, "checks": [{"id": "url", "status": self.result["status"], "group": "run"}]}
        self.ready.run = fake_run

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def events(self):
        return self.p.store.rows("events", {"kind": "readiness", "app": "demo"})

    def test_the_result_is_kept_and_an_event_is_written_only_on_a_change(self):
        self.assertIsNone(self.ready.last("demo", "default"))
        self.assertEqual(self.ready.view("demo", "default")["checked_at"], None)
        self.ready.check("demo", "default")
        self.assertEqual(self.ready.last("demo", "default")["checked_at"], self.at)
        self.assertEqual(len(self.events()), 1)
        self.at += 60
        self.ready.check("demo", "default")
        self.assertEqual(len(self.events()), 1, "the same status again: no event")
        self.assertEqual(self.ready.last("demo", "default")["checked_at"], self.at, "but the time moves on")
        self.result["status"] = "FAIL"
        self.ready.check("demo", "default")
        self.assertEqual(len(self.events()), 2)
        self.assertEqual(self.events()[0]["ref"]["was"] or self.events()[1]["ref"]["was"], "OK")
        self.ready.check("demo", "other")
        self.assertEqual(len(self.events()), 3, "another environment has its own last result")

    def test_an_older_event_with_no_kept_result_still_gives_a_last_check(self):
        self.p.store.event("readiness", "demo/default: WARN", app="demo", severity="warn",
                           ref={"env": "default", "status": "WARN", "checked_at": 1.0})
        got = self.ready.last("demo", "default")
        self.assertEqual(got["status"], "WARN")
        self.assertGreater(got["checked_at"], 1.0, "the event's own time")


if __name__ == "__main__":
    unittest.main()
