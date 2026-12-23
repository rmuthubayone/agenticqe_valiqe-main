"""
NEW-247 part 1: the build saw each page once, so it could not tell a page's fixed parts from its data. Now what
differs between two recordings of one page is data, never an exact locator: the test's pool is compared with the
other recordings of its pages - the crawl's other scans and states of the page, the pages of the same page type (in
every crawl of the library), the test's earlier run's capture of the page - by the one rule of dated_values.py
(varying_values; dates and the values a step reads, types or was given are its other inputs). A page no second
recording shows keeps round 81's rules, and the build report says so.

    python -m unittest agent.tests.test_varying_recordings
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

_TESTS = Path(__file__).resolve().parent
_SRC = _TESTS.parent / "src"
for _path in (str(_SRC), str(_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import build_scans  # noqa: E402
import dated_values  # noqa: E402
import model_builder  # noqa: E402


def entry(kind, selector):
    return {"kind": kind, "selector": selector, "unique": True}


def account_link(number, scans=(1,)):
    """A link to an account on its owner's page: its test id, name, text and href hold the account's number; the
    recorder's key is made from its test id's words (a number makes no key)."""

    return {"key": "ownerAccountLink", "tag": "a", "text": number, "accessible_name": number,
            "scans": list(scans), "href": f"/accounts/{number}",
            "attributes": {"data-testid": f"owner-account-link-{number}", "href": f"/accounts/{number}"},
            "css_path": "#main > section > ul > li:nth-of-type(1) > a",
            "selectors": [entry("testid", f'[data-testid="owner-account-link-{number}"]'),
                          entry("role", f'role=link[name="{number}"s]'),
                          entry("href", f'a[href*="/accounts/{number}"]')]}


def signed_in_user(name, scans=(1,)):
    """The signed-in person's name in the top bar: its test id stays, its words are whoever signed in."""

    key = name.split()[0].lower() + "Name"
    return {"key": key, "tag": "span", "text": name, "accessible_name": name, "scans": list(scans),
            "attributes": {"data-testid": "topbar-user"}, "css_path": "#root > header > span",
            "selectors": [entry("testid", '[data-testid="topbar-user"]'),
                          entry("getByText", f'internal:text="{name}"i')]}


def theme_button(word, at, scans=(1,)):
    return {"key": f"{word.lower()}Button", "tag": "button", "text": word, "accessible_name": word,
            "scans": list(scans), "attributes": {"data-testid": f"theme-{word.lower()}"},
            "css_path": f"#root > header > div > button:nth-of-type({at})",
            "selectors": [entry("role", f'role=button[name="{word}"s]')]}


def pool(elements, sources):
    return {"metadata": {"sources": sources}, "elements": elements}


def primary_and_fallbacks(step, elements_data):
    steps, _, notes = dated_values.valueless_steps([step], elements_data, model_builder.READ_ACTIONS,
                                                   model_builder.templated)
    primary = model_builder.get_dom_selector(steps[0]["element"])
    return primary, model_builder.fallback_selectors([steps[0]["element"]], primary), notes


class AValueAnotherRecordingShowsDifferentlyIsData(unittest.TestCase):
    """The test saw the owner's page once; the crawl recorded another owner's page of the same type."""

    def setUp(self):
        self.mine = account_link("41000008")
        self.data = pool([self.mine], [{"scan": 1, "url": "http://h/owners/A-1", "page": "app_owner-a"}])
        other = dict(account_link("42000005"), scans=["other:1"])
        self.entry = dated_values.compared(self.data, [other], {"other:1": "http://h/owners/B-2"},
                                           {"other:1": ["app_owner-a"]})
        self.data["metadata"][dated_values.VARYING] = self.entry

    def test_the_number_is_learned_from_the_other_recording(self):
        self.assertEqual(self.entry["values"], {"ownerAccountLink": ["41000008"]})
        self.assertEqual(self.entry["recordings"], 1)
        self.assertEqual(self.entry["seen_once"], [])

    def test_a_click_on_it_is_built_by_the_stable_part_and_no_locator_holds_the_number(self):
        click = {"step": 1, "action_type": "CLICK", "element": self.mine}
        primary, fallbacks, notes = primary_and_fallbacks(click, self.data)
        self.assertTrue(primary.startswith('[data-testid^="owner-account-link-"]'), primary)
        self.assertNotIn("41000008", json.dumps([primary, fallbacks]))
        self.assertTrue(any("record value" in note for note in notes), notes)

    def test_without_the_other_recording_the_page_seen_once_keeps_the_exact_id_and_says_so(self):
        alone = pool([account_link("41000008")], [{"scan": 1, "url": "http://h/owners/A-1", "page": "app_owner-a"}])
        alone["metadata"][dated_values.VARYING] = dated_values.compared(alone)
        click = {"step": 1, "action_type": "CLICK", "element": alone["elements"][0]}
        primary, fallbacks, notes = primary_and_fallbacks(click, alone)
        self.assertIn('[data-testid="owner-account-link-41000008"]', [primary] + list(fallbacks))
        self.assertTrue(any("app_owner-a: seen once" in note for note in notes), notes)

    def test_a_recording_of_another_page_shape_teaches_nothing(self):
        other = dict(account_link("42000005"), scans=["other:1"])
        entry = dated_values.compared(self.data, [other], {"other:1": "http://h/settings"}, {})
        self.assertEqual(entry["values"], {})


