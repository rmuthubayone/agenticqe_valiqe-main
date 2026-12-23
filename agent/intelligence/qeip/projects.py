"""
Projects: the workspaces people are given access to, each with its members and their roles.

the "projects" document in the database (before ARC-50 data/projects.json):
    {"<id>": {"name", "description", "archived", "created_at", "created_by",
              "members": {"<user>": "<role id>"},
              "apps": null | [...],            # null: every application no other project names (Default), or
                                               # every one of its own workspace
              "frameworks": null | [...],      # null: every registered framework
              "main_framework": "", "scenario_folder": "", "settings": {},
              "workspace": "",                # "": the agent's shared folders; else data/<workspace> (below)
              "personas": {"<persona id>": {"name", "apps": [...]}},
              "member_personas": {"<user>": "<persona id>"},
              "manual_steps": {"<scenario>": {"<persona id>": {"steps": [...], "values": [{"name", "required"}],
                                                               "auto": {"<user>": [step ids run automatically]}}}}}}

Personas (a fourth access layer, under project, application and user): a project's administrators make
personas, each naming the applications it works in, and give each member at most one. A member without a
persona sees everything the role allows, as before; a persona narrows which scenarios the member sees
(scenarios with a step in one of its applications) and which steps of a run are done by hand.

The first start makes the project "default" (Default): everything that existed
before projects did. Who may do what is roles.py + auth.py.

The request's project (auth.PROJECT, set per request by web.py; a job's
project in its finish hooks) scopes the platform: allowed_apps() and
allowed_frameworks() are what apps.Apps and frameworks.Frameworks list,
overrides() the values config.Settings.get reads before the platform's.
The project's main framework is its "frameworks.active" setting and its
scenario folder its "scenario.project" setting.

Workspaces: a project made from now on gets a folder of its own,
data/workspaces/<id>/, holding its test cases, page scans, crawl configs
(its applications: every one there), the pipeline's interim files and
results, and its per-test records (data/ inside it). config.Paths follows
the request's project (workspace_root); a job gets the folder as
QE_WORKSPACE. Projects from before workspaces (Default among them) keep the
agent's shared folders until their items are moved. No project (sign-in off and
none chosen, a scheduler or a background thread): everything, as before.

Usage:
    projects = Projects(paths, store)
    projects.set_member("default", "ann", "test_engineer")
    projects.role_of("default", "ann")          # "test_engineer"
"""

import copy
import re
import threading
import time
from pathlib import Path

from qeip.store import StateConflict, StateDoc
from qeip.name_words import words

DEFAULT = "default"
WORKSPACE_ENV = "QE_WORKSPACE"    # agent/src/workspace.py: a job's workspace folder
LEARNING_PROJECT_ENV = "QE_LEARNING_PROJECT"   # agent/src/learning_store.py PROJECT_ENV: the project a job learns in
WORKSPACES = "workspaces"         # data/workspaces/<project id>/
WORKSPACE_FOLDERS = ("input/test_cases", "input/pages", "input/Recording", "crawl_configs", "generated",
                     "output", "data")
ID = re.compile(r"[a-z0-9][a-z0-9_-]{1,39}")


def current():
    """The request's project id (None: no project chosen)."""
    from qeip.auth import PROJECT
    return PROJECT.get()


def job_project(job):
    """A job's project; jobs from before projects, and those started with no project chosen, belong to Default. The
    one rule for the project a job's learning records are kept in (platform_core._project_env, the build review,
    self-healing and the locator health list)."""
    return (job or {}).get("project") or DEFAULT


def request_project(projects=None, app=None):
    """The project a read with no project named is about (NEW-76): the request's project, else the one that owns the
    application today (Projects.legacy_owner), else Default. The one rule: never "every project"."""
    return current() or (projects.legacy_owner(app) if projects is not None and app else None) or DEFAULT


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")[:40]


