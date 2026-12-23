"""
Test case editor and upload (4.4.6) and test data editor (4.4.7) on a
throwaway mini repository, with the real pipeline format module and
workbook reader copied in (read only).

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import base64
import json
import shutil
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import helpers
from qeip.agent_config import AgentConfig
from qeip.api import Platform, register_routes
from qeip.app_data import AppData
from qeip.apps import Apps
from qeip.commands import CommandBuilder
from qeip.config import Settings, read_json
from qeip.step_words import StepWords
from qeip.pipeline_files import PipelineFiles
from qeip.testcases import TestCases
from qeip import schema
from qeip.testdata import StaleEdit, TestData, read_sheet, write_sheet
from qeip.web import Router, make_server

REAL_AGENT = Path(__file__).resolve().parents[2]


def with_pipeline_code(paths):
    for name in ("test_case_format.py", "action_catalog.json", "element_visibility.py",
                 "api_app_settings.py", "api_cases.py"):          # the last two: the list of API test cases (NEW-75)
        shutil.copy2(REAL_AGENT / "src" / name, paths.src / name)
    shutil.copytree(REAL_AGENT / "src" / "script_support" / "api", paths.src / "script_support" / "api",
                    dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    reader = paths.agent / "reference" / "reader"
    reader.mkdir(parents=True, exist_ok=True)
    for name in ("reference_reader.py", "reference_pages.py"):
        shutil.copy2(REAL_AGENT / "reference" / "reader" / name, reader / name)


def services(paths):
    with_pipeline_code(paths)
    cb = CommandBuilder(paths, AgentConfig(paths), Apps(paths), Settings(paths))
    return TestCases(paths, cb), TestData(paths, cb)


CASE = {"objective": "Change the country", "steps": ["Open the application.", "Below size, Click 7"],
        "expected_results": ["Shown"]}


class TestCaseEditorTests(unittest.TestCase):
    def test_get_older_format_and_save_as_sentences(self):
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            d = tc.get("t1")
            self.assertEqual(d["format"], "older")
            self.assertEqual(d["steps"][0]["action"], "Open")
            before, after = tc.save("t1", CASE, d["modified"])
            saved = read_json(paths.agent / "input" / "test_cases" / "t1" / "test_case.json")
            self.assertEqual(saved["steps"], CASE["steps"])
            self.assertEqual(tc.get("t1")["format"], "sentences")
            self.assertEqual(len(tc.versions("t1")), 1, "the previous file is kept as a version")

    def test_problems_block_saving(self):
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            check = tc.check({"objective": "o", "steps": ["Open it", "The total"]})
            self.assertEqual([s["action"] for s in check["steps"]], ["Open", None])
            self.assertTrue(check["problems"])
            with self.assertRaises(ValueError):
                tc.save("t1", {"objective": "o", "steps": ["The total"]})
            with self.assertRaises(ValueError):
                tc.save("t1", {"objective": "o", "steps": "Open it"})

    def test_stale_editor_is_refused(self):
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            with self.assertRaises(FileExistsError):
                tc.save("t1", CASE, base_modified=1.0)

    def test_create_and_restore(self):
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            tc.create("new one", CASE)
            self.assertIn("new one", [t["name"] for t in tc.commands.test_cases()])
            with self.assertRaises(ValueError):
                tc.create("NEW ONE", CASE)
            with self.assertRaises(ValueError):
                tc.create("../evil", CASE)
            tc.save("new one", dict(CASE, objective="Second"))
            version = tc.versions("new one")[0]["id"]
            self.assertEqual(tc.version("new one", version)["objective"], "Change the country")
            tc.restore("new one", version)
            self.assertEqual(tc.get("new one")["objective"], "Change the country")
            with self.assertRaises(KeyError):
                tc.version("new one", "../../x")

    def test_delete_to_the_bin_and_restore(self):
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            tests = paths.agent / "input" / "test_cases"
            (tests / "t1" / "decisions.json").write_text("{}", encoding="utf-8")   # kept beside the test
            info = tc.delete("t1")
            self.assertEqual((info["name"], info["kind"], info["original"]), ("t1", "folder", "t1"))
            self.assertFalse((tests / "t1").exists())
            self.assertNotIn("t1", [t["name"] for t in tc.commands.test_cases()])
            self.assertEqual([d["id"] for d in tc.deleted()], [info["id"]])
            with self.assertRaises(KeyError):
                tc.delete("t1")

            tc.create("t1", CASE)                                              # its name taken again
            with self.assertRaises(ValueError):
                tc.restore_deleted(info["id"])
            shutil.rmtree(tests / "t1")
            tc.restore_deleted(info["id"])
            self.assertTrue((tests / "t1" / "decisions.json").exists())
            self.assertEqual(tc.get("t1")["format"], "older")                  # the file as it was
            self.assertEqual(tc.deleted(), [])
            with self.assertRaises(KeyError):
                tc.restore_deleted("../../x")

    def test_delete_one_file_among_several(self):
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            shared = paths.agent / "input" / "test_cases" / "suite"
            shared.mkdir(parents=True)
            for name in ("a", "b"):
                (shared / f"{name}.json").write_text(json.dumps(CASE), encoding="utf-8")
            info = tc.delete("a")
            self.assertEqual((info["kind"], info["original"]), ("file", "suite/a.json"))
            self.assertTrue((shared / "b.json").exists())
            tc.restore_deleted(info["id"])
            self.assertTrue((shared / "a.json").exists())

    def test_template_upload_round_trip(self):
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            tc.save("t1", CASE)
            for kind in ("csv", "xlsx"):
                data, _ = tc.template(kind)
                res = tc.parse_upload(f"cases.{kind}", base64.b64encode(data).decode())
                first = res["tests"][0]
                self.assertEqual(first["test_case"]["steps"], CASE["steps"], kind)
                self.assertEqual(first["test_case"]["expected_results"], CASE["expected_results"], kind)
                self.assertTrue(first["exists"])

    def test_upload_data_column_and_bad_files(self):
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            csv_text = ("Test Case Name,Step,Test Data,Expected Result\r\n"
                        "Search,Open the site,,Site opens\r\n,Type in the search box,boots,\r\n"
                        ",Search for it,,\r\n")
            res = tc.parse_upload("x.csv", base64.b64encode(csv_text.encode()).decode())
            test = res["tests"][0]
            self.assertEqual(test["name"], "search")
            self.assertEqual(test["test_case"]["steps"][1], "Type in the search box ||boots||")
            self.assertTrue(any("step 3 has no action word" in p for p in test["problems"]))
            with self.assertRaises(ValueError):
                tc.parse_upload("x.txt", base64.b64encode(b"a").decode())
            with self.assertRaises(ValueError):
                tc.parse_upload("x.xlsx", base64.b64encode(b"not a workbook").decode())


class DuplicateTests(unittest.TestCase):
    def test_kinds(self):
        from qeip.duplicates import Duplicates
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            opening = ["Open the application.", "Click on Sign In.", "Enter the email ||a@b.c||"]
            tc.save("t1", {"objective": "o", "steps": opening + ["Click on Save."]})
            tc.create("copy", {"objective": "o", "steps": opening + ["Click on Save."]})
            tc.create("other data", {"objective": "o", "steps": opening[:2] + ["Enter the email ||x@y.z||", "Click on Save."]})
            tc.create("opening", {"objective": "p", "steps": opening + ["Verify that the cart is empty."]})
            tc.create("unrelated", {"objective": "q", "steps": ["Open the help page.", "Verify that the FAQ is shown."]})
            dupes = Duplicates(paths, tc.commands)
            d = dupes.find()
            kinds = {frozenset((p["a"], p["b"])): p["kind"] for p in d["pairs"]}
            self.assertEqual(kinds[frozenset(("t1", "copy"))], "exact")
            self.assertEqual(kinds[frozenset(("t1", "other data"))], "same_flow")
            self.assertEqual(kinds[frozenset(("t1", "opening"))], "overlap")
            self.assertFalse(any("unrelated" in pair for pair in kinds))
            shared = next(p for p in d["pairs"] if {p["a"], p["b"]} == {"t1", "opening"})
            self.assertEqual(shared["common_prefix"], 3)
            self.assertNotIn("steps_a", shared, "the steps come with the pair when it is opened")
            opening_steps = dupes.pair("opening", "t1")["steps_a"]
            self.assertEqual([s["shared"] for s in opening_steps], [True, True, True, False])

    def test_no_wording_advises_changing_a_test_case(self):
        """NEW-175 (owner rule): the screen says what is the same and offers keep / merge; it never tells a person to
        write or change an objective or a step, in the API's text or on the screen."""
        import re
        from qeip.duplicates import Duplicates
        banned = re.compile(r"say in each|write its own|make the shared|consider a shared|one keyword|data-driven|"
                            r"rewrite|reword|delete ", re.I)
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            opening = ["Open the application.", "Click on Sign In.", "Enter the email ||a@b.c||"]
            tc.save("t1", {"objective": "o", "steps": opening + ["Click on Save."]})
            tc.create("copy", {"objective": "o", "steps": opening + ["Click on Save."]})
            tc.create("data", {"objective": "o", "steps": opening[:2] + ["Enter the email ||x@y.z||", "Click on Save."]})
            tc.create("opening", {"objective": "p", "steps": opening + ["Verify that the cart is empty."]})
            tc.create("near", {"objective": "o", "steps": opening + ["Click on Save now."]})
            pairs = Duplicates(paths, tc.commands).find()["pairs"]
            self.assertTrue({"exact", "same_flow", "overlap"} <= {p["kind"] for p in pairs})
            for p in pairs:
                self.assertIsNone(banned.search(p["suggestion"]), p["suggestion"])
        screen = (Path(__file__).resolve().parents[1] / "ui" / "js" / "views" / "duplicates.js").read_text(encoding="utf-8")
        self.assertIsNone(banned.search(screen))
        self.assertNotIn("write its own", screen)

    def test_candidate_pairs_find_what_every_pair_finds_cached_by_file_time(self):
        import random
        from unittest import mock
        from qeip import duplicates
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            rng = random.Random(7)
            words = "red blue green boots shirt hat size cart coupon address phone city gift review sort filter".split()
            journeys = [["Open the store.", "Click on Sign In.", "Enter the email ||a@b.c||", "Click on Save."],
                        ["Open the help page.", "Search for returns.", "Open the first answer.", "Verify the answer is shown."],
                        ["Open the store.", "Search for ||boots||.", "Select the first product.", "Add it to the bag.",
                         "Click on Checkout.", "Verify the order total."]]
            for n in range(120):
                steps = [s + (" " + rng.choice(words) if rng.random() < 0.3 else "") for s in rng.choice(journeys)]
                if rng.random() < 0.3:
                    steps.insert(rng.randrange(len(steps)), f"Click on the {rng.choice(words)} {rng.choice(words)} link.")
                helpers.write(paths.agent / "input" / "test_cases" / f"t{n:03}" / "test_case.json",
                              {"objective": f"objective {rng.randrange(6)}", "steps": steps,
                               "expected_results": [f"result {rng.randrange(4)}"]})

            def every_pair(cases, word_sets, near):
                return {(i, j) for i in range(len(cases)) for j in range(i + 1, len(cases))}, [], []
            key = lambda d: sorted((p["a"], p["b"], p["kind"], p["why"]) for p in d["pairs"])
            with mock.patch.object(duplicates, "STEP_CAP", 10 ** 6), mock.patch.object(duplicates, "OPENING_GROUP", 10 ** 6):
                blocked = duplicates.Duplicates(paths, tc.commands).find()
                with mock.patch.object(duplicates, "_candidates", every_pair):
                    full = duplicates.Duplicates(paths, tc.commands).find()
            self.assertGreater(len(full["pairs"]), 100)
            self.assertEqual(key(blocked), key(full), "no pair a rule reports is left out")
            self.assertLess(blocked["compared"], full["compared"])

            # With the caps: a step most tests use and an opening many share are groups, not pairs;
            # tests with no steps are listed, not paired with each other as "exact".
            for name in ("empty1", "empty2"):
                helpers.write(paths.agent / "input" / "test_cases" / name / "test_case.json", {"objective": "o", "steps": []})
            dupes = duplicates.Duplicates(paths, tc.commands)
            d = dupes.find()
            self.assertLessEqual({"empty1", "empty2"}, set(d["no_steps"]))
            self.assertFalse([p for p in d["pairs"] if "empty1" in (p["a"], p["b"])])
            self.assertIn("open the store.", [s["step"].lower() for s in d["common_steps"]])
            self.assertTrue(any(len(o["tests"]) > duplicates.OPENING_GROUP for o in d["openings"]))

            # Kept until a test file changes; then read again.
            with mock.patch.object(dupes, "_find", side_effect=AssertionError("compared again")):
                self.assertEqual(dupes.find()["pairs"], d["pairs"])
            helpers.write(paths.agent / "input" / "test_cases" / "t000" / "test_case.json",
                          {"objective": "new", "steps": ["Open the store.", "Click on Sign In.", "Enter the email ||a@b.c||",
                                                         "Click on Save.", "Click on Log out.", "Open the help page."]})
            self.assertNotEqual(dupes.find()["pairs"], d["pairs"])

    def test_same_intent_shared_steps_copied_objectives_and_masked_secrets(self):
        from qeip.duplicates import Duplicates
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            track = "Track the order of a returning customer"
            tc.save("t1", {"objective": track, "steps": [
                "Open the store.", "Click on \"Order Status\".", "Type ||2500022924|| in the \"Order Number\" field",
                "Type ||hunter22|| in the password field", "Verify the tracking number is shown"]})
            # The same journey written longer, with the same order number: same intent.
            tc.create("longer", {"objective": track, "steps": [
                "Open the store https://shop.example/.", "Close the newsletter popup",
                "Click on \"Order Status\" in the footer.", "Type ||2500022924|| in the \"Order Number\" field",
                "Click on \"Check Order\"", "Verify the tracking number is shown under the shipping history"]})
            # The objective of another test, steps of another journey: copied.
            tc.create("checkout", {"objective": track, "steps": [
                "Open the store.", "Search for western boots and select the first product.",
                "Choose size 9 and add it to the bag.", "Go to the bag and click on Checkout.",
                "Enter the shipping address and pay with the test credit card.", "Click on Place order."]})
            dupes = Duplicates(paths, tc.commands)
            d = dupes.find()
            pair = next(p for p in d["pairs"] if {p["a"], p["b"]} == {"t1", "longer"})
            self.assertEqual(pair["kind"], "same_intent")
            self.assertIn("the same objective and the same test data", pair["why"])
            self.assertEqual(pair["shared_steps"], 1, "only the order number step is written the same")
            self.assertRegex(pair["why"], r"1 of [56] / [56] steps identical in all")
            steps = dupes.pair("t1", "longer")["steps_a"]
            self.assertEqual(steps[3]["text"], "Type ||••••|| in the password field")
            self.assertEqual(steps[2]["text"], "Type ||2500022924|| in the \"Order Number\" field", "not a secret")
            group = d["objectives"][0]
            self.assertEqual({t["name"]: t["copied"] for t in group["tests"]}, {"t1": False, "longer": False, "checkout": True})
            self.assertEqual(next(t for t in group["tests"] if t["name"] == "checkout")["missing"],
                             ["customer", "returning", "track"], "its steps say order, not what the objective is about")


