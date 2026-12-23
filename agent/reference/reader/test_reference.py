"""
Offline tests of the reference reader and index (no model calls).

    python -m unittest discover -s agent\\reference\\reader -p "test_*.py"
"""

import csv
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

import constructor_agent as constructor
import reference_apps as apps
import reference_index as index
import reference_pages as pages
import reference_reader as reader


class SplitNumbered(unittest.TestCase):

    def test_numbered_lines(self):
        self.assertEqual(
            reader.split_numbered("1. Open the site\n2) Click Login\nStep 3: Verify"),
            ["Open the site", "Click Login", "Verify"],
        )

    def test_continuation_line(self):
        self.assertEqual(
            reader.split_numbered("1. Open the site\n   with a fresh session\n2. Click Login"),
            ["Open the site with a fresh session", "Click Login"],
        )

    def test_inline_numbers(self):
        self.assertEqual(
            reader.split_numbered("1. Open the site 2. Click Login"),
            ["Open the site", "Click Login"],
        )

    def test_plain_lines(self):
        self.assertEqual(reader.split_numbered("Open\n\nClick"), ["Open", "Click"])

    def test_number_inside_text_is_not_a_step(self):
        self.assertEqual(reader.split_numbered("Select size 8 and click Add"),
                         ["Select size 8 and click Add"])


class Headers(unittest.TestCase):

    def test_header_below_title_block(self):
        rows = [("Suite",), ("Owner",), ("TC ID", "Test Case Name", "Steps", "Expected Result")]
        found = reader.find_header(rows, {})
        self.assertEqual(found[0], 2)
        self.assertEqual(set(found[1].values()), {"id", "title", "steps", "expected"})

    def test_step_number_column(self):
        rows = [("TC ID", "Step", "Step Description", "Expected Result")]
        columns = reader.find_header(rows, {})[1]
        self.assertEqual(columns, {0: "id", 2: "steps", 3: "expected", 1: "step_no"})

    def test_mapping_override(self):
        rows = [("Ref", "What to do", "Outcome")]
        overrides = {"What to do": "steps", "Outcome": "expected"}
        self.assertEqual(reader.find_header(rows, overrides)[1], {1: "steps", 2: "expected"})

    def test_no_header(self):
        self.assertIsNone(reader.find_header([("Notes",), ("reviewed",)], {}))


class ReadFiles(unittest.TestCase):

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def test_step_rows_with_merged_ids(self):
        book = Workbook()
        sheet = book.active
        sheet.append(["TC ID", "Title", "Step", "Step Description", "Test Data", "Expected Result"])
        sheet.append(["T1", "Login", 1, "Enter the email", "a@b.c", ""])
        sheet.append([None, None, 2, "Click Sign In", "", "Account page"])
        sheet.append(["T2", "Search", 1, "Search for boots", "boots", "Results listed"])
        sheet.merge_cells("A2:A3")
        path = self.folder / "book.xlsx"
        book.save(path)

        records, reports = reader.read_file(path, self.folder, {})

        self.assertEqual([r["source_id"] for r in records], ["T1", "T2"])
        self.assertEqual(records[0]["source"]["rows"], [2, 3])
        self.assertEqual(
            [(s["text"], s["data"], s["expected"]) for s in records[0]["steps"]],
            [("Enter the email", "a@b.c", ""), ("Click Sign In", "", "Account page")],
        )
        self.assertEqual(reports[0]["tests"], 2)

    def test_one_row_per_test_pairs_expected(self):
        path = self.folder / "cases.csv"

        with open(path, "w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(["Summary", "Steps", "Expected Results"])
            writer.writerow(["Sort", "1. Open\n2. Sort", "1. Shown\n2. Sorted"])
            writer.writerow(["Sign up", "1. Open\n2. Submit", "Error shown"])

        records, _ = reader.read_file(path, self.folder, {})

        self.assertEqual([s["expected"] for s in records[0]["steps"]], ["Shown", "Sorted"])
        # Counts differ: an overall expected result.
        self.assertEqual(records[1]["expected"], ["Error shown"])
        self.assertEqual([s["expected"] for s in records[1]["steps"]], ["", ""])

    def test_test_management_export(self):
        # One row per step, key and name on the first row only; a test
        # with a plain-text script instead of step rows.
        path = self.folder / "export.csv"

        with open(path, "w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(["Key", "Name", "Test Script (Step-by-Step) - Step",
                             "Test Script (Step-by-Step) - Test Data",
                             "Test Script (Step-by-Step) - Expected Result",
                             "Test Script (Plain Text)"])
            writer.writerow(["PRJ-T1", "Login", "Open the login page", "", "Page shown", ""])
            writer.writerow(["", "", "Enter the email", "a@b.c", "", ""])
            writer.writerow(["PRJ-T2", "Search", "", "", "", "1. Search for boots\n2. Open a result"])
            writer.writerow(["PRJ-T3", "Title only", "", "", "", ""])

        records, reports = reader.read_file(path, self.folder, {})

        self.assertEqual(reports[0]["columns"]["Key"], "id")
        self.assertEqual([r["source_id"] for r in records], ["PRJ-T1", "PRJ-T2", "PRJ-T3"])
        self.assertEqual(
            [(s["text"], s["data"], s["expected"]) for s in records[0]["steps"]],
            [("Open the login page", "", "Page shown"), ("Enter the email", "a@b.c", "")],
        )
        self.assertEqual([s["text"] for s in records[1]["steps"]], ["Search for boots", "Open a result"])
        self.assertIn("no_steps", records[2]["flags"])

    def test_workbook_is_not_changed(self):
        path = self.folder / "cases.csv"
        path.write_text("Summary,Steps\nSort,1. Open\n", encoding="utf-8")
        before = path.read_bytes()
        reader.read_file(path, self.folder, {})
        self.assertEqual(path.read_bytes(), before)