def _config_names(folder):
    """The applications of a crawl-config folder (as apps.Apps.names reads them)."""
    if folder is None or not Path(folder).is_dir():
        return set()
    return {p.stem for p in Path(folder).glob("*.json") if p.stem != "defaults" and "." not in p.stem}


BY_PROJECT = "by_project"         # data/by_project/<project id>/: a project's records of its applications (SEC-42)


class AppRecords:
    """
    Where records kept per application (KPI history, alert acknowledgements, crawl health, reports) are filed: by the request's project and the application, as two projects may each have an
    application of the same name (SEC-42).

    A keyed file's entry is "<project>:<name>" (name: the application, or "<application>|<env>"); a folder of
    records is data/by_project/<project>/<folder>. Records from before were filed by the name alone: they are
    read as the records of the project that owns that application today (Projects.legacy_owner), and the next
    write files them under that project (the older entry stays). No project (sign-in off, a job of no project):
    the older place, as before. projects None (a module made on its own): the older place always.

        records = AppRecords(paths.data, projects)
        data[records.key(app)] = ...; records.pick(data, app)
        records.folder("crawl_health", app)            # where to write; records.folders(...): where to read
    """

    def __init__(self, data, projects=None):
        self.data = Path(data)
        self.projects = projects

    def project(self):
        return current() if self.projects is not None else None

    def older_is_mine(self, app, pid=None):
        """Whether the records filed by this application's name alone are the request's project's."""
        pid = pid or self.project()
        return pid is None or pid == self.projects.legacy_owner(app)

    def key(self, app, name=None):
        name = app if name is None else name
        pid = self.project()
        return name if pid is None else f"{pid}:{name}"

    def pick(self, data, app, name=None, default=None):
        """The request's project's entry of a keyed file's {key: value}, else its older entry (when owned)."""
        name = app if name is None else name
        pid = self.project()
        data = data if isinstance(data, dict) else {}
        if pid is None:
            return data.get(name, default)
        if f"{pid}:{name}" in data:
            return data[f"{pid}:{name}"]
        return data.get(name, default) if self.older_is_mine(app, pid) else default

    def keys(self, data, app_of=lambda name: name):
        """{name: key} of a keyed file's entries that are the request's project's: its own ("<project>:<name>"),
        else the older entry of that name when owned (app_of: the application a name is of). No project: the
        older entries, as before."""
        pid = self.project()
        out = {}
        for key in data if isinstance(data, dict) else {}:
            owner, sep, name = str(key).partition(":")
            if sep and ID.fullmatch(owner):
                if owner == pid:
                    out[name] = key
            elif pid is None or self.older_is_mine(app_of(key), pid):
                out.setdefault(key, key)
        return out

    def owns(self, recorded, app):
        """Whether a record kept in a shared folder is the request's project's: recorded, the project it was
        made in (project()); a record from before carries none and is the project's owning its application
        today. No project: every record."""
        pid = self.project()
        if pid is None:
            return True
        return recorded == pid if recorded else self.older_is_mine(app, pid)

    def folder(self, sub, app=None):
        """The folder the request's project's records of sub are written to."""
        pid = self.project()
        return self.data / sub if pid is None else self.data / BY_PROJECT / pid / sub

    def folders(self, sub, app=None):
        """The folders its records of sub are read from: its own, then the older one when the application's
        older records are its own."""
        pid = self.project()
        if pid is None:
            return [self.data / sub]
        return [self.data / BY_PROJECT / pid / sub] + ([self.data / sub] if self.older_is_mine(app, pid) else [])

    def file(self, sub, filename, app):
        """The file to read: the project's own, else the older one when it is the project's, else (none yet)
        the project's own place."""
        for folder in self.folders(sub, app):
            if (folder / filename).exists():
                return folder / filename
        return self.folder(sub, app) / filename