class TestDataEditorTests(unittest.TestCase):
    def setUp_data(self, paths):
        helpers.write(paths.output / "data" / "t1.json", {"SEARCH_TERM": "Western Boots", "USER_PASSWORD": "x1",
                                                          "SIZES": ["7", "8"]})
        helpers.write(paths.generated / "t1" / "data_review.json",
                      {"decisions": [{"step": 9, "value": "Western Boots", "data": True}]})

    def test_edit_reset_and_secret(self):
        with helpers.temp_repo() as paths:
            _, td = services(paths)
            self.setUp_data(paths)
            rows = {r["key"]: r for r in td.get("t1")["values"]}
            self.assertEqual(rows["SEARCH_TERM"]["step"], 9)
            self.assertNotEqual(rows["USER_PASSWORD"]["value"], "x1", "secrets are never shown")
            self.assertFalse(rows["SIZES"]["editable"])
            td.save("t1", {"SEARCH_TERM": "Work Boots", "USER_PASSWORD": ""})
            data = read_json(paths.output / "data" / "t1.json")
            self.assertEqual((data["SEARCH_TERM"], data["USER_PASSWORD"]), ("Work Boots", "x1"))
            self.assertEqual({r["key"]: r for r in td.get("t1")["values"]}["SEARCH_TERM"]["built"], "Western Boots")
            td.save("t1", {"SEARCH_TERM": None})
            self.assertEqual(read_json(paths.output / "data" / "t1.json")["SEARCH_TERM"], "Western Boots")
            self.assertEqual(td.edited_tests(), [])
            with self.assertRaises(ValueError):
                td.save("t1", {"NOT_A_KEY": "x"})
            with self.assertRaises(ValueError):
                td.save("t1", {"SIZES": "9"})

    def test_values_survive_a_rebuild(self):
        with helpers.temp_repo() as paths:
            _, td = services(paths)
            self.setUp_data(paths)
            td.save("t1", {"SEARCH_TERM": "Work Boots"})
            time.sleep(0.01)
            # a build writes the data file again from the test case
            helpers.write(paths.output / "data" / "t1.json", {"SEARCH_TERM": "Cowboy Boots", "USER_PASSWORD": "x1"})
            self.assertEqual(td.reapply("t1"), ["SEARCH_TERM"])
            self.assertEqual(read_json(paths.output / "data" / "t1.json")["SEARCH_TERM"], "Work Boots")
            td.save("t1", {"SEARCH_TERM": None})
            self.assertEqual(read_json(paths.output / "data" / "t1.json")["SEARCH_TERM"], "Cowboy Boots",
                             "reset goes back to the latest build's value")


