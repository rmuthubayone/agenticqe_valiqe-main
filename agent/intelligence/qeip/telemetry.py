"""
Execution telemetry (4.6.5): how test execution develops over time, from
the run jobs in the ledger (run_history.py). Nothing is sampled or guessed:
every number lists the runs behind it.

    days        per day: run jobs, tests run, tests passed (test pass rate),
                step pass rate (PASS / executed steps: PASS, FAIL, WARN),
                failures, average test time, run job time
    tests       per test: runs, pass rate, average / last time and its
                change against the test's earlier runs, the result strip
    pages       failed steps per crawled page (step page) and page type
    flows       failed steps per flow (journeys of the crawl config and the
                recordings, insights.py): a page of the flow failed
    causes      failed steps per triage category (triage_rules.json)
    steps       the steps that fail most often (test + step)

Filters: application (its tests), period in days, mode (live / dry / both).

Usage:
    Telemetry(app_data, history, insights).trends(app="shop", days=30, mode="live")
"""

import re
import time
from collections import Counter, defaultdict

from qeip.app_data import FAILED_RESULTS, cached_json
from qeip.crawl_graphs import url_key
from qeip.partial_run import is_not_ran
from qeip.run_history import step_keys

DAY = 86400
EXECUTED = ("PASS", "FAIL", "WARN")


def _slug(text, fallback="page"):
    """The crawler's slug (crawler._slug): a page's label is <slug of the config's app>_<slug of the page name>."""
    return re.sub(r"[^\w-]+", "-", str(text or "")).strip("-").lower()[:60] or fallback


def _pct(a, b):
    return round(100.0 * a / b, 1) if b else None


def _url_keys(url):
    """A URL's identities, most precise first: host, path and fragment when it has one (a hash-route page), then the
    crawl graph's host and path."""
    key = url_key(url)
    fragment = str(url or "").partition("#")[2].rstrip("/")
    return [key + (fragment,), key] if fragment else [key]


