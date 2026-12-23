"""DEC-41 rules 2 and 3: a build for a framework kept in git works in a fresh per-job copy made from the server's pulled
one (never in the pulled copy), the files it made or changed (by content, against the clone) become a delivery for the
tester's own copy, and the copy is deleted, also when the build failed. A local bare repository in a temp folder is the
client's git; there is no network.

Run (agent/intelligence/tests):
    python -m unittest test_git_builds -v
"""

import shutil
import tempfile
import unittest
from pathlib import Path

import helpers
from qeip.api import Platform
from qeip.auth import PROJECT
from qeip.frameworks import framework_git
from test_git_frameworks import SUITE, raw


class GitBuildTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.tmp = Path(tempfile.mkdtemp(prefix="qeip-gitbuild-"))
        bare = self.tmp / "client.git"
        raw("init", "--bare", "--initial-branch=main", str(bare))
        work = self.tmp / "work"
        raw("clone", str(bare), str(work))
        helpers.write(work / "Tests" / "Cart.robot", SUITE)
        helpers.write(work / "Apps" / "shop" / "robot" / "existing.robot", "kept as the client wrote it")
        raw("add", "-A", cwd=work)
        raw("commit", "-m", "first", cwd=work)
        raw("push", "origin", "HEAD:main", cwd=work)
        self.p = Platform(self.paths, start_threads=False)
        self.p.frameworks._add_git(str(bare), "main", "client", "", "local")
        self.row = self.p.frameworks.get("client", everything=True)
        self.cache = Path(self.row["root"])
        self.mark = PROJECT.set("default")

    def tearDown(self):
        PROJECT.reset(self.mark)
        self.p.close()
        self._repo.__exit__(None, None, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def req(self, **extra):
        return self.p._git_build_copy(dict({"publish_framework": "client"}, **extra))

    def job(self, req, status="DONE", job_id="g1"):
        return {"id": job_id, "status": status, "started_by": "eve", "started_at": 1,
                "params": {"git_copy": req["git_copy"], "framework_app": "shop", "framework_target": "robot",
                           "publish_framework": "client", "publish_to": req["framework_root"]}}

    def delivery(self, job_id="g1"):
        try:
            return self.p.local_sync.manifest(job_id)
        except KeyError:
            return None

    def test_a_build_works_in_a_fresh_copy_never_in_the_pulled_one_and_stops_after_publishing(self):
        req = self.req()
        root = Path(req["framework_root"])
        self.assertNotEqual(root, self.cache)
        self.assertIn(self.p.frameworks._run_copies().resolve(), root.resolve().parents)
        self.assertTrue((root / "Tests" / "Cart.robot").is_file(), "a clone of the client's framework")
        self.assertEqual(req["end_at"], "publish", "no run is queued after it")
        self.assertEqual(req["packages_root"], self.row["root"])
        # the build's own checks accept it: the server's pulled copy is still refused
        env = self.p.commands._framework_env(req)
        self.assertEqual(Path(env["QE_FRAMEWORK_DIR"]), root)
        with self.assertRaises(ValueError):
            self.p.commands._framework_env({"framework_root": str(self.cache)})
        framework_git().drop_copy(root.parent / "framework")

    def test_the_delivery_is_what_the_build_made_or_changed_by_content_and_the_copy_is_deleted(self):
        req = self.req()
        root = Path(req["framework_root"])
        helpers.write(root / "Apps" / "shop" / "robot" / "tests" / "new.robot", "*** Test Cases ***\nNew\n    No Operation\n")
        helpers.write(root / "Apps" / "shop" / "robot" / "existing.robot", "changed by the build")
        (root / "Tests" / "Cart.robot").touch()            # touched, same content: not a delivery file
        helpers.write(root / ".valiqe-results" / "r" / "output.xml", "x")
        manifest = self.p.local_sync.collect(self.job(req))
        self.assertEqual(sorted(f["path"] for f in manifest["files"]),
                         ["Apps/shop/robot/existing.robot", "Apps/shop/robot/tests/new.robot"])
        self.assertEqual(self.p.local_sync.contents("g1")["files"][0]["path"][:4], "Apps")
        self.assertFalse(root.parent.exists(), "the copy is deleted")
        self.assertEqual(raw("status", "--porcelain", cwd=self.cache), "", "the pulled copy was never written")
        self.assertEqual((self.cache / "Apps" / "shop" / "robot" / "existing.robot").read_text(encoding="utf-8"),
                         "kept as the client wrote it")

    def test_a_failed_build_offers_nothing_and_the_copy_is_still_deleted(self):
        req = self.req()
        root = Path(req["framework_root"])
        helpers.write(root / "Apps" / "shop" / "robot" / "tests" / "new.robot", "x")
        for status in ("FAILED", "CANCELLED"):
            if not root.parent.exists():
                req = self.req()
                root = Path(req["framework_root"])
            self.assertIsNone(self.p.local_sync.collect(self.job(req, status)))
            self.assertIsNone(self.delivery())
            self.assertFalse(root.parent.exists(), status)

    def test_a_request_of_several_builds_delivers_once_after_the_last_and_not_when_one_failed(self):
        req = self.req()
        root = Path(req["framework_root"])
        helpers.write(root / "Apps" / "shop" / "robot" / "tests" / "a.robot", "a")
        first, second = self.job(req, job_id="g1"), self.job(req, job_id="g2")
        self.p.store.active_jobs = lambda: [second]         # g2 is still queued
        self.assertIsNone(self.p.local_sync.collect(first))
        self.assertTrue(root.parent.exists(), "the copy stays while a build of the request is still to run")
        self.p.store.active_jobs = lambda: []
        self.assertIsNone(self.p.local_sync.collect(dict(second, status="FAILED")))
        self.assertFalse(root.parent.exists())
        self.assertIsNone(self.delivery("g2"))

    def test_a_copy_that_is_not_one_of_ours_is_never_read_or_deleted(self):
        stranger = self.tmp / "run-x" / "framework"
        helpers.write(stranger / "Apps" / "a.txt", "mine")
        job = {"id": "g9", "status": "DONE", "params": {"git_copy": {"work": str(stranger.parent), "cache": str(self.cache),
                                                                       "subdir": ""}}}
        self.assertIsNone(self.p.local_sync.collect(job))
        self.assertTrue(stranger.is_dir())
        framework_git().drop_copy(stranger)               # only run-* folders next to "framework" go, wherever they are
        self.assertFalse(stranger.parent.exists())

    def test_a_build_refused_for_another_reason_leaves_no_copy(self):
        before = list(self.p.frameworks._run_copies().iterdir())
        with self.assertRaises(ValueError):
            self.p.submit("build", {"publish_framework": "client", "app": "shop", "tests": ["nothing-here"]})
        self.assertEqual(list(self.p.frameworks._run_copies().iterdir()), before)

    def test_a_folder_framework_is_built_in_place_as_before(self):
        helpers.choose_framework(self.p)
        req = self.p._git_build_copy(self.p._framework_req({"publish_framework": "chosen"}))
        self.assertNotIn("git_copy", req)
        self.assertNotIn("end_at", req)


if __name__ == "__main__":
    unittest.main()
