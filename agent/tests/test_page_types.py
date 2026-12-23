"""
Page types of a site crawl (ARC-22, ARC-19): what makes two pages one type is the crawl config's (site.page_types,
the defaults as before), each page's report says what was decided for it, the run summary says how many pages each
type absorbed and flags types that took in pages of clearly different structure; the grouping carries its groups
forward page by page (the same decisions as the former replay from the first page, without its square growth).

Offline: scans are built here or read from agent/tests/fixtures/real_scans; no browser.

Run (worktree root, Git Bash):
    python -m unittest agent.tests.test_page_types -v
"""

import gzip
import json
import os
import random
import sys
import time
import unittest
from unittest import mock
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawl_signatures  # noqa: E402
import crawler  # noqa: E402
import page_types  # noqa: E402

REAL_SCANS = Path(__file__).resolve().parent / "fixtures" / "real_scans"


# The former decision and signature, frozen (before page_types.py).
def old_decision(order, registry, similarity=0.7, full_pages=2):
    groups = []
    for index in range(order + 1):
        record = registry.get(index) or {}
        if record.get("sig") is None:
            if index == order:
                return True, None
            continue
        signature = set(record["sig"])
        best, best_score = None, -1.0
        for group in groups:
            score = crawler._jaccard(group[0], signature)
            if score > best_score:
                best, best_score = group, score
        if best is None or best_score < similarity:
            best = [signature, 0, record.get("name")]
            groups.append(best)
        full = best[1] < full_pages
        if full:
            best[1] += 1
        if index == order:
            return full, best[2]
    return True, None


def old_decisions(registry, pages, similarity=0.7, full_pages=2):
    """old_decision of every page 0..pages-1 in one pass (the former loop records each page's decision as it goes:
    the same as old_decision(order) for each order, without replaying the run for each)."""

    groups, decisions = [], []
    for index in range(pages):
        record = registry.get(index) or {}
        if record.get("sig") is None:
            decisions.append((True, None))
            continue
        signature = set(record["sig"])
        best, best_score = None, -1.0
        for group in groups:
            score = crawler._jaccard(group[0], signature)
            if score > best_score:
                best, best_score = group, score
        if best is None or best_score < similarity:
            best = [signature, 0, record.get("name")]
            groups.append(best)
        full = best[1] < full_pages
        if full:
            best[1] += 1
        decisions.append((full, best[2]))
    return decisions


def old_signature(scan):
    signature = set()
    for entry in scan.get("elements", []):
        flat = crawler._flatten(entry)
        if crawler._region(flat) in crawler.SHARED_REGIONS:
            continue
        role, tag = (flat.get("role") or "").lower(), (flat.get("tag") or "").lower()
        if role not in crawler._CONTROL_ROLES and tag not in crawler._CONTROL_TAGS:
            continue
        signature.add("|".join((role, tag, ((flat.get("parent") or {}).get("tag") or "").lower())))
    return sorted(signature)


def control(key, role, tag, name, parent="form", region="main"):
    return {"key": key, "element": {"tag": tag, "role": role, "accessibleName": name, "text": name,
                                    "attributes": {}, "parent": {"tag": parent}, "region": region,
                                    "cssPath": f"#{key}"}}


def scan(*names):
    """A page built from one component library: a textbox and a button per name pair."""

    elements = []
    for i, name in enumerate(names):
        elements.append(control(f"t{i}", "textbox", "input", f"{name} field"))
        elements.append(control(f"b{i}", "button", "button", f"{name} button"))
    return {"meta": {"url": "https://example.com/x", "title": "x"}, "elements": elements}


def synthetic_registry(pages, kinds=40, seed=7):
    """Records of `pages` pages drawn from `kinds` families of control signatures (some failed: sig None)."""

    rng = random.Random(seed)
    families = [[f"k{f}-{i}|input|form" for i in range(rng.randint(3, 12))] for f in range(kinds)]
    registry = {}
    for order in range(pages):
        if rng.random() < 0.03:
            registry[order] = {"sig": None, "name": f"p{order}"}
            continue
        family = list(rng.choice(families))
        if rng.random() < 0.5:
            family = family[:-1] + [f"extra{rng.randint(0, 3)}|button|div"]
        registry[order] = {"sig": sorted(set(family)), "name": f"p{order}", "template": f"/t{order % 5}/*"}
    return registry


class TestDefaultsAsBefore(unittest.TestCase):

    def test_decisions_are_the_former_ones(self):
        registry = synthetic_registry(300)
        for order in range(300):
            self.assertEqual(crawler.page_type_decision(order, registry), old_decision(order, registry), order)
            self.assertEqual(crawler.page_type_decision(order, registry, 0.5, 3), old_decision(order, registry, 0.5, 3))

    def test_signatures_of_recorded_scans_are_the_former_ones(self):
        files = sorted(REAL_SCANS.glob("*.scan.json.gz"))
        self.assertTrue(files)
        for file in files:
            with gzip.open(file, "rt", encoding="utf-8") as handle:
                data = json.load(handle)
            self.assertEqual(crawler.page_signature(data), old_signature(data), file.name)
            self.assertEqual(crawler.page_signature(data, page_types.DEFAULT_PARTS), old_signature(data))

    def test_rules_of_a_config_without_page_types_are_the_defaults(self):
        self.assertEqual(page_types.TypeRules.from_config({}), page_types.TypeRules())
        self.assertEqual(page_types.TypeRules.from_config({"site": {"page_types": {"signature": ["bogus"]}}}).parts,
                         page_types.DEFAULT_PARTS)