if __name__ == "__main__":
    unittest.main()


# ============================================================
# Test case list, copy, rename, export, step words
# ============================================================

PASSWORD_CASE = {"objective": "Sign in", "steps": ["Open the application.", 'Enter "Fake@123" in password field',
                                                   "Enter the password and sign in"]}


def sheet_data(paths, excel=True):
    """A published test in the framework's data sheet format: t1.json (+ .xlsx), its generated
    values, a suite that writes Order Number (Set Data) and the common data."""
    data = paths.output / "data"
    helpers.write(data / "t1.json", {"Data": [{"Environment": "QA", "Identifier": "DEFAULT", "Search Term": "Western Boots",
                                               "Security Code": "737", "Size": 9, "Order Number": "100"}]})
    helpers.write(paths.output / ".generated" / "data" / "t1.json",
                  {"APP_URL": "https://x", "SEARCH_TERM": "Western Boots", "SECURITY_CODE": "737", "SIZE": "9"})
    helpers.write(paths.output / "tests" / "t1.robot", "*** Test Cases ***\nT\n    ${n}=    Read Number\n"
                                                       "    Set Data    Order Number    ${n}\n")
    helpers.write(paths.generated / "t1" / "data_review.json",
                  {"decisions": [{"step": 4, "value": "Western Boots", "data": True}]})
    helpers.write(data / "Common Test Data.json", {"Data": [{"Environment": "QA", "Identifier": "DEFAULT", "App URL": "https://x"}]})
    if excel:
        write_sheet(data / "t1.xlsx", [{**read_sheet(data / "t1.json")[0], "Order Number": None}])


