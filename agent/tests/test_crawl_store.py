"""
Crawl storage (ARC-20): a crawl output's pages and shared files are read and written through one interface
(crawl_store.CrawlStore, the file layout its only implementation). The naming pass's page list and the
application index's page checks no longer build paths themselves: with an in-memory store in its place they
work without a single file.

Temp folders only.

Run (worktree root, Git Bash):
    python -m unittest agent.tests.test_crawl_store -v
"""

import ast
import re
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

import app_index  # noqa: E402
import crawl_store  # noqa: E402
import page_names  # noqa: E402


def old_page_signature(folder):
    """app_index.page_signature as it was (frozen): the index's stored signatures must stay the same."""

    folder = Path(folder)
    parts = []
    for name in ("crawl_report.json", "states.json", "transitions.json"):
        path = folder / name
        if path.exists():
            stat = path.stat()
            parts.append(f"{name}:{stat.st_size}:{stat.st_mtime_ns}")
    for path in sorted(folder.glob("scans/*.scan.json")):
        stat = path.stat()
        parts.append(f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}")
    return "|".join(parts)


class MemoryStore:
    """A store with no files: what another implementation (a database) would give the callers."""

    pages = {}
    site = []
    shared = {}

    def __init__(self, root):
        self.root = Path(root)

    def page_dir(self, folder):
        return self.root / folder

    def page_folders(self):
        return sorted(self.pages)

    def folders(self):
        return sorted(self.pages)

    def read_report(self, folder, default=None):
        return (self.pages.get(folder) or {}).get("report", default)

    def read_states(self, folder, default=None):
        return (self.pages.get(Path(folder).name) or {}).get("states", default)

    def page_stamp(self, folder):
        return f"memory:{folder}"

    def site_entries(self):
        return list(self.site)

    def read_json(self, name, default=None):
        return self.shared.get(name, default)