class Telemetry:
    def __init__(self, app_data, history, insights):
        self.app_data, self.history, self.insights = app_data, history, insights

    def _page_types(self, app):
        """{page folder or label: page type} of the application's current crawl (a step names its page by label)."""
        try:
            src = self.app_data.source(app)
        except KeyError:
            src = None
        if not src:
            return {}
        out = {}
        try:
            prefix = _slug(self.app_data.apps.raw_config(app).get("app"), "app")
        except (KeyError, ValueError):
            prefix = _slug(app, "app")
        for e in self.app_data.page_entries(src):
            if e.get("folder"):
                kind = e.get("page_type") or (cached_json(src["folder"] / e["folder"] / "crawl_report.json") or {}).get("page_type")
                out[e["folder"]] = kind
                out[f"{prefix}_{_slug(e.get('name') or e['folder'])}"] = kind
                out[f"{prefix}_{_slug(e['folder'])}"] = kind
        return out

    def _url_types(self, app):
        """{url identity: page type} of the application's current crawl: a step's URL is matched to the crawl's
        pages by the identity the crawl graph uses (host and path), not by a second naming rule (TEL-C)."""
        try:
            src = self.app_data.source(app)
        except KeyError:
            src = None
        out, kinds = {}, defaultdict(set)
        for e in (self.app_data.page_entries(src) if src else []):
            kind = e.get("page_type")
            if not kind and e.get("folder"):
                kind = (cached_json(src["folder"] / e["folder"] / "crawl_report.json") or {}).get("page_type")
            for url in [e.get("url")] + list(e.get("urls") or []):
                if url and kind:
                    for key in _url_keys(url):
                        out.setdefault(key, kind)
                        kinds[key].add(kind)
        # a host and path shared by pages of different types (a hash-route site) names none of them
        return {key: kind for key, kind in out.items() if len(kinds[key]) == 1}

    def _flows_of(self, app):
        """{page folder or label: [flow names]}."""
        out = defaultdict(list)
        try:
            k = self.insights._flows(app, self.app_data.source(app), {})
        except Exception:      # no crawl or config: no flows
            return out
        try:
            prefix = _slug(self.app_data.apps.raw_config(app).get("app"), "app")
        except (KeyError, ValueError):
            prefix = _slug(app, "app")
        for f in k:
            for p in f["pages"]:
                out[p["folder"]].append(f["flow"])
                out[f"{prefix}_{_slug(p['folder'])}"].append(f["flow"])
        return out

    def trends(self, app=None, days=30, mode="live"):
        runs = self.history.runs(days=days or None, mode=mode or None, app=app)
        jobs = {}
        for r in runs:
            jobs.setdefault(r["job"], r)

        # ---------------- per day ----------------
        day_rows = {}
        for r in runs:
            key = time.strftime("%Y-%m-%d", time.localtime(r["at"]))
            d = day_rows.setdefault(key, {"day": key, "jobs": set(), "tests": 0, "passed": 0, "failed": 0,
                                          "steps": Counter(), "seconds": [], "job_seconds": {}})
            d["jobs"].add(r["job"])
            d["tests"] += 1
            d["passed"] += 1 if r["result"] == "PASS" else 0
            d["failed"] += 1 if r["result"] in FAILED_RESULTS else 0
            d["steps"].update(r["step_counts"])
            if r["seconds"]:
                d["seconds"].append(r["seconds"])
            if r["started"]:
                d["job_seconds"][r["job"]] = r["at"] - r["started"]
        days_out = []
        for key in sorted(day_rows):
            d = day_rows[key]
            executed = sum(d["steps"].get(k, 0) for k in EXECUTED)
            days_out.append({"day": key, "jobs": len(d["jobs"]), "tests": d["tests"], "passed": d["passed"],
                             "failed": d["failed"], "pass_rate": _pct(d["passed"], d["tests"]),
                             "step_pass_rate": _pct(d["steps"].get("PASS", 0), executed),
                             "avg_test_s": round(sum(d["seconds"]) / len(d["seconds"]), 1) if d["seconds"] else None,
                             "avg_job_s": round(sum(d["job_seconds"].values()) / len(d["job_seconds"]), 1)
                             if d["job_seconds"] else None})

        # ---------------- per test ----------------
        per = defaultdict(list)
        for r in runs:
            per[r["test"]].append(r)
        test_rows = []
        for test, rs in per.items():
            secs = [r["seconds"] for r in rs if r["seconds"]]
            earlier = secs[:-1]
            last = secs[-1] if secs else None
            avg_earlier = sum(earlier) / len(earlier) if earlier else None
            test_rows.append({
                "test": test, "runs": len(rs), "passed": sum(1 for r in rs if r["result"] == "PASS"),
                "pass_rate": _pct(sum(1 for r in rs if r["result"] == "PASS"), len(rs)),
                "avg_s": round(sum(secs) / len(secs), 1) if secs else None, "last_s": last,
                "slower_pct": round(100.0 * (last - avg_earlier) / avg_earlier, 1) if last and avg_earlier else None,
                "last": rs[-1]["result"], "last_at": rs[-1]["at"],
                "strip": [{"job": r["job"], "at": r["at"], "result": r["result"], "seconds": r["seconds"]} for r in rs[-20:]]})
        test_rows.sort(key=lambda t: (t["pass_rate"] if t["pass_rate"] is not None else 101, t["test"]))

        # ---------------- failures by page, flow, cause, step ----------------
        failures = self.history.failures(jobs.keys())
        keep = {(r["job"], r["test"]) for r in runs}
        failures = [f for f in failures if (f["job"], f["test"]) in keep]
        types, flows, url_types = {}, defaultdict(list), {}
        for a in ([app] if app else sorted({r["app"] for r in runs if r["app"]})):
            types.update(self._page_types(a))
            url_types.update(self._url_types(a))
            for k, v in self._flows_of(a).items():
                flows[k] += v
        pages, page_types, flow_rows, causes, steps = {}, {}, {}, {}, {}

        def bump(table, key, f, **extra):
            row = table.setdefault(key, {"key": key, "failures": 0, "not_ran": 0, "tests": set(), "jobs": set(),
                                         **extra})
            # a step the build never produced (or that did not run) is no failure of the test's own: counted apart
            row["not_ran" if is_not_ran(f.get("result")) else "failures"] += 1
            row["tests"].add(f["test"])
            row["jobs"].add(f["job"])
            return row

        for f, skey in zip(failures, step_keys(failures)):
            page = f.get("page") or "(no page)"
            # the step's own URL first (found in the current crawl), then the page's label
            kind = next((url_types[k] for k in _url_keys(f["url"]) if k in url_types), None) if f.get("url") else None
            kind = kind or types.get(page)
            bump(pages, page, f, page_type=kind)
            bump(page_types, kind or "(unknown type)", f)
            for flow in sorted(set(flows.get(page, []))):
                bump(flow_rows, flow, f)
            bump(causes, f.get("category") or "Unclassified", f)
            # keyed by the step's text, not its number (TEL-A); the newest failure gives the message, page and time
            at = jobs.get(f["job"], {}).get("at") or 0
            row = bump(steps, f"{f['test']} · {skey or 'step ?'}", f, test=f["test"], at=0)
            if at >= row["at"]:
                row.update(step=f["step"], step_text=f.get("step_text"), result=f.get("result"), at=at,
                           message=(f.get("message") or "")[:200], page=f.get("page"))

        def done(table):
            rows = sorted(table.values(), key=lambda r: (-(r["failures"] + r["not_ran"]), r["key"]))
            for r in rows:
                r["tests"], r["jobs"] = sorted(r["tests"]), len(r["jobs"])
            return rows

        executed = Counter()
        for r in runs:
            executed.update(r["step_counts"])
        n_exec = sum(executed.get(k, 0) for k in EXECUTED)
        secs = [r["seconds"] for r in runs if r["seconds"]]
        return {
            "app": app, "days": days, "mode": mode,
            "totals": {"jobs": len(jobs), "tests": len(runs), "passed": sum(1 for r in runs if r["result"] == "PASS"),
                       "pass_rate": _pct(sum(1 for r in runs if r["result"] == "PASS"), len(runs)),
                       "step_pass_rate": _pct(executed.get("PASS", 0), n_exec), "failed_steps": sum(1 for f in failures if not is_not_ran(f.get("result"))),
                       "not_ran_steps": sum(1 for f in failures if is_not_ran(f.get("result"))),
                       "avg_test_s": round(sum(secs) / len(secs), 1) if secs else None,
                       "first": runs[0]["at"] if runs else None, "last": runs[-1]["at"] if runs else None},
            "days_rows": days_out, "tests": test_rows, "pages": done(pages), "page_types": done(page_types),
            "flows": done(flow_rows), "causes": done(causes), "steps": done(steps)[:25],
        }
