"""
Tests of manual edits kept across publishing: the shared publish engine keeps each method a person edited and writes
the others again (DEC-25).

    python -m unittest discover -s agent\\tests -p "test_manual_edits.py"
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = os.path.dirname(__file__)
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import method_merge  # noqa: E402
import publish_engine  # noqa: E402
from test_publish_engine import sign_in_model  # noqa: E402


class TestPublish(unittest.TestCase):
    """A person's edit of a published file, through the shared publish engine (the framework chosen: Robot): the file
    keeps its edited methods on the next build (what the person wrote is never lost, the build says so), the other
    methods are written from the model again, and all of it is written again only when the build discards edits. A page's locators are a file of their own."""

    def publish(self, root, model, **options):
        folder = root / "generated" / "a"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
        return publish_engine.publish("shop", "Shop", root / "generated", root / "Apps", "generated_test", ["robot"],
                                      **options)

    def test_edits_survive_the_next_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "Apps" / "shop"
            self.publish(root, sign_in_model("a"))
            page = app / "Pages" / "Resources" / "ShopLoginPage.resource"
            test = app / "Tests" / "generated" / "a.robot"
            locators = app / "Pages" / "locators" / "ShopLoginPage.locators.json"

            # A person's fixes: a pause in the test, a keyword of their own on the page.
            test.write_text(test.read_text(encoding="utf-8").replace(
                "    # Step 2: sign in\n", "    # Step 2: sign in\n    Sleep    3s\n"), encoding="utf-8")
            page.write_text(page.read_text(encoding="utf-8") + "\nMy Own\n    Log    mine\n", encoding="utf-8")

            # Generated again: the user field's locator changed.
            changed = sign_in_model("a")
            changed["locators"][0]["selector"] = "#user-name"
            _, warnings = self.publish(root, changed)

            self.assertIn("    Sleep    3s\n", test.read_text(encoding="utf-8"))
            self.assertIn("My Own\n    Log    mine", page.read_text(encoding="utf-8"))
            self.assertIn("#user-name", locators.read_text(encoding="utf-8"), "a file the person did not edit")
            self.assertIn(method_merge.MARKS["kept"] + "Tests/generated/a.robot: kept as you edited them: a", warnings)
            self.assertIn(method_merge.MARKS["added"] + "Pages/Resources/ShopLoginPage.resource: kept, added by you: My Own", warnings)

            # Published once more with no change: the edits stay.
            self.publish(root, changed)
            self.assertIn("    Sleep    3s\n", test.read_text(encoding="utf-8"))

            # discard edits: the generated text only.
            self.publish(root, changed, discard_edits=True)
            self.assertNotIn("Sleep", test.read_text(encoding="utf-8"))
            self.assertNotIn("My Own", page.read_text(encoding="utf-8"))

    def test_edited_by_hand_is_known_after_publish_until_edits_are_discarded(self):
        """The check the heals' write-back uses (NEW-73): the same one publish makes."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.publish(root, sign_in_model("a"))
            test = root / "Apps" / "shop" / "Tests" / "generated" / "a.robot"
            self.assertFalse(publish_engine.edited_by_hand("shop", "a", root / "Apps", ["robot"]))
            test.write_text(test.read_text(encoding="utf-8").replace(
            "    # Step 2: sign in\n", "    # Step 2: sign in\n    Sleep    3s\n"), encoding="utf-8")
            self.publish(root, sign_in_model("a"))                    # kept
            self.assertTrue(publish_engine.edited_by_hand("shop", "a", root / "Apps", ["robot"]))
            self.publish(root, sign_in_model("a"), discard_edits=True)
            self.assertFalse(publish_engine.edited_by_hand("shop", "a", root / "Apps", ["robot"]))

    def heal_setup(self, tmp):
        """A published test 'a' with a person's edit kept, and two heals the run made (NEW-73)."""
        import argparse
        import orchestrator
        root = Path(tmp)
        self.publish(root, sign_in_model("a"))
        test = root / "Apps" / "shop" / "Tests" / "generated" / "a.robot"
        test.write_text(test.read_text(encoding="utf-8").replace(
            "    # Step 2: sign in\n", "    # Step 2: sign in\n    Sleep    3s\n"), encoding="utf-8")
        self.publish(root, sign_in_model("a"))                       # kept
        out = root / "generated" / "a"
        heal_dir = out / orchestrator.CAPTURE_DIR / "heal"
        heals = []
        for label in ("2", "3"):
            (heal_dir / label).mkdir(parents=True)
            heals.append({"label": label, "old": "#x", "new": "#y", "selector": "#y", "folder": str(heal_dir / label)})
        (heal_dir / "heals.json").write_text(json.dumps({"heals": heals}), encoding="utf-8")
        (out / "route.json").write_text(json.dumps({"library": tmp}), encoding="utf-8")
        args = argparse.Namespace(framework="shop", framework_targets="robot", apps_dir=str(root / "Apps"),
                                  discard_edits=False)
        return root, out, test, args

    def patched(self, run_test):
        """heal_writeback with the element lookup and the rebuild replaced (the rest is the real code)."""
        import contextlib
        import heal_writeback
        from unittest import mock
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(heal_writeback, "ROUTE_FILE", "route.json", create=True))
        stack.enter_context(mock.patch.object(heal_writeback, "write_heal",
                                              return_value={"element": {"key": "y"}, "key": "y"}))
        stack.enter_context(mock.patch.object(heal_writeback, "test_name", return_value="a", create=True))
        stack.enter_context(mock.patch.object(heal_writeback, "run_test", side_effect=run_test, create=True))
        return stack, heal_writeback

    REPORT = {"run_result": {"result": "PASS"}, "heals": {"heals": [{"label": "2"}]}}

    def test_heals_written_for_a_hand_edited_test_and_discard_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, out, test, args = self.heal_setup(tmp)
            rebuilds = []
            stack, hw = self.patched(lambda case, folder, source, a: rebuilds.append(a) or {"stages": {}})
            with stack:
                # per method (DEC-25): step 2 is in the method a person edited, so its heal waits; step 3 is not
                # in an edited method, so its heal is applied and the build is made again
                done = hw.heals_written("a.json", out, None, args, tmp, json.loads(json.dumps(self.REPORT)))
                self.assertEqual((len(rebuilds), [h["label"] for h in done["heals"]["review"]],
                                  [h["label"] for h in done["heals"]["applied"]]), (1, ["2"], ["3"]))
                self.assertFalse(rebuilds[0].discard_edits)
                # edited, discard_edits: both applied, rebuilt with discard_edits kept
                args.discard_edits = True
                done = hw.heals_written("a.json", out, None, args, tmp, json.loads(json.dumps(self.REPORT)))
            self.assertEqual((len(rebuilds), len(done["heals"]["applied"]), done["heals"]["review"]), (2, 2, []))
            self.assertTrue(rebuilds[1].discard_edits)
            self.assertEqual((rebuilds[1].start_at, rebuilds[1].stop_after), ("pages", "publish"))

    def test_a_run_reads_the_published_files_once_for_all_its_heals(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            root, out, test, args = self.heal_setup(tmp)
            stack, hw = self.patched(lambda case, folder, source, a: {"stages": {}})
            with stack, mock.patch.object(publish_engine, "read_manifest", wraps=publish_engine.read_manifest) as read:
                hw.heals_written("a.json", out, None, args, tmp, json.loads(json.dumps(self.REPORT)))
            self.assertEqual(read.call_count, 1)             # two heals, one read of the record

    def test_heals_written_for_a_test_not_edited_apply_and_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, out, test, args = self.heal_setup(tmp)
            self.publish(root, sign_in_model("a"), discard_edits=True)      # no edit any more
            rebuilds = []
            stack, hw = self.patched(lambda case, folder, source, a: rebuilds.append(a) or {"stages": {}})
            with stack:
                done = hw.heals_written("a.json", out, None, args, tmp, json.loads(json.dumps(self.REPORT)))
            self.assertEqual((len(rebuilds), len(done["heals"]["applied"]), done["heals"]["review"]), (1, 2, []))

    def test_approving_a_heal_never_overwrites_a_hand_edit_and_says_so(self):
        import heal_writeback
        with tempfile.TemporaryDirectory() as tmp:
            root, out, test, args = self.heal_setup(tmp)
            stack, hw = self.patched(lambda case, folder, source, a: self.publish(
                root, sign_in_model("a"), discard_edits=a.discard_edits) and {"ok": 1})
            with stack:
                hw.apply_heals(out, tmp, "a", edited=True)                # the heals wait
                before = test.read_text(encoding="utf-8")
                hw.approve_heals("a.json", out, None, args, "all")
                self.assertEqual(test.read_text(encoding="utf-8"), before)
                records = [r for r in hw.run_repair.repairs(out) if r.get("status") != "review"]
                # step 2 is in the method a person edited (kept, said so); step 3 is not (approved)
                self.assertEqual({r["label"]: r["status"] for r in records},
                                 {"2": heal_writeback.APPROVED_KEPT, "3": "approved"})
                self.assertEqual({(r["old"], r["new"]) for r in records}, {("#x", "#y")})
                # asked again with Discard edits: the file is written from the build
                hw.save(out / hw.run_repair.REPAIRS_FILE, {"repairs": [
                    {**r, "status": "review"} for r in hw.run_repair.repairs(out)]})
                args.discard_edits = True
                hw.approve_heals("a.json", out, None, args, "all")
                self.assertNotIn("Sleep", test.read_text(encoding="utf-8"))
                self.assertIn("approved", {r["status"] for r in hw.run_repair.repairs(out)})

    def test_a_file_the_publisher_never_wrote_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            page = root / "Apps" / "shop" / "Pages" / "Resources" / "ShopLoginPage.resource"
            page.parent.mkdir(parents=True)
            page.write_text("*** Keywords ***\nClick Address\n    Click    text=${address}\n", encoding="utf-8")

            _, warnings = self.publish(root, sign_in_model("a"))

            self.assertIn("Click    text=${address}", page.read_text(encoding="utf-8"), "kept as it was")
            self.assertTrue(any("not written by this publisher" in w for w in warnings), warnings)


if __name__ == "__main__":
    unittest.main()