class SheetDataTests(unittest.TestCase):
    """The framework's data sheets: rows edited in place, the run's columns, the JSON / Excel copies."""

    def test_rows_secrets_outputs_and_built_values(self):
        with helpers.temp_repo() as paths:
            _, td = services(paths)
            sheet_data(paths)
            d = td.get("t1")
            self.assertEqual((d["format"], d["reads"], d["edits"]), ("sheet", "json", "json"))
            cols = {c["name"]: c for c in d["columns"]}
            self.assertEqual(d["rows"][0]["Security Code"], schema.MASK, "a security code is never shown")
            self.assertEqual(d["plain_secrets"], ["Security Code"])
            self.assertEqual((d["outputs"], cols["Order Number"]["output"]), (["Order Number"], True))
            self.assertEqual((cols["Search Term"]["built"], cols["Search Term"]["step"]), ("Western Boots", 4))
            self.assertFalse(cols["Environment"]["has_built"])
            self.assertNotIn("App URL", cols, "a common data column is not the test's")
            self.assertEqual(d["edited"], [], "9 and '9' are the same value")
            self.assertEqual([c["name"] for c in d["columns"] if c["unused"]], ["Search Term", "Security Code", "Size"],
                             "the suite reads none of them (Get Data); Order Number it writes")
            helpers.write(paths.output / "tests" / "t1.robot", "*** Test Cases ***\nT\n    ${s}=    Get Data    Search Term\n"
                                                               "    Type    ${s}\n    ${c}=    Data.Get Data    Security Code\n"
                                                               "    ${z}=    Read Size\n\n*** Keywords ***\nRead Size\n"
                                                               "    ${v}=    Get Data    Size\n    RETURN    ${v}\n")
            self.assertEqual([c["name"] for c in td.get("t1")["columns"] if c["unused"]], ["Order Number"],
                             "read in any form, Size too (through a suite keyword that wraps the read)")
            helpers.write(paths.output / "tests" / "t1.robot", "*** Test Cases ***\nT\n    Log    Get Data    Size\n")
            self.assertIn("Size", [c["name"] for c in td.get("t1")["columns"] if c["unused"]],
                          "the words Get Data in a Log argument are not a read")
            helpers.write(paths.output / "tests" / "t1.robot", "*** Test Cases ***\nT\n    ${v}=    Get Data    ${column}\n")
            self.assertFalse(any(c["unused"] for c in td.get("t1")["columns"]), "a column named by a variable: cannot tell")
            self.assertEqual(d["drift"]["cells"], [{"row": 1, "column": "Order Number", "json": "100", "excel": None}])
            helpers.write(paths.generated / "t1" / "data_review.json", {"decisions": [
                {"step": 4, "value": "Western Boots", "data": True}, {"step": 7, "value": "737", "data": True}]})
            decisions = PipelineFiles(paths, td.commands).test_data("t1")["decisions"]
            self.assertEqual([x["value"] for x in decisions], ["Western Boots", schema.MASK], "a decision quoting a secret")

    def test_save_rows_copy_delete_reset(self):
        with helpers.temp_repo() as paths:
            _, td = services(paths)
            sheet_data(paths)
            f = paths.output / "data" / "t1.json"
            version = td.get("t1")["version"]
            td.save_rows("t1", [{"from": 0, "cells": {"Search Term": "Work Boots", "Security Code": schema.MASK,
                                                      "Order Number": "1", "Size": "10"}},
                                {"from": 0, "cells": {"Environment": "UAT"}},
                                {"from": None, "cells": {"Identifier": "SECOND"}}], version)
            rows = read_json(f)["Data"]
            self.assertEqual([(r["Environment"], r["Identifier"]) for r in rows],
                             [("QA", "DEFAULT"), ("UAT", "DEFAULT"), ("QA", "SECOND")])
            self.assertEqual((rows[0]["Search Term"], rows[0]["Security Code"], rows[0]["Order Number"], rows[0]["Size"]),
                             ("Work Boots", "737", "100", 10), "a masked secret and the run's column are kept; a number stays one")
            self.assertEqual((rows[1]["Security Code"], rows[2]["Search Term"], rows[2]["Order Number"]), ("737", "", ""))
            d = td.get("t1")
            self.assertEqual(d["edited"], [[0, "Search Term"], [0, "Size"], [2, "Search Term"], [2, "Security Code"], [2, "Size"]])
            with self.assertRaises(StaleEdit):
                td.save_rows("t1", [{"from": 0, "cells": {}}], version)
            td.save_rows("t1", [{"from": 0, "cells": {"Search Term": None}}], d["version"])
            self.assertEqual(read_json(f)["Data"], [{**rows[0], "Search Term": "Western Boots"}], "rows left out are deleted")
            with self.assertRaises(ValueError):
                td.save_rows("t1", [{"from": 0, "cells": {"Nope": "x"}}])
            with self.assertRaises(ValueError):
                td.save_rows("t1", [{"from": 5, "cells": {}}])
            with self.assertRaises(ValueError):
                td.save_rows("t1", [])

    def test_sync_both_ways_and_the_format_the_run_reads(self):
        with helpers.temp_repo() as paths:
            _, td = services(paths)
            sheet_data(paths, excel=False)
            data = paths.output / "data"
            self.assertEqual(td.get("t1")["missing"], "excel")
            td.sync("t1", "excel")
            self.assertEqual(read_sheet(data / "t1.xlsx"), read_sheet(data / "t1.json"))
            self.assertIsNone(td.get("t1")["drift"])
            helpers.write(paths.output / "config.json", {"TEST_DATA_FORMAT": "excel"})
            d = td.get("t1")
            self.assertEqual((d["reads"], d["edits"]), ("excel", "excel"))
            td.save_rows("t1", [{"from": 0, "cells": {"Search Term": "Ropers"}}], d["version"])
            self.assertEqual(read_sheet(data / "t1.xlsx")[0]["Search Term"], "Ropers", "the run's format is edited")
            self.assertEqual(td.get("t1")["drift"]["cells"][0]["column"], "Search Term")
            td.sync("t1", "json")
            self.assertEqual(read_json(data / "t1.json")["Data"][0]["Search Term"], "Ropers")
            self.assertEqual(read_json(data / "t1.json")["Data"][0]["Size"], 9, "Excel numbers come back as numbers")
            with self.assertRaises(ValueError):
                td.sync("t1", "csv")

    def test_common_data_and_the_list(self):
        with helpers.temp_repo() as paths:
            _, td = services(paths)
            sheet_data(paths)
            c = td.get_common()
            td.save_common([{"from": 0, "cells": {}},
                             {"from": 0, "cells": {"Environment": "UAT", "App URL": "https://uat"}}], c["version"])
            rows = read_json(paths.output / "data" / "Common Test Data.json")["Data"]
            self.assertEqual([(r["Environment"], r["App URL"]) for r in rows], [("QA", "https://x"), ("UAT", "https://uat")])
            row = {r["name"]: r for r in td.overview()}["t1"]
            self.assertEqual((row["built"], row["rows"], row["plain_secrets"], row["outputs"], row["drift"]),
                             (True, 1, ["Security Code"], ["Order Number"], True))

    def test_one_secret_rule(self):
        for name in ("USER_PASSWORD", "Security Code", "cardNumber", "Gift Card Number", "Pin", "CVV", "client_secret"):
            self.assertTrue(schema.SECRET_KEY.search(name), name)
        for name in ("SHIPPING_METHOD", "Holder Name", "Expiry", "Passenger", "Click the Gift Card tile"):
            self.assertFalse(schema.SECRET_KEY.search(name), name)