def record(record_id, text):
    return {
        "id": record_id,
        "text": text,
        "text_hash": hashlib.sha256(reader.normalize_text(text).encode()).hexdigest(),
        "duplicate_of": None,
    }


class Duplicates(unittest.TestCase):

    def test_exact_and_near(self):
        records = [
            record("a", "Open the login page. Enter the email. Click Sign In. Account shown."),
            record("b", "open the LOGIN page.  Enter the email. Click Sign In. Account shown."),
            record("c", "Open the login page. Enter the email address. Click Sign In. Account shown."),
            record("d", "Search for boots. Results are listed."),
        ]

        exact, near = reader.mark_duplicates(records)

        self.assertEqual((exact, near), (1, 1))
        self.assertEqual([r["duplicate_of"] for r in records], [None, "a", "a", None])

    def test_opposite_outcome_is_not_a_duplicate(self):
        records = [
            record("a", "Open the order details page. Verify the Buy Again button is displayed for the product."),
            record("b", "Open the order details page. Verify the Buy Again button is not displayed for the product."),
            record("c", "Open the order details page. Verify the Buy Again button isn't displayed for the product."),
        ]

        reader.mark_duplicates(records)

        # Neither negated test is a duplicate of the positive one.
        self.assertEqual([r["duplicate_of"] for r in records], [None, None, None])


class Ranking(unittest.TestCase):

    def records(self):
        def test(record_id, title, steps):
            return {"id": record_id, "title": title, "description": "", "expected": [],
                    "steps": [{"text": s, "expected": ""} for s in steps],
                    "source": {"file": "f", "sheet": "s", "rows": [1, 1]}}

        return [
            test("r1", "Login", ["Enter the email", "Click Sign In"]),
            test("r2", "Change country", ["Open the country selector", "Choose INDIA/INR"]),
            test("r3", "Sort", ["Open the sort dropdown"]),
        ]

    def test_keywords_only(self):
        found = index.ReferenceIndex(self.records()).search("country selector INR", k=2)
        self.assertEqual(found[0]["id"], "r2")
        self.assertEqual(found[0]["matched_words"], ["country", "inr", "selector"])
        self.assertIsNone(found[0]["cosine"])

    def test_meaning_ranks_without_shared_words(self):
        # Vectors stand in for embeddings: the query is closest to r3.
        vectors = [[1.0, 0.0], [0.0, 1.0], [0.6, 0.8]]
        search = index.ReferenceIndex(self.records(), vectors)
        found = search.search("order the list", k=1, query_vector=[0.6, 0.8])
        self.assertEqual(found[0]["id"], "r3")