class WordsThatDifferAtTheSameControlAreData(unittest.TestCase):

    def test_the_signed_in_name_is_data_its_test_id_stays(self):
        mine = signed_in_user("Robin Doe")
        other = dict(signed_in_user("Sam Roe"), scans=["other:1"])
        data = pool([mine], [{"scan": 1, "url": "http://h/home", "page": "app_home"}])
        data["metadata"][dated_values.VARYING] = dated_values.compared(
            data, [other], {"other:1": "http://h/home"}, {"other:1": ["app_home"]})
        self.assertEqual(data["metadata"][dated_values.VARYING]["values"], {"robinName": ["Robin Doe"]})
        read = {"step": 1, "action_type": "CLICK", "element": mine}
        primary, fallbacks, _ = primary_and_fallbacks(read, data)
        self.assertEqual(primary, '[data-testid="topbar-user"]')
        self.assertNotIn("Robin Doe", json.dumps(fallbacks))

    def test_another_controls_test_id_in_the_same_place_is_another_control(self):
        # a product's checkbox where another recording shows another product's: two controls, nothing learned
        mine = dict(theme_button("Light", 1), key="lightBox", attributes={"data-testid": "pick-light-box"})
        other = dict(theme_button("Dark", 1), key="darkBox", attributes={"data-testid": "pick-dark-box"},
                     scans=["other:1"])
        data = pool([mine], [{"scan": 1, "url": "http://h/home", "page": "app_home"}])
        entry = dated_values.compared(data, [other], {"other:1": "http://h/home"}, {"other:1": ["app_home"]})
        self.assertEqual(entry["values"], {})

    def test_a_name_two_controls_share_is_no_data_when_each_recording_shows_both(self):
        # one field label for two products' amounts: this recording shows both, the other only the second in its place
        def amount(product, at, scans):
            return {"key": "amountInput", "tag": "input", "scans": scans, "accessible_name": "Amount",
                    "attributes": {"data-testid": f"pick-{product}-amount"},
                    "css_path": f"#main > div:nth-of-type({at}) > input",
                    "selectors": [entry("testid", f'[data-testid="pick-{product}-amount"]')]}
        mine, beside = amount("first", 1, [1]), dict(amount("second", 2, [1]), key="amountInput@1.2")
        other = amount("second", 1, ["other:1"])
        data = pool([mine, beside], [{"scan": 1, "url": "http://h/pick", "page": "app_pick"}])
        learned = dated_values.compared(data, [other], {"other:1": "http://h/pick"}, {"other:1": ["app_pick"]})
        self.assertEqual(learned["values"], {})
        # nor when this recording shows one of them and a third recording shows both
        third = [dict(amount("first", 1, ["other:2"])), dict(amount("second", 2, ["other:2"]), key="amountInput@2")]
        learned = dated_values.compared(pool([mine], data["metadata"]["sources"]), [other] + third,
                                        {"other:1": "http://h/pick", "other:2": "http://h/pick"}, {})
        self.assertEqual(learned["values"], {})

    def test_two_controls_side_by_side_are_never_compared(self):
        mine = theme_button("Light", 1)
        other = dict(theme_button("Dark", 2), scans=["other:1"])
        data = pool([mine], [{"scan": 1, "url": "http://h/home", "page": "app_home"}])
        entry = dated_values.compared(data, [other], {"other:1": "http://h/home"}, {"other:1": ["app_home"]})
        self.assertEqual(entry["values"], {})


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def cleaned(elements, url):
    return {"metadata": {"scan_meta": {"url": url}}, "elements": elements}


