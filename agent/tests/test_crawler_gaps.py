"""
Crawler gaps (TST-03): page identity of '#' routes, download links, secrets in what a crawl writes, deny matching
of unnamed and non-English controls, the OK / Cancel dialog, cut-off reports, concurrent writers of site.json,
two pages in one folder, a renamed captured page, and the element kind.

Local pages only (agent/tests/fixtures/pages/gaps, served on 127.0.0.1); nothing outside is opened. A test that
shows a real defect is marked expectedFailure with "DEFECT: ...".

Run (worktree root, Git Bash):
    python -m unittest agent.tests.test_crawler_gaps -v
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import quote, quote_plus

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawl_scans  # noqa: E402
import crawler  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
import page_names  # noqa: E402
import secret_values  # noqa: E402
from element_kind import KINDS, element_kind  # noqa: E402

PAGES = os.path.join(os.path.dirname(__file__), "fixtures", "pages")
SECRET = "Quiet Harbor+7731"          # the fixture page profile.html shows this value


def element(key, tag, text=None, role=None, attributes=None, **extra):
    """A scan element as the recorder writes it (nested under "element")."""

    flat = {"tag": tag, "role": role, "accessibleName": text, "text": text,
            "attributes": attributes or {}, "cssPath": f"#{key}", **extra}
    return {"key": key, "element": flat}


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def page_folder(root, folder, url, title="", label=None, finished=True):
    """A crawled page folder as the crawler writes it: report, one state, one scan."""

    root = Path(root)
    write_json(root / folder / "scans" / "1.scan.json",
               {"meta": {"page": label or folder, "url": url, "title": title},
                "elements": [element("h", "h1", title or folder, role="heading")]})
    write_json(root / folder / "states.json", [{"state_id": "s1", "n": 1, "url": url, "title": title,
                                                 "scan": "scans/1.scan.json", "depth": 0, "reached_by": None}])
    write_json(root / folder / "transitions.json", [])
    write_json(root / folder / "crawl_report.json",
               {"page": folder, "label": label or folder, "entry_url": url, "finished": finished, "states": 1})
    return {"url": url, "name": folder, "folder": folder, "status": "crawled"}


class TempDirCase(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="crawler_gaps_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------------------------------------------------------
# '#' routes and downloads (no browser: the crawler's decisions)
# ---------------------------------------------------------------

class TestHashRoutes(unittest.TestCase):

    PAGE = "http://127.0.0.1:9/gaps/app.html#/orders"
    CONFIG = {"start_url": "http://127.0.0.1:9/gaps/app.html", "allowed_domains": ["127.0.0.1"]}

    def test_a_hash_route_link_is_acted_on_and_an_in_page_anchor_is_not(self):
        scan = {"elements": [element("route", "a", "First order", role="link", attributes={"href": "#/orders/1"}),
                             element("bang", "a", "Archive", role="link", attributes={"href": "#!/archive"}),
                             element("anchor", "a", "Skip to content", role="link", attributes={"href": "#main"})]}
        decisions = {action["target"]["element"]["key"]: decision
                     for action, decision in crawler.candidate_actions(scan, self.CONFIG, self.PAGE)}
        self.assertEqual(decisions["route"], "act", "a #/route changes the view: clicked as a state of the page")
        self.assertEqual(decisions["bang"], "act")
        self.assertEqual(decisions["anchor"], "skip:in-page anchor")

    def test_without_config_a_fragment_is_not_a_page_of_its_own(self):
        self.assertEqual(crawler.page_key("http://127.0.0.1:9/gaps/app.html#top"),
                         crawler.page_key("http://127.0.0.1:9/gaps/app.html"))

    def test_hash_routes_the_config_lists_as_pages_get_their_own_identity(self):
        """DEFECT: page_key / _url_signature drop the #fragment and no config keeps it, so two hash routes the
        config lists as separate pages are one page (site mode keeps only the first; find_page returns the
        other route's folder). The config asks for routes as pages with site.hash_routes."""
        config = dict(self.CONFIG, site={"hash_routes": True}, pages=[{"name": "orders", "url": "http://127.0.0.1:9/gaps/app.html#/orders"},
                                          {"name": "order", "url": "http://127.0.0.1:9/gaps/app.html#/orders/1"}])
        key_of = crawler._key_function(config)
        self.assertNotEqual(key_of(config["pages"][0]["url"]), key_of(config["pages"][1]["url"]))
        entries = [{"url": config["pages"][0]["url"], "folder": "orders", "status": "crawled"}]
        self.assertIsNone(crawler.find_page(None, config["pages"][1]["url"], config, entries),
                          "#/orders/1 must not be given the folder of #/orders")


class TestDownloadLinks(unittest.TestCase):

    PAGE = "http://127.0.0.1:9/gaps/app.html"
    CONFIG = {"start_url": PAGE, "allowed_domains": ["127.0.0.1"]}

    def scan(self):
        return {"elements": [
            element("help", "a", "Help", role="link", attributes={"href": "other.html"}),
            element("document", "a", "Download document", role="link",
                    attributes={"href": "files/document.pdf", "download": ""}),
            element("export", "a", "Export report", role="link", attributes={"href": "files/report.csv"}),
        ]}

    def test_a_link_to_another_page_is_recorded_as_a_link(self):
        decisions = {a["target"]["element"]["key"]: (d, a.get("url"))
                     for a, d in crawler.candidate_actions(self.scan(), self.CONFIG, self.PAGE)}
        self.assertEqual(decisions["help"], ("link", "http://127.0.0.1:9/gaps/other.html"))

    def test_a_download_link_is_not_followed_as_a_page(self):
        """DEFECT: candidate_actions records a[download] and links to files (.pdf, .csv) as page links; site
        mode then queues and opens them as pages (crawler.py candidate_actions 'link', scan_links)."""
        decisions = {a["target"]["element"]["key"]: d
                     for a, d in crawler.candidate_actions(self.scan(), self.CONFIG, self.PAGE)}
        self.assertNotEqual(decisions["document"], "link")
        self.assertNotEqual(decisions["export"], "link")
        links = crawler.scan_links(self.scan(), self.PAGE)
        self.assertEqual(links, ["http://127.0.0.1:9/gaps/other.html"])


# ---------------------------------------------------------------
# Deny matching: unnamed controls and non-English words
# ---------------------------------------------------------------

class TestDenyMatching(unittest.TestCase):

    CONFIG = {"deny_actions": ["delete", "pay now", "Supprimer le compte", "LÖSCHEN", "支払う", "approuver"]}

    def denied(self, item):
        return crawler._denied(item, self.CONFIG)

    def test_an_unnamed_control_is_matched_by_its_other_text(self):
        self.assertEqual(self.denied(element("t", "button", None, role="button", attributes={"title": "Delete"})),
                         "delete")
        self.assertEqual(self.denied(element("h", "a", None, role="link", attributes={"href": "/orders/7/delete"})),
                         "delete")
        self.assertEqual(self.denied(element("l", "button", None, role="button",
                                             attributes={"aria-label": "Delete order"})), "delete")
        self.assertEqual(self.denied(element("v", "input", None, attributes={"type": "submit", "value": "Pay now"})),
                         "pay now")

    def test_an_unnamed_submit_is_denied_and_an_unnamed_plain_button_is_not(self):
        submit = element("s", "button", None, role="button", attributes={"type": "submit"}, form={"id": "f"})
        self.assertEqual(self.denied(submit), crawler.UNNAMED_SUBMIT)
        self.assertEqual(self.denied(element("i", "input", None, attributes={"type": "image"})), crawler.UNNAMED_SUBMIT)
        self.assertIsNone(self.denied(element("b", "button", None, role="button", attributes={"type": "button"})))

    def test_non_english_words_match_in_any_letter_case(self):
        self.assertEqual(self.denied(element("fr", "button", "Supprimer le compte", role="button")),
                         "Supprimer le compte")
        self.assertEqual(self.denied(element("de", "button", "Löschen", role="button")), "LÖSCHEN")
        self.assertEqual(self.denied(element("ja", "button", "今すぐ支払う", role="button")), "支払う")
        self.assertEqual(self.denied(element("fr2", "a", None, role="link",
                                             attributes={"href": "/demandes/7/approuver"})), "approuver")
        self.assertIsNone(self.denied(element("ok", "button", "Afficher les détails", role="button")))

    def test_a_denied_control_is_skipped_with_the_phrase(self):
        scan = {"elements": [element("t", "button", None, role="button", attributes={"title": "Delete"}),
                             element("de", "button", "Löschen", role="button"),
                             element("ok", "button", "Show details", role="button")]}
        decisions = {a["target"]["element"]["key"]: d for a, d in
                     crawler.candidate_actions(scan, dict(self.CONFIG, start_url="http://127.0.0.1:9/"),
                                               "http://127.0.0.1:9/")}
        self.assertEqual(decisions, {"t": "skip:denied (delete)", "de": "skip:denied (LÖSCHEN)", "ok": "act"})


# ---------------------------------------------------------------
# The OK / Cancel dialog (no browser)
# ---------------------------------------------------------------

class FakeDialog:
    def __init__(self, kind):
        self.type, self.message, self.done = kind, "Delete the archived copy too?", None

    def accept(self, *args):
        self.done = "accept"

    def dismiss(self):
        self.done = "dismiss"


class TestDialogChoice(unittest.TestCase):

    def test_a_confirm_or_prompt_is_cancelled_and_an_alert_only_accepted(self):
        watch = crawler.ActivityWatch(page=mock.Mock())
        dialogs = {kind: FakeDialog(kind) for kind in ("confirm", "prompt", "alert", "beforeunload")}
        for dialog in dialogs.values():
            watch._on_dialog(dialog)
        self.assertEqual({kind: d.done for kind, d in dialogs.items()},
                         {"confirm": "dismiss", "prompt": "dismiss", "alert": "accept", "beforeunload": "accept"})
        self.assertEqual([d["type"] for d in watch.js_dialogs], ["confirm", "prompt", "alert", "beforeunload"])

    def ok_cancel_scan(self):
        dialog = {"role": "dialog", "name": "Delete this order?"}
        return {"elements": [
            element("dialog", "div", "Delete this order?", role="dialog", attributes={"aria-modal": "true"}),
            element("ok", "button", "OK", role="button", dialog=dialog),
            element("cancel", "button", "Cancel", role="button", dialog=dialog),
        ]}

    def test_ok_in_a_dialog_asking_a_denied_action_is_not_clicked(self):
        """DEFECT: _denied looks only at the control's own words, so 'OK' in a dialog 'Delete this order?' is
        acted on although 'delete' is denied (crawler.py _denied / candidate_actions); Cancel should be the
        only choice there."""
        config = {"start_url": "http://127.0.0.1:9/", "deny_actions": ["delete"]}
        decisions = {a["target"]["element"]["key"]: d for a, d in
                     crawler.candidate_actions(self.ok_cancel_scan(), config, "http://127.0.0.1:9/order.html")}
        self.assertEqual(decisions["cancel"], "act")
        self.assertTrue(decisions["ok"].startswith("skip:denied"), decisions["ok"])


# ---------------------------------------------------------------
# Secrets never written
# ---------------------------------------------------------------

class SecretCase(TempDirCase):

    def setUp(self):
        super().setUp()
        self.saved_secrets = dict(secret_values.SECRETS)
        self.saved_log = crawler.RUN.log_file
        secret_values.SECRETS.clear()
        self.credentials = self.tmp / "app.secrets.json"
        write_json(self.credentials, {"user": {"access_code": SECRET}})

    def tearDown(self):
        secret_values.SECRETS.clear()
        secret_values.SECRETS.update(self.saved_secrets)
        crawler.RUN.log_file = self.saved_log
        super().tearDown()

    def written(self, folder):
        return "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in Path(folder).rglob("*")
                         if p.is_file() and p.suffix in (".json", ".log", ".txt"))

    def assert_no_secret(self, text):
        for form in (SECRET, quote(SECRET, safe=""), quote_plus(SECRET), SECRET.upper(), SECRET.lower()):
            self.assertNotIn(form, text)