class PageQueries(unittest.TestCase):

    def test_sections_and_kinds(self):
        elements = [
            {"tag": "button", "role": "button", "accessible_name": "Close", "section": {"label": "Popup"}},
            {"tag": "a", "role": "link", "text": "Save & Continue", "section": {"label": "Popup"}},
            {"tag": "a", "role": "link", "text": "Save & Continue", "section": {"label": "Popup"}},
            {"tag": "span", "role": "button", "accessible_name": ""},
            {"tag": "h2", "role": "heading", "text": "Best Sellers", "section": {"role": "main"}},
        ]
        queries = index.page_queries({"title": "Home"}, elements)
        self.assertEqual(queries, [
            ("Popup", "Home - Popup: Close button; Save & Continue link"),
            ("main", "Home - main: Best Sellers heading"),
        ])


class Pages(unittest.TestCase):

    def names(self, text):
        return [(name, kind) for _, name, kind in pages.mentions(text)]

    def test_mentions(self):
        self.assertEqual(self.names("Open the Dev storefront as a guest"), [("landing", "strong")])
        self.assertEqual(self.names("Login to Example.com on the desktop"), [("landing", "strong")])
        self.assertIn(("cart", "strong"), self.names("Proceed to the cart page"))
        self.assertIn(("pdp", "abbreviation"), self.names("Navigate to any PDP"))
        self.assertIn(("help center", "strong"), self.names("Go to https://shop.example.org/help-center"))
        self.assertIn(("checkout", "weak"), self.names("Proceed to check out and enter the address"))
        self.assertIn(("order detail", "strong"), self.names("Order Details page is opened"))

    def test_not_pages(self):
        # A quoted object names a control; a missing space is no address.
        self.assertEqual(self.names("Proceed to 'Reviews & Questions'"), [])
        self.assertNotIn("landing", [n for n, _ in self.names("Open Mini Cart.Verify the total")])

    def test_segments_and_main_page(self):
        def step(n, text, expected=""):
            return {"n": n, "text": text, "expected": expected, "data": ""}

        record = {"title": "t", "steps": [
            step(1, "Set the window width"),
            step(2, "Open the storefront"),
            step(3, "Add a product to the bag and proceed to checkout", "Checkout page is opened"),
            step(4, "Enter the address"),
            step(5, "Verify the summary"),
        ]}
        segments = pages.page_segments(record, {"checkout"})

        self.assertEqual(segments, [
            {"page": None, "steps": [1]},
            {"page": "landing", "steps": [2]},
            {"page": "checkout", "steps": [3, 4, 5]},
        ])
        self.assertEqual(pages.main_page(segments), "checkout")
        # Without the expected result only the weak "proceed to checkout"
        # names the page: ignored unless tests write it as a page name.
        record["steps"][2]["expected"] = ""
        self.assertEqual(pages.page_segments(record, set())[-1]["page"], "landing")
        self.assertEqual(pages.page_segments(record, {"checkout"})[-1]["page"], "checkout")

    def test_scan_names(self):
        info = {"title": "Help Center | Example", "url": "https://www.example.com/help-center", "page": "x"}
        self.assertEqual(pages.names_by_name(info, ["help center", "example", "cart"]), ["help center"])
        self.assertEqual(pages.names_by_name({"title": "Shop", "url": "https://example.com/"}, []), ["landing"])
        # Initials need MIN_INITIALS letters.
        boots = {"title": "Boots | Example", "url": "https://example.com/mens-boots"}
        self.assertEqual(pages.names_by_name(boots, ["bm"]), [])
        returns = {"title": "Return Merchandise Authorization", "url": "https://example.com/r"}
        self.assertEqual(pages.names_by_name(returns, ["rma"]), ["rma"])

    def test_content_profiles(self):
        def test(page, words):
            return {"steps": [{"n": 1, "text": words, "expected": ""}],
                    "pages": [{"page": page, "steps": [1]}], "duplicate_of": None}

        records = (
            [test("pdp", "select the size and color then add to bag")] * pages.MIN_PROFILE_TESTS
            + [test("plp", "apply a filter and sort the product grid")] * pages.MIN_PROFILE_TESTS
        )
        profiles = pages.PageProfiles(records)
        elements = [
            {"text": "Size", "section": {"role": "main"}},
            {"text": "Color", "section": {"role": "main"}},
            {"text": "Add to Bag", "section": {"role": "main"}},
            # Site chrome is ignored.
            {"text": "Filter Sort Grid", "section": {"role": "navigation"}},
        ]
        result = pages.scan_page_names({"title": "Cruiser | Example", "url": "https://example.com/p1.html"},
                                       elements, ["pdp", "plp"], profiles)
        self.assertEqual(result["pages"], ["pdp"])


