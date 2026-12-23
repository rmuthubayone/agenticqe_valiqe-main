"""
How the crawl's own work grows with the number of pages (ARC-19): a synthetic site crawl, no browser.

Three timings on a site of N pages (default 2,000), each page linking to 40 others, pages drawn from 40 kinds:
    page types      every page's page-type decision, in order (PageTypeJob.decide, one process)
    site run        crawl_site with a stand-in page pool (each page's report written at once): the queue, the
                    page types, folders and site.json, coverage.json
    page saves      200 pages saved one at a time into the finished crawl (_merge_entries: site.json, coverage,
                    page summary), as the portal and single-page crawls do; the saves still waiting at the end
                    are written and counted (ARC-19)

Temp folders only; nothing is opened on the network. --src runs another copy of agent/src (the code before a
change, e.g. one exported with git archive), so before and after are timed on the same machine.

Run (worktree root, Git Bash):
    python agent/tests/bench_crawl_scale.py --pages 2000
    python agent/tests/bench_crawl_scale.py --pages 2000 --src <old>/agent/src
"""

import argparse
import json
import os
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path

LINKS_PER_PAGE = 40
KINDS = 40
SAVES = 200
HOST = "http://127.0.0.1:9"


def load_crawler(src):
    sys.path.insert(0, str(src))
    import crawler
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import crawl_patch
    crawler.RUN.verbose = False
    crawl_patch.object(crawler, "log", lambda message: None).start()      # quiet: the timings are the output
    return crawler


def signature_of(index, seed=11):
    rng = random.Random(seed * 100003 + index)
    kind = rng.randrange(KINDS)
    base = [f"k{kind}-{i}|input|form" for i in range(3 + kind % 9)]
    if rng.random() < 0.5:
        base = base[:-1] + [f"extra{rng.randint(0, 3)}|button|div"]
    return sorted(set(base))


def links_of(index, pages):
    rng = random.Random(index)
    return [f"{HOST}/p/{rng.randrange(pages)}.html" for _ in range(LINKS_PER_PAGE)]


def time_page_types(crawler, pages):
    registry = {}
    started = time.perf_counter()
    for order in range(pages):
        crawler.PageTypeJob(registry, order, wait_s=1).decide(signature_of(order), f"p{order}")
    return time.perf_counter() - started


class StandInPool:
    """PagePool's interface; each page 'crawled' at once: its report written, its page type decided."""

    pages = 0

    def __init__(self, *args, **kwargs):
        self.workers = 1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def capacity(self, running):
        return 1

    def new_registry(self):
        return {}

    def submit(self, config, page_config, folder, run_state, page_type=None):
        url = page_config.get("url")
        index = int(url.rsplit("/", 1)[1].split(".")[0]) if "/p/" in url else 0
        signature = signature_of(index)
        full, kind = page_type.decide(signature, page_config.get("name")) if page_type else (True, None)
        report = {"page": page_config.get("name"), "label": page_config.get("name"), "entry_url": url,
                  "finished": True, "error": None, "states": 1, "transitions": 0, "page_signature": signature,
                  "page_type": kind, "light": not full, "links": links_of(index, StandInPool.pages),
                  "coverage": {"complete": True, "states_explored": [1]}, "skipped": {}, "passes": 1,
                  "popups_closed": []}
        Path(folder).mkdir(parents=True, exist_ok=True)
        (Path(folder) / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")
        (Path(folder) / "states.json").write_text(json.dumps([{"n": 1, "depth": 0}]), encoding="utf-8")
        (Path(folder) / "transitions.json").write_text("[]", encoding="utf-8")
        return crawler_module._Done({"report": report, "run_state": None})


crawler_module = None


def time_site_run(crawler, pages, out):
    global crawler_module
    crawler_module = crawler
    StandInPool.pages = pages
    import crawl_patch
    crawl_patch.object(crawler, "PagePool", StandInPool).start()
    config = {"app": "bench", "start_url": f"{HOST}/p/0.html", "allowed_domains": ["127.0.0.1"],
              "pacing": {"enabled": False},
              "site": {"max_pages": pages, "max_pages_per_template": pages * 10, "use_sitemap": False,
                       "follow_flows": False, "compare_flows": False, "scan_popups": False, "retry_failed": False}}
    started = time.perf_counter()
    entries = crawler.crawl_site(config, out)
    return time.perf_counter() - started, entries


def time_saves(crawler, out, entries):
    crawler.write_page_summary(out)
    crawled = [e for e in entries if e.get("folder")][:SAVES]
    started = time.perf_counter()
    for entry in crawled:
        crawler._merge_entries(out, [dict(entry, updated_by="bench")])
    if hasattr(crawler, "flush_summaries"):        # saves left waiting (ARC-19) are written: counted in the time
        crawler.flush_summaries(out)
    return time.perf_counter() - started


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--pages", type=int, default=2000)
    parser.add_argument("--src", default=str(Path(__file__).resolve().parents[1] / "src"))
    args = parser.parse_args(argv)
    crawler = load_crawler(Path(args.src))
    tmp = Path(tempfile.mkdtemp(prefix="crawl_scale_"))
    try:
        types_s = time_page_types(crawler, args.pages)
        site_s, entries = time_site_run(crawler, args.pages, tmp / "out")
        crawled = sum(1 for e in entries if e.get("status") == "crawled")
        saves_s = time_saves(crawler, tmp / "out", entries)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    result = {"pages": args.pages, "pages_crawled": crawled, "page_types_s": round(types_s, 2),
              "site_run_s": round(site_s, 2), f"{SAVES}_saves_s": round(saves_s, 2), "src": args.src}
    print(json.dumps(result))
    return result


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    main()