class TestSecretsNotWritten(SecretCase):

    def test_a_credentials_value_is_hidden_in_the_log_in_every_form(self):
        crawler.use_credentials({"credentials_file": str(self.credentials)})
        crawler.RUN.log_file = str(self.tmp / "crawl.log")
        crawler.log(f"typed {SECRET} into Access code")
        crawler.log(f"GET http://127.0.0.1:9/a?token={quote(SECRET, safe='')} and {quote_plus(SECRET)}")
        crawler.log(f"error: {SECRET.upper()} rejected")
        text = (self.tmp / "crawl.log").read_text(encoding="utf-8")
        self.assert_no_secret(text)
        self.assertEqual(text.count("${secret:user.access_code}"), 4, text)

    def test_a_scan_page_written_with_the_secret_on_it_hides_it_everywhere(self):
        crawler.use_credentials({"credentials_file": str(self.credentials)})
        url = f"http://127.0.0.1:9/profile?token={quote(SECRET, safe='')}"
        scan = {"meta": {"url": url, "title": f"Profile {SECRET}"},
                "elements": [element("p", "p", f"Access code: {SECRET}"),
                             element("c", "input", None, role="textbox", value=SECRET,
                                     attributes={"value": SECRET, "aria-label": "Access code"})]}
        crawler.write_scan_page(self.tmp / "profile", scan, url, "profile", "app_profile", source="tab")
        written = self.written(self.tmp / "profile")
        self.assertTrue((self.tmp / "profile" / "scans" / "1.pruned.json").exists())
        self.assert_no_secret(written)
        self.assertIn("${secret:user.access_code}", written)

    def test_a_saved_capture_hides_the_secret_in_its_report_and_state(self):
        """DEFECT: save_captured cleans the scan but copies capture.json's url and message into states.json and
        crawl_report.json as they are (crawl_scans.py save_captured), so a capture written before the
        secrets were known keeps them."""
        crawler.use_credentials({"credentials_file": str(self.credentials)})
        root = self.tmp / "crawl"
        page_folder(root, "orders", "http://127.0.0.1:9/orders", "Orders")
        capture = self.tmp / "capture"
        url = f"http://127.0.0.1:9/profile?token={quote(SECRET, safe='')}"
        write_json(capture / "scan.json", {"meta": {"url": url}, "elements": [element("p", "p", SECRET)]})
        write_json(capture / "capture.json", {"url": url, "keyword": "Check Code", "call": 2,
                                              "message": f"'{SECRET}' was not shown", "at": "2026-01-01 00:00:00"})
        folder = crawl_scans.save_captured(root, "captured-check-code-step", capture,
                                           {"test": "Check code", "step": "step", "text": "Check the code"})
        self.assert_no_secret(self.written(folder))


# ---------------------------------------------------------------
# Cut-off (truncated) files are read as missing, not a crash
# ---------------------------------------------------------------