class Applications(unittest.TestCase):

    def test_candidates(self):
        def test(record_id, title, steps):
            return {"id": record_id, "title": title, "duplicate_of": None,
                    "steps": [{"n": i + 1, "text": s, "expected": ""} for i, s in enumerate(steps)]}

        records = [
            test("t1", "[ST - Orders] Return", ["Log in to Backoffice", "Click 'Save Order'", "Go back to ERP"]),
            test("t2", "[ST - Orders] Refund", ["Open Backoffice and find the order", "Verify in ERP"]),
        ]
        names = {c["name"]: c["tests"] for c in apps.find_candidates(records, min_tests=2)}
        # Quoted labels are controls, not candidates.
        self.assertEqual(names, {"ST": 2, "Backoffice": 2, "ERP": 2})

    def test_grouping(self):
        def candidate(name):
            return {"name": name, "tests": 5, "examples": []}

        candidates = [candidate(n) for n in ("BO", "Back Office", "Cart", "Mail Hub")]
        answers = [
            {"name": "BO", "kind": "application", "application": "BO"},
            {"name": "Back Office", "kind": "application", "application": "Back Office"},
            {"name": "Cart", "kind": "page or screen", "application": "-"},
            {"name": "Ledger", "kind": "application", "application": "Ledger"},
        ]
        applications, not_applications, unsorted, invented = apps.group(candidates, answers)

        # The abbreviation joins the application it spells.
        self.assertEqual(applications["Back Office"]["keywords"], ["BO", "Back Office"])
        self.assertEqual(not_applications, ["Cart"])
        self.assertEqual(unsorted, ["Mail Hub"])
        self.assertEqual(invented, ["Ledger"])

    def test_config(self):
        folder = Path(tempfile.mkdtemp())
        path = folder / "applications.json"

        # No list yet: empty; the template is written once and never overwritten.
        self.assertEqual(apps.load_config(path), ({}, []))
        self.assertTrue(apps.ensure_config(path))
        self.assertFalse(apps.ensure_config(path))
        self.assertEqual(apps.load_config(path), ({}, []))

        path.write_text(json.dumps({"applications": {
            "Back Office": {"keywords": ["BO", "Back Office", "Merchant Tools"]},
            "Mail": ["Mail Hub", "BO"],
        }}), encoding="utf-8")
        config, problems = apps.load_config(path)

        # The application's own name is a keyword; a keyword in two applications is reported.
        self.assertEqual(config["Back Office"], ["Back Office", "BO", "Merchant Tools"])
        self.assertEqual(config["Mail"], ["Mail", "Mail Hub", "BO"])
        self.assertEqual(len(problems), 1)
        self.assertIn('"BO"', problems[0])
        self.assertEqual(apps.keyword_owner(config)["bo"], "Back Office")

        path.write_text(json.dumps({"applications": {"X": {"keywords": "BO"}}}), encoding="utf-8")
        with self.assertRaises(ValueError):
            apps.load_config(path)

        path.write_text("{ not json", encoding="utf-8")
        with self.assertRaises(ValueError):
            apps.load_config(path)

    def test_keyword_regex(self):
        # Acronyms match in capitals only; other keywords ignore case; whole words only.
        self.assertTrue(apps.keyword_regex("US").search("Verify on US site"))
        self.assertFalse(apps.keyword_regex("US").search("let us see"))
        self.assertTrue(apps.keyword_regex("Back Office").search("open the back office"))
        self.assertFalse(apps.keyword_regex("ERP").search("ERPX"))
        self.assertTrue(apps.keyword_regex("shop.example.com").search("Go to shop.example.com/cart"))

    def test_check(self):
        folder = Path(tempfile.mkdtemp())
        config = folder / "applications.json"
        tests = folder / "tests.jsonl"
        config.write_text(json.dumps({"applications": {
            "Back Office": {"keywords": ["BO"]}, "ERP": {"keywords": ["SAP"]}}}), encoding="utf-8")

        def test(record_id, steps, duplicate_of=None):
            return {"id": record_id, "title": "t", "duplicate_of": duplicate_of,
                    "steps": [{"n": i + 1, "text": s, "expected": ""} for i, s in enumerate(steps)]}

        records = [
            test("a", ["Log in to BO", "Check the order in SAP"]),
            test("b", ["Open BO"]),
            test("c", ["Open the site"]),
            test("d", ["Open BO"], duplicate_of="b"),
        ]
        tests.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")

        result = apps.check(tests, config)

        # Duplicates are not counted; "a" works in two applications.
        self.assertEqual(result["applications"], {"Back Office": 2, "ERP": 1})
        self.assertEqual((result["none"], result["end_to_end"]), (1, 1))

    def test_summary(self):
        info = {"made": "now", "tests_file": "t.jsonl", "tests": 10, "min_tests": 5,
                "config": "applications.json", "listed": True, "used_model": True}
        row = dict(tests=7, examples=["Go to A|B"], code_kind=None, code_reason="",
                   model_kind="page or screen", model_application=None)
        rows = [
            dict(row, name="Hub", model_kind="control or section"),
            dict(row, name="AUK", code_kind="site", code_reason="followed by a site word in 16% of uses"),
            dict(row, name="Cart", code_kind="page", code_reason="written as '<name> page' in 9 tests"),
            dict(row, name="Lost", model_kind=None),
        ]
        suggested = {"Back Office": {"keywords": ["BO"], "evidence": {"BO": {"tests": 3, "examples": ["Open BO"]}}}}

        text = apps.summary_text(info, rows, suggested)

        self.assertIn("### Back Office", text)
        self.assertIn('"keywords": [\n            "BO"', text)       # copy-ready JSON
        self.assertIn("| AUK | 7 | followed by a site word in 16% of uses |", text)
        self.assertIn("| Hub | 7 | control or section | Go to A/B |", text)   # "|" escaped
        self.assertIn("| Lost | 7 | Go to A/B |", text)
        self.assertIn("(names already in your list are left out)", text)

    def test_settled_kinds(self):
        self.assertEqual(apps.settled_kind({"site_share": 0.2, "page_tests": 0})[0], "site, country or language")
        self.assertEqual(apps.settled_kind({"site_share": 0.0, "page_tests": 9})[0], "page or screen")
        self.assertIsNone(apps.settled_kind({"site_share": 0.01, "page_tests": 2}))


