"""Times follow the server's clock and say which zone that is (DEC-22, GAP-109): the zone is read from the host and
sent once in /api/session; the server's own log lines carry the local time with its offset.

Run (agent/intelligence/tests):
    python -m unittest test_server_zone -v
"""
import datetime
import logging
import re
import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401  (puts the platform on the path)
from qeip import server_log, server_zone
from test_identity import Server


class ServerZoneTests(unittest.TestCase):
    def test_the_zone_is_read_from_the_host_not_written_in_code(self):
        zone = server_zone.zone()
        host = datetime.datetime.now().astimezone()
        seconds = int(host.utcoffset().total_seconds())
        want = f"{'+' if seconds >= 0 else '-'}{abs(seconds) // 3600:02d}:{abs(seconds) % 3600 // 60:02d}"
        self.assertEqual(zone["offset"], want)
        self.assertEqual(zone["label"], f"{zone['name']} (UTC{want})")
        self.assertTrue(zone["name"])

    def test_the_offset_follows_the_time_asked_for(self):
        """A time in summer and one in winter: each has the offset the host had then (the same when it has no summer time)."""
        for ts in (1_700_000_000, 1_720_000_000):
            host = datetime.datetime.fromtimestamp(ts).astimezone()
            self.assertEqual(server_zone.zone(ts)["offset"].replace(":", ""), host.strftime("%z"))
            self.assertRegex(server_zone.stamp(ts), r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[+-]\d\d:\d\d$")

    def test_a_server_log_line_starts_with_local_time_and_its_offset(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = server_log.setup(tmp, "INFO")
            try:
                logging.getLogger(server_log.NAME).info("hello")
                for handler in logging.getLogger(server_log.NAME).handlers:
                    handler.flush()
                line = Path(path).read_text(encoding="utf-8").splitlines()[0]
            finally:
                server_log.close()
        self.assertRegex(line, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[+-]\d\d:\d\d,\d{3} INFO hello$")
        self.assertEqual(line[19:25], server_zone.zone()["offset"])


class SessionZoneTests(Server):
    def test_the_session_sends_the_zone_once_for_every_screen(self):
        status, body, _ = self.call("/api/session", cookie=self.admin)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["zone"]["offset"], server_zone.zone()["offset"])
        self.assertIn("UTC", body["zone"]["label"])


if __name__ == "__main__":
    unittest.main()
