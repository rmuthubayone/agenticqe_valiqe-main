"""
Route parameters (SEC-80): the router refuses a decoded parameter that holds a slash, a backslash, a dot-dot segment
or a null character, before any handler runs.

Run (agent/intelligence/tests):
    python -m unittest test_router_params
"""

import unittest

import helpers  # noqa: F401  (puts the portal on the path)
from qeip.web import ApiError, Router


def handler(req, **kw):
    return kw


class RouterParamTests(unittest.TestCase):
    def setUp(self):
        self.r = Router()
        self.r.add("GET", "/api/things/{name}", handler)
        self.r.add("GET", "/api/things/{name}/files/{path:path}", handler)

    def refused(self, url):
        with self.assertRaises(ApiError) as ctx:
            self.r.match("GET", url)
        self.assertEqual(ctx.exception.status, 404)

    def test_ordinary_values_pass_and_are_decoded(self):
        self.assertEqual(self.r.match("GET", "/api/things/a%20b")[1], {"name": "a b"})
        self.assertEqual(self.r.match("GET", "/api/things/x/files/sub/dir/f.txt")[1],
                         {"name": "x", "path": "sub/dir/f.txt"})
        self.assertEqual(self.r.match("GET", "/api/things/a..b")[1], {"name": "a..b"})

    def test_a_segment_cannot_hold_a_slash_a_backslash_or_dots(self):
        for bad in ("a%2Fb", "a%5Cb", "..", "%2E%2E", ".", "a%00b", "%2e%2e%2Fx"):
            with self.subTest(bad=bad):
                self.refused(f"/api/things/{bad}")

    def test_a_path_parameter_cannot_climb_out_or_use_a_backslash(self):
        for bad in ("../x", "a/../b", "a%2F..%2Fb", "a%5Cb", "a%00", "%2E%2E/x"):
            with self.subTest(bad=bad):
                self.refused(f"/api/things/x/files/{bad}")


if __name__ == "__main__":
    unittest.main()
