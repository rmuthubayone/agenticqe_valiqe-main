"""ARC-76: a data folder on a network share or in a cloud-synced folder is warned about (or refused)."""

import unittest
from unittest import mock

import helpers
from qeip import data_location
from qeip.api import Platform


def win(path):
    return path.replace("/", chr(92))


class Where(unittest.TestCase):
    def kinds(self, path, **kw):
        return [f["kind"] for f in data_location.problems(path, **kw)]

    def test_windows_unc_and_mapped_drive_are_network_and_a_local_drive_is_not(self):
        self.assertEqual(self.kinds(win("//server/share/data"), windows=True, environ={}), ["network"])
        self.assertEqual(self.kinds(win("Z:/data"), windows=True, environ={}, drive_type=lambda root: 4), ["network"])
        self.assertEqual(self.kinds(win("C:/data"), windows=True, environ={}, drive_type=lambda root: 3), [])

    def test_linux_network_file_systems_use_the_longest_mount(self):
        mounts = [("/", "ext4"), ("/mnt/team", "nfs4"), ("/mnt/team/local", "ext4")]
        self.assertEqual(self.kinds("/mnt/team/data", windows=False, environ={}, mounts=mounts), ["network"])
        self.assertEqual(self.kinds("/mnt/team/local/data", windows=False, environ={}, mounts=mounts), [])
        self.assertEqual(self.kinds("/srv/data", windows=False, environ={}, mounts=mounts), [])

    def test_cloud_folders_by_name_and_by_environment_variable(self):
        self.assertEqual(self.kinds(win("C:/Users/x/OneDrive - Firm/data"), windows=True, environ={},
                                    drive_type=lambda r: 3), ["cloud"])
        self.assertEqual(self.kinds("/home/x/Dropbox/data", windows=False, environ={}, mounts=[]), ["cloud"])
        self.assertEqual(self.kinds("/home/x/sync/data", windows=False, mounts=[],
                                    environ={"OneDrive": "/home/x/sync"}), ["cloud"])
        self.assertEqual(self.kinds("/home/x/work/data", windows=False, environ={"OneDrive": "/home/x/sync"},
                                    mounts=[]), [])

    def test_the_words_are_data(self):
        with mock.patch.object(data_location, "words", lambda: {"cloud_folder_names": ["mysync"],
                                                                 "cloud_environment_variables": [],
                                                                 "network_filesystems": []}):
            self.assertEqual(self.kinds("/a/MySync/b", windows=False, environ={}, mounts=[]), ["cloud"])
            self.assertEqual(self.kinds("/a/OneDrive/b", windows=False, environ={}, mounts=[]), [])


class AtStart(unittest.TestCase):
    fake = [{"kind": "network", "why": "the data folder is on a network share (a UNC path)"}]

    def test_start_warns_and_the_health_check_says_so(self):
        from qeip import service_health
        with helpers.temp_repo() as paths, mock.patch.object(data_location, "problems", lambda path: self.fake):
            p = Platform(paths, start_threads=False)
            try:
                events = [e for e in p.store.rows("events") if e["kind"] == "data_location"]
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["severity"], "warn")
                check = {c["id"]: c for c in service_health.service_health(p)["checks"]}["location"]
                self.assertEqual(check["status"], "WARN")
                self.assertIn("local disk", check["detail"])
            finally:
                p.close()

    def test_start_is_refused_when_the_setting_says_so(self):
        with helpers.temp_repo() as paths, mock.patch.object(data_location, "problems", lambda path: self.fake):
            from qeip.config import Settings
            Settings(paths).save({"platform.refuse_remote_data": True})
            with self.assertRaises(RuntimeError) as caught:
                Platform(paths, start_threads=False)
            self.assertIn("did not start", str(caught.exception))

    def test_a_local_folder_raises_nothing(self):
        with helpers.temp_repo() as paths:
            p = Platform(paths, start_threads=False)
            try:
                self.assertEqual([e for e in p.store.rows("events") if e["kind"] == "data_location"], [])
            finally:
                p.close()


if __name__ == "__main__":
    unittest.main()