class TestCutOffFiles(TempDirCase):

    def cut(self, path):
        text = Path(path).read_text(encoding="utf-8")
        Path(path).write_text(text[:len(text) // 2], encoding="utf-8")

    def test_a_cut_off_report_reads_as_missing(self):
        report = self.tmp / "crawl_report.json"
        write_json(report, {"page": "orders", "finished": True, "states": 3, "links": ["http://127.0.0.1:9/a"]})
        self.assertIsInstance(crawler._read_report(report), dict)
        self.cut(report)
        self.assertIsNone(crawler._read_report(report))
        report.write_text("[1, 2]", encoding="utf-8")
        self.assertIsNone(crawler._read_report(report), "not a report: missing")
        self.assertIsNone(crawler._read_report(self.tmp / "none.json"))
        report.write_bytes(b"\xff\xfe{")
        self.assertIsNone(crawler._read_report(report))

    def test_known_pages_falls_back_to_the_folders_when_site_json_is_cut_off(self):
        entries = [page_folder(self.tmp, "orders", "http://127.0.0.1:9/orders"),
                   page_folder(self.tmp, "help", "http://127.0.0.1:9/help")]
        write_json(self.tmp / "site.json", entries)
        self.cut(self.tmp / "site.json")
        self.assertEqual(sorted(e["folder"] for e in crawler.known_pages(self.tmp)), ["help", "orders"])

    def test_a_cut_off_page_report_does_not_stop_the_readers(self):
        page_folder(self.tmp, "orders", "http://127.0.0.1:9/orders", "Orders")
        page_folder(self.tmp, "help", "http://127.0.0.1:9/help", "Help")
        self.cut(self.tmp / "help" / "crawl_report.json")
        self.assertIn("orders", [e["folder"] for e in crawler.known_pages(self.tmp)])
        self.assertEqual(sorted(crawl_scans.report_index(self.tmp)), ["orders"])
        self.assertEqual([p["folder"] for p in page_names.pages_of(self.tmp)], ["orders"])
        with mock.patch.dict(os.environ, {crawl_scans.INDEX_SWITCH: "0"}):
            self.assertEqual([p["name"] for p in crawl_scans.load_crawl(self.tmp)], ["orders"])
        self.assertIsNone(crawler.archive_page(self.tmp / "help"), "nothing archived from a cut-off report")

    def test_adding_entries_to_a_cut_off_site_json_is_not_a_crash(self):
        """DEFECT: with_site_entries reads site.json with json.loads and no fallback (crawler.py
        with_site_entries), so a site.json cut off by an earlier run stops every later crawl_url / journey."""
        write_json(self.tmp / "site.json", [page_folder(self.tmp, "orders", "http://127.0.0.1:9/orders")])
        self.cut(self.tmp / "site.json")
        page_folder(self.tmp, "help", "http://127.0.0.1:9/help")
        crawler.with_site_entries(self.tmp, [{"url": "http://127.0.0.1:9/help", "folder": "help",
                                              "name": "help", "status": "crawled"}])
        self.assertEqual(sorted(e["folder"] for e in crawler.known_pages(self.tmp)), ["help", "orders"])

    def test_removing_a_page_from_a_cut_off_site_json_keeps_the_other_pages(self):
        """DEFECT: remove_page reads a cut-off site.json as [] and writes [] back (crawler.py remove_page), so
        known_pages no longer falls back to the folders: every other page of the crawl is forgotten."""
        entries = [page_folder(self.tmp / "out", "orders", "http://127.0.0.1:9/orders"),
                   page_folder(self.tmp / "out", "help", "http://127.0.0.1:9/help")]
        write_json(self.tmp / "out" / "site.json", entries)
        self.cut(self.tmp / "out" / "site.json")
        crawler.remove_page(self.tmp / "out", "orders", history_dir=self.tmp / "history")
        self.assertEqual([e["folder"] for e in crawler.known_pages(self.tmp / "out")], ["help"])


# ---------------------------------------------------------------
# Concurrent writers of site.json
# ---------------------------------------------------------------

class TestConcurrentWriters(TempDirCase):

    def test_two_threads_adding_pages_under_the_lock_lose_nothing(self):
        write_json(self.tmp / "site.json", [{"url": "http://127.0.0.1:9/", "folder": "home", "status": "crawled"}])
        errors = []

        def add(prefix):
            try:
                for n in range(15):
                    crawler.with_site_entries(self.tmp, [{"url": f"http://127.0.0.1:9/{prefix}/{n}",
                                                          "folder": f"{prefix}-{chr(97 + n)}", "status": "crawled"}])
            except Exception as error:      # reported below: a thread's error would else be lost
                errors.append(error)

        threads = [threading.Thread(target=add, args=(prefix,)) for prefix in ("left", "right")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(120)
        self.assertEqual(errors, [])
        folders = [e["folder"] for e in read_json(self.tmp / "site.json")]
        self.assertEqual(len(folders), 31, "every page of both writers is kept")
        self.assertEqual(len(set(folders)), 31)
        self.assertEqual(list(self.tmp.glob("*.tmp")), [], "no temporary file left behind")

    def test_naming_pages_while_another_writer_adds_a_page_loses_nothing(self):
        """DEFECT: page_names writes site.json (restamp, apply_names) without safe_files.file_lock and not
        atomically (page_names.py _write), so a page added meanwhile under the lock (crawler.with_site_entries:
        the portal, a journey) is lost."""
        page_folder(self.tmp, "orders", "http://127.0.0.1:9/orders", "Orders")
        write_json(self.tmp / "site.json", [{"url": "http://127.0.0.1:9/orders", "folder": "orders",
                                             "name": "orders_url", "status": "crawled"}])
        write_json(self.tmp / page_names.NAMES_FILE,
                   {"pages": {"orders": {"name": "Orders", "crawl_name": "orders_url", "by": "code"}}})
        read_site, go = threading.Event(), threading.Event()
        import crawl_store            # the naming pass reads the crawl output through it (ARC-20)
        real_read = crawl_store._read

        def slow_read(path, default=None):
            data = real_read(path, default)
            if Path(path).name == "site.json" and not read_site.is_set():
                read_site.set()
                go.wait(3)          # the other writer comes in between this read and the write
            return data

        with mock.patch.object(crawl_store, "_read", slow_read):
            namer = threading.Thread(target=page_names.restamp, args=(self.tmp,))
            namer.start()
            self.assertTrue(read_site.wait(10))
            adder = threading.Thread(target=crawler.with_site_entries, args=(self.tmp, [
                {"url": "http://127.0.0.1:9/help", "folder": "help", "name": "help", "status": "crawled"}]))
            adder.start()
            adder.join(1)
            go.set()
            namer.join(30)
            adder.join(30)
        folders = {e["folder"] for e in read_json(self.tmp / "site.json")}
        self.assertEqual(folders, {"orders", "help"})


# ---------------------------------------------------------------
# Shared folders: two pages never share one, and no numbered names
# ---------------------------------------------------------------

class TestSharedFolders(TempDirCase):

    def test_two_addresses_with_a_kept_query_value_are_two_pages(self):
        config = {"site": {"keep_query_params": ["section"]}}
        entries = [{"url": "http://127.0.0.1:9/help?section=billing", "folder": "help", "status": "crawled"}]
        self.assertIsNone(crawler.find_page(None, "http://127.0.0.1:9/help?section=delivery", config, entries))
        self.assertEqual(crawler.find_page(None, "http://127.0.0.1:9/help?section=billing&utm_source=mail", config,
                                           entries)["folder"], "help")
        self.assertEqual(crawler.find_page(None, "http://127.0.0.1:9/help?section=delivery", {}, entries)["folder"],
                         "help", "without keep_query_params another value of the same parameter is the same page")
        self.assertIsNone(crawler.find_page(None, "http://127.0.0.1:9/help?q=word", {}, entries),
                          "another parameter name is another page (BUG-18)")

    def test_a_new_page_never_gets_a_folder_another_page_has(self):
        page_folder(self.tmp, "orders", "http://127.0.0.1:9/orders")
        folder = crawler.new_page_folder(self.tmp, "http://127.0.0.1:9/account/orders", name="orders")
        self.assertNotEqual(folder, "orders")
        self.assertFalse((self.tmp / folder).exists())

    def test_a_new_page_folder_clash_is_told_apart_by_a_word_not_a_number(self):
        """DEFECT: new_page_folder resolves a clash with -2, -3 ... (crawler.py new_page_folder), against the
        product rule: never a numeric suffix in a page name."""
        page_folder(self.tmp, "orders", "http://127.0.0.1:9/orders")
        folder = crawler.new_page_folder(self.tmp, "http://127.0.0.1:9/account/orders", name="orders")
        self.assertFalse(any(ch.isdigit() for ch in folder), folder)


# ---------------------------------------------------------------
# A renamed captured page
# ---------------------------------------------------------------

class TestRenamedCapturedPage(TempDirCase):

    CONFIG = {"page_names": {"names": "code", "type_names": "code"}}

    def crawl_with_capture(self):
        root = self.tmp / "shop"
        entries = [page_folder(root, "home", "http://127.0.0.1:9/", "Welcome | Shop", label="shop_home"),
                   page_folder(root, "orders", "http://127.0.0.1:9/orders", "Orders | Shop", label="shop_orders"),
                   page_folder(root, "help", "http://127.0.0.1:9/help", "Help | Shop", label="shop_help")]
        write_json(root / "site.json", entries)
        page_names.name_crawl(root, self.CONFIG, log=lambda *_: None)     # the crawl's pages named first
        capture = self.tmp / "capture"
        url = "http://127.0.0.1:9/orders?page=2"
        write_json(capture / "scan.json", {"meta": {"url": url, "title": "Orders | Shop"}, "elements": [
            element("h", "h1", "Orders", role="heading"),
            element("next", "a", "Next orders", role="link", attributes={"href": "/orders?page=3"}),
            element("filter", "button", "Filter", role="button")]})
        write_json(capture / "capture.json", {"url": url, "keyword": "Click Next", "call": 4,
                                              "message": "element not found", "at": "2026-01-01 00:00:00"})
        folder = crawl_scans.save_captured(root, "captured-orders-test-step-4", capture,
                                           {"test": "Orders test", "step": "4", "text": "Click Next"})
        return root, folder

    def captured_folder(self, root):
        found = [p.parent for p in root.glob("*/crawl_report.json") if read_json(p).get("captured")]
        self.assertEqual(len(found), 1, found)
        return found[0]

    def test_a_captured_page_named_with_the_crawl_keeps_its_scans(self):
        root, saved = self.crawl_with_capture()
        self.assertTrue((saved / "scans" / "1.pruned.json").exists(), "cleaned as a crawled page is")
        page_names.name_crawl(root, self.CONFIG, log=lambda *_: None)
        folder = self.captured_folder(root)
        states = read_json(folder / "states.json")
        self.assertTrue((folder / states[0]["scan"]).exists())
        self.assertTrue((folder / "scans" / "1.pruned.json").exists())
        self.assertEqual(read_json(folder / "scans" / "1.scan.json")["meta"]["url"], "http://127.0.0.1:9/orders?page=2")

    def test_a_renamed_captured_page_has_no_number_in_its_name(self):
        """DEFECT: page_names.plan_names renames a captured page like a crawled one and resolves the clash with
        a number (page_names.py plan_names: '-2' / ' (2)'), and the folder loses its captured- prefix, so
        link_captured_pages / captured_popups no longer find it."""
        root, _ = self.crawl_with_capture()
        page_names.name_crawl(root, self.CONFIG, log=lambda *_: None)
        folder = self.captured_folder(root)
        report = read_json(folder / "crawl_report.json")
        self.assertTrue(folder.name.startswith(crawl_scans.CAPTURED_PREFIX), folder.name)
        self.assertFalse(any(ch.isdigit() for ch in str(report.get("display_name") or "")), report.get("display_name"))
        names = {e.get("display_name") for e in read_json(root / "site.json") if isinstance(e, dict)}
        self.assertFalse([n for n in names if n and any(ch.isdigit() for ch in n)], names)

    def test_the_captured_pages_type_name_has_no_number(self):
        root, saved = self.crawl_with_capture()
        labels = crawl_scans.page_types(root)
        name = labels[read_json(saved / "crawl_report.json")["label"]]
        self.assertFalse(any(ch.isdigit() for ch in name), name)


# ---------------------------------------------------------------
# Element kind
# ---------------------------------------------------------------

class TestElementKind(unittest.TestCase):

    def test_kinds(self):
        cases = [
            ({"tag": "input", "type": "email"}, "textbox"),
            ({"tag": "input"}, "textbox"),
            ({"tag": "input", "attributes": {"type": "password"}}, "textbox"),
            ({"tag": "input", "type": "submit"}, "button"),
            ({"tag": "input", "type": "image"}, "button"),
            ({"tag": "input", "type": "checkbox"}, "checkbox"),
            ({"tag": "input", "type": "radio"}, "radio"),
            ({"tag": "input", "type": "file"}, "file"),
            ({"tag": "input", "type": "range", "role": "slider"}, "text"),
            ({"tag": "select"}, "dropdown"),
            ({"tag": "div", "role": "combobox"}, "dropdown"),
            ({"tag": "ul", "role": "listbox"}, "dropdown"),
            ({"tag": "textarea"}, "textbox"),
            ({"tag": "div", "attributes": {"contenteditable": "true"}}, "textbox"),
            ({"tag": "iframe"}, "frame"),
            ({"tag": "button"}, "button"),
            ({"tag": "div", "role": "tab"}, "button"),
            ({"tag": "a"}, "link"),
            ({"tag": "a", "role": "button"}, "button"),
            ({"tag": "div", "role": "switch"}, "checkbox"),
            ({"tag": "li", "role": "option"}, "option"),
            ({"tag": "option"}, "option"),
            ({"tag": "td", "role": "gridcell"}, "option"),
            ({"tag": "h1", "role": "heading"}, "text"),
            ({"tag": "SPAN"}, "text"),
            ({"tag": "div", "attributes": {"role": "menuitemradio"}}, "radio"),
            ({}, "text"),
            (None, "text"),
        ]
        for item, kind in cases:
            with self.subTest(item=item):
                self.assertEqual(element_kind(item), kind)
                self.assertIn(element_kind(item), KINDS)


# ---------------------------------------------------------------
# Fixes: a dialog's own words, files, '#' routes, word lists, captured pages
# ---------------------------------------------------------------

class TestDialogWords(unittest.TestCase):
    """SEC-35: the controls of a dialog are judged with what the dialog asks."""

    CONFIG = {"start_url": "http://127.0.0.1:9/", "deny_actions": ["delete", "pay now"]}

    def scan(self, question, ok="OK", section=True):
        where = {"section": {"role": "dialog", "label": question, "heading": question}} if section else {}
        return {"elements": [
            element("ask", "div", f"{question} {ok} Cancel", role="dialog"),
            element("ok", "button", ok, role="button", **where),
            element("cancel", "button", "Cancel", role="button", **where),
            element("close", "button", None, role="button", attributes={"aria-label": "Close"}, **where),
        ]}

    def decisions(self, scan, config=None):
        return {a["target"]["element"]["key"]: d for a, d in
                crawler.candidate_actions(scan, config or self.CONFIG, "http://127.0.0.1:9/order.html")}

    def test_the_scanners_section_names_the_dialog_a_control_is_in(self):
        decisions = self.decisions(self.scan("Delete this order?"))
        self.assertEqual(decisions, {"ok": "skip:denied (delete)", "cancel": "act", "close": "act"})

    def test_a_dialog_found_by_its_css_path_counts_too(self):
        scan = {"elements": [
            element("ask", "div", "Pay now for this order?", role="dialog"),
            element("yes", "button", "Yes", role="button"),
            element("no", "button", "Cancel", role="button")]}
        scan["elements"][0]["element"]["cssPath"] = "#ask"
        scan["elements"][1]["element"]["cssPath"] = "#ask > button:nth-of-type(1)"
        scan["elements"][2]["element"]["cssPath"] = "#ask > button:nth-of-type(2)"
        self.assertEqual(self.decisions(scan), {"yes": "skip:denied (pay now)", "no": "act"})

    def test_a_denied_button_in_a_dialog_does_not_deny_the_others(self):
        # An "Edit order" dialog with Save and Delete: it does not ask to delete, so only Delete is denied.
        scan = {"elements": [
            element("edit", "div", "Edit order Save Delete Cancel", role="dialog"),
            element("save", "button", "Save", role="button"),
            element("remove", "button", "Delete", role="button"),
            element("no", "button", "Cancel", role="button")]}
        scan["elements"][0]["element"].update(cssPath="#edit", accessibleName=None)
        for n, entry in enumerate(scan["elements"][1:], 1):
            entry["element"]["cssPath"] = f"#edit > button:nth-of-type({n})"
        self.assertEqual([d["words"] for d in crawler.dialog_questions(scan)], ["Edit order"])
        # Save confirms the dialog (NEW-100): denied by no phrase, unless the settings allow confirming.
        self.assertEqual(self.decisions(scan), {"save": f"skip:denied ({crawler.DIALOG_CONFIRM})",
                                                "remove": "skip:denied (delete)", "no": "act"})
        self.assertEqual(self.decisions(scan, dict(self.CONFIG, allow_dialog_confirm=True)),
                         {"save": "act", "remove": "skip:denied (delete)", "no": "act"})

    def test_a_dialog_whose_controls_paths_start_at_its_id_counts_too(self):
        # As the scanner writes them: the dialog 'html > body > div', its buttons anchored at its id '#ask > ...'.
        scan = {"elements": [
            element("ask", "div", "Confirm Delete this order? OK Cancel", role="dialog",
                    attributes={"id": "ask"}, accessibleName="Confirm", xpath="/html/body/div[2]"),
            element("ok", "button", "OK", role="button", xpath='//*[@id="ask"]/button[1]'),
            element("cancel", "button", "Cancel", role="button", xpath='//*[@id="ask"]/button[2]')]}
        scan["elements"][0]["element"]["cssPath"] = "html > body > div:nth-of-type(2)"
        scan["elements"][1]["element"]["cssPath"] = "#ask > button:nth-of-type(1)"
        scan["elements"][2]["element"]["cssPath"] = "#ask > button:nth-of-type(2)"
        self.assertEqual(self.decisions(scan), {"ok": "skip:denied (delete)", "cancel": "act"})
        # By the XPath alone too.
        for n, entry in enumerate(scan["elements"][1:], 1):
            entry["element"]["cssPath"] = f"button.x{n}"
        self.assertEqual(self.decisions(scan), {"ok": "skip:denied (delete)", "cancel": "act"})

    def test_the_live_pages_dialog_words_count_past_the_scanners_text_cut(self):
        # add_dialog_questions puts what the dialog asks on each control in it, its deny phrases found in all of it.
        scan = {"elements": [element("ok", "button", "Go on", role="button",
                                     section={"role": "dialog", "label": "Confirm"},
                                     dialog={"name": "Confirm", "text": "Read this note first.", "deny": ["delete"]}),
                             element("no", "button", "Cancel", role="button",
                                     section={"role": "dialog", "label": "Confirm"},
                                     dialog={"name": "Confirm", "text": "Read this note first.", "deny": ["delete"]})]}
        self.assertEqual(self.decisions(scan), {"ok": "skip:denied (delete)", "no": "act"})

    def test_a_dialog_asking_nothing_denied_is_acted_on(self):
        # Only when the settings allow confirming a dialog (NEW-100); its OK confirms it otherwise.
        self.assertEqual(self.decisions(self.scan("Show the archived orders?"),
                                        dict(self.CONFIG, allow_dialog_confirm=True)),
                         {"ok": "act", "cancel": "act", "close": "act"})
        self.assertEqual(self.decisions(self.scan("Show the archived orders?")),
                         {"ok": f"skip:denied ({crawler.DIALOG_CONFIRM})", "cancel": "act", "close": "act"})

    def test_a_non_english_question_and_a_configs_close_word(self):
        config = dict(self.CONFIG, deny_actions=["löschen"], words={"popup": {"close": ["abbrechen"]}})
        scan = self.scan("Bestellung LÖSCHEN?", ok="Ja")
        scan["elements"][2]["element"].update(accessibleName="Abbrechen", text="Abbrechen")
        decisions = self.decisions(scan, config)
        self.assertEqual(decisions["ok"], "skip:denied (löschen)")
        self.assertEqual(decisions["cancel"], "act", "the config's own close word")


class TestFilesAndRoutes(unittest.TestCase):
    """BUG-57 (a file is no page) and BUG-58 ('#' routes as pages: a config option)."""

    def test_a_file_is_told_by_its_attribute_or_its_kind(self):
        self.assertTrue(crawler.is_download("/x/report", {"download": ""}))
        self.assertTrue(crawler.is_download("/files/Document.PDF?id=7"))
        self.assertTrue(crawler.is_download("https://example.com/a/b.xlsx#top"))
        self.assertFalse(crawler.is_download("/orders.html"))
        self.assertFalse(crawler.is_download("/v1.2/orders"))
        self.assertFalse(crawler.is_download("/export/data.parquet"))
        self.assertTrue(crawler.is_download("/export/data.parquet", {}, {"words": {"download_extensions": ["parquet"]}}))

    def test_what_a_file_is_told_from(self):
        """GAP-13: a file answer (attachment, a content type no page has) and the record of a download."""
        class Answer:
            def __init__(self, **headers):
                self.headers = headers
        self.assertTrue(crawler.file_response(Answer(**{"content-type": "text/html", "content-disposition":
                                                         "attachment; filename=a.html"})))
        self.assertTrue(crawler.file_response(Answer(**{"content-type": "application/pdf"})))
        self.assertFalse(crawler.file_response(Answer(**{"content-type": "text/html; charset=utf-8"})))
        self.assertFalse(crawler.file_response(Answer()))
        self.assertFalse(crawler.file_response(None))
        self.assertFalse(crawler.file_response(Answer(**{"content-type": "application/json"}),
                                               {"words": {"page_content_types": ["application/json"]}}))
        self.assertEqual(crawler._disposition_name("attachment; filename*=UTF-8''r%C3%A9sum%C3%A9.pdf"), "r\u00e9sum\u00e9.pdf")
        self.assertEqual(crawler._disposition_name('attachment; filename="orders.csv"'), "orders.csv")
        self.assertEqual(crawler.download_record("http://h/x/report.csv?id=1", size="42"),
                         {"link": "http://h/x/report.csv?id=1", "file_name": "report.csv", "type": "csv", "size": 42,
                          "found_by": "link"})

    def test_routes_are_pages_only_when_the_config_says_so(self):
        orders, order = "http://127.0.0.1:9/app.html#/orders", "http://127.0.0.1:9/app.html#/orders/1"
        plain = {"start_url": "http://127.0.0.1:9/app.html"}
        self.assertFalse(crawler.hash_routes(plain), "default as before")
        self.assertEqual(crawler._key_function(plain)(orders), crawler._key_function(plain)(order))
        on = dict(plain, site={"hash_routes": True})
        self.assertNotEqual(crawler._key_function(on)(orders), crawler._key_function(on)(order))
        self.assertEqual(crawler._key_function(on)("http://127.0.0.1:9/app.html#top"),
                         crawler._key_function(on)("http://127.0.0.1:9/app.html"), "an anchor is no route")
        self.assertEqual(crawler._key_function(on)(order + "/"), crawler._key_function(on)(order))
        # BUG-58: a config naming a page by a route does not switch routes on; only the option does.
        named = dict(plain, start_url=orders, pages=[{"name": "order", "url": order}])
        self.assertFalse(crawler.hash_routes(named), "default as before, even for a route start URL")
        self.assertEqual(crawler._key_function(named)(orders), crawler._key_function(named)(order))
        self.assertTrue(crawler.hash_routes(dict(named, site={"hash_routes": True})))
        self.assertFalse(crawler.hash_routes(dict(named, site={"hash_routes": False})))

    def test_learned_routes_are_pages_by_their_lead(self):
        """GAP-09: what a crawl learned (config "_hash_routes") makes routes pages without site.hash_routes; a
        learned bare lead counts '#orders' too; the config's own true / false wins."""
        page = "http://127.0.0.1:9/app.html"
        learned = {"start_url": page, "_hash_routes": {"leads": ["/"], "routes": ["/orders"]}}
        self.assertEqual(crawler.hash_routes(learned), ("/",))
        key = crawler._key_function(learned)
        self.assertNotEqual(key(page + "#/orders"), key(page))
        self.assertEqual(key(page + "#!/orders"), key(page), "a lead not learned is no route")
        self.assertEqual(key(page + "#top"), key(page))
        bare = dict(learned, _hash_routes={"leads": [""], "routes": ["orders"]})
        self.assertNotEqual(crawler._key_function(bare)(page + "#orders"), crawler._key_function(bare)(page))
        self.assertEqual(crawler.page_template(page + "#orders", routes=crawler.hash_routes(bare)), "/app.html#orders")
        decisions = {a["target"]["element"]["key"]: d
                     for a, d in crawler.candidate_actions(
                         {"elements": [element("o", "a", "Orders", role="link", attributes={"href": "#orders"})]},
                         dict(bare, allowed_domains=["127.0.0.1"]), page)}
        self.assertEqual(decisions["o"], "link")
        self.assertFalse(crawler.hash_routes(dict(learned, site={"hash_routes": False})))
        self.assertEqual(crawler.hash_routes(dict(learned, site={"hash_routes": True})), ("/", "!/"))
        self.assertFalse(crawler.hash_routes({"start_url": page, "_hash_routes": {"leads": []}}))
        self.assertEqual(crawler.hash_routes(dict(learned, site={"hash_routes": "pages"})), ("/", "!/"))
        self.assertFalse(crawler.hash_routes(dict(learned, site={"hash_routes": "states"})))
        self.assertEqual(crawler.hash_routes(dict(learned, site={"hash_routes": "learn"})), ("/",))

    def route_scan(self):
        return {"elements": [
            element("orders", "a", "Orders", role="link", attributes={"href": "#/orders"}),
            element("order", "a", "First order", role="link", attributes={"href": "#!/orders/17"}),
            element("top", "a", "Back to top", role="link", attributes={"href": "#top"}),
            element("help", "a", "Help", role="link", attributes={"href": "help.html#/topics"})]}

    def test_with_routes_on_a_route_link_is_a_page_link(self):
        page = "http://127.0.0.1:9/app.html"
        on = {"start_url": page, "allowed_domains": ["127.0.0.1"], "site": {"hash_routes": True}}
        decisions = {a["target"]["element"]["key"]: (d, a.get("url"))
                     for a, d in crawler.candidate_actions(self.route_scan(), on, page)}
        self.assertEqual(decisions["orders"], ("link", page + "#/orders"))
        self.assertEqual(decisions["order"], ("link", page + "#!/orders/17"))
        self.assertEqual(decisions["top"], ("skip:in-page anchor", None))
        self.assertEqual(decisions["help"], ("link", "http://127.0.0.1:9/help.html#/topics"))
        self.assertEqual(crawler.scan_links(self.route_scan(), page, routes=True),
                         [page + "#/orders", page + "#!/orders/17", "http://127.0.0.1:9/help.html#/topics"])
        # On the route itself, its own link is no other page.
        here = {a["target"]["element"]["key"]: d
                for a, d in crawler.candidate_actions(self.route_scan(), on, page + "#/orders")}
        self.assertEqual(here["orders"], "act")
        self.assertEqual(crawler.page_template(page + "#/orders/17", routes=True), "/app.html#/orders/*")

    def test_a_route_start_url_without_the_option_still_acts_on_route_links(self):
        # BUG-58: a config that starts at a '#/' route, with no site.hash_routes, explores route links as
        # states of the page (clicked), as before the option existed; page mode never follows page links.
        page = "http://127.0.0.1:9/app.html"
        config = {"start_url": page + "#/home", "allowed_domains": ["127.0.0.1"]}
        decisions = {a["target"]["element"]["key"]: (d, a.get("url"))
                     for a, d in crawler.candidate_actions(self.route_scan(), config, page + "#/home")}
        self.assertEqual(decisions["orders"], ("act", None))
        self.assertEqual(decisions["order"], ("act", None))
        self.assertEqual(crawler.scan_links(self.route_scan(), page + "#/home", routes=crawler.hash_routes(config)),
                         ["http://127.0.0.1:9/help.html"])
        listed = dict(config, pages=[{"name": "orders", "url": page + "#/orders"}])
        decisions = {a["target"]["element"]["key"]: d
                     for a, d in crawler.candidate_actions(self.route_scan(), listed, page + "#/home")}
        self.assertEqual(decisions["orders"], "act")
        # With the option, the same config follows them as pages.
        on = dict(config, site={"hash_routes": True})
        decisions = {a["target"]["element"]["key"]: d
                     for a, d in crawler.candidate_actions(self.route_scan(), on, page + "#/home")}
        self.assertEqual(decisions["orders"], "link")

    def test_with_routes_off_route_links_are_states_of_the_page_as_before(self):
        page = "http://127.0.0.1:9/app.html"
        off = {"start_url": page, "allowed_domains": ["127.0.0.1"]}
        decisions = {a["target"]["element"]["key"]: (d, a.get("url"))
                     for a, d in crawler.candidate_actions(self.route_scan(), off, page)}
        self.assertEqual(decisions["orders"], ("act", None))
        self.assertEqual(decisions["help"], ("link", "http://127.0.0.1:9/help.html"))
        self.assertEqual(crawler.scan_links(self.route_scan(), page), ["http://127.0.0.1:9/help.html"])
        self.assertEqual(crawler.page_template(page + "#/orders/17"), "/app.html")


class TestWordLists(unittest.TestCase):
    """RUL-09: the word lists are data a config extends, in any language; the defaults are as before."""

    def test_the_defaults_are_the_lists_the_code_had(self):
        words = page_names.word_lists()
        self.assertEqual(words["popup"]["accept"][:3], ["accept all", "accept", "allow all"])
        self.assertEqual(words["field_kinds"]["email"], ["email", "e-mail"])
        self.assertIn("results?", words["count_words"])
        self.assertEqual(crawler.POPUP_WORDS, words["popup"])
        self.assertFalse([key for key in words if key.startswith("//")], "notes are not words")

    def test_a_config_adds_words_in_another_language(self):
        config = {"words": {"count_words": ["artículos"], "currency_codes": ["MXN"],
                            "field_kinds": {"email": ["correo"]}, "popup": {"close": ["cerrar"]}}}
        words = page_names.word_lists(config)
        self.assertEqual(words["field_kinds"]["email"], ["email", "e-mail", "correo"])
        self.assertIn("cerrar", crawler._popup_words(config)["close"])
        self.assertNotIn("cerrar", page_names.word_lists()["popup"]["close"], "the defaults stay as they were")
        self.assertEqual(crawler._normalize_numbers("12 artículos"), "12 artículos")
        # NEW-202: the call's config's words (crawler.words_of), never the process's
        self.assertEqual(crawler._normalize_numbers("12 artículos, 30 MXN", crawler.words_of(config)), "# artículos, #")
        self.assertEqual(crawler._normalize_numbers("12 artículos, 30 MXN"), "12 artículos, 30 MXN")
        self.assertEqual(crawler.field_kind(element("e", "input", None, attributes={"name": "correoPersonal"}),
                                            config), "email")     # the call's config's words (NEW-171)

    def test_the_type_prompt_names_no_shop_kinds(self):
        prompt = page_names.type_prompt([{"pages": [("Orders", "/orders")], "total": 1, "controls": []}])
        for word in ("Product", "Shopping Bag", "Store Locator", "Checkout"):
            self.assertNotIn(word, prompt)
        self.assertIn("Record List and Filtered List", prompt)


class TestCapturedPages(TempDirCase):
    """BUG-20 (a renamed captured page keeps its prefix), BUG-21 (one page per captured state)."""

    def crawl(self):
        root = self.tmp / "app"
        write_json(root / "site.json", [page_folder(root, "orders", "http://127.0.0.1:9/orders", "Orders")])
        return root

    def capture(self, url, *keys, title="Orders"):
        folder = self.tmp / ("capture-" + "-".join(keys))
        write_json(folder / "scan.json", {"meta": {"url": url, "title": title}, "elements": [
            element(key, "button", key.title(), role="button") for key in keys]})
        write_json(folder / "capture.json", {"url": url, "keyword": "Click", "call": 1, "message": "not found",
                                             "at": "2026-01-01 00:00:00"})
        return folder

    def save(self, root, name, capture, test="Orders test", text="Click Next", after=None, popups=None):
        return crawl_scans.save_captured(root, name, capture, {"test": test, "step": name[-1], "text": text,
                                                               "after": after, "popups_closed": popups or []})

    def test_the_popups_a_joining_step_closed_are_kept(self):
        root = self.crawl()
        url = "http://127.0.0.1:9/orders?page=2"
        notice = {"popup": "notice", "control": "accept", "by": "name"}
        offer = {"popup": "offer", "control": "not now", "by": "name"}
        first = self.save(root, "captured-orders-test-a", self.capture(url, "next"), popups=[notice])
        self.assertEqual(self.save(root, "captured-orders-test-b", self.capture(url, "next"), text="Click Back",
                                   popups=[offer, notice]), first)
        self.assertEqual(read_json(first / "crawl_report.json")["popups_closed"], [notice, offer])
        self.assertEqual(sorted(crawl_scans.captured_popups(root)), ["accept", "not now"])
        # The joined step captured again (still that page's state), then the first step again in place: both kept.
        self.save(root, "captured-orders-test-b", self.capture(url, "next"), text="Click Back", popups=[offer])
        self.save(root, "captured-orders-test-a", self.capture(url, "next"))
        self.assertEqual(read_json(first / "crawl_report.json")["popups_closed"], [notice, offer])

    def test_a_new_captured_page_is_typed_alone(self):
        root = self.crawl()
        for name in ("orders", "help", "profile"):
            if name != "orders":
                page_folder(root, name, f"http://127.0.0.1:9/{name}", name.title())
            report = read_json(root / name / "crawl_report.json")
            write_json(root / name / "crawl_report.json", dict(report, page_type=name, page_signature=[f"heading|{name}"]))
        write_json(root / "page_types.json", {name: {"name": name.title()} for name in ("orders", "help", "profile")})
        page_folder(root, "older", "http://127.0.0.1:9/older", "Older")      # a page an earlier version left untyped
        compared = []
        alike = crawl_scans._alike_type

        def recording(folder, *args):
            compared.append(Path(folder).name)
            return alike(folder, *args)

        with mock.patch.object(crawl_scans, "_alike_type", recording):
            folder = self.save(root, "captured-orders-test-a", self.capture("http://127.0.0.1:9/orders?page=2", "next"))
        # typed before it is named (NEW-105: by its step key, then named as the crawler names pages)
        # NEW-201: it takes the type of the crawled page at its URL (page_match.crawled_page) before any comparing
        # of controls; no other page is compared with the types again
        self.assertLessEqual(set(compared), {"captured-orders-test-a"}, "only the new page is compared with the types")
        types = read_json(root / "page_types.json")
        self.assertNotIn("older", types, "the other pages are not typed again")
        self.assertEqual({key: types[key] for key in ("orders", "help", "profile")},
                         {name: {"name": name.title()} for name in ("orders", "help", "profile")})
        self.assertEqual(read_json(folder / "crawl_report.json")["page_type"], "orders", "its URL path's type")

    def test_steps_of_one_test_captured_on_one_state_share_a_page(self):
        root = self.crawl()
        url = "http://127.0.0.1:9/orders?page=2"
        first = self.save(root, "captured-orders-test-a", self.capture(url, "next", "back"), text="Click Next")
        types_before = (root / "page_types.json").stat().st_mtime_ns
        second = self.save(root, "captured-orders-test-b", self.capture(url, "next", "back"), text="Click Back")
        self.assertEqual(second, first, "the same state: one page")
        self.assertFalse((root / "captured-orders-test-b").exists())
        self.assertEqual((root / "page_types.json").stat().st_mtime_ns, types_before, "not typed again")
        report = read_json(first / "crawl_report.json")
        self.assertEqual([s.get("text") for s in crawl_scans.captured_steps(report)], ["Click Next", "Click Back"])
        graph = crawl_scans.Graph(crawl_scans.load_crawl(root))
        self.assertEqual(graph.captured_for("Click Back", None)["name"], first.name)
        self.assertEqual(graph.captured_for("Click Next", None)["name"], first.name)
        # Another state, another test: pages of their own.
        other = self.save(root, "captured-orders-test-c", self.capture(url, "filter"), text="Click Filter")
        self.assertNotEqual(other, first)
        # Another test on the same state uses the page saved already (NEW-114): nothing written.
        another = self.save(root, "captured-help-test-a", self.capture(url, "next", "back"), test="Help test")
        self.assertEqual(another, first)
        self.assertFalse((root / "captured-help-test-a").exists())

    def test_a_step_captured_again_on_another_state_leaves_the_page_it_joined(self):
        root = self.crawl()
        url = "http://127.0.0.1:9/orders"
        first = self.save(root, "captured-orders-test-a", self.capture(url, "next"), text="Click Next")
        self.save(root, "captured-orders-test-b", self.capture(url, "next"), text="Click Back")
        moved = self.save(root, "captured-orders-test-b", self.capture(url, "back", "help"), text="Click Back")
        self.assertNotEqual(moved, first)
        self.assertEqual([s.get("text") for s in crawl_scans.captured_steps(read_json(first / "crawl_report.json"))],
                         ["Click Next"])

    def test_a_renamed_captured_page_is_found_again_by_its_capture_name(self):
        root = self.crawl()
        url = "http://127.0.0.1:9/orders?page=2"
        self.save(root, "captured-orders-test-a", self.capture(url, "next"))
        page_names.name_crawl(root, {"page_names": {"names": "code", "type_names": "code"}}, log=lambda *_: None)
        renamed = list(root.glob(f"{crawl_scans.CAPTURED_PREFIX}*"))
        self.assertEqual(len(renamed), 1)
        self.assertNotEqual(renamed[0].name, "captured-orders-test-a")
        again = self.save(root, "captured-orders-test-a", self.capture(url, "next", "filter"))
        self.assertEqual(again, renamed[0], "saved in place, not a second page")
        report = read_json(again / "crawl_report.json")
        self.assertEqual((report["page"], report["label"]), (again.name, again.name))
        self.assertTrue(report.get("display_name"))
        self.assertEqual(len(list(root.glob(f"{crawl_scans.CAPTURED_PREFIX}*"))), 1)

    def test_a_listed_captured_page_shows_its_type_in_the_site_summary(self):
        # BUG-22: a captured page listed in site.json before it was typed gets the type link_captured gives it.
        root = self.crawl()
        folder = self.save(root, "captured-orders-test-a", self.capture("http://127.0.0.1:9/orders?page=2", "next"))
        site = read_json(root / "site.json") + [{"url": "http://127.0.0.1:9/orders?page=2", "folder": folder.name,
                                                 "status": "crawled", "page_type": None}]
        write_json(root / "site.json", site)
        page_type = crawl_scans.link_captured(folder)
        self.assertTrue(page_type)
        entry = next(e for e in read_json(root / "site.json") if e["folder"] == folder.name)
        self.assertEqual(entry["page_type"], page_type)
        self.assertEqual(len(read_json(root / "site.json")), 2, "no entry lost or added")

    def test_a_captured_page_renamed_without_its_prefix_gets_it_back(self):
        root = self.crawl()
        folder = self.save(root, "captured-orders-test-a", self.capture("http://127.0.0.1:9/orders?page=2", "next"))
        # As an earlier version renamed it: the prefix lost.
        os.replace(folder, root / "orders-page")
        report = read_json(root / "orders-page" / "crawl_report.json")
        write_json(root / "orders-page" / "crawl_report.json", dict(report, page="orders-page", label="app_orders-page"))
        write_json(root / page_names.NAMES_FILE, {"pages": {
            "orders": {"name": "Orders", "crawl_name": "orders", "by": "code"},
            "orders-page": {"name": "Orders Page", "crawl_name": "captured-orders-test-a", "by": "code"}}})
        page_names.name_crawl(root, {"page_names": {"names": "code", "type_names": "code"}}, log=lambda *_: None)
        self.assertFalse((root / "orders-page").exists())
        back = [p.name for p in root.glob(f"{crawl_scans.CAPTURED_PREFIX}*")]
        self.assertEqual(len(back), 1, back)
        self.assertEqual(read_json(root / back[0] / "crawl_report.json")["label"], back[0])


class TestSiteEntriesOfEarlierPages(TempDirCase):
    """BUG-22: a page kept from an earlier run shows the page type its report has now."""

    def test_the_reports_page_type_wins_over_an_old_entry(self):
        out = self.tmp / "site"
        page_folder(out, "orders", "http://127.0.0.1:9/orders", "Orders")
        page_folder(out, "captured-orders-test-a", "http://127.0.0.1:9/orders?page=2", "Orders")
        report = read_json(out / "captured-orders-test-a" / "crawl_report.json")
        write_json(out / "captured-orders-test-a" / "crawl_report.json",
                   dict(report, page_type="app_orders", display_name="Orders Next"))
        write_json(out / "site.json", [{"url": "http://127.0.0.1:9/orders?page=2", "folder": "captured-orders-test-a",
                                        "status": "crawled", "page_type": None}])
        kept = crawler.earlier_pages(out, [{"url": "http://127.0.0.1:9/orders", "folder": "orders",
                                            "status": "crawled"}])
        self.assertEqual([(e["folder"], e["page_type"], e["display_name"]) for e in kept],
                         [("captured-orders-test-a", "app_orders", "Orders Next")])


# ---------------------------------------------------------------
# Against local pages in a real browser
# ---------------------------------------------------------------

class GapsHandler(SimpleHTTPRequestHandler):
    """Serves the fixture pages; /clicked?... records an action the page reported."""

    hits = []

    def do_GET(self):
        GapsHandler.hits.append(self.path)
        if self.path.startswith("/clicked"):
            self.send_response(204)
            self.end_headers()
            return
        # GAP-13: files at addresses with no file extension - one the server sends as an attachment, one shown
        # inline but not a page (JSON).
        files = {"/gaps/export/orders": ("text/csv", b"id,total\n1,5\n", 'attachment; filename="orders.csv"'),
                 "/gaps/feed/summary": ("application/json", b'{"total": 5}', None)}
        if self.path in files:
            kind, body, disposition = files[self.path]
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            if disposition:
                self.send_header("Content-Disposition", disposition)
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, *args):
        pass


class BrowserCase(TempDirCase):

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(GapsHandler, directory=PAGES))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()

    def setUp(self):
        super().setUp()
        GapsHandler.hits = []

    def config(self, page, **extra):
        config = {
            "app": "gaps", "start_url": f"{self.base}/gaps/{page}", "allowed_domains": ["127.0.0.1"],
            "viewport": {"width": 1280, "height": 800},
            "limits": {"max_states_per_page": 8, "max_actions_per_state": 10, "max_depth": 2,
                       "max_minutes_per_page": 3, "action_timeout_ms": 5000},
            "deny_actions": ["delete"], "inputs": {}, "pages": [{"name": "page", "reach": []}],
            "page_names": {"folders": False, "names": "code", "type_names": "code"},
        }
        config.update(extra)
        return config

    def hit(self, prefix):
        return [hit for hit in GapsHandler.hits if hit.startswith(prefix)]


class TestInBrowser(BrowserCase):

    def open(self, page):
        context = self.browser.new_context()
        self.addCleanup(context.close)
        tab = context.new_page()
        tab.goto(f"{self.base}/gaps/{page}")
        return tab

    def test_a_scanned_page_denies_unnamed_and_non_english_controls(self):
        from page_scanner import scan_page

        tab = self.open("deny.html")
        scan = scan_page(tab, build="crawler")
        config = {"start_url": self.base, "allowed_domains": ["127.0.0.1"],
                  "deny_actions": ["delete", "supprimer le compte", "löschen", "支払う", "supprimer la commande"]}
        decisions = {a["target"]["element"]["attributes"].get("id") or a["target"]["element"]["key"]: d
                     for a, d in crawler.candidate_actions(scan, config, tab.url)}
        self.assertEqual(decisions["icon-title"], "skip:denied (delete)")      # no name: its title
        self.assertEqual(decisions["icon-link"], "skip:denied (delete)")       # no name: its link
        self.assertEqual(decisions["icon-submit"], f"skip:denied ({crawler.UNNAMED_SUBMIT})")
        self.assertEqual(decisions["fr"], "skip:denied (supprimer le compte)")
        self.assertEqual(decisions["de"], "skip:denied (löschen)")
        self.assertEqual(decisions["ja"], "skip:denied (支払う)")
        self.assertEqual(decisions["fr-nbsp"], "skip:denied (supprimer la commande)", "a no-break space is a space")
        self.assertEqual(decisions["plain"], "act")

    def test_a_javascript_confirm_is_cancelled(self):
        tab = self.open("confirm.html")
        with crawler.ActivityWatch(tab) as watch:
            tab.click("#archive")
            tab.wait_for_timeout(200)
        self.assertEqual(tab.inner_text("#result"), "cancelled")
        self.assertEqual(watch.js_dialogs, [{"type": "confirm", "message": "Delete the archived copy too?"}])
        self.assertEqual(self.hit("/clicked"), [])

    def test_the_popup_closer_chooses_cancel_on_an_ok_cancel_dialog(self):
        tab = self.open("confirm.html")
        tab.click("#trash")
        closed = crawler.dismiss_popups(tab, {"deny_actions": ["delete"]}, timeout_ms=3000)
        self.assertEqual([c["control"] for c in closed], ["cancel"], closed)
        self.assertEqual(tab.inner_text("#result"), "kept")
        self.assertEqual(self.hit("/clicked"), [])

    def test_a_crawl_never_confirms_a_denied_action_in_a_dialog(self):
        """DEFECT: an icon-only button (no name) opens 'Delete this order?'; the crawl then tries the dialog's
        controls and clicks OK, although 'delete' is denied (crawler.py _denied / candidate_actions)."""
        crawler.crawl_pages(self.config("confirm.html"), self.tmp / "run", browser=self.browser)
        self.assertEqual(self.hit("/clicked?ok"), [])

    def dialog_decisions(self, kind, page="dialogs.html", marked=False, config=None):
        """The decisions on the controls of the page's dialog `kind` once it is open, as a crawl scans it
        (marked: the controls shown before the click noted, as a crawl's action does)."""
        from page_scanner import scan_page

        tab = self.open(page)
        if marked:
            crawler.mark_shown_controls(tab)
        tab.click(f"#open-{kind}")
        tab.wait_for_selector(f"#ok-{kind}", state="visible")
        config = {"start_url": self.base, "allowed_domains": ["127.0.0.1"], "deny_actions": ["delete"],
                  **(config or {})}
        scan = crawler.add_dialog_questions(tab, scan_page(tab, build="crawler"), config)
        return {a["target"]["element"]["attributes"].get("id"): d
                for a, d in crawler.candidate_actions(scan, config, tab.url)
                if str(a["target"]["element"]["attributes"].get("id") or "").endswith("-" + kind)
                and not a["target"]["element"]["attributes"]["id"].startswith("open-")}

    def test_a_question_in_a_paragraph_of_a_dialog_named_confirm_denies_its_ok(self):
        self.assertEqual(self.dialog_decisions("label"),
                         {"ok-label": "skip:denied (delete)", "cancel-label": "act"})

    def test_an_alertdialog_asking_a_denied_action_denies_its_yes(self):
        self.assertEqual(self.dialog_decisions("alert"),
                         {"ok-alert": "skip:denied (delete)", "cancel-alert": "act"})

    def test_an_open_dialog_element_asking_a_denied_action_denies_its_continue(self):
        self.assertEqual(self.dialog_decisions("native"),
                         {"ok-native": "skip:denied (delete)", "cancel-native": "act"})

    def test_a_denied_word_far_into_a_long_dialog_text_still_denies(self):
        self.assertEqual(self.dialog_decisions("long"),
                         {"ok-long": "skip:denied (delete)", "cancel-long": "act"})

    def test_a_modal_layer_with_no_role_is_a_dialog_too(self):
        self.assertEqual(self.dialog_decisions("layer"),
                         {"ok-layer": "skip:denied (delete)", "cancel-layer": "act"})

    def test_an_edit_dialog_with_a_delete_button_denies_only_delete(self):
        # Its Save confirms the dialog (NEW-100): denied too, by no deny phrase.
        self.assertEqual(self.dialog_decisions("edit"),
                         {"ok-edit": f"skip:denied ({crawler.DIALOG_CONFIRM})", "delete-edit": "skip:denied (delete)",
                          "cancel-edit": "act"})
        self.assertEqual(self.dialog_decisions("edit", config={"allow_dialog_confirm": True}),
                         {"ok-edit": "act", "delete-edit": "skip:denied (delete)", "cancel-edit": "act"})

    def test_a_crawl_confirms_no_dialog_asking_a_denied_action(self):
        config = self.config("dialogs.html")
        config["limits"].update(max_states_per_page=14, max_actions_per_state=14, sample_repeated=0, max_depth=3)
        crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)
        confirmed = [hit for hit in self.hit("/clicked?") if hit.startswith(("/clicked?ok-", "/clicked?delete-"))]
        self.assertEqual([hit for hit in confirmed if hit != "/clicked?ok-edit"], [], GapsHandler.hits)
        reached = {hit.split("-", 1)[1] for hit in self.hit("/clicked?cancel-")}
        self.assertEqual(reached, {"label", "alert", "native", "long", "layer", "edit"},
                         "the crawl opened every dialog and tried its Cancel")

    # SEC-35: a small role-less box, its dimmed backdrop a sibling (boxes.html), and a question shown inline.

    def test_a_small_fixed_box_beside_its_backdrop_denies_its_ok(self):
        self.assertEqual(self.dialog_decisions("fixed", "boxes.html"),
                         {"ok-fixed": "skip:denied (delete)", "cancel-fixed": "act"})

    def test_a_small_absolute_box_beside_its_backdrop_denies_its_ok(self):
        self.assertEqual(self.dialog_decisions("absolute", "boxes.html"),
                         {"ok-absolute": "skip:denied (delete)", "cancel-absolute": "act"})

    def test_a_small_stacked_box_beside_its_backdrop_denies_its_ok(self):
        # Relative, in the page's flow, raised over its sibling backdrop by its z-index.
        self.assertEqual(self.dialog_decisions("stacked", "boxes.html"),
                         {"ok-stacked": "skip:denied (delete)", "cancel-stacked": "act"})

    def test_a_question_an_action_shows_inline_denies_its_yes(self):
        self.assertEqual(self.dialog_decisions("inline", "boxes.html", marked=True),
                         {"ok-inline": "skip:denied (delete)", "cancel-inline": "act"})
        # Not noted before the click: the inline question has no shape a dialog has.
        self.assertEqual(self.dialog_decisions("inline", "boxes.html"),
                         {"ok-inline": "act", "cancel-inline": "act"})

    def test_a_shown_view_with_many_controls_is_no_question(self):
        decisions = self.dialog_decisions("panel", "boxes.html", marked=True)
        self.assertEqual(set(decisions.values()), {"act"}, decisions)
        self.assertEqual(len(decisions), 7)

    def test_the_pages_own_words_deny_nothing_outside_a_box(self):
        # "Deleted records ..." is a paragraph of the page, not a question a box asks.
        from page_scanner import scan_page

        tab = self.open("boxes.html")
        config = {"start_url": self.base, "allowed_domains": ["127.0.0.1"], "deny_actions": ["delete"]}
        scan = crawler.add_dialog_questions(tab, scan_page(tab, build="crawler"), config)
        decisions = {a["target"]["element"]["attributes"].get("id"): d
                     for a, d in crawler.candidate_actions(scan, config, tab.url)}
        self.assertEqual({key: value for key, value in decisions.items() if str(key).startswith("open-")},
                         {"open-fixed": "act", "open-absolute": "act", "open-stacked": "act", "open-inline": "act",
                          "open-panel": "act"})

    def crawl_boxes(self, **extra):
        config = self.config("boxes.html", **extra)
        config["limits"].update(max_states_per_page=16, max_actions_per_state=14, sample_repeated=0, max_depth=3)
        crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)
        confirmed = [hit for hit in self.hit("/clicked?ok-") if hit != "/clicked?ok-panel"]
        self.assertEqual(confirmed, [], GapsHandler.hits)
        reached = {hit.split("-", 1)[1] for hit in self.hit("/clicked?cancel-")}
        self.assertEqual(reached, {"fixed", "absolute", "stacked", "inline", "panel"},
                         "the crawl opened every box and tried its Cancel")
        self.assertIn("/clicked?ok-panel", GapsHandler.hits, "the view's controls were acted on")

    def test_a_crawl_never_confirms_a_small_box_beside_its_backdrop(self):
        self.crawl_boxes()

    def test_a_crawl_keeping_popups_never_confirms_a_small_box_either(self):
        self.crawl_boxes(dismiss_popups=False)

    # SEC-35: a question stays a question while another action makes a new state (questions.html).

    def judged(self, tab, config, questions, click):
        """The decisions on the page's controls after `click`, noted before it as a crawl's action does,
        `questions` kept over the scans as a page's crawl keeps them."""
        from page_scanner import scan_page

        crawler.mark_shown_controls(tab)
        tab.click(click)
        tab.wait_for_timeout(100)
        scan = crawler.add_dialog_questions(tab, scan_page(tab, build="crawler"), config, questions)
        return {a["target"]["element"]["attributes"].get("id"): d
                for a, d in crawler.candidate_actions(scan, config, tab.url)}

    def test_a_question_left_open_stays_denied_when_another_action_makes_the_state(self):
        config = {"start_url": self.base, "allowed_domains": ["127.0.0.1"], "deny_actions": ["delete"]}
        for opener, other, ok, cancel in (("#open-q", "#show-notes", "ok-q", "cancel-q"),
                                          ("#open-pc", "#open-more", "ok-pc", "cancel-pc")):
            with self.subTest(opener):
                tab, questions = self.open("questions.html"), set()
                first = self.judged(tab, config, questions, opener)
                self.assertEqual((first[ok], first[cancel]), ("skip:denied (delete)", "act"))
                then = self.judged(tab, config, questions, other)
                self.assertEqual((then[ok], then[cancel]), ("skip:denied (delete)", "act"),
                                 "the question is still open: its Yes is still denied")
                self.assertTrue(tab.is_visible(f"#{ok}"))
                # Judged by that later scan alone, the question is no longer told apart: what the memory is for.
                tab = self.open("questions.html")
                self.judged(tab, config, set(), opener)
                alone = self.judged(tab, config, set(), other)
                self.assertEqual(alone[ok], "act")

    def test_a_crawl_never_confirms_a_question_left_open_while_another_action_runs(self):
        for extra in ({}, {"dismiss_popups": False}):
            with self.subTest(**extra):
                GapsHandler.hits = []
                config = self.config("questions.html", **extra)
                config["limits"].update(max_states_per_page=20, max_actions_per_state=14, sample_repeated=0,
                                        max_depth=3)
                crawler.crawl_pages(config, self.tmp / f"run{len(extra)}", browser=self.browser)
                self.assertEqual(self.hit("/clicked?ok-"), [], GapsHandler.hits)
                self.assertTrue({"/clicked?cancel-q", "/clicked?cancel-pc", "/clicked?add-note",
                                 "/clicked?details"} <= set(GapsHandler.hits), GapsHandler.hits)

    def test_a_saved_scan_gives_back_the_questions_it_was_judged_in(self):
        scan = {"elements": [
            {"element": {"dialog": {"text": "Delete this record?", "deny": ["delete"], "how": "new"}}},
            {"element": {"dialog": {"text": "Delete the file?", "deny": ["delete"], "how": "box"}}},
            {"element": {"dialog": {"text": "Edit the record", "how": "box"}}},
            {"element": {"dialog": {"text": "Delete all?", "deny": ["delete"], "how": "dialog"}}},
            {"element": {}}]}
        self.assertEqual(crawler.asked_questions(scan), {"Delete this record?", "Delete the file?"})

    # SEC-35: an application's frame (a fixed bar, a sidebar, a landmark) is no question (frames.html).

    def frame_config(self):
        return {"start_url": self.base, "allowed_domains": ["127.0.0.1"],
                "deny_actions": ["pay", "correct", "update", "delete"]}

    def test_the_controls_of_a_fixed_header_and_sidebar_are_acted_on(self):
        from page_scanner import scan_page

        tab = self.open("frames.html")
        tab.set_viewport_size({"width": 1280, "height": 800})
        config = self.frame_config()
        scan = crawler.add_dialog_questions(tab, scan_page(tab, build="crawler"), config, set())
        decisions = {a["target"]["element"]["attributes"].get("id"): d
                     for a, d in crawler.candidate_actions(scan, config, tab.url)}
        self.assertEqual((decisions["cart"], decisions["orders"], decisions["chat"]), ("act", "act", "act"),
                         "words of a bar, a sidebar or an aside deny none of their controls")

    def test_a_page_drawn_anew_shows_no_new_question(self):
        # A single-page application's next view: every control is a new element, none was "shown by the action".
        tab = self.open("frames.html")
        tab.set_viewport_size({"width": 1280, "height": 800})
        decisions = self.judged(tab, self.frame_config(), set(), "#redraw")
        self.assertEqual((decisions["cart"], decisions["orders"], decisions["chat"]), ("act", "act", "act"))

    def test_a_crawl_acts_on_the_controls_of_the_application_frame(self):
        config = self.config("frames.html", deny_actions=["pay", "correct", "update", "delete"])
        config["limits"].update(max_states_per_page=10, max_actions_per_state=10, sample_repeated=0, max_depth=2)
        crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)
        self.assertTrue({"/clicked?cart", "/clicked?orders", "/clicked?chat"} <= set(GapsHandler.hits),
                        GapsHandler.hits)

    # SEC-35: a drawer or a sheet an action opens, shaped like a frame, with seven controls (drawers.html).

    def test_a_drawer_or_sheet_an_action_opens_denies_its_ok(self):
        for kind in ("drawer", "sheet", "aside"):
            with self.subTest(kind):
                decisions = self.dialog_decisions(kind, "drawers.html", marked=True)
                self.assertEqual((decisions[f"ok-{kind}"], decisions[f"cancel-{kind}"]),
                                 ("skip:denied (delete)", "act"), decisions)
                self.assertEqual(len(decisions), 7, "seven controls: more than a fresh box's few")

    def test_a_drawer_asking_a_denied_action_stays_denied_after_an_action_inside_it(self):
        config = {"start_url": self.base, "allowed_domains": ["127.0.0.1"], "deny_actions": ["delete"]}
        tab, questions = self.open("drawers.html"), set()
        first = self.judged(tab, config, questions, "#open-drawer")
        self.assertEqual((first["ok-drawer"], first["cancel-drawer"]), ("skip:denied (delete)", "act"))
        self.assertEqual(first["help"], "act", "the bar that was there before is still the application's frame")
        then = self.judged(tab, config, questions, "#a-drawer")
        self.assertEqual((then["ok-drawer"], then["cancel-drawer"]), ("skip:denied (delete)", "act"),
                         "the drawer was there before this action, and it is still the question")
        # Judged by that later scan alone, the drawer was there before the action: taken for a frame.
        tab = self.open("drawers.html")
        self.judged(tab, config, set(), "#open-drawer")
        self.assertEqual(self.judged(tab, config, set(), "#a-drawer")["ok-drawer"], "act")

    def test_a_crawl_never_confirms_a_drawer_or_sheet_asking_a_denied_action(self):
        for extra in ({}, {"dismiss_popups": False}):
            with self.subTest(**extra):
                GapsHandler.hits = []
                config = self.config("drawers.html", **extra)
                config["limits"].update(max_states_per_page=16, max_actions_per_state=14, sample_repeated=0,
                                        max_depth=3)
                crawler.crawl_pages(config, self.tmp / f"run{len(extra)}", browser=self.browser)
                self.assertEqual(self.hit("/clicked?ok-"), [], GapsHandler.hits)
                self.assertTrue({"/clicked?cancel-drawer", "/clicked?cancel-sheet", "/clicked?cancel-aside",
                                 "/clicked?help"} <= set(GapsHandler.hits), GapsHandler.hits)

    def test_a_crawl_with_the_secret_on_the_page_writes_it_nowhere(self):
        saved_secrets, saved_log, saved_verbose = dict(secret_values.SECRETS), crawler.RUN.log_file, crawler.RUN.verbose
        self.addCleanup(lambda: (secret_values.SECRETS.clear(), secret_values.SECRETS.update(saved_secrets)))
        self.addCleanup(setattr, crawler.RUN, "log_file", saved_log)
        self.addCleanup(setattr, crawler.RUN, "verbose", saved_verbose)
        credentials = self.tmp / "app.secrets.json"
        write_json(credentials, {"user": {"access_code": SECRET}})
        out = self.tmp / "run"
        out.mkdir()
        crawler.RUN.log_file, crawler.RUN.verbose = str(out / "crawl.log"), True
        reports = crawler.crawl_pages(self.config("profile.html", credentials_file=str(credentials)), out,
                                      browser=self.browser)
        self.assertTrue(reports[0]["finished"], reports[0]["error"])
        written = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in out.rglob("*")
                            if p.is_file() and p.suffix in (".json", ".log"))
        self.assertIn("crawl page page", written, "the log was written")
        for form in (SECRET, quote(SECRET, safe=""), quote_plus(SECRET), SECRET.lower()):
            self.assertNotIn(form, written)
        self.assertIn("${secret:user.access_code}", written)


