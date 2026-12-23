"""
Global search (FEA-10): one query over applications, pages, test cases, scenarios, jobs and settings, by name, across
the projects the person can open - never another project's items. In each project only what the person's role there
lets them see is searched (disc.view: applications and pages; build.view: test cases; asb.view: scenarios; a
project's administrators: its settings; a platform administrator: the platform's settings); jobs are every member's.

    GlobalSearch(platform).search(user, "cart")
    -> {"query", "groups": [{"group", "items": [{"label", "detail", "project", "project_name", "app", "href",
                                                 "job_kind", "job_id"}]}]}

user: the request's person (auth.context), None while sign-in is off (every project, every permission).
"""

from qeip.auth import PROJECT
from qeip.links import hash_link

GROUPS = ("Applications", "Pages", "Test cases", "Scenarios", "Jobs", "Settings")
MOST_A_GROUP = 8
MIN_QUERY = 2


def _hit(query, *fields):
    words = query.split()
    text = " ".join(str(f or "") for f in fields).lower()
    return all(w in text for w in words)


class GlobalSearch:
    def __init__(self, platform):
        self.p = platform

    def _projects(self, user):
        """[(project id, name, permissions)] of the projects the person may open."""
        if not isinstance(user, dict) or user.get("local"):
            from qeip.permissions import PERMISSION_IDS
            return [(x["id"], x["name"], set(PERMISSION_IDS)) for x in self.p.projects.list()]
        out = []
        for project in self.p.projects.list():
            ctx = self.p.auth.context(user["name"], asked=project["id"])
            if ctx and ctx.get("project") == project["id"]:
                out.append((project["id"], project["name"], set(ctx["perms"])))
        return out

    def search(self, user, query):
        q = str(query or "").strip().lower()
        found = {g: [] for g in GROUPS}
        if len(q) < MIN_QUERY:
            return {"query": q, "groups": []}
        platform_admin = not isinstance(user, dict) or bool(user.get("platform_admin"))
        for pid, name, perms in self._projects(user):
            mark = PROJECT.set(pid)
            try:
                self._in_project(q, pid, name, perms, found)
            finally:
                PROJECT.reset(mark)
        if platform_admin:
            from qeip.config import SETTINGS_FIELDS, is_project_setting
            for f in SETTINGS_FIELDS:
                if not is_project_setting(f["key"]) and _hit(q, f.get("label"), f["key"]):
                    found["Settings"].append({"label": f.get("label") or f["key"], "detail": "Platform settings",
                                              "project": None, "href": "#/admin/settings"})
        groups = [{"group": g, "total": len(found[g]), "items": found[g][:MOST_A_GROUP]} for g in GROUPS if found[g]]
        return {"query": q, "groups": groups}

    def _in_project(self, q, pid, name, perms, found):
        base = {"project": pid, "project_name": name}
        apps = self.p.apps.names() if "disc.view" in perms or "build.view" in perms else []
        if "disc.view" in perms:
            for app in apps:
                if _hit(q, app):
                    found["Applications"].append({**base, "label": app, "detail": f"application · {name}", "app": app,
                                                  "href": "#/disc/map"})
                try:
                    pages = self.p.app_data.find_pages(app, None, q, limit=MOST_A_GROUP)["pages"]
                except (KeyError, ValueError):
                    pages = []
                for page in pages:
                    found["Pages"].append({**base, "label": page.get("display_name") or page.get("name") or page["folder"],
                                           "detail": f"page of {app} · {name}", "app": app,
                                           "href": hash_link("disc", "map", page["folder"])})
        if "build.view" in perms:
            for app, tests in self.p.app_data.tests_by_app().items():
                for test in tests:
                    if _hit(q, test):
                        found["Test cases"].append({**base, "label": test, "detail": f"test case · {name}", "app": app or None,
                                                    "href": hash_link("build", "cases", test)})
        if "asb.view" in perms:
            try:
                scenarios = self.p.e2e.keyword_steps()
            except Exception:                    # no scenario folder in this project, or the builder is not set up
                scenarios = []
            for sc in scenarios:
                if _hit(q, sc["name"]):
                    found["Scenarios"].append({**base, "label": sc["name"], "detail": f"scenario · {name}",
                                               "href": hash_link("asb", "scenario", sc["name"])})
        for job in self.p.store.list_jobs(limit=200, project=pid):
            label = job.get("title") or job["kind"]
            if _hit(q, label, job.get("app"), job["kind"], job["id"]):
                found["Jobs"].append({**base, "label": label, "detail": f"{job['kind']} · {job.get('status')} · {name}",
                                      "job_kind": job["kind"], "job_id": job["id"], "app": job.get("app") or None})
        if "project.manage" in perms:
            from qeip.config import project_fields
            for f in project_fields():
                if _hit(q, f.get("label"), f["key"]):
                    found["Settings"].append({**base, "label": f.get("label") or f["key"], "detail": f"project setting · {name}",
                                              "href": hash_link("admin", "project", pid)})
