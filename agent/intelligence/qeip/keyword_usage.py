"""
Keyword usage identifier (4.9.9): which keywords each test case uses, and
which test cases use each keyword - directly (a line of the test, or its
suite's setup / teardown) or through other keywords (the test calls A, A
calls B: B is used "through A").

Test cases are the framework's tests (keyword catalog test_flows and
suites) and, when asked, the Scenario Builder's scenarios of the request's
project: the keywords their keyword steps call in this framework (by name).
scenarios() gives them: [{"name", "calls": [(framework folder, keyword)]}]
(the bridge's keyword_steps).

Usage:
    KeywordUsage(keyword_catalog, e2e.keyword_steps).usage(include_scenarios=True)
    KeywordUsage(...).csv(include_scenarios=True)   # one row per (test case, keyword)
"""

from pathlib import Path

from qeip.keyword_catalog import norm

SETUP_LABEL = {"SuiteSetup": "suite setup", "SuiteTeardown": "suite teardown",
               "TestSetup": "test setup", "TestTeardown": "test teardown"}


class KeywordUsage:
    def __init__(self, catalog, scenarios=None):
        self.catalog, self.scenarios = catalog, scenarios

    @staticmethod
    def _reach(start_ids, keywords):
        """{keyword id: {"how": direct | through, "via": caller name, "depth": n}} from the keywords a test calls."""
        found, queue = {}, []
        for kid, how in start_ids:
            if kid in keywords and kid not in found:
                found[kid] = {"how": how, "via": None, "depth": 0}
                queue.append(kid)
        while queue:
            kid = queue.pop(0)
            for call in keywords[kid]["calls"]:
                target = call.get("resolved")
                if target and target in keywords and target not in found:
                    found[target] = {"how": "through", "via": keywords[kid]["name"], "via_id": kid,
                                     "depth": found[kid]["depth"] + 1}
                    queue.append(target)
        return found

    def usage(self, include_scenarios=False):
        cat = self.catalog.catalog()
        keywords = {k["id"]: k for f in cat["files"] for k in f["keywords"]}
        suites = {s["file"]: s for s in cat.get("suites") or []}
        cases = []
        for flow in cat.get("test_flows") or []:
            starts = [(s["id"], "direct") for s in flow["steps"]]
            for where, call in (suites.get(flow["file"], {}).get("calls") or {}).items():
                if call.get("id"):
                    starts.append((call["id"], SETUP_LABEL.get(where, where)))
            cases.append({"kind": "test", "file": flow["file"], "name": flow["test"], "line": flow["line"],
                          "app": next((s["app"] for s in [suites.get(flow["file"], {})] if s), None),
                          "reach": self._reach(starts, keywords)})
        if include_scenarios and self.scenarios is not None:
            root = Path(self.catalog.paths.framework).resolve()
            by_name = {}
            for kid, kw in keywords.items():
                if kw["kind"] != "test":
                    by_name.setdefault(norm(kw["name"]), kid)
            for sc in self.scenarios():
                starts = [(by_name[norm(name)], "direct") for folder, name in sc["calls"]
                          if Path(folder).resolve() == root and norm(name) in by_name]
                cases.append({"kind": "scenario", "id": sc["name"], "name": sc["name"], "file": None, "line": None,
                              "app": None, "reach": self._reach(starts, keywords)})

        by_keyword = {kid: [] for kid in keywords}
        out_cases = []
        for case in cases:
            label = {k: case[k] for k in ("kind", "name", "file", "line", "app") if case.get(k) is not None}
            if case["kind"] == "scenario":
                label["id"] = case["id"]
            used = []
            for kid, r in sorted(case["reach"].items(), key=lambda kv: (kv[1]["depth"], keywords[kv[0]]["name"].lower())):
                kw = keywords[kid]
                used.append({"id": kid, "name": kw["name"], "file": kw["file"], "app": kw["app"], "kind": kw["kind"],
                             "how": r["how"], "via": r["via"], "depth": r["depth"]})
                by_keyword[kid].append(dict(label, how=r["how"], via=r["via"], depth=r["depth"]))
            out_cases.append(dict(label, keywords=used, direct=sum(1 for u in used if u["depth"] == 0),
                                  through=sum(1 for u in used if u["depth"] > 0)))
        out_keywords = []
        for f in cat["files"]:
            for k in f["keywords"]:
                uses = by_keyword[k["id"]]
                out_keywords.append({"id": k["id"], "name": k["name"], "file": k["file"], "file_name": k["file_name"],
                                     "app": k["app"], "kind": k["kind"], "uses": uses,
                                     "tests": sum(1 for u in uses if u["kind"] == "test"),
                                     "scenarios": sum(1 for u in uses if u["kind"] == "scenario"),
                                     "direct": sum(1 for u in uses if u["depth"] == 0)})
        return {"keywords": out_keywords, "cases": out_cases, "apps": cat["apps"], "kinds": cat["kinds"],
                "counts": {"keywords": len(out_keywords), "tests": sum(1 for c in out_cases if c["kind"] == "test"),
                           "scenarios": sum(1 for c in out_cases if c["kind"] == "scenario"),
                           "unused": sum(1 for k in out_keywords if not k["uses"])}}

    def csv(self, include_scenarios=False):
        from qeip import csv_out              # the platform's one CSV writer (formula-safe cells)
        u = self.usage(include_scenarios)
        rows = [[case["name"], case["kind"], case.get("file") or "", k["name"], k["file"], k["app"] or "", k["how"],
                 k["via"] or ""] for case in u["cases"] for k in case["keywords"]]
        rows += [["", "", "", k["name"], k["file"], k["app"] or "", "not used", ""] for k in u["keywords"] if not k["uses"]]
        return csv_out.csv_bytes(rows, header=["Test case", "Type", "Test file", "Keyword", "Keyword file",
                                               "Application", "How", "Through"])
