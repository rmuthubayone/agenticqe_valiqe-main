"""
Tools over the application map (FEA-03, FEA-04, FEA-05): the tests that cover a page, the shortest path of links
between two pages, and what changed between two crawls of an application. Read-only; they use AppData's readers
(a crawl's page_summary.json, the tests' latest build routes) and write nothing.

Usage:
    tools = MapTools(app_data, scenarios=lambda: [{"name", "calls": [(folder, keyword)]}])
    tools.page_tests("shop", None, "cart")      # {"tests": [...], "scenarios": [...]}
    tools.path("shop", None, "home", "cart")    # {"found": True, "hops": [{"from", "to", "action"}]}
    tools.compare("shop", "shop_old", "shop")   # {"added": [...], "removed": [...], "changed": [...]}
"""

from collections import deque

from qeip.app_data import cached_json
from qeip.keyword_catalog import norm
from qeip.links import hash_link


def _title(folder):
    states = cached_json(folder / "states.json")
    first = next((s for s in states if isinstance(s, dict)), {}) if isinstance(states, list) else {}
    return first.get("title") or ""


class MapTools:
    def __init__(self, app_data, scenarios=None):
        self.data = app_data
        self.scenarios = scenarios

    # ---------------- FEA-03: the tests that cover a page ----------------

    def page_tests(self, app, source_id, folder):
        """The tests (and scenarios) whose steps act on the page: the pages on each test's latest build route
        (its run_report.json step_states), and the test whose run captured the page. A scenario counts when one of
        its keyword steps calls a keyword named like a test that covers the page."""
        src = self.data.source(app, source_id)
        if src is None:
            raise KeyError(app)
        summary = self.data._page_summary(src)
        if folder not in summary and folder not in self.data._names_of(src):
            raise KeyError(folder)
        tests = {}
        for test in self.data.tests_by_app().get(app, []):
            report = cached_json(self.data.paths.generated / test / "run_report.json")
            if not isinstance(report, dict):
                continue
            # the page by the state's state_id when a re-crawl renamed it (AppData.resolved_route)
            steps = [s for s in self.data.resolved_route(app, dict(report, crawl_route=None)) if s["page"] == folder]
            if steps:
                described = self._descriptions(test)
                tests[test] = {"test": test, "steps": [
                    {"step": s.get("step"), "state": s.get("n"), "description": described.get(str(s.get("step")))}
                    for s in steps]}
        captured = (summary.get(folder) or {}).get("captured") or {}
        if captured.get("test") and captured["test"] in self.data.tests_by_app().get(app, []):
            row = tests.setdefault(captured["test"], {"test": captured["test"], "steps": []})
            row["captured_at_step"] = captured.get("step")
        rows = sorted(tests.values(), key=lambda r: r["test"].lower())
        for row in rows:
            row["href"] = hash_link("exec", "results", row["test"])
        return {"app": app, "page": folder, "tests": rows, "scenarios": self._scenarios_of({r["test"] for r in rows})}

    def _descriptions(self, test):
        folder = self.data.paths.generated / test
        data = cached_json(folder / "test_case.checks.json") or cached_json(folder / "test_case.data.json") or {}
        return {str(s.get("label") or s.get("step")): s.get("description")
                for s in data.get("steps") or [] if isinstance(s, dict)}

    def _scenarios_of(self, tests):
        if not tests or self.scenarios is None:
            return []
        wanted = {norm(t): t for t in tests}
        out = []
        try:
            found = self.scenarios()
        except Exception:                      # the Scenario Builder not set up: no scenarios to list
            return []
        for sc in found:
            via = sorted({wanted[norm(name)] for _, name in sc.get("calls") or [] if norm(name) in wanted})
            if via:
                out.append({"name": sc["name"], "via": via, "href": hash_link("asb", "scenario", sc["name"])})
        return sorted(out, key=lambda r: r["name"].lower())

    # ---------------- FEA-04: the path between two pages ----------------

    def path(self, app, source_id, start, goal):
        """The fewest hops of links from one page to another (breadth first over the crawl's links). The links of
        every page are tried; a route that avoids the header and footer links is preferred (they make every page one
        hop from every other), and a route through them is the fallback."""
        src = self.data.source(app, source_id)
        if src is None:
            raise KeyError(app)
        summary = self.data._page_summary(src)
        names = self.data._names_of(src)
        entries = {e.get("folder"): e for e in self.data.page_entries(src) if e.get("folder")}
        for page in (start, goal):
            if page not in summary and page not in entries:
                raise KeyError(page)
        out = self.data._links_out(summary)
        site = self.data._site_wide(summary)
        route = self._bfs(out, start, goal, site) or self._bfs(out, start, goal, set())
        if route is None:
            return {"app": app, "from": start, "to": goal, "found": False, "hops": []}
        hops = []
        for a, b in zip(route, route[1:]):
            url = (entries.get(b) or {}).get("url") or ""
            how = "a link found in a test run" if (a, b) in self.data._run_links(summary) \
                else "the header or footer link" if b in site else "the link"
            hops.append({"from": a, "from_name": names.get(a, a), "to": b, "to_name": names.get(b, b), "url": url,
                         "action": f"On {names.get(a, a)}, follow {how} to {names.get(b, b)}"})
        return {"app": app, "from": start, "to": goal, "found": True, "hops": hops, "length": len(hops)}

    @staticmethod
    def _bfs(out, start, goal, skip):
        if start == goal:
            return [start]
        seen, queue = {start: None}, deque([start])
        while queue:
            here = queue.popleft()
            for nxt in sorted(out.get(here) or []):
                if nxt in seen or (nxt in skip and nxt != goal):
                    continue
                seen[nxt] = here
                if nxt == goal:
                    route = [nxt]
                    while seen[route[-1]] is not None:
                        route.append(seen[route[-1]])
                    return route[::-1]
                queue.append(nxt)
        return None

    # ---------------- FEA-05: two crawls compared ----------------

    def _snapshot(self, src):
        """{page key: {name, url, title, states, actions, links}} of a crawl. A page is the same page in both crawls
        by its address (path), else by its folder."""
        summary = self.data._page_summary(src)
        names = self.data._names_of(src)
        rows = {}
        for e in self.data.page_entries(src):
            folder = e.get("folder") or e.get("name")
            mine = summary.get(folder) or {}
            url = e.get("url") or ""
            key = url.split("#", 1)[0].rstrip("/") or folder
            rows[key] = {"key": key, "folder": folder, "name": names.get(folder) or e.get("display_name") or folder, "url": url,
                         "title": _title(src["folder"] / folder), "states": e.get("states") or 0,
                         "actions": sum((mine.get("actions") or {}).values()), "links": mine.get("links") or 0}
        return rows

    def compare(self, app, source_a, source_b):
        """What changed from crawl a (before) to crawl b (after): pages added, removed, and changed (title, states,
        actions or links). Each row: {kind, name, url, what: [{field, before, after}]}."""
        a, b = self.data.source(app, source_a), self.data.source(app, source_b)
        if a is None or b is None:
            raise KeyError(app)
        before, after = self._snapshot(a), self._snapshot(b)
        rows = []
        for key, page in after.items():
            if key not in before:
                rows.append({"kind": "added", "name": page["name"], "url": page["url"], "folder": page["folder"], "what": []})
        for key, page in before.items():
            if key not in after:
                rows.append({"kind": "removed", "name": page["name"], "url": page["url"], "folder": page["folder"], "what": []})
            else:
                now = after[key]
                what = [{"field": f, "before": page[f], "after": now[f]}
                        for f in ("title", "states", "actions", "links") if page[f] != now[f]]
                if what:
                    rows.append({"kind": "changed", "name": now["name"], "url": now["url"], "folder": now["folder"], "what": what})
        rows.sort(key=lambda r: (("added", "removed", "changed").index(r["kind"]), r["name"].lower()))
        counts = {k: sum(1 for r in rows if r["kind"] == k) for k in ("added", "removed", "changed")}
        return {"app": app, "before": a["id"], "after": b["id"], "counts": counts, "rows": rows,
                "same": len(before) - counts["removed"] - counts["changed"]}