class Projects:
    def __init__(self, paths, store):
        self.store = store
        self.data = Path(paths.data).resolve()
        self.doc = StateDoc(store, "projects")      # ARC-50; was data/projects.json
        # the agent's shared folders' applications (none for a store without them: the standalone builder's)
        agent = getattr(paths, "agent", None)
        self.shared_configs = (getattr(paths, "shared_configs", None) or Path(agent) / "crawl_configs") if agent else None   # GAP-94
        self._made = set()               # workspace folders made in this process
        self._lock = threading.RLock()     # _change reads the file (_all) while it holds it
        with self._lock:
            if not self.doc.exists():
                try:
                    self.store.doc_put("projects", {DEFAULT: self._new(
                        "Default", "Everything set up before projects existed", apps=None, frameworks=None)}, expect=0)
                except StateConflict:        # another process made it at the same instant: its copy stands
                    pass

    @staticmethod
    def _new(name, description, apps=(), frameworks=(), workspace=""):
        return {"name": name, "description": description, "archived": False, "created_at": time.time(),
                "members": {}, "apps": None if apps is None else list(apps),
                "frameworks": None if frameworks is None else list(frameworks),
                "main_framework": "", "scenario_folder": "", "settings": {}, "workspace": workspace,
                "personas": {}, "member_personas": {}, "manual_steps": {}}

    def _all(self):
        """The projects document, read again only when its version changed (every request asks for the project's
        scope; one small query tells). Read under the lock its writers hold (BUG-51)."""
        with self._lock:
            stamp = self.doc.stamp()
            if not stamp:
                return {}
            cached = getattr(self, "_cache", None)
            if not cached or cached[0] != stamp:
                cached = self._cache = (stamp, self.doc.read())
            self.doc.adopt(cached[0])      # what a change made from this copy is checked against
        return {k: {**v, "members": dict(v.get("members") or {}), "settings": dict(v.get("settings") or {}),
                    "personas": {i: {**x, "apps": list(x.get("apps") or [])} for i, x in (v.get("personas") or {}).items()},
                    "member_personas": dict(v.get("member_personas") or {}),
                    "manual_steps": copy.deepcopy(v.get("manual_steps") or {})}
                for k, v in cached[1].items()}

    # ---------------- the request's project ----------------

    def _current(self):
        pid = current()
        return self._all().get(pid) if pid else None

    def allowed_apps(self):
        """The applications of the request's project; None: every application (no project, or a project with a
        workspace of its own). A project sharing the agent's folders and given every shared application (Default)
        has those no other project names (SEC-51), with "" in the set: the tests of no application are its own."""
        p = self._current()
        if p is None or p.get("apps") is not None:
            return None if p is None else set(p["apps"])
        if p.get("workspace") or self.shared_configs is None:
            return None
        pid = current()
        taken = {a for other, o in self._all().items() if other != pid and not o.get("workspace")
                 for a in o.get("apps") or []}
        return (_config_names(self.shared_configs) - taken) | {""}

    def workspace_root(self, pid=None):
        """The own workspace folder of a project (default: the request's), or None when it shares the agent's
        folders. Made on first use; a value pointing outside data/workspaces is ignored."""
        pid = pid or current()
        project = self._all().get(pid) if pid else None
        value = (project or {}).get("workspace")
        if not value:
            return None
        base = self.data / WORKSPACES
        root = (self.data / value).resolve()
        if root.parent != base:
            return None
        if root not in self._made:
            for sub in WORKSPACE_FOLDERS:
                (root / sub).mkdir(parents=True, exist_ok=True)
            self._made.add(root)
        return root

    def allowed_frameworks(self):
        """The frameworks (by name) of the request's project; None: every framework."""
        p = self._current()
        return None if p is None or p.get("frameworks") is None else set(p["frameworks"])

    def overrides(self):
        """The request's project's own setting values {key: value}."""
        p = self._current()
        return dict(p.get("settings") or {}) if p else {}

    def job_project(self, job):
        """A job's project; jobs from before projects belong to Default."""
        return job_project(job)

    def apps_of(self, pid):
        """The applications a project has: those of its own workspace, else the shared ones it was given
        (apps None: every shared one)."""
        project = self._all().get(pid)
        if not project:
            return set()
        if project.get("workspace"):
            root = (self.data / project["workspace"]).resolve()
            return _config_names(root / "crawl_configs") if root.parent == self.data / WORKSPACES else set()
        shared = _config_names(self.shared_configs)
        return shared if project.get("apps") is None else shared & set(project["apps"])

    def owns_record(self, recorded, app, own_folder=False):
        """Whether a record is the request's project's (SEC-44): recorded, the project it was made in; app, the
        application it is of. A record from before carries no project: in a project's own workspace it is
        that project's, in the shared folders the project's that owns its application today (legacy_owner;
        of no application: Default's). No project chosen: every record."""
        pid = current()
        if not pid:
            return True
        if recorded:
            return recorded == pid
        return own_folder or self.legacy_owner(app) == pid

    def legacy_owner(self, app):
        """The project that owns, today, the records once filed by this application's name alone (SEC-42): a
        shared application's first project that names it in its list, else the first given every shared
        application (Default); else the first project whose own workspace has it; else Default. First: the
        earliest made, so the answer stays the same while the projects do."""
        if not app:
            return DEFAULT
        ordered = sorted(self._all().items(), key=lambda kv: (kv[0] != DEFAULT, kv[1].get("created_at") or 0, kv[0]))
        if app in _config_names(self.shared_configs):
            shared = [(pid, p) for pid, p in ordered if not p.get("workspace")]
            named = next((pid for pid, p in shared if p.get("apps") is not None and app in p["apps"]), None)
            every = next((pid for pid, p in shared if p.get("apps") is None), None)
            if named or every:
                return named or every
        return next((pid for pid, p in ordered if p.get("workspace") and app in self.apps_of(pid)), DEFAULT)

    # ---------------- reading ----------------

    def get(self, pid):
        project = self._all().get(pid)
        return {"id": pid, **project} if project else None

    def list(self, archived=False):
        return [{"id": pid, **p} for pid, p in sorted(self._all().items(), key=lambda kv: kv[1]["name"].lower())
                if archived or not p.get("archived")]

    def role_of(self, pid, user):
        project = self._all().get(pid)
        if not project or project.get("archived"):
            return None
        return project["members"].get(user)

    def of_user(self, user, platform_admin=False):
        """[{id, name, role}] of the projects the person may open (a platform administrator: all)."""
        return [{"id": p["id"], "name": p["name"], "role": p["members"].get(user)}
                for p in self.list() if platform_admin or user in p["members"]]

    def memberships(self, user):
        return {p["id"]: p["members"][user] for p in self.list(archived=True) if user in p["members"]}

    step_applications = None      # pid -> the applications its scenario steps work in (the platform sets it: e2e_bridge)

    def persona_choices(self, pid):
        """What a persona of project `pid` may name: its applications and those its scenario steps work in."""
        steps = self.step_applications(pid) if self.step_applications else []
        return sorted(set(self.apps_of(pid)) | set(steps))

    def persona_of(self, pid, user):
        """The persona {id, name, apps} a member holds in a project; None: no persona (they see everything)."""
        project = self._all().get(pid)
        if not project or project.get("archived"):
            return None
        persona_id = project["member_personas"].get(user)
        persona = project["personas"].get(persona_id) if persona_id else None
        return {"id": persona_id, **persona} if persona else None

    def role_in_use(self, role_id):
        return sum(1 for p in self._all().values() for r in p["members"].values() if r == role_id)

    # ---------------- changes ----------------

    def _change(self, pid, fn, action, target=None):
        with self._lock:
            projects = self._all()
            if pid not in projects:
                raise KeyError(pid)
            before = copy.deepcopy(projects[pid])
            fn(projects[pid])
            self.doc.write(projects)
        after = projects[pid]
        changed = {k: after[k] for k in after if after[k] != before.get(k)}
        self.store.audit(action, target or pid, before={k: before.get(k) for k in changed}, after=changed)
        return self.get(pid)

    def set_member(self, pid, user, role):
        return self._change(pid, lambda p: p["members"].__setitem__(user, role), "member_set", f"{pid}/{user}")

    def remove_member(self, pid, user):
        def change(p):
            p["members"].pop(user, None)
            p["member_personas"].pop(user, None)
        return self._change(pid, change, "member_removed", f"{pid}/{user}")

    # ---------------- personas ----------------

    def _persona_fields(self, project, name, apps, own_id=None):
        errors = {}
        name = str(name or "").strip()
        if not 2 <= len(name) <= 60:
            errors["name"] = "2-60 characters"
        elif any(x["name"].lower() == name.lower() and i != own_id for i, x in project["personas"].items()):
            errors["name"] = "a persona with that name exists in this project"
        if not isinstance(apps, list) or not apps or not all(isinstance(a, str) and a for a in apps):
            errors["apps"] = "choose at least one application"
        if errors:
            raise ValueError(errors)
        return name, sorted(set(apps))

    def persona_create(self, pid, name, apps):
        made = {}

        def change(p):
            clean, chosen = self._persona_fields(p, name, apps)
            base = _slug(clean) if ID.fullmatch(_slug(clean) or "") else "persona"
            made["id"] = words().with_word(base, lambda c: c in p["personas"], sep="-", limit=40)
            p["personas"][made["id"]] = {"name": clean, "apps": chosen}
        project = self._change(pid, change, "persona_created")
        return {**project, "created": made["id"]}

    def persona_update(self, pid, persona_id, name=None, apps=None):
        def change(p):
            if persona_id not in p["personas"]:
                raise KeyError(persona_id)
            old = p["personas"][persona_id]
            clean, chosen = self._persona_fields(p, old["name"] if name is None else name,
                                                 old["apps"] if apps is None else apps, own_id=persona_id)
            p["personas"][persona_id] = {"name": clean, "apps": chosen}
        return self._change(pid, change, "persona_changed", f"{pid}/{persona_id}")

    def persona_delete(self, pid, persona_id):
        def change(p):
            if persona_id not in p["personas"]:
                raise KeyError(persona_id)
            used = sorted(s for s, by in p["manual_steps"].items() if persona_id in by)
            if used:
                raise ValueError({"persona": f"steps done by hand are set for it in {len(used)} scenario(s) "
                                             f"({', '.join(used[:5])}): clear them first"})
            holders = sorted(u for u, x in p["member_personas"].items() if x == persona_id)
            if holders:
                raise ValueError({"persona": f"{len(holders)} member(s) hold this persona ({', '.join(holders[:5])}): "
                                             "give them another persona or none first"})
            p["personas"].pop(persona_id)
        return self._change(pid, change, "persona_deleted", f"{pid}/{persona_id}")

    def manual_of(self, pid, scenario, persona_id=None):
        """The steps done by hand set for a scenario: for one persona ({steps, values} or None), or for each
        ({persona id: {steps, values}})."""
        project = self._all().get(pid) or {}
        by = project.get("manual_steps", {}).get(scenario) or {}
        return by if persona_id is None else by.get(persona_id)

    def set_manual(self, pid, scenario, persona_id, steps, values=()):
        """The steps of a scenario a persona does by hand (steps: their ids, checked by the caller against the
        scenario; empty: none) and the values asked for on Continue ([{name, required}])."""
        names = [str((v or {}).get("name") or "").strip() for v in values or []]
        errors = {}
        if any(not 1 <= len(n) <= 60 for n in names):
            errors["values"] = "each value has a name of 1-60 characters"
        elif len({n.lower() for n in names}) != len(names):
            errors["values"] = "each value once"
        elif len(names) > 30:
            errors["values"] = "at most 30 values"
        if errors:
            raise ValueError(errors)

        def change(p):
            if persona_id not in p["personas"]:
                raise ValueError({"persona": "choose one of the project's personas"})
            by = p["manual_steps"].setdefault(scenario, {})
            if steps:
                kept = (by.get(persona_id) or {}).get("auto")     # the members' own choices stay (read against steps)
                by[persona_id] = {"steps": list(steps), "values": [
                    {"name": n, "required": bool((v or {}).get("required"))} for n, v in zip(names, values)],
                    **({"auto": kept} if kept else {})}
            else:
                by.pop(persona_id, None)
            if not by:
                p["manual_steps"].pop(scenario, None)
        return self._change(pid, change, "manual_steps_set", f"{pid}/{scenario}/{persona_id}")

    def set_auto_steps(self, pid, scenario, persona_id, user, steps):
        """A member's own choice (remembered for their next run): which of their persona's steps done by hand of
        the scenario run automatically instead (step ids, checked by the caller; empty: all by hand)."""
        def change(p):
            entry = (p["manual_steps"].get(scenario) or {}).get(persona_id)
            if not entry:
                raise ValueError({"steps": "this persona does no step of the scenario by hand"})
            auto = entry.setdefault("auto", {})
            if steps:
                auto[user] = list(steps)
            else:
                auto.pop(user, None)
            if not auto:
                entry.pop("auto")
        return self._change(pid, change, "manual_choice_set", f"{pid}/{scenario}/{user}")

    def move_manual(self, pid, scenario, to=None):
        """The scenario's steps done by hand follow it: renamed to `to`, or dropped (to None: the scenario was
        deleted, a new one of its name starts afresh). Nothing set for it: nothing changes (no audit). A name `to`
        already holds keeps its own setting (the rename was refused before this is called)."""
        if not (((self.get(pid) or {}).get("manual_steps") or {}).get(scenario)):
            return None

        def change(p):
            setting = p["manual_steps"].pop(scenario, None)
            if setting and to and to not in p["manual_steps"]:
                p["manual_steps"][to] = setting
        return self._change(pid, change, "manual_steps_moved" if to else "manual_steps_dropped",
                            f"{pid}/{scenario}" + (f" -> {to}" if to else ""))

    def set_persona(self, pid, user, persona_id):
        """A member's one persona in the project (persona_id None or "": none)."""
        def change(p):
            if user not in p["members"]:
                raise ValueError({"name": f"{user} is not a member of this project"})
            if persona_id:
                if persona_id not in p["personas"]:
                    raise ValueError({"persona": "choose one of the project's personas"})
                p["member_personas"][user] = persona_id
            else:
                p["member_personas"].pop(user, None)
        return self._change(pid, change, "member_persona_set", f"{pid}/{user}")

    def remove_user(self, user):
        """A deleted user leaves every project."""
        with self._lock:
            projects = self._all()
            for p in projects.values():
                p["members"].pop(user, None)
                p["member_personas"].pop(user, None)
            self.doc.write(projects)

    def create(self, name, description="", workspace=True):
        """A new project: with a workspace of its own (every application in it is the project's), or sharing
        the agent's folders (workspace False: it starts with no applications; they are chosen from the shared
        ones)."""
        name = str(name or "").strip()
        if not 2 <= len(name) <= 60:
            raise ValueError({"name": "2-60 characters"})
        with self._lock:
            projects = self._all()
            if any(p["name"].lower() == name.lower() for p in projects.values()):
                raise ValueError({"name": "a project with that name exists"})
            base = _slug(name) if ID.fullmatch(_slug(name) or "") else "project"
            pid = words().with_word(base, lambda c: c in projects, sep="-", limit=40)
            if workspace:
                projects[pid] = self._new(name, str(description or "")[:300], apps=None,
                                          workspace=f"{WORKSPACES}/{pid}")
            else:
                projects[pid] = self._new(name, str(description or "")[:300])
            self.doc.write(projects)
        self.workspace_root(pid)
        self.store.audit("project_created", pid, after={"name": name, "workspace": projects[pid]["workspace"]})
        return self.get(pid)

    def put_imported(self, pid, record, replace=False, own_workspace=True, aside=None):
        """An imported project (backup.py, GAP-20): under its own id when free, or when replace (its workspace
        folder set aside in aside/ first); else under a new id, and a new name when the name is taken.
        (id, replaced)."""
        import shutil
        with self._lock:
            projects = self._all()
            base = pid if ID.fullmatch(pid or "") else (_slug(record.get("name")) or "project")
            if not ID.fullmatch(base):
                base = "project"
            replaced = base in projects and bool(replace)
            new_id = base if replaced else words().with_word(
                base, lambda c: c in projects, sep="-", lead=(words().IMPORTED,), limit=40)
            name = str(record.get("name") or new_id).strip()[:60] or new_id
            taken = {p["name"].lower() for k, p in projects.items() if k != new_id}
            name = words().with_word(name, lambda c: c.lower() in taken, lead=(words().IMPORTED,), limit=60)
            if replaced and projects[new_id].get("workspace") and aside is not None:
                old = (self.data / projects[new_id]["workspace"]).resolve()
                if old.parent == self.data / WORKSPACES and old.is_dir():
                    Path(aside).mkdir(parents=True, exist_ok=True)
                    shutil.move(str(old), str(Path(aside) / f"{new_id}-{time.strftime('%Y%m%d-%H%M%S')}"))
                    self._made.discard(old)
            row = self._new(name, str(record.get("description") or "")[:300],
                            apps=None if own_workspace else (record.get("apps") or []),
                            frameworks=record.get("frameworks"),
                            workspace=f"{WORKSPACES}/{new_id}" if own_workspace else "")
            for key in ("main_framework", "scenario_folder"):
                row[key] = str(record.get(key) or "")
            row["settings"] = dict(record.get("settings") or {})
            row["members"] = dict(record.get("members") or {})
            row["personas"] = {str(i): {"name": str(x.get("name") or i)[:60], "apps": [str(a) for a in x.get("apps") or []]}
                               for i, x in (record.get("personas") or {}).items() if isinstance(x, dict)}
            row["member_personas"] = {u: x for u, x in (record.get("member_personas") or {}).items()
                                      if u in row["members"] and x in row["personas"]}
            row["manual_steps"] = {s: {i: m for i, m in by.items() if i in row["personas"]}
                                   for s, by in (record.get("manual_steps") or {}).items() if isinstance(by, dict)}
            row["manual_steps"] = {s: by for s, by in row["manual_steps"].items() if by}
            projects[new_id] = row
            self.doc.write(projects)
        self.workspace_root(new_id)
        return new_id, replaced

    def give_workspace(self, pid):
        """A project from before workspaces gets its own (workspace_move.py has moved its items there): every
        application in it is the project's."""
        def change(p):
            p["workspace"], p["apps"] = f"{WORKSPACES}/{pid}", None
        project = self._change(pid, change, "project_workspace_given")
        self.workspace_root(pid)
        return project

    def update(self, pid, **fields):
        """name, description, archived; apps / frameworks (a list, None: every one) and settings ({key: value},
        the whole set) as the caller checked them (api.py)."""
        allowed = {"name", "description", "archived", "apps", "frameworks", "settings"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError({k: "cannot be changed here" for k in unknown})
        if fields.get("archived") and pid == DEFAULT:
            raise ValueError({"archived": "the Default project stays"})
        for key in ("apps", "frameworks"):
            if key in fields and fields[key] is not None:
                fields[key] = sorted(set(fields[key]))
        if "name" in fields:
            name = str(fields["name"] or "").strip()
            if not 2 <= len(name) <= 60:
                raise ValueError({"name": "2-60 characters"})
            if any(p["name"].lower() == name.lower() and p["id"] != pid for p in self.list(archived=True)):
                raise ValueError({"name": "a project with that name exists"})
            fields["name"] = name
        return self._change(pid, lambda p: p.update(fields), "project_changed")
