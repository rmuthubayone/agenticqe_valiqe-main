"""
API: the platform object and its JSON endpoints (design/DESIGN.md §7).

Platform (qeip/platform.py) wires the store, job runner, configuration and readers together; register_routes()
exposes them under /api/. Every configuration write and every job start / cancel is audited.

The handlers live by subject in qeip/routes/ (ARC-09): jobs (the context, jobs), builds (builds, runs and
results), frameworks, access (sign-in, users, the guard, projects, notifications), admin (agents, models,
settings, audit, exports), applications (applications, the application map, elements, crawl health and
configuration), scenarios (the Automation Scenario Builder), sap (SAP spy and recordings), testcases (test cases,
test data, supervisor fixes, concrete steps), scans (page scans, the recorder) and insights (KPIs, Command
Center, flakiness, telemetry, reports). This module assembles them, in the order the routes have
always been registered (the first route a path matches answers it), and keeps every name other modules and
tests import from it (Platform, register_routes, ApiError, ollama_status - tests patch it here - and the
request helpers).

Usage:
    platform = Platform(paths)
    router = Router(); register_routes(router, platform)
"""

from qeip import at_server, result_links
from qeip.platform import Platform                                     # noqa: F401  (re-exported)
from qeip.readiness import ollama_status                               # noqa: F401  (looked up here: routes/admin.py)
from qeip.routes import (access, admin, applications, backups, builds, ci, frameworks, insights, jobs, local, sap, scans, scenarios,
                         testcases)
from qeip.routes.common import (JOB_KINDS, LOG_CHUNK, RouteKit, _Body, _LiveHeaders, _errors,  # noqa: F401
                                _int_arg, _job_or_404, _platform_admin)
from qeip.web import ApiError, Response, image_response                # noqa: F401  (re-exported)

# The sections, in the order their routes were always registered.
SECTIONS = (
    jobs.register_context,
    jobs.register_jobs,
    builds.register,
    frameworks.register,
    access.register_sign_in,
    access.register_projects,
    access.register_notifications,
    admin.register_agents,
    applications.register_applications,
    admin.register_models,
    admin.register_settings,
    scenarios.register_bridge,
    scenarios.register_keyword_usage,
    sap.register_spy,
    sap.register_recordings,
    admin.register_audit,
    admin.register_export,
    applications.register_portfolio,
    testcases.register_editor,
    testcases.register_test_data,
    applications.register_elements,
    testcases.register_supervisor,
    testcases.register_concrete,
    scans.register,
    insights.register_insights,
    insights.register_command_center,
    insights.register_execution,
    applications.register_discovery,
    ci.register,                       # CI pipelines: access tokens, run-and-wait, JUnit (GAP-16)
    local.register,                    # a tester's local program: deliveries, results (DEC-41)
    backups.register,                  # backup and restore, project export and import (GAP-20)
    result_links.register,             # a run's result pages, opened through their folder's link (NEW-188)
)


def register_routes(router, p):
    # the routes that open a window on the server's screen work only for a person at the server (ARC-05);
    # GET /api/where tells the screens beforehand
    at_server.install(router, p)
    k = RouteKit(router, p)
    for section in SECTIONS:
        section(k)
    at_server.register_where(router, p)
    # the edition (ARC-26): which one this is, and only its routes (the others' modules are off)
    from qeip import editions
    router.add("GET", "/api/edition", lambda req: editions.public(p.edition))
    editions.keep_routes(router, p.edition)