class TestConfigurableGrouping(unittest.TestCase):

    def test_control_names_tell_apart_pages_of_one_component_library(self):
        login, search = scan("user", "password"), scan("query", "filter")
        rules = page_types.TypeRules.from_config({"site": {"page_types": {"signature": ["role", "tag", "parent", "name"]}}})
        self.assertEqual(crawler.page_signature(login), crawler.page_signature(search), "one type by default")
        registry = {0: {"sig": crawler.page_signature(login, rules.parts), "name": "login"},
                    1: {"sig": crawler.page_signature(search, rules.parts), "name": "search"}}
        self.assertEqual(crawler.page_type_decision(1, registry, rules=rules), (True, "search"))
        default = {0: {"sig": crawler.page_signature(login), "name": "login"},
                   1: {"sig": crawler.page_signature(search), "name": "search"}}
        self.assertEqual(crawler.page_type_decision(1, default), (True, "login"))

    def test_same_template_keeps_url_templates_apart(self):
        sig = ["button|button|form"]
        registry = {0: {"sig": sig, "name": "a", "template": "/orders/*"},
                    1: {"sig": sig, "name": "b", "template": "/account/*"},
                    2: {"sig": sig, "name": "c", "template": "/orders/*"},
                    3: {"sig": sig, "name": "d", "template": "/orders/*"}}
        rules = page_types.TypeRules.from_config({"site": {"page_types": {"same_template": True}}})
        self.assertEqual(crawler.page_type_decision(1, registry, rules=rules), (True, "b"))
        self.assertEqual(crawler.page_type_decision(3, registry, rules=rules), (False, "a"))
        self.assertEqual(crawler.page_type_decision(1, registry), (True, "a"), "default: one type")

    def test_the_decision_is_visible_on_the_page(self):
        sig = ["button|button|form", "textbox|input|form"]
        registry = {0: {"sig": sig, "name": "a"}, 1: {"sig": sig, "name": "b"}}
        job = crawler.PageTypeJob(registry, 2, wait_s=1)
        self.assertEqual(job.decide(sig, "c"), (False, "a"))
        self.assertEqual(job.choice["type"], "a")
        self.assertFalse(job.choice["full"])
        self.assertEqual(job.choice["similarity"], 1.0)
        self.assertFalse(job.choice["new_type"])
        self.assertEqual(job.choice["page_of_type"], 3)
        self.assertEqual(job.choice["rules"]["signature"], ["role", "tag", "parent"])
        listed = crawler.PageTypeJob(registry, 3, wait_s=1, always_full=True)
        self.assertEqual(listed.decide(sig, "d"), (True, "a"))
        self.assertEqual(listed.choice["crawled_fully"], "listed in the config")