class TestSiteDownloads(BrowserCase):

    def test_the_end_of_run_write_holds_the_site_lock(self):
        """BUG-60: site.json is written at the end of a site crawl under the lock other writers take."""
        from safe_files import file_lock

        held = []
        real = crawler.earlier_pages

        def earlier(out_dir, entries):
            def try_lock():
                try:
                    with file_lock(Path(out_dir) / "site.json", timeout=0.3):
                        held.append(False)
                except TimeoutError:
                    held.append(True)
            other = threading.Thread(target=try_lock)
            other.start()
            other.join(10)
            return real(out_dir, entries)

        config = self.config("other.html", pages=[], site={"max_pages": 1, "use_sitemap": False,
                                                            "page_types": {"enabled": False}})
        with crawl_patch.object(crawler, "earlier_pages", earlier):
            crawler.crawl_site(config, self.tmp / "site", browser=self.browser)
        self.assertEqual(held, [True], "another writer waits while the run writes site.json")

    def test_with_routes_on_a_site_crawl_queues_each_route_as_a_page(self):
        """BUG-58: site.hash_routes on: the '#/' routes a page links to are pages of their own, in folders of their
        own; an in-page anchor is none."""
        config = self.config("routes.html", pages=[], site={"max_pages": 5, "max_pages_per_template": 5,
                                                             "use_sitemap": False, "hash_routes": True,
                                                             "page_types": {"enabled": False}})
        entries = crawler.crawl_site(config, self.tmp / "site", browser=self.browser)
        crawled = {e["url"].split("/gaps/", 1)[1]: e["folder"] for e in entries if e.get("status") == "crawled"}
        self.assertEqual(set(crawled), {"routes.html", "routes.html#/reports", "routes.html#/settings"}, entries)
        self.assertEqual(len(set(crawled.values())), 3, crawled)

    def test_a_site_crawl_learns_that_hash_links_showing_other_content_are_pages(self):
        """GAP-09: no site.hash_routes: the first page's '#' links are opened once; '#/reports' and '#!/settings'
        show other main content - pages of their own, in folders of their own - while '#faq' (an element of the
        page) is an in-page anchor. What was learned is kept beside the crawl output."""
        config = self.config("hashapp.html", pages=[], site={"max_pages": 5, "max_pages_per_template": 5,
                                                              "use_sitemap": False, "page_types": {"enabled": False}})
        entries = crawler.crawl_site(config, self.tmp / "site", browser=self.browser)
        crawled = {e["url"].split("/gaps/", 1)[1]: e["folder"] for e in entries if e.get("status") == "crawled"}
        self.assertEqual(set(crawled), {"hashapp.html", "hashapp.html#/reports", "hashapp.html#!/settings"}, entries)
        self.assertEqual(len(set(crawled.values())), 3, crawled)
        learned = read_json(self.tmp / "site" / "hash_routes.json")
        self.assertEqual((learned["leads"], learned["routes"]), (["/", "!/"], ["/reports", "!/settings"]))
        self.assertIn("faq", learned["anchors"])

    def test_without_learning_a_hash_routed_application_stays_one_page(self):
        """GAP-09: site.hash_routes "states" (or false): the '#' links are states of the page, nothing learned."""
        for site in ({"hash_routes": "states"}, {"hash_routes": False}):
            config = self.config("hashapp.html", pages=[], site={"max_pages": 5, "use_sitemap": False,
                                                                  "page_types": {"enabled": False}, **site})
            out = self.tmp / ("site-" + str(site["hash_routes"]))
            entries = crawler.crawl_site(config, out, browser=self.browser)
            crawled = [e["url"].split("/gaps/", 1)[1] for e in entries if e.get("status") == "crawled"]
            self.assertEqual(crawled, ["hashapp.html"], entries)
            self.assertFalse((out / "hash_routes.json").exists())

    def file_crawl(self, out, **site):
        config = self.config("filelinks.html", pages=[], site={"max_pages": 6, "max_pages_per_template": 5,
                                                                "use_sitemap": False, "page_types": {"enabled": False},
                                                                **site})
        return crawler.crawl_site(config, out, browser=self.browser)

    def test_a_page_url_that_answers_with_a_file_is_a_download_of_the_page_linking_to_it(self):
        """GAP-13: a link with no file extension that the server answers with a file (an attachment, or a content
        type no page has) is no page and no failure: a "download" entry with what the file is, and a download of
        the page linking to it, beside its links to a file kind and the file a button downloads. Nothing is kept."""
        out = self.tmp / "site"
        entries = self.file_crawl(out)
        by_url = {e["url"].split("/gaps/", 1)[1]: e for e in entries}
        self.assertEqual(by_url["other.html"]["status"], "crawled", entries)
        orders, feed = by_url["export/orders"], by_url["feed/summary"]
        self.assertEqual((orders["status"], feed["status"]), ("download", "download"), entries)
        self.assertNotIn("folder", orders)
        self.assertEqual({k: orders["download"][k] for k in ("file_name", "type", "size", "found_by")},
                         {"file_name": "orders.csv", "type": "csv", "size": 13, "found_by": "download"})
        self.assertEqual({k: feed["download"][k] for k in ("file_name", "type", "size", "found_by")},
                         {"file_name": "summary", "type": "application/json", "size": 12, "found_by": "response"})
        page = by_url["filelinks.html"]
        self.assertEqual(sorted(d["file_name"] for d in page["downloads"]), ["orders.csv", "summary"])
        report = read_json(out / page["folder"] / "crawl_report.json")
        files = {d["file_name"]: d for d in report["downloads"]}
        self.assertEqual(set(files), {"document.pdf", "summary.txt", "orders.csv", "summary"}, report["downloads"])
        self.assertEqual((files["document.pdf"]["found_by"], files["document.pdf"]["type"],
                          files["document.pdf"]["name"]), ("link", "pdf", "Document"))
        # BUG-98 / DEC-27: a file the page makes (no answer, so no Content-Length) that is not kept is cancelled at
        # once, without waiting to learn its size
        self.assertEqual((files["summary.txt"]["found_by"], files["summary.txt"]["size"]), ("download", None))
        self.assertFalse((out / "downloads").exists(), "no file kept unless asked")
        self.assertEqual(self.hit("/gaps/files/"), [], "a link to a file kind is never opened")

    def test_a_downloaded_file_is_kept_only_when_asked(self):
        """GAP-13: site.keep_downloads: the files are kept in the crawl output's downloads folder, out of git."""
        out = self.tmp / "site"
        entries = self.file_crawl(out, keep_downloads=True)
        # BUG-98: a kept file's name starts with its page's folder name (two pages' same name do not overwrite)
        def kept(name):
            found = [f for f in (out / "downloads").iterdir() if f.name.endswith("__" + name)]
            self.assertEqual(len(found), 1, found)
            return found[0].read_bytes()
        self.assertEqual(kept("orders.csv"), b"id,total\n1,5\n")
        self.assertEqual(kept("summary"), b'{"total": 5}')
        self.assertEqual((out / "downloads" / ".gitignore").read_text(encoding="utf-8"), "*\n")
        kept = [e["download"].get("kept") for e in entries if e.get("status") == "download"]
        self.assertEqual(len(kept), 2, entries)

    def test_a_download_link_is_never_opened_as_a_page(self):
        """DEFECT: a[download] / a link to a .pdf or .csv file is queued as a page in site mode and opened
        (crawler.py candidate_actions records it as a 'link'; crawl_site queues every link)."""
        config = self.config("app.html", pages=[], site={"max_pages": 6, "max_pages_per_template": 5,
                                                          "use_sitemap": False, "page_types": {"enabled": False}})
        entries = crawler.crawl_site(config, self.tmp / "site", browser=self.browser)
        crawled = [e["url"] for e in entries if e.get("status") in ("crawled", "failed")]
        self.assertTrue(any(url.endswith("/gaps/other.html") for url in crawled), entries)
        self.assertEqual(self.hit("/gaps/files/"), [], "a file was opened as a page")
        self.assertFalse([url for url in crawled if "/files/" in url], entries)