class Constructor(unittest.TestCase):

    def setUp(self):
        self.info = {"title": "Help | Example", "url": "https://shop.example.com/help", "page": "help"}
        self.elements = constructor.page_elements([
            {"key": "k1", "tag": "a", "role": "link", "text": "Live Chat", "section": {"label": "Contact"}},
            {"key": "k2", "tag": "input", "role": "textbox", "placeholder": "Email", "section": {"role": "main"}},
            {"key": "k3", "tag": "h1", "role": "heading", "text": "Help Center", "section": {"role": "main"}},
            {"key": "k4", "tag": "h2", "role": "heading", "text": "Help Center", "section": {"role": "main"}},
        ])
        self.page_text = " ".join(e["label"] for e in self.elements)
        self.record = {"id": "r1", "source_id": "T-1", "title": "[Help] Verify live chat", "source": {},
                       "steps": [
                           {"n": 1, "text": "Open the storefront", "data": "", "expected": "Opened"},
                           {"n": 2, "text": "Log in", "data": "jane@example.com", "expected": ""},
                           {"n": 3, "text": "Enter the email in the Email field", "data": "jane@example.com",
                            "expected": ""},
                           {"n": 4, "text": "Click Live Chat", "data": "", "expected": "Chat window opens"},
                           {"n": 5, "text": "Verify the Help Center heading", "data": "", "expected": ""},
                           {"n": 6, "text": "Repeat on the UK site", "data": "", "expected": ""},
                       ]}

    def answer(self, step, decision="use", action="Click", element="none", value=""):
        return {"step": step, "decision": decision, "action": action, "element": element, "value": value}

    def test_page_elements_once(self):
        # The same (label, kind) is offered once.
        self.assertEqual([e["label"] for e in self.elements], ["Live Chat", "Email", "Help Center"])

    def test_construct(self):
        ids = {e["label"]: f"e{i + 1}" for i, e in enumerate(constructor.offered_elements(self.record, self.elements))}

        def ask(prompt, schema, steps, model):
            # The schema allows only the offered ids and the reference steps.
            self.assertEqual(schema["properties"]["steps"]["items"]["properties"]["step"]["enum"], [1, 2, 3, 4, 5, 6])
            self.assertIn('"Live Chat"', prompt)
            return [
                self.answer(1, action="Open"),
                self.answer(2, decision="skip: other page"),
                self.answer(3, action="Enter", element=ids["Email"], value="jane@example.com"),
                self.answer(4, action="Click", element=ids["Live Chat"]),
                self.answer(5, action="Verify", element=ids["Help Center"], value="Help Centre"),
                self.answer(6, decision="skip: not needed"),
            ]

        result = constructor.construct(self.record, self.elements, self.info, self.page_text, ask=ask)
        steps = result["test_case"]["steps"]

        self.assertEqual(result["status"], "written")
        self.assertEqual([s["description"] for s in steps], [
            "Open the application.",
            'Enter "<EMAIL>" in the Email field.',          # a login is never copied
            'Click the "Live Chat" link.',
            "Verify that the Help Center heading is displayed.",   # made-up value -> displayed
        ])
        self.assertEqual(steps[2]["element"], "k1")
        self.assertEqual(steps[3]["expected_source"], "observed")
        self.assertTrue(result["test_case"]["generated"]["needs_data"])
        self.assertEqual(result["test_case"]["name"], "Verify live chat")
        self.assertIn("URL: https://shop.example.com/help", result["test_case"]["objective"])

    def test_checked_by_code(self):
        ids = {e["label"]: f"e{i + 1}" for i, e in enumerate(constructor.offered_elements(self.record, self.elements))}
        offered = constructor.offered_elements(self.record, self.elements)
        answers = [
            self.answer(3, action="Enter", element=ids["Live Chat"], value="jane@example.com"),  # a link: no typing
            self.answer(4, action="Enter", element=ids["Email"], value="john@other.com"),        # value not in step 4
            self.answer(4, action="Click", element="none"),                                      # no element
            self.answer(5, action="Verify", value="Opened"),                                     # step 1's value
        ]
        steps, decisions = constructor.build_steps(self.record, offered, answers, self.page_text)

        self.assertEqual(steps, [])
        self.assertEqual([d["result"].split(":")[0] for d in decisions], ["dropped"] * 4)

    def test_not_applicable(self):
        def ask(prompt, schema, steps, model):
            return [self.answer(n, decision="skip: other page") for n in range(1, 7)]

        result = constructor.construct(self.record, self.elements, self.info, self.page_text, ask=ask)
        self.assertEqual(result["status"], "not applicable")

        def only_clicks(prompt, schema, steps, model):
            return [self.answer(4, action="Click", element="e1")]

        result = constructor.construct(self.record, self.elements, self.info, self.page_text, ask=only_clicks)
        self.assertEqual((result["status"], result["reason"]), ("not applicable", "no check (Verify / Wait) on this page"))


if __name__ == "__main__":
    unittest.main()


class TitleNamesAnotherPage(unittest.TestCase):

    def test_a_title_about_another_page_is_left_out(self):
        names = {"plp", "pdp", "checkout", "my bag"}
        self.assertTrue(index.about_another_page("[AI - PLP: Category Filter] Verify the title", names, {"landing"}))
        self.assertFalse(index.about_another_page("[AI - PDP & PLP breadcrumbs] Verify", names, {"pdp"}))   # names this page too
        self.assertFalse(index.about_another_page("Verify the hero image links", names, {"landing"}))     # names no page
        self.assertFalse(index.about_another_page("Verify the PLPs load", names, {"landing"}))            # 'PLPs' is not 'plp'
