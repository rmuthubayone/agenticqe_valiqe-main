"""
NEW-217: a crawl's page types worked out again with a person's corrections, without a new crawl and without writing
into the crawl (type_corrections.py); a build reads the corrected types as the map does (crawl_scans.page_types, the
file QE_CORRECTED_TYPES names), and its crawl input changes with them (stages_identify.crawl_fingerprint).

Offline: a small crawl written here; no browser.

Run (worktree root, Git Bash):
    python -m unittest agent.tests.test_type_corrections -v
"""

import hashlib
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

import crawl_scans  # noqa: E402
import crawler  # noqa: E402
import type_corrections  # noqa: E402

SITE = "https://bank.test"
# One component library: a textbox and a button per name pair, so the control kinds alone join every form.
PAGES = [("login", "/login", ("user", "password")),
         ("transfer", "/transfer", ("amount", "account")),
         ("calculator", "/calculator", ("rate", "term")),
         ("profile", "/profile", ("phone", "address")),
         ("help", "/help", ("user", "password"))]      # like the sign-in page; an older crawl gave it its own type


def control(key, role, tag, name):
    return {"key": key, "element": {"tag": tag, "role": role, "accessibleName": name, "text": name,
                                    "attributes": {}, "parent": {"tag": "form"}, "region": "main",
                                    "cssPath": f"#{key}"}}


def scan(url, *names):
    elements = []
    for i, name in enumerate(names):
        elements.append(control(f"t{i}", "textbox", "input", f"{name} field"))
        elements.append(control(f"b{i}", "button", "button", f"{name} button"))
    return {"meta": {"url": url, "title": "Example Bank"}, "elements": elements}


def snapshot(folder):
    """Every file under folder with its bytes' hash, size and modified time: a crawl written into shows."""
    out = {}
    for path in sorted(Path(folder).rglob("*")):
        if path.is_file():
            stat = path.stat()
            out[str(path)] = (stat.st_size, stat.st_mtime_ns, hashlib.sha1(path.read_bytes()).hexdigest())
    return out


class CrawlCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "crawl"
        site = []
        for name, path, words in PAGES:
            page = scan(SITE + path, *words)
            report = crawler.write_scan_page(self.root / name, page, SITE + path, name, f"app_{name}")
            kind = "app_help" if name == "help" else "app_login"    # the crawl's own types: kinds alone join them
            report.update(page_type=kind, light=False, source=None, page_structure=crawler.page_structure(page))
            (self.root / name / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
            site.append({"url": SITE + path, "template": path, "name": name, "folder": name, "status": "crawled",
                         "page_type": kind})
        # a test run's snapshot of the transfer page, typed as the crawled page at its address was then
        shot = self.root / f"{crawl_scans.CAPTURED_PREFIX}transfer-step"
        crawler.write_scan_page(shot, scan(SITE + "/transfer", "amount", "account"), SITE + "/transfer",
                                shot.name, shot.name)
        report = json.loads((shot / "crawl_report.json").read_text(encoding="utf-8"))
        report.update(page_type="app_login", captured={"test": "t1", "step": 2})
        (shot / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
        (self.root / "site.json").write_text(json.dumps(site), encoding="utf-8")
        (self.root / "page_types.json").write_text(json.dumps({
            "app_login": {"name": "Entry Form", "code_name": "Login", "model_name": "Entry Form"},
            "app_help": {"name": "Help", "code_name": "Help"}}), encoding="utf-8")
        crawl_scans._REPORT_INDEX.clear()

    def tearDown(self):
        crawl_scans._REPORT_INDEX.clear()
        self._tmp.cleanup()

    @staticmethod
    def config(**types):
        return {"app": "bank", "start_url": SITE + "/", "site": {"page_types": types}}

    def kept(self, result):
        """The result kept where the portal keeps it: outside the crawl."""
        file = self.tmp / "portal-data" / "page_types" / "crawl.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(result), encoding="utf-8")
        return file


class TestRetype(CrawlCase):
    def test_a_correction_types_the_crawl_again_and_nothing_is_written_into_it(self):
        before = snapshot(self.root)
        result = type_corrections.retype(self.root, self.config(not_one_type=["/login /transfer"]))
        self.assertEqual(snapshot(self.root), before, "the crawl folder is read only: not one file written")
        self.assertTrue(result["rules"]["finer_look"], "the correction chose the finer look: forms told apart")
        self.assertEqual(result["types"], {
            "transfer": "app_transfer", "calculator": "app_calculator", "profile": "app_profile",
            f"{crawl_scans.CAPTURED_PREFIX}transfer-step": "app_transfer"},
            "the corrected page and the unlike forms nobody corrected are split; the snapshot takes its page's type")
        self.assertNotIn("help", result["types"], "a page the correction does not move keeps the crawl's type")
        self.assertEqual(result["names"]["app_transfer"], "Transfer")
        self.assertEqual(result["names"]["app_login"], "Login",
                         "a type that lost most of its pages drops the name the model gave it for them")
        self.assertEqual((result["types_before"], result["types_after"]), (2, 5))
        self.assertEqual(result["stamp"], type_corrections.crawl_stamp(self.root))

    def test_a_correction_the_control_kinds_agree_with_moves_nothing(self):
        """A shop's look-alike product pages: kinds alone keep them one type; a person saying so changes no page
        (the finer look that would split them is not taken)."""
        result = type_corrections.retype(self.root, self.config(one_type=["/login /transfer"]))
        self.assertFalse(result["rules"].get("finer_look"))
        self.assertEqual((result["types"], result["moved"]), ({}, []))

    def test_a_person_s_name_is_kept(self):
        types = json.loads((self.root / "page_types.json").read_text(encoding="utf-8"))
        types["app_login"]["name"] = "Sign-in and forms"            # edited by a person
        (self.root / "page_types.json").write_text(json.dumps(types), encoding="utf-8")
        result = type_corrections.retype(self.root, self.config(not_one_type=["/login /transfer"]))
        self.assertNotIn("app_login", result["names"])


class TestABuildReadsTheCorrectedTypes(CrawlCase):
    def test_page_types_reads_the_kept_file_for_its_crawl_only(self):
        file = self.kept(type_corrections.retype(self.root, self.config(not_one_type=["/login /transfer"])))
        ids = {}
        self.assertEqual(crawl_scans.page_types(self.root, ids)["app_transfer"], "Entry Form", "no file named")
        with mock.patch.dict(os.environ, {type_corrections.ENV: str(file)}):
            ids = {}
            names = crawl_scans.page_types(self.root, ids)
            self.assertEqual((ids["app_transfer"], names["app_transfer"]), ("app_transfer", "Transfer"))
            self.assertEqual(names["app_login"], "Login")
            self.assertEqual(names[f"{crawl_scans.CAPTURED_PREFIX}transfer-step"], "Transfer")
            ids = {}
            crawl_scans.page_types(self.root, ids, keep=True)
            self.assertEqual(ids["app_transfer"], "app_login", "the crawler's own call types its crawl itself")
            # another crawl: the file is not its own
            other = self.tmp / "other"
            shutil.copytree(self.root, other)
            ids = {}
            crawl_scans.page_types(other, ids)
            self.assertEqual(ids["app_transfer"], "app_login", "another crawl does not read this crawl's types")
            # the crawl written again with a page typed otherwise: the file no longer holds as it is, its types are
            # worked out again from the corrections kept with them (NEW-234)
            report = self.root / "help" / "crawl_report.json"
            report.write_text(json.dumps({**json.loads(report.read_text(encoding="utf-8")), "page_type": "app_login"}),
                              encoding="utf-8")
            ids = {}
            crawl_scans.page_types(self.root, ids)
            self.assertEqual(ids["app_transfer"], "app_transfer")
            self.assertIsNone(type_corrections.load(self.root, file, again=False), "as kept, it no longer holds")


class TestNamesDoNotUndoTheCorrections(CrawlCase):
    """NEW-229: the kept corrected types hold while what the types are worked out from is unchanged - a test run's
    capture named after it, a page named again, site.json written again with the same pages - and no longer as kept
    once a real new page is crawled (NEW-234: then worked out again from the corrections kept with them)."""

    def setUp(self):
        super().setUp()
        self.file = self.kept(type_corrections.retype(self.root, self.config(not_one_type=["/login /transfer"])))

    def held(self):
        """(the kept types as kept - None: they no longer hold as they are -, the build's type of the transfer page):
        both read type_corrections.load."""
        crawl_scans._REPORT_INDEX.clear()
        kept = type_corrections.load(self.root, self.file, again=False)
        with mock.patch.dict(os.environ, {type_corrections.ENV: str(self.file)}):
            ids = {}
            crawl_scans.page_types(self.root, ids)
        return (kept or {}).get("types"), ids["app_transfer"]

    def test_a_capture_named_after_the_correction_keeps_them(self):
        types, built = self.held()
        self.assertEqual((types["transfer"], built), ("app_transfer", "app_transfer"))
        shot = self.root / f"{crawl_scans.CAPTURED_PREFIX}profile-step"
        crawler.write_scan_page(shot, scan(SITE + "/profile", "phone", "address"), SITE + "/profile",
                                shot.name, shot.name)
        report = json.loads((shot / "crawl_report.json").read_text(encoding="utf-8"))
        report.update(captured={"test": "t2", "step": 1})
        (shot / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
        site_before = (self.root / "site.json").stat().st_mtime_ns
        renamed = crawl_scans.captured_named(self.root, shot)        # page_names.apply_names: site.json written
        self.assertNotEqual(renamed.name, shot.name, "the capture was named")
        self.assertNotEqual((self.root / "site.json").stat().st_mtime_ns, site_before, "site.json was written")
        types, built = self.held()
        self.assertEqual((types or {}).get("transfer"), "app_transfer", "the map keeps the corrected types")
        self.assertEqual(built, "app_transfer", "and so does the build")

    def test_a_page_named_again_keeps_them(self):
        import page_names
        page_names.record_name(self.root, "help", "Support centre")
        report = self.root / "help" / "crawl_report.json"
        known = json.loads(report.read_text(encoding="utf-8"))
        report.write_text(json.dumps({**known, "display_name": "Support centre"}), encoding="utf-8")
        self.assertEqual(page_names.restamp(self.root), ["help"])
        site = json.loads((self.root / "site.json").read_text(encoding="utf-8"))
        self.assertEqual(next(e for e in site if e["folder"] == "help")["display_name"], "Support centre")
        self.assertEqual(self.held(), (self.held()[0], "app_transfer"))
        self.assertEqual(self.held()[0].get("transfer"), "app_transfer", "a name changes no type")
        site_file = self.root / "site.json"
        site_file.write_text(site_file.read_text(encoding="utf-8") + " ", encoding="utf-8")
        self.assertEqual(self.held()[1], "app_transfer", "site.json written again with the same pages")

    def crawl_page(self, name, path, *words):
        """A page the crawl adds, typed by the control kinds alone as the crawl types its pages."""
        page = scan(SITE + path, *words)
        report = crawler.write_scan_page(self.root / name, page, SITE + path, name, f"app_{name}")
        report.update(page_type="app_login", light=False, source=None, page_structure=crawler.page_structure(page))
        (self.root / name / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
        site = json.loads((self.root / "site.json").read_text(encoding="utf-8"))
        site.append({"url": SITE + path, "template": path, "name": name, "folder": name, "status": "crawled",
                     "page_type": "app_login"})
        (self.root / "site.json").write_text(json.dumps(site), encoding="utf-8")

    def worked_out_again(self):
        """(the kept types worked out again for the crawl as it is now, the build's ids): nothing written."""
        before = snapshot(self.root), self.file.read_text(encoding="utf-8")
        crawl_scans._REPORT_INDEX.clear()
        kept = type_corrections.load(self.root, self.file)
        with mock.patch.dict(os.environ, {type_corrections.ENV: str(self.file)}):
            ids = {}
            crawl_scans.page_types(self.root, ids)
        self.assertEqual((snapshot(self.root), self.file.read_text(encoding="utf-8")), before,
                         "worked out in memory: not one file of the crawl, nor the kept file, written")
        self.assertEqual(kept["stamp"], type_corrections.crawl_stamp(self.root))
        return kept["types"], ids

    def test_a_real_new_page_has_them_worked_out_again(self):
        """NEW-234: a page crawled since does not drop the corrections; it is typed by the same rules."""
        self.crawl_page("loans", "/loans", "rate", "term")             # a form like the calculator's
        types, built = self.held()
        self.assertIsNone(types, "a page added: the kept types no longer hold as they are")
        self.assertEqual(built, "app_transfer", "the build works them out again")
        types, ids = self.worked_out_again()
        self.assertEqual((types["transfer"], types["calculator"]), ("app_transfer", "app_calculator"))
        self.assertEqual(types["loans"], "app_calculator", "the new page typed by the same rules")
        self.assertEqual((ids["app_transfer"], ids["app_loans"]), ("app_transfer", "app_calculator"))

    def test_a_page_crawled_again_with_other_controls_has_them_worked_out_again(self):
        """NEW-234: the corrected page crawled again with one more field: still not one type with the sign-in."""
        page = scan(SITE + "/transfer", "amount", "account", "memo")
        report = self.root / "transfer" / "crawl_report.json"
        known = json.loads(report.read_text(encoding="utf-8"))
        report.write_text(json.dumps({**known, "page_structure": crawler.page_structure(page)}), encoding="utf-8")
        self.assertIsNone(self.held()[0], "as kept, they no longer hold")
        types, ids = self.worked_out_again()
        self.assertEqual(types["transfer"], "app_transfer")
        self.assertEqual(ids["app_transfer"], "app_transfer")
        self.assertNotEqual(ids["app_transfer"], ids["app_login"])

    def test_the_crawl_s_folders_named_again_keep_them(self):
        """NEW-234: naming the crawl again gives a page another folder; the corrections name URL templates, not
        folders, so the renamed page keeps its corrected type."""
        (self.root / "transfer").rename(self.root / "money-transfer")
        site = json.loads((self.root / "site.json").read_text(encoding="utf-8"))
        entry = next(e for e in site if e["folder"] == "transfer")
        entry.update(folder="money-transfer", name="money-transfer")
        (self.root / "site.json").write_text(json.dumps(site), encoding="utf-8")
        self.assertIsNone(type_corrections.load(self.root, self.file, again=False))
        types, ids = self.worked_out_again()
        self.assertNotIn("transfer", types, "no folder that is gone")
        self.assertNotIn(types.get("money-transfer"), (None, "app_login"), "the renamed page keeps its own type")
        self.assertNotEqual(ids["app_transfer"], ids["app_login"], "and so does the build")

    def test_a_correction_the_person_removes_is_gone_after_the_rework(self):
        both = self.config(not_one_type=["/login /transfer"], one_type=["/transfer /help"])
        self.file = self.kept(type_corrections.retype(self.root, both))
        self.crawl_page("loans", "/loans", "rate", "term")
        types, _ = self.worked_out_again()
        self.assertEqual(types["help"], types["transfer"], "a correction still said is worked out again")
        # the person removes the one-type line: saving it works the types out again (the portal, retype)
        self.file = self.kept(type_corrections.retype(self.root, self.config(not_one_type=["/login /transfer"])))
        self.crawl_page("savings", "/savings", "rate", "term")
        types, ids = self.worked_out_again()
        self.assertNotIn("help", types, "the removed correction is gone: help keeps the crawl's type")
        self.assertEqual((ids["app_help"], ids["app_transfer"]), ("app_help", "app_transfer"))
        kept = json.loads(self.file.read_text(encoding="utf-8"))
        self.assertNotIn("together", kept["rule_set"])

    def test_a_file_kept_before_holds_while_site_json_is_as_it_was(self):
        """A result kept before NEW-229 has [modified ns, size] of site.json as its stamp; once site.json changes,
        its types are worked out again from the rules it described (kept before the rule set was, NEW-234) - also
        from the pages its corrections moved (kept before round 75 listed the pairs)."""
        data = json.loads(self.file.read_text(encoding="utf-8"))
        data.pop("rule_set")
        stat = (self.root / "site.json").stat()
        self.file.write_text(json.dumps({**data, "stamp": [stat.st_mtime_ns, stat.st_size]}), encoding="utf-8")
        self.assertEqual(self.held()[1], "app_transfer")
        self.file.write_text(json.dumps({**data, "stamp": [stat.st_mtime_ns - 1, stat.st_size]}), encoding="utf-8")
        self.assertIsNone(self.held()[0])
        self.assertEqual(self.worked_out_again()[0]["transfer"], "app_transfer")
        older = {**data, "stamp": [stat.st_mtime_ns - 1, stat.st_size],
                 "rules": {k: v for k, v in data["rules"].items() if k not in ("apart", "together")}}
        self.file.write_text(json.dumps(older), encoding="utf-8")
        self.assertEqual(self.worked_out_again()[0]["transfer"], "app_transfer")

    def test_the_route_s_crawl_input_changes_with_the_corrected_types(self):
        import stages_identify
        file = self.kept(type_corrections.retype(self.root, self.config(not_one_type=["/login /transfer"])))
        plain = stages_identify.crawl_fingerprint(self.root)
        with mock.patch.dict(os.environ, {type_corrections.ENV: str(file)}):
            corrected = stages_identify.crawl_fingerprint(self.root)
        self.assertNotEqual(plain, corrected, "a build made before the correction is not reused")
        with mock.patch.dict(os.environ, {type_corrections.ENV: str(self.tmp / "missing.json")}):
            self.assertEqual(stages_identify.crawl_fingerprint(self.root), plain, "no file: as before")

    def test_the_publish_check_groups_pages_by_the_corrected_types(self):
        """template_check: a locator is checked on every crawled page of its page type - the corrected one."""
        import template_check
        file = self.kept(type_corrections.retype(self.root, self.config(not_one_type=["/login /transfer"])))
        folders = lambda pages, label: sorted(p.name for p in pages[label][1])
        self.assertIn("transfer", folders(template_check.pages_by_label(self.root), "app_login"))
        with mock.patch.dict(os.environ, {type_corrections.ENV: str(file)}):
            pages = template_check.pages_by_label(self.root)
        self.assertEqual(folders(pages, "app_transfer"), [f"{crawl_scans.CAPTURED_PREFIX}transfer-step", "transfer"])
        self.assertNotIn("transfer", folders(pages, "app_login"))
        self.assertIn("Transfer", pages, "a generated page named after its corrected type")

    def test_a_build_s_crawl_reads_the_corrected_types(self):
        import concrete_steps
        file = self.kept(type_corrections.retype(self.root, self.config(not_one_type=["/login /transfer"])))
        self.assertEqual(concrete_steps.Crawl(self.root).type["transfer"], "Entry Form")
        with mock.patch.dict(os.environ, {type_corrections.ENV: str(file)}):
            self.assertEqual(concrete_steps.Crawl(self.root).type["transfer"], "Transfer")


class StandInPool:
    """A page pool that 'opens' a page by writing its scan (no browser): each URL's controls from PAGES or MORE; the
    sign-in page links to the pages in LINKS."""

    MORE = {"/payments": ("amount", "account")}
    LINKS = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def submit(self, site_config, page_config, folder, run_state, **kwargs):
        path = page_config["url"][len(SITE):]
        words = dict(((p, w) for _, p, w in PAGES), **self.MORE)[path]
        page = scan(page_config["url"], *words)
        report = crawler.write_scan_page(folder, page, page_config["url"], page_config["name"],
                                         page_config.get("label") or f"app_{Path(folder).name}")
        report.update(light=bool(page_config.get("scan_only")), page_structure=crawler.page_structure(page),
                      links=list(self.LINKS) if path == "/login" else [])
        (Path(folder) / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
        return mock.Mock(result=lambda: {"report": report})


class TestEveryWayInReadsTheCorrections(CrawlCase):
    """
    NEW-226: a page that gets its type outside a site crawl - crawled again, scanned alone, found by a re-crawl from
    a page, or captured by a test run - reads a person's corrections as the crawl does (page_types.TypeRules.said,
    with the look they choose): it never rejoins a type the person split it from, and joins the type they joined
    it to. The fixture's control kinds alone join every page (one component library).
    """

    def settled(self, folder, previous=True, **types):
        report = json.loads((self.root / folder / "crawl_report.json").read_text(encoding="utf-8"))
        before = dict(report) if previous else None
        kind = crawler.settle_page_type(self.root, self.root / folder, before, self.config(**types))
        (self.root / folder / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")   # as it was
        return kind

    def test_a_page_crawled_again(self):
        self.assertEqual(self.settled("transfer"), "app_login", "no correction: it keeps the type it is alike")
        self.assertEqual(self.settled("transfer", not_one_type=["/login /transfer"]), "app_transfer",
                         "a person split it from the sign-in page: it does not rejoin that type")
        self.assertEqual(self.settled("calculator", not_one_type=["/login /transfer"]), "app_calculator",
                         "the look the correction chose splits an unlike form nobody corrected, as the crawl does")
        self.assertEqual(self.settled("calculator", not_one_type=["/login /transfer"],
                                      one_type=["/calculator /login"]), "app_login",
                         "a person joined it to the sign-in page: it stays with that type whatever the look")
        self.assertEqual(self.settled("help"), "app_help")
        self.assertEqual(self.settled("help", one_type=["/help /transfer"]), "app_login",
                         "joined to a page of another type: that type, before its earlier one")

    def test_a_page_scanned_alone(self):
        crawler.write_scan_page(self.root / "payments", scan(SITE + "/payments", "amount", "account"),
                                SITE + "/payments", "payments", "app_payments")
        self.assertEqual(self.settled("payments", previous=False), "app_login", "no correction: the type it is like")
        self.assertNotEqual(self.settled("payments", previous=False, not_one_type=["/payments /login"]),
                            "app_login", "a person said it is not the sign-in page's type")
        self.assertEqual(self.settled("payments", previous=False, one_type=["/help /payments"]), "app_help",
                         "a person joined it to the help page: that type, not the first one it is as alike")

    def crawled_from_login(self, **types):
        import crawl_url
        import crawl_patch
        from crawl_store import CrawlStore, SITE as SITE_FILE
        out = self.tmp / f"again-{len(list(self.tmp.iterdir()))}"
        shutil.copytree(self.root, out)
        with crawl_patch.object(crawler, "PagePool", StandInPool), crawl_patch.object(crawler, "log"), \
                mock.patch.object(crawl_url, "robots_allow", return_value=True), \
                mock.patch.object(StandInPool, "LINKS", [SITE + "/payments"]):
            crawl_url.crawl_url(self.config(**types), out, SITE + "/login", depth=1, history_dir=self.tmp / "h")
        site = CrawlStore(out).read_json(SITE_FILE)
        return next(entry for entry in site if entry.get("url") == SITE + "/payments")

    def test_a_recrawl_from_a_page(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        entry = self.crawled_from_login()
        self.assertEqual((entry["page_type"], entry.get("light")), ("app_login", True),
                         "no correction: a new page like a known type is kept as its scan, of that type")
        entry = self.crawled_from_login(not_one_type=["/payments /login"])
        self.assertNotEqual(entry["page_type"], "app_login", "a person said it is not the sign-in page's type")
        entry = self.crawled_from_login(one_type=["/payments /help"])
        self.assertEqual(entry["page_type"], "app_help", "a person joined it to the help page")

    def captured(self, name, path, page=None, **types):
        """A test run's capture at `path` typed alone (link_captured), with the corrections kept for the build."""
        folder = self.root / f"{crawl_scans.CAPTURED_PREFIX}{name}"
        shutil.rmtree(folder, ignore_errors=True)
        page = page or scan(SITE + path, *dict((p, w) for _, p, w in PAGES)[path])
        report = crawler.write_scan_page(folder, page, SITE + path, folder.name, folder.name)
        report.update(captured={"test": "t2", "step": 1})
        (folder / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
        crawl_scans._REPORT_INDEX.clear()
        env = {type_corrections.ENV: str(self.kept(type_corrections.retype(self.root, self.config(**types))))} \
            if types else {}
        with mock.patch.dict(os.environ, env):
            return crawl_scans.link_captured(folder)

    def test_a_captured_page(self):
        self.assertEqual(self.captured("transfer-a", "/transfer"), "app_login", "no correction: its page's type")
        self.assertEqual(self.captured("transfer-b", "/transfer", not_one_type=["/login /transfer"]),
                         "app_transfer", "the transfer page was split from the sign-in page: so is its capture")
        # Misuse: the corrections kept for another crawl (another application's, a copy) never type this capture.
        other = self.tmp / "other-crawl"
        shutil.copytree(self.root, other)
        file = self.kept(type_corrections.retype(other, self.config(not_one_type=["/login /transfer"])))
        folder = self.root / f"{crawl_scans.CAPTURED_PREFIX}transfer-c"
        crawler.write_scan_page(folder, scan(SITE + "/transfer", "amount", "account"), SITE + "/transfer",
                                folder.name, folder.name)
        crawl_scans._REPORT_INDEX.clear()
        with mock.patch.dict(os.environ, {type_corrections.ENV: str(file)}):
            self.assertEqual(crawl_scans.link_captured(folder), "app_login", "another crawl's corrections")
        # A calculator of other control kinds: a type of its own, which a person joins to the sign-in page's.
        page = {"meta": {"url": SITE + "/calculator", "title": "Example Bank"},
                "elements": [control("c0", "checkbox", "input", "rate option"), control("l0", "link", "a", "terms")]}
        report = crawler.write_scan_page(self.root / "calculator", page, SITE + "/calculator", "calculator",
                                         "app_calculator")
        report.update(page_type="app_calculator", light=False, source=None,
                      page_structure=crawler.page_structure(page))
        (self.root / "calculator" / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
        site = json.loads((self.root / "site.json").read_text(encoding="utf-8"))
        for entry in site:
            entry["page_type"] = "app_calculator" if entry["folder"] == "calculator" else entry["page_type"]
        (self.root / "site.json").write_text(json.dumps(site), encoding="utf-8")
        self.assertEqual(self.captured("calculator-a", "/calculator", page), "app_calculator")
        self.assertEqual(self.captured("calculator-b", "/calculator", page, one_type=["/calculator /login"]),
                         "app_login", "the calculator page was joined to the sign-in page: so is its capture")

    def untyped_page(self):
        """A page the crawl left untyped (no site.json entry, no page_type: an older or broken-off crawl's): typed
        after the crawl by its controls (crawl_scans.page_types, _alike_type). Its controls match every type."""
        crawler.write_scan_page(self.root / "payments", scan(SITE + "/payments", "amount", "account"),
                                SITE + "/payments", "payments", "app_payments")
        crawl_scans._REPORT_INDEX.clear()

    def recorded(self, **types):
        """The crawl recorded these corrections with the sign-in page's type choice, as a crawl's pages do."""
        from page_types import TypeRules
        path = self.root / "login" / "crawl_report.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        report["page_type_choice"] = {"full": True, "type": "app_login",
                                      "rules": TypeRules.from_config(self.config(**types)).describe()}
        path.write_text(json.dumps(report), encoding="utf-8")
        crawl_scans._REPORT_INDEX.clear()

    def typed_later(self, kept=None, keep=False):
        ids = {}
        with mock.patch.dict(os.environ, {type_corrections.ENV: str(kept)} if kept else {}):
            crawl_scans.page_types(self.root, ids, keep=keep)
        return ids["app_payments"]

    CASES = [({}, "app_help", "no correction: the first type as alike"),
             ({"not_one_type": ["/payments /help"]}, "app_login", "split from the help page: not that type"),
             ({"one_type": ["/payments /transfer"]}, "app_login",
              "joined to the transfer page: its type, before the help type as alike"),
             ({"not_one_type": ["/payments /help", "/payments /login"]}, "app_payments",
              "split from both types: a type of its own")]

    def test_a_page_the_crawl_left_untyped_with_the_corrections_it_recorded(self):
        """The crawler's own typing after its crawl and a build without corrected types read the corrections the
        crawl recorded with its pages' type choices."""
        self.untyped_page()
        for types, expected, why in self.CASES:
            self.recorded(**types)
            before = snapshot(self.root)
            self.assertEqual(self.typed_later(), expected, f"a build: {why}")
            self.assertEqual(snapshot(self.root), before, "a build reads the crawl, never writes into it")
            self.assertEqual(self.typed_later(keep=True), expected, f"the crawler's own call: {why}")

    def test_a_page_the_crawl_left_untyped_with_corrections_made_after_it(self):
        """A person's corrections made after the crawl (type_corrections.retype, kept by the portal) type it in a
        build, over what the crawl recorded; another crawl's kept corrections never do (misuse)."""
        self.untyped_page()
        self.recorded(not_one_type=["/payments /login"])        # the crawl's: overridden by the later corrections
        for types, expected, why in self.CASES:
            kept = self.kept(type_corrections.retype(self.root, self.config(**types)))
            self.assertEqual(self.typed_later(kept), expected, f"corrected after the crawl: {why}")
        other = self.tmp / "other-crawl"
        shutil.copytree(self.root, other)
        kept = self.kept(type_corrections.retype(other, self.config(one_type=["/payments /login"])))
        self.assertEqual(self.typed_later(kept), "app_help", "another crawl's corrections: the crawl's own hold")

    def journey_page(self):
        """A page a journey's steps reach: listed at the URL the journey starts from (the sign-in page's), with an
        address pattern of its own (reach:checkout); controls like the transfer page's; the crawl typed it app_login."""
        report = crawler.write_scan_page(self.root / "checkout", scan(SITE + "/login", "amount", "account"),
                                         SITE + "/login", "checkout", "app_checkout")
        report.update(page_type="app_login", journey={"name": "pay", "checkpoint": "checkout", "steps": 2})
        (self.root / "checkout" / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
        site = json.loads((self.root / "site.json").read_text(encoding="utf-8"))
        site.append({"url": SITE + "/login", "template": "reach:checkout", "name": "checkout", "folder": "checkout",
                     "status": "crawled", "page_type": "app_login"})
        (self.root / "site.json").write_text(json.dumps(site), encoding="utf-8")
        crawl_scans._REPORT_INDEX.clear()

    def test_a_journey_s_page_is_named_by_its_address_pattern(self):
        """NEW-232: one rule for every page - a correction names the address pattern the crawl grouped the page by:
        a URL made into its pattern, a pattern no URL makes (reach:<name>, flow:<path>) as it is."""
        from page_types import TypeRules, correction_template
        self.assertEqual(correction_template("reach:checkout", lambda url: "/made"), "reach:checkout")
        self.assertEqual(correction_template("flow:/orders/*", lambda url: "/made"), "flow:/orders/*")
        self.assertEqual(correction_template(SITE + "/login", lambda url: "/login"), "/login")
        rules = TypeRules.from_config(self.config(not_one_type=[f"reach:checkout {SITE}/login"]),
                                      type_corrections._template_of(self.root, self.config()))
        self.assertEqual(rules.apart, {frozenset(("reach:checkout", "/login"))})
        self.assertEqual(type_corrections.correction_word({"url": SITE + "/login", "template": "reach:checkout"}),
                         "reach:checkout")
        self.assertEqual(type_corrections.correction_word({"url": SITE + "/help", "template": "/help"}),
                         SITE + "/help")

        self.journey_page()
        before = snapshot(self.root)
        result = type_corrections.retype(self.root, self.config(not_one_type=["reach:checkout /login"]))
        self.assertEqual(snapshot(self.root), before, "read only")
        self.assertIn("checkout", result["types"], "the journey's page is typed again with the correction")
        self.assertNotEqual(result["types"]["checkout"], "app_login", "split from the sign-in page's type")
        self.assertNotIn("login", result["types"], "the page at the journey's start URL is not the one corrected")
        self.assertEqual(type_corrections.retype(self.root, self.config(not_one_type=["/help /login"]))["types"],
                         {}, "a correction that does not name it leaves the journey's page as the crawl typed it")
        # crawled again (settle_page_type): its own pattern is read, not its start URL's
        self.assertEqual(self.settled("checkout"), "app_login")
        self.assertNotEqual(self.settled("checkout", not_one_type=["reach:checkout /login"]), "app_login")
        self.assertEqual(self.settled("checkout", not_one_type=["/login /help"]), "app_login",
                         "a correction of the start URL's page is not one of the journey's page")

    def test_a_flow_s_page_is_weighed_at_its_address_pattern(self):
        """corrected_pages (what the look the corrections choose weighs) finds a flow's page at its flow: pattern."""
        from crawl_signatures import corrected_pages
        from page_types import TypeRules
        site = json.loads((self.root / "site.json").read_text(encoding="utf-8"))
        next(e for e in site if e["folder"] == "transfer")["template"] = "flow:/transfer"
        (self.root / "site.json").write_text(json.dumps(site), encoding="utf-8")
        rules = TypeRules.from_config(self.config(not_one_type=["flow:/transfer /login"]),
                                      type_corrections._template_of(self.root, self.config()))
        found = corrected_pages(self.root, rules, type_corrections._template_of(self.root, self.config()))
        self.assertEqual(set(found), {"flow:/transfer", "/login"})

    def test_a_file_kept_before_its_pairs_were_listed(self):
        """NEW-232: corrected types kept before round 75 list no pairs of URL templates with their rules; a page
        typed later in a build reads the pairs derived from the pages the corrections moved, as with a new file."""
        crawler.write_scan_page(self.root / "payments", scan(SITE + "/transfer", "amount", "account"),
                                SITE + "/transfer", "payments", "app_payments")     # untyped, at the transfer address
        crawl_scans._REPORT_INDEX.clear()
        result = type_corrections.retype(self.root, self.config(not_one_type=["/login /transfer"],
                                                                one_type=["/transfer /help"]))
        new = self.kept(result)
        self.assertEqual(self.typed_later(new), "app_transfer", "a new file: split from sign-in, joined to help")
        older = json.loads(new.read_text(encoding="utf-8"))
        older["rules"] = {key: value for key, value in older["rules"].items() if key not in ("apart", "together")}
        self.assertTrue(older["rules"].get("corrections"))
        new.write_text(json.dumps(older), encoding="utf-8")
        before = snapshot(self.root), new.read_text(encoding="utf-8")
        crawl_scans._REPORT_INDEX.clear()
        self.assertEqual(self.typed_later(new), "app_transfer", "the older file: the same, from its moved pages")
        self.assertEqual((snapshot(self.root), new.read_text(encoding="utf-8")), before, "nothing written")
        rules = type_corrections.kept_rules(older, {"transfer": "/transfer", "login": "/login", "help": "/help"},
                                            {"transfer": "app_transfer", "login": "app_login", "help": "app_transfer"})
        self.assertEqual((rules.apart, rules.together), ({frozenset(("/transfer", "/login"))},
                                                         {frozenset(("/transfer", "/help"))}))
        self.assertIsNone(type_corrections.kept_rules({"types": {}}, {}, {}), "no rules: none")


if __name__ == "__main__":
    unittest.main()