class TestTypeSummary(unittest.TestCase):

    def report(self, label, kind, light, page, url):
        return {"label": label, "page_type": kind, "light": light, "finished": True, "entry_url": url,
                "states": 1, "page_structure": crawler.page_structure(page)}

    def test_absorbed_pages_and_different_structure_are_reported(self):
        login, search = scan("user", "password"), scan("query", "filter")
        reports = [self.report("a", "a", False, login, "https://example.com/login"),
                   self.report("b", "a", False, login, "https://example.com/login/2"),
                   self.report("c", "a", True, login, "https://example.com/signin"),
                   self.report("d", "a", True, search, "https://example.com/search")]
        [kind] = crawler.page_type_summary(reports)
        self.assertEqual((kind["pages"], kind["absorbed"]), (4, 2))
        self.assertEqual(kind["templates"], ["/login", "/login/*", "/search", "/signin"])
        self.assertTrue(kind["flagged"])
        self.assertEqual([d["page"] for d in kind["different"]], ["d"])
        self.assertLess(kind["different"][0]["structure_similarity"], 0.5)

    def test_reports_without_a_structure_are_not_flagged(self):
        reports = [{"label": "a", "page_type": "a", "light": False, "entry_url": "https://example.com/a"},
                   {"label": "b", "page_type": "a", "light": True, "entry_url": "https://example.com/b"}]
        [kind] = crawler.page_type_summary(reports)
        self.assertEqual((kind["absorbed"], kind["flagged"], kind["different"]), (1, False, []))

    def test_run_summary_takes_the_configs_flag(self):
        import tempfile
        login, search = scan("user", "password"), scan("user", "query")
        with tempfile.TemporaryDirectory() as tmp:
            for label, page, light in (("a", login, False), ("b", search, True)):
                folder = Path(tmp) / label
                folder.mkdir()
                report = {**self.report(label, "a", light, page, f"https://example.com/{label}"), "passes": 1}
                (folder / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
                (folder / "transitions.json").write_text("[]", encoding="utf-8")
            similarity = page_types.jaccard(set(crawler.page_structure(login)), set(crawler.page_structure(search)))
            loose = crawler.write_run_summary(tmp, 10, config={"site": {"page_types": {"flag_below": similarity / 2}}})
            strict = crawler.write_run_summary(tmp, 10, config={"site": {"page_types": {"flag_below": 0.99}}})
        self.assertFalse(loose["page_types"][0]["flagged"])
        self.assertTrue(strict["page_types"][0]["flagged"])


NAMED = ["role", "tag", "parent", "name"]          # a non-default site.page_types.signature
NAMED_CONFIG = {"app": "app", "site": {"page_types": {"signature": NAMED}}}


class TestConfiguredSignatureEverywhere(unittest.TestCase):
    """
    A non-default site.page_types.signature holds for every page signature
    made, not only a crawled page's: a page saved from a scan (a tab, a
    recording), a captured page, a first state replaced or removed - or the
    signatures are compared like with like (page_signature_parts). Before,
    those pages had the default kinds and never joined a type of the crawl.
    """

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "crawl"
        self.root.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def typed_page(self, name, page, url):
        """A fully crawled page that started its type, crawled under NAMED_CONFIG."""

        report = crawler.write_scan_page(self.root / name, page, url, name, f"app_{name}", config=NAMED_CONFIG)
        report.update(page_type=report["label"], light=False, source=None)
        (self.root / name / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
        return report

    def test_a_saved_page_carries_the_configured_kinds(self):
        login = scan("user", "password")
        report = crawler.write_scan_page(self.root / "tab", login, "https://example.com/tab", "tab", "app_tab",
                                         config=NAMED_CONFIG, source="tab")
        self.assertEqual(report["page_signature"], crawler.page_signature(login, tuple(NAMED)))
        self.assertEqual(report["page_signature_parts"], NAMED)
        default = crawler.write_scan_page(self.root / "plain", login, "https://example.com/p", "plain", "app_plain")
        self.assertEqual(default["page_signature"], crawler.page_signature(login))
        self.assertNotIn("page_signature_parts", default, "default parts: the report is as before")

    def test_captured_and_tab_saved_pages_join_their_type(self):
        import crawl_scans
        self.typed_page("login", scan("user", "password"), "https://example.com/login")
        self.typed_page("search", scan("query", "filter"), "https://example.com/search")
        # A captured page (save_captured writes the default kinds) like the login page.
        captured = self.root / f"{crawl_scans.CAPTURED_PREFIX}sign-in"
        crawler.write_scan_page(captured, scan("user", "password"), "https://example.com/sign-in",
                                captured.name, captured.name)
        self.assertNotIn("page_signature_parts", json.loads((captured / "crawl_report.json").read_text("utf-8")))
        # A page saved from a browser tab under the crawl's config, like the search page.
        crawler.write_scan_page(self.root / "tab-search", scan("query", "filter"), "https://example.com/find",
                                "tab-search", "app_tab-search", config=NAMED_CONFIG, source="tab")
        ids = {}
        crawl_scans.page_types(self.root, ids)
        self.assertEqual(ids[captured.name], "app_login")
        self.assertEqual(ids["app_tab-search"], "app_search")
        # By the default kinds the two typed pages look alike (one component library): the configured kinds
        # tell them apart for the captured page too.
        self.assertEqual(crawler.page_signature(scan("user", "password")), crawler.page_signature(scan("query", "filter")))

    def test_a_replaced_or_removed_first_state_keeps_the_configured_kinds(self):
        import tempfile
        first, second = scan("user", "password"), scan("user", "password", "code")
        crawler.write_scan_page(self.root / "home", first, "https://example.com/home", "home", "app_home",
                                config=NAMED_CONFIG)
        with tempfile.TemporaryDirectory() as staged:
            crawler.write_scan_page(Path(staged) / "page", second, "https://example.com/home", "page", "page")
            result = crawler.replace_scan_state(self.root, Path(staged) / "page", NAMED_CONFIG, 1,
                                                url="https://example.com/home",
                                                history_dir=Path(self._tmp.name) / "history")
        self.assertTrue(result["replaced"])
        report = json.loads((self.root / "home" / "crawl_report.json").read_text("utf-8"))
        self.assertEqual(report["page_signature"], crawler.page_signature(second, tuple(NAMED)))
        self.assertEqual(report["page_signature_parts"], NAMED)

        with tempfile.TemporaryDirectory() as staged:
            crawler.write_scan_page(Path(staged) / "page", first, "https://example.com/home", "page", "page")
            crawler.add_scan_state(self.root, Path(staged) / "page", NAMED_CONFIG, url="https://example.com/home",
                                   history_dir=Path(self._tmp.name) / "history")
        crawler.remove_states(self.root, "home", [1], NAMED_CONFIG, history_dir=Path(self._tmp.name) / "history")
        report = json.loads((self.root / "home" / "crawl_report.json").read_text("utf-8"))
        self.assertEqual(report["page_signature"], crawler.page_signature(first, tuple(NAMED)))
        self.assertEqual(report["page_signature_parts"], NAMED)

    def test_a_scan_adopted_under_the_config_settles_into_its_type(self):
        import tempfile
        self.typed_page("login", scan("user", "password"), "https://example.com/login")
        self.typed_page("search", scan("query", "filter"), "https://example.com/search")
        with tempfile.TemporaryDirectory() as staged:
            # staged by a writer that did not know the config (default kinds): made again with the config's
            crawler.write_scan_page(Path(staged) / "page", scan("query", "filter"), "https://example.com/find",
                                    "page", "page")
            entry = crawler.adopt_scan(self.root, Path(staged) / "page", NAMED_CONFIG, url="https://example.com/find",
                                       history_dir=Path(self._tmp.name) / "history")
        self.assertEqual(entry["page_type"], "app_search")

    def test_signatures_of_other_parts_are_made_again_from_the_scan(self):
        page = scan("user", "password")
        report = crawler.write_scan_page(self.root / "p", page, "https://example.com/p", "p", "app_p")
        self.assertEqual(crawler.signature_of(self.root / "p", report, tuple(NAMED)),
                         crawler.page_signature(page, tuple(NAMED)))
        self.assertIs(crawler.signature_of(self.root / "p", report, page_types.DEFAULT_PARTS),
                      report["page_signature"], "same parts: the report's own, no file read")
        self.assertIsNone(crawler.signature_of(self.root / "missing", {}, tuple(NAMED)))


def at(page, url, title="Example Bank - Online Banking"):
    """A scan of `page` taken at `url` with the site's title."""

    return {**page, "meta": {"url": url, "title": title}}


class TestSnapshotTakesItsCrawledPagesType(unittest.TestCase):
    """
    NEW-201: a snapshot a test run captured takes the type of the crawled page it is - the one match
    (page_match.crawled_page: its page identity, else its URL template; the closest state among several) - never the
    type of a page at another URL whose few control kinds it shares (a transfer form's snapshot typed 'Sign In').
    """

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "crawl"
        self.root.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def crawled(self, name, page, url):
        report = crawler.write_scan_page(self.root / name, at(page, url), url, name, f"app_{name}")
        report.update(page_type=report["label"], light=False, source=None)
        (self.root / name / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")

    def captured(self, name, page, url):
        import crawl_scans
        folder = self.root / f"{crawl_scans.CAPTURED_PREFIX}{name}"
        crawler.write_scan_page(folder, at(page, url), url, folder.name, folder.name)
        return folder.name

    def test_the_match(self):
        from page_match import crawled_page
        pages = [{"key": "transfer", "url": "https://bank.test/transfer", "signature": ["a"]},
                 {"key": "transfer-from", "url": "https://bank.test/transfer?from=gold", "signature": ["a", "b"]},
                 {"key": "account", "url": "https://bank.test/accounts/1234567", "signature": ["c"]},
                 {"key": "other", "url": "https://bank.test/accounts/7654321", "signature": ["d"]}]
        self.assertEqual(crawled_page("https://bank.test/transfer", ["a", "b"], pages), "transfer", "identity first")
        self.assertEqual(crawled_page("https://bank.test/transfer?from=silver", [], pages), "transfer-from")
        self.assertEqual(crawled_page("https://bank.test/accounts/99999", ["d"], pages), "other", "the closest state")
        self.assertIsNone(crawled_page("https://bank.test/branch-sign", ["a"], pages))

    def test_a_snapshot_takes_its_crawled_pages_type(self):
        import crawl_scans
        # One component library: the sign-in page and the transfer form share their control kinds.
        self.crawled("login", scan("user", "password"), "https://bank.test/login")
        self.crawled("transfer", scan("amount", "account", "memo"), "https://bank.test/transfer")
        self.assertEqual(crawler.page_signature(scan("user", "password")), crawler.page_signature(scan("amount")))
        # The crawl was named (page_names.json): its titles' shared part is known.
        (self.root / "page_names.json").write_text(json.dumps(
            {"affixes": {"prefix": "example bank", "suffix": "online banking"}, "pages": {}}), encoding="utf-8")
        step = self.captured("transfer-step-3", scan("user", "password"), "https://bank.test/transfer")
        uncrawled = [self.captured(f"branch-sign-{n}", scan("user", "password"), "https://bank.test/branch-sign")
                     for n in (2, 4)]
        ids = {}
        names = crawl_scans.page_types(self.root, ids)
        self.assertEqual(ids[step], "app_transfer", "its URL's crawled page, not the look-alike sign-in page")
        # At a URL no crawled page has: a type of its own, both snapshots of it in one, named from its URL path
        # (the title is the site's own part).
        self.assertEqual(ids[uncrawled[0]], ids[uncrawled[1]])
        self.assertNotEqual(ids[uncrawled[0]], "app_login")
        self.assertEqual(names[uncrawled[0]], "Branch Sign")


class TestCorrectionsTeachTheGrouping(unittest.TestCase):
    """
    NEW-201, the cause: kinds alone join unlike screens of one component library (a form shares a sign-in page's
    kinds). No threshold in code fits every application; a person's verified corrections teach the grouping - each
    is kept, and they choose the finer look when it agrees with them, so pages nobody corrected are split too.
    """

    @staticmethod
    def record(name, page, template):
        return {"sig": crawler.page_signature(page), "name": name, "template": template,
                "structure": crawler.page_structure(page)}

    def setUp(self):
        self.records = [self.record("login", scan("user", "password"), "/login"),
                        self.record("transfer", scan("amount", "account"), "/transfer"),
                        self.record("calculator", scan("rate", "term"), "/calculator"),
                        self.record("profile", scan("phone", "address"), "/profile"),
                        self.record("account-a", scan("amount", "account"), "/accounts/*"),
                        self.record("account-b", scan("amount", "account"), "/accounts/*")]

    def types(self, rules):
        groups = page_types.TypeGroups(rules)
        return {record["name"]: groups.add(record)["type"] for record in self.records}

    def test_kinds_alone_join_unlike_screens(self):
        self.assertEqual(set(self.types(page_types.TypeRules()).values()), {"login"})

    def test_a_correction_is_kept_and_chooses_the_finer_look(self):
        # As a person enters it on the Crawl configuration screen: two checked pages per line
        config = {"site": {"page_types": {"not_one_type": ["/login /transfer", "/login", "  "]}}}
        rules = page_types.TypeRules.from_config(config)
        self.assertEqual(rules.apart, {frozenset({"/login", "/transfer"})})
        self.assertEqual(rules.describe()["corrections_not_read"], ["/login"], "a line that is not two pages is named")
        earlier = {record["template"]: record for record in self.records}
        learned = page_types.learn_look(rules, earlier)
        self.assertTrue(learned.finer_look)
        types = self.types(learned)
        self.assertEqual(len({types[name] for name in ("login", "transfer", "calculator", "profile")}), 4,
                         "the pages nobody corrected are told apart too")
        self.assertEqual(types["account-a"], types["account-b"])
        self.assertEqual(types["account-a"], "transfer", "alike in the finer look: still one type")
        self.assertEqual(learned.describe()["finer_look"], True)
        # Set by hand, the choice is not learned; without corrections nothing changes.
        self.assertFalse(page_types.learn_look(page_types.TypeRules.from_config(
            {"site": {"page_types": {**config["site"]["page_types"], "finer_look": False}}}), earlier).finer_look)
        self.assertIs(page_types.learn_look(page_types.TypeRules(), earlier).finer_look, None)

    def test_a_correction_that_joins(self):
        rules = page_types.TypeRules.from_config({"site": {"page_types": {
            "similarity": 0.99, "one_type": ["https://site.example.com/login /profile"]}}}, crawler.page_template)
        self.assertEqual(rules.together, {frozenset({"/login", "/profile"})}, "a full URL or a URL path")
        self.assertEqual(self.types(rules)["profile"], "login")

    def test_a_correction_names_any_page_of_the_type(self):
        """NEW-226: a correction names two screens; the second need not be its type's first page."""
        rules = page_types.TypeRules.from_config({"site": {"page_types": {
            "not_one_type": ["/transfer /profile"], "finer_look": False}}})
        types = self.types(rules)
        self.assertEqual(types["transfer"], "login", "kinds alone: the transfer page joined the sign-in page's type")
        self.assertEqual(types["profile"], "profile", "not one type with a page of that type: a type of its own")
        self.assertEqual(rules.said("/profile", {"/login", "/transfer"}), False)
        self.assertIs(rules.said("/profile", {"/login"}), None)

    def test_a_page_a_person_joined_joins_whatever_the_look(self):
        """NEW-226: the finer look the corrections chose splits unlike forms; a page a person said is one type with
        another joins it all the same (each correction is kept), and before a type merely alike."""
        earlier = {record["template"]: record for record in self.records}
        said = {"not_one_type": ["/login /transfer"]}
        split = page_types.learn_look(page_types.TypeRules.from_config({"site": {"page_types": said}}), earlier)
        self.assertEqual(self.types(split)["calculator"], "calculator", "the finer look splits it")
        joined = page_types.learn_look(page_types.TypeRules.from_config({"site": {"page_types": {
            **said, "one_type": ["/calculator /login"], "finer_look": True}}}), earlier)    # the look set by hand
        types = self.types(joined)
        self.assertEqual(types["calculator"], "login", "a person joined it: it joins")
        self.assertEqual(types["profile"], "profile", "a page nobody corrected is still split by the finer look")
        # A type merely alike earlier in the crawl does not take a page a person joined to a later type.
        records = [self.record("profile", scan("phone", "address"), "/profile"),
                   self.record("calculator", scan("rate", "term"), "/calculator"),
                   self.record("account-a", scan("amount", "account"), "/accounts/*")]
        groups = page_types.TypeGroups(page_types.TypeRules.from_config({"site": {"page_types": {
            "not_one_type": ["/profile /calculator"], "one_type": ["/calculator /accounts/*"],
            "finer_look": False}}}))
        decided = [groups.add(record)["type"] for record in records]
        self.assertEqual(decided, ["profile", "calculator", "calculator"],
                         "the page joins the type a person named, not the first type as alike")


SHIPPED = json.loads((Path(_SRC).parent / "crawl_configs" / "defaults.json").read_text(encoding="utf-8"))


def form_page(fields, submit, header_field=None):
    """A form page of one component library: a select per field name, and the button that sends the form. Every
    such page has the same control kinds; only the names differ. header_field: a search box in the header."""

    def element(key, role, tag, name, **more):
        return {"key": key, "element": {"tag": tag, "role": role, "accessibleName": name, "text": name,
                                        "parent": {"tag": "div"}, "region": "main", "form": {"label": "details"},
                                        "cssPath": f"#{key}", **more}}

    elements = [element(f"f{i}", "combobox", "select", name, attributes={}) for i, name in enumerate(fields)]
    elements.append(element("send", "button", "button", submit, attributes={"type": "submit"}))
    if header_field:
        elements.append({"key": "search", "element": {
            "tag": "input", "role": "searchbox", "accessibleName": header_field, "attributes": {},
            "parent": {"tag": "div"}, "section": {"role": "banner"}, "cssPath": "#search"}})
    return {"meta": {"url": "https://example.com/x", "title": "x"}, "elements": elements}


class TestDifferentFormsAreNotOneType(unittest.TestCase):
    """
    NEW-90: two forms built from one component library share their control kinds (a select, a submit button), so
    a form of another purpose was "alike" to an earlier form, put in its type and given only its snapshot - its own
    form never explored. Two pages that both have a form are not one type on the likeness alone when their fields
    barely overlap AND their submit actions differ: each gets its own type and a full crawl. The thresholds are data
    (the shipped crawl_configs/defaults.json), a person's one-type correction still joins the pages.
    """

    OPEN = form_page(["product", "fund from", "deposit amount", "term"], "Calculate & review")
    MOVE = form_page(["from account", "to account", "amount", "memo"], "Continue")
    MOVE_AGAIN = form_page(["from account", "to account", "amount", "memo"], "Continue")

    @classmethod
    def config(cls, **types):
        return {"site": {"page_types": {"full_pages_per_type": 1, **types}},
                "page_type_defaults": SHIPPED["page_type_defaults"]}

    @staticmethod
    def record(name, page, template):
        return {"sig": crawler.page_signature(page), "name": name, "template": template,
                "form": crawl_signatures.page_form(page)}

    def choices(self, rules):
        groups = page_types.TypeGroups(rules)
        return {name: groups.add(self.record(name, page, f"/{name}"))
                for name, page in (("move", self.MOVE), ("open", self.OPEN), ("move-again", self.MOVE_AGAIN))}

    def test_the_two_forms_look_alike_by_their_control_kinds(self):
        self.assertEqual(crawler.page_signature(self.OPEN), crawler.page_signature(self.MOVE))

    def test_two_different_forms_get_their_own_types_and_a_full_crawl(self):
        before = self.choices(page_types.TypeRules.from_config({"site": {"page_types": {"full_pages_per_type": 1}}}))
        self.assertEqual(before["open"]["type"], "move", "without the rule: put in the other form's type")
        self.assertFalse(before["open"]["full"], "... and given only its scan and links")
        after = self.choices(page_types.TypeRules.from_config(self.config()))
        self.assertEqual(after["open"]["type"], "open")
        self.assertTrue(after["open"]["full"] and after["open"]["new_type"])
        self.assertEqual(after["open"]["rules"]["forms_apart"], SHIPPED["page_type_defaults"]["forms_apart"],
                         "the page's crawl report says what kept it apart")

    def test_the_same_form_twice_still_shares_its_type(self):
        after = self.choices(page_types.TypeRules.from_config(self.config()))
        self.assertEqual(after["move-again"]["type"], "move")
        self.assertFalse(after["move-again"]["full"], "a later page of one form: its scan and links only")

    def test_fields_alike_or_the_same_submit_keep_them_one_type(self):
        rules = page_types.TypeRules.from_config(self.config())
        same_submit = form_page(["product", "fund from", "deposit amount", "term"], "Continue")
        same_fields = form_page(["from account", "to account", "amount", "memo"], "Send")
        form = crawl_signatures.page_form
        for page in (same_submit, same_fields):
            self.assertFalse(page_types.different_forms(form(self.MOVE), form(page), rules))
        self.assertTrue(page_types.different_forms(form(self.MOVE), form(self.OPEN), rules))

    def test_a_correction_still_joins_them(self):
        rules = page_types.TypeRules.from_config(self.config(one_type=["/move /open"]))
        self.assertEqual(self.choices(rules)["open"]["type"], "move")
        # and one that keeps apart still does
        rules = page_types.TypeRules.from_config(self.config(not_one_type=["/move /move-again"]))
        self.assertEqual(self.choices(rules)["move-again"]["type"], "move-again")

    def test_the_thresholds_are_data(self):
        forms = SHIPPED["page_type_defaults"]["forms_apart"]
        self.assertEqual(set(forms), {"fields_below", "submits_below"}, "shipped in crawl_configs/defaults.json")
        self.assertEqual(page_types.TypeRules.from_config(self.config()).forms_apart,
                         (forms["fields_below"], forms["submits_below"]))
        own = page_types.TypeRules.from_config(self.config(forms_apart={"fields_below": 0.5, "submits_below": 1}))
        self.assertEqual(own.forms_apart, (0.5, 1.0), "a config's own site.page_types.forms_apart wins")
        for off in (None, False, {"fields_below": "x"}, {"fields_below": 0.5}):
            self.assertIsNone(page_types.TypeRules.from_config(self.config(forms_apart=off)).forms_apart, off)
        self.assertIsNone(page_types.TypeRules.from_config({}).forms_apart, "no setting, no rule: as before")
        self.assertNotIn("forms_apart", page_types.TypeRules().describe())

    def test_every_config_gets_the_shipped_values(self):
        import tempfile
        import crawl_pages
        merged = crawl_pages.with_defaults({"app": "a", "site": {"page_types": {"similarity": 0.8}}},
                                           crawl_pages.SHIPPED_DEFAULTS)
        self.assertEqual(merged["page_type_defaults"], SHIPPED["page_type_defaults"])
        self.assertEqual(page_types.TypeRules.from_config(merged).forms_apart,
                         page_types.TypeRules.from_config(self.config()).forms_apart)
        # An installation's own copy (copied once, before this setting shipped) gets it from the shipped file;
        # a value it has itself wins.
        with tempfile.TemporaryDirectory() as tmp:
            installed = Path(tmp) / "defaults.json"
            own = {k: v for k, v in SHIPPED.items() if k != "page_type_defaults"}
            installed.write_text(json.dumps({**own, "full_page_screenshots": False}), encoding="utf-8")
            with mock.patch.object(crawl_pages, "installed_defaults_file", lambda: installed):
                merged = crawl_pages.with_defaults({"app": "a"}, installed)
                self.assertEqual(merged["page_type_defaults"], SHIPPED["page_type_defaults"])
                self.assertIs(merged["full_page_screenshots"], False)
            other = crawl_pages.with_defaults({"app": "a"}, installed)
            self.assertNotIn("page_type_defaults", other, "a defaults file given by a caller is taken as it is")

    def test_a_pages_form_is_its_field_and_submit_names_as_digests(self):
        form = crawl_signatures.page_form(self.MOVE)
        self.assertEqual(len(form["fields"]), 4)
        self.assertEqual(len(form["submits"]), 1)
        self.assertNotIn("Continue", json.dumps(form), "digests: no words of the page in its report")
        self.assertEqual(crawl_signatures.page_form(form_page(["a", "b"], "Go", header_field="search"))["fields"],
                         crawl_signatures.page_form(form_page(["a", "b"], "Go"))["fields"],
                         "the header's field is not the form's")
        no_submit = {**self.MOVE, "elements": [e for e in self.MOVE["elements"] if e["key"] != "send"]}
        self.assertIsNone(crawl_signatures.page_form(no_submit), "fields without anything that sends them: no form")
        self.assertIsNone(crawl_signatures.page_form(scan("user", "password")), "buttons outside a form send none")

    def test_a_report_without_its_form_has_it_made_from_its_first_scan(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            report = crawler.write_scan_page(Path(tmp) / "p", self.OPEN, "https://example.com/open", "p", "app_p")
            self.assertNotIn("page_form", report)
            self.assertEqual(crawl_signatures.form_of(Path(tmp) / "p", report), crawl_signatures.page_form(self.OPEN))
            self.assertIsNone(crawl_signatures.form_of(Path(tmp) / "p", {"page_form": None}), "a report's own: no form")

    def test_a_site_crawls_page_type_job_carries_the_form(self):
        rules = page_types.TypeRules.from_config(self.config())
        registry = {}
        first = crawler.PageTypeJob(registry, 0, rules=rules, template="/move")
        form = crawl_signatures.page_form
        self.assertEqual(first.decide(crawler.page_signature(self.MOVE), "move", None, form(self.MOVE)), (True, "move"))
        second = crawler.PageTypeJob(registry, 1, rules=rules, template="/open")
        self.assertEqual(second.decide(crawler.page_signature(self.OPEN), "open", None, form(self.OPEN)), (True, "open"))
        self.assertEqual(registry[1]["form"], crawl_signatures.page_form(self.OPEN))


class TestDifferentFormsEveryWayIn(unittest.TestCase):
    """
    NEW-90, every other place a page joins a type on its likeness alone keeps two different forms apart too: a page
    crawled again or scanned alone (settle_page_type; crawl_url's new pages use the same type_verdicts), an
    untyped page a build or the crawler types later (crawl_scans.page_types, with the rules its crawl recorded),
    and a crawl typed again with a person's corrections (type_corrections.retype).
    """

    MOVE, OPEN = TestDifferentFormsAreNotOneType.MOVE, TestDifferentFormsAreNotOneType.OPEN

    def setUp(self):
        import tempfile
        import crawl_scans
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "crawl"
        self.root.mkdir()
        self.rules = page_types.TypeRules.from_config(TestDifferentFormsAreNotOneType.config()).describe()
        report = crawler.write_scan_page(self.root / "move", self.MOVE, "https://example.com/move", "move", "app_move")
        report.update(page_type="app_move", light=False, source=None,
                      page_type_choice={"full": True, "type": "app_move", "rules": self.rules})
        (self.root / "move" / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
        self.site = [{"url": "https://example.com/move", "template": "/move", "folder": "move", "status": "crawled",
                      "page_type": "app_move", "name": "move"}]
        (self.root / "site.json").write_text(json.dumps(self.site), encoding="utf-8")
        crawl_scans._REPORT_INDEX.clear()

    def tearDown(self):
        import crawl_scans
        crawl_scans._REPORT_INDEX.clear()
        self._tmp.cleanup()

    def files(self):
        return {str(path): path.read_bytes() for path in sorted(self.root.rglob("*")) if path.is_file()}

    def open_page(self, page=None):
        crawler.write_scan_page(self.root / "open", page or self.OPEN, "https://example.com/open", "open", "app_open")
        return self.root / "open"

    def settled(self, **types):
        config = {"app": "a", "site": {"page_types": types},
                  "page_type_defaults": TestDifferentFormsAreNotOneType.config()["page_type_defaults"]}
        return crawler.settle_page_type(self.root, self.open_page(), None, config)

    def test_a_page_settled_alone(self):
        self.assertEqual(self.settled(forms_apart=None), "app_move", "the rule off: alike, the other form's type")
        self.assertEqual(self.settled(), "app_open", "a different form: a type of its own")
        self.assertEqual(self.settled(one_type=["/move /open"]), "app_move", "a person's correction joins them")
        self.assertEqual(crawler.settle_page_type(self.root, self.open_page(self.MOVE), None, {
            "app": "a", "page_type_defaults": TestDifferentFormsAreNotOneType.config()["page_type_defaults"]}),
            "app_move", "the same form: its type")

    def test_an_untyped_page_typed_later(self):
        import crawl_scans
        self.open_page()
        before = self.files()
        ids = {}
        crawl_scans.page_types(self.root, ids)
        self.assertEqual(ids["app_open"], "app_open", "the crawl kept forms apart: so does the typing after it")
        self.assertEqual(self.files(), before, "a build reads the crawl: its forms are made in memory, not written")
        # A crawl from before the rule (its reports name no forms_apart): typed as that crawl typed pages.
        report = json.loads((self.root / "move" / "crawl_report.json").read_text(encoding="utf-8"))
        report["page_type_choice"]["rules"].pop("forms_apart")
        (self.root / "move" / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
        crawl_scans._REPORT_INDEX.clear()
        ids = {}
        crawl_scans.page_types(self.root, ids)
        self.assertEqual(ids["app_open"], "app_move")

    def test_a_crawl_typed_again_with_corrections(self):
        """The crawl kept the two forms apart (two types); typed again, a person's correction that the two are one
        type joins them, and a correction about other pages leaves them apart."""
        import type_corrections
        self.open_page()
        opened = json.loads((self.root / "open" / "crawl_report.json").read_text(encoding="utf-8"))
        opened.update(page_type="app_open", light=False, source=None)
        (self.root / "open" / "crawl_report.json").write_text(json.dumps(opened), encoding="utf-8")
        site = self.site + [{"url": "https://example.com/open", "template": "/open", "folder": "open",
                             "status": "crawled", "page_type": "app_open", "name": "open"}]
        (self.root / "site.json").write_text(json.dumps(site), encoding="utf-8")
        defaults = TestDifferentFormsAreNotOneType.config()["page_type_defaults"]

        def retyped(**types):
            return type_corrections.retype(self.root, {"app": "a", "start_url": "https://example.com/",
                                                       "site": {"page_types": types}, "page_type_defaults": defaults})

        before = self.files()
        self.assertEqual(retyped(not_one_type=["/x /y"])["types"], {}, "two different forms stay apart")
        self.assertEqual(self.files(), before, "typed again read-only")
        self.assertEqual(retyped(one_type=["/move /open"])["types"], {"open": "app_move"},
                         "a person's correction joins them")


class TestOneComparisonWithTypes(unittest.TestCase):
    """NEW-230: a page is compared with the types in one place (crawl_signatures.closest_type): a page crawled again
    or found from a page (crawl_history) and a page typed after the crawl (crawl_scans._alike_type) use it, each as
    before."""

    TYPES = {"b_list": {"a", "b", "c"}, "a_list": {"a", "b", "c"}, "form": {"x", "y"}}

    def test_both_callers_use_the_one_function(self):
        import crawl_history
        import crawl_scans
        self.assertIs(crawl_history.closest_type, crawl_signatures.closest_type)
        self.assertIs(crawler.closest_type, crawl_signatures.closest_type)
        self.assertFalse(hasattr(crawl_scans, "closest_type"), "no second copy in crawl_scans")

    def test_type_and_score_the_first_of_equals_in_the_callers_order(self):
        closest = crawl_signatures.closest_type
        self.assertEqual(closest(["a", "b", "c"], self.TYPES), ("b_list", 1.0), "the first of equals in order")
        self.assertEqual(closest(["a", "b", "c"], self.TYPES, apart={"b_list"}), ("a_list", 1.0))
        self.assertEqual(closest(["a", "b"], {"one": {"a", "b", "c"}}), ("one", 0.667), "rounded to 3 places")
        self.assertEqual(closest(["q"], self.TYPES), (None, 0.0), "none alike at all")
        self.assertEqual(closest(["a"], {}), (None, 0.0), "no types")

    def test_at_least_as_alike_as_asked_threshold_included(self):
        closest = crawl_signatures.closest_type
        types = {"one": {"a", "b", "c", "d", "e", "f", "g", "h", "i", "j"}}
        seven = list("abcdefg")
        self.assertEqual(closest(seven, types, similarity=0.7), ("one", 0.7), "exactly as alike: taken")
        self.assertEqual(closest(seven[:6], types, similarity=0.7), (None, 0.6), "less alike: no type")

    def test_a_page_typed_after_the_crawl_takes_the_first_type_by_label(self):
        """crawl_scans._alike_type as before: the type at least DEFAULT_SIMILARITY alike, the first by label of
        equals, none for a page without a signature."""
        import crawl_scans
        known = {"page_signature": ["a", "b", "c"]}
        starters = dict(self.TYPES)
        made_with = {label: () for label in starters}
        self.assertEqual(crawl_scans._alike_type(Path("."), known, False, starters, made_with), "a_list")
        self.assertEqual(crawl_scans._alike_type(Path("."), known, False, starters, made_with, apart={"a_list"}),
                         "b_list")
        self.assertIsNone(crawl_scans._alike_type(Path("."), {"page_signature": []}, False, starters, made_with))
        self.assertIsNone(crawl_scans._alike_type(Path("."), {"page_signature": ["x"]}, False,
                                                  {"form": {"x", "y", "z"}}, {"form": ()}), "0.333: not alike")


    def test_the_default_likeness_bar_is_one_constant(self):
        """NEW-233: the crawl's config reader, the live type decision and the later typing all use
        page_types.DEFAULT_SIMILARITY: none keeps a copy of 0.7."""
        import crawl_history
        import crawl_scans
        self.assertFalse(hasattr(crawl_scans, "TYPE_SIMILARITY"))
        self.assertIs(crawl_scans.DEFAULT_SIMILARITY, page_types.DEFAULT_SIMILARITY)
        self.assertEqual(crawl_history._type_similarity({}), page_types.DEFAULT_SIMILARITY)
        self.assertEqual(crawl_history._type_similarity({"site": {"page_types": {"similarity": 0.4}}}), 0.4)
        import inspect
        for function in (crawl_signatures.page_type_decision, crawl_signatures.PageTypeJob.__init__):
            self.assertEqual(inspect.signature(function).parameters["similarity"].default,
                             page_types.DEFAULT_SIMILARITY)

    def test_a_page_at_its_own_url_is_one_shared_rule(self):
        """NEW-233: page_types.at_own_url is the one check the link roles, the page lookup and the report's page keys
        use: a flow's, a journey's, a #popups or a named (flow:, reach:) page is not at its own URL."""
        own = page_types.at_own_url
        self.assertTrue(own({"url": "http://x/a", "template": "/a"}))
        self.assertTrue(own({"url": "http://x/a"}))
        self.assertFalse(own({"flow": True}))
        self.assertFalse(own({"journey": "j"}))
        self.assertFalse(own({"template": "/a#popups"}))
        self.assertFalse(own({"template": "flow:/a"}))
        self.assertFalse(own({"template": "reach:buy"}))
        import crawl_history
        import crawl_report
        entries = [{"url": "http://x/a", "folder": "one", "template": "reach:a", "status": "crawled"},
                   {"url": "http://x/a", "folder": "two", "template": "/a#popups", "status": "crawled"},
                   {"url": "http://x/a", "folder": "three", "template": "/a", "status": "crawled"}]
        self.assertEqual(crawl_history.find_page(Path("."), "http://x/a", {}, entries=entries)["folder"], "three")
        self.assertEqual(crawl_report._site_page_keys(entries), {crawl_report.page_key("http://x/a"): "three"})


if __name__ == "__main__":
    unittest.main()
