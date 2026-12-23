"""
Tests of one page again into an existing crawl output (crawler M6:
crawl_url, adopt_scan, archive_page) and of the page recorder
(page_recorder.py: the recorder's capture without the extension).

    python -m unittest discover -s agent\\tests -p "test_crawl_url.py"
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = os.path.dirname(os.path.abspath(__file__))
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import crawler  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
import page_recorder  # noqa: E402
import recording_reader  # noqa: E402
from test_crawler_pages import CrawlTestCase  # noqa: E402


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def control(role, name, tag="button"):
    return {"key": name.lower(), "element": {"tag": tag, "role": role, "accessibleName": name,
                                             "selectors": [{"selector": f"#{name.lower()}", "kind": "id", "unique": True}]}}


def scan(url, *controls):
    return {"meta": {"url": url, "title": "T"}, "elements": list(controls)}


def page_folder(root, folder, url, page_type=None, signature=("button|button|",), light=False, scan_only=False):
    write(root / folder / "crawl_report.json", {
        "page": folder, "label": f"portal_{folder}", "entry_url": url, "finished": True, "states": 3,
        "page_type": page_type, "light": light, "page_signature": list(signature),
        "coverage": {"scan_only": scan_only}})
    write(root / folder / "states.json", [{"n": 1, "scan": "scans/1.scan.json"}])
    write(root / folder / "scans" / "1.scan.json", scan(url, control("button", "Old")))


class PageHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="crawl_url_"))
        self.out = self.tmp / "portal"
        self.config = {"app": "portal", "start_url": "https://portal.test/"}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_page_summary_counts_actions_and_links_apart(self):
        page_folder(self.out, "home", "https://portal.test/")
        page_folder(self.out, "list", "https://portal.test/list")
        write(self.out / "home" / "transitions.json", [
            {"status": "ok"}, {"status": "failed"}, {"status": "link"}, {"status": "link"}, {"status": "skipped"}])
        report = json.loads((self.out / "home" / "crawl_report.json").read_text(encoding="utf-8"))
        write(self.out / "home" / "crawl_report.json",
              {**report, "links": ["https://portal.test/list?utm_source=x", "https://portal.test/list", "https://other.test/"]})
        write(self.out / "site.json", [
            {"url": "https://portal.test/", "template": "/", "folder": "home", "status": "crawled"},
            {"url": "https://portal.test/list", "template": "/list", "folder": "list", "status": "crawled"}])

        pages = crawler.write_page_summary(self.out)

        self.assertEqual((pages["home"]["actions"], pages["home"]["links"], pages["home"]["skipped"]),
                         ({"ok": 1, "failed": 1}, 2, 1))
        self.assertEqual(pages["home"]["links_to"], ["list"], "a link to a crawled page, by its page identity")
        self.assertNotIn("link_urls", pages["home"])
        # One page crawled again: its entry only.
        write(self.out / "list" / "transitions.json", [{"status": "ok"}])
        crawler.update_page_summary(self.out, ["list"])
        saved = json.loads((self.out / crawler.PAGE_SUMMARY_FILE).read_text(encoding="utf-8"))
        self.assertEqual((saved["list"]["actions"], saved["home"]["links_to"]), ({"ok": 1}, ["list"]))

    def test_a_run_keeps_the_pages_earlier_runs_crawled(self):
        page_folder(self.out, "home", "https://portal.test/")
        page_folder(self.out, "home-popups", "https://portal.test/")          # crawled by an earlier run
        page_folder(self.out, "old-widget", "https://portal.test/p.html")    # in no site.json any more
        write(self.out / "site.json", [
            {"url": "https://portal.test/", "template": "/#popups", "name": "home-popups", "folder": "home-popups",
             "status": "crawled", "states": 3}])
        this_run = [{"url": "https://portal.test/", "template": "/", "name": "home", "folder": "home", "status": "crawled"}]

        kept = crawler.earlier_pages(self.out, this_run)

        self.assertEqual([(e["folder"], e["kept"]) for e in kept], [("home-popups", "earlier run"), ("old-widget", "earlier run")])
        self.assertEqual(kept[0]["template"], "/#popups", "its earlier entry, as it was")
        self.assertEqual(kept[1]["url"], "https://portal.test/p.html", "a folder no site.json lists: from its report")

    def test_archive_keeps_the_last_versions(self):
        for n in range(4):
            page_folder(self.out, "home", "https://portal.test/")
            self.assertIsNotNone(crawler.archive_page(self.out / "home", keep=2, reason=f"round {n}"))
        self.assertEqual(list((self.out / "home").iterdir()), [], "the page folder is emptied")
        history = crawler.page_history(self.out / "home")
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["reason"], "round 3", "newest first")
        self.assertTrue(str(history[0]["path"]).startswith(str(self.tmp / "portal.history")))
        self.assertIsNone(crawler.archive_page(self.out / "home"), "nothing to archive")

    def test_a_crawl_again_that_did_not_finish_gives_the_earlier_results_back(self):
        # BUG-95: the failed crawl goes to the history, the version archived before it is the page's again.
        for keep in (1, 5):
            shutil.rmtree(self.tmp, ignore_errors=True)
            page_folder(self.out, "home", "https://portal.test/")
            version = crawler.archive_page(self.out / "home", keep=keep, reason="crawled again")
            write(self.out / "home" / "crawl_report.json", {"page": "home", "finished": False, "error": "HTTP 500"})
            restored = crawler.restore_archived(self.out / "home", version, keep=keep)
            self.assertEqual(restored["states"], 3, keep)
            self.assertTrue((self.out / "home" / "scans" / "1.scan.json").exists())
            self.assertFalse((self.out / "home" / "history.json").exists(), "the history's note stays there")
            history = crawler.page_history(self.out / "home")
            self.assertEqual(len(history), 1, keep)
            self.assertIn("HTTP 500", history[0]["reason"], "the failed crawl is kept for failure analysis")
        self.assertIsNone(crawler.restore_archived(self.out / "home", None), "nothing archived: nothing restored")

    def test_a_changed_page_whose_crawl_again_fails_keeps_its_results(self):
        # BUG-95, the site crawl's way in: a page re-checked as changed, then its crawl fails.
        page_folder(self.out, "home", "https://portal.test/")
        previous = json.loads((self.out / "home" / "crawl_report.json").read_text(encoding="utf-8"))

        def changed(browser, config, page_config, folder, run_state, recheck):
            version = crawler.archive_page(folder, reason="changed since the last crawl")
            return {"recheck": "changed", "reason": "its controls changed", "version": str(version)}

        class Failing:
            def __init__(self, browser, config, page_config, folder, **_):
                self.folder = Path(folder)

            def run(self):
                write(self.folder / "crawl_report.json", {"page": "home", "finished": False, "error": "HTTP 503",
                                                          "states": 0, "transitions": 0, "duration_s": 1})
                return {"page": "home", "finished": False, "error": "HTTP 503", "states": 0, "transitions": 0,
                        "duration_s": 1}

        with crawl_patch.object(crawler, "recheck_page", changed), crawl_patch.object(crawler, "PageCrawl", Failing),                 crawl_patch.object(crawler, "_alive", lambda browser: True):
            result = crawler._crawl_page_job(self.config, {"name": "home", "url": "https://portal.test/"},
                                             self.out / "home", crawler.new_run_state(), browser=object(),
                                             recheck=previous)
        self.assertEqual(result["recheck"], "gone")
        self.assertIn("HTTP 503", result["recheck_reason"])
        self.assertTrue(result["report"]["finished"])
        self.assertEqual(json.loads((self.out / "home" / "crawl_report.json").read_text(encoding="utf-8"))["states"], 3)

    def test_find_page_skips_popups_flows_and_journeys(self):
        entries = [
            {"url": "https://portal.test/", "template": "/", "folder": "home", "status": "crawled"},
            {"url": "https://portal.test/", "template": "/#popups", "folder": "home-popups", "status": "crawled"},
            {"url": "https://portal.test/tray", "template": "flow:/tray", "folder": "tray-flow", "flow": True,
             "status": "crawled"},
        ]
        self.assertEqual(crawler.find_page(self.out, "https://portal.test/?utm_source=x", self.config, entries)["folder"],
                         "home")
        self.assertIsNone(crawler.find_page(self.out, "https://portal.test/tray", self.config, entries))

    def test_adopt_scan_replaces_a_known_page_and_adds_a_new_one(self):
        page_folder(self.out, "home", "https://portal.test/", page_type="portal_home", signature=["button|button|"])
        page_folder(self.out, "list", "https://portal.test/list", page_type="portal_list",
                    signature=["link|a|li", "button|button|li"])
        write(self.out / "site.json", [
            {"url": "https://portal.test/", "template": "/", "name": "home", "folder": "home", "status": "crawled",
             "page_type": "portal_home"},
            {"url": "https://portal.test/list", "template": "/list", "name": "list", "folder": "list",
             "status": "crawled", "page_type": "portal_list"}])
        write(self.out / "page_types.json", {"portal_home": {"name": "Home"}, "portal_list": {"name": "List"}})

        staged = self.tmp / "staged" / "page"
        crawler.write_scan_page(staged, scan("https://portal.test/", control("button", "New")), "https://portal.test/",
                                "page", "portal_page", screenshot=b"\x89PNG", config=self.config)
        entry = crawler.adopt_scan(self.out, staged, self.config)
        self.assertEqual(entry["folder"], "home")
        report = json.loads((self.out / "home" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual((report["page"], report["label"], report["page_type"]), ("home", "portal_home", "portal_home"),
                         "the known page keeps its name, label and type (same kinds of controls)")
        self.assertTrue(report["coverage"]["scan_only"])
        self.assertTrue((self.out / "home" / "screenshots" / "1.png").exists())
        self.assertEqual(len(crawler.page_history(self.out / "home")), 1)
        site = {e["folder"]: e for e in json.loads((self.out / "site.json").read_text(encoding="utf-8"))}
        self.assertEqual(site["home"]["states"], 1)

        staged = self.tmp / "staged2" / "page"
        about = scan("https://portal.test/about", control("link", "Mail", tag="a"))
        about["meta"]["title"] = "About Us"
        crawler.write_scan_page(staged, about, "https://portal.test/about", "page", "portal_page", config=self.config)
        entry = crawler.adopt_scan(self.out, staged, self.config)
        # A new page is named after its title (page_names.py), as a crawl's pages are.
        self.assertEqual((entry["folder"], entry["display_name"]), ("about-us", "About Us"))
        types = json.loads((self.out / "page_types.json").read_text(encoding="utf-8"))
        self.assertIn("portal_about-us", types, "a page of no known type is a new type")
        self.assertIn("about-us", {e["folder"] for e in json.loads((self.out / "site.json").read_text(encoding="utf-8"))})
        self.assertTrue((self.out / "coverage.json").exists())

    def test_a_scan_nothing_tells_apart_joins_the_page_of_its_name(self):
        """NEW-324: scans of new addresses whose words and title are another page's take its name and the clash words;
        once they are taken a scan joins the page of its name (its folder, its name kept) - never a counter."""
        write(self.out / "site.json", [])
        folders = []
        for n in range(1, 5):
            url = f"https://portal.test/about/{n}"
            staged = self.tmp / f"staged{n}" / "page"
            about = scan(url, control("link", "Mail", tag="a"))
            about["meta"]["title"] = "About Us"
            crawler.write_scan_page(staged, about, url, "page", "portal_page", config=self.config)
            folders.append(crawler.adopt_scan(self.out, staged, self.config)["folder"])
        self.assertEqual(folders, ["about-us", "about-us-other", "about-us-alternate", "about-us"])
        names = json.loads((self.out / "page_names.json").read_text(encoding="utf-8"))["pages"]
        self.assertEqual({f: e["name"] for f, e in names.items()},
                         {"about-us": "About Us", "about-us-other": "About Us Other",
                          "about-us-alternate": "About Us Alternate"})
        report = json.loads((self.out / "about-us" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual((report["display_name"], report["entry_url"], report["states"]),
                         ("About Us", "https://portal.test/about/1", 2),
                         "it joined the page as one more state: that page's results are not replaced")
        states = json.loads((self.out / "about-us" / "states.json").read_text(encoding="utf-8"))
        self.assertEqual(states[1]["joined_from"], {"url": "https://portal.test/about/4"})
        site = {e["url"]: e["folder"] for e in json.loads((self.out / "site.json").read_text(encoding="utf-8"))}
        self.assertEqual(site["https://portal.test/about/4"], "about-us", "its address is that page's")
        self.assertEqual(len(crawler.page_history(self.out / "about-us")), 1, "the page before the join is kept")

    def headed(self, url, title, heading):
        """A scan-only page folder of url, with its title and one heading in its main part."""
        staged = self.tmp / ("staged-" + url.rsplit("/", 1)[-1] + heading.replace(" ", "")) / "page"
        page = scan(url, control("link", "Mail", tag="a"))
        page["meta"]["title"] = title
        page["elements"].append({"key": "h", "element": {"tag": "h1", "role": "heading", "accessibleName": heading,
                                                         "text": heading, "cssPath": "main > h1",
                                                         "section": {"role": "main"}}})
        crawler.write_scan_page(staged, page, url, "page", "portal_page", config=self.config)
        return staged

    def test_scans_a_heading_tells_apart_are_pages_of_their_own(self):
        """Review of NEW-324: four saved scans of addresses alike, one title, each its own heading (a wizard's
        steps): each is named from its heading and none replaces or joins another page."""
        kept = ("checkout", "checkout-other", "checkout-alternate")     # the name and the clash words taken
        for folder in kept:
            page_folder(self.out, folder, f"https://portal.test/{folder}")
        write(self.out / "site.json", [{"url": f"https://portal.test/{f}", "template": f"/{f}", "folder": f,
                                        "status": "crawled"} for f in kept])
        steps = ("Your details", "Delivery address", "Payment method", "Confirm order")
        folders = [crawler.adopt_scan(self.out, self.headed(f"https://portal.test/checkout/95001{n}", "Checkout", step),
                                      self.config)["folder"]
                   for n, step in enumerate(steps, 10)]
        self.assertEqual(folders, ["checkout-your-details", "checkout-delivery-address", "checkout-payment-method",
                                   "checkout-confirm-order"], "each named from its heading")
        for folder, n in zip(folders, range(10, 14)):
            report = json.loads((self.out / folder / "crawl_report.json").read_text(encoding="utf-8"))
            self.assertEqual((report["entry_url"], report.get("states")), (f"https://portal.test/checkout/95001{n}", 1))
        for folder in kept:
            self.assertEqual(crawler.page_history(self.out / folder), [], f"{folder}: nothing replaced or joined")
            self.assertEqual(json.loads((self.out / folder / "crawl_report.json").read_text(encoding="utf-8"))
                             ["entry_url"], f"https://portal.test/{folder}")

    def test_an_address_its_words_do_not_tell_apart_is_scanned_and_named_from_its_title(self):
        """Review of NEW-324: addresses that differ only in a record's number (/orders/9500126) are pages a person can
        tell apart by their title or heading: the crawl scans the new one first and names it from that word - also
        the address a person asked for (level 0) - and only a page nothing tells apart joins the page its words name
        (its scan one more state), never a folder with a counter."""
        import crawl_url
        pages = {"https://portal.test/orders/9500126": ("Orders", "Forecast"),
                 "https://portal.test/orders/9500127": ("Orders", "Forecast")}
        config = self.config
        headed = self.headed

        class Done:
            def __init__(self, report):
                self.value = {"report": report}

            def result(self):
                return self.value

        class Pool:
            """The browser's stand-in: a page's scan written as the crawler writes one (scan only)."""
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def submit(self, site_config, page_config, folder, run_state):
                title, heading = pages[page_config["url"]]
                staged = headed(page_config["url"], title, heading)
                folder = Path(folder)
                shutil.rmtree(folder, ignore_errors=True)
                shutil.copytree(staged, folder)
                report = json.loads((folder / "crawl_report.json").read_text(encoding="utf-8"))
                return Done({**report, "finished": True})

        for folder in ("orders", "orders-other", "orders-alternate"):
            page_folder(self.out, folder, f"https://portal.test/{folder}")
        write(self.out / "site.json", [{"url": f"https://portal.test/{f}", "template": f"/{f}", "folder": f,
                                        "status": "crawled"} for f in ("orders", "orders-other", "orders-alternate")])
        lines = []
        with mock.patch.object(crawl_url, "PagePool", Pool), mock.patch.object(crawl_url, "log", lines.append):
            written = crawler.crawl_url(config, self.out, "https://portal.test/orders/9500126", scan_only=True)
            self.assertEqual([e["folder"] for e in written], ["orders-forecast"], lines)
            self.assertTrue((self.out / "orders-forecast" / "crawl_report.json").is_file(), "crawled: a page of its own")
            again = crawler.crawl_url(config, self.out, "https://portal.test/orders/9500127", scan_only=True)
        self.assertEqual([e["folder"] for e in again], ["orders-forecast"], lines)
        self.assertTrue(any("nothing in its address, title or headings tells it apart from the page orders-forecast"
                            in line for line in lines), lines)
        for folder in ("orders", "orders-other", "orders-alternate"):
            self.assertEqual(crawler.page_history(self.out / folder), [], f"{folder} is not touched")
        states = json.loads((self.out / "orders-forecast" / "states.json").read_text(encoding="utf-8"))
        self.assertEqual([s.get("joined_from") for s in states], [None, {"url": "https://portal.test/orders/9500127"}],
                         "nothing tells it apart: its scan joined that page")
        self.assertFalse([p.name for p in self.out.iterdir() if p.is_dir() and any(c.isdigit() for c in p.name)])

    def test_a_scan_added_as_a_state_keeps_the_pages_states(self):
        page_folder(self.out, "home", "https://portal.test/", page_type="portal_home")
        write(self.out / "home" / "states.json", [{"n": 1, "state_id": "aaa", "scan": "scans/1.scan.json",
                                                   "reached_by": None},
                                                  {"n": 2, "state_id": "bbb", "scan": "scans/2.scan.json",
                                                   "reached_by": 7}])
        write(self.out / "home" / "transitions.json", [{"id": 7, "from": 1, "to": 2}])
        write(self.out / "site.json", [{"url": "https://portal.test/", "template": "/", "name": "home", "folder": "home",
                                        "status": "crawled", "page_type": "portal_home", "states": 2}])

        # The page with a popup open: a state the crawl does not have.
        staged = self.tmp / "staged" / "page"
        crawler.write_scan_page(staged, scan("https://portal.test/", control("button", "Old"),
                                             control("dialog", "Sign up for 10% off", tag="div")),
                                "https://portal.test/", "page", "portal_page", screenshot=b"\x89PNG", config=self.config,
                                source="tab")
        added = crawler.add_scan_state(self.out, staged, self.config, reason="popup open")
        self.assertEqual((added["added"], added["n"], added["entry"]["folder"]), (True, 3, "home"))
        states = json.loads((self.out / "home" / "states.json").read_text(encoding="utf-8"))
        self.assertEqual([s["n"] for s in states], [1, 2, 3], "the page keeps its states")
        self.assertEqual((states[2]["scan"], states[2]["screenshot"], states[2]["reached_by"]),
                         ("scans/3.scan.json", "screenshots/3.png", None))
        self.assertEqual(states[2]["added_by"]["source"], "tab")
        self.assertTrue((self.out / "home" / "scans" / "3.scan.json").exists())
        self.assertTrue((self.out / "home" / "scans" / "1.scan.json").exists())
        self.assertEqual(json.loads((self.out / "home" / "transitions.json").read_text(encoding="utf-8")),
                         [{"id": 7, "from": 1, "to": 2}], "transitions kept")
        report = json.loads((self.out / "home" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual((report["states"], report["added_states"][0]["n"]), (3, 3))
        site = {e["folder"]: e for e in json.loads((self.out / "site.json").read_text(encoding="utf-8"))}
        self.assertEqual(site["home"]["states"], 3)
        history = crawler.page_history(self.out / "home")
        self.assertEqual((len(history), history[0]["reason"]), (1, "popup open"), "a copy of the page before")
        self.assertTrue((Path(history[0]["path"]) / "states.json").exists())

        # The same state again: nothing added.
        again = self.tmp / "staged2" / "page"
        crawler.write_scan_page(again, scan("https://portal.test/", control("button", "Old"),
                                           control("dialog", "Sign up for 10% off", tag="div")),
                                "https://portal.test/", "page", "portal_page", config=self.config)
        same = crawler.add_scan_state(self.out, again, self.config)
        self.assertEqual((same["added"], same["same_as"]), (False, 3))
        self.assertEqual(len(json.loads((self.out / "home" / "states.json").read_text(encoding="utf-8"))), 3)

        unknown = self.tmp / "staged3" / "page"
        crawler.write_scan_page(unknown, scan("https://portal.test/new", control("button", "X")),
                                "https://portal.test/new", "page", "portal_page", config=self.config)
        with self.assertRaisesRegex(ValueError, "no page"):
            crawler.add_scan_state(self.out, unknown, self.config)

    def test_states_removed_by_hand_and_the_others_numbered_again(self):
        page_folder(self.out, "home", "https://portal.test/", page_type="portal_home")
        for n, name in ((2, "Two"), (3, "Three")):
            write(self.out / "home" / "scans" / f"{n}.scan.json", scan("https://portal.test/", control("button", name)))
            write(self.out / "home" / "scans" / f"{n}.pruned.json", {"n": n})
        (self.out / "home" / "screenshots").mkdir(parents=True, exist_ok=True)
        for n in (1, 2, 3):
            (self.out / "home" / "screenshots" / f"{n}.jpg").write_bytes(f"shot {n}".encode())
        write(self.out / "home" / "states.json", [
            {"n": 1, "state_id": "aaa", "scan": "scans/1.scan.json", "screenshot": "screenshots/1.jpg", "reached_by": None},
            {"n": 2, "state_id": "bbb", "scan": "scans/2.scan.json", "screenshot": "screenshots/2.jpg", "reached_by": 7},
            {"n": 3, "state_id": "ccc", "scan": "scans/3.scan.json", "screenshot": "screenshots/3.jpg", "reached_by": 8}])
        write(self.out / "home" / "transitions.json", [{"id": 7, "from_state": "aaa", "to_state": "bbb"},
                                                       {"id": 8, "from_state": "bbb", "to_state": "ccc"},
                                                       {"id": 9, "from_state": "ccc", "to_state": "aaa"}])
        write(self.out / "site.json", [{"url": "https://portal.test/", "template": "/", "name": "home", "folder": "home",
                                        "status": "crawled", "page_type": "portal_home", "states": 3}])

        # A sign-in screen recorded as states 1 and 2: state 3 is the page, now state 1.
        result = crawler.remove_states(self.out, "home", [1, 2], self.config, reason="sign-in screens")
        self.assertEqual((result["removed"], result["renumbered"], result["states"]), ([1, 2], {3: 1}, 1))
        states = json.loads((self.out / "home" / "states.json").read_text(encoding="utf-8"))
        self.assertEqual([(s["n"], s["state_id"], s["scan"], s["screenshot"], s["reached_by"]) for s in states],
                         [(1, "ccc", "scans/1.scan.json", "screenshots/1.jpg", None)],
                         "its files renamed with it; the transition that reached it was tried in a state removed")
        self.assertEqual((self.out / "home" / "screenshots" / "1.jpg").read_bytes(), b"shot 3")
        self.assertEqual(sorted(p.name for p in (self.out / "home" / "scans").iterdir() if p.name.endswith(".json")),
                         ["1.pruned.json", "1.scan.json"])
        self.assertIn("Three", (self.out / "home" / "scans" / "1.pruned.json").read_text(encoding="utf-8"),
                      "cleaned again from the scan of the state now 1 (was 3)")
        self.assertEqual(json.loads((self.out / "home" / "transitions.json").read_text(encoding="utf-8")),
                         [{"id": 9, "from_state": "ccc", "to_state": None, "to_removed": "aaa"}])
        report = json.loads((self.out / "home" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual((report["states"], report["transitions"], report["removed_states"][0]["n"]), (1, 1, [1, 2]))
        self.assertIn("button|button|", report["page_signature"], "state 1 changed: its signature")
        site = {e["folder"]: e for e in json.loads((self.out / "site.json").read_text(encoding="utf-8"))}
        self.assertEqual(site["home"]["states"], 1)
        self.assertEqual(len(crawler.page_history(self.out / "home")), 1, "the page before is in its history")

        with self.assertRaisesRegex(ValueError, "one state at least"):
            crawler.remove_states(self.out, "home", [1], self.config)
        with self.assertRaisesRegex(ValueError, "no state 4"):
            crawler.remove_states(self.out, "home", [4], self.config)

    def test_a_page_removed_by_hand_leaves_the_site_and_is_kept_in_its_history(self):
        page_folder(self.out, "home", "https://portal.test/", page_type="portal_home")
        page_folder(self.out, "login", "https://auth.test/login", page_type="portal_login")
        write(self.out / "site.json", [
            {"url": "https://portal.test/", "template": "/", "name": "home", "folder": "home", "status": "crawled"},
            {"url": "https://auth.test/login", "template": "/login", "name": "login", "folder": "login",
             "status": "crawled"}])
        write(self.out / crawler.PAGE_SUMMARY_FILE, {"home": {"links_to": ["login"]}, "login": {"links_to": ["home"]}})
        result = crawler.remove_page(self.out, "login", reason="another widget's sign-in")
        self.assertEqual((result["removed"], result["url"]), ("login", "https://auth.test/login"))
        self.assertFalse((self.out / "login").exists())
        self.assertEqual([e["folder"] for e in json.loads((self.out / "site.json").read_text(encoding="utf-8"))],
                         ["home"])
        self.assertEqual(json.loads((self.out / crawler.PAGE_SUMMARY_FILE).read_text(encoding="utf-8")),
                         {"home": {"links_to": []}})
        self.assertEqual(len(crawler.page_history(self.out / "login")), 1, "its results are in its history")
        with self.assertRaises(FileNotFoundError):
            crawler.remove_page(self.out, "login")
        with self.assertRaises(FileNotFoundError):
            crawler.remove_page(self.out, "..")

    def test_a_scan_replaces_one_state_and_keeps_the_others(self):
        page_folder(self.out, "home", "https://portal.test/", page_type="portal_home")
        write(self.out / "home" / "scans" / "2.scan.json", scan("https://portal.test/", control("button", "Two")))
        write(self.out / "home" / "states.json", [{"n": 1, "state_id": "aaa", "scan": "scans/1.scan.json",
                                                   "reached_by": None, "path": []},
                                                  {"n": 2, "state_id": "bbb", "scan": "scans/2.scan.json",
                                                   "screenshot": "screenshots/2.png", "reached_by": 7, "depth": 1,
                                                   "path": [{"transition": 7, "from_state": "aaa", "to_state": "bbb"}]}])
        (self.out / "home" / "screenshots").mkdir(parents=True)
        (self.out / "home" / "screenshots" / "2.png").write_bytes(b"old")
        write(self.out / "home" / "transitions.json", [{"id": 7, "from_state": "aaa", "to_state": "bbb"},
                                                       {"id": 8, "from_state": "bbb", "to_state": "aaa"}])
        write(self.out / "site.json", [{"url": "https://portal.test/", "template": "/", "name": "home", "folder": "home",
                                        "status": "crawled", "page_type": "portal_home", "states": 2}])

        staged = self.tmp / "staged" / "page"
        crawler.write_scan_page(staged, scan("https://portal.test/", control("button", "Two"),
                                             control("button", "Order 123")),
                                "https://portal.test/", "page", "portal_page", screenshot=b"\x89PNG", config=self.config,
                                source="tab")
        new_id = json.loads((staged / "states.json").read_text(encoding="utf-8"))[0]["state_id"]
        replaced = crawler.replace_scan_state(self.out, staged, self.config, 2, reason="order number shown")
        self.assertEqual((replaced["replaced"], replaced["n"], replaced["state_id"]), (True, 2, new_id))

        states = json.loads((self.out / "home" / "states.json").read_text(encoding="utf-8"))
        self.assertEqual([(s["n"], s["state_id"]) for s in states], [(1, "aaa"), (2, new_id)], "state 1 untouched")
        self.assertEqual((states[1]["scan"], states[1]["screenshot"], states[1]["reached_by"], states[1]["depth"]),
                         ("scans/2.scan.json", "screenshots/2.png", 7, 1), "it keeps its number and how it is reached")
        self.assertEqual(states[1]["path"][0]["to_state"], new_id)
        self.assertEqual(states[1]["replaced_by"]["source"], "tab")
        names = [e["element"]["accessibleName"] for e in
                 json.loads((self.out / "home" / "scans" / "2.scan.json").read_text(encoding="utf-8"))["elements"]]
        self.assertIn("Order 123", names, "the new scan")
        self.assertEqual((self.out / "home" / "screenshots" / "2.png").read_bytes(), b"\x89PNG")
        self.assertEqual(json.loads((self.out / "home" / "scans" / "1.scan.json").read_text(encoding="utf-8"))
                         ["elements"][0]["key"], "old")
        transitions = json.loads((self.out / "home" / "transitions.json").read_text(encoding="utf-8"))
        self.assertEqual([(t["from_state"], t["to_state"]) for t in transitions], [("aaa", new_id), (new_id, "aaa")],
                         "transitions name the state by its new id")
        report = json.loads((self.out / "home" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual((report["replaced_states"][0]["n"], report["replaced_states"][0]["was"]), (2, "bbb"))
        self.assertEqual(report["page_signature"], ["button|button|"], "state 2: the page's signature kept")
        history = crawler.page_history(self.out / "home")
        self.assertEqual((len(history), history[0]["reason"]), (1, "order number shown"))

        # A scan of state 1 cannot replace state 2: the page has that state already.
        same = self.tmp / "staged2" / "page"
        crawler.write_scan_page(same, scan("https://portal.test/", control("button", "Two"),
                                           control("button", "Order 123")),
                                "https://portal.test/", "page", "portal_page", config=self.config)
        self.assertEqual(crawler.replace_scan_state(self.out, same, self.config, 1)["same_as"], 2)
        with self.assertRaisesRegex(ValueError, "no state 5"):
            crawler.replace_scan_state(self.out, staged.parent.parent / "staged2" / "page", self.config, 5)

        # State 1 replaced: the page's signature is the new scan's.
        first = self.tmp / "staged3" / "page"
        crawler.write_scan_page(first, scan("https://portal.test/", control("link", "Home", tag="a")),
                                "https://portal.test/", "page", "portal_page", config=self.config)
        crawler.replace_scan_state(self.out, first, self.config, 1)
        report = json.loads((self.out / "home" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["page_signature"], crawler.page_signature(
            json.loads((first / "scans" / "1.scan.json").read_text(encoding="utf-8"))))

    def test_new_page_folder_never_takes_another_pages_folder(self):
        (self.out / "about").mkdir(parents=True)
        # RUL-01: told apart by a word of its URL (its query's name), never a number.
        self.assertEqual(crawler.new_page_folder(self.out, "https://portal.test/about?sort=1"), "about-sort")
        # a one-letter parameter name is a letter suffix, not a word (NEW-99): a clash word instead
        self.assertEqual(crawler.new_page_folder(self.out, "https://portal.test/about?x=1"), "about-other")
        self.assertEqual(crawler.new_page_folder(self.out, "https://portal.test/"), "home")


class CrawlUrlTests(CrawlTestCase):
    def test_scan_only_then_crawl_again_with_history(self):
        config = self.config(pages=[])
        out = self.tmp / "fixture"
        written = crawler.crawl_url(config, out, f"{self.base}/nav.html", scan_only=True, browser=self.browser)
        self.assertEqual([(e["folder"], e["states"], e["light"]) for e in written], [("nav-html", 1, True)])
        report = json.loads((out / "nav-html" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertIn("scan only (asked)", report["limits_hit"])
        self.assertTrue((out / "nav-html" / "screenshots" / "1.jpg").exists(), "a scan keeps its screenshot (JPEG)")

        staged = crawler.crawl_url(config, self.tmp / "staging", f"{self.base}/nav.html", name="page",
                                   scan_only=True, browser=self.browser)
        self.assertEqual(staged[0]["folder"], "page", "--name names a new page's folder")

        written = crawler.crawl_url(config, out, f"{self.base}/nav.html", depth=1, browser=self.browser)
        folders = [e["folder"] for e in written]
        self.assertEqual(folders[0], "nav-html", "the known page, crawled again")
        self.assertFalse(written[0]["light"])
        self.assertIn("nav2-html", folders, "a new linked page (level 1)")
        self.assertEqual(len(crawler.page_history(out / "nav-html")), 1, "the scan-only version is in the history")

    def test_a_crawl_again_that_fails_keeps_the_pages_results(self):
        # BUG-95: a known page whose crawl again fails (now HTTP 404) keeps its good results; its entry says so.
        out = self.tmp / "fixture"
        page_folder(out, "gone-html", f"{self.base}/gone.html")
        written = crawler.crawl_url(self.config(pages=[]), out, f"{self.base}/gone.html", browser=self.browser)
        self.assertEqual(written[0]["status"], "crawled", written[0])
        self.assertIn("recrawl_error", written[0])
        report = json.loads((out / "gone-html" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["states"], 3, "the earlier results are the page's again")
        self.assertEqual(len(crawler.page_history(out / "gone-html")), 1, "the failed crawl is in the history")


class PageRecorderTests(CrawlTestCase):
    def test_records_actions_and_scans_each_page(self):
        out, scans = self.tmp / "rec", self.tmp / "scans"
        script = [{"do": "fill", "selector": "#q", "value": "memos"}, {"do": "press", "selector": "#q", "value": "Enter"},
                  {"do": "wait", "value": 1000}, {"do": "click", "selector": "text=Back to start"},
                  {"do": "wait", "value": 1000}]
        file = page_recorder.record(f"{self.base}/nav.html", out, "TC 1 Search", app="fixture", scans_dir=scans,
                                    playwright=self.playwright,
                                    headless=True, script=script)
        recording = json.loads(Path(file).read_text(encoding="utf-8"))
        self.assertEqual(recording["tool"], "recorder")
        types = [e["type"] for e in recording["events"]]
        self.assertEqual(types[0], "goto")
        self.assertIn("fill", types)
        self.assertIn("press", types)
        fill = next(e for e in recording["events"] if e["type"] == "fill")
        self.assertEqual((fill["value"], fill["element"]["id"]), ("memos", "q"))
        self.assertEqual([e["seq"] for e in recording["events"]], list(range(1, len(types) + 1)))
        self.assertNotIn("goto", types[1:], "the pages after Enter / the link were caused by them")
        listed = json.loads((scans / "scans.json").read_text(encoding="utf-8"))["scans"]
        self.assertEqual(len(listed), 2, "one scan per page opened (nav.html once, though opened twice)")
        self.assertTrue((scans / listed[0]["folder"] / "scans" / "1.scan.json").exists())
        journey = recording_reader.recording_journey(recording, {"app": "fixture", "start_url": self.base + "/"}, "tc1")
        self.assertIsNotNone(journey, "the recording reads as a crawler journey")

    def test_double_click_and_upload_merge(self):
        rec = page_recorder.Recorder(context=None, app="a", scenario="s", out_dir=self.tmp)
        rec._append({"type": "click", "tabId": 1, "ts": 1000, "element": {"cssPath": "div > b"}})
        rec._append({"type": "dblclick", "tabId": 1, "ts": 1200, "element": {"cssPath": "div > b"}})
        rec._append({"type": "click", "tabId": 1, "ts": 2000, "element": {"cssPath": "label"}})
        rec._append({"type": "upload", "tabId": 1, "ts": 3000, "files": ["a.pdf"], "element": {"cssPath": "input"}})
        self.assertEqual([e["type"] for e in rec.events], ["dblclick", "click"])
        self.assertEqual(rec.events[1]["upload"]["files"], ["a.pdf"])
        self.assertEqual([e["seq"] for e in rec.events], [1, 2])
        self.assertEqual(page_recorder.screen_key("https://x.test/a/b?q=1#/route?z"), "https://x.test/a/b#/route")

    def test_a_page_scan_folder_carries_no_record_id(self):
        # NEW-173: a recording's page scan is kept in a folder named by its URL's words, a record's ID left out.
        class NoBrowser:
            class chromium:
                @staticmethod
                def launch(**_):
                    raise RuntimeError("no browser in this test")

        rec = page_recorder.Recorder(context=None, app="a", scenario="s", out_dir=self.tmp, scans_dir=self.tmp / "sc")
        uuid = "3f2b8c1e-9a4d-4e7b-8c2f-1a2b3c4d5e6f"
        for url in (f"https://x.test/items/{uuid}/history", "https://x.test/orders/90011234#/items/12345678"):
            rec.scan_queue.append((page_recorder.screen_key(url), url))
        names = [rec.scan_pending(NoBrowser).name for _ in range(2)]
        self.assertEqual(["01-items_history", "02-orders_items"], names)


if __name__ == "__main__":
    unittest.main()
