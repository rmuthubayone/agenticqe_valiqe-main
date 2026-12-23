"""qeip/outbound.py: the addresses the portal itself never calls (SEC-21)."""

import unittest

import helpers  # noqa: F401  (puts the platform on the path)

from qeip.outbound import check_url


class OutboundTests(unittest.TestCase):
    def test_addresses_the_portal_never_calls(self):
        for url in ("http://169.254.169.254/latest/meta-data/", "https://metadata.google.internal/x",
                    "file:///c:/x", "https://0.0.0.0/x", "https:///nohost"):
            with self.assertRaises(ValueError, msg=url):
                check_url(url)
        with self.assertRaises(ValueError):
            check_url("http://hooks.example.com/x", https_only=True)
        self.assertTrue(check_url("http://127.0.0.1:8000/"), "a local test environment stays allowed")


if __name__ == "__main__":
    unittest.main()
