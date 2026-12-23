"""
ARC-13: the publish engine's write_files is where every publish writes (Robot's too, with the project's chosen
framework): its files are written whole, never outside the application folder, listed with their digests; a file it no
longer publishes is deleted only while it is still the generated text, else moved aside; and the data record it keeps
of a data file holds a secret's digest, never its value (publish_engine.recorded_values).

    python -m unittest agent.tests.test_publish_routes -v
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TESTS = Path(__file__).resolve().parent
_SRC = _TESTS.parent / "src"
for _path in (str(_SRC), str(_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import publish_engine  # noqa: E402
from test_publish_engine import sign_in_model  # noqa: E402

SECRET = "Pass-Word-1"


def secret_model(password=SECRET):
    built = sign_in_model("a")
    built["data"]["PASSWORD"] = password
    return built


class TheEngineWritesEveryPublish(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.apps = self.root / "Apps"
        self.app = self.apps / "shop"
        # The framework's data format: its data sheets as JSON, so a value is read and set in the file itself.
        (self.root / "config.json").write_text('{"TEST_DATA_FORMAT": "json"}', encoding="utf-8")

    def publish(self, model, **options):
        folder = self.root / "generated" / "a"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
        return publish_engine.publish("shop", "Shop", self.root / "generated", self.apps, "generated_test", ["robot"],
                                      **options)

    def manifest(self):
        return json.loads((self.app / publish_engine.MANIFEST).read_text(encoding="utf-8"))

    def data_file(self):
        return self.app / "Data" / "a.json"

    def password(self):
        return json.loads(self.data_file().read_text(encoding="utf-8"))["Data"][0]["Password"]

    def set_password(self, value):
        data = json.loads(self.data_file().read_text(encoding="utf-8"))
        data["Data"][0]["Password"] = value
        self.data_file().write_text(json.dumps(data, indent=4), encoding="utf-8")

    def test_the_files_are_written_by_write_files(self):
        with mock.patch.object(publish_engine, "write_files", wraps=publish_engine.write_files) as written:
            files, _ = self.publish(sign_in_model("a"))
        self.assertEqual(written.call_count, 1)
        self.assertTrue(all((self.app / path).exists() for path in files))

    def test_the_manifest_holds_each_files_digest(self):
        files, _ = self.publish(sign_in_model("a"))
        manifest = self.manifest()
        for path in files:
            relative = path.relative_to(self.app).as_posix() if path.is_absolute() else path.as_posix()
            if manifest.get(relative) is None:
                continue                                    # a data file: the testers', listed without a digest
            self.assertEqual(manifest[relative],
                             publish_engine.digest((self.app / relative).read_text(encoding="utf-8")), relative)
        self.assertIn("Tests/generated/a.robot", manifest)

    def test_a_file_no_longer_published_is_removed_only_while_unchanged(self):
        self.publish(sign_in_model("a"))
        manifest = self.manifest()
        for name, text in (("Tests/generated/stale.robot", "*** Test Cases ***\nOld\n    No Operation\n"),
                           ("Tests/generated/edited.robot", "*** Test Cases ***\nMine\n    No Operation\n")):
            (self.app / name).write_text(text, encoding="utf-8")
            manifest[name] = publish_engine.digest(text)
        (self.app / publish_engine.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
        (self.app / "Tests/generated/edited.robot").write_text("*** Test Cases ***\nMine\n    Log    changed\n",
                                                               encoding="utf-8")
        _, warnings = self.publish(sign_in_model("a"))
        self.assertFalse((self.app / "Tests/generated/stale.robot").exists(), "unchanged: removed")
        self.assertIn("Log    changed", (self.app / "Tests/generated/edited.robot").read_text(encoding="utf-8"),
                      "edited by hand: never removed")
        self.assertNotIn("Tests/generated/stale.robot", self.manifest())

    def secret_data(self):
        return (self.app / "Data" / "a.secrets.json").read_text(encoding="utf-8")

    def test_the_data_file_and_its_record_keep_no_secret_value(self):
        self.publish(secret_model())
        self.assertEqual(self.password(), "", "NEW-320: the data file is kept in git: no secret in it")
        self.assertIn(SECRET, self.secret_data(), "the run's value, in the git-ignored file beside it")
        record = (self.app / publish_engine.DATA_RECORD).read_text(encoding="utf-8")
        self.assertNotIn(SECRET, record)
        self.assertNotIn(publish_engine.SECRET_DIGEST, record, "nor its digest")
        self.assertEqual(json.loads(record)["Data/a.json"]["written"]["User"], "ann")
        self.assertEqual(json.loads(record)["Data/a.json"]["withheld"], ["Password"])

    def test_a_data_value_stays_the_testers_until_a_build_resets_it_and_the_earlier_file_is_kept_aside(self):
        self.publish(secret_model())
        self.publish(secret_model("New-Pass-2"))
        self.assertEqual(self.password(), "", "NEW-320: a secret's value never goes into the data file")
        self.assertIn("New-Pass-2", self.secret_data(), "the test case's value of this build, out of git")
        self.set_password("Their-Own-3")
        self.publish(secret_model("Next-Pass-4"))
        self.assertEqual(self.password(), "Their-Own-3", "a value the testers type is theirs: the build leaves it")
        self.publish(secret_model("Next-Pass-4"), reset_data=True)
        self.assertEqual(self.password(), "", "written again only when asked by name, still without the secret")
        aside = list((self.root / ".agent" / "removed").rglob("a.json"))
        self.assertEqual(len(aside), 1)
        self.assertIn("Their-Own-3", aside[0].read_text(encoding="utf-8"), "the earlier file is kept")


class FilesOfTheOldRouteStayWhereTheyAre(unittest.TestCase):
    """RUL-25: files an earlier version published with the Robot-only route are never deleted or written again; the
    first build of the framework's application says so in its report, once."""

    def test_the_first_build_says_where_they_are_left_and_the_next_does_not(self):
        from argparse import Namespace
        import stages_publish
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / "output"
            (old / "pages").mkdir(parents=True)
            (old / "pages" / "Cart.resource").write_text("old\n", encoding="utf-8")
            (old / ".published.json").write_text("{}", encoding="utf-8")
            args = Namespace(output_dir=str(old), apps_dir=str(root / "Fw" / "Apps"), framework="shop")
            note = stages_publish.old_route_note(args)
            self.assertIn(str(old), note)
            self.assertIn("left in place", note)
            self.assertIsNone(stages_publish.old_route_note(args), "said once")
            self.assertEqual((old / "pages" / "Cart.resource").read_text(encoding="utf-8"), "old\n")
            # nothing there from an earlier version: nothing to say
            self.assertIsNone(stages_publish.old_route_note(Namespace(output_dir=str(root / "none"),
                                                                      apps_dir=str(root / "Fw2" / "Apps"),
                                                                      framework="shop")))


class WriteFilesForAnotherRoute(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp()) / "out"
        self.root.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.root.parent, ignore_errors=True)

    def test_kept_files_stay_listed_and_untouched_and_moved_aside_where_asked(self):
        for name in ("mine.txt", "other.txt", "gone.txt"):
            (self.root / name).write_text(name, encoding="utf-8")
        (self.root / publish_engine.MANIFEST).write_text(json.dumps({"mine.txt": None, "other.txt": None,
                                                                     "gone.txt": None}), encoding="utf-8")
        aside = self.root.parent / "aside"
        warnings = []
        publish_engine.write_files(self.root, {self.root / "mine.txt": "new\n"}, {}, warnings, keep={"other.txt"},
                                   removed_dir=aside)
        manifest = json.loads((self.root / publish_engine.MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(set(manifest), {"mine.txt", "other.txt"})
        self.assertEqual((self.root / "other.txt").read_text(encoding="utf-8"), "other.txt")
        self.assertFalse((self.root / "gone.txt").exists())
        self.assertTrue((aside / "gone.txt").exists())
        self.assertFalse((self.root / publish_engine.DATA_RECORD).exists())     # no data: no data record


if __name__ == "__main__":
    unittest.main()
