"""
Permissions: what each functionality of the portal needs, and the ready-made roles.

A role (roles.py) is a named set of the project permissions below; a person
holds one role per project (projects.py). Platform administrators (a flag on
the user, auth.py) may do everything, in every project, and are the only ones
who reach the platform screens (users, roles, projects, frameworks, agents,
models, settings, storage, audit).

Every API route needs a rule here (default deny: a route without one is
refused, and tests/test_permissions.py fails). A rule names one of:
    open       anyone, signed in or not (signing in, the server status)
    signed     any signed-in person, also one without a project (own account)
    member     any member of the request's project
    platform   platform administrators only
    job        the run permission of the job's kind (cancel / stop a job)
    <perm>     a project permission, e.g. "asb.scenario"

Rules match the route pattern as registered (web.Router), first match wins.
Methods: "R" = GET / HEAD, "W" = POST / PUT / DELETE, "*" = both.

Usage:
    from qeip.permissions import rule_for, BUILTIN_ROLES, PERMISSIONS
    rule_for("POST", "/api/e2e/scenarios/{name}/run")      # "asb.run"
"""

from fnmatch import fnmatchcase


# ============================================================
# Catalog
# ============================================================

AREAS = [
    ("cc", "Command Center"),
    ("disc", "Application Discovery"),
    ("build", "Automation Build"),
    ("asb", "Automation Scenario Builder"),
    ("exec", "Execution"),
    ("ins", "Insights"),
    ("project", "Project"),
]

PERMISSIONS = [
    {"id": "cc.view", "area": "cc", "label": "View the Command Center"},
    {"id": "cc.alerts", "area": "cc", "label": "Acknowledge alerts"},
    {"id": "disc.view", "area": "disc", "label": "View crawls, the application map, elements and recordings"},
    {"id": "disc.crawl", "area": "disc", "label": "Start crawls, re-crawls, health checks and application sign-ins"},
    {"id": "disc.config", "area": "disc", "label": "Edit crawl configuration and the application map"},
    {"id": "disc.record", "area": "disc", "label": "Record and scan pages"},
    {"id": "disc.sap", "area": "disc", "label": "SAP automation (spy, recordings)"},
    {"id": "build.view", "area": "build", "label": "View test cases, test data, builds and assets"},
    {"id": "build.cases", "area": "build", "label": "Create and edit test cases"},
    {"id": "build.data", "area": "build", "label": "Edit test data"},
    {"id": "build.assets", "area": "build", "label": "Fix locators and assets"},
    {"id": "build.run", "area": "build", "label": "Start builds"},
    {"id": "asb.view", "area": "asb", "label": "View scenarios, runs, keywords and usage"},
    {"id": "asb.scenario", "area": "asb", "label": "Create and edit scenarios"},
    # owner 15 Dec: a role that builds scenarios but may not take them out, copy or delete them
    {"id": "asb.manage", "area": "asb", "label": "Export, copy and delete scenarios"},
    {"id": "asb.testdata", "area": "asb", "label": "Edit scenario test data"},
    {"id": "asb.fields", "area": "asb", "label": "Edit same fields"},
    {"id": "asb.run", "area": "asb", "label": "Run and stop scenarios"},
    {"id": "exec.view", "area": "exec", "label": "View run results, triage and readiness"},
    {"id": "exec.run", "area": "exec", "label": "Start runs and suite runs"},
    # SEC-58: what a job ran and wrote as it ran - its command, exit code, raw log and stage logs; without it the
    # job's page and API give its status, steps, results and a plain summary of what went wrong
    {"id": "exec.logs", "area": "exec", "label": "See job commands, exit codes and technical logs"},
    {"id": "exec.triage", "area": "exec", "label": "Triage failures"},
    {"id": "exec.quarantine", "area": "exec", "label": "Quarantine and release tests"},
    {"id": "exec.approve", "area": "exec", "label": "Approve runs on environments that need approval"},
    {"id": "ins.view", "area": "ins", "label": "View insights and reports"},
    {"id": "project.manage", "area": "project", "label": "Manage members and project settings"},
    {"id": "project.secrets", "area": "project", "label": "See and edit application sign-in identities"},
]
PERMISSION_IDS = [p["id"] for p in PERMISSIONS]

_VIEW = [p for p in PERMISSION_IDS if p.endswith(".view")]

