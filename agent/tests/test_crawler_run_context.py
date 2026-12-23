"""
ARC-61: the crawl run's settings of a process (words, progress switch, crawl log, line prefix, pacer) live on one
context object, crawler.RUN, not on loose module names.

    python -m unittest agent.tests.test_crawler_run_context
"""

import ast
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawler  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
from crawl_words import call_words  # noqa: E402

LOOSE = {"VERBOSE", "LOG_FILE", "_PREFIX", "_PACER", "_WORDS", "_COUNT_WORDS", "_PRICE_RE", "_COUNT_RE", "_KIND_WORDS"}


class RunContextTests(unittest.TestCase):
    def test_no_loose_run_name_is_assigned_in_the_module(self):
        with open(crawler.__file__, encoding="utf-8") as file:
            tree = ast.parse(file.read())
        assigned = {t.id for node in ast.walk(tree) if isinstance(node, ast.Assign)
                    for t in node.targets if isinstance(t, ast.Name)}
        declared = {name for node in ast.walk(tree) if isinstance(node, ast.Global) for name in node.names}
        self.assertEqual((assigned | declared) & LOOSE, set())

    def test_log_writes_to_the_contexts_file_with_its_prefix(self):
        saved = (crawler.RUN.log_file, crawler.RUN.prefix)
        self.addCleanup(lambda: (setattr(crawler.RUN, "log_file", saved[0]), setattr(crawler.RUN, "prefix", saved[1])))
        with tempfile.TemporaryDirectory() as tmp:
            crawler.RUN.log_file, crawler.RUN.prefix = os.path.join(tmp, "crawl.log"), "[p] "
            with redirect_stdout(io.StringIO()) as shown:
                crawler.log("hello")
            with open(crawler.RUN.log_file, encoding="utf-8") as file:
                self.assertIn("[p] hello", file.read())
            self.assertIn("[p] hello", shown.getvalue())

    def test_the_progress_switch_is_the_contexts(self):
        self.addCleanup(setattr, crawler.RUN, "verbose", crawler.RUN.verbose)
        crawler.RUN.verbose = False
        with redirect_stdout(io.StringIO()) as shown:
            crawler._progress("quiet")
            crawler.RUN.verbose = True
            crawler._progress("loud")
        self.assertEqual(shown.getvalue().strip(), "loud")

    def test_the_context_keeps_no_word_lists(self):
        # NEW-192 / NEW-202: every helper takes its call's config's words (call_words); none are kept for the process.
        for name in ("words", "count_words", "price_re", "count_re", "kind_words", "set_words"):
            self.assertFalse(hasattr(crawler.RUN, name), name)
        self.assertFalse(hasattr(crawler, "use_words"))
        field = {"key": "f", "element": {"tag": "input", "attributes": {"name": "zzkindAddress"}}}
        self.assertNotEqual("email", crawler.field_kind(field), "no config: crawl_words.json's words")
        self.assertEqual("email", crawler.field_kind(field, {"words": {"field_kinds": {"email": ["zzkind"]}}}))

    def test_a_language_without_word_lists_is_said_in_the_log(self):
        shown = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(shown):
            crawler.check_languages({"languages": ["zz-ZZ"], "_config_dir": folder})
        self.assertIn("no word lists for language 'zz'", shown.getvalue())

    def test_a_worker_start_sets_the_log_switches_and_the_pacer_on_the_context(self):
        class Stub:
            def start(self):
                raise RuntimeError("stop before a browser is started")
        saved = (crawler.RUN.verbose, crawler.RUN.log_file, crawler.RUN.pacer)
        self.addCleanup(lambda: (setattr(crawler.RUN, "verbose", saved[0]), setattr(crawler.RUN, "log_file", saved[1]),
                                 setattr(crawler.RUN, "pacer", saved[2])))
        import playwright.sync_api as sync_api
        original = sync_api.sync_playwright
        sync_api.sync_playwright = Stub
        try:
            with self.assertRaises(RuntimeError):
                crawler._worker_start(False, True, "x.log", None)
        finally:
            sync_api.sync_playwright = original
        self.assertEqual((crawler.RUN.verbose, crawler.RUN.log_file), (True, "x.log"))



