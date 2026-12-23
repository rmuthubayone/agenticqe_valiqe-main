"""NEW-10: a user deletes an application's recorder profile (its saved sign-in), unless a job is using it."""

import unittest

import helpers
from qeip.api import Platform
from test_identity import Server


class RecorderProfileDelete(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.p = Platform(self.paths, start_threads=False)

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def make_profile(self):
        folder = self.p.recordings.records.folder("recorder_profiles") / "shop"
        (folder / "Default").mkdir(parents=True)
        (folder / "Default" / "Cookies").write_text("x", encoding="utf-8")
        return folder

    def test_the_profile_is_deleted_and_a_missing_one_says_so(self):
        folder = self.make_profile()
        self.assertEqual(str(self.p.recordings.profile("shop")), str(folder))
        self.assertTrue(self.p.recordings.delete_profile("shop"))
        self.assertFalse(folder.exists())
        with self.assertRaises(KeyError):
            self.p.recordings.delete_profile("shop")

    def test_a_profile_a_queued_or_running_job_opens_is_kept(self):
        folder = self.make_profile()
        self.p.store.create_job("record", app="shop", title="rec", command=["x", "--profile", str(folder)])
        with self.assertRaises(ValueError) as caught:
            self.p.recordings.delete_profile("shop")
        self.assertIn("using it now", str(caught.exception))
        self.assertTrue(folder.exists())

    def test_a_job_given_profile_equals_x_keeps_it_too(self):
        """NEW-23."""
        folder = self.make_profile()
        self.p.store.create_job("record", app="shop", title="rec", command=["x", f"--profile={folder}"])
        with self.assertRaises(ValueError):
            self.p.recordings.delete_profile("shop")
        self.assertTrue(folder.exists())

    def test_the_route_is_a_write_of_the_recorder_permission(self):
        from qeip import permissions
        self.assertEqual(permissions.rule_for("POST", "/api/recordings/profile/delete"), "disc.record")


class RecorderProfileDeleteRoute(Server):
    """NEW-24: one misuse test per way in to POST /api/recordings/profile/delete."""

    def delete(self, body, cookie=None):
        return self.call("/api/recordings/profile/delete", "POST", body, cookie=cookie or self.admin)

    def test_an_unknown_application_is_refused_and_nothing_is_removed(self):
        folder = self.p.recordings.records.folder("recorder_profiles") / "ghost"
        (folder / "Default").mkdir(parents=True)
        status, body, _ = self.delete({"app": "ghost"})
        self.assertEqual(status, 400, body)
        self.assertTrue(folder.is_dir())

    def test_a_name_with_dots_or_a_slash_is_refused_and_nothing_outside_is_removed(self):
        outside = self.p.recordings.records.folder("recorder_profiles").parent / "keep"
        outside.mkdir(parents=True)
        for name in ("..", "../keep", "a/b", r"..\keep", "", None, 5):
            status, body, _ = self.delete({"app": name})
            self.assertEqual(status, 400, (name, body))
        self.assertTrue(outside.is_dir())

    def test_a_caller_without_the_recorder_permission_is_refused(self):
        self.p.apps.create("shop", "https://shop.example.com/")
        folder = self.p.recordings.records.folder("recorder_profiles") / "shop"
        (folder / "Default").mkdir(parents=True)
        self.add_user("vera", "viewer")
        status, body, cookie = self.call("/api/login", "POST", {"name": "vera", "password": "first pass 1"})
        self.assertEqual(status, 200, body)
        status, body, _ = self.delete({"app": "shop"}, cookie=cookie.split(";")[0])
        self.assertEqual(status, 403, body)
        self.assertTrue(folder.is_dir())
        status, body, _ = self.delete({"app": "shop"})            # the administrator may
        self.assertEqual(status, 200, body)
        self.assertFalse(folder.exists())


if __name__ == "__main__":
    unittest.main()