BUILTIN_ROLES = {
    "project_admin": {"name": "Project admin", "permissions": list(PERMISSION_IDS),
                      "description": "Everything in the project, also its members, settings and sign-in identities"},
    "test_engineer": {"name": "Test engineer",
                      "permissions": [p for p in PERMISSION_IDS if not p.startswith("project.") and p != "exec.approve"],
                      "description": "Builds and keeps scenarios, scripts, test cases and test data, and runs them"},
    # owner 9 Dec: the Automation Scenario Builder only (its menu alone), and the logs of their scenario runs
    # owner 10 Dec: they also fill in the scenarios' test data (the values of a run)
    "executor": {"name": "Executor", "permissions": ["asb.view", "asb.run", "asb.testdata", "exec.logs"],
                 "description": "Runs existing scenarios of the Automation Scenario Builder, fills in their test data, "
                                "stops their runs and reads their results; no other menu, changes no scenario"},
    "viewer": {"name": "Viewer", "permissions": list(_VIEW),
               "description": "Reads everything in the project; changes and runs nothing"},
}

# Permissions added after custom roles were first saved (roles.py): a custom role saved before a permission existed
# (its "catalog" below the permission's) holds it when it holds any of the permissions that came with it until then,
# so nobody loses what they saw. catalog -> {permission: the permissions that implied it}.
CATALOG = 3
ADDED = {2: {"exec.logs": ("build.cases", "build.data", "build.assets", "disc.config", "disc.record",
                           "asb.scenario", "project.manage")},
         3: {"asb.manage": ("asb.scenario",)}}
# Of those, the ones taken out of a permission that covered them until then (not something new to see): an access
# token is offered such a one only when it holds the permission it was part of (access_tokens.could_add).
SPLIT = {"asb.manage"}

# Roles of the old sign-in (one role for the whole platform) -> role in the Default project.
OLD_ROLES = {"admin": "project_admin", "editor": "test_engineer", "viewer": "viewer"}

# Stopping or cancelling a job needs the permission that starts that kind of job.
JOB_PERMS = {"crawl": "disc.crawl", "sign-in": "disc.crawl", "health": "disc.crawl", "check": "disc.crawl",
             "scan": "disc.record", "record": "disc.record", "journey_try": "disc.record",
             "build": "build.run", "concrete": "build.cases", "api_cases": "build.cases",
             "api_build": "build.run", "learning": "build.run",
             "run": "exec.run", "suite": "exec.run",
             "e2e": "asb.run"}
JOB_PERM_DEFAULT = "exec.run"


# ============================================================
# Rules: route pattern -> what it needs (first match wins)
# ============================================================