class TestCaseListTests(unittest.TestCase):
    def test_overview_and_check_name_what_to_fix(self):
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            tc.create("pw", PASSWORD_CASE)
            rows = tc.overview([{"name": "t1"}, {"name": "pw"}, {"name": "gone"}])
            by = {r["name"]: r for r in rows}
            self.assertEqual((by["t1"]["problems"], by["t1"]["warnings"]), (["step 1 is empty"], []), "the fixture's step has no text")
            self.assertEqual(len(by["pw"]["warnings"]), 1, "a quoted value in a password step; the step without a value is fine")
            self.assertIn("step 2", by["pw"]["warnings"][0])
            self.assertEqual((by["gone"]["problems"], by["gone"]["warnings"]), ([], []))
            check = tc.check({"objective": "o", "steps": ["Type ||hunter2|| in the Password box", "The total",
                                                          "Type ||737|| in Security Code field", "Type ||Jane|| in Name"]})
            self.assertEqual([w.split(":")[0] for w in check["warnings"]], ["step 1", "step 3"])
            self.assertTrue(check["problems"], "warnings do not hide problems")
            self.assertEqual(len(tc.get("pw")["warnings"]), 1)


class CopyRenameTests(unittest.TestCase):
    def test_copy(self):
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            tc.copy("t1", "t1 copy")
            tests = paths.agent / "input" / "test_cases"
            self.assertEqual(read_json(tests / "t1 copy" / "test_case.json"), read_json(tests / "t1" / "test_case.json"))
            for bad in ("T1", "../x", "t1 copy"):
                with self.assertRaises(ValueError, msg=bad):
                    tc.copy("t1", bad)
            with self.assertRaises(KeyError):
                tc.copy("nope", "x")

    def test_rename_folder_with_versions_and_test_data(self):
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            tc.save("t1", CASE)                                               # one version
            edits = paths.data / "test_data"
            helpers.write(edits / "t1.json", {"values": {"a": "b"}})
            info = tc.rename("t1", "first")
            tests = paths.agent / "input" / "test_cases"
            self.assertEqual((info["from"], info["to"]), ("t1", "first"))
            self.assertFalse((tests / "t1").exists())
            self.assertEqual(tc.get("first")["objective"], CASE["objective"])
            self.assertEqual(len(tc.versions("first")), 1)
            self.assertEqual(tc.versions("t1"), [])
            self.assertTrue((edits / "first.json").exists() and not (edits / "t1.json").exists())
            tc.rename("first", "First")                                       # a change of case only
            self.assertIn("First", [t["name"] for t in tc.commands.test_cases()])

    def test_rename_a_file_among_several_and_conflicts(self):
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            shared = paths.agent / "input" / "test_cases" / "suite"
            for name in ("a", "b"):
                helpers.write(shared / f"{name}.json", CASE)
            tc.rename("a", "c")
            self.assertEqual(sorted(p.name for p in shared.iterdir()), ["b.json", "c.json"])
            for bad in ("b", "t1", "a/b", "c"):
                with self.assertRaises(ValueError, msg=bad):
                    tc.rename("c", bad)
            with self.assertRaises(KeyError):
                tc.rename("a", "d")


