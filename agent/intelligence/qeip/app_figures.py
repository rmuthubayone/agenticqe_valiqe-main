"""
The one calculation of an application's pages, pass rate and coverage (PF-C, PF-B). The Application portfolio, the
Application KPIs and the Reports all read it, so the same data gives the same numbers on every screen.

    pages, states   the pages and states of the application's current crawl (the one the map shows), crawled pages
                    only; a page or state of an older crawl is never counted (PF-B)
    coverage        current-crawl states on a test's route / all current-crawl states; a route state that is not in
                    the current crawl is left out and reported: "routes point to an older crawl - rebuild"
    pass rate       "tests passed n of m": each test's latest run from the shared run history (run_history.py); the
                    step rate (PASS steps / executed steps) is shown beside it, never instead of it

Usage:
    pass_figures(latest, leave_out=())          # latest = {test: run row}, from AppData.latest_runs or the history
    page_counts(app_data, src)                  # crawled pages, their states, pages that failed
    crawl_figures(app_data, app)                # pages, states, covered rows, coverage, older-crawl routes
"""

from qeip import run_history
from qeip.app_data import cached_json

EXECUTED = ("PASS", "FAIL", "WARN")
OLDER_CRAWL = "routes point to an older crawl - rebuild"
# which runs the figure counts, said beside it on every screen: Reports judges live runs, the others show both
LIVE_RUNS = "latest live runs"
LIVE_AND_DRY_RUNS = "latest live and dry runs"


def pct(part, whole):
    return round(100.0 * part / whole, 1) if whole else None


def pass_figures(latest, leave_out=()):
    """Tests passed (n of m), the step rate and the steps never reached, of the latest runs given (a dict of run rows
    with "result" and "step_counts"); the tests named in leave_out (quarantine) are not counted."""
    rows = [r for t, r in sorted(latest.items()) if t not in leave_out]
    steps, pass_rows = {}, []
    for r in rows:
        counts = r.get("step_counts") or {}
        for k, n in counts.items():
            steps[k] = steps.get(k, 0) + n
        skipped = counts.get("NOT_RUN", 0) + counts.get("NOT RUN", 0)
        pass_rows.append({"test": r["test"], "result": r["result"], "mode": r.get("mode"), "at": r.get("at"),
                          "kind": r.get("kind"), "passed": counts.get("PASS", 0),
                          "executed": sum(n for k, n in counts.items() if k in EXECUTED),
                          "not_run": skipped, "stopped_early": skipped > 0})
    executed = sum(n for k, n in steps.items() if k in EXECUTED)
    n_passed, n_run = run_history.tests_passed(pass_rows)
    return {"tests_passed": n_passed, "tests_run": n_run, "tests_pass_rate": pct(n_passed, n_run),
            "pass_rate": pct(steps.get("PASS", 0), executed), "executed_steps": executed, "steps": steps,
            "not_run_steps": steps.get("NOT_RUN", 0) + steps.get("NOT RUN", 0),
            "stopped_early": sum(1 for r in pass_rows if r["stopped_early"]), "pass_rows": pass_rows}


def page_counts(app_data, src):
    """The one count of a crawl's pages and states: the crawled pages and their states, and apart the pages that
    failed to load. The map, the portfolio, the KPIs and the applications list all read it. -> (crawled entries, counts)
    NEW-200: a test run's snapshot (a captured-<test>-<step> page folder) is no crawled page: counted apart
    ("snapshots"), never in the pages or states."""
    entries = app_data.page_entries(src)
    snapshots = snapshot_folders(app_data, src, entries)
    crawled = [dict(e) for e in entries if e.get("status") == "crawled" and e.get("folder") not in snapshots]
    for e in crawled:
        if e.get("states") is None:     # a site.json entry without counts: the page's own report
            e["states"] = (cached_json(src["folder"] / str(e.get("folder")) / "crawl_report.json") or {}).get("states")
    return crawled, {"pages": len(crawled), "states": sum(e.get("states") or 0 for e in crawled),
                     "failed": sum(1 for e in entries if e.get("status") != "crawled"),
                     "snapshots": len(snapshots)}


def snapshot_folders(app_data, src, entries=None):
    """The page folders of a crawl that are test runs' snapshots (AppData._snapshot), not pages the crawl reached."""
    summary = app_data._page_summary(src)
    return {e.get("folder") for e in (app_data.page_entries(src) if entries is None else entries)
            if app_data._snapshot(e, summary.get(e.get("folder")))}


def crawl_figures(app_data, app):
    """Pages, states and coverage against the application's current crawl; no crawl: every figure None."""
    try:
        src = app_data.source(app)
    except KeyError:
        src = None
    out = {"src": src, "crawled": [], "pages": None, "states": None, "failed": None, "covered_states": 0, "coverage": None,
           "covered_rows": [], "older_crawl": {"tests": [], "note": None}}
    if not src:
        return out
    crawled, counts = page_counts(app_data, src)
    covered, carried = app_data.covered_with_carried(app)
    in_crawl = {e.get("folder") for e in crawled}
    snapshots = snapshot_folders(app_data, src)
    rows = []
    for folder, by_state in sorted(covered.items()):
        for n, ts in sorted(by_state.items()):
            rows.append({"page": folder, "state": n, "tests": sorted(ts), "in_crawl": folder in in_crawl})
            if folder in snapshots:         # NEW-200: a state of a test run's snapshot: no crawled state, no older crawl
                rows[-1]["snapshot"] = True
            if (folder, n) in carried:      # KPI-C: a page a re-crawl renamed, found again by its state_id
                rows[-1]["carried_from"] = carried[(folder, n)]
    states = counts["states"]
    covered_n = sum(1 for r in rows if r["in_crawl"])
    older = sorted({t for r in rows if not r["in_crawl"] and not r.get("snapshot") for t in r["tests"]})
    out.update(crawled=crawled, pages=counts["pages"], states=states, failed=counts["failed"], covered_states=covered_n,
               coverage=pct(covered_n, states), covered_rows=rows,
               older_crawl={"tests": older, "note": OLDER_CRAWL if older else None})
    return out
