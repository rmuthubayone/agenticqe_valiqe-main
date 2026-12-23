"""
Routes: the Automation Scenario Builder - the Scenario Builder's bridge (/api/e2e: scenarios, their data, runs) and
keyword usage.

api.register_routes calls each register_<section>(k) in order. k: routes.common.RouteKit.
"""

from qeip.web import Response


def register_bridge(k):
    """Automation Scenario Builder across frameworks (the E2E builder, e2e_bridge.py)."""
    router, p = k.router, k.p
    p.e2e.register(router)


def register_keyword_usage(k):
    """Keyword usage identifier (4.9.9): the framework's tests and, when asked, the project's scenarios."""
    add, p = k.add, k.p

    def kw_usage(req):
        return p.keyword_usage.usage(include_scenarios=req.arg("scenarios") == "1")

    def kw_usage_csv(req):
        data = p.keyword_usage.csv(include_scenarios=req.arg("scenarios") == "1")
        return Response(data, content_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="keyword usage.csv"'})

    add("GET", "/api/keyword-usage", kw_usage)
    add("GET", "/api/keyword-usage.csv", kw_usage_csv)