class ExportTests(unittest.TestCase):
    def test_export_reads_back_as_an_upload(self):
        with helpers.temp_repo() as paths:
            tc, _ = services(paths)
            tc.save("t1", CASE)
            second = dict(CASE, objective="Second", steps=["Open the application.", "Click on Sign In"], expected_results=["A", "B", "C"])
            tc.create("second", second)
            for kind in ("csv", "xlsx"):
                data, _ = tc.export(kind)
                tests = {t["name"]: t["test_case"] for t in tc.parse_upload(f"x.{kind}", base64.b64encode(data).decode())["tests"]}
                self.assertEqual(set(tests), {"t1", "second"}, kind)
                self.assertEqual(tests["second"]["steps"], second["steps"], kind)
                self.assertEqual(tests["second"]["expected_results"], ["A", "B", "C"], kind)
                self.assertEqual(tests["t1"]["objective"], CASE["objective"], kind)
            data, _ = tc.export("csv", {"second"})
            self.assertNotIn(b"Change the country", data)
            with self.assertRaises(ValueError):
                tc.export("csv", {"nothing"})


def demo_crawl(paths):
    """A one-page crawl of the demo application: a field, a button, screen-reader text and a paragraph."""
    page = paths.crawl_out / "demo" / "sign-in"
    helpers.write(page.parent / "run_summary.json", {"pages": 1})
    helpers.write(page / "states.json", [{"n": 1, "scan": "scans/1.scan.json"}])
    helpers.write(page / "crawl_report.json", {"page": "sign-in", "display_name": "Sign In page", "page_type": "account"})

    def el(key, role, name, tag):
        return {"key": key, "element": {"tag": tag, "role": role, "accessibleName": name,
                                         "rect": {"x": 0, "y": 0, "width": 80, "height": 30}}}
    helpers.write(page / "scans" / "1.scan.json", {"elements": [
        el("email", "textbox", "Email", "input"), el("go", "button", "Sign In", "button"),
        el("skip", "link", "Skip to content", "a"), el("para", None, "Welcome back", "p")]})
    helpers.write(page / "scans" / "1.visibility.json", {"elements": {"skip": {"class": "screen reader"}}})
    return page


