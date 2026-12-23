"""BUG-120: one portal per data folder, and a second or refused start leaves the database alone."""

import unittest
from unittest import mock

import helpers
from qeip import editions
from qeip.api import Platform


class OnePortalPerDataFolder(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.addCleanup(self._repo.__exit__, None, None, None)

    def baks(self):
        return sorted(p.name for p in self.paths.db.parent.glob("*.bak"))

    def test_a_second_start_on_a_locked_folder_does_not_open_or_migrate_the_database(self):
        first = Platform(self.paths, start_threads=False)
        try:
            before = (self.baks(), first.store.schema_version())
            with mock.patch("qeip.platform.Store") as store:
                with self.assertRaises(RuntimeError) as caught:
                    Platform(self.paths, start_threads=False)
            self.assertIn("another VALIQE portal", str(caught.exception))
            store.assert_not_called()
            self.assertEqual((self.baks(), first.store.schema_version()), before)
        finally:
            first.close()

    def test_the_running_portals_own_runner_does_not_lock_itself_out_and_the_folder_frees_on_close(self):
        first = Platform(self.paths, start_threads=False)
        first.close()
        again = Platform(self.paths, start_threads=False)      # the lock was released when the first closed
        again.close()

    def test_a_failed_start_gives_the_lock_back(self):
        with mock.patch("qeip.database.open_store", side_effect=OSError("disk")):     # how Platform opens it (GAP-91)
            with self.assertRaises(OSError):
                Platform(self.paths, start_threads=False)
        Platform(self.paths, start_threads=False).close()

    def test_a_network_host_without_https_is_refused_before_the_database_is_opened(self):
        with mock.patch("qeip.platform.Store") as store:
            with self.assertRaises(SystemExit) as caught:
                editions.start(host="0.0.0.0", paths=self.paths, start_threads=False)
        self.assertIn("HTTPS", str(caught.exception))
        store.assert_not_called()
        self.assertFalse(self.paths.db.exists())


if __name__ == "__main__":
    unittest.main()