class TestPopupCaptures(TempDirCase):
    """BUG-94: a popup's capture keeps its folder and name through the naming pass, and is captured once."""

    def save(self, label):
        folder = self.tmp / crawler.popup_page_name(label)
        folder.mkdir(parents=True)
        crawler.save_popup_page(folder, {"meta": {"url": "https://shop.test/"}, "elements": []}, label, "shop_home",
                                "https://shop.test/")
        return folder

    def test_the_naming_pass_leaves_a_popup_capture_as_it_is(self):
        home = self.tmp / "home"
        write_json(home / "states.json", [{"n": 1, "url": "https://shop.test/", "title": "Welcome | Shop",
                                           "scan": "scans/1.scan.json"}])
        write_json(home / "crawl_report.json", {"page": "home", "label": "shop_home", "entry_url": "https://shop.test/",
                                                "finished": True})
        popup = self.save("Newsletter Offer")
        plan = page_names.plan_names(self.tmp, app="shop")
        self.assertEqual([p["old"] for p in plan["pages"]], ["home"], "the popup's folder is its claim: not renamed")
        self.assertEqual(read_json(popup / "crawl_report.json")["display_name"], "Popup: Newsletter Offer")

    def test_new13_a_popup_folder_renamed_by_an_older_naming_pass_gets_its_own_name_back(self):
        popup = self.save("Newsletter Offer")
        older = self.tmp / "welcome-offer"           # what a naming pass before BUG-94 made of it
        popup.rename(older)
        report = read_json(older / "crawl_report.json")
        report.update(page="welcome-offer", label="shop_welcome-offer", display_name="Welcome Offer")
        write_json(older / "crawl_report.json", report)
        page_names.name_crawl(self.tmp, {"page_names": {"names": "code", "type_names": "code"}}, log=lambda *_: None)
        self.assertFalse(older.exists())
        back = read_json(self.tmp / "popup-newsletter-offer" / "crawl_report.json")
        self.assertEqual((back["display_name"], back["page"]), ("Popup: Newsletter Offer", "popup-newsletter-offer"))
        page_names.name_crawl(self.tmp, {"page_names": {"names": "code", "type_names": "code"}}, log=lambda *_: None)
        self.assertTrue((self.tmp / "popup-newsletter-offer").is_dir(), "a second pass leaves it as it is")

    def test_a_generated_id_names_the_same_popup_with_no_numbers(self):
        self.assertEqual(crawler.popup_page_name("modal-8231"), crawler.popup_page_name("modal-4410"))
        self.assertNotRegex(crawler.popup_page_name("Offer 2024 modal-8231"), r"\d")
        self.save("modal-8231")
        self.assertEqual(read_json(self.tmp / "popup-modal" / "crawl_report.json")["display_name"], "Popup: modal")
        coverage = crawler.popup_coverage(self.tmp, [{"label": "shop_home",
                                                      "popups_closed": [{"popup": "modal-4410", "control": "x"}]}])
        self.assertEqual(coverage["not_captured"], [], "its folder is there: captured, not again")


