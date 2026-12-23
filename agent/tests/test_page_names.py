"""
Tests of page names (page_names.py): a crawl's page folders named after
their titles once the crawl ends, every reference following, and the
page types named by the model (a stand-in here: no Ollama needed).

    python -m unittest discover -s agent\\tests -p "test_page_names.py"
"""

import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import page_names  # noqa: E402
from crawl_store import CrawlStore  # noqa: E402


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def page(root, folder, url, title, page_type=None, journey=None, states=None, label=None):
    """A crawled page folder as the crawler writes it (one scan per state)."""

    label = label or f"shop_{folder}"
    states = states or [{"url": url, "title": title}]
    write(root / folder / "states.json", [{"n": n, "scan": f"scans/{n}.scan.json", **s} for n, s in enumerate(states, 1)])
    for n, state in enumerate(states, 1):
        write(root / folder / "scans" / f"{n}.scan.json", {"meta": {"page": label, "url": state["url"]}, "elements": []})
    report = {"page": folder, "label": label, "entry_url": url, "finished": True, "page_type": page_type,
              "states": len(states)}
    if journey:
        report["journey"] = journey
    write(root / folder / "crawl_report.json", report)
    return {"url": url, "name": folder, "folder": folder, "status": "crawled", "page_type": page_type}


def shop(root):
    """A small crawl: titles end in '| Shop'; two order pages show the home page's title."""

    entries = [
        page(root, "home", "https://shop.test/", "Welcome | Shop", "shop_home"),
        page(root, "on_store_en_checkout-begin", "https://shop.test/on/store/en/Checkout-Begin",
             "Secure Checkout | Shop", "shop_on_store_en_checkout-begin"),
        page(root, "guide_m_foo-html", "https://shop.test/guide_m_foo.html", "Setup Guide | Shop", "shop_guide_m_foo-html"),
        page(root, "note_m_acc-html", "https://shop.test/note_m_acc.html", "User's Note | Shop", "shop_guide_m_foo-html"),
        page(root, "order-status", "https://shop.test/order-status", "Welcome | Shop", "shop_home"),
        page(root, "track", "https://shop.test/track", "Welcome | Shop", "shop_home"),
        page(root, "home-popups", "https://shop.test/", "Welcome | Shop", "shop_home"),
        page(root, "buy_plan_my_cart", "https://shop.test/cart", "My Bag | Shop", None,
             journey={"name": "shop_buy_plan", "checkpoint": "my_cart"}),
        # A flow: its steps start on the home page, then reach the checkout.
        page(root, "on_store_en_checkout-begin-flow", "https://shop.test/on/store/en/Checkout-Begin",
             "Welcome | Shop", "shop_on_store_en_checkout-begin",
             states=[{"url": "https://shop.test/", "title": "Welcome | Shop"},
                     {"url": "https://shop.test/on/store/en/Checkout-Begin", "title": "Payment | Shop"}]),
    ]
    write(root / "site.json", entries + [{"url": "https://shop.test/x", "name": None, "status": "skipped"}])
    write(root / "page_types.json", {
        "shop_home": {"name": "Home", "example": "https://shop.test/"},
        "shop_on_store_en_checkout-begin": {"name": "Checkout Begin", "example": "https://shop.test/on/store/en/Checkout-Begin"},
        "shop_guide_m_foo-html": {"name": "Product Detail", "example": "https://shop.test/guide_m_foo.html"},   # a person's
    })
    write(root / "coverage.json", {"pages_complete": [{"page": "track", "folder": "track"}]})
    write(root / "run_summary.json", {"page_types": [{"type": "shop_home", "full": [{"page": "shop_track"}]}]})
    (root.parent / f"{root.name}.history" / "track" / "20261001-000000-01").mkdir(parents=True)
    return entries