class TestFileStore(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="store_"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.store = crawl_store.CrawlStore(self.root)

    def test_pages_reports_states_and_shared_files(self):
        self.store.write_report("b", {"page": "b", "finished": True})
        self.store.write_report("a", {"page": "a"})
        (self.root / "c").mkdir()                       # a folder without a report is not a page
        (self.root / "a" / "states.json").write_text(json.dumps([{"n": 1}]), encoding="utf-8")
        (self.root / "a" / "scans").mkdir()
        (self.root / "a" / "scans" / "1.scan.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.store.page_folders(), ["a", "b"])
        self.assertEqual(self.store.folders(), ["a", "b", "c"])
        self.assertTrue(self.store.has_page("a"))
        self.assertFalse(self.store.has_page("c"))
        self.assertEqual(self.store.read_report("b"), {"page": "b", "finished": True})
        self.assertIsNone(self.store.read_report("c"))
        self.assertEqual(self.store.read_states("a"), [{"n": 1}])
        self.assertEqual(self.store.read_transitions("a", []), [])
        self.assertEqual([p.name for p in self.store.scan_files("a")], ["1.scan.json"])
        (self.root / "a" / "crawl_report.json").write_text("{cut", encoding="utf-8")
        self.assertEqual(self.store.read_report("a", {}), {}, "a cut-off report reads as none")
        with self.store.locked("page_types.json"):
            self.store.write_json("page_types.json", {"t": {"name": "T"}})
        self.assertEqual(self.store.read_json("page_types.json"), {"t": {"name": "T"}})
        (self.root / "site.json").write_text(json.dumps([{"folder": "a"}, "x"]), encoding="utf-8")
        self.assertEqual(self.store.site_entries(), [{"folder": "a"}])
        self.store.rename_page("b", "beta")
        self.assertEqual(self.store.page_folders(), ["a", "beta"])

    def test_the_page_stamp_is_the_index_signature_as_before(self):
        self.store.write_report("a", {"page": "a"})
        (self.root / "a" / "transitions.json").write_text("[]", encoding="utf-8")
        (self.root / "a" / "scans").mkdir()
        for n in (2, 1, 10):
            (self.root / "a" / "scans" / f"{n}.scan.json").write_text("{}" * n, encoding="utf-8")
        self.assertEqual(self.store.page_stamp("a"), old_page_signature(self.root / "a"))
        self.assertEqual(app_index.page_signature(self.root / "a"), old_page_signature(self.root / "a"))


class TestCallersUseTheStore(unittest.TestCase):

    def setUp(self):
        MemoryStore.pages = {
            "home": {"report": {"page": "home", "label": "app_home", "entry_url": "https://example.com/"},
                     "states": [{"n": 1, "title": "Welcome"}]},
            "list": {"report": {"page": "list", "label": "app_list", "entry_url": "https://example.com/list"},
                     "states": [{"n": 1, "title": "Widgets"}]},
        }
        MemoryStore.site = [{"folder": "list", "url": "https://example.com/list", "crawl_name": "list"}]
        MemoryStore.shared = {page_names.NAMES_FILE: {"pages": {"home": {"name": "Home"}}}}

    def test_the_naming_pass_reads_its_pages_from_the_store(self):
        nowhere = Path(tempfile.gettempdir()) / "no-such-crawl-output"
        with mock.patch.object(page_names, "CrawlStore", MemoryStore):
            pages = page_names.pages_of(nowhere)
            plan = page_names.plan_names(nowhere)
        self.assertEqual([(p["folder"], p["title"], p["url"]) for p in pages],
                         [("list", "Widgets", "https://example.com/list"), ("home", "Welcome", "https://example.com/")])
        self.assertEqual([p["old"] for p in plan["pages"]], ["list"], "home was named before (page_names.json)")

    def test_the_index_checks_its_pages_through_the_store(self):
        with mock.patch.object(app_index, "CrawlStore", MemoryStore):
            self.assertEqual([p.name for p in app_index.page_folders("nowhere")], ["home", "list"])
            self.assertEqual(app_index.page_signature(Path("nowhere") / "home"), "memory:home")


# ============================================================
# Only the store knows the layout (ARC-20)
# ============================================================

SRC = Path(_SRC)
STORE_USERS = ("crawler.py", "crawl_scans.py", "page_names.py", "app_index.py")
LAYOUT_FILES = {"crawl_report.json", "states.json", "transitions.json", "site.json", "coverage.json",
                "page_summary.json", "run_summary.json", "page_types.json", "page_types.cache.json", "page_names.json",
                "recheck.json", "sitemap_urls.json", "crawl.log", "history.json"}
LAYOUT_FOLDERS = {"scans", "screenshots", "errors"}


def layout_file(text):
    return text in LAYOUT_FILES or text.endswith(".scan.json") or text.startswith(("scans/", "screenshots/")) \
        or any(text.endswith("/" + name) for name in LAYOUT_FILES)


def built_paths(source):
    """(line, text) of each output path the module builds itself: a layout name joined to a folder (/), globbed,
    or written as a literal (not a message: f-string parts are left out)."""

    tree = ast.parse(source)
    in_message = {id(value) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for value in node.values}
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            # a path written as an f-string: "scans/{n}.scan.json", "errors/{name}", a version folder "{stamp}-{k:02d}"
            parts = "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
            numbered = any(isinstance(v, ast.FormattedValue) and v.format_spec for v in node.values)
            if parts.startswith(("scans/", "screenshots/", "errors/"))                     or parts.endswith((".scan.json", ".pruned.json")) or (numbered and parts == "{}-{}"):
                found.append((node.lineno, parts))
            continue
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and isinstance(node.right, ast.Constant) \
                and isinstance(node.right.value, str) \
                and (layout_file(node.right.value) or node.right.value in LAYOUT_FOLDERS):
            found.append((node.lineno, node.right.value))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in ("glob", "rglob") and node.args and isinstance(node.args[0], ast.Constant) \
                and any(name in str(node.args[0].value) for name in LAYOUT_FILES | {".scan.json"}):
            found.append((node.lineno, node.args[0].value))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)                 and node.func.attr in ("glob", "rglob") and node.args and isinstance(node.args[0], ast.JoinedStr):
            found.append((node.lineno, "glob of a folder's own name pattern: CrawlStore.pages_named"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in in_message \
                and layout_file(node.value):
            found.append((node.lineno, node.value))
    return sorted(set(found))


class TestOnlyTheStoreKnowsTheLayout(unittest.TestCase):

    def test_no_caller_builds_an_output_path(self):
        """The crawler, the route's crawl reader, the naming pass and the index name no file of the layout:
        crawl_store.py does (a database would replace it, not them)."""

        for module in STORE_USERS:
            with self.subTest(module=module):
                self.assertEqual(built_paths((SRC / module).read_text(encoding="utf-8")), [])
        self.assertTrue(built_paths('folder / "crawl_report.json"\nout.glob("*/crawl_report.json")\nx = "site.json"'),
                        "the check finds a path built by hand")
        for form in ('x = f"scans/{n}.scan.json"', 'x = f"screenshots/{shot.name}"', 'x = f"errors/{name}"',
                     'x = root / f"{stamp}-{k:02d}"', 'x = out.glob(f"popup-*")', 'x = folder / f"t{k}.scan.json"'):
            self.assertTrue(built_paths(form), f"the check finds {form}")

    def test_a_rename_moves_the_page_through_the_store(self):
        root = Path(tempfile.mkdtemp(prefix="store_rename_"))
        self.addCleanup(shutil.rmtree, root, True)
        store = crawl_store.CrawlStore(root)
        store.write_report("p1", {"page": "p1", "label": "app_p1", "page_type": "app_p1"})
        store.page("p1").make_dir(crawl_store.SCANS)
        store.page("p1").write(crawl_store.scan_name(1), json.dumps({"meta": {"page": "app_p1"}}))
        store.write_json(crawl_store.SITE, [{"folder": "p1", "name": "p1", "page_type": "app_p1"}])
        history = crawl_store.CrawlStore(store.history_root())
        history.write_report("p1", {"page": "p1"})
        moves = []
        real = crawl_store.CrawlStore.move_page

        def move(self, old, new, *args):
            moves.append((old, new))
            return real(self, old, new, *args)

        with mock.patch.object(crawl_store.CrawlStore, "move_page", move):
            page_names.apply_names(root, {"affixes": {}, "pages": [
                {"old": "p1", "folder": "widgets", "name": "Widgets", "label": "app_widgets",
                 "old_label": "app_p1", "crawl_name": "p1"}]}, log=lambda *a: None)
        self.assertEqual(moves, [("p1", "p1.renaming"), ("p1.renaming", "widgets"), ("p1", "widgets")])
        self.assertEqual(store.page_folders(), ["widgets"])
        self.assertEqual(history.page_folders(), ["widgets"])
        self.assertEqual(store.page("widgets").load(crawl_store.scan_name(1)), {"meta": {"page": "app_widgets"}})
        self.assertEqual(store.read_report("widgets")["page_type"], "app_widgets")
        self.assertEqual(store.site_entries()[0]["folder"], "widgets")
        shutil.rmtree(store.history_root(), ignore_errors=True)


class TestFilesAsBefore(unittest.TestCase):
    """Behaviour kept (ARC-20): every shared file is written in the format the crawler always wrote it in."""

    def test_each_shared_file_keeps_its_format(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import bench_crawl_scale as bench
        import crawl_scans
        import crawler
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import crawl_patch

        tmp = Path(tempfile.mkdtemp(prefix="store_format_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        out = tmp / "out"
        with crawl_patch.object(crawler, "PagePool", bench.StandInPool), crawl_patch.object(crawler, "log"):
            bench.crawler_module = crawler
            bench.StandInPool.pages = 30
            config = {"app": "t", "start_url": f"{bench.HOST}/p/0.html", "allowed_domains": ["127.0.0.1"],
                      "pacing": {"enabled": False}, "site": {"max_pages": 30, "max_pages_per_template": 300,
                                                             "use_sitemap": False, "follow_flows": False,
                                                             "compare_flows": False, "scan_popups": False}}
            entries = crawler.crawl_site(config, out)
            crawler.write_run_summary(out, 10, config=config)
            crawler._merge_entries(out, [dict(next(e for e in entries if e.get("folder")), updated_by="t")])
        crawl_scans.page_types(out, keep=True)

        def dumped(name, **format):
            text = (out / name).read_text(encoding="utf-8")
            self.assertEqual(text, json.dumps(json.loads(text), **format), name)

        for name in ("site.json", "coverage.json", "run_summary.json", "page_types.json"):
            dumped(name, indent=2, ensure_ascii=False)
        dumped("page_summary.json", ensure_ascii=False)
        dumped("page_types.cache.json")


if __name__ == "__main__":
    unittest.main()