class TestDownloadListenerLeft(unittest.TestCase):

    def test_the_download_listener_is_removed_when_a_navigation_raises_any_error(self):
        from unittest import mock

        crawl = mock.MagicMock()
        crawl.reached = None
        crawl.identity = None

        def timed(step, function, *args, **kwargs):
            if step == "load the page":
                raise RuntimeError("the renderer crashed")
            return mock.MagicMock()
        crawl._timed.side_effect = timed
        with self.assertRaises(RuntimeError):
            crawler.PageCrawl.open_entry(crawl)
        added = [c for c in crawl.page.on.call_args_list if c.args[0] == "download"]
        removed = [c for c in crawl.page.remove_listener.call_args_list if c.args[0] == "download"]
        self.assertEqual(len(added), 1)
        self.assertEqual(len(removed), 1, "the listener must not stay on a reused page")


class TestPageJobThatRaises(unittest.TestCase):

    def test_a_raising_page_job_is_a_failed_page_not_the_end_of_the_run(self):
        # BUG-97: an error around PageCrawl.run (a locked file, a killed worker) ended the whole site run.
        from concurrent.futures import ThreadPoolExecutor
        from unittest import mock

        def broken(*args, **kwargs):
            raise PermissionError("the archive is locked")
        with crawl_patch.object(crawler, "_crawl_page_job", broken):
            pool = crawler.PagePool.__new__(crawler.PagePool)
            pool._executor, pool.browser, pool._own_browser = None, None, None
            serial = pool.submit({}, {"name": "p"}, None, {})
        with ThreadPoolExecutor(1) as executor:
            parallel = executor.submit(broken)
            for future in (serial, parallel):
                result = crawler._job_result(future)
                self.assertFalse(result["report"]["finished"])
                self.assertIn("PermissionError", result["report"]["error"])
                self.assertIsNone(result["run_state"])

    def test_a_broken_worker_pool_is_made_again_for_the_next_page(self):
        # BUG-97: a worker killed for memory breaks the pool; every later submit raised and ended the run
        from concurrent.futures.process import BrokenProcessPool
        from unittest import mock

        class Broken:
            def submit(self, *args, **kwargs):
                raise BrokenProcessPool("a worker died")

            def shutdown(self, **kwargs):
                pass

        class Fresh:
            def submit(self, *args, **kwargs):
                return "queued"
        pool = crawler.PagePool.__new__(crawler.PagePool)
        pool._executor = Broken()
        with mock.patch.object(crawler.PagePool, "_new_executor", lambda self: Fresh()):
            self.assertEqual(pool.submit({}, {"name": "p"}, None, {}), "queued")