class TheBuildFindsTheOtherRecordings(unittest.TestCase):
    """build_scans.other_recordings on a crawl folder: read only."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.crawl = root / "crawl" / "app"
        for page, number in (("owner-a", "41"), ("owner-b", "42"), ("settings", "43")):
            write(self.crawl / page / "crawl_report.json", {"label": f"app_{page}"})
            write(self.crawl / page / "scans" / "1.scan.json", {"meta": {"url": f"http://h/owners/{page}"}})
            write(self.crawl / page / "scans" / "1.pruned.json",
                  cleaned([account_link(number)], f"http://h/owners/{page}"))
        # another state of the test's own page, left uncleaned by the crawler: cleaned in memory, never written
        write(self.crawl / "owner-a" / "scans" / "2.scan.json",
              {"meta": {"url": "http://h/owners/owner-a"}, "elements": [signed_in_user("Sam Roe")]})
        self.captures = root / "out" / "captures"
        write(self.captures / "run" / "capture.json", {"url": "http://h/owners/owner-c", "at_end": True})
        write(self.captures / "run" / "scan.json",
              {"meta": {"url": "http://h/owners/owner-c"}, "elements": [account_link("44")]})
        self.types = {"app_owner-a": "Owner", "app_owner-b": "Owner", "app_settings": "Settings"}
        self.sources = [{"scan": 1, "page": "app_owner-a", "url": "http://h/owners/owner-a"}]
        self.scans = [self.crawl / "owner-a" / "scans" / "1.scan.json"]

    def tearDown(self):
        self.tmp.cleanup()

    def listing(self):
        return sorted((str(p), p.stat().st_mtime_ns) for p in Path(self.tmp.name).rglob("*"))

    def test_the_pages_other_states_its_page_type_and_the_runs_capture_but_not_its_own_scan(self):
        before = self.listing()
        elements, pages, pages_of = build_scans.other_recordings(self.sources, self.scans, self.crawl.parent,
                                                                 self.types, self.captures)
        self.assertEqual(self.listing(), before)            # nothing written: the crawl is read only
        texts = sorted(e["text"] for e in elements)
        self.assertEqual(texts, ["42", "44", "Sam Roe"])     # not its own 41, not the settings page's 43
        self.assertTrue(all(labels == ["app_owner-a"] for labels in pages_of.values()))
        self.assertTrue(all(e["scans"][0] in pages for e in elements))

    def test_one_page_type_is_capped_over_all_its_pages_keeping_the_newest(self):
        """NEW-261: a record's page has one page per record crawled: the cap holds for the type, not each page."""
        import os
        from unittest import mock
        for n, page in enumerate(("owner-c", "owner-d", "owner-e", "owner-f")):
            write(self.crawl / page / "crawl_report.json", {"label": f"app_{page}"})
            file = self.crawl / page / "scans" / "1.pruned.json"
            write(file, cleaned([account_link(str(50 + n))], f"http://h/owners/{page}"))
            os.utime(file, (1_800_000_000 + n, 1_800_000_000 + n))
            self.types[f"app_{page}"] = "Owner"
        with mock.patch.object(build_scans, "OTHER_RECORDINGS_PER_TYPE", 2):
            elements, _, _ = build_scans.other_recordings(self.sources, self.scans, self.crawl.parent, self.types, None)
        self.assertEqual(sorted(e["text"] for e in elements if e["text"].isdigit()), ["52", "53"])   # the two newest

    def test_without_a_library_or_types_the_pages_own_folder_and_the_capture_still_count(self):
        elements, _, _ = build_scans.other_recordings(self.sources, self.scans, None, None, self.captures)
        self.assertEqual(sorted(e["text"] for e in elements), ["44", "Sam Roe"])

    def test_learned_end_to_end_from_the_crawl(self):
        mine = account_link("41")
        data = pool([mine], self.sources)
        entry = dated_values.compared(data, *build_scans.other_recordings(self.sources, self.scans, self.crawl.parent,
                                                                          self.types, self.captures))
        self.assertEqual(entry["values"], {"ownerAccountLink": ["41"]})
        self.assertEqual(entry["seen_once"], [])

    def test_the_merge_stage_keeps_what_it_learned_in_the_pool_for_every_reader_and_reports_it(self):
        import orchestrator
        from stage_reuse import built_from, record_built_from
        out = Path(self.tmp.name) / "out"
        merged = out / "merged_elements.json"
        write(merged, pool([account_link("41")], self.sources))
        record_built_from(merged, {"pruned": ["1.pruned.json"]})
        write(out / orchestrator.PAGE_TYPES_FILE, self.types)
        before = self.listing()
        context = {"paths": {"merged": merged}, "out": out, "report": {"stages": {"merge": {"status": "OK"}}},
                   "scans": self.scans, "library": self.crawl.parent}
        orchestrator.learn_varying(context)
        kept = json.loads(merged.read_text(encoding="utf-8"))["metadata"]
        self.assertEqual(kept[dated_values.VARYING]["values"], {"ownerAccountLink": ["41"]})
        self.assertEqual(built_from(merged), {"pruned": ["1.pruned.json"]})     # the merge is still reused
        self.assertEqual(context["report"]["stages"]["merge"]["varying"],
                         {"recordings": 3, "controls": 1, "seen_once": []})
        changed = {path for path, _ in set(self.listing()) ^ set(before)}
        self.assertEqual(changed, {str(merged)})              # the pool alone: nothing in the crawl
        # the model reads it from the pool: a click on the link is built by its stable part
        click = {"step": 1, "action_type": "CLICK", "element": account_link("41")}
        primary, _, _ = primary_and_fallbacks(click, json.loads(merged.read_text(encoding="utf-8")))
        self.assertTrue(primary.startswith('[data-testid^="owner-account-link-"]'), primary)


if __name__ == "__main__":
    unittest.main()
