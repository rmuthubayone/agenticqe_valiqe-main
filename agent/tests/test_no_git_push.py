"""R1 (DEC-41): VALIQE never pushes, commits or otherwise writes to a client's git. This test fails when any VALIQE code
runs a git command that publishes or records anything."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKIP = {"node_modules", ".venv", "__pycache__", "archive", "data"}
SUFFIXES = {".py", ".js", ".ts", ".sh", ".ps1", ".bat", ".cmd"}
# a git call whose command is one of these writes to a repository or its remote
WRITE = r"(push|commit|add|rm|mv|remote|tag|merge|rebase|reset|cherry-pick|am|apply|stash|send-pack|notes|replace|update-ref)"
CALL = re.compile(r"""["']git["']\s*,\s*(?:["']-C["']\s*,\s*[^,]+,\s*)?["']""" + WRITE + r"""["']""")
WRITE_WORDS = r"(push|commit|merge|tag|reset|rebase|cherry-pick|send-pack|am|apply|stash|update-ref|remote\s+(add|set-url))"
# a git command written in a string (shell form, an f-string, a joined list): git [options] <write verb>
SHELL = re.compile(r"""(?<![\w.-])git\s+(?:-\S+(?:\s+(?:\{[^}]*\}|[\w./=\-]+))?\s+)*""" + WRITE_WORDS + r"""\b""")
# a list that starts with "git" and whose command is a variable or an unpacking, so what it runs is not visible
DYNAMIC = re.compile(r"""\[\s*["']git["']\s*,\s*(?:\*|[A-Za-z_])""")
TEXT_ONLY = ("SKIP_SECRET_SCAN=1 git commit",)    # advice printed to a person who commits; VALIQE does not run it
PRINTS_ONLY = {"changelog.py"}      # tools/changelog.py prints a `git tag` command for the owner to run; it runs none
DYNAMIC_OK = {"framework_git.py", "verify_crawler.py"}   # checked at run time / read-only helpers
LIBRARY = re.compile(r"""\bgit\.Repo\b|\bpygit2\b|dulwich|\bremotes?\b[\w.\[\]'"]*\.(force_)?push\(""")


def sources():
    for path in ROOT.rglob("*"):
        if path.suffix in SUFFIXES and path.is_file() and not (set(path.relative_to(ROOT).parts) & SKIP) \
                and "tests" not in path.relative_to(ROOT).parts:
            yield path


class NoGitWrites(unittest.TestCase):
    def test_no_code_writes_to_git(self):
        found = []
        for path in sources():
            for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if any(t in line for t in TEXT_ONLY):
                    continue
                if CALL.search(line) or (SHELL.search(line) and path.name not in PRINTS_ONLY) or (path.suffix == ".py" and LIBRARY.search(line))                         or (DYNAMIC.search(line) and path.name not in DYNAMIC_OK):
                    found.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()[:100]}")
        self.assertEqual(found, [], "VALIQE must never push, commit or write to a client's git (R1)")

    def test_the_guard_catches_a_push(self):
        for text in ('subprocess.run(["git", "push", "origin"])', 'subprocess.run(["git", "-C", d, "commit", "-m", x])',
                     "os.system('git push origin main')"):
            self.assertTrue(CALL.search(text) or SHELL.search(text), text)
        for text in ("os.system('git commit -m x')", 'run(f"git -C {repo} merge main")', "cmd = 'git tag v1'",
                     'os.popen("git reset --hard")', "sh('git -c a=b push')", 'run(["git", verb, "x"])', 'run(["git", *args])',
                     "git stash"):
            self.assertTrue(CALL.search(text) or SHELL.search(text) or DYNAMIC.search(text), text)
        self.assertFalse(SHELL.search("the git history is kept"))
        self.assertFalse(SHELL.search('run(["git", "clone", url])'))
        self.assertFalse(CALL.search('subprocess.run(["git", "clone", url])'))
        self.assertFalse(CALL.search('subprocess.run(["git", "worktree", "add", d])'))


if __name__ == "__main__":
    unittest.main()