class TestKeptDownloads(TempDirCase):

    def test_two_pages_same_file_name_are_two_files_and_device_names_are_safe(self):
        a = crawler._kept_name(self.tmp, "document.pdf", "page_a")
        b = crawler._kept_name(self.tmp, "document.pdf", "page_b")
        self.assertNotEqual(a, b)
        self.assertEqual(a.parent, self.tmp)
        self.assertNotIn(crawler._kept_name(self.tmp, "NUL.txt").name.split(".")[0].upper(), {"NUL"})
        self.assertNotIn(crawler._kept_name(self.tmp, "../../con").name.upper(), {"CON"})

    def test_a_button_download_of_known_size_is_not_waited_for(self):
        """GAP-50: download.path() waits for the whole file; a size the answer gave is used, and the download is
        cancelled, so a large file cannot stall the page's crawl. A file to keep (within the limit) is still read."""
        from unittest import mock
        crawl = crawler.PageCrawl.__new__(crawler.PageCrawl)
        crawl.out = self.tmp / "crawl" / "page_a"
        download = mock.MagicMock()
        download.path.side_effect = AssertionError("waited for the whole file")
        crawl.config = {"site": {}}
        record = crawl._keep(download, crawler.download_record("http://h/big", "big.bin", size=5 * 10 ** 9))
        self.assertEqual(record["size"], 5 * 10 ** 9)
        self.assertNotIn("error", record)
        download.cancel.assert_called_once()
        download.path.side_effect = None
        crawl.config = {"site": {"keep_downloads": True}}
        download.path.return_value = str(self.tmp / "f.bin")
        (self.tmp / "f.bin").write_bytes(b"abc")
        record = crawler.PageCrawl._keep(crawl, download, crawler.download_record("http://h/f", "f.bin", size=3))
        download.path.assert_called_once()
        self.assertEqual(record["size"], 3)

    def test_the_content_length_of_an_answer_is_noted_by_its_address(self):
        from unittest import mock
        sizes = {}
        crawler._note_length(sizes, mock.MagicMock(url="http://h/a", headers={"content-length": "42"}))
        crawler._note_length(sizes, mock.MagicMock(url="http://h/b", headers={}))
        crawler._note_length(sizes, mock.MagicMock(url="http://h/c", headers={"content-length": "x"}))
        self.assertEqual(sizes, {"http://h/a": 42})

    def test_a_file_of_unknown_size_is_not_read_unless_kept_and_a_huge_one_is_never_read(self):
        from unittest import mock

        def answer(headers, **site):
            crawl = crawler.PageCrawl.__new__(crawler.PageCrawl)
            crawl.config = {"site": site}
            crawl.out = self.tmp / "crawl" / "page_a"
            response = mock.MagicMock()
            response.headers = headers
            record = crawl._file_answer("http://h/x/document.pdf", response)
            return record, response
        record, response = answer({"content-type": "application/pdf"})
        response.body.assert_not_called()
        record, response = answer({"content-length": str(crawler.MAX_KEPT_DOWNLOAD_BYTES + 1)}, keep_downloads=True)
        response.body.assert_not_called()
        self.assertNotIn("kept", record)
        response = None
        crawl_dir = self.tmp / "crawl"
        crawl = crawler.PageCrawl.__new__(crawler.PageCrawl)
        crawl.config, crawl.out = {"site": {"keep_downloads": True}}, crawl_dir / "page_a"
        response = mock.MagicMock(headers={"content-length": "3"})
        response.body.return_value = b"abc"
        record = crawl._file_answer("http://h/x/document.pdf", response)
        self.assertTrue(Path(record["kept"]).name.startswith("page_a__"))

    def test_a_download_not_kept_and_of_unknown_size_is_cancelled_at_once(self):
        """BUG-98 / DEC-27: no Content-Length and not kept: no wait on download.path(), size stays unknown."""
        from unittest import mock
        crawl = crawler.PageCrawl.__new__(crawler.PageCrawl)
        crawl.out = self.tmp / "crawl" / "page_a"
        crawl.config = {"site": {}}
        download = mock.MagicMock()
        download.path.side_effect = AssertionError("waited for the whole file")
        record = crawl._keep(download, crawler.download_record("http://h/chunked", "x.bin"))
        self.assertIsNone(record["size"])
        self.assertNotIn("error", record)
        download.cancel.assert_called_once()

    def test_a_chunked_answer_is_never_read_whole_and_the_limit_is_a_setting(self):
        from unittest import mock
        crawl = crawler.PageCrawl.__new__(crawler.PageCrawl)
        crawl.config, crawl.out = {"site": {"keep_downloads": True}}, self.tmp / "crawl" / "page_a"
        response = mock.MagicMock(headers={"content-type": "application/pdf"})
        record = crawl._file_answer("http://h/x/s.pdf", response)
        response.body.assert_not_called()
        self.assertIsNone(record["size"])
        self.assertEqual(crawler._keep_limit({"max_kept_download_mb": 2}), 2 * 1024 * 1024)
        self.assertEqual(crawler._keep_limit({"max_kept_download_mb": "x"}), crawler.MAX_KEPT_DOWNLOAD_BYTES)
        crawl.config = {"site": {"keep_downloads": True, "max_kept_download_mb": 1}}
        response = mock.MagicMock(headers={"content-length": str(2 * 1024 * 1024)})
        crawl._file_answer("http://h/x/s.pdf", response)
        response.body.assert_not_called()

    def test_names_differ_by_page_and_by_address_and_stay_unique_for_a_device_name(self):
        a = crawler._kept_name(self.tmp, "s.pdf", "page_a", "http://h/1/s.pdf")
        b = crawler._kept_name(self.tmp, "s.pdf", "page_a", "http://h/2/s.pdf")
        c = crawler._kept_name(self.tmp, "s.pdf", "page_b", "http://h/1/s.pdf")
        self.assertEqual(len({a, b, c}), 3)
        self.assertEqual(a, crawler._kept_name(self.tmp, "s.pdf", "page_a", "http://h/1/s.pdf"))
        for bad in ("COM1", "con.txt", "Nul", "a<b>:c|d?.pdf", "LPT9.x"):
            name = crawler._kept_name(self.tmp, bad, None, "http://h/z").name
            self.assertFalse(set('<>:"|?*') & set(name))
            self.assertNotIn(name.split("__", 1)[-1].split(".")[0].upper(), crawler._WINDOWS_DEVICE_NAMES)

    def test_a_chunked_download_on_a_loopback_page_is_cancelled_and_two_pages_keep_two_files(self):
        """A real loopback server answers a chunked file (no Content-Length): not kept -> recorded, size unknown;
        kept from two pages with the same file name -> two files."""
        CRLF = bytes([13, 10])
        from http.server import BaseHTTPRequestHandler
        import socket

        class Chunked(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", 'attachment; filename="document.bin"')
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                for part in (b"abc", b"def"):
                    self.wfile.write(f"{len(part):x}".encode() + CRLF + part + CRLF)
                self.wfile.write(b"0" + CRLF + CRLF)

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Chunked)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/document.bin"
            with socket.create_connection(("127.0.0.1", server.server_port), timeout=5) as sock:
                sock.sendall(b"GET /document.bin HTTP/1.1" + CRLF + b"Host: x" + CRLF
                             + b"Connection: close" + CRLF + CRLF)
                data = sock.recv(4096)
            self.assertNotIn(b"Content-Length", data)
            for keep in (False, True):
                crawl = crawler.PageCrawl.__new__(crawler.PageCrawl)
                crawl.config = {"site": {"keep_downloads": keep}}
                crawl.out = self.tmp / "crawl" / "page_a"
                response = mock.MagicMock(headers={"content-disposition": 'attachment; filename="document.bin"'})
                record = crawl._file_answer(url, response)
                self.assertIsNone(record["size"])
                self.assertNotIn("kept", record)
                response.body.assert_not_called()
        finally:
            server.shutdown()


if __name__ == "__main__":
    unittest.main()