class StepWordsTests(unittest.TestCase):
    def test_controls_of_the_latest_crawl(self):
        with helpers.temp_repo() as paths:
            with_pipeline_code(paths)
            cb = CommandBuilder(paths, AgentConfig(paths), Apps(paths), Settings(paths))
            sw = StepWords(paths, AppData(paths, Apps(paths), cb, Settings(paths)))
            self.assertEqual(sw.words("demo")["status"], "no_crawl")
            self.assertIn("Click", [a["word"] for a in sw.words(None)["actions"]])
            page = demo_crawl(paths)
            first = sw.words("demo")
            self.assertEqual((first["status"], first["controls"]), ("building", []))
            deadline = time.time() + 30
            while sw.words("demo")["status"] != "ready" and time.time() < deadline:
                time.sleep(0.1)
            w = sw.words("demo")
            self.assertEqual(w["status"], "ready")
            self.assertEqual(sorted((c["name"], c["role"], c["pages"]) for c in w["controls"]),
                             [("Email", "textbox", 1), ("Sign In", "button", 1)], "no hidden element, no plain text")
            self.assertEqual(w["pages"], [{"name": "Sign In page", "type": "account"}])
            # The page crawled again: the list is read again.
            time.sleep(0.05)
            helpers.write(page / "states.json", [{"n": 1, "scan": "scans/1.scan.json"}, {"n": 2, "scan": "scans/1.scan.json"}])
            self.assertEqual(sw.words("demo", wait=True)["status"], "ready")
            # NEW-198: only the page's report written again (its title), its states.json unchanged: read again.
            import os
            states = os.stat(page / "states.json")
            helpers.write(page / "crawl_report.json", {"page": "sign-in", "display_name": "Account page",
                                                       "page_type": "account"})
            os.utime(page / "states.json", ns=(states.st_atime_ns, states.st_mtime_ns))
            self.assertEqual(sw.words("demo", wait=True)["pages"], [{"name": "Account page", "type": "account"}])