class TestNoRecordIdsInNames(unittest.TestCase):
    """NEW-91 / NEW-92 / NEW-99: a record's ID, its letters, a number or a letter suffix never name a page or a type."""

    UUID = "ede95f55-c0d8-5171-ae8a-a5394628e6aa"
    OTHER = "a9aa4bde-1e3b-4bd2-9f61-0c2b7d3e5a77"

    def test_what_is_a_record_id(self):
        for part in (self.UUID, "ede95f55c0d85171ae8aa5394628e6aa", "5f3a9c1d2e", "123456", "9f3a2b7c.html", "CORE0000000011"):
            self.assertTrue(page_names.is_record_id(part), part)
        for part in ("orders", "open", "2024", "deadbeef", "checkout-begin", "cafe", "v2"):
            self.assertFalse(page_names.is_record_id(part), part)

    def test_an_id_in_the_address_names_nothing(self):
        self.assertEqual(page_names.url_name(f"https://shop.test/orders/{self.UUID}"), "Orders")
        self.assertEqual(page_names.url_name(f"https://shop.test/customers/{self.UUID}/history"), "History")
        self.assertEqual(page_names.url_name(f"https://shop.test/{self.UUID}"), "Home")
        self.assertEqual(page_names.path_segments(f"https://shop.test/a/{self.UUID}/b/123456"), ["a", "b"])
        hints = page_names.clash_hints(f"https://shop.test/orders/{self.UUID}?ref={self.OTHER}&view=full#/x/123456")
        self.assertFalse([h for h in hints if self.UUID[:8] in h.lower() or self.OTHER[:8] in h.lower()])
        import crawl_scans
        self.assertEqual(crawl_scans.url_type_name(f"https://shop.test/orders/{self.UUID}"), "Orders")
        self.assertEqual(crawl_scans.code_type_name(f"shop_orders_{self.UUID}", "shop_"), "Orders")

    def test_letters_of_an_id_and_a_letter_suffix_are_left_out_of_a_name(self):
        self.assertEqual(page_names.without_numbers("Ede95f55 Order"), "Order")
        self.assertEqual(page_names.without_numbers(f"Order {self.UUID}"), "Order")
        self.assertEqual(page_names.without_numbers("Transaction Details A"), "Transaction Details")
        self.assertEqual(page_names.without_numbers("Transaction Details (2)"), "Transaction Details")
        self.assertEqual(page_names.without_numbers("Basic ••••1234"), "Basic")
        self.assertEqual(page_names.without_numbers("A"), "A", "a name of one letter has nothing else to be")

    def test_an_id_with_its_digits_stripped_never_names_a_page(self):
        # NEW-201: pages named 'a-aa-bde-e-bd-f' / 'Ede f C d Ae a A e aa' - a UUID with its digits taken out.
        stripped = "ede-f-c-d-ae-a-a-e-aa"
        self.assertTrue(page_names.is_record_id(stripped))
        self.assertTrue(page_names.is_record_id("a-aa-bde-e-bd-f"))
        for word in ("bad-deed", "cafe", "a", "add-a-bed", "fade-face-bead"):
            self.assertFalse(page_names.is_record_id(word), word)
        self.assertEqual(page_names.url_name(f"https://shop.test/accounts/{stripped}"), "Accounts")
        self.assertEqual(page_names.url_folder_name(f"https://shop.test/accounts/{stripped}"), "accounts")
        self.assertEqual(page_names.without_numbers("Ede f C d Ae a A e aa"), "")
        self.assertEqual(page_names.without_numbers("Accounts C d Ae a b"), "Accounts")
        self.assertEqual(page_names.without_numbers("Accounts C d Ae"), "Accounts C d Ae", "three short words: no id (NEW-219)")
        self.assertEqual(page_names.without_numbers("Add A Bed"), "Add A Bed", "a real name of hex letters stays")
        import crawl_scans
        self.assertEqual(crawl_scans.code_type_name(f"shop_{stripped}", "shop_"), f"shop_{stripped}",
                         "no words: the caller names it from its URL")
        self.assertEqual(page_names.checked_page_name("A aa Bde e bd f")[0], None)
        self.assertEqual(page_names.checked_type_name("Ede f C d Ae")[0], None)
        import recording_reader
        self.assertEqual(recording_reader.page_name((f"/accounts/{self.UUID}", "")), "accounts")

    def test_a_name_remembered_from_an_ids_letters_is_made_again(self):
        # An earlier crawl named the page from its ID's letters: the name is not kept (its URL path names it).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            write(root / "site.json", [page(root, "accounts_x", f"https://shop.test/accounts/{self.UUID}", "")])
            write(root / "page_names.json", {"affixes": {}, "app": "", "pages": {"ede-f-c-d-ae-a-a-e-aa": {
                "name": "Ede f C d Ae a A e aa", "crawl_name": "old", "by": "code",
                "identity": {"route": f"/accounts/{self.UUID}", "title": "", "page_type": "", "variant": ""}}}})
            plan = page_names.plan_names(root)
            self.assertEqual([(p["name"], p["folder"]) for p in plan["pages"]], [("Accounts", "accounts")])

    def test_a_clash_never_gets_a_letter(self):
        taken = {"Transaction Details", "Transaction Details Other", "Transaction Details Alternate"}
        with self.assertRaises(page_names.NameClash) as joined:     # never 'A' / 'B', never 'Second' (NEW-324)
            page_names.distinct("Transaction Details", lambda n: n in taken, hints=[])
        self.assertEqual((joined.exception.base, joined.exception.words), ("Transaction Details", []))
        self.assertEqual(page_names.without_numbers("Transaction Details B"), "Transaction Details")
        self.assertEqual(page_names.distinct("Customers", lambda n: n == "Customers", hints=["Q"]), "Customers Other")

    def test_pages_of_records_are_named_from_their_titles_not_their_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            write(root / "site.json", [
                page(root, "orders", "https://shop.test/orders", "Orders | Shop"),
                page(root, "ord_a", f"https://shop.test/orders/{self.UUID}", "Order Overview | Shop"),
                page(root, "ord_b", f"https://shop.test/orders/{self.OTHER}", "Order Overview | Shop"),
                page(root, "cust", f"https://shop.test/customers/{self.UUID}", "Welcome | Shop"),
                page(root, "cust2", f"https://shop.test/customers/{self.OTHER}", "Welcome | Shop"),
                page(root, "cust3", "https://shop.test/customers/new", "Welcome | Shop")])
            plan = page_names.plan_names(root)
            names = {p["old"]: p["name"] for p in plan["pages"]}
            folders = {p["old"]: p["folder"] for p in plan["pages"]}
            self.assertEqual(names["ord_a"], "Order Overview")
            self.assertEqual(names["cust"], "Customers")
            for folder, name in {**names, **{f: n for f, n in folders.items()}}.items():
                self.assertNotRegex(name.lower(), r"ede|a9aa|[0-9]", name)
            self.assertEqual(len(set(folders.values())), len(folders))
            self.assertTrue(all(not re.search(r"(^|-)[a-z]$", f) for f in folders.values()), folders)

    def test_a_model_name_with_id_letters_or_a_letter_suffix_is_cleaned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            write(root / "site.json", [page(root, "a", f"https://shop.test/orders/{self.UUID}", "Welcome | Shop")])
            plan = page_names.plan_names(root, names={"a": f"Order Ede95f55 Details A"})
            self.assertEqual(plan["pages"][0]["name"], "Order Details")

    def test_the_same_page_with_another_parameter_joins_its_page(self):
        # NEW-91: not a page of its own under a name the model made up ('Track Again').
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            write(root / "site.json", [
                page(root, "track", "https://shop.test/track", "Track Parcel | Shop"),
                page(root, "track_from", "https://shop.test/track?from=gold", "Track Parcel | Shop"),
                page(root, "track_ref", f"https://shop.test/track?ref={self.UUID}", "Track Parcel | Shop"),
                page(root, "track_other", "https://shop.test/track?mode=quick", "Quick Track | Shop"),
                page(root, "n1", "https://shop.test/n1", "Notes | Shop"), page(root, "n2", "https://shop.test/n2", "Help | Shop"),
                page(root, "n3", "https://shop.test/n3", "Cards | Shop"), page(root, "n4", "https://shop.test/n4", "Plans | Shop"),
                page(root, "n5", "https://shop.test/n5", "Rates | Shop"), page(root, "n6", "https://shop.test/n6", "Tools | Shop"),
                page(root, "n7", "https://shop.test/n7", "Jobs | Shop"), page(root, "n8", "https://shop.test/n8", "Maps | Shop"),
                page(root, "n9", "https://shop.test/n9", "News | Shop")])
            plan = page_names.plan_names(root, names={"track_from": "Track Again", "track_ref": "Track Repeat"})
            names = {p["old"]: p["name"] for p in plan["pages"]}
            self.assertEqual(names["track"], "Track Parcel")
            self.assertEqual(names["track_from"], "Track Parcel Gold")
            self.assertTrue(names["track_ref"].startswith("Track Parcel "), names)
            self.assertNotIn("Repeat", names["track_ref"])
            self.assertNotRegex(names["track_ref"].lower(), r"ede|[0-9]")
            self.assertEqual(names["track_other"], "Quick Track", "another title is its own page")

    def test_a_page_found_later_joins_the_page_named_before(self):
        # Interaction with names kept across runs: the first page keeps its name, the later one joins it.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            write(root / "site.json", [page(root, "track", "https://shop.test/track", "Track Parcel | Shop"),
                                       page(root, "track_from", "https://shop.test/track?from=gold",
                                            "Track Parcel | Shop")])
            write(root / page_names.NAMES_FILE, {"affixes": {}, "pages": {
                "track": {"name": "Send Parcel", "crawl_name": "track", "by": "model"}}})
            plan = page_names.plan_names(root)
            self.assertEqual([(p["old"], p["name"]) for p in plan["pages"]],
                             [("track_from", "Send Parcel Track")])

    def test_a_flow_is_never_named_after_a_page_of_another_address(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            home = page(root, "home", "https://shop.test/", "Welcome | Shop")
            flow = page(root, "open-flow", "https://shop.test/orders/open", "Welcome | Shop",
                        states=[{"url": "https://shop.test/", "title": "Welcome | Shop"}])
            write(root / "site.json", [{**home, "crawl_name": "home"}, {**flow, "crawl_name": "home-flow"}])
            plan = page_names.plan_names(root)
            names = {p["old"]: p["name"] for p in plan["pages"]}
            self.assertNotEqual(names["open-flow"], f"{names['home']} (flow)")
            self.assertTrue(names["open-flow"].startswith("Open"), names)


class TestNamesByCode(unittest.TestCase):

    def test_title_parts_the_site_shares_are_found_by_counting(self):
        titles = ["Setup Guide | Shop", "Help - Center | Shop", "Shop", "Bag | Shop", "Odd | Other"]
        affixes = page_names.site_affixes(titles)
        self.assertEqual(affixes, {"prefix": None, "suffix": "shop"})
        self.assertEqual(page_names.without_affixes("Setup Guide | Shop", affixes), "Setup Guide")
        self.assertEqual(page_names.without_affixes("Sale - View All Sale Items | Shop", affixes), "Sale")
        self.assertEqual(page_names.without_affixes("Shop", affixes), "")
        self.assertEqual(page_names.site_affixes(["A | Shop", "B | Shop"]), {"prefix": None, "suffix": None})

    def test_url_and_folder_names(self):
        self.assertEqual(page_names.url_name("https://shop.test/on/store/en_US/Checkout-Begin?x=1"), "Checkout Begin")
        self.assertEqual(page_names.url_name("https://shop.test/"), "Home")
        self.assertEqual(page_names.url_name("https://shop.test/orders/2024"), "Orders", "a page name has no numbers")
        self.assertEqual(page_names.url_name("https://shop.test/annual_report_w_acc.html"), "Annual Report W Acc")
        self.assertEqual(page_names.folder_slug("User’s Notes & Reports"), "users-notes-reports")
        self.assertEqual(page_names.folder_slug("Quarterly Revenue Field Zip Tall Summary Report", 20), "quarterly-revenue")

    def test_the_plan_names_pages_after_their_titles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            plan = page_names.plan_names(root)
            named = {p["old"]: (p["folder"], p["name"]) for p in plan["pages"]}
            self.assertEqual(plan["app"], "shop")
            self.assertEqual(named["home"], ("home", "Home"))                      # a shared title: its URL
            self.assertEqual(named["order-status"], ("order-status", "Order Status"))
            self.assertEqual(named["on_store_en_checkout-begin"], ("secure-checkout", "Secure Checkout"))
            self.assertEqual(named["note_m_acc-html"], ("users-note", "User's Note"))
            self.assertEqual(named["home-popups"], ("home-popups", "Home (with popups)"))
            self.assertEqual(named["buy_plan_my_cart"], ("buy-plan-my-cart", "Buy Plan - My Cart"))
            # The flow is named after the page its steps reach, not the one they start on.
            self.assertEqual(named["on_store_en_checkout-begin-flow"], ("payment-flow", "Payment (flow)"))
            self.assertFalse((root / "secure-checkout").exists(), "a plan changes nothing")

    def test_repeated_names_get_a_word_never_a_number(self):
        # Product rule: a clash is told apart by a word of the page's URL, title or headings, else a clash word.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            write(root / "site.json", [page(root, "a", "https://shop.test/team/reports", "Reports | Shop"),
                                       page(root, "b", "https://shop.test/personal/reports", "Reports | Shop"),
                                       page(root, "c", "https://shop.test/c", "Notes | Shop"),
                                       page(root, "d", "https://shop.test/reports?sort=newest", "Reports | Shop"),
                                       page(root, "e", "https://shop.test/reports/2024", "Reports | Shop")])
            plan = page_names.plan_names(root)
            # NEW-324: named in the order of their addresses, not the crawl's: the page at /reports is "Reports"
            self.assertEqual([(p["folder"], p["name"]) for p in plan["pages"]],
                             [("reports-team", "Reports Team"), ("reports-personal", "Reports Personal"),
                              ("notes", "Notes"), ("reports", "Reports"), ("reports-other", "Reports Other")])
            self.assertTrue(all(p["weak"] for p in plan["pages"] if p["name"] not in ("Reports", "Notes")))

    def test_the_same_pages_get_the_same_names_in_any_crawl_order(self):
        """NEW-324: which page keeps the name and which takes a word of what differs (its address, its heading)
        does not change with the order the pages were crawled in."""
        def crawl(order):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "shop"
                pages = {"a": ("https://shop.test/team/reports", "Reports | Shop", None),
                         "b": ("https://shop.test/personal/reports", "Reports | Shop", None),
                         "c": ("https://shop.test/reports?sort=newest", "Reports | Shop", None),
                         "d": ("https://shop.test/reports", "Reports | Shop", None),
                         "e": ("https://shop.test/board", "Board | Shop", "Open items"),
                         "f": ("https://shop.test/board", "Board | Shop", "Closed items")}
                entries = []
                for folder in order:
                    url, title, heading = pages[folder]
                    entries.append(page(root, folder, url, title))
                    if heading:
                        write(root / folder / "scans" / "1.scan.json", {"meta": {}, "elements": [
                            {"key": "h", "element": {"tag": "h1", "role": "heading", "accessibleName": heading,
                                                     "text": heading, "cssPath": "main > h1",
                                                     "section": {"role": "main"}}}]})
                write(root / "site.json", entries)
                plan = page_names.plan_names(root)
                self.assertEqual([p["old"] for p in plan["pages"]], list(order), "the plan lists the crawl's order")
                return {p["old"]: (p["name"], p["folder"]) for p in plan["pages"]}

        first = crawl("abcdef")
        self.assertEqual(crawl("fedcba"), first)
        self.assertEqual(crawl("dbface"), first)
        self.assertEqual(first["d"], ("Reports", "reports"))
        self.assertEqual(first["a"][0], "Reports Team", "a word of what differs: its address")
        self.assertEqual((first["f"][0], first["e"][0]), ("Board", "Board Open items"),
                         "a word of what differs: its heading (the pages ordered by their headings)")
        self.assertFalse([n for n, _ in first.values() if page_names.is_ordinal(n) or re.search(r"[0-9]", n)])

    def test_a_page_whose_differing_words_are_taken_joins_and_is_reported(self):
        """NEW-324: something tells the page apart (its address word) but every name made with it is taken: it joins
        the page of its name (never a counter) and the crawl's report asks a person to name it."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            kept = {"orders": "Orders", "orders-open": "Orders Open", "orders-other": "Orders Other",
                    "orders-alternate": "Orders Alternate"}
            entries = [page(root, folder, f"https://shop.test/{folder.replace('-', '/')}", f"{name} | Shop")
                       for folder, name in kept.items()]
            entries.append(page(root, "crawled", "https://shop.test/open", "Orders | Shop"))
            write(root / "site.json", entries)
            write(root / "page_names.json", {"affixes": {}, "pages": {
                folder: {"name": name, "crawl_name": folder, "by": "person"} for folder, name in kept.items()}})
            plan = page_names.plan_names(root)
            (joined,) = plan["pages"]
            self.assertEqual((joined["old"], joined["folder"], joined["label"], joined["name"]),
                             ("crawled", "orders-open", "shop_orders-open", "Orders Open"),
                             "the page its own word (Open) named: no page of its own")
            self.assertIn("its words Open tell it apart, but each name made with them is taken - give it a name of "
                          "its own", joined["clash"])
            lines = []
            page_names.apply_names(root, plan, log=lines.append)
            self.assertIn(f"page names: crawled {joined['clash']}", lines)
            self.assertFalse((root / "crawled").exists(), "no page is left under its crawl key")
            orders = read(root / "orders-open" / "crawl_report.json")
            self.assertEqual(orders["joined_pages"], [{"crawl_name": "crawled", "url": "https://shop.test/open",
                                                       "clash": joined["clash"]}], "the report a person reads")
            self.assertEqual(orders["states"], 2, "its scan is one more state of the page it joined")
            self.assertEqual(read(root / "orders-open" / "states.json")[1]["joined_from"]["url"],
                             "https://shop.test/open")
            self.assertEqual({e["url"]: e["folder"] for e in read(root / "site.json")}["https://shop.test/open"],
                             "orders-open", "its address is that page's")
            self.assertNotIn("crawled", read(root / "page_names.json")["pages"])
            self.assertEqual(read(root / "page_names.json")["pages"]["orders-open"]["name"], "Orders Open",
                             "the names kept are not touched")

    def test_no_numbers_from_titles_journeys_or_a_tab(self):
        # RUL-26: a title, a recording's name, a revisited checkpoint and a page saved from a tab name a page
        # with no numbers; a title that is only a number is named from its URL path.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            write(root / "site.json", [
                page(root, "a", "https://shop.test/invoices", "Invoice 2024 | Shop"),
                page(root, "b", "https://shop.test/orders/4471", "Order 4471 Details | Shop"),
                page(root, "c", "https://shop.test/invoices", "4471 | Shop"),
                page(root, "d", "https://shop.test/notes", "Notes | Shop"),
                page(root, "e", "https://shop.test/orders", "Orders | Shop",
                     journey={"name": "shop_TC_014_Track", "checkpoint": "orders_2"})])
            names = [p["name"] for p in page_names.plan_names(root)["pages"]]
            self.assertEqual(names, ["Invoice", "Order Details", "Invoices", "Notes", "TC Track - Orders"])
            self.assertEqual(page_names.new_page_name(root, "https://shop.test/x", "Receipt 88 | Shop")[1], "Receipt")

    def test_a_model_name_with_a_number_is_kept_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            write(root / "site.json", [page(root, "a", "https://shop.test/orders/4471", "Orders | Shop")])
            self.assertIsNone(page_names.checked_page_name("Order 4471 Details")[0])
            # A name given before the rule (an earlier crawl's, the model's) loses its numbers too.
            plan = page_names.plan_names(root, names={"a": "Order 4471 Details"})
            self.assertEqual(plan["pages"][0]["name"], "Order Details")

    def test_a_clash_no_word_of_the_page_tells_apart_gets_a_clash_word(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            write(root / "site.json", [page(root, "a", "https://shop.test/reports", "Reports | Shop"),
                                       page(root, "b", "https://shop.test/reports/", "Reports | Shop"),
                                       page(root, "c", "https://shop.test/notes", "Notes | Shop")])
            names = [(p["folder"], p["name"]) for p in page_names.plan_names(root)["pages"]]
            self.assertEqual(names, [("reports", "Reports"), ("reports-other", "Reports Other"), ("notes", "Notes")])

    def test_a_crawl_named_with_numbers_before_still_loads(self):
        # Outputs named before the rule keep their folders and names: nothing is planned again, restamp keeps them.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            write(root / "site.json", [page(root, "reports", "https://shop.test/a", "Reports | Shop"),
                                       page(root, "reports-2", "https://shop.test/b", "Reports | Shop")])
            write(root / page_names.NAMES_FILE, {"pages": {"reports": {"name": "Reports", "crawl_name": "a"},
                                                           "reports-2": {"name": "Reports (2)", "crawl_name": "b"}}})
            self.assertEqual(page_names.plan_names(root)["pages"], [])
            self.assertEqual(page_names.restamp(root), ["reports", "reports-2"])
            self.assertEqual(read(root / "reports-2" / "crawl_report.json")["display_name"], "Reports (2)")
            self.assertEqual([p["folder"] for p in page_names.pages_of(root)], ["reports", "reports-2"])


LONG_TITLE = "Quarterly Reconciliation of Shared Orders and Linked Gold Plans for Every Member"


def finishes(test, function, *args, seconds=20):
    """function(*args) run in a thread: its result, failing the test when it has not ended in `seconds`."""

    import threading

    out = {}
    worker = threading.Thread(target=lambda: out.update(result=function(*args)), daemon=True)
    worker.start()
    worker.join(seconds)
    test.assertFalse(worker.is_alive(), f"{function.__name__} did not end")
    return out.get("result")


class TestLongNames(unittest.TestCase):
    """RUL-01: a name cut to a folder's length keeps the word that tells it apart (it never loops)."""

    def test_two_pages_of_one_long_title_get_two_folders_with_a_word(self):
        self.assertGreater(len(page_names.folder_slug(LONG_TITLE, 500)), page_names.MAX_FOLDER)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            write(root / "site.json", [page(root, "a", "https://shop.test/members/invoices", LONG_TITLE),
                                       page(root, "b", "https://shop.test/partners/invoices", LONG_TITLE),
                                       page(root, "c", "https://shop.test/invoices", LONG_TITLE)])
            plan = finishes(self, page_names.plan_names, root)
            folders = [p["folder"] for p in plan["pages"]]
            self.assertEqual(len(set(folders)), 3, folders)
            self.assertTrue(all(len(folder) <= page_names.MAX_FOLDER for folder in folders), folders)
            self.assertFalse(any(char.isdigit() for p in plan["pages"] for char in p["folder"] + p["name"]), plan)
            self.assertTrue(folders[1].endswith("-partners") or folders[1].endswith("-invoices"), folders)

    def test_a_captured_page_of_a_long_title_keeps_its_prefix_and_word(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            write(root / "site.json", [page(root, "a", "https://shop.test/members/invoices", LONG_TITLE),
                                       page(root, "captured-x", "https://shop.test/partners/invoices", LONG_TITLE)])
            report = read(root / "captured-x" / "crawl_report.json")
            write(root / "captured-x" / "crawl_report.json", {**report, "captured": {"test": "t", "step": 1}})
            plan = finishes(self, page_names.plan_names, root)
            folders = [p["folder"] for p in plan["pages"]]
            self.assertTrue(folders[1].startswith(page_names.CAPTURED_PREFIX), folders)
            self.assertTrue(all(len(folder) <= page_names.MAX_FOLDER for folder in folders), folders)

    def test_a_new_page_of_a_long_title_gets_a_folder_of_its_own(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            first = finishes(self, page_names.new_page_name, root, "https://shop.test/members/invoices", LONG_TITLE)
            (root / first[0]).mkdir(parents=True)
            second = finishes(self, page_names.new_page_name, root, "https://shop.test/partners/invoices",
                              LONG_TITLE)
            self.assertNotEqual(first[0], second[0])
            self.assertLessEqual(len(second[0]), page_names.MAX_FOLDER)
            self.assertEqual(second[1], LONG_TITLE + " Invoices")
            self.assertTrue(second[0].endswith("-invoices"), second)

    def test_a_crawlers_new_folder_of_a_long_name_gets_a_word(self):
        import crawler

        with tempfile.TemporaryDirectory() as tmp:
            name = "-".join(LONG_TITLE.lower().split())
            first = finishes(self, crawler.new_page_folder, tmp, "https://shop.test/members/invoices", name)
            Path(tmp, first).mkdir()
            second = finishes(self, crawler.new_page_folder, tmp, "https://shop.test/partners/invoices", name)
            self.assertNotEqual(first, second)
            self.assertLessEqual(len(second), 60)
            Path(tmp, second).mkdir()
            third = finishes(self, crawler.new_page_folder, tmp, "https://shop.test/partners/invoices", name)
            self.assertNotIn(third, (first, second))

    def test_a_search_with_every_name_taken_ends(self):
        with self.assertRaises(ValueError):
            page_names.distinct("Orders", lambda name: True, ["Open"], ["Other", "Second"])
        taken = {"Orders", "Orders Other"}
        with self.assertRaises(page_names.NameClash, msg="no counter once each clash word is taken (NEW-324)"):
            page_names.distinct("Orders", taken.__contains__, (), ["Other", "Second"])
        self.assertEqual(page_names.distinct("Orders", {"Orders"}.__contains__, (), ["Second", "Twenty First"]),
                         "Orders Other", "a clash word that is a counter in words is never used, also one added")


class TestManyPagesOfOneName(unittest.TestCase):
    """RUL-01, NEW-324: many pages of one title and address, no word telling them apart: the first take the name and
    the clash words, the rest join the page of that name (its name, their own folders) - never a number, in digits or
    in words - and each join is reported."""

    PAGES = 60

    def test_ordinals_are_spelled_out(self):
        # (recording_reader names a page's repeated visits with them; no page name or clash word is one)
        self.assertEqual([page_names.ordinal_words(n) for n in (1, 2, 3, 4, 5, 8, 9, 11, 12, 13, 20)],
                         ["First", "Second", "Third", "Fourth", "Fifth", "Eighth", "Ninth", "Eleventh", "Twelfth",
                          "Thirteenth", "Twentieth"])
        self.assertEqual([page_names.ordinal_words(n) for n in (21, 42, 60, 100, 101, 1000, 2305)],
                         ["Twenty First", "Forty Second", "Sixtieth", "One Hundredth", "One Hundred First",
                          "One Thousandth", "Two Thousand Three Hundred Fifth"])
        self.assertFalse([w for w in page_names.word_lists()["clash_words"] if page_names.is_ordinal(w)])

    def assert_plain(self, names):
        """No digit and no counter in words in any name."""
        self.assertFalse([name for name in names if any(char.isdigit() for char in name)
                          or page_names.is_ordinal(name)], names)

    def test_sixty_pages_of_one_title_and_address_join_one_page(self):
        # the crawl's own keys (page_1 ... page_60): a joined page keeps none of them, in its folder or its label
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            write(root / "site.json", [page(root, f"page_{n}", "https://app.example.com/", "Workspace | App",
                                            label=f"app_page_{n}") for n in range(1, self.PAGES + 1)])
            plan = finishes(self, page_names.plan_names, root)
            names = [p["name"] for p in plan["pages"]]
            folders = [p["folder"] for p in plan["pages"]]
            labels = [p["label"] for p in plan["pages"]]
            self.assertEqual(len(plan["pages"]), self.PAGES)
            self.assert_plain(names + folders + labels)
            base = names[0]
            self.assertEqual(sorted(set(names)), [base, f"{base} Alternate", f"{base} Other"])
            self.assertEqual(len(set(folders)), 3, "the rest join the page of that name: no folder of their own")
            joined = [p for p in plan["pages"] if p.get("clash")]
            self.assertEqual(len(joined), self.PAGES - 3)
            first = next(p for p in plan["pages"] if p["name"] == base and not p.get("joins"))
            self.assertTrue(all(p["name"] == base and (p["folder"], p["label"]) == (first["folder"], first["label"])
                                and p.get("joins") for p in joined))
            self.assertIn(f"joins the page '{base}': nothing in its address, title or headings tells them apart",
                          joined[0]["clash"])
            lines = []
            page_names.apply_names(root, plan, log=lines.append)
            left = sorted(CrawlStore(root).page_folders())
            self.assertEqual(left, sorted(set(folders)), "no page is left under a crawl key")
            report = read(root / first["folder"] / "crawl_report.json")
            self.assertEqual((report["states"], len(report["joined_pages"])), (self.PAGES - 2, self.PAGES - 3))
            self.assertEqual(report["joined_pages"][0]["clash"], joined[0]["clash"])
            self.assertNotIn("name_clash", report)
            self.assertFalse([f for f in read(root / "page_names.json")["pages"] if f.startswith("page_")])
            self.assertIn(f"page names: {joined[0]['old']} {joined[0]['clash']}", lines, "the crawl's log")
            self.assert_plain([e["folder"] for e in read(root / "site.json")])

    def test_sixty_captured_pages_of_one_title_and_address_keep_their_prefix(self):
        # the run's own capture keys (captured-<test>-<step>), each its own state: a joined capture keeps none of
        # them in its folder, label or name, and its step stays the page's (crawl_scans finds it there again)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            entries = []
            for n in range(1, self.PAGES + 1):
                folder = f"captured-login-test-{n}"
                entries.append(page(root, folder, "https://app.example.com/", "Workspace | App", label=folder))
                report = read(root / folder / "crawl_report.json")
                write(root / folder / "crawl_report.json", {**report, "captured": {"test": "login-test", "step": n},
                                                            "state_key": f"state-{chr(97 + n % 26)}{n}"})
            write(root / "site.json", entries)
            plan = finishes(self, page_names.plan_names, root)
            folders = [p["folder"] for p in plan["pages"]]
            self.assert_plain([p["name"] for p in plan["pages"]] + folders + [p["label"] for p in plan["pages"]])
            self.assertTrue(all(folder.startswith(page_names.CAPTURED_PREFIX) for folder in folders), folders)
            self.assertEqual(len(set(folders)), 3)
            page_names.apply_names(root, plan, log=lambda *_: None)
            self.assert_plain(CrawlStore(root).page_folders())
            holder = next(p for p in plan["pages"] if not p.get("joins") and p["name"] == plan["pages"][-1]["name"])
            steps = read(root / holder["folder"] / "crawl_report.json")["captured_steps"]
            self.assertEqual(len(steps), self.PAGES - 3)
            joined = next(p for p in plan["pages"] if p.get("joins"))
            step = next(s for s in steps if s["name"] == joined["crawl_name"])
            number = int(joined["crawl_name"].rsplit("-", 1)[1])
            self.assertEqual(step["state_key"], f"state-{chr(97 + number % 26)}{number}", "its own state")

    def test_one_page_with_no_free_name_leaves_the_others_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            write(root / "site.json", [page(root, "pa", "https://app.example.com/a", "Alpha | App"),
                                       page(root, "pb", "https://app.example.com/b", "Beta | App"),
                                       page(root, "pc", "https://app.example.com/c", "Gamma | App")])
            real = page_names.distinct

            def distinct(base, *args, **kwargs):
                if base == "Beta":
                    raise page_names.NameClash(base, ["Bee"])
                return real(base, *args, **kwargs)

            page_names.distinct = distinct
            self.addCleanup(setattr, page_names, "distinct", real)
            plan = page_names.plan_names(root)
            self.assertEqual({p["old"]: p["name"] for p in plan["pages"]}, {"pa": "Alpha", "pb": "Beta", "pc": "Gamma"})
            (joined,) = [p for p in plan["pages"] if p.get("clash")]
            self.assertEqual((joined["old"], joined["folder"]), ("pb", "beta"),
                             "no page of that name in the crawl to join: a folder made from its name, never its key")
            self.assertIn("its words Bee tell it apart, but each name made with them is taken - give it a name of "
                          "its own", joined["clash"], "words differ: a person names it")

    def test_a_crawlers_new_folders_of_one_address_join_once_the_words_are_taken(self):
        import crawler

        with tempfile.TemporaryDirectory() as tmp:
            for url, name, title, made in (("https://app.example.com/workspace", None, None,
                                            ["workspace", "workspace-other", "workspace-alternate"]),
                                           ("https://app.example.com/", None, "Board",
                                            ["board", "board-other", "board-alternate"])):
                folders = []
                for _ in range(len(made)):
                    folder = finishes(self, crawler.new_page_folder, tmp, url, name, title)
                    Path(tmp, folder).mkdir()
                    folders.append(folder)
                self.assertEqual(folders, made)
                # no word left: the page of those words (its folder, which exists: no second copy is crawled)
                self.assertEqual(finishes(self, crawler.new_page_folder, tmp, url, name, title), made[0])
                self.assert_plain(folders)


class TestRename(unittest.TestCase):

    def test_folders_and_every_reference_follow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            page_names.apply_names(root, page_names.plan_names(root, app="shop"), log=lambda *_: None)

            report = read(root / "secure-checkout" / "crawl_report.json")
            self.assertEqual((report["page"], report["label"], report["display_name"], report["crawl_name"]),
                             ("secure-checkout", "shop_secure-checkout", "Secure Checkout", "on_store_en_checkout-begin"))
            self.assertEqual(report["page_type"], "shop_secure-checkout", "the type is its first page's new label")
            self.assertFalse((root / "on_store_en_checkout-begin").exists())
            scan = read(root / "secure-checkout" / "scans" / "1.scan.json")
            self.assertEqual(scan["meta"]["page"], "shop_secure-checkout")
            self.assertEqual(read(root / "users-note" / "crawl_report.json")["page_type"], "shop_setup-guide")

            types = read(root / "page_types.json")
            self.assertNotIn("shop_on_store_en_checkout-begin", types)
            self.assertNotIn("name", types["shop_secure-checkout"], "a code name is made again from the new key")
            self.assertEqual(types["shop_setup-guide"]["name"], "Product Detail", "a person's name is kept")
            self.assertEqual(types["shop_home"]["name"], "Home")

            site = read(root / "site.json")
            entry = next(e for e in site if e.get("folder") == "secure-checkout")
            self.assertEqual((entry["name"], entry["display_name"], entry["crawl_name"]),
                             ("secure-checkout", "Secure Checkout", "on_store_en_checkout-begin"))
            self.assertEqual(entry["page_type"], "shop_secure-checkout")
            self.assertEqual(read(root / "run_summary.json")["page_types"][0]["full"][0]["page"], "shop_track")
            self.assertTrue((root.parent / "shop.history" / "track").is_dir())

            # Named once: a later run plans nothing for these pages.
            self.assertEqual(page_names.plan_names(root)["pages"], [])

    def test_a_crawl_writing_url_names_again_is_restamped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            page_names.apply_names(root, page_names.plan_names(root, app="shop"), log=lambda *_: None)
            # A crawl run continues the page: its report and site.json get the URL-made name.
            report = read(root / "secure-checkout" / "crawl_report.json")
            write(root / "secure-checkout" / "crawl_report.json",
                  {k: v for k, v in report.items() if k not in ("display_name", "crawl_name")} | {"page": "on_store_en_checkout-begin"})
            site = read(root / "site.json")
            for entry in site:
                if entry.get("folder") == "secure-checkout":
                    entry.update(name="on_store_en_checkout-begin", crawl_name="on_store_en_checkout-begin")
                    entry.pop("display_name")
            write(root / "site.json", site)

            page_names.restamp(root)

            report = read(root / "secure-checkout" / "crawl_report.json")
            self.assertEqual((report["page"], report["display_name"]), ("secure-checkout", "Secure Checkout"))
            entry = next(e for e in read(root / "site.json") if e.get("folder") == "secure-checkout")
            self.assertEqual((entry["name"], entry["display_name"]), ("secure-checkout", "Secure Checkout"))

    def test_a_page_added_with_its_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            page_names.apply_names(root, page_names.plan_names(root, app="shop"), log=lambda *_: None)
            self.assertEqual(page_names.new_page_name(root, "https://shop.test/manual.html", "User Manual | Shop"),
                             ("user-manual", "User Manual"))
            self.assertEqual(page_names.new_page_name(root, "https://shop.test/express/checkout", "Secure Checkout | Shop"),
                             ("secure-checkout-express", "Secure Checkout Express"))
            self.assertEqual(page_names.new_page_name(root, "https://shop.test/checkout", "Secure Checkout | Shop"),
                             ("secure-checkout-other", "Secure Checkout Other"), "no word of its own: a clash word")


class TestModelPageNames(unittest.TestCase):

    def test_pages_are_asked_in_batches_and_named_by_the_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            failed = read(root / "track" / "crawl_report.json")
            write(root / "track" / "crawl_report.json", {**failed, "finished": False})
            plan = page_names.plan_names(root, app="shop")
            prompts = []

            def ask(prompt):
                prompts.append(prompt)
                numbered = [line for line in prompt.splitlines() if line[:1].isdigit()]
                return [f"Page {page_names.ordinal_words(int(line.split('.')[0]))}" for line in numbered]

            names = page_names.model_page_names(root, plan, ask=ask, batch_size=2, log=lambda *_: None)

            # Popups / flow pages follow their page, a journey keeps its name, a failed page its URL's.
            asked = [p["folder"] for p in page_names.pages_to_ask(root, plan)]
            self.assertEqual(asked, ["home", "on_store_en_checkout-begin", "guide_m_foo-html", "note_m_acc-html",
                                     "order-status"])
            self.assertEqual(len(prompts), 3, "5 pages, 2 a call")
            self.assertIn('2. "Secure Checkout"  /on/store/en/Checkout-Begin', prompts[0])
            self.assertNotIn("| Shop", prompts[0], "the site's part of the title is left out")
            self.assertIn("exactly 2 names", prompts[0])
            self.assertEqual(names["guide_m_foo-html"], "Page First")

            # The model's names decide the folders; popups follow their page's name.
            final = page_names.plan_names(root, app="shop", names={"home": "Store Front", "order-status": "Order Status"})
            named = {p["old"]: (p["folder"], p["name"], p["by"]) for p in final["pages"]}
            self.assertEqual(named["home"], ("store-front", "Store Front", "model"))
            self.assertEqual(named["home-popups"], ("store-front-popups", "Store Front (with popups)", "code"))
            self.assertEqual(named["note_m_acc-html"][2], "code")

    def test_a_page_whose_title_does_not_name_it_shows_its_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            write(root / "order-status" / "scans" / "1.scan.json", {"meta": {}, "elements": [
                {"key": "h", "element": {"role": "heading", "accessibleName": "Order Status", "section": {"role": "main"}}},
                {"key": "b", "element": {"role": "button", "accessibleName": "Check", "section": {"role": "main"}}}]})
            asked = {p["folder"]: p for p in page_names.pages_to_ask(root, page_names.plan_names(root, app="shop"))}
            self.assertEqual(asked["order-status"]["controls"], ["heading 'Order Status'", "button 'Check'"])
            self.assertEqual(asked["guide_m_foo-html"]["controls"], [], "its title names it: no controls sent")
            self.assertIn("   shows: heading 'Order Status'; button 'Check'",
                          page_names.page_prompt([asked["order-status"]]))

    def test_force_names_the_model_and_code_pages_again_never_a_persons(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            page_names.apply_names(root, page_names.plan_names(root, app="shop", names={"home": "Store Front"}),
                                   log=lambda *_: None)
            known = read(root / "page_names.json")
            known["pages"]["secure-checkout"]["by"] = "person"
            write(root / "page_names.json", known)
            self.assertEqual(page_names.plan_names(root, app="shop")["pages"], [], "named once: not asked again")
            again = {p["old"]: p for p in page_names.plan_names(root, app="shop", again=True)["pages"]}
            self.assertIn("store-front", again, "the model's name is asked again")
            self.assertIn("setup-guide", again, "the code's too")
            self.assertNotIn("secure-checkout", again, "a person's name stays")
            self.assertEqual(again["store-front-popups"]["name"], "Home (with popups)",
                             "its popups page follows the page's new name")
            page_names.apply_names(root, page_names.plan_names(root, app="shop", again=True), log=lambda *_: None)
            self.assertEqual(sorted(read(root / "page_names.json")["pages"]),
                             sorted(f.name for f in root.iterdir() if (f / "crawl_report.json").exists()),
                             "one entry per folder: the old folder's entry goes")

    def test_the_query_plain_words_are_shown_never_an_email_or_id(self):
        query = page_names.plain_query
        self.assertEqual(query("https://shop.test/Login-Show?form=register"), "?form=register")
        self.assertEqual(query("https://shop.test/s?q=reports&sort=price&pid=10016291"), "?q=reports&sort=price")
        self.assertEqual(query("https://shop.test/a?email=pat%40mail.test&token=ab12cd34ef&next=/x"), "")
        self.assertEqual(query("https://shop.test/a?ref=" + "x" * 40), "")
        self.assertEqual(query("https://shop.test/a"), "")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            page(root, "login", "https://shop.test/on/Login-Show?form=register&email=pat%40mail.test",
                 "Welcome | Shop", "shop_home")
            asked = {p["folder"]: p for p in page_names.pages_to_ask(root, page_names.plan_names(root, app="shop"))}
            self.assertEqual(asked["login"]["path"], "/on/Login-Show?form=register")
            prompt = page_names.page_prompt([asked["login"]])
            self.assertNotIn("mail.test", prompt)
            self.assertIn("the URL says what the page is", prompt)
            self.assertIn("never two joined", prompt)

    def test_a_wrong_answer_keeps_the_code_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            plan = page_names.plan_names(root, app="shop")
            answers = [["One"],                                   # 2 pages, 1 name: the batch keeps code names
                       ["", "A very long name with far too many words in it"],   # both rejected
                       RuntimeError("Claude did not answer")]      # stops: the rest keeps code names
            ask = lambda prompt: (lambda a: (_ for _ in ()).throw(a) if isinstance(a, Exception) else a)(answers.pop(0))
            names = page_names.model_page_names(root, plan, ask=ask, batch_size=2, log=lambda *_: None)
            self.assertEqual(names, {})

    def test_checked_page_names(self):
        check = page_names.checked_page_name
        self.assertEqual(check('  "Secure  Checkout" '), ("Secure Checkout", None))
        self.assertEqual(check("User's Saved Reports"), ("User's Saved Reports", None))
        self.assertIsNone(check("<b>Home</b>")[0])
        self.assertIsNone(check("x" * 70)[0])


class TestTypeNames(unittest.TestCase):

    def named(self, root, answers, **options):
        asked = []

        def ask(prompt):
            asked.append(prompt)
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        names = page_names.name_types(root, ask=ask, log=lambda *_: None, **options)
        return names, asked

    def test_the_model_names_the_types_the_code_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            page_names.apply_names(root, page_names.plan_names(root, app="shop"), log=lambda *_: None)
            types = read(root / "page_types.json")
            types["shop_buy-plan-my-cart"] = {"name": "Bag", "example": "https://shop.test/cart"}   # a person's
            types["shop_gone"] = {"name": "Gone", "code_name": "Gone"}          # the code's, no page any more
            types["shop_kept"] = {"name": "Kept Page"}                         # a person's, no page any more
            write(root / "page_types.json", types)

            # One call for the types the code named, in file order: home, secure checkout.
            names, asked = self.named(root, [["Home Page", "checkout"]])

            self.assertEqual(names["shop_home"], "Home Page")
            self.assertEqual(names["shop_secure-checkout"], "Checkout")             # Title Case by code
            self.assertEqual(names["shop_setup-guide"], "Product Detail", "a person's name is never asked")
            self.assertEqual(names["shop_buy-plan-my-cart"], "Bag")
            self.assertNotIn("shop_gone", names, "a code name no page has is removed")
            self.assertEqual(names["shop_kept"], "Kept Page", "a person's name stays")
            self.assertEqual(len(asked), 1)
            self.assertIn("Type 1 (", asked[0])
            self.assertIn('"Order Status"  /order-status', asked[0], "the type's pages are shown")
            self.assertIn("exactly 2 names", asked[0])
            types = read(root / "page_types.json")
            self.assertEqual(types["shop_home"]["model_name"], "Home Page")

            # Named by the model: not asked again, unless forced.
            self.assertEqual(self.named(root, [])[1], [])
            names, asked = self.named(root, [["Landing", "Checkout"]], force=True)
            self.assertEqual((names["shop_home"], len(asked)), ("Landing", 1))

    def test_types_are_asked_in_batches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            page_names.apply_names(root, page_names.plan_names(root, app="shop"), log=lambda *_: None)
            names, asked = self.named(root, [["Start"], ["Pay"]], batch_size=1)
            self.assertEqual((len(asked), names["shop_home"], names["shop_secure-checkout"]), (2, "Start", "Pay"))

    def test_a_rejected_answer_or_a_stopped_model_keeps_the_code_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            page_names.apply_names(root, page_names.plan_names(root, app="shop"), log=lambda *_: None)

            names, _ = self.named(root, [["Home <script>", "Checkout"]])
            self.assertEqual((names["shop_home"], names["shop_secure-checkout"]), ("Home", "Checkout"))
            self.assertIn("model_rejected", read(root / "page_types.json")["shop_home"])

            names, _ = self.named(root, [[]])          # Home is asked again; no name for it: none used
            self.assertEqual(names["shop_home"], "Home")
            names, _ = self.named(root, [ConnectionError("Claude did not answer")])
            self.assertEqual(names["shop_home"], "Home")

    def test_one_name_for_two_types_gets_a_word_never_a_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            page_names.apply_names(root, page_names.plan_names(root, app="shop"), log=lambda *_: None)
            names, _ = self.named(root, [["Shop Page", "Shop Page"]])
            # The app's own word is left out; the second is told apart by a word of its URL path.
            self.assertEqual((names["shop_home"], names["shop_secure-checkout"]), ("Page", "Page Checkout Begin"))

    def test_types_given_one_name_are_asked_again_to_tell_them_apart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            page_names.apply_names(root, page_names.plan_names(root, app="shop"), log=lambda *_: None)
            names, asked = self.named(root, [["Landing", "Landing"], ["Category Landing", "Checkout Landing"]])
            self.assertEqual((names["shop_home"], names["shop_secure-checkout"]),
                             ("Category Landing", "Checkout Landing"))
            self.assertEqual(len(asked), 2)
            self.assertIn("Every type gets a different name", asked[0])
            self.assertIn("Product Detail", asked[0], "the names other types keep are taken")
            self.assertIn("Do not give these names again", asked[0])
            self.assertIn("were all named 'Landing'", asked[1])
            self.assertIn("exactly 2 names", asked[1])

    def test_a_name_another_type_has_is_asked_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            page_names.apply_names(root, page_names.plan_names(root, app="shop"), log=lambda *_: None)
            # "Product Detail" is a person's name for the guide type: home is asked again on its own.
            names, asked = self.named(root, [["Product Detail", "Checkout"], ["Home"]])
            self.assertEqual((names["shop_home"], names["shop_secure-checkout"]), ("Home", "Checkout"))
            self.assertIn("exactly 1 names", asked[1])
            # Still not told apart: a word, never a number (home's URL path has none: CLASH_WORDS).
            names, _ = self.named(root, [["Product Detail", "Checkout"], ["Product Detail"]], force=True)
            self.assertEqual(names["shop_home"], "Product Detail Other")

    def test_a_page_crawled_signed_in_sends_no_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            write(root / "home" / "scans" / "1.scan.json", {"meta": {}, "elements": [
                {"key": "h", "element": {"role": "heading", "accessibleName": "Hello Pat", "section": {"role": "main"}}}]})
            report = read(root / "home" / "crawl_report.json")
            write(root / "home" / "crawl_report.json", {**report, "identity": "buyer"})
            plan = page_names.plan_names(root, app="shop")
            asked = {p["folder"]: p for p in page_names.pages_to_ask(root, plan)}
            self.assertEqual(asked["home"]["controls"], [], "a signed-in page's own text is not sent")
            page_names.apply_names(root, plan, log=lambda *_: None)
            _, prompts = self.named(root, [["Home", "Checkout"]])
            self.assertNotIn("Hello Pat", prompts[0])

    def test_the_model_sees_what_the_page_lets_the_user_do(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            page(root, "manual", "https://shop.test/manual.html", "Manual | Shop")
            element = lambda role, name, region="main": {"key": name, "element": {
                "role": role, "accessibleName": name, "section": {"role": region}}}
            write(root / "manual" / "scans" / "1.scan.json", {"meta": {}, "elements": [
                element("link", "Reports", "navigation"), element("button", "Sign In", "banner"),
                element("heading", "Manual"), element("combobox", "Size"), element("button", "\ue6d8 Add to List"),
                element("link", "Reviews"), element("button", "Add to List")]})
            controls = page_names.page_controls(root / "manual")
            self.assertEqual(controls, ["heading 'Manual'", "combobox 'Size'", "button 'Add to List'"])
            prompt = page_names.type_prompt([{"pages": [("Manual", "/manual.html")], "total": 1, "controls": controls}])
            self.assertIn("  shows: heading 'Manual'; combobox 'Size'; button 'Add to List'", prompt)
            self.assertIn("Type 1 (1 page):", prompt)

    def test_checked_names(self):
        check = page_names.checked_type_name
        self.assertEqual(check("product detail"), ("Product Detail", None))
        self.assertEqual(check("A B C D E")[0], None)
        self.assertEqual(check("Shop Product Listing", "shop"), ("Product Listing", None))
        self.assertEqual(check(""), (None, "no name"))


class TestNamesKeptAcrossCrawls(unittest.TestCase):
    """GAP-15: a page keeps the name an earlier crawl gave it, found by its identity (route, title, page type)."""

    def recrawled(self, root, old, new):
        """The page of folder `old` written by a later crawl in folder `new` (crawl order made another URL name)."""

        report = read(root / old / "crawl_report.json")
        for attempt in range(20):      # a folder just written may be held a moment (Windows indexing)
            try:
                (root / old).rename(root / new)
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.25)
        write(root / new / "crawl_report.json",
              {k: v for k, v in report.items() if k not in ("display_name", "crawl_name")}
              | {"page": new, "label": f"shop_{new}"})
        site = read(root / "site.json")
        for entry in site:
            if entry.get("folder") == old:
                entry.update(folder=new, name=new, crawl_name=new)
                entry.pop("display_name", None)
        write(root / "site.json", site)

    def named_once(self, root):
        shop(root)
        plan = page_names.plan_names(root, app="shop", names={"home": "Store Front"})
        page_names.apply_names(root, plan, log=lambda *_: None)

    def test_a_recrawled_page_keeps_its_name_and_a_new_page_is_named_as_today(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            self.named_once(root)
            known = read(root / "page_names.json")["pages"]["store-front"]
            self.assertEqual(known["identity"]["route"], "/")
            self.recrawled(root, "store-front", "home_again")
            page(root, "faq", "https://shop.test/faq", "Questions | Shop", "shop_faq")
            write(root / "site.json", read(root / "site.json") + [
                {"url": "https://shop.test/faq", "name": "faq", "folder": "faq", "status": "crawled"}])

            plan = page_names.plan_names(root, app="shop", names={"home_again": "Shop Landing"})
            named = {p["old"]: (p["folder"], p["name"], p["by"], p["kept"]) for p in plan["pages"]}
            # the model's new answer and the crawl order do not rename it
            self.assertEqual(named["home_again"], ("store-front", "Store Front", "model", True))
            self.assertEqual(named["faq"], ("questions", "Questions", "code", False))
            self.assertNotIn("home_again", [p["folder"] for p in page_names.pages_to_ask(root, plan)])

            page_names.apply_names(root, plan, log=lambda *_: None)
            self.assertEqual(read(root / "store-front" / "crawl_report.json")["display_name"], "Store Front")

    def test_a_name_with_a_counter_in_words_from_an_earlier_crawl_keeps_resolving(self):
        """NEW-324: a page an earlier crawl named with a counter in words keeps that name and folder when it is
        crawled again in another order (no rename that would break published page files; a person renames it)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            shop(root)
            plan = page_names.plan_names(root, app="shop", names={"home": "Home Third"})    # as an older crawl did
            page_names.apply_names(root, plan, log=lambda *_: None)
            folder = next(p["folder"] for p in plan["pages"] if p["old"] == "home")
            self.assertEqual(folder, "home-third")
            self.recrawled(root, folder, "home_again")
            write(root / "site.json", list(reversed(read(root / "site.json"))))         # crawled in another order
            plan = page_names.plan_names(root, app="shop")
            named = {p["old"]: (p["folder"], p["name"], p["kept"]) for p in plan["pages"]}
            self.assertEqual(named["home_again"], ("home-third", "Home Third", True))

    def test_a_crawl_in_another_folder_of_the_application_keeps_the_names(self):
        """ARC-42: the names one output folder gave are found by the application's crawl in another (a user type's)."""
        with tempfile.TemporaryDirectory() as tmp:
            self.named_once(Path(tmp) / "shop")
            self.assertEqual(read(Path(tmp) / "shop" / "page_names.json")["app"], "shop")
            member = Path(tmp) / "shop_member"
            shop(member)
            plan = page_names.plan_names(member, app="shop", names={"home": "Shop Landing"})
            named = {p["old"]: (p["name"], p["by"], p["kept"]) for p in plan["pages"]}
            self.assertEqual(named["home"], ("Store Front", "model", True))
            self.assertNotIn("home", [p["folder"] for p in page_names.pages_to_ask(member, plan)])
            # another application's crawl beside it gives no names
            plan = page_names.plan_names(member, app="other", names={"home": "Shop Landing"})
            self.assertEqual({p["old"]: p["name"] for p in plan["pages"]}["home"], "Shop Landing")
            # and --force names every page again
            plan = page_names.plan_names(member, app="shop", again=True)
            self.assertFalse(any(p["kept"] for p in plan["pages"]))

    def test_force_names_every_page_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            self.named_once(root)
            self.recrawled(root, "store-front", "home_again")
            plan = page_names.plan_names(root, app="shop", again=True)
            named = {p["old"]: (p["name"], p["by"]) for p in plan["pages"]}
            self.assertEqual(named["home_again"], ("Home", "code"))       # the code's name, not the kept one

    def test_a_name_another_page_now_has_is_not_taken_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shop"
            self.named_once(root)
            self.recrawled(root, "store-front", "home_again")
            names = read(root / "page_names.json")
            names["pages"]["secure-checkout"]["name"] = "Store Front"     # a person gave the name to another page
            write(root / "page_names.json", names)
            plan = page_names.plan_names(root, app="shop")
            named = {p["old"]: (p["name"], p["kept"]) for p in plan["pages"]}
            self.assertEqual(named["home_again"], ("Home", False))

    def test_the_identity_decides(self):
        def entry(route, title, page_type, name, variant=""):
            return {"identity": {"route": route, "title": title, "page_type": page_type, "variant": variant},
                    "name": name}

        remembered = [entry("/orders", "open orders", "shop_orders", "Open Orders"),
                      entry("/orders", "closed orders", "shop_orders", "Closed Orders"),
                      entry("/item/a", "blue chair", "shop_item", "Blue Chair"),
                      entry("/", "welcome", "shop_home", "Home (with popups)", "-popups")]

        def name(route, title, page_type, variant=""):
            return page_names.remembered_name(
                {"route": route, "title": title, "page_type": page_type, "variant": variant}, remembered)

        self.assertEqual(name("/orders", "closed orders", "shop_orders")["name"], "Closed Orders")    # route, then title
        self.assertIsNone(name("/orders", "all orders", "shop_other"))                          # two: none chosen
        self.assertEqual(name("/item/chair-a", "blue chair", "shop_item")["name"], "Blue Chair")       # route changed
        self.assertIsNone(name("/item/chair-a", "blue chair", "shop_other"))
        self.assertIsNone(name("/", "welcome", "shop_home"))                                    # not its variant
        self.assertEqual(name("/", "welcome", "shop_home", "-popups")["name"], "Home (with popups)")


if __name__ == "__main__":
    unittest.main()
