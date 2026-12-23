"""The changelog builder (GAP-73, DEC-19) on a temporary git repository: commits grouped by item prefix between
version tags, the tag command printed for an untagged version and never run.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest agent.tests.test_changelog -v
"""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import changelog  # noqa: E402


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


class ChangelogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-q")
        (self.repo / "VERSION").write_text("0.1.0\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, subject):
        (self.repo / "f.txt").write_text(subject, encoding="utf-8")
        git(self.repo, "add", "f.txt", "VERSION")
        git(self.repo, "commit", "-q", "-m", subject)

    def test_groups_by_prefix_and_prints_the_tag_command_without_running_it(self):
        for s in ("BUG-1: first fix", "GAP-2: a gap", "BUG-3: second fix", "tidy the readme",
                  "Merge branch x", "r5-int: combine"):
            self.commit(s)
        text, command = changelog.build(self.repo)
        self.assertIn("## 0.1.0 (not tagged yet)", text)
        self.assertLess(text.index("### BUG"), text.index("### GAP"))
        self.assertIn("- BUG-1: first fix", text)
        self.assertIn("- BUG-3: second fix", text)
        self.assertIn("### Other", text)
        self.assertIn("### Integration", text)
        self.assertNotIn("Merge branch", text)
        self.assertTrue(command.startswith("git tag -a v0.1.0 "))
        self.assertEqual(subprocess.run(["git", "-C", str(self.repo), "tag"], capture_output=True,
                                        text=True).stdout.strip(), "")        # nothing was tagged

    def test_between_versions(self):
        self.commit("BUG-1: old")
        git(self.repo, "tag", "v0.1.0")
        self.commit("GAP-2: newer")
        (self.repo / "VERSION").write_text("0.2.0\n", encoding="utf-8")
        text, command = changelog.build(self.repo)
        self.assertIn("## 0.2.0 (not tagged yet)", text)
        self.assertIn("## 0.1.0", text)
        newer, older = text.index("GAP-2: newer"), text.index("BUG-1: old")
        self.assertLess(newer, older)
        self.assertIn("v0.2.0", command)

    def test_a_tagged_current_version_has_no_command(self):
        self.commit("BUG-1: old")
        git(self.repo, "tag", "v0.1.0")
        text, command = changelog.build(self.repo)
        self.assertIsNone(command)
        self.assertNotIn("not tagged", text)

    def test_a_forbidden_word_in_a_subject_is_left_out(self):
        data = json.loads((ROOT / "agent" / "tests" / "data" / "doc_forbidden_words.json").read_text(encoding="utf-8"))
        word = data["words"][0].replace("[.]", ".").replace("\\", "")      # a plain name of the list (a regex)
        self.commit(f"BUG-5: fix the {word} checkout page")
        self.commit(f"GAP-6: {word}-only tweak and a kept part")
        text, _ = changelog.build(self.repo)
        self.assertIsNone(re.search(data["words"][0], text, re.I), text)
        self.assertIn("BUG-5: fix the checkout page", text)
        self.assertIn("GAP-6: tweak and a kept part", text)

    def test_the_repository_own_list_is_used_when_it_has_one(self):
        (self.repo / "agent" / "tests" / "data").mkdir(parents=True)
        (self.repo / "agent" / "tests" / "data" / "doc_forbidden_words.json").write_text(
            json.dumps({"words": ["zebra"]}), encoding="utf-8")
        git(self.repo, "add", "-A")
        self.commit("BUG-7: zebra crossing fix")
        text, _ = changelog.build(self.repo)
        self.assertNotIn("zebra", text)
        self.assertIn("BUG-7: crossing fix", text)

    def test_write_makes_the_file(self):
        self.commit("BUG-1: x")
        self.assertEqual(changelog.main(["--repo", str(self.repo), "--write"]), 0)
        self.assertIn("BUG-1: x", (self.repo / "CHANGELOG.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