class EachCallTakesItsOwnConfigsWords(unittest.TestCase):
    """NEW-192: two configs in one process: each crawler helper sees the words of its call's config (call_words),
    never another config's, and no words given means crawl_words.json's alone."""

    A = {"words": {"show_more": ["zzmore"], "paging_params": ["zzpage"], "page_content_types": ["application/zz"],
                   "popup": {"close": ["zzclose"]}}}
    B = {"words": {"show_more": ["yymore"], "paging_params": ["yypage"], "page_content_types": ["application/yy"],
                   "popup": {"close": ["yyclose"]}}}
    URL = "http://127.0.0.1:9/list.html"

    def setUp(self):
        crawler.words_of(self.A)          # A's words were read in this process first

    def test_load_more_and_paging(self):
        words_b = crawler.words_of(self.B)
        self.assertTrue(crawler.is_show_more("yymore", words_b))
        self.assertFalse(crawler.is_show_more("zzmore", words_b))
        self.assertFalse(crawler.is_show_more("zzmore"), "no words: not the last run's")
        scan = {"meta": {"url": self.URL}, "elements": [
            {"key": "p", "element": {"tag": "a", "role": "link", "accessibleName": "2", "text": "2",
                                     "attributes": {"href": "list.html?zzpage=2", "id": "p"}, "cssPath": "#p"}}]}
        self.assertIsNone(crawler.paging_of(scan, self.URL))
        self.assertIsNone(crawler.paging_of(scan, self.URL, words_b))
        self.assertIsNotNone(crawler.paging_of(scan, self.URL, crawler.words_of(self.A)))

    def test_page_identity_and_the_crawls_page_keys(self):
        words_b = crawler.words_of(self.B)
        self.assertNotEqual(crawler.page_key(self.URL + "?zzpage=2"), crawler.page_key(self.URL))
        self.assertNotEqual(crawler.page_key(self.URL + "?zzpage=2", words=words_b), crawler.page_key(self.URL))
        self.assertEqual(crawler.page_key(self.URL + "?yypage=2", words=words_b), crawler.page_key(self.URL, words=words_b))
        with tempfile.TemporaryDirectory() as out:
            self.assertNotIn("zzpage", crawler.crawl_words(out)["paging_params"], "a crawl that kept no words")
            import json
            from pathlib import Path
            (Path(out) / "site.json").write_text(json.dumps([{"folder": "list", "url": self.URL + "?zzpage=2",
                                                              "status": "crawled"}]), encoding="utf-8")
            self.assertNotIn(crawler.page_key(self.URL), crawler._page_keys(out))

    def test_file_answers_and_popups(self):
        class Answer:
            headers = {"content-type": "application/yy"}
        self.assertFalse(crawler.file_response(Answer(), self.B), "B's own page type")
        self.assertTrue(crawler.file_response(Answer(), self.A))
        Answer.headers = {"content-type": "application/zz"}
        self.assertTrue(crawler.file_response(Answer()), "no config: not the last run's page types")
        self.assertTrue(crawler.file_response(Answer(), self.B))
        self.assertNotIn("zzclose", crawler.POPUP_WORDS["close"])
        self.assertIn("yyclose", crawler._popup_words(self.B)["close"])
        self.assertNotIn("zzclose", crawler._popup_words(self.B)["close"])


RECT = {"x": 0, "y": 0, "width": 120, "height": 24}


def _element(key, role, tag, name, **extra):
    return {"key": key, "element": {"role": role, "tag": tag, "accessibleName": name, "text": name, "rect": dict(RECT),
                                    "cssPath": f"div.{key} > {tag}", "attributes": {"id": key}, **extra}}


def _scan(*elements, url="http://127.0.0.1:9/cart"):
    return {"meta": {"url": url}, "elements": list(elements)}