class TestCaseRouteTests(unittest.TestCase):
    """The list, copy, rename and export routes of a running server."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        with_pipeline_code(cls.paths)
        helpers.write(cls.paths.ui / "index.html", "<!doctype html><title>t</title>")
        # a Robot framework chosen: test data is the project's framework's (NEW-160: none chosen reads no one's)
        cls.platform = helpers.choose_framework(Platform(cls.paths, start_threads=False))
        router = Router()
        register_routes(router, cls.platform)
        cls.server = make_server(router, cls.paths.ui, port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.platform.close()
        cls._repo.__exit__(None, None, None)

    def call(self, path, method="GET", body=None, raw=False):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", "X-Requested-With": "test"} if data else {"X-Requested-With": "test"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                content = resp.read()
                return resp.status, content if raw else json.loads(content)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())

    def test_test_data_routes(self):
        sheet_data(self.paths)
        status, d = self.call("/api/testdata/t1/values")
        self.assertEqual((status, d["format"]), (200, "sheet"))
        status, d2 = self.call("/api/testdata/t1/values", "PUT", {"rows": [{"from": 0, "cells": {"Search Term": "Ropers"}}],
                                                                   "version": d["version"]})
        self.assertEqual((status, d2["rows"][0]["Search Term"]), (200, "Ropers"))
        status, body = self.call("/api/testdata/t1/values", "PUT", {"rows": [{"from": 0, "cells": {}}], "version": d["version"]})
        self.assertEqual(status, 409, body)
        status, d3 = self.call("/api/testdata/t1/sync", "POST", {"to": "excel"})
        self.assertEqual((status, d3["drift"]), (200, None))
        self.assertEqual(self.call("/api/testdata/nope/sync", "POST", {"to": "excel"})[0], 404)
        status, rows = self.call("/api/testdata-list")
        self.assertIn("t1", [r["name"] for r in rows])
        status, c = self.call("/api/testdata-common")
        self.assertEqual(c["rows"][0]["App URL"], "https://x")
        status, c = self.call("/api/testdata-common", "PUT",
                              {"rows": [{"from": 0, "cells": {"App URL": "https://y"}}], "version": c["version"]})
        self.assertEqual((status, c["rows"][0]["App URL"]), (200, "https://y"))
        self.assertEqual(self.call("/api/testdata-common/sync", "POST", {"to": "json"})[0], 400, "no Excel copy to copy from")

    def test_list_copy_rename_export(self):
        status, body = self.call("/api/testcases")
        self.assertEqual(status, 200)
        self.assertEqual(body["errors"], [])
        t1 = next(t for t in body["tests"] if t["name"] == "t1")
        self.assertEqual((t1["problems"], t1["warnings"], t1["published"]), (["step 1 is empty"], [], None))

        status, body = self.call("/api/testcases/t1/copy", "POST", {"name": "t1b"})
        self.assertEqual((status, body["name"]), (200, "t1b"))
        self.assertEqual(self.call("/api/testcases/t1/copy", "POST", {"name": "t1b"})[0], 400)
        self.assertEqual(self.call("/api/testcases/nope/copy", "POST", {"name": "x"})[0], 404)
        self.platform.app_data.assign("t1b", "demo")
        status, body = self.call("/api/testcases/t1b/rename", "POST", {"name": "t1c"})
        self.assertEqual((status, body["to"]), (200, "t1c"))
        self.assertEqual(self.platform.app_data.owners().get("t1c"), "demo", "the application follows the name")
        self.assertEqual(self.call("/api/testcases/t1c/rename", "POST", {"name": "t1"})[0], 400)

        status, data = self.call("/api/testcases/export?format=csv&test=t1c", raw=True)
        self.assertEqual(status, 200)
        self.assertIn(b"t1c", data)
        self.assertNotIn(b"\r\nt1,", data)
        status, data = self.call("/api/testcases/export?format=csv&app=demo", raw=True)
        self.assertIn(b"t1c", data)
        self.assertEqual(self.call("/api/testcases/words?app=demo")[1]["status"], "no_crawl")