RULES = [
    # ---- open, own account, the shell ----
    ("*", "/api/health/detail", "platform"),              # the checks behind "up": administrators (GAP-104)
    ("*", "/api/health", "open"),
    ("*", "/api/session", "open"),
    ("R", "/api/results-link/*", "open"),                 # a run's result pages: the link is checked (result_links.py)
    ("W", "/api/login", "open"),
    ("W", "/api/logout", "open"),
    ("W", "/api/password-reset*", "open"),
    ("R", "/api/oidc/*", "open"),                         # the company sign-in's way out and back (GAP-25)
    ("W", "/api/oidc/code", "open"),                      # its two-step code (the ticket is in its own cookie)
    ("*", "/api/identity*", "platform"),
    ("*", "/api/scim/*", "open"),                         # directory sync: its own bearer token (scim.py)
    ("W", "/api/account/sign-out-everywhere", "signed"),         # USR-C: a person ends their own sign-ins
    ("*", "/api/account/*", "signed"),                   # also two-step sign-in set-up (GAP-25)
    ("W", "/api/session/project", "signed"),
    ("R", "/api/context", "member"),
    ("R", "/api/links", "member"),                       # the project's links to its defect tracker and test-management tool (GAP-18)
    ("R", "/api/search", "member"),                      # one query over what the person may see, project by project (FEA-10)
    # the live stream checks itself, as GET /api/jobs and /api/feed in the project it names (live.py): its
    # project comes in the query, which the shared check does not read
    ("R", "/api/live", "open"),
    ("R", "/api/where", "signed"),                      # is the person at the VALIQE server? (at_server.py)
    ("R", "/api/edition", "open"),                      # which edition this is, and its screens (editions.py)
    ("R", "/api/file", "member"),
    ("R", "/api/raw", "member"),
    ("R", "/api/image", "member"),
    ("W", "/api/export/pdf", "member"),
    ("R", "/api/tasks*", "member"),                     # one's own background tasks (a PDF being printed)

    # ---- platform administration ----
    ("W", "/api/users/{name}/sign-out", "platform"),             # USR-C: project administrators do not manage users
    ("*", "/api/users*", "platform"),
    ("*", "/api/groups*", "platform"),                    # groups and their roles (GAP-25)
    ("R", "/api/roles", "member"),                      # project admins pick roles for members
    ("*", "/api/roles*", "platform"),
    ("R", "/api/projects", "signed"),                   # each person sees their own projects
    ("R", "/api/choices", "project.manage"),                # the live lists the settings forms offer in selects (SET-C)
    ("R", "/api/projects/{pid}/usage", "project.manage"),     # a project's model use and limit (GAP-24)
    ("W", "/api/projects/{pid}/quota/lift", "project.manage"),   # a project administrator lifts their own project's limit when Platform settings allow it (GAP-56)
    ("*", "/api/projects/{pid}/members*", "project.manage"),
    ("*", "/api/projects/{pid}/personas*", "project.manage"),      # its personas (who sees which scenarios)
    ("*", "/api/projects/{pid}/settings", "project.manage"),    # a project's administrators: its own settings
    ("*", "/api/projects/{pid}/notifications*", "project.manage"),   # its Teams / Slack / Zoom channels
    ("*", "/api/projects/{pid}/schedules*", "project.manage"),   # its schedules and deploy webhook token (GAP-19)
    ("W", "/api/deploy-hook/{pid}", "open"),
    ("R", "/api/local/whoami", "member"),                     # a tester's local program (DEC-41): who the token is
    ("R", "/api/local/frameworks", "member"),
    ("*", "/api/local/deliveries*", "build.view"),            # a build's generated tests, fetched into the tester's copy
    ("W", "/api/local/results", "exec.run"),                  # a run's results from the tester's machine
    ("*", "/api/access-tokens*", "signed"),                   # one's own access tokens for CI pipelines (GAP-16)                     # a deployment pipeline: the project's token
    ("*", "/api/notifications*", "platform"),                   # the default channels, the portal's address
    ("R", "/api/projects/{pid}", "project.manage"),
    ("*", "/api/projects*", "platform"),
    ("R", "/api/frameworks", "member"),
    ("R", "/api/frameworks/{name}/suites", "exec.view"),
    ("*", "/api/frameworks*", "platform"),
    ("R", "/api/apps", "member"),
    ("R", "/api/apps/{app}/config", "disc.view"),
    ("W", "/api/apps/{app}/config", "disc.config"),
    ("R", "/api/apps/{app}/environments", "disc.view"),
    ("W", "/api/apps/{app}/environments", "project.manage"),
    ("R", "/api/apps/{app}/identities", "project.secrets"),
    ("*", "/api/apps/{app}/environments/{env}/credentials", "project.secrets"),   # names only out (GAP-22)
    ("*", "/api/apps*", "platform"),
    ("R", "/api/agents", "member"),                     # build and crawl forms read the agents' parameters
    ("*", "/api/agents*", "platform"),
    ("*", "/api/models*", "platform"),
    ("*", "/api/settings", "platform"),
    ("*", "/api/storage*", "platform"),
    ("*", "/api/paths/check", "platform"),                    # folders from another machine (GAP-98)
    ("*", "/api/maintenance", "platform"),                    # drain before an upgrade (GAP-95)
    ("*", "/api/backups*", "platform"),                       # backup and restore (GAP-20)
    ("*", "/api/audit", "platform"),
    ("R", "/api/audit/*", "platform"),
    ("*", "/api/ledger", "platform"),
    ("W", "/api/triage/rules", "platform"),

    # ---- jobs ----
    ("R", "/api/jobs/{job_id}/wait", "exec.view"),          # a CI pipeline waits for a run's verdict (GAP-16)
    ("R", "/api/jobs/{job_id}/junit", "exec.view"),         # ... and reads its results as JUnit XML
    ("R", "/api/jobs*", "member"),
    ("W", "/api/jobs/{job_id}/cancel", "job"),
    ("W", "/api/jobs/{job_id}/rerun", "exec.run"),          # a run or suite run again, or its failed tests: starting a run
    ("W", "/api/jobs/{job_id}/selfheal/decide", "job"),     # selfheal edits the framework: the run's permission

    # ---- Command Center ----
    ("R", "/api/portfolio", "cc.view"),
    ("R", "/api/alerts", "cc.view"),
    ("R", "/api/activity", "cc.view"),
    ("W", "/api/alerts/ack", "cc.alerts"),

    # ---- Application Discovery ----
    ("W", "/api/crawl", "disc.crawl"),
    ("W", "/api/recrawl", "disc.crawl"),
    ("W", "/api/sign-in", "disc.crawl"),
    ("W", "/api/crawl-health/{app}/check", "disc.crawl"),
    ("W", "/api/crawl-health/{app}/known", "disc.config"),
    ("R", "/api/crawl-health*", "disc.view"),
    ("R", "/api/crawl-config*", "disc.view"),
    ("R", "/api/appmap*", "disc.view"),
    ("W", "/api/appmap*", "disc.config"),
    ("W", "/api/elements/check-selector", "disc.view"),     # checks a selector, changes nothing
    ("W", "/api/elements/fixes*", "build.assets"),
    ("R", "/api/elements*", "disc.view"),
    ("W", "/api/scans/{item_id}/recrawl", "disc.crawl"),
    ("R", "/api/scans*", "disc.view"),
    ("W", "/api/scans*", "disc.record"),
    ("R", "/api/scan-browser", "disc.view"),
    ("W", "/api/scan-browser*", "disc.record"),
    ("R", "/api/rebuilds", "disc.view"),
    ("W", "/api/record*", "disc.record"),
    ("R", "/api/recordings*", "disc.view"),
    ("W", "/api/recordings*", "disc.record"),
    # the live SAP sessions of the portal's machine (tree, elements, events, export): SAP automation only;
    # saved recordings stay readable with discovery view
    ("R", "/api/sap-spy/recordings*", "disc.view"),
    ("R", "/api/sap-spy*", "disc.sap"),
    ("W", "/api/sap-spy*", "disc.sap"),

    # ---- Automation Build ----
    ("W", "/api/api-tests*", "build.run"),               # NEW-75 stage 2: Build API tests
    ("R", "/api/api-tests*", "build.view"),
    ("R", "/api/api-cases*", "build.view"),               # NEW-75: an application's API test cases
    ("W", "/api/api-cases*", "build.cases"),
    ("W", "/api/testcases/check", "build.view"),          # validates a draft, saves nothing
    ("R", "/api/testcases*", "build.view"),
    ("W", "/api/testcases*", "build.cases"),
    ("R", "/api/deleted-testcases", "build.view"),
    ("W", "/api/deleted-testcases*", "build.cases"),
    ("R", "/api/unassigned-testcases", "build.view"),
    ("R", "/api/testdata*", "build.view"),
    ("W", "/api/testdata*", "build.data"),
    ("W", "/api/build/{job_id}/choose-element", "build.assets"),   # a step's element chosen in a build review
    ("W", "/api/build/{job_id}/rename-value", "build.assets"),     # a value a test hands on renamed there (NEW-244)
    ("R", "/api/build*", "build.view"),
    ("W", "/api/build*", "build.run"),
    ("R", "/api/tests", "build.view"),
    ("R", "/api/duplicates*", "build.view"),
    ("R", "/api/supervisor/undone", "build.view"),
    ("W", "/api/supervisor/undo", "build.assets"),

    # ---- Automation Scenario Builder ----
    ("R", "/api/keywords", "asb.view"),
    ("R", "/api/keyword-usage*", "asb.view"),
    ("*", "/api/e2e/admin/*", "platform"),                 # the scenario folder's frameworks.json, config.json
    ("W", "/api/e2e/project-frameworks", "project.manage"),  # the project's frameworks: names and kinds (FEA-15)
    ("W", "/api/e2e/my-frameworks*", "asb.view"),          # where the person keeps them: only their own (FEA-15)
    ("W", "/api/e2e/state", "asb.view"),                   # data flow of an unsaved scenario, saves nothing
    ("W", "/api/e2e/step-kinds/*", "asb.view"),           # a form's settings checked, nothing saved (UX-32)
    ("W", "/api/e2e/duplicates", "asb.view"),              # duplicates of the scenario being edited
    ("W", "/api/e2e/scenarios/{name}/manual*", "project.manage"),  # the steps a persona does by hand (its administrators)
    ("W", "/api/e2e/jobs/{job_id}/continue", "asb.run"),          # Continue after the steps done by hand (the run's starter)
    ("W", "/api/e2e/scenarios/{name}/run", "asb.run"),
    ("W", "/api/e2e/scenarios/{name}/my-steps", "asb.run"),        # the person's own steps: Manual or Auto for their runs
    ("W", "/api/e2e/jobs/{job_id}/stop", "asb.run"),
    ("W", "/api/e2e/jobs/{job_id}/selfheal/decide", "asb.run"),    # Accept / Reject / Undo a heal of a scenario run (NEW-74)
    ("W", "/api/e2e/jobs/{job_id}/checkpoint", "asb.run"),         # confirm or reject a manual checkpoint (GAP-64)
    ("W", "/api/e2e/runs/batch", "asb.run"),               # the Scenarios list's batch: one after the other
    ("W", "/api/e2e/runs/{folder}/rerun", "asb.run"),      # a failed run again from its failed step (GAP-26)
    ("W", "/api/e2e/runs/{folder}/report", "asb.view"),    # a run's report made again, nothing run (NEW-269): as opening it
    ("W", "/api/e2e/scenarios/{name}/testdata*", "asb.testdata"),
    ("W", "/api/e2e/scenarios/{name}/copy", "asb.manage"),
    ("W", "/api/e2e/scenarios/{name}/delete", "asb.manage"),
    ("R", "/api/e2e/scenarios/{name}/export", "asb.manage"),
    ("W", "/api/e2e/scenarios*", "asb.scenario"),
    ("W", "/api/e2e/fields", "asb.fields"),
    ("W", "/api/e2e/aliases", "asb.fields"),
    ("R", "/api/e2e/*", "asb.view"),

    # ---- Execution ----
    ("W", "/api/run", "exec.run"),
    ("R", "/api/approvals", "exec.approve"),                # runs waiting for approval on an environment (GAP-22): only those who decide them (NEW-167)
    ("W", "/api/approvals/{aid}/*", "exec.approve"),
    ("W", "/api/suite-runs", "exec.run"),
    ("R", "/api/suite-runs*", "exec.view"),
    ("R", "/api/results*", "exec.view"),
    ("R", "/api/triage*", "exec.view"),
    ("W", "/api/triage/explain", "exec.triage"),
    ("R", "/api/readiness", "exec.view"),
    ("W", "/api/readiness/check", "exec.view"),           # looks at the environment again; changes nothing of the project
    ("R", "/api/backends", "member"),                     # the model services' last look (GAP-107)
    ("R", "/api/flaky", "exec.view"),
    ("R", "/api/quarantine", "exec.view"),
    ("W", "/api/flaky/{test}/*", "exec.quarantine"),

    # ---- Insights ----
    ("R", "/api/feed", "ins.view"),
    ("R", "/api/kpis*", "ins.view"),
    ("R", "/api/telemetry", "ins.view"),
    ("*", "/api/reports*", "ins.view"),                  # writing a report is an export: nothing is changed
    ("*", "/api/request-load*", "platform"),             # the portal's requests per person per minute (request_load.py)
    ("*", "/api/usage*", "platform"),                    # every project's model use and limits (GAP-24)
]