class StateIdsTakeTheirCallsWords(unittest.TestCase):
    """NEW-202: state ids and page signatures find prices and counts by the words of their call's config, never
    those of a config read before in this process; no words: crawl_words.json's alone."""

    A = {"words": {"count_words": ["zzitems"], "currency_codes": ["ZZD"]}}
    B = {"words": {"count_words": ["yyitems"], "currency_codes": ["YYD"]}}

    def basket(self, count, price, tiny=False):
        elements = [_element("basket", "button", "button", f"Basket {count} zzitems"),
                    _element("pay", "button", "button", f"Pay {price} ZZD"),
                    _element("offer", "dialog", "div", f"Offer {price} ZZD")]
        if tiny:
            elements.append({"key": "trap", "element": {"role": "textbox", "tag": "input", "accessibleName": "",
                                                        "rect": {"x": 0, "y": 0, "width": 2, "height": 2},
                                                        "cssPath": "div.trap > input", "attributes": {"id": "trap"}}})
        return _scan(*elements)

    def test_two_configs_in_one_process_each_get_their_own_words(self):
        words_a, words_b = call_words(self.A), call_words(self.B)
        one, two = self.basket(3, "19.99"), self.basket(7, "24.50")
        for _ in range(2):          # A's call, then B's, then A's again: nothing stays from the call before
            self.assertEqual(crawler.state_id(one, words=words_a), crawler.state_id(two, words=words_a))
            self.assertNotEqual(crawler.state_id(one, words=words_b), crawler.state_id(two, words=words_b))
        self.assertNotEqual(crawler.state_id(one), crawler.state_id(two), "no words: crawl_words.json's alone")
        parts = ("role", "tag", "name")
        self.assertEqual(crawler.page_signature(one, parts, words_a), crawler.page_signature(two, parts, words_a))
        self.assertNotEqual(crawler.page_signature(one, parts, words_b), crawler.page_signature(two, parts, words_b))
        self.assertNotEqual(crawler.page_signature(one, parts), crawler.page_signature(two, parts))
        self.assertEqual(crawler.page_fingerprint(one, words=words_a), crawler.page_fingerprint(two, words=words_a))
        self.assertNotEqual(crawler.page_fingerprint(one, words=words_b), crawler.page_fingerprint(two, words=words_b))
        self.assertEqual(crawler.page_structure(one, words_a), crawler.page_structure(two, words_a))
        self.assertNotEqual(crawler.page_structure(one, words_b), crawler.page_structure(two, words_b))
        # The same state but for a tiny element: near with A's words, another state with B's or none.
        tiny = self.basket(7, "24.50", tiny=True)
        self.assertTrue(crawler.near_match(one, tiny, words=words_a))
        self.assertFalse(crawler.near_match(one, tiny, words=words_b))
        self.assertFalse(crawler.near_match(one, tiny))

    def test_stored_ids_stay_as_they_were_for_a_crawl_with_one_config(self):
        # Ids made before NEW-202 (crawl_words.json's lists set for the process, then the config's): unchanged.
        scan = {"meta": {"url": "https://shop.example.test/cart?utm_source=x&page=2"}, "elements": [
            _element("cart", "button", "button", "View Cart (3)"),
            _element("price", "button", "button", "Pay $19.99 now"),
            _element("count", "heading", "h2", "1,989 Items"),
            _element("model", "button", "button", "Model 2 Lamp"),
            _element("mx", "button", "button", "Total 30 MXN, 12 artículos"),
            _element("box", "checkbox", "input", "Gift wrap", aria={"checked": "true"}),
            _element("dlg", "dialog", "div", "Offer 25 USD today")]}
        config = {"words": {"count_words": ["artículos"], "currency_codes": ["MXN"]}}
        self.assertEqual(crawler.state_id(scan), "be5d0610ba73")
        self.assertEqual(crawler.page_fingerprint(scan)[:16], "9c58631a1dd9958f")
        self.assertEqual(crawler.state_id(scan, words=call_words(config)), "e235b18dd91f")
        self.assertEqual(crawler.page_fingerprint(scan, words=call_words(config))[:16], "6e252915420ddc7f")

    def test_a_page_saved_outside_a_crawl_takes_its_configs_or_its_crawls_words(self):
        import json
        import crawl_scans
        from pathlib import Path
        one, two = self.basket(3, "19.99"), self.basket(7, "24.50")
        words_a = call_words(self.A)
        with tempfile.TemporaryDirectory() as tmp:
            # A page scanned alone (a recording, a tab scan) with its config: the config's words.
            report = crawler.write_scan_page(Path(tmp) / "alone", one, "http://127.0.0.1:9/cart", "cart", "cart",
                                             config=self.A)
            states = json.loads((Path(tmp) / "alone" / "states.json").read_text(encoding="utf-8"))
            self.assertEqual(states[0]["state_id"], crawler.state_id(two, words=words_a))
            self.assertEqual(report["page_signature"], crawler.page_signature(two, words=words_a))
            other = crawler.write_scan_page(Path(tmp) / "other", one, "http://127.0.0.1:9/cart", "cart", "cart",
                                            config=self.B)
            self.assertNotEqual(json.loads((Path(tmp) / "other" / "states.json").read_text(encoding="utf-8"))[0]
                                ["state_id"], states[0]["state_id"])
            # A test step's captured page in a crawl: the words that crawl kept (config_words.json), never the
            # process's or another config's.
            crawl = Path(tmp) / "crawl"
            crawler.remember_words(crawl, self.A)
            page = crawl / "captured-cart"
            crawler.PageFiles(page).make_dir(crawler.SCANS)
            crawler.PageFiles(page).write(crawler.scan_name(1), json.dumps(one))
            crawler.words_of(self.B)
            self.assertEqual(crawl_scans._captured_state(page, {}), crawler.state_id(two, words=words_a))
            self.assertNotEqual(crawl_scans._captured_state(page, {}), crawler.state_id(two))
            # A popup's page and a page's re-check (its fingerprint made again) in a crawl with A: A's words.
            crawler.save_popup_page(crawl / "popup-offer", one, "offer", "cart", "http://127.0.0.1:9/cart",
                                    words=words_a)
            popup = json.loads((crawl / "popup-offer" / "states.json").read_text(encoding="utf-8"))
            self.assertEqual(popup[0]["state_id"], crawler.state_id(two, words=words_a))
            self.assertEqual(crawler.known_fingerprint(page, {}, words_a), crawler.page_fingerprint(two, words=words_a))
            self.assertNotEqual(crawler.known_fingerprint(page, {}), crawler.page_fingerprint(two, words=words_a))

