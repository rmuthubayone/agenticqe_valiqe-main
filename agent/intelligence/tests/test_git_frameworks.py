"""R1, R2, R3 (DEC-41): a framework kept in a client's git. The server reads a copy pulled from git (never writes to it);
a server-started run takes a fresh copy, writes its results inside it, copies them to the server and deletes the copy;
generated tests are never written into the server's copy. Every test uses a local bare repository in a temp folder."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import helpers
from qeip.api import Platform
from qeip.frameworks import framework_git

BS = chr(92)
SUITE = "*** Test Cases ***\nPasses\n    No Operation\n"
GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_TERMINAL_PROMPT": "0"}


def raw(*args, cwd=None):
    """The test's own git (it plays the client who pushes): not VALIQE code."""
    run = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=GIT_ENV)
    assert run.returncode == 0, run.stderr
    return run.stdout.strip()


class GitFrameworkTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.tmp = Path(tempfile.mkdtemp(prefix="qeip-git-"))
        self.bare = self.tmp / "client.git"
        raw("init", "--bare", "--initial-branch=main", str(self.bare))
        self.work = self.tmp / "work"
        raw("clone", str(self.bare), str(self.work))
        helpers.write(self.work / "Tests" / "Cart.robot", SUITE)
        helpers.write(self.work / "Resources" / "Common.resource", "*** Keywords ***\nShop Step\n    No Operation\n")
        raw("add", "-A", cwd=self.work)
        raw("commit", "-m", "first", cwd=self.work)
        raw("push", "origin", "HEAD:main", cwd=self.work)
        self.p = Platform(self.paths, start_threads=False)
        self.url = str(self.bare)

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add(self):
        self.p.frameworks._add_git(self.url, "main", "client", "", "local")   # a local bare repository: the checks of add_git are tested below
        return self.p.frameworks.get("client", everything=True)

    def test_registered_by_address_with_a_read_only_copy_under_the_server_data_folder(self):
        row = self.add()
        self.assertEqual(row["git"]["branch"], "main")
        root = Path(row["root"])
        self.assertIn((self.paths.data / "frameworks").resolve(), root.parents)
        self.assertTrue((root / "Tests" / "Cart.robot").is_file())
        self.assertEqual(row["kind"], "robot")

    def test_a_pull_brings_new_commits_and_nothing_is_written_to_the_cache(self):
        row = self.add()
        helpers.write(self.work / "Tests" / "More.robot", SUITE)
        raw("add", "-A", cwd=self.work)
        raw("commit", "-m", "second", cwd=self.work)
        raw("push", "origin", "HEAD:main", cwd=self.work)
        commit = self.p.frameworks.sync("client")
        self.assertEqual(commit, raw("rev-parse", "HEAD", cwd=self.work))
        self.assertTrue((Path(row["root"]) / "Tests" / "More.robot").is_file())
        self.assertEqual(raw("status", "--porcelain", cwd=row["root"]), "")

    def test_a_server_run_uses_a_fresh_copy_copies_the_results_and_deletes_the_copy(self):
        row = self.add()
        fw = self.p.frameworks
        job_dir = fw.job_dir()
        argv, cwd, env, params, title = fw.run_command({"framework": "client", "suites": ["Tests"]}, job_dir)
        self.assertEqual(params["git"]["branch"], "main")
        self.assertIn("framework_git.py", argv[1])
        run = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout[-800:] + run.stderr[-800:])
        self.assertTrue((job_dir / "output.xml").is_file(), "the results were copied to the server's results")
        self.assertEqual(list((self.paths.data / "run_copies").iterdir()), [], "the copy was deleted after the job")
        self.assertFalse((Path(row["root"]) / framework_git().RESULTS_FOLDER).exists(), "nothing written in the cache")
        self.assertEqual(raw("status", "--porcelain", cwd=row["root"]), "")

    def test_the_copy_is_deleted_when_the_job_fails_and_results_are_ignored_in_it(self):
        row = self.add()
        git = framework_git()
        seen = {}
        with git.fresh_copy(row["root"], self.tmp) as copy:
            (copy / git.RESULTS_FOLDER).mkdir()
            (copy / git.RESULTS_FOLDER / "output.xml").write_text("x")
            seen["status"] = raw("status", "--porcelain", cwd=copy)
            seen["copy"] = copy
        self.assertEqual(seen["status"], "", "results are git-ignored in the copy")
        self.assertFalse(seen["copy"].exists())
        job_dir = self.tmp / "job"
        script = "import os,sys; open(os.path.join(sys.argv[1], 'r.txt'), 'w').write('x'); sys.exit(3)"
        code = git.run_in_copy(row["root"], "", job_dir, [sys.executable, "-c", script, str(job_dir)], parent=self.tmp)
        self.assertEqual(code, 3)
        self.assertTrue((job_dir / "r.txt").is_file())
        self.assertEqual([p.name for p in self.tmp.glob("run-*")], [], "no copy left after a failed job")

    def test_the_server_never_runs_a_git_command_that_writes(self):
        git = framework_git()
        for args in (("push", "origin", "main"), ("commit", "-m", "x"), ("-C", str(self.work), "remote", "add", "x", "y"),
                     ("reset", "--hard"), ("config", "user.name", "x")):
            with self.assertRaises(git.GitRefused):
                git.git(*args)

    def test_generated_tests_are_never_written_into_the_servers_copy(self):
        self.add()
        self.p.frameworks.activate("client")
        self.assertNotIn("QE_FRAMEWORK_DIR", os.environ, "the publish target is not set to the cached copy")
        with self.assertRaises(ValueError):
            self.p.commands._framework_env({"framework_root": str(self.p.frameworks.get("client")["root"])})

    def test_credentials_in_the_address_are_not_shown(self):
        git = framework_git()
        self.assertEqual(git.redact("https://user:token@host/team/fw.git"), "https://host/team/fw.git")
        self.assertEqual(git.redact("/tmp/x.git"), "/tmp/x.git")

    def test_a_bad_address_is_refused_and_leaves_nothing(self):
        with self.assertRaises(ValueError):
            self.p.frameworks._add_git(str(self.tmp / "missing.git"), None, "nope", "", "local")
        self.assertFalse((self.paths.data / "frameworks" / "nope").exists())

    # ---------------- what a user can type is checked (git security) ----------------

    def refused(self, field, **kw):
        args = {"url": "https://host.example.com/team/fw.git", "branch": None, "name": "x", "subdir": ""}
        args.update(kw)
        with self.assertRaises(ValueError) as caught:
            self.p.frameworks.add_git(args["url"], args["branch"], args["name"], args["subdir"])
        self.assertIn(field, caught.exception.args[0])
        self.assertFalse((self.paths.data / "frameworks" / "x").exists())

    def test_an_address_that_is_an_option_a_file_or_a_local_path_is_refused(self):
        for url in ("--upload-pack=calc", "-c", "file:///tmp/x.git", str(self.bare), "C:/repos/fw", "/srv/fw.git",
                    "ext::sh -c id", "http://insecure.example.com/x.git", "git://host/x.git"):
            self.refused("git_url", url=url)

    def test_https_and_ssh_addresses_are_accepted_by_the_check(self):
        git = framework_git()
        for url in ("https://host.example.com/team/fw.git", "https://user:tok@host.example.com/fw.git",
                    "ssh://git@host.example.com/team/fw.git", "git@host.example.com:team/fw.git"):
            self.assertEqual(git.check_address(url), url)

    def test_a_bad_branch_is_refused(self):
        for branch in ("--upload-pack=x", "-main", "a..b", "a b", "x/", "a//b", "main.lock", "a;b", "$(id)"):
            self.refused("branch", branch=branch)
        self.assertEqual(framework_git().check_branch("release/1.2-x"), "release/1.2-x")

    def test_a_folder_that_leaves_the_repository_is_refused(self):
        for sub in ("..", "a/../../b", BS + "..", "a" + BS + ".." + BS + ".." + BS + "b", "C:/x", "C:" + BS + "x", "/etc",
                    BS * 2 + "host" + BS + "share"):
            self.refused("subdir", subdir=sub)
        self.assertEqual(framework_git().safe_subdir(self.tmp, "web" + BS + "tests"), "web/tests")
        with self.assertRaises(framework_git().GitError):          # the launcher checks it again
            framework_git().run_in_copy(self.tmp, "..", self.tmp / "j", [sys.executable, "-c", "pass"])

    def test_the_c_option_is_refused(self):
        git = framework_git()
        for args in (("-c", "core.sshCommand=calc", "pull"), ("-ccore.pager=x", "log"), ("--config-env=a=B", "log"),
                     ("--exec-path=/x", "log")):
            with self.assertRaises(git.GitRefused):
                git.git(*args)

    def test_a_clone_puts_double_dash_before_the_address_and_folder(self):
        git = framework_git()
        seen = []
        real = subprocess.run
        def spy(cmd, *a, **k):
            seen.append((cmd, k.get("env", {}).get("GIT_ALLOW_PROTOCOL")))
            return real(cmd, *a, **k)
        import unittest.mock as mock
        with mock.patch.object(subprocess, "run", spy):
            git.sync(self.url, "main", self.tmp / "cache")
        clone = next(c for c, _ in seen if "clone" in c)
        self.assertEqual(clone[clone.index("--") + 1:], [self.url, str(self.tmp / "cache")])
        self.assertTrue(all(p and p.startswith("https:ssh") for _, p in seen), "only https and ssh are followed")

    def test_a_pull_error_does_not_show_a_password(self):
        row = self.add()
        raw("remote", "set-url", "origin", "https://user:s3cret@127.0.0.1:9/x.git", cwd=row["root"])
        with self.assertRaises(ValueError) as caught:
            self.p.frameworks.sync("client")
        self.assertNotIn("s3cret", str(caught.exception))
        self.assertNotIn("s3cret", framework_git()._clean("fatal: unable to access 'https://user:s3cret@host/x.git/'"))

    def test_housekeeping_removes_run_copies_a_killed_job_left_behind(self):
        folder = self.paths.data / "run_copies"
        old, new = folder / "run-old", folder / "run-new"
        for d in (old, new):
            (d / "framework").mkdir(parents=True)
            (d / "framework" / "f.txt").write_text("x")
        long_ago = time.time() - 3 * 86400
        os.utime(old, (long_ago, long_ago))
        report = self.p.housekeeping.clean()
        self.assertFalse(old.exists())
        self.assertTrue(new.exists(), "a recent copy may belong to a running job")
        self.assertEqual(report["removed"].get("run_copies"), 1)


if __name__ == "__main__":
    unittest.main()
