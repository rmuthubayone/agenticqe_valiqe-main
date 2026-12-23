"""
NEW-94: the start check looks for an application's credentials file in the project that owns the application, not in
the shared crawl-settings folder with no project chosen; a file really missing is still named.
"""

import unittest

import helpers
from qeip import path_check
from qeip.api import Platform
from qeip.config import write_json


class CredentialsOfTheOwningProject(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.p = Platform(self.paths, start_threads=False)
        self.team = self.p.projects.create("Team W", "")           # a workspace of its own
        self.own = self.paths.data / "workspaces" / self.team["id"] / "crawl_configs"

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def credentials(self):
        return [(g["name"]) for g in path_check.missing(self.p) if g["kind"] == "credentials"]

    def test_a_file_in_the_projects_own_folder_is_no_alarm_and_one_really_missing_there_is_named(self):
        # the shared folder lists the application too, with no credentials file beside it (the false alarm)
        write_json(self.paths.crawl_configs / "shopx.json", {"app": "shopx", "start_url": "https://x.example.com/",
                                                             "credentials_file": "shopx.secrets.json"})
        self.assertIn("shopx", self.credentials(), "with nobody having the file, it is named (the real alarm)")
        write_json(self.own / "shopx.json", {"app": "shopx", "start_url": "https://x.example.com/",
                                             "credentials_file": "shopx.secrets.json"})
        write_json(self.own / "shopx.secrets.json", {"buyer": {"email": "a@b.c"}})
        self.p.projects._cache = None
        self.assertNotIn("shopx", self.credentials(),
                         "the project's own folder holds it: its crawls sign in with it")

    def test_an_application_of_the_project_whose_file_is_missing_is_still_named_once(self):
        write_json(self.own / "lost.json", {"app": "lost", "start_url": "https://l.example.com/",
                                            "credentials_file": "lost.secrets.json"})
        self.assertEqual(self.credentials().count("lost"), 1)

    def test_the_check_runs_with_no_project_chosen_and_leaves_the_context_as_it_was(self):
        from qeip.auth import PROJECT
        before = PROJECT.get()
        path_check.missing(self.p)
        self.assertEqual(PROJECT.get(), before)


if __name__ == "__main__":
    unittest.main()