class CheckOptionsTests(unittest.TestCase):
    """NEW-213: --state-id, --compare and --act only print their answer: with --config they use its words and
    start no crawl and open no browser."""

    def run_main(self, args):
        calls = []
        for name in ("crawl_pages", "crawl_rounds", "crawl_url", "sign_in", "try_action"):
            patch = crawl_patch.object(crawler, name, lambda *a, _n=name, **k: calls.append(_n))
            patch.start()
            self.addCleanup(patch.stop)
        with redirect_stdout(io.StringIO()) as shown:
            code = crawler.main(args)
        return code, shown.getvalue().strip(), calls

    def test_state_id_with_a_config_prints_the_id_of_its_words_and_starts_nothing(self):
        import json
        config = {"app": "shop", "start_url": "https://shop.example.test/", "words": {"count_words": ["zzitems"]}}
        scan = {"meta": {"url": "https://shop.example.test/cart"}, "elements": [
            _element("basket", "button", "button", "Basket 3 zzitems")]}
        other = {"meta": scan["meta"], "elements": [_element("basket", "button", "button", "Basket 7 zzitems")]}
        with tempfile.TemporaryDirectory() as tmp:
            files = {}
            for name, data in (("config", config), ("one", scan), ("two", other)):
                files[name] = os.path.join(tmp, name + ".json")
                with open(files[name], "w", encoding="utf-8") as f:
                    json.dump(data, f)
            code, said, calls = self.run_main(["--config", files["config"], "--state-id", files["one"], "--quiet"])
            _, said_two, _ = self.run_main(["--config", files["config"], "--state-id", files["two"]])
            _, plain, _ = self.run_main(["--state-id", files["one"]])
            _, plain_two, _ = self.run_main(["--state-id", files["two"]])
        self.assertEqual((code, calls), (0, []), "no crawl, no sign-in")
        self.assertEqual(said, crawler.state_id(scan, words=call_words(config)))
        self.assertEqual(said, said_two, "the config's count word: 3 and 7 are one state")
        self.assertNotEqual(plain, plain_two, "the default words alone tell them apart")

    def test_compare_with_a_config_starts_nothing(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            path, config = os.path.join(tmp, "s.json"), os.path.join(tmp, "c.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"meta": {"url": "https://shop.example.test/"}, "elements": []}, f)
            with open(config, "w", encoding="utf-8") as f:
                json.dump({"app": "shop", "start_url": "https://shop.example.test/"}, f)
            code, _, calls = self.run_main(["--config", config, "--compare", path, path])
        self.assertEqual((code, calls), (0, []))


if __name__ == "__main__":
    unittest.main()