_METHODS = {"R": ("GET", "HEAD"), "W": ("POST", "PUT", "PATCH", "DELETE"),
            "*": ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")}


def rule_for(method, pattern):
    """What the route needs (see the module docstring), None when no rule covers it (refused)."""
    for methods, glob, need in RULES:
        if method in _METHODS[methods] and fnmatchcase(pattern, glob):
            return need
    return None


def holds(user, perm):
    """Whether the request's person holds a project permission: everyone while sign-in is off (no person, or the
    local one, who holds every permission)."""
    if not isinstance(user, dict):
        return True
    return perm in (user.get("perms") or ())


def may_decide_approvals(user):
    """Whether the person may set or clear "Runs need approval" on an environment (NEW-167), and so whether an import
    or a restore they do keeps the marks its files carry (NEW-181): those who may approve runs (exec.approve, the
    administrators' role), a platform administrator, and everyone while sign-in is off (no person, or the local
    one). The one rule the environment form, the project import and the restore share, so no run waits for an
    approval nobody who set it up can see."""
    if not isinstance(user, dict):
        return True
    return bool(user.get("platform_admin")) or holds(user, "exec.approve")


def permission_label(perm):
    for p in PERMISSIONS:
        if p["id"] == perm:
            return p["label"]
    return {"platform": "platform administrator", "member": "project member", "signed": "signed in"}.get(perm, perm)
