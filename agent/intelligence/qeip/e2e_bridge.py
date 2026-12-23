"""
Automation Scenario Builder across frameworks: the scenario builder of the
E2E project (agent/intelligence/e2e: library of tests and keywords, data
flow, data sheets, runner, execution report) served by the platform, in both
editions (ARC-26: full VALIQE and the Scenario Builder edition, qeip/editions.py)
with the platform's sign-in, roles, audit, notifications and run queue.

Routes: every route of e2e/server.py under /api/e2e (GET /api/context ->
GET /api/e2e/context ...), with the platform's own:
    POST /api/e2e/scenarios/{name}/run   a run as a platform job (kind "e2e",
                                         lane "scenario": one at a time, one desktop; refused
                                         while a run started elsewhere goes on); body {mode, rows,
                                         from, until, browser, options, values: {column: value} for
                                         this run only, requested_by: who asked for it, environment:
                                         the one chosen for the run (GAP-26), auto_steps: the starter's
                                         steps done by hand they run automatically this time, remembered for
                                         their next run}; a live run using a built
                                         test that passed before and failed on its latest run: 422
                                         {"not_ready": [...]} (NEW-247, qeip/later_runs.py) unless a person confirms
                                         it, this one run, with run_anyway: the held-back tests' names
                                         (NEW-258; audited "run_anyway"; the rerun takes it too); at its
                                         end its test steps are kept as later runs of those built tests
                                         (the job's summary "checked")
    POST /api/e2e/runs/batch              {"scenarios": [names], mode, run_anyway}: the scenarios chosen on the
                                         Scenarios list, one after the other as one job (run_many with "parallel"
                                         1), each with its own run folder; refused, approval and run_anyway as a run
    PUT  /api/e2e/scenarios/{name}/my-steps   {"auto_steps": [ids]}: the person's own steps (their persona's)
                                         to run automatically from now on, the others by hand; nothing runs
    POST /api/e2e/runs/{folder}/rerun     a failed run again from its failed step (its data row, browser,
                                         environment and values) - GAP-26
    POST /api/e2e/runs/{folder}/report    a finished run's execution report made again from what the run kept:
                                         nothing runs, only the report's pages are written (NEW-269)
    GET  /api/e2e/jobs/{job_id}          that job as the page polls it
                                         (status RUNNING / PASS / FAIL / STOPPED, console lines)
    POST /api/e2e/jobs/{job_id}/checkpoint   a person confirms or rejects a manual checkpoint of the run (GAP-64)
    POST /api/e2e/jobs/{job_id}/stop     stops it: the step running is ended, the next ones
                                         not run, the log and reports written (a queued job: cancelled)
    GET  /api/e2e/results/{path}         a file of the project's Results folder
                                         (logs, reports, the execution report)
    GET/PUT /api/e2e/admin/frameworks    the scenario folder's frameworks.json (e2e/folder_admin.py)
    GET/PUT /api/e2e/admin/settings      its config.json, and the sign-in rules (the platform's)
    GET  /api/e2e/my-frameworks          the project's frameworks (name, kind) and where this person keeps
                                         each (FEA-15: qeip/my_frameworks.py, e2e/places.py)
    POST /api/e2e/my-frameworks/check    {name, place, path}: does the place hold that framework (nothing saved)
    PUT  /api/e2e/my-frameworks/{name}   {place, path}: saved when the check passes
    POST /api/e2e/my-frameworks/{name}/remove   back to the project's folder (or not set up)
    PUT  /api/e2e/project-frameworks     {frameworks: [{name, kind}]}: the project's frameworks (project
                                         administrators; e2e/folder_admin.py)
Saving, copying and deleting a scenario, its data sheet and the same
fields are audited. Calls are not taken one at a time (ARC-08): each request
works in its own project's folder (e2e.config.within_project); runs wait in
the run queue's scenario lane.

The project folder (setting scenario.project; empty: the first folder of
the frameworks workspace with a frameworks.json naming frameworks and a
Scenarios folder) is one project's own: a folder another project has set
is refused for a second one (folder_owner), and the Default project never
falls back to one. The run list shows the request's project's runs. It holds Scenarios/, Test Data/, Results/, frameworks.json
(the frameworks a scenario can use, each with its keyword-step setup),
fields.json (the same fields) and config.json. The project's own
run.ps1 and workbook use the same files.

Usage:
    e2e = E2EBuilder(paths, settings, frameworks, runner, store); e2e.register(router)
"""

import json
import os
import shutil
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, unquote

from qeip.jobs import python_exe
from qeip.name_words import words
from qeip.web import ApiError

INTELLIGENCE = Path(__file__).resolve().parents[1]          # the folder holding the e2e package
if str(INTELLIGENCE) not in sys.path:
    sys.path.insert(0, str(INTELLIGENCE))
WRITES = {"PUT", "POST"}
QUEUED_ID = "queued"    # job.json's id while the run is queued, before its job's id is written (_queued)
STATUS = {"QUEUED": "RUNNING", "RUNNING": "RUNNING", "DONE": "PASS", "CANCELLED": "STOPPED"}
WHO_KEYS = ("confirmed_by", "approved_by")    # NEW-265: set by the server on a kept approval request, never taken from a client

# a run's result files: those that can hold script open sandboxed, apart from the platform's session (result_links.py)
RESULTS_ROUTE = "/api/e2e/results/{rel:path}"


def is_project(folder):
    """A scenario project: a frameworks.json naming frameworks, and a Scenarios folder."""
    folder = Path(folder)
    file = folder / "frameworks.json"
    if not (file.is_file() and (folder / "Scenarios").is_dir()):
        return False
    try:
        content = json.loads(file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(content, dict) and isinstance(content.get("frameworks"), dict) and bool(content["frameworks"])


def folder_key(folder):
    """A folder as two settings naming it compare (resolved, and case-blind where the system is)."""
    return os.path.normcase(str(Path(folder).resolve()))


def folder_owner(projects, resolve, folder, other_than=None):
    """The project (id) whose own setting names this scenario folder, other than `other_than`; None: no other one.
    The earliest made first, so the answer stays the same while the projects do (a folder two projects named before
    SEC-43). projects: their list (archived ones too: their records stay theirs); resolve: a setting's value -> its
    path."""
    key = folder_key(resolve(folder))
    for project in sorted(projects, key=lambda p: (p.get("created_at") or 0, str(p.get("id") or ""))):
        value = ((project.get("settings") or {}).get("scenario.project") or "").strip()
        if project.get("id") != other_than and value and folder_key(resolve(value)) == key:
            return project["id"]
    return None


def _in_folder(method):
    """The method works in the request's project's scenario folder (e2e.config.within_project), with the person's
    own framework folders (e2e.config.with_places), whoever calls it: a route (_wrap), or the platform itself."""
    import functools

    @functools.wraps(method)
    def call(self, *args, **kwargs):
        from e2e.config import with_places, within_project
        with within_project(self.project()), with_places(self.my_places()):
            return method(self, *args, **kwargs)
    return call


class E2EBuilder:
    def __init__(self, paths, settings, frameworks, runner, store):
        self.paths = paths
        self.settings = settings
        self.frameworks = frameworks
        self.runner = runner
        self.store = store
        # One Studio per project folder (its library cache). A request works in its folder through
        # e2e.config.within_project, so requests of different people and projects go on side by side (ARC-08);
        # this lock only guards making a Studio.
        self._lock = threading.Lock()
        self._studios = {}
        self._values = {}           # a run's own values by its folder, in memory only (rerun from the failure)
        self._held = {}             # GAP-54: a waiting approval's secret-looking values by reference, memory only
        self._held_at = {}          # DEC-23: when each was held (they are dropped when the approval is refused or the hold ends)
        self.projects = None        # the platform's Projects (read from its file when the platform sets none)
        self.edition = "valiqe"     # the edition serving the builder (qeip/editions.py): marked on its audit entries
        self.crawl = None           # the platform's crawl graphs (qeip/crawl_graphs.py): the scenarios' crawl checks
        self.alerts = None          # the platform's Alerts: a run waiting for steps done by hand (manual_notices)
        self.email_of = None        # person -> their email address or "" (the platform's accounts)
        from qeip.my_frameworks import MyFrameworks
        self.mine = MyFrameworks.of_platform(paths)     # where each person keeps a framework (FEA-15)
        runner.add_finish_hook("e2e", self.finish_run)

    # ---------------- the person ----------------

    @staticmethod
    def person():
        """(project id, person) of the request: whose framework places apply."""
        from qeip.auth import ACTOR
        from qeip.projects import DEFAULT, current
        return current() or DEFAULT, ACTOR.get() or "local"

    def my_places(self):
        """{framework: folder} of the request's person in the request's project (My frameworks)."""
        from e2e import places
        found = self.mine.places(*self.person())
        allowed = self.allowed_places()
        # SEC-56: checked again when a run uses a place (a link may have been changed to point elsewhere)
        return {k: v for k, v in found.items() if not allowed or any(places.within(v, a) for a in allowed)}

    # ---------------- the project ----------------

    def project(self):
        """The project folder: the setting (the request's project's own, else the platform's), else found in the
        frameworks workspace. A project other than Default works only in a folder set for it. The platform's folder
        is the Default project's (Default holds what was set up before projects, and no other project may take it:
        refused_folder); when there is none, Default never falls back to a folder of the workspace another project
        has set as its own."""
        from qeip.projects import DEFAULT, current
        pid = current()
        own = ((self.settings.overrides_hook() if self.settings.overrides_hook else {}).get("scenario.project") or "").strip()
        if pid and pid != DEFAULT and not own:
            raise ApiError(409, "this project has no scenario folder yet: a platform administrator sets it in "
                                "Administration › Projects › Scenario folder", {"project": "missing"})
        mine = pid or DEFAULT
        if own:
            return self._checked(own)
        value = (self.settings.get("scenario.project") or "").strip()
        if value:
            return self._checked(value)
        others = self._projects()
        workspace = self.frameworks.workspace()
        for folder in sorted(p for p in workspace.iterdir() if p.is_dir()) if workspace.is_dir() else []:
            if is_project(folder) and folder_owner(others, self.paths.resolve, folder, other_than=mine) is None:
                return folder.resolve()
        raise ApiError(409, f"no scenario project in {workspace}: set Platform settings › Automation Scenario "
                            "Builder › Scenario project folder (a folder with frameworks.json and Scenarios/)", {"project": "missing"})

    def _checked(self, value):
        folder = self.paths.resolve(value)
        if not is_project(folder) and not first_run(folder):
            raise ApiError(409, f"scenario.project {folder} is not a scenario project "
                                "(it needs a frameworks.json naming frameworks and a Scenarios folder)", {"project": "invalid"})
        return folder.resolve()

    def folder_of(self, pid):
        """The scenario folder project `pid` works in now (None: none yet), whatever the request's project is."""
        from qeip.auth import PROJECT
        mark = PROJECT.set(pid)
        try:
            return self.project()
        except ApiError:
            return None
        finally:
            PROJECT.reset(mark)

    def refused_folder(self, pid, value):
        """Why project `pid` may not take scenario folder `value` (None: it may): it is another project's own, or
        the one the Default project works in (the platform's folder, or the one found for it)."""
        from qeip.projects import DEFAULT
        owner = folder_owner(self._projects(), self.paths.resolve, value, other_than=pid)
        if owner is None and pid != DEFAULT:
            default = self.folder_of(DEFAULT)
            owner = DEFAULT if default and folder_key(default) == folder_key(self.paths.resolve(value)) else None
        if owner is None:
            return None
        name = next((p.get("name") for p in self._projects() if p.get("id") == owner), owner)
        return f"the project {name} already uses this scenario folder: each project has its own"

    def _projects(self):
        """Every project (archived ones too) with its own settings."""
        if self.projects is None:
            from qeip.projects import Projects
            self.projects = Projects(self.paths, self.store)
        return self.projects.list(archived=True)

    def studio(self):
        """The e2e package's Studio of the request's project folder (its library cache kept). The calls that use
        it run inside e2e.config.within_project(that folder) (_wrap)."""
        project = self.project()
        with self._lock:
            from e2e.server import Studio
            if project not in self._studios:
                self._studios[project] = Studio(hidden_frameworks=self.frameworks.hidden)
            self._studios[project].edition = self.edition
            self._studios[project].crawl = self.crawl       # the crawl checks of its validation (step_checks)
            self._studios[project].hidden_runs = self.hidden_runs     # its check reuses the project's runs only
            return self._studios[project]

    def folder_admin(self):
        """The request's scenario folder's administration (frameworks.json, config.json), audited here."""
        from e2e.folder_admin import FolderAdmin
        project = self.project()

        def audit(action, target, before=None, after=None):
            self.store.audit(action, target, before=before, after={**(after or {}), "edition": self.edition})
        return FolderAdmin(project, self.paths.backups / "scenario-folders" / project.name, audit, self.settings)

    # ---------------- the project's frameworks ----------------

    def allowed(self, studio):
        """The scenario folder's frameworks (frameworks.json names) the request's project may use: those whose
        folder is one of the project's frameworks (Administration › Projects); None: every one."""
        if not self.frameworks.allowed_hook or self.frameworks.allowed_hook() is None:
            return None
        roots = {Path(f["root"]).resolve() for f in self.frameworks.list()}
        # a framework the person keeps in their own place is the project's by its name in the project's own
        # frameworks.json (set by its administrators, FEA-15)
        return {n for n, fw in studio.frameworks().items() if fw.place == "mine" or Path(fw.root).resolve() in roots}

    def check_steps(self, studio, steps):
        """A scenario's steps use only the project's frameworks (403 naming the others)."""
        allowed = self.allowed(studio)
        if allowed is None:
            return
        bad = sorted({s.get("framework") for s in steps if isinstance(s, dict) and s.get("framework")
                      and s["framework"] not in allowed})
        if bad:
            raise ApiError(403, f"this project may not use the framework(s) {', '.join(bad)} "
                                "(Administration › Projects › Frameworks)", {"frameworks": bad})

    def in_project(self, studio, pattern, out):
        """The library and context of the project: steps come only from its frameworks."""
        allowed = self.allowed(studio)
        if allowed is None or not isinstance(out, dict):
            return out
        if pattern == "/api/library":
            others = sorted(set(out.get("frameworks") or []) - allowed)
            kinds = {fw.kind for name, fw in studio.frameworks().items() if name in allowed}
            return {**out, "items": [i for i in out.get("items") or [] if i.get("framework") in allowed],
                    # the Run tab's words of the project's families only (NEW-207)
                    "families": [g for g in out.get("families") or [] if g.get("id") in kinds],
                    "frameworks": [f for f in out.get("frameworks") or [] if f in allowed], "outside_project": others}
        if pattern == "/api/context":
            return {**out, "frameworks": [{**f, "in_project": f.get("name") in allowed} for f in out.get("frameworks") or []]}
        return out

    # ---------------- personas: which scenarios a person sees ----------------

    def persona(self):
        """The request's person's persona in the request's project ({id, name, apps}); None: no persona (sign-in off,
        a platform administrator who is no member, a member given none, a scheduler or a background thread): every
        scenario, as before."""
        from qeip.auth import ACTOR
        from qeip.projects import DEFAULT, current
        actor = ACTOR.get()
        if not actor:
            return None
        if self.projects is None:
            self._projects()
        return self.projects.persona_of(current() or DEFAULT, actor)

    @staticmethod
    def step_application(frameworks, step):
        """The application a scenario step works in: the application folder its test is in (Apps/<app>), else its
        framework (a framework of one system: SAP, a warehouse system...). None: a step of no framework."""
        name = step.get("framework") if isinstance(step, dict) else None
        if not name:
            return None
        fw = frameworks.get(name)
        test = step.get("test")
        app = fw.application(fw.root / test) if fw is not None and isinstance(test, str) and test else None
        return app or name

    def scenario_applications(self, studio, content):
        """The applications a scenario's steps work in."""
        frameworks = studio.frameworks()
        return {a for s in (content or {}).get("steps") or [] for a in [self.step_application(frameworks, s)] if a}

    def sees(self, studio, name, persona):
        """Whether a person with this persona sees the scenario: no persona; a scenario with no application step
        yet (one being started); or one with a step in one of the persona's applications."""
        if persona is None:
            return True
        apps = self.scenario_applications(studio, self._content(name))
        return not apps or bool(apps & set(persona.get("apps") or []))

    def check_persona(self, studio, name):
        """403 for a scenario outside the person's persona (opened by link, run, copied...)."""
        persona = self.persona()
        if not self.sees(studio, name, persona):
            raise ApiError(403, f"the scenario '{name}' is outside your persona ({persona['name']})",
                           {"persona": persona["id"]})

    # ---------------- steps a persona does by hand ----------------

    def manual_wait_seconds(self):
        """scenario.manual_wait_minutes (default 2 hours): how long a run waits for Continue."""
        try:
            return max(1, int(self.settings.get("scenario.manual_wait_minutes") or 120)) * 60
        except (TypeError, ValueError):
            return 120 * 60

    def manual_view(self, studio, name):
        """GET /api/e2e/scenarios/{name}/manual: the scenario's steps (with the application each works in), the
        project's personas and the steps each does by hand."""
        from qeip.projects import DEFAULT, current
        content = self._content(name)
        if content is None:
            raise ApiError(404, f"no scenario '{name}'")
        if self.projects is None:
            self._projects()
        pid = current() or DEFAULT
        project = self.projects.get(pid) or {}
        frameworks = studio.frameworks()
        steps = [{"id": s.get("id"), "title": s.get("title") or ", ".join(s.get("tests") or []) or s.get("test") or "",
                  "framework": s.get("framework"), "application": self.step_application(frameworks, s)}
                 for s in content.get("steps") or [] if isinstance(s, dict) and s.get("id")]
        return {"scenario": name, "steps": steps, "wait_minutes": self.manual_wait_seconds() // 60,
                "personas": [{"id": i, "name": x["name"], "apps": x["apps"]}
                             for i, x in sorted((project.get("personas") or {}).items(), key=lambda kv: kv[1]["name"].lower())],
                "manual": self.projects.manual_of(pid, name)}

    def manual_save(self, studio, name, persona_id, body):
        """PUT /api/e2e/scenarios/{name}/manual/{persona}: {"steps": [ids], "values": [{name, required}]}. The steps:
        one block of consecutive steps of the scenario, each of a framework (empty: none by hand)."""
        from qeip.projects import DEFAULT, current
        content = self._content(name)
        if content is None:
            raise ApiError(404, f"no scenario '{name}'")
        body = body if isinstance(body, dict) else {}
        chosen, values = body.get("steps") or [], body.get("values") or []
        if not isinstance(chosen, list) or not isinstance(values, list):
            raise ApiError(400, "validation failed", {"steps": "a list of step ids", "values": "a list"})
        order = [s.get("id") for s in content.get("steps") or [] if isinstance(s, dict)]
        by_id = {s.get("id"): s for s in content.get("steps") or [] if isinstance(s, dict)}
        unknown = [s for s in chosen if s not in by_id]
        if unknown:
            raise ApiError(400, "validation failed", {"steps": f"not steps of the scenario: {', '.join(map(str, unknown[:5]))}"})
        if any(not by_id[s].get("framework") for s in chosen):
            raise ApiError(400, "validation failed", {"steps": "only a framework's steps are done by hand"})
        places = sorted(order.index(s) for s in dict.fromkeys(chosen))
        if places and places != list(range(places[0], places[-1] + 1)):
            raise ApiError(400, "validation failed", {"steps": "steps next to each other (one part of the scenario)"})
        if self.projects is None:
            self._projects()
        try:
            self.projects.set_manual(current() or DEFAULT, name, persona_id, [order[i] for i in places], values)
        except ValueError as exc:
            raise ApiError(400, "validation failed", exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {})
        return self.manual_view(studio, name)

    def _assigned(self, name, actor):
        """The steps of the scenario the persona of `actor` (the request's person for "local") is set to do by hand:
        (project id, persona, person, its setting, step ids), or None: no persona, or none set in this scenario."""
        from qeip.auth import ACTOR
        from qeip.projects import DEFAULT, current
        who = ACTOR.get() if actor == "local" else actor
        if not who:
            return None
        if self.projects is None:
            self._projects()
        pid = current() or DEFAULT
        persona = self.projects.persona_of(pid, who)
        part = self.projects.manual_of(pid, name, persona["id"]) if persona else None
        if not part or not part.get("steps"):
            return None
        ids = {s.get("id") for s in (self._content(name) or {}).get("steps") or [] if isinstance(s, dict)}
        steps = [i for i in part["steps"] if i in ids]          # a step removed since it was set is run by no one
        return (pid, persona, who, part, steps) if steps else None

    @staticmethod
    def _auto_chosen(part, who, ids):
        """The steps (of ids) the person last chose to run automatically: remembered with their persona's setting."""
        return [i for i in ((part.get("auto") or {}).get(who) or []) if i in ids]

    def hand_steps(self, name, actor="local"):
        """The person's own steps of the scenario (their persona's, done by hand unless they choose Auto): the
        persona's name, the steps [{id, no, title}] and the ones they last chose to run automatically; None: none."""
        got = self._assigned(name, actor)
        if not got:
            return None
        _, persona, who, part, ids = got
        steps = [s for s in (self._content(name) or {}).get("steps") or [] if isinstance(s, dict)]
        listed = [{"id": s["id"], "no": n, "title": s.get("title") or ", ".join(s.get("tests") or []) or s.get("test") or ""}
                  for n, s in enumerate(steps, 1) if s.get("id") in ids]
        return {"persona": persona["name"], "steps": listed, "auto": self._auto_chosen(part, who, ids)}

    def by_hand_view(self, name):
        """The request's person's own steps of the scenario as the pages show them: {steps: ids, list: [{id, no,
        title}], auto: ids last chosen to run automatically, persona}; None when they have none."""
        part = self.hand_steps(name)
        return part and {"steps": [s["id"] for s in part["steps"]], "list": part["steps"], "auto": part["auto"],
                         "persona": part["persona"]}

    @staticmethod
    def auto_steps_of(body, name):
        """A run request's choice of the starter's steps to run automatically (body "auto_steps": step ids, or for
        several scenarios {scenario: ids}): None when it makes none (the remembered choice applies)."""
        value = body.get("auto_steps")
        if isinstance(value, dict):
            value = value.get(name)
        if value is None:
            return None
        if not isinstance(value, list) or not all(isinstance(i, str) for i in value):
            raise ApiError(400, "auto_steps: a list of step ids (or {scenario: [step ids]})", {"auto_steps": "invalid"})
        return value

    def _choose_auto(self, name, got, auto, keep):
        """Of the person's steps (got: _assigned's answer), the ones run automatically: `auto` (None: their remembered
        choice); keep: remember `auto` for their next runs (audited by projects.py, only when it changes)."""
        pid, persona, who, part, ids = got
        remembered = self._auto_chosen(part, who, ids)
        chosen = remembered if auto is None else [i for i in ids if i in auto]
        if keep and auto is not None and set(chosen) != set(remembered):
            self.projects.set_auto_steps(pid, name, persona["id"], who, chosen)
        return chosen

    def my_steps_save(self, name, body):
        """PUT /api/e2e/scenarios/{name}/my-steps: {"auto_steps": [ids]}: the person's own steps (their persona's)
        chosen to run automatically from now on, the others by hand - set on the Scenarios list, nothing runs.
        404 when they do no step of the scenario by hand. The steps as by_hand_view gives them."""
        auto = self.auto_steps_of(body, name)
        if auto is None:
            raise ApiError(400, "auto_steps: a list of step ids", {"auto_steps": "required"})
        got = self._assigned(name, "local")
        if not got:
            raise ApiError(404, "you do no step of this scenario by hand")
        self._choose_auto(name, got, auto, keep=True)
        return self.by_hand_view(name)

    def manual_part(self, name, actor, auto=None, keep=False):
        """The manual part of a run of the scenario started by `actor` (e2e/manual_steps.py's form), or None: no
        persona, none set for it in this scenario, or every one of them chosen to run automatically. auto: the
        steps the starter chose to run automatically for this run (None: their remembered choice); keep: remember
        it for their next run."""
        got = self._assigned(name, actor)
        if not got:
            return None
        _, persona, who, part, ids = got
        chosen = self._choose_auto(name, got, auto, keep)
        steps = [i for i in ids if i not in chosen]
        if not steps:
            return None
        return {"steps": steps, "values": part.get("values") or [], "within": self.manual_wait_seconds(),
                "persona": persona["name"], "by": who}

    def _manual_follows(self, method, pattern, name, out):
        """A scenario renamed or deleted (its PUT, its delete): its steps done by hand go with it, or go."""
        if not name or not isinstance(out, dict):
            return
        renamed = (method, pattern) == ("PUT", "/api/scenarios/{name}") and out.get("name") not in (None, name)
        deleted = (method, pattern) == ("POST", "/api/scenarios/{name}/delete") and out.get("deleted") == name
        if not (renamed or deleted):
            return
        from qeip.projects import DEFAULT, current
        if self.projects is None:
            self._projects()
        self.projects.move_manual(current() or DEFAULT, name, out["name"] if renamed else None)

    @staticmethod
    def _run_folders(job, run=None):
        """[(scenario, results folder)] of a run: one, or each scenario's of a batch (results_all). run: only the
        folder of that name (what a waiting step's "run" says, should two of a batch wait at the same step)."""
        params = job.get("params") or {}
        folders = params.get("results_all") or [params.get("results") or ""]
        names = params.get("e2e_scenarios") or [params.get("e2e_scenario")] * len(folders)
        return [(name, folder) for name, folder in zip(list(names) + [None] * len(folders), folders)
                if folder and (run is None or Path(folder).name == run)]

    def _waiting(self, job_id, waiting, keys):
        """What a running run of the request's project waits for a person to do (waiting: manual_steps.waiting or
        checkpoint_steps.waiting), the keys of each, with its scenario and run folder's name (a batch: several)."""
        job = self._own_run(job_id)
        if job["status"] != "RUNNING":
            return {"waiting": []}
        return {"waiting": [{**{k: w.get(k) for k in keys}, "scenario": name, "run": Path(results).name}
                            for name, results in self._run_folders(job) for w in waiting(results)]}

    def manual_waiting(self, job_id):
        """GET /api/e2e/jobs/{job_id}/manual: the steps of a running run waiting to be done by hand."""
        from e2e import manual_steps
        return self._waiting(job_id, manual_steps.waiting,
                             ("step", "steps", "values", "persona", "by", "within", "asked_at"))

    def proceed(self, job_id, body, actor="local"):
        """POST /api/e2e/jobs/{job_id}/continue: {"step", "values": {name: value}}: the person who started the run
        has done the steps by hand; the run goes on with the next step. A running run of the request's project,
        its starter only, the first Continue only; audited with the names of the values given (never the values)."""
        from e2e import manual_steps
        from qeip.auth import ACTOR
        body = body if isinstance(body, dict) else {}
        job = self._own_run(job_id)
        if job["status"] != "RUNNING":
            raise ApiError(409, "this run is not running: it takes no Continue")
        who = ACTOR.get() if actor == "local" else actor
        step = body.get("step")
        if not isinstance(step, str):
            raise ApiError(400, "validation failed", {"step": "the first step done by hand"})
        written = None
        for _, results in self._run_folders(job, body.get("run")):
            match = [w for w in manual_steps.waiting(results) if w.get("step") == step]
            if not match:
                continue
            if who and match[0].get("by") and match[0]["by"] != who:
                raise ApiError(403, f"only {match[0]['by']}, who started the run, presses Continue")
            try:
                written = manual_steps.proceed(results, step, who, body.get("values"))
            except manual_steps.ManualError as exc:
                raise ApiError(400, str(exc), {"values": str(exc)})
            break
        if written is None:
            raise ApiError(409, "no step of this run is waiting to be done by hand")
        if not written:
            raise ApiError(409, "Continue has been pressed already")
        given = sorted(k for k, v in (body.get("values") or {}).items() if str(v if v is not None else "").strip())
        self.store.audit("manual_continued", job_id, after={"kind": "e2e", "step": step, "values": given}, actor=actor)
        return {"continued": step}

    def manual_notices(self, now=None):
        """The scheduler's check (every CHECK_SECONDS): each running run waiting for steps done by hand says so once
        when it starts waiting and once shortly before the wait ends (e2e/manual_steps.py notices_due): an event in
        the feed, and the project's "Waiting for steps done by hand" channels plus an email to the person who started
        the run (qeip/alerts.py project_event). Returns how many notices went."""
        from e2e import manual_steps
        from qeip.projects import DEFAULT
        from qeip.store import ALL_PROJECTS
        sent = 0
        for job in self.store.list_jobs(kind="e2e", status="RUNNING", limit=200, project=ALL_PROJECTS):
            for _, results in self._run_folders(job):
                for record in manual_steps.waiting(results):
                    for kind in manual_steps.notices_due(record, now):
                        if manual_steps.mark_notice(results, record, kind):
                            self._manual_notice(job, record, kind, job.get("project") or DEFAULT)
                            sent += 1
        return sent

    def _manual_notice(self, job, record, kind, pid):
        """One notice of a waiting manual part (manual_notices); a failure to send is recorded, never raised."""
        from e2e import manual_steps
        scenario = (job.get("params") or {}).get("e2e_scenario") or "the scenario"
        by = record.get("by") or job.get("started_by") or ""
        until = time.strftime("%H:%M", time.localtime(float(record["asked_at"]) + float(record["within"])))
        steps = ", ".join(s.get("title") or s.get("id") or "" for s in record.get("steps") or []) or record.get("step")
        head = ("is waiting for the steps done by hand" if kind == "asked" else
                f"still waits for the steps done by hand: it stops at {until}")
        subject = f"[VALIQE] {scenario} {head}"
        link = self.alerts.job_link(job) if self.alerts else ""
        lines = [f"Run of {scenario} {head}.", f"Steps to do by hand: {steps}",
                 f"Who: {by}" + (f" ({record['persona']})" if record.get("persona") else ""),
                 f"Press Continue by {until}, giving: " + (", ".join(v["name"] for v in record.get("values") or [])
                                                           or "no values"),
                 f"With no Continue by then the run stops ({manual_steps.TIMED_OUT})."]
        if link:
            lines.append(f"Open: {link}")
        self.store.event("manual_waiting", f"{scenario}: " + (f"waiting for {by} to do steps by hand" if kind == "asked"
                         else f"stops at {until} with no Continue from {by}"),
                         severity="info" if kind == "asked" else "warn", ref={"job": job.get("id"), "project": pid})
        if not self.alerts:
            return
        try:
            email = (self.email_of(by) if self.email_of and by else "") or ""
        except Exception:               # noqa: BLE001 - an account read never stops the notice
            email = ""
        body = {"notice": kind, "project": {"id": pid}, "scenario": scenario, "step": record.get("step"),
                "steps": [s.get("id") for s in record.get("steps") or []], "by": by, "persona": record.get("persona"),
                "until": float(record["asked_at"]) + float(record["within"]), "link": link,
                "job": {"id": job.get("id"), "kind": job.get("kind")}}
        self.alerts.project_event(pid, "manual_waiting", subject, lines, body, job=job, people=[email] if email else ())

    @_in_folder
    def step_applications(self):
        """The applications the steps of the request's project's scenario folder can work in (what a persona is
        made of): each framework's application folders (those holding its family's marker file, two levels down at
        most), else the framework itself."""
        out = set()
        for name, fw in self.studio().frameworks().items():
            try:
                marker = fw.family["data"]["app_marker"]
                folders = [m.parent.name for pattern in (f"*/{marker}", f"*/*/{marker}") for m in Path(fw.root).glob(pattern)]
            except (KeyError, OSError):
                folders = []
            out.update(folders or [name])
        return sorted(out)

    def step_applications_of(self, pid):
        """step_applications of project `pid` ([] when it has no scenario folder)."""
        from qeip.auth import PROJECT
        mark = PROJECT.set(pid)
        try:
            return self.step_applications()
        except ApiError:
            return []
        finally:
            PROJECT.reset(mark)

    def _persona_hidden(self, runs):
        """The names of these run folders whose scenario the request's persona does not see."""
        persona = self.persona()
        if persona is None:
            return set()
        from e2e.server import unfinished_run
        studio, seen, hidden = self.studio(), {}, set()
        for run in runs:
            try:
                scenario = json.loads((run / "run.json").read_text(encoding="utf-8")).get("scenario")
            except (OSError, ValueError):
                scenario = (unfinished_run(run, run.parent) or {}).get("scenario")
            if not scenario:
                continue
            if scenario not in seen:
                seen[scenario] = self.sees(studio, scenario, persona)
            if not seen[scenario]:
                hidden.add(run.name)
        return hidden

    def keyword_steps(self):
        """Each scenario of the request's project's folder with the keywords its keyword steps call:
        [{"name", "calls": [(framework folder, keyword)]}]; [] when the project has no scenario folder (keyword
        usage, qeip/keyword_usage.py)."""
        from e2e.config import ConfigError, read_json, with_places, within_project
        try:
            folder = self.project()
        except ApiError:
            return []
        out = []
        with within_project(folder), with_places(self.my_places()):
            try:
                frameworks = self.studio().frameworks()
            except (ApiError, ConfigError):
                return []
            for path in sorted((folder / "Scenarios").glob("*.json")):
                try:
                    content = read_json(path, "Scenario")
                except ConfigError:
                    continue
                calls = []
                for step in (content.get("steps") or []) if isinstance(content, dict) else []:
                    fw = frameworks.get(step.get("framework")) if isinstance(step, dict) else None
                    if fw is None or step.get("disabled"):
                        continue
                    for call in step.get("keywords") or ([step["keyword"]] if step.get("keyword") else []):
                        name = call if isinstance(call, str) else (call or {}).get("keyword")
                        if name:
                            calls.append((Path(fw.root), name))
                out.append({"name": path.stem, "calls": calls})
        return out

    def column_readers(self, column):
        """NEW-161: the tests and scenario steps of the request's project that read a data column - the catalog the
        scenario check uses (each test's and keyword's reads, e2e/workbook.catalog_items, the project's frameworks
        only): {"tests": ["<framework>: <test>"], "steps": ["<scenario>: step <n> (<title>)"]}. Empty lists when the
        project has no scenario folder."""
        from e2e.config import ConfigError, read_json, with_places, within_project
        none = {"tests": [], "steps": []}
        try:
            folder = self.project()
        except ApiError:
            return none
        key = str(column or "").casefold()

        def reads(item):
            return any(str(c).casefold() == key for c in (item or {}).get("reads") or [])

        with within_project(folder), with_places(self.my_places()):
            try:
                studio = self.studio()
                items = studio.library()["items"]
            except (ApiError, ConfigError):
                return none
            allowed = self.allowed(studio)
            items = [i for i in items if allowed is None or i.get("framework") in allowed]
            tests = {(i["framework"], i["file"], i["name"].rpartition(" :: ")[2]): i for i in items if i["type"] == "Test"}
            keywords = {(i["framework"], i["name"].casefold()): i for i in items if i["type"] == "Keyword"}
            steps = []
            for path in sorted((folder / "Scenarios").glob("*.json")):
                try:
                    content = read_json(path, "Scenario")
                except ConfigError:
                    continue
                for n, step in enumerate((content.get("steps") or []) if isinstance(content, dict) else [], 1):
                    if not isinstance(step, dict) or step.get("disabled") or not step.get("framework"):
                        continue
                    if any(reads(item) for item in self._step_items(step, tests, keywords)):
                        title = step.get("title") or step.get("test") or step.get("keyword") or ""
                        name = content.get("name") or path.stem
                        steps.append(f"{name}: step {n}" + (f" ({title})" if title else ""))
        return {"tests": sorted(f"{i['framework']}: {i['name']}" for i in tests.values() if reads(i)), "steps": steps}

    def renamed_values(self):
        """NEW-244: the request's project's scenarios that take a value by a name a build has changed since - the
        check's own "values" messages (e2e/step_checks.renamed_messages, every family the same), each with its
        scenario: [{"scenario", "href", "id", "step", "title", "evidence", "fix"}]; the project's frameworks only;
        [] when the project has no scenario folder."""
        from e2e import step_checks
        from e2e.config import ConfigError, load_scenario, read_json, with_places, within_project
        from qeip.links import hash_link
        try:
            folder = self.project()
        except ApiError:
            return []
        out = []
        with within_project(folder), with_places(self.my_places()):
            try:
                studio = self.studio()
                frameworks = studio.frameworks()
            except (ApiError, ConfigError):
                return []
            allowed = self.allowed(studio)
            mine = {n: fw for n, fw in frameworks.items() if allowed is None or n in allowed}
            for path in sorted((folder / "Scenarios").glob("*.json")):
                try:
                    content = read_json(path, "Scenario")
                    scenario = load_scenario(path, frameworks)
                except (ConfigError, OSError, ValueError):
                    continue
                name = content.get("name") or path.stem
                out += [{"scenario": name, "href": hash_link("asb", "scenario", name), **message}
                        for message in step_checks.renamed_messages(scenario.steps, mine, content)]
        return out

    def _renamed_values_of(self, job):
        """renamed_values as the person who started the build sees the frameworks: a framework kept in git is built
        into that person's own place (My frameworks), never into the server's read-only copy, so the publish record
        is read where the build wrote it (a finish hook has no request, only the job's person)."""
        from qeip.auth import ACTOR
        mark = ACTOR.set(job.get("started_by") or ACTOR.get())
        try:
            return self.renamed_values()
        finally:
            ACTOR.reset(mark)

    @staticmethod
    def renamed_line(row):
        """A renamed_values row as the build report says it: handed_on.CHANGE_MARK first (what the build review
        tells it by), then whether the test hands the name on no longer or now from another of its steps (a moved
        name, NEW-253: the row's "moved")."""
        from qeip.frameworks import agent_module
        what = ("a name its test now hands on from another of its steps" if row.get("moved")
                else "a name its test no longer hands on")
        return (f"{agent_module('handed_on').CHANGE_MARK}scenario {row.get('scenario')} takes a value by {what}: "
                f"{row.get('evidence')}")

    def note_renamed_values(self, job, generated):
        """A build's finish, before its results are read in (qeip/ingest.py): the publish stage of each report the
        build wrote lists the project's scenarios that take a value by a name a build changed (renamed_values) - in
        its warnings, in words, and as rows the build review offers Re-link on (a person confirms it there; the
        scenario is never changed here)."""
        from qeip.config import write_json
        from qeip.ingest import job_reports, load_run_report
        reports = [(path, load_run_report(path)) for path in job_reports(generated, job)]
        reports = [(path, r) for path, r in reports if r and isinstance((r.get("stages") or {}).get("publish"), dict)]
        rows = self._renamed_values_of(job) if reports else []
        for path, report in reports:
            stage = report["stages"]["publish"]
            if not rows and not stage.get("renamed_values"):
                continue                # nothing to say: the report is left as the build wrote it
            lines = [self.renamed_line(row) for row in rows]
            earlier = {self.renamed_line(row) for row in stage.get("renamed_values") or [] if isinstance(row, dict)}
            stage["warnings"] = [w for w in stage.get("warnings") or [] if w not in lines and w not in earlier] + lines
            stage["renamed_values"] = rows
            write_json(path, report)

    @staticmethod
    def _step_items(step, tests, keywords):
        """The catalog items a scenario step runs: its suite's tests (those it names, else all), or its keywords."""
        fw = step["framework"]
        if step.get("test"):
            names = step.get("tests") or [t for (f, file, t) in tests if f == fw and file == step["test"]]
            names = [names] if isinstance(names, str) else names
            return [tests.get((fw, step["test"], t)) for t in names]
        calls = step.get("keywords") or [step.get("keyword")]
        return [keywords.get((fw, str(c if isinstance(c, str) else (c or {}).get("keyword") or "").casefold()))
                for c in calls]

    @staticmethod
    def _content(name):
        """A scenario file's content (None when there is none): the audit's before and after."""
        from e2e.server import scenario_path
        try:
            path = scenario_path(name or "")
            return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else None
        except Exception:  # noqa: BLE001 - an unreadable file is still audited, without content
            return None

    # ---------------- runs ----------------

    commands = None                 # the platform's CommandBuilder: the standalone selfheal of a run (NEW-74)
    usage = None                    # the platform's Usage: a run that heals calls a model, counted as other model use
    environments = None             # the platform's (qeip/environments.py): runs on an environment needing approval

    def _ours(self):
        """The run folders of the portal's own scenario jobs waiting or running (a run lock of one of them is no
        run from outside): every such job, read by status whatever its age (NEW-214), and each folder of a job of
        several scenarios (results_all: each scenario's run takes the lock with its own folder)."""
        return {str(folder) for j in self.store.active_jobs(kind="e2e")
                for folder in ((j.get("params") or {}).get("results_all") or [(j.get("params") or {}).get("results")])
                if folder}

    def jobs_at_once(self):
        """server.scenario_jobs_at_once (GAP-55): the scenario jobs the portal runs at once (1: one at a time)."""
        try:
            return max(1, int(self.settings.get("server.scenario_jobs_at_once") or 1))
        except (TypeError, ValueError):
            return 1

    def _beside_params(self, names, rows):
        """GAP-55: when the portal runs several scenario jobs at once and every scenario of this job is marked
        independent (no shared desktop, window or data), the job may run beside others: {"beside": True, the
        scenarios, the data rows it holds ({pool, rows}; rows [] = any of them)}. {} otherwise: it runs alone."""
        if self.jobs_at_once() < 2:
            return {}
        from e2e.runner import data_pool
        from e2e.server import scenario_path
        data = []
        for name in names:
            content = self._content(name) or {}
            if content.get("independent") is not True:
                return {}
            reservation = content.get("data_reservation")       # the run's own rule (BUG-82)
            pool = data_pool(scenario_path(name), reservation if isinstance(reservation, dict) else None)
            data.append({"pool": pool, "rows": sorted(set(rows))})
        return {"beside": True, "data_rows": data}

    @staticmethod
    def may_run_beside(job, running):
        """The scenario lane's beside_hook (GAP-55): a job starts beside the running ones only when it and each of
        them may (beside), they share no scenario, and they hold no common data row of a pool."""
        from e2e.runner import pool_key

        def params(j):
            return j.get("params") or {}

        def scenarios(j):
            return set(params(j).get("e2e_scenarios") or [params(j).get("e2e_scenario")])

        mine = params(job)
        if not mine.get("beside"):
            return False
        for other in running:
            theirs = params(other)
            if not theirs.get("beside") or scenarios(job) & scenarios(other):
                return False
            for a in mine.get("data_rows") or []:
                for b in theirs.get("data_rows") or []:
                    same_pool = pool_key(a.get("pool")) == pool_key(b.get("pool"))
                    if same_pool and (not a.get("rows") or not b.get("rows") or set(a["rows"]) & set(b["rows"])):
                        return False
        return True

    def _gated(self, environments):
        """[(application, environment)] of the given environment names that need approval (GAP-22): any application
        of the project with an environment of that name that asks for it (GAP-26)."""
        if self.environments is None:
            return []
        wanted = {str(e).strip().lower() for e in environments if str(e or "").strip()}
        apps, out = self.environments.apps, []
        for app in apps.names():
            try:
                found = [e["name"] for e in apps.environments(app) if str(e.get("name")).lower() in wanted]
            except (KeyError, ValueError):
                continue
            out += [(app, env) for env in found if self.environments.needs_approval("e2e", {"app": app, "env": env})]
        return out

    @staticmethod
    def run_environments(body, checks):
        """The environments a live run reaches: the one chosen for it and each one its check (precheck) found the
        steps take from frameworks.json or the data sheet when none is chosen (SEC-72)."""
        out = {str(body.get("environment") or "").strip()}
        for found in checks:
            if isinstance(found, dict):
                out.update(str(e).strip() for e in found.get("environments") or [] if isinstance(e, str))
        return sorted(e for e in out if e)

    @staticmethod
    def scenario_version(name):
        """The scenario file's fingerprint: an approval is for the scenario as it was when asked (SEC-72)."""
        import hashlib
        from e2e.server import scenario_path
        try:
            return hashlib.sha256(scenario_path(name or "").read_bytes()).hexdigest()
        except (OSError, ValueError):
            return ""

    def approval_for(self, names, body, actor, environments):
        """A live run reaching an environment whose application asks for approval (GAP-22) waits for it
        (ApprovalNeeded, the request kept: approved, it starts as asked). environments: run_environments, the
        chosen one and those the steps take (SEC-72). The request keeps the scenarios' versions and the gated
        environments: the approved run starts only while both are the same (approved_run)."""
        gated = self._gated(environments)
        if not gated:
            return
        app, env = gated[0]
        kept = {k: v for k, v in body.items() if k not in ("values", "app", "env", "scenario", *WHO_KEYS)}
        if kept.get("run_anyway"):      # NEW-265: who confirmed it is the signed-in person, never a field of the request
            from qeip.environments import _who
            kept["confirmed_by"] = _who(actor)
        kept["approved_versions"] = {n: self.scenario_version(n) for n in names}
        kept["approved_environments"] = sorted({e for _a, e in gated})
        more = {"scenarios": names} if len(names) > 1 else {}  # several (run_many): one job again
        ref = self._keep_values(kept, body)
        try:
            self.environments.check("e2e", {**kept, "app": app, "env": env, "scenario": names[0], **more}, actor)
        except Exception as exc:
            from qeip.environments import ApprovalNeeded
            if ref and not isinstance(exc, ApprovalNeeded):     # nothing waits: nothing held for it
                with self._lock:
                    self._drop_held(ref)
            raise
        return

    def approved_run(self, names, body, environments):
        """An approved run starts only as it was approved (SEC-72): each scenario unchanged since, and no
        environment needing approval that the approval did not cover. 409 otherwise: ask again."""
        pinned = body.get("approved_versions")
        if not isinstance(pinned, dict):
            raise ApiError(409, "this approval does not say which version of the scenario it was for: start the run "
                                "again to ask for approval of the scenario as it is now")
        changed = [n for n in names if not pinned.get(n) or pinned.get(n) != self.scenario_version(n)]
        if changed:
            raise ApiError(409, f"{', '.join(changed)} changed after the approval was asked for: start the run again "
                                f"to ask for approval of the scenario as it is now", {"changed": changed})
        covered = {str(e).lower() for e in body.get("approved_environments") or [] if isinstance(e, str)}
        new = sorted({e for _a, e in self._gated(environments) if e.lower() not in covered})
        if new:
            raise ApiError(409, f"the run now reaches {', '.join(new)}, which the approval did not cover: start the "
                                f"run again to ask for approval", {"environments": new})

    def _keep_values(self, kept, body):
        """GAP-54: the run's values go with its approval request, so the approved run starts as it was asked. The
        plain ones in the request (kept["values"]); the secret-looking ones (e2e.secret_columns) never in the
        request's file: in memory by a reference (kept["values_held"], their names in kept["held_value_names"]).
        Returns the reference (None when nothing was held)."""
        from e2e.secret_columns import is_secret
        from e2e.server import run_request
        values, _requested_by = run_request(body)
        plain = {k: v for k, v in values.items() if not is_secret(k)}
        held = {k: v for k, v in values.items() if is_secret(k)}
        if plain:
            kept["values"] = plain
        if not held:
            return None
        import secrets
        ref = secrets.token_hex(12)
        wait = self.hold_seconds()
        with self._lock:
            self._held[ref] = held
            self._held_at[ref] = time.time()
            while len(self._held) > 200:
                self._drop_held(next(iter(self._held)))
        timer = threading.Timer(wait + 1, self._drop_expired)   # as soon as the time is up, not at the next request
        timer.daemon = True
        timer.start()
        kept["values_held"], kept["held_value_names"] = ref, sorted(held)
        return ref

    def hold_seconds(self):
        """How long a waiting approval may keep its secret values (setting approvals.hold_hours, default 24)."""
        try:
            return max(1, int(self.settings.get("approvals.hold_hours") or 24)) * 3600
        except (AttributeError, TypeError, ValueError):
            return 24 * 3600

    def _drop_held(self, ref):
        """Forgets one waiting approval's values (the lock is held). True when there were some."""
        self._held_at.pop(ref, None)
        return self._held.pop(ref, None) is not None

    def release_values(self, request):
        """DEC-23: the approval of this request was refused: its held secret values are dropped at once."""
        ref = (request or {}).get("values_held")
        if not ref:
            return False
        with self._lock:
            return self._drop_held(str(ref))

    def _drop_expired(self):
        """DEC-23: held values older than the hold time are dropped (the approval, if still waiting, then says on
        approval that its values are gone)."""
        limit = time.time() - self.hold_seconds()
        with self._lock:
            for ref in [r for r in self._held if self._held_at.get(r, 0) <= limit]:
                self._drop_held(ref)

    def _approved_values(self, body):
        """An approved request's body with its held values back in "values" (GAP-54). ApiError 409 when they are
        gone (the platform restarted, or this approval already started): they were never written down, so whoever
        asked starts the run again with them."""
        ref, names = body.get("values_held"), body.get("held_value_names") or []
        if not ref:
            return body
        self._drop_expired()
        with self._lock:
            held = self._held.pop(str(ref), None)
            self._held_at.pop(str(ref), None)
        if held is None:
            raise ApiError(409, "this run's secret values (" + ", ".join(map(str, names)) + ") are kept only until "
                                "it starts and are no longer here (the platform restarted, the request was refused "
                                "or waited too long): start the run again "
                                "with its values", {"values": "ask again"})
        rest = {k: v for k, v in body.items() if k not in ("values_held", "held_value_names")}
        return {**rest, "values": {**(body.get("values") or {}), **held}}

    @_in_folder
    def run(self, name, body, actor="local", approved=False):
        if body.get("scenarios") and approved:          # several, approved: as one job again
            return self.run_many(body["scenarios"], body, actor=actor, approved=True)
        if approved:
            body = self._approved_values(body)          # the values it was asked with (GAP-54)
        studio = self.studio()
        project = self.project()
        from e2e.server import rows_of, run_environment, run_request, scenario_path
        path = scenario_path(name)
        if not path.is_file():
            raise ApiError(404, f"no scenario '{name}'")
        self.check_steps(studio, (self._content(name) or {}).get("steps") or [])
        self.check_persona(studio, name)
        studio.check_step_environments((self._content(name) or {}).get("steps") or [])      # GAP-65
        from e2e.options import run_options
        try:
            options = run_options(body.get("options"))     # a refused option runs nothing
        except ValueError as exc:
            raise ApiError(400, str(exc))
        values, requested_by = run_request(body)          # values only in the job's environment (kept in memory)
        from e2e.runner import running
        other = running(project / "Results")                # started outside the portal: a Teams request, run.ps1...
        if other and str(other.get("results") or "") not in self._ours():   # the portal's own runs queue in its lane
            raise ApiError(409, f"'{other.get('scenario')}' is running"
                                + (f" for {other['requested_by']}" if other.get("requested_by") else "")
                                + ": one run at a time (one SAP GUI)")
        mode = "dry" if body.get("mode") == "dry" else "run"
        # the steps the starter's persona does by hand (not checked), less those they chose to run automatically
        manual = self.manual_part(name, actor, auto=self.auto_steps_of(body, name), keep=True)
        # a live run starts only when nothing is missing (with this run's values, as the run will have them)
        found = studio.refuse_unchecked(name, {**body, "mode": mode, "values": values,
                                               "by_hand": (manual or {}).get("steps") or []})
        anyway = []
        if mode == "run":
            anyway = self.refuse_not_ready(studio, [name], body.get("run_anyway"))   # NEW-247, NEW-258
            reached = self.run_environments(body, [found])
            if approved:
                self.approved_run([name], body, reached)
            else:
                self.approval_for([name], body, actor, reached)
        results = self._run_folder(project / "Results", name)
        argv = [python_exe(self.paths.repo), "-m", "e2e", "run", str(path), "--results", str(results)]
        for row in rows_of(body.get("rows")):
            argv += ["--row", str(row)]
        if mode == "dry":
            argv.append("--dryrun")
        if body.get("from"):
            argv += ["--from", str(body["from"])]
        if body.get("until"):
            argv += ["--until", str(body["until"])]
        if body.get("browser") in ("headed", "headless"):
            argv += ["--browser", body["browser"]]
        if requested_by:
            argv += ["--requested-by", requested_by]
        environment = str(body.get("environment") or "").strip()
        if environment:
            argv += ["--environment", environment]
        beside = self._beside_params([name], rows_of(body.get("rows")))
        if beside:
            argv.append("--beside")
        if options:
            argv += ["--"] + options
        from e2e import api_steps
        from e2e.config import PLACES_ENV, own_places
        env = {"PYTHONPATH": str(INTELLIGENCE), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
               "E2E_PROJECT": str(project), api_steps.EDITION_ENV: self.edition, PLACES_ENV: json.dumps(own_places()), **run_environment(values)}
        if manual:          # the steps the starter's persona does by hand: the run pauses there for Continue
            from e2e import manual_steps
            env[manual_steps.ENV] = json.dumps({name: manual})
        from e2e import jobstate
        from qeip.auth import ACTOR
        heal_params, heal_folder = self._heal_of_run(body, mode, (self._content(name) or {}).get("steps") or [], env)
        # the run's record in its folder, before the queue may start it: the folder's runs list and dashboard know
        # it in either edition (its end rewrites it, keep_record)
        record = self._queued(scenario=name, mode=mode, status="RUNNING", started=time.time(), finished=None,
                              by=ACTOR.get() if actor == "local" else actor, results=str(results),
                              **({"requested_by": requested_by} if requested_by else {}))
        jobstate.save(record)
        try:
            job_id = self.runner.submit("e2e", self._with_earlier_runs(argv, [results]), cwd=project, env=env,
                                        title=f"{'Dry run' if mode == 'dry' else 'Run'} scenario {name}",
                                        params={"e2e_scenario": name, "mode": mode, "results": str(results),
                                                **({"from": str(body["from"])} if body.get("from") else {}),
                                                **({"until": str(body["until"])} if body.get("until") else {}),
                                                **({"browser": body["browser"]} if body.get("browser") in ("headed", "headless") else {}),
                                                **({"rows": str(body["rows"])} if body.get("rows") else {}),
                                                **({"environment": environment} if environment else {}),
                                                **heal_params,
                                                **beside,
                                                # the steps the starter does by hand: marked on the run's page
                                                **({"by_hand": manual["steps"], "by_hand_persona": manual["persona"]}
                                                   if manual else {}),
                                                # the names of this run's own values (never the values)
                                                **({"value_names": sorted(values)} if values else {})})
        except BaseException:
            shutil.rmtree(results, ignore_errors=True)       # refused: nothing of it is left
            if heal_folder:
                shutil.rmtree(heal_folder, ignore_errors=True)
            raise
        now = jobstate.load(results) or {}
        if now.get("status") == "RUNNING":                   # not ended yet (its end writes the record itself)
            jobstate.save({**now, "id": job_id})
        if values:          # kept in memory only, for "Rerun from the failure" while the platform runs
            with self._lock:
                self._values[folder_key(results)] = dict(values)
                while len(self._values) > 200:
                    self._values.pop(next(iter(self._values)))
        self.store.audit("job_started", job_id, after={"kind": "e2e", "scenario": name, "mode": mode,
                                                         "edition": self.edition,
                                                         **({"requested_by": requested_by} if requested_by else {}),
                                                         **({"values": sorted(values)} if values else {})},
                         actor=actor)
        self.audit_run_anyway(job_id, [name], anyway, actor, body if approved else None)
        return {"job": job_id, "results": str(results)}

    def _heal_of_run(self, body, mode, steps, env):
        """(params, folder) of a scenario run's standalone selfheal (NEW-74): its tick (body "selfheal", else the
        setting selfheal.enabled, as for a Run job: commands.selfheal_or_why). Ticked and set up: the env the run's
        framework steps load selfheal by (e2e/selfheal.py: the folder, the settings, one memory folder per project and
        framework, DEC-35) is put in env, and params names the run's own folder for the records. Else params says
        why not (the run's page shows it) and the run goes ahead; self-healing not installed on this server refuses it. A run that heals is counted as model use."""
        if self.commands is None:
            return {}, None
        if mode != "run":
            return {"selfheal": {"off": "a dry run opens no page"}}, None
        try:
            heal, why = self.commands.selfheal_or_why(body)
        except ValueError as exc:          # a tick that is not true or false
            raise ApiError(400, "validation failed", exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {})
        frameworks = list(dict.fromkeys(str(s["framework"]) for s in steps
                                        if isinstance(s, dict) and s.get("framework") and not s.get("disabled")))
        if heal and not frameworks:
            heal, why = None, "the scenario has no framework steps (only a framework's tests heal)"
        if heal:                            # a family whose map names no adapter: said, never silence
            from e2e import selfheal as loading
            known = self.studio().frameworks()
            why = loading.lacking([known[n].family for n in frameworks if n in known])
            heal = None if why else heal
        if not heal:
            return {"selfheal": {"off": why}}, None
        from qeip.auth import PROJECT
        from qeip.usage import QuotaReached
        if self.usage is not None:          # a ticked box never blocks a run: at the model limit, or while Claude's plan
            try:                            # limit holds, it runs without healing and says why
                self.usage.check("e2e", PROJECT.get(), uses_model=True)
            except QuotaReached as exc:
                return {"selfheal": {"off": exc.off_reason}}, None
        states = {fw: self.commands.selfheal_state(fw) for fw in frameworks}
        folder = self.commands.selfheal_folder()
        env["QE_E2E_SELFHEAL"] = json.dumps({
            "folder": heal["folder"], "python": heal["python"], "output": str(folder),
            "env": self.commands.selfheal_env(heal), "states": {fw: str(s) for fw, s in states.items()}})
        return {"selfheal": {"output": self.paths.rel(folder), "adapter": "scenario"}}, folder

    @staticmethod
    def _tick_of(entry):
        """The tick a run is started again with: ticked if it healed, unticked if it was unticked; any other reason it was
        off (not set up, the setting, the model limit) is worked out again."""
        from qeip.commands import NOT_TICKED
        entry = entry or {}
        if entry.get("output"):
            return {"selfheal": True}
        return {"selfheal": False} if entry.get("off") == NOT_TICKED else {}

    def selfheal(self, job_id):
        """What the standalone selfheal healed and proposes in a scenario run (the job's page card: the same as a Run
        job's, qeip/selfheal_runs.py); the run of the request's own project only."""
        from qeip import selfheal_runs
        job = self._own_run(job_id)
        return selfheal_runs.reports(self.paths, job, self.commands.selfheal({"selfheal": True}))

    def selfheal_decide(self, job_id, body, actor="local"):
        """Accept, reject or undo one of a scenario run's selfheal proposals (a Run job's rules: selfheal makes the
        change, Accept writes a patch unless the platform setting selfheal.write_files is on, the framework's files
        are never edited here); the run's own project, the right to run scenarios, audited."""
        from qeip import selfheal_runs
        from qeip.auth import ACTOR
        job = self._own_run(job_id)
        body = body if isinstance(body, dict) else {}
        try:
            heal, why = self.commands.selfheal_or_why({"selfheal": True})
        except ValueError as exc:                       # not installed on this server (NEW-83): the plain message
            raise ApiError(409, str(exc.args[0].get("selfheal") if exc.args and isinstance(exc.args[0], dict) else exc))
        if not heal:
            raise ApiError(409, why)
        try:
            result = selfheal_runs.decide(self.paths, job, heal, self.commands.selfheal_env(heal), body)
        except ValueError as exc:
            detail = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {"selfheal": str(exc)}
            raise ApiError(400, "validation failed", detail)
        selfheal_runs.meter(self.store, self.paths, job)    # a decision (describe) may have asked a model
        self.store.audit(f"selfheal_{body.get('decision')}", job_id,
                         after={"kind": "e2e", "report": body.get("report"), "proposal": body.get("proposal"),
                                "ok": result.get("ok"), "message": result.get("message")},
                         actor=ACTOR.get() if actor == "local" else actor)
        return result

    @_in_folder
    def run_matrix(self, name, body, actor="local"):
        """The same scenario over the chosen environments (body "environments") x data rows (body "matrix_rows"),
        opt-in (GAP-65): each combination is a run of its own (this class's run: its approval, its own check, its
        record, one job and one result folder). More combinations than the folder's MATRIX_MAX_RUNS are refused before
        any starts. A run that cannot start (refused, waiting for approval) is said in its entry and does not stop the
        others. {"matrix": [{environment, row, job, results | approval | error}], "job", "environments", "rows"}."""
        from e2e.server import matrix_cells, matrix_environments, matrix_limit, matrix_rows
        from qeip.environments import ApprovalNeeded, ApprovalNeedsSignIn
        environments = matrix_environments(body.get("environments"))
        rows = matrix_rows(body.get("matrix_rows"))
        cells = matrix_cells(environments, rows, matrix_limit(self.studio().config()))
        base = {k: v for k, v in body.items() if k not in ("environments", "matrix_rows", "rows")}
        out = []
        for environment, row in cells:
            entry = {"environment": environment or str(base.get("environment") or ""), "row": row}
            asked = {**base, **({"environment": environment} if environment else {}),
                     **({"rows": [row]} if row else ({"rows": body["rows"]} if body.get("rows") else {}))}
            try:
                started = self.run(name, asked, actor=actor)
                entry.update(job=started["job"], results=started["results"])
            except ApprovalNeeded as exc:
                entry.update(job=None, approval=exc.approval, message=exc.args[0]["approval"])
            except (ApprovalNeedsSignIn, ApiError) as exc:
                entry.update(job=None, error=str(exc.args[0] if exc.args else exc),
                             **({"not_ready": exc.detail["not_ready"]}
                                if isinstance(getattr(exc, "detail", None), dict) and exc.detail.get("not_ready") else {}))
            except Exception as exc:       # one combination's fault never hides the runs already started
                entry.update(job=None, error=f"could not start: {type(exc).__name__}: {exc}")
            out.append(entry)
        first = next((e["job"] for e in out if e.get("job")), None)
        return {"job": first, "matrix": out, "environments": environments or [], "rows": rows or []}

    @_in_folder
    def run_many(self, names, body, actor="local", approved=False):
        """Several scenarios as one job (a schedule's, GAP-27): those marked independent side by side (body
        "parallel": at most that many at once, e2e.runner.run_group), the others one after the other; each has its
        own run folder, listed with the others. One name: an ordinary run."""
        names = list(dict.fromkeys(n.strip() for n in names or [] if isinstance(n, str) and n.strip()))
        if not names:
            raise ApiError(400, "name the scenarios to run", {"scenarios": "a list of scenario names"})
        if len(names) == 1:
            return self.run(names[0], body, actor=actor, approved=approved)
        studio, project = self.studio(), self.project()
        from e2e.server import run_environment, scenario_path
        from e2e.runner import PARALLEL_MAX, running
        paths = []
        for name in names:
            path = scenario_path(name)
            if not path.is_file():
                raise ApiError(404, f"no scenario '{name}'")
            self.check_steps(studio, (self._content(name) or {}).get("steps") or [])
            self.check_persona(studio, name)
            paths.append(path)
        other = running(project / "Results")
        if other and str(other.get("results") or "") not in self._ours():    # the portal's own queue in its lane
            raise ApiError(409, f"'{other.get('scenario')}' is running: one run at a time in this folder")
        mode = "dry" if body.get("mode") == "dry" else "run"
        checks, anyway = [], []
        for name in names:
            try:
                checks.append(studio.refuse_unchecked(name, {**body, "mode": mode, "values": {}}))
            except ApiError as exc:
                if (exc.detail or {}).get("hosts"):         # DEC-07: which of the scenarios names the servers
                    raise ApiError(exc.status, f"Scenario '{name}': {exc.message}", exc.detail) from None
                raise
        if mode == "run":
            anyway = self.refuse_not_ready(studio, names, body.get("run_anyway"))    # NEW-247, NEW-258
            reached = self.run_environments(body, checks)
            if approved:
                self.approved_run(names, body, reached)
            else:
                self.approval_for(names, {k: v for k, v in body.items() if k != "scenarios"}, actor, reached)
        try:
            parallel = max(1, min(int(body.get("parallel") or 1), PARALLEL_MAX))
        except (TypeError, ValueError):
            raise ApiError(400, f"\"parallel\" is a number, 1 to {PARALLEL_MAX}")
        folders = [self._run_folder(project / "Results", name) for name in names]
        argv = [python_exe(self.paths.repo), "-m", "e2e", "run", *map(str, paths)]
        for folder in folders:
            argv += ["--results", str(folder)]
        argv += ["--parallel", str(parallel)] + (["--dryrun"] if mode == "dry" else [])
        environment = str(body.get("environment") or "").strip()
        if environment:
            argv += ["--environment", environment]
        beside = self._beside_params(names, [])
        if beside:
            argv.append("--beside")
        from e2e import api_steps
        from e2e.config import PLACES_ENV, own_places
        env = {"PYTHONPATH": str(INTELLIGENCE), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
               "E2E_PROJECT": str(project), api_steps.EDITION_ENV: self.edition, PLACES_ENV: json.dumps(own_places()), **run_environment({})}
        manual = {n: m for n in names for m in [self.manual_part(n, actor, auto=self.auto_steps_of(body, n), keep=True)] if m}
        if manual:          # each scenario's steps the starter's persona does by hand
            from e2e import manual_steps
            env[manual_steps.ENV] = json.dumps(manual)
        from e2e import jobstate
        from qeip.auth import ACTOR
        every_step = [s for n in names for s in ((self._content(n) or {}).get("steps") or [])]
        heal_params, heal_folder = self._heal_of_run(body, mode, every_step, env)
        by = ACTOR.get() if actor == "local" else actor
        for name, folder in zip(names, folders):
            jobstate.save(self._queued(scenario=name, mode=mode, status="RUNNING", started=time.time(), finished=None,
                                       by=by, results=str(folder)))
        try:
            job_id = self.runner.submit("e2e", self._with_earlier_runs(argv, folders), cwd=project, env=env,
                                        title=f"{'Dry run' if mode == 'dry' else 'Run'} scenarios {', '.join(names)}",
                                        params={"e2e_scenario": names[0], "e2e_scenarios": names, "mode": mode,
                                                "results": str(folders[0]), "results_all": [str(f) for f in folders],
                                                "parallel": parallel, **beside, **heal_params,
                                                **({"environment": environment} if environment else {})})
        except BaseException:
            for folder in folders:
                shutil.rmtree(folder, ignore_errors=True)
            if heal_folder:
                shutil.rmtree(heal_folder, ignore_errors=True)
            raise
        for folder in folders:
            now = jobstate.load(folder) or {}
            if now.get("status") == "RUNNING":
                jobstate.save({**now, "id": job_id})
        self.store.audit("job_started", job_id, after={"kind": "e2e", "scenarios": names, "mode": mode,
                                                         "parallel": parallel, "edition": self.edition}, actor=actor)
        self.audit_run_anyway(job_id, names, anyway, actor, body if approved else None)
        return {"job": job_id, "results": [str(f) for f in folders]}

    @_in_folder
    def report_again(self, folder):
        """NEW-269: a finished run's execution report made again from what the run kept (e2e.runner.report_again):
        nothing runs, and only the report's pages are written. Allowed as opening the run is: a run of the request's
        project (another project's is no run here)."""
        from e2e.runner import execution_report_page, report_again
        results = (self.project() / "Results").resolve()
        run_dir = (results / folder).resolve()
        if run_dir.parent != results or not run_dir.is_dir() or self._run_jobs([run_dir])[1]:
            raise ApiError(404, "no such run")
        try:
            pages = report_again(run_dir, self.studio().frameworks())
        except ValueError as exc:
            raise ApiError(409, str(exc))
        self.store.audit("run_report_again", run_dir.name, after={"kind": "e2e", "pages": len(pages)})
        page = execution_report_page(run_dir)
        return {"pages": len(pages),
                "execution": f"/api/e2e/results/{quote(page.relative_to(results).as_posix())}" if page else None}

    @_in_folder
    def rerun(self, folder, actor="local", run_anyway=None):
        """A failed run of the request's project again from its failed step (GAP-26): its data row, browser,
        environment and own values (those are kept only in memory: after a restart the person gives them again)."""
        from e2e.runner import first_failed_step
        results = (self.project() / "Results").resolve()
        run_dir = (results / folder).resolve()
        if results not in run_dir.parents or not run_dir.is_dir():
            raise ApiError(404, "no such run")
        jobs, others = self._run_jobs([run_dir])
        if others:
            raise ApiError(404, "no such run")              # another project's run
        job = jobs.get(folder_key(run_dir))
        try:
            data = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ApiError(409, "this run left no results to start again from: run the scenario again")
        if data.get("scenario"):
            self.check_persona(self.studio(), data["scenario"])
        first = first_failed_step(data)
        if not first or not first.get("step"):
            raise ApiError(409, "this run has no failed step to start again from")
        params = (job or {}).get("params") or {}
        values = self._values.get(folder_key(run_dir))
        names = params.get("value_names") or sorted((data.get("values") or {}))
        if names and values is None:
            raise ApiError(409, f"this run had values of its own ({', '.join(names)}), which are kept only while the "
                                "platform runs: start it from the Run tab and give them again", {"values": names})
        body = {"mode": "run", "rows": str(first.get("row") or 1), "from": first["step"],
                **({"until": params["until"]} if params.get("until") else {}),
                **({"browser": params["browser"]} if params.get("browser") else {}),
                **({"environment": params.get("environment") or data.get("environment")}
                   if params.get("environment") or data.get("environment") else {}),
                **({"values": values} if values else {}),
                # the run again is healed as the run was (a run before the tick existed: the setting decides)
                **self._tick_of(params.get("selfheal")),
                # a person's confirmation for this run only (NEW-258): never taken from the earlier run
                **({"run_anyway": run_anyway} if run_anyway else {})}
        out = self.run(data.get("scenario") or params.get("e2e_scenario") or "", body, actor=actor)
        return {**out, "from": first["step"], "row": first.get("row") or 1}

    @staticmethod
    def _queued(**fields):
        """The record a run keeps in its folder from being queued until its job's id is written (job.json): it names
        the project that queued it, so while it has no job yet the runs list, dashboard and earlier runs of another
        project (_run_jobs) leave it out, the folder owner's too (NEW-215)."""
        from qeip.projects import current
        pid = current()
        return {"id": QUEUED_ID, **fields, **({"project": pid} if pid else {})}

    def _with_earlier_runs(self, argv, folders):
        """argv with --earlier-runs: the runs of the Results folder a run queued for the request's project may reuse
        what earlier steps gave from (e2e.groups.last_values; NEW-215), written in its first run folder: the folder's
        runs now, without another project's (hidden_runs, the one rule of the runs list and the dashboard). A run
        that ends after this one was queued is not among them, so another project's never is. Unchanged with no
        project chosen (sign-in off): the run reuses from every run of the folder, as before."""
        from e2e.groups import newest_first, visible, write_earlier_runs
        from qeip.projects import current
        if not current():
            return argv
        root = Path(folders[0]).parent
        runs = [p for p in newest_first(root.glob("*-*")) if p.is_dir()]
        names = [p.name for p in visible(runs, self.hidden_runs)]
        extra = ["--earlier-runs", str(write_earlier_runs(folders[0], names))]
        at = argv.index("--") if "--" in argv else len(argv)        # before the options passed through to the steps
        return argv[:at] + extra + argv[at:]

    @staticmethod
    def _run_folder(root, name):
        """The run's folder in Results, made now: runs queued within the same second (side by side, ARC-08) each
        get their own."""
        root.mkdir(parents=True, exist_ok=True)
        for tried in range(1000):
            # named from its time; a second run in the same second takes the time to the millisecond
            folder = root / (f"{name}-{words().finer_time()}" if tried else f"{name}-{datetime.now():%Y%m%d-%H%M%S}")
            try:
                folder.mkdir()
                return folder
            except FileExistsError:
                time.sleep(0.001)
        raise ApiError(409, "too many runs of this scenario in one second")

    def job(self, job_id, since=0):
        """A portal job as the page polls it: RUNNING while queued or running, then PASS / FAIL; the scenario's
        steps (first poll), where the run is and each step's usual time (e2e.runner.run_progress)."""
        job = self.store.get_job(job_id)
        if not job or job.get("kind") != "e2e":
            raise ApiError(404, "no such run")
        self._seen_run(job)
        lines = []
        log = Path(job["log_path"]) if job.get("log_path") else None
        if log and log.is_file():
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        params = job.get("params") or {}
        status = STATUS.get(job["status"], "FAIL")
        if status != "RUNNING" and (Path(params.get("results") or "") / "STOP").is_file():
            status = "STOPPED"
        return {"id": job_id, "scenario": params.get("e2e_scenario"), "mode": params.get("mode"),
                "scenarios": params.get("e2e_scenarios") or None,       # a batch: every scenario of it, in order
                "status": status, "rc": job.get("exit_code"),
                "started": job.get("started_at"), "finished": job.get("ended_at"), "results": params.get("results"),
                "lines": lines[since:], "count": len(lines), "selfheal": params.get("selfheal"),
                "by_hand": {"steps": params["by_hand"], "persona": params.get("by_hand_persona") or ""}
                if params.get("by_hand") else None,
                **self._progress(params, since)}

    def stop(self, job_id, actor="local"):
        """A stop asked for: the running run stops itself (e2e.runner.request_stop: its log and reports are
        written); a job still queued is cancelled."""
        from e2e.runner import request_stop
        job = self.store.get_job(job_id)
        if not job or job.get("kind") != "e2e":
            raise ApiError(404, "no such run")
        self._seen_run(job)
        if job["status"] == "QUEUED":
            stopping = bool(self.runner.cancel(job_id))
        elif job["status"] == "RUNNING":
            stopping = request_stop((job.get("params") or {}).get("results") or "")
            if not stopping:                    # not started writing yet: ended as a portal job is
                stopping = bool(self.runner.cancel(job_id))
        else:
            return {"stopping": False, "status": STATUS.get(job["status"], "FAIL")}
        self.store.audit("job_cancelled", job_id, after={"kind": "e2e", "how": "stop"}, actor=actor)
        return {"stopping": stopping, "status": "RUNNING"}

    def checkpoints(self, job_id):
        """The manual checkpoints (e2e/checkpoint_steps.py) of a running run that wait for an answer (a batch: of
        each of its scenarios)."""
        from e2e import checkpoint_steps
        return self._waiting(job_id, checkpoint_steps.waiting,
                             ("step", "title", "message", "within", "on_timeout", "asked_at"))

    def _own_run(self, job_id):
        """The e2e job of the request's own project (another project's run is not found), of scenarios the request's
        persona sees (_seen_run)."""
        from qeip.auth import PROJECT
        job = self.store.get_job(job_id)
        if not job or job.get("kind") != "e2e" or (job.get("project") or "default") != (PROJECT.get() or "default"):
            raise ApiError(404, "no such run")
        return self._seen_run(job)

    def _seen_run(self, job):
        """The e2e job, unless one of its scenarios is outside the request's persona: then it is not found, as a
        hidden run is not listed (_persona_hidden)."""
        persona = self.persona()
        if persona is not None:
            params = job.get("params") or {}
            studio = self.studio()
            if not all(self.sees(studio, name, persona)
                       for name in params.get("e2e_scenarios") or [params.get("e2e_scenario")] if name):
                raise ApiError(404, "no such run")
        return job

    def decide(self, job_id, body, actor="local"):
        """A person confirms or rejects a manual checkpoint of a running run (GAP-64): body {"step", "decision":
        "confirm"|"reject", "note", "run": the run folder's name, optional}. The right to run scenarios (the route's
        permission), the run of the request's own project, running (a finished run takes no answer), a checkpoint
        that waits (one answered or timed out takes none), the first answer only; audited with who answered. A batch:
        the checkpoint of whichever of its scenarios waits at that step."""
        from e2e import checkpoint_steps
        from qeip.auth import ACTOR
        body = body if isinstance(body, dict) else {}
        job = self._own_run(job_id)
        if job["status"] != "RUNNING":
            raise ApiError(409, "this run is not running: it takes no answer")
        step, decision = body.get("step"), body.get("decision")
        if not isinstance(step, str) or decision not in checkpoint_steps.DECISIONS:
            raise ApiError(400, "validation failed", {"decision": "step, and decision confirm or reject"})
        who = ACTOR.get() if actor == "local" else actor
        run = body.get("run") if isinstance(body.get("run"), str) else None
        folder = next((results for _, results in self._run_folders(job, run)
                       if any(w.get("step") == step for w in checkpoint_steps.waiting(results))), None)
        if folder is None:
            raise ApiError(409, "no checkpoint of this run is waiting for an answer: it has been answered or "
                                "its time is up")
        try:
            written = checkpoint_steps.decide(folder, step, decision, who, body.get("note"))
        except checkpoint_steps.CheckpointError as exc:
            raise ApiError(409, str(exc))
        if not written:
            raise ApiError(409, "this checkpoint has been answered already")
        self.store.audit("checkpoint_decided", job_id, after={"kind": "e2e", "step": step, "decision": decision,
                                                              "note": str(body.get("note") or "")[:500]}, actor=actor)
        return {"decided": decision, "step": step}

    @_in_folder
    def _progress(self, params, since):
        from e2e.runner import run_progress
        from e2e.server import scenario_path
        studio = self.studio()
        try:
            return run_progress(scenario_path(params.get("e2e_scenario") or ""), studio.frameworks(),
                                params.get("results") or "", steps=not since, hidden=self.hidden_runs)
        except Exception:  # noqa: BLE001 - the console is still shown
            return {}

    def keep_record(self, job, status):
        """The run's record in its folder at its end (e2e/jobstate.py), and its console beside it."""
        from e2e import jobstate
        params = job.get("params") or {}
        folder = Path(params.get("results") or "")
        if not params.get("results") or not folder.is_dir():
            return
        log = Path(job.get("log_path") or "")
        if log.is_file():
            try:
                shutil.copyfile(log, folder / jobstate.CONSOLE)
            except OSError:
                pass
        record = jobstate.load(folder) or {"id": job["id"], "scenario": params.get("e2e_scenario"),
                                           "mode": params.get("mode"), "results": str(folder)}
        record.update(id=job["id"], status=status, finished=job.get("ended_at") or time.time(), rc=job.get("exit_code"),
                      started=record.get("started") or job.get("started_at"),
                      by=record.get("by") or job.get("started_by"))
        jobstate.save(record)

    def finish_run(self, job):
        """run.json of the run into the job's summary, and an event for the feed; the run's record in its folder.
        A job of several scenarios (run_many): each one's, and the job's summary lists them."""
        params = job.get("params") or {}
        if params.get("results_all"):
            runs = []
            for name, folder in zip(params.get("e2e_scenarios") or [], params["results_all"]):
                one = dict(job, params={**params, "e2e_scenario": name, "results": folder, "results_all": None})
                runs.append({"scenario": name, "results": folder, **(self._finish_one(one, event=False) or {})})
            status = "STOPPED" if any(r.get("status") == "STOPPED" for r in runs) else \
                "FAIL" if any(r.get("status") != "PASS" for r in runs) else "PASS"
            summary = {"scenarios": runs, "status": status, "parallel": params.get("parallel"),
                       "failed_steps": sum(r.get("failed_steps") or 0 for r in runs)}
            self.store.update_job(job["id"], summary=summary)
            self.store.event("scenario_run", f"{job.get('title')}: {status} ("
                             + ", ".join(f"{r['scenario']} {r.get('status') or 'FAIL'}" for r in runs) + ")",
                             severity="info" if status == "PASS" else "warning", ref=job["id"])
            return summary
        return self._finish_one(job)

    def _finish_one(self, job, event=True):
        params = job.get("params") or {}
        summary_file = Path(params.get("results") or "") / "run.json"
        try:
            data = json.loads(summary_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            if event:
                self.store.update_job(job["id"], summary={"note": f"run.json not read: {exc}"})
            self.keep_record(job, "STOPPED" if job.get("status") == "CANCELLED" else "FAIL")
            return None if event else {"status": "STOPPED" if job.get("status") == "CANCELLED" else "FAIL"}
        from e2e.runner import first_failed_step
        steps = [s for row in data.get("rows", []) for s in row.get("steps", []) if s.get("status") != "SKIPPED"]
        summary = {"scenario": params.get("e2e_scenario"), "mode": params.get("mode"),
                   "results": params.get("results"), "steps": len(steps),
                   "failed_steps": data.get("failed_steps", 0),
                   "status": "STOPPED" if data.get("stopped") else "PASS" if not data.get("failed_steps") else "FAIL"}
        first = first_failed_step(data)
        if first:                                   # what failed, in words, and the screenshot of the failure
            summary["first_failure"] = {**first, "screenshot": self._result_link(params.get("results"),
                                                                                 first.get("screenshot"))}
        self.keep_record(job, summary["status"])
        if params.get("mode") == "run":         # NEW-247: its test steps are later runs of the built tests
            try:
                checked = self.record_passes(params.get("e2e_scenario"), data, Path(params.get("results") or "").name)
            except Exception as exc:  # noqa: BLE001 - the run's own summary is kept whatever the record does
                checked, summary["checked_note"] = None, f"later runs of its tests not kept: {exc}"[:300]
            if checked:
                summary["checked"] = checked
        if not event:
            return summary
        self.store.update_job(job["id"], summary=summary)
        if first and first.get("no"):           # the event says what failed, in words (UX-19)
            why = f": step {first['no']} {first['title'] or first['step']}: {first['reason']}"
        else:
            why = f": {first['reason']}" if first else ""
        self.store.event("scenario_run", f"{job.get('title')}: {summary['status']} "
                                         f"({summary['steps'] - summary['failed_steps']} of {summary['steps']} steps)"
                                         f"{why[:400]}",
                         severity="info" if summary["status"] == "PASS" else "warning", ref=job["id"])
        return summary

    def _built_steps(self, studio, name):
        """[(step, its framework's root)] of a scenario (qeip/later_runs.py); [] when it cannot be read."""
        from e2e.config import ConfigError, load_scenario
        from e2e.server import scenario_path
        try:
            frameworks = studio.frameworks()
            scenario = load_scenario(scenario_path(name or ""), frameworks)
        except (ApiError, ConfigError, OSError, ValueError):
            return []
        return [(step, getattr(frameworks.get(step.framework), "root", None)) for step in scenario.steps]

    def refuse_not_ready(self, studio, names, run_anyway=None):
        """NEW-247: a live run is not started while a test it runs passed before and failed on its latest run (422
        naming each, with the step and what varied); a test checked once goes ahead - its run is the second pass.
        NEW-258: a person's confirmation (run_anyway: the held-back tests' names they were shown) lets this one run
        start; it must name every test held now, and never outlives the request. Returns the held tests the
        confirmation let through ([] when none was held)."""
        from qeip import later_runs
        try:
            confirmed = later_runs.confirmed_names(run_anyway)
        except ValueError as exc:
            raise ApiError(400, str(exc), {"run_anyway": "invalid"})
        held = [t for name in names for t in later_runs.not_ready(
            self.paths.generated, later_runs.scenario_files(self._built_steps(studio, name)))]
        if held and later_runs.unconfirmed(held, confirmed):
            raise ApiError(422, later_runs.refusal_text(held), {"not_ready": held})
        return held

    def audit_run_anyway(self, job_id, names, held, actor, approved_body=None):
        """NEW-258: who started a run although tests were held back, and which (the job's row says the rest).
        NEW-265: a run that waited for an approval says both: who confirmed it (kept with the request by the server)
        and who approved it (set by the server when the approval was given)."""
        if held:
            who = {}
            if approved_body is not None:
                who = {k: str(approved_body[k]) for k in WHO_KEYS if approved_body.get(k)}
            self.store.audit("run_anyway", job_id, after={
                "kind": "e2e", "scenarios": names, "edition": self.edition, **who,
                "tests": [{k: t[k] for k in ("test", "why", "step", "keyword", "varying") if t.get(k)} for t in held]},
                actor=actor)

    @_in_folder
    def record_passes(self, name, data, run=None):
        """NEW-247: a live run's test steps that passed or failed, in every data row, kept as a run of the project's
        built tests they ran (qeip/later_runs.record): [{"test", "state", "ready", "held_back"}]. run: the run's
        results folder - the run is kept once, whether the portal's finish hook or the platform's pass over the run
        folders (keep_finished_runs) gets to it first (NEW-259, NEW-262)."""
        from qeip import later_runs
        files = later_runs.scenario_files(self._built_steps(self.studio(), name))
        outcomes = [(files[entry["id"]], entry.get("status"), (entry.get("error") or {}).get("keyword"))
                    for row in (data or {}).get("rows") or [] for entry in row.get("steps") or []
                    if entry.get("id") in files]
        held_back = later_runs.second_pass().held_back
        return [{"test": test, "state": s["state"], "ready": s["ready"], "held_back": held_back(s)}
                for test, s in later_runs.record(self.paths.generated, outcomes, by=f"scenario {name}",
                                                  run=run or None).items()]

    KEEP_RUNS_EVERY_S = 60

    def keep_finished_runs(self, now=None, force=False):
        """NEW-262: every finished live run in each project's results folder is kept, once, as a later run of the
        built tests it ran - by the platform on a timer (the scheduler's look), never by a person's read. This covers
        runs the portal did not start (the project's run.ps1, the workbook), which no finish hook of the portal
        sees, and a run however old (not only the newest 30 of the runs list). A run counts once: in this process
        (_kept_runs) and in the test's own record by the run's folder (second_pass's seen list). Returns how many
        runs were handed to the record."""
        import time as _time
        from qeip.auth import PROJECT
        now = _time.time() if now is None else now
        if not force and now - getattr(self, "_kept_at", 0) < self.KEEP_RUNS_EVERY_S:
            return 0
        self._kept_at = now
        count = 0
        for project in self._projects():
            if project.get("archived"):
                continue
            mark = PROJECT.set(project.get("id"))
            try:
                count += self._keep_project_runs()
            except Exception:  # noqa: BLE001 - one project's folder never stops the others or the scheduler
                pass
            finally:
                PROJECT.reset(mark)
        return count

    @_in_folder
    def _keep_project_runs(self):
        from e2e.groups import newest_first, visible
        done = self.__dict__.setdefault("_kept_runs", set())
        results = self.project() / "Results"
        folders = list(reversed(newest_first(results.glob("*-*")))) if results.is_dir() else []   # oldest first: in order
        count = 0
        for folder in visible(folders, self.hidden_runs):    # only this project's runs (NEW-215): its built tests
            key = (str(self.paths.generated), self.project().as_posix(), folder.name)
            if key in done or not folder.is_dir():
                continue
            try:
                data = json.loads((folder / "run.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):                    # going on, or a broken file: looked at again later
                continue
            if not isinstance(data, dict) or not data.get("finished"):
                continue
            done.add(key)
            if data.get("dry") or data.get("stopped") or not data.get("scenario"):
                continue
            try:
                self.record_passes(data.get("scenario"), data, folder.name)
                count += 1
            except Exception:  # noqa: BLE001 - looked at again on the next pass
                done.discard(key)
        return count

    def _result_link(self, results, path):
        """/api/e2e/results/<run folder>/<path> of a file of a run (results: the run's folder), or None."""
        if not path or not results or ".." in Path(str(path)).parts:
            return None
        from urllib.parse import quote
        return f"/api/e2e/results/{quote(Path(results).name)}/{quote(str(path))}"   # a run's folder is in Results

    def _run_jobs(self, runs):
        """({folder key: job}, {folder keys of another project's runs}) of these run folders of the request's
        scenario folder (SEC-43). Each run's portal job is read by the id its record keeps (job.json, written when
        the run is queued and when it ends), whatever its age (NEW-204: never from a list of the newest jobs); it
        counts only when it names that folder, so a record cannot borrow another run's job. A run of another
        project's job is that project's; a run whose job is not found (started outside the portal, or its record
        gone) is the folder's owning project's only (_owner), never every project that works in the folder."""
        from e2e import jobstate
        from qeip.projects import DEFAULT, current
        ids, queued = {}, {}
        for run in runs:
            record = jobstate.load(run)
            if record and isinstance(record.get("id"), str):
                ids[folder_key(run)] = record["id"]
                if record["id"] == QUEUED_ID and record.get("project"):    # its job not written yet (_queued)
                    queued[folder_key(run)] = record["project"]
        stored = self.store.get_jobs(ids.values()) if ids else {}
        jobs = {}
        for key, job_id in ids.items():
            job = stored.get(job_id)
            params = (job or {}).get("params") or {}
            named = list(params.get("results_all") or []) + [params.get("results")]
            if job and job.get("kind") == "e2e" and any(f and folder_key(f) == key for f in named):
                jobs[key] = job
        pid = current()
        if not pid:                                     # no project chosen (sign-in off): the folder's runs, all
            return jobs, set()
        others = {key for key, job in jobs.items() if (job.get("project") or DEFAULT) != pid}
        jobless = [folder_key(run) for run in runs if folder_key(run) not in jobs]
        if jobless and self._owner() != pid:
            others.update(jobless)
        others.update(key for key, project in queued.items() if key not in jobs and project != pid)
        return jobs, others

    def hidden_runs(self, runs):
        """The names of these run folders that are another project's runs (_run_jobs: the one rule), left out of
        the runs list, the dashboard and each figure read from the folder's runs (NEW-215; e2e.groups.visible).
        None with no project chosen (sign-in off): every run of the folder is shown."""
        from qeip.projects import current
        runs = [Path(r) for r in runs]
        if not current() or not runs:
            return set()
        others = self._run_jobs(runs)[1]
        return {r.name for r in runs if folder_key(r) in others} | self._persona_hidden(runs)

    def _owner(self):
        """The project that owns the request's scenario folder: Default when it is the folder Default works in
        (Default held it before projects: refused_folder), else the earliest made project whose own setting names
        it (folder_owner); None: none."""
        from qeip.projects import DEFAULT
        folder = self.project()
        default = self.folder_of(DEFAULT)
        if default and folder_key(default) == folder_key(folder):
            return DEFAULT
        return folder_owner(self._projects(), self.paths.resolve, folder)

    @_in_folder
    def runs(self, scenario=None, latest=False, requested_by=None):
        """The folder's runs, each with who started it (its portal job, when the portal ran it) and who asked for
        it (requested_by: a Teams user...)."""
        result = self.studio().runs(scenario, latest=latest, requested_by=requested_by, hidden=self.hidden_runs)
        results = self.project() / "Results"
        folders = {run.get("folder"): results / unquote(run.get("folder") or "") for run in result["runs"]}
        jobs = self._run_jobs(folders.values())[0]
        jobs_of = {name: jobs.get(folder_key(folder)) for name, folder in folders.items()}
        for run in result["runs"]:
            job = jobs_of[run.get("folder")]
            if run.get("status") == "RUNNING" and job and job.get("status") not in ("QUEUED", "RUNNING"):
                # its record still says RUNNING, the queue says it ended (the platform stopped while it ran)
                from e2e import jobstate
                run.update(status="STOPPED" if job.get("status") == "CANCELLED" else "FAIL", interrupted=True,
                           failed=1, first_failure={"row": None, "no": None, "step": "", "title": "", "framework": "",
                                                    "reason": jobstate.INTERRUPTED, "screenshot": None})
            run["by"] = job.get("started_by") if job else run.get("by")
            run["job"] = job.get("id") if job else None
            for key in ("log", "report", "execution", "console"):
                if run.get(key):
                    run[key] = "/api/e2e" + run[key]
            for step in run.get("detail") or []:
                if step.get("screenshot"):
                    step["screenshot"] = "/api/e2e" + step["screenshot"]
            if (run.get("first_failure") or {}).get("screenshot"):
                run["first_failure"]["screenshot"] = "/api/e2e" + run["first_failure"]["screenshot"]
        return result

    def result_file(self, rel, req=None):
        """A file of the project's Results (rel: <run folder>/<path>). A log, report or SVG can hold script: it opens
        sandboxed, apart from the portal's session; asked for in a signed-in session (req), such a page is redirected
        to its run folder's results link, where the run's pages open each other (NEW-188, result_links.py)."""
        from qeip.log_files import require_logs_in
        from qeip.result_links import content_type, result_response
        folder = (self.project() / "Results").resolve()
        target = (folder / rel).resolve()
        if folder not in target.parents or not target.is_file():
            raise ApiError(404, "no such file")
        run = folder / target.relative_to(folder).parts[0]
        # NEW-189: a run another project's job started is not this project's (as the run list and the build and
        # framework results routes: SEC-43), and a log-like file needs the logs right (SEC-62), judged by the name
        # asked for and by the file it opens, below the run's folder
        if self._run_jobs([run])[1]:
            raise ApiError(403, "that run belongs to another project", {"project": "other"})
        user = getattr(req, "user", None) if req is not None else None
        if run != target:
            require_logs_in(user, run, target.relative_to(run).as_posix(), raw=str(rel))
        links = getattr(self, "result_links", None)
        if req is not None and links is not None and run != target:
            return links.respond(req, run, target.relative_to(run).as_posix(), RESULTS_ROUTE)
        return result_response(target, content_type(target))

    # ---------------- routes ----------------

    def register(self, router):
        builder = self

        class Prefixed:
            """The e2e server's routes, under /api/e2e."""
            def add(self, method, pattern, handler):
                router.add(method, "/api/e2e" + pattern[len("/api"):], builder._wrap(method, pattern, handler))

        from e2e.server import register as register_e2e
        self.studio_proxy = _StudioProxy(self)
        register_e2e(Prefixed(), self.studio_proxy)
        def start(req, name):
            body = req.json() or {}
            from e2e.server import matrix_environments
            if matrix_environments(body.get("environments")) or body.get("matrix_rows"):
                return started(lambda: self.run_matrix(name, body))
            return started(lambda: self.run(name, body))

        def batch(req):
            body = req.json() or {}
            names = body.get("scenarios")
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise ApiError(400, "scenarios: a list of scenario names", {"scenarios": "invalid"})
            # one after the other: the list's batch is a sequence (side by side is a schedule's choice)
            keep = {k: body[k] for k in ("mode", "run_anyway", "auto_steps") if k in body}
            return started(lambda: self.run_many(names, {**keep, "parallel": 1}))

        def started(go):
            from qeip.environments import ApprovalNeeded, ApprovalNeedsSignIn
            try:
                return go()
            except ApprovalNeedsSignIn as exc:  # approval while sign-in is off (SEC-59): refused with the reason
                raise ApiError(400, str(exc))
            except ApprovalNeeded as exc:       # its environment needs approval (GAP-22): the request waits
                from qeip.web import Response
                return Response(json.dumps({"job": None, "approval": exc.approval,
                                            "message": exc.args[0]["approval"]}), status=202)
        router.add("POST", "/api/e2e/scenarios/{name}/run", self._wrap("POST", "run", start))
        router.add("POST", "/api/e2e/runs/batch", self._wrap("POST", "run", batch))
        router.add("GET", "/api/e2e/jobs/{job_id}",
                   self._wrap("GET", "job", lambda req, job_id: self.job(job_id, int(req.arg("since", "0") or 0))))
        router.add("POST", "/api/e2e/jobs/{job_id}/stop", self._wrap("POST", "run", lambda req, job_id: self.stop(job_id)))
        router.add("GET", "/api/e2e/jobs/{job_id}/checkpoints",
                   self._wrap("GET", "job", lambda req, job_id: self.checkpoints(job_id)))
        # the steps a persona does by hand: set up by the project's administrators, Continue by the run's starter
        router.add("GET", "/api/e2e/scenarios/{name}/manual", self._wrap(
            "GET", "/api/scenarios/{name}/manual", lambda req, name: self.manual_view(self.studio(), name)))
        router.add("PUT", "/api/e2e/scenarios/{name}/manual/{persona}", self._wrap(
            "PUT", "/api/scenarios/{name}/manual", lambda req, name, persona: self.manual_save(
                self.studio(), name, persona, req.json() or {})))
        router.add("PUT", "/api/e2e/scenarios/{name}/my-steps", self._wrap(     # the person's own: Manual or Auto
            "PUT", "/api/scenarios/{name}/my-steps", lambda req, name: self.my_steps_save(name, req.json() or {})))
        router.add("GET", "/api/e2e/jobs/{job_id}/manual",
                   self._wrap("GET", "job", lambda req, job_id: self.manual_waiting(job_id)))
        router.add("POST", "/api/e2e/jobs/{job_id}/continue",
                   self._wrap("POST", "run", lambda req, job_id: self.proceed(job_id, req.json() or {})))
        router.add("POST", "/api/e2e/jobs/{job_id}/checkpoint",
                   self._wrap("POST", "run", lambda req, job_id: self.decide(job_id, req.json() or {})))
        router.add("GET", "/api/e2e/self-healing", self._wrap(
            "GET", "job", lambda req: {"default": self.settings.get("selfheal.enabled") is not False}))   # the tick's start
        router.add("GET", "/api/e2e/jobs/{job_id}/selfheal",
                   self._wrap("GET", "job", lambda req, job_id: self.selfheal(job_id)))
        router.add("POST", "/api/e2e/jobs/{job_id}/selfheal/decide",
                   self._wrap("POST", "run", lambda req, job_id: self.selfheal_decide(job_id, req.json() or {})))
        router.add("POST", "/api/e2e/runs/{folder}/rerun",
                   self._wrap("POST", "run", lambda req, folder: self.rerun(
                       unquote(folder), run_anyway=(req.json() or {}).get("run_anyway"))))
        router.add("POST", "/api/e2e/runs/{folder}/report",
                   self._wrap("POST", "run", lambda req, folder: self.report_again(unquote(folder))))
        router.add("GET", RESULTS_ROUTE, self._wrap("GET", "results", lambda req, rel: self.result_file(rel, req)))
        # the scenario folder's administration (platform administrators; FolderAdmin audits its changes)
        router.add("GET", "/api/e2e/admin/frameworks",
                   self._wrap("GET", "admin", lambda req: self.folder_admin().frameworks()))
        router.add("PUT", "/api/e2e/admin/frameworks",
                   self._wrap("PUT", "admin", lambda req: self.folder_admin().save_frameworks(req.json() or {})))
        router.add("GET", "/api/e2e/admin/settings",
                   self._wrap("GET", "admin", lambda req: self.folder_admin().settings()))
        router.add("PUT", "/api/e2e/admin/settings", self._wrap(
            "PUT", "admin", lambda req: self.folder_admin().save_settings((req.json() or {}).get("changes") or {})))
        # the project's frameworks and where each person keeps them (FEA-15)
        router.add("GET", "/api/e2e/my-frameworks", self._wrap("GET", "mine", lambda req: self.my_frameworks()))
        router.add("POST", "/api/e2e/my-frameworks/check",
                   self._wrap("POST", "mine", lambda req: self.check_place(req.json() or {})))
        router.add("PUT", "/api/e2e/my-frameworks/{name}",
                   self._wrap("PUT", "mine", lambda req, name: self.save_place(name, req.json() or {})))
        router.add("POST", "/api/e2e/my-frameworks/{name}/remove",
                   self._wrap("POST", "mine", lambda req, name: self.remove_place(name)))
        router.add("PUT", "/api/e2e/project-frameworks", self._wrap(
            "PUT", "admin", lambda req: self.save_project_frameworks(req.json() or {})))

    # ---------------- my frameworks (FEA-15) ----------------

    def allowed_places(self):
        """The folders an administrator lets people keep frameworks in ([]: any)."""
        value = self.settings.get("scenario.framework_places") or []
        return [str(v).strip() for v in (value if isinstance(value, list) else [value]) if str(v).strip()]

    def my_frameworks(self):
        """The project's frameworks (name, kind) and where this person reads each from: "mine" (their own place),
        "project" (the project's folder in frameworks.json) or "missing" (not set up by them yet). Only the
        project's frameworks (allowed: the same rule as the library and the steps) are listed."""
        from e2e import families, places
        from e2e.config import read_json
        folder = self.project()
        file = folder / "frameworks.json"
        entries = (read_json(file, "Framework settings").get("frameworks") or {}) if file.is_file() else {}
        loaded = self.studio().frameworks() if entries else {}
        unset = getattr(loaded, "unset", {})
        pid, person = self.person()
        mine = self.mine.of(pid, person)
        allowed = self.allowed(self.studio()) if entries else None
        rows = []
        for name, entry in entries.items():
            entry = {"path": entry} if isinstance(entry, str) else dict(entry or {})
            fw = loaded.get(name)
            if fw and allowed is not None and name not in allowed:
                continue        # not one of the project's frameworks (Administration › Projects)
            kind = fw.kind if fw else unset.get(name) or entry.get("type") or ""
            rows.append({"name": name, "kind": kind, "kind_label": places.label(kind),
                         "project_path": str((folder / entry["path"]).resolve()) if entry.get("path") else "",
                         "mine": mine.get(name), "uses": fw.place if fw else "missing",
                         "found": bool(fw and fw.root.is_dir())})
        return {"frameworks": rows, "places": places.listed(), "allowed": self.allowed_places(),
                "kinds": [{"id": k, "label": places.label(k)} for k in families.names()], "person": person}

    def save_project_frameworks(self, body):
        self.folder_admin().save_project_frameworks(body)
        return self.my_frameworks()

    def _framework_kind(self, name):
        found = next((f for f in self.my_frameworks()["frameworks"] if f["name"] == name), None)
        if found is None:
            raise ApiError(404, f"the project has no framework '{name}'")
        return found["kind"]

    def check_place(self, body):
        """Whether a place holds the project's framework `name` and may be used (nothing saved)."""
        from e2e import places
        kind = self._framework_kind(str(body.get("name") or ""))
        return places.check(body.get("place"), body.get("path"), kind, self.allowed_places())

    def save_place(self, name, body):
        """The person's own place of a framework: saved only when it holds that framework (400 saying why not)."""
        from e2e import places
        found = places.check(body.get("place"), body.get("path"), self._framework_kind(name), self.allowed_places())
        if not found["ok"]:
            raise ApiError(400, found["message"], {"path": found["message"]})
        pid, person = self.person()
        path = str(body.get("path")).strip()
        self.mine.save(pid, person, name, body["place"], path)
        self.store.audit("my_framework_saved", name, after={"place": body["place"], "path": path, "project": pid,
                                                            "edition": self.edition})
        return self._mine_now()

    def _mine_now(self):
        """My frameworks as they are after a change of the person's places (the request began with the old ones)."""
        from e2e.config import with_places
        with with_places(self.my_places()):
            return self.my_frameworks()

    def remove_place(self, name):
        """The person's own place of a framework forgotten: the project's folder again (or not set up)."""
        pid, person = self.person()
        if self.mine.remove(pid, person, name):
            self.store.audit("my_framework_removed", name, after={"project": pid, "edition": self.edition})
        return self._mine_now()

    def _wrap(self, method, pattern, handler):
        from e2e.config import ConfigError, with_places, within_project
        from e2e.secret_columns import masked_scenario

        scenario_write = method in WRITES and pattern.startswith("/api/scenarios") and "/testdata" not in pattern

        def call(req, **kw):
            folder = self.project()
            # this request's folder and the person's own framework places; other requests keep theirs
            with within_project(folder), with_places(self.my_places()):
                try:
                    studio = self.studio()
                    if kw.get("name") and pattern.startswith("/api/scenarios/{name}"):
                        self.check_persona(studio, kw["name"])
                    if (method, pattern) == ("PUT", "/api/scenarios/{name}"):
                        from e2e.server import to_content
                        content, _ = to_content((req.json() or {}).get("scenario") or {})
                        self.check_steps(studio, content.get("steps") or [])
                    # the audit keeps the scenario with its typed secrets hidden (SCN-C): the audit is a log
                    hide = lambda c: masked_scenario(c, studio.declared_args)   # noqa: E731
                    before = hide(self._content(kw.get("name"))) if scenario_write and kw.get("name") else None
                    out = self.in_project(studio, pattern, handler(req, **kw))
                    if (method, pattern) == ("GET", "/api/scenarios") and isinstance(out, dict):
                        persona = self.persona()
                        if persona is not None:
                            out = {**out, "scenarios": [{**s, **({"by_hand": hand} if hand else {})}
                                                        for s in out.get("scenarios") or []
                                                        if self.sees(studio, s.get("name"), persona)
                                                        for hand in [self.by_hand_view(s.get("name"))]],
                                   "persona": {"id": persona["id"], "name": persona["name"]}}
                    if (method, pattern) == ("GET", "/api/scenarios/{name}") and isinstance(out, dict):
                        hand = self.by_hand_view(kw["name"])     # the person's own steps: marked, Manual or Auto at Run
                        if hand:
                            out = {**out, "by_hand": hand}
                        persona = self.persona()                 # a persona's user: no Copy or Delete on the page
                        if persona is not None:
                            out = {**out, "persona": {"id": persona["id"], "name": persona["name"]}}
                    if (method, pattern) == ("GET", "/api/scenarios/{name}/check"):
                        from e2e.server import without_by_hand      # the page's Check as the run's start checks
                        # the steps chosen to run automatically, for this check: "," then their ids ("," alone: none;
                        # a blank value would be dropped from the query); not asked: the person's remembered choice
                        asked = req.arg("auto", None)
                        auto = None if asked is None else [i for i in asked.split(",") if i]
                        out = without_by_hand(out, (self.manual_part(kw["name"], "local", auto=auto) or {}).get("steps"))
                    name = (out.get("name") if isinstance(out, dict) else None) or kw.get("name")
                    self._manual_follows(method, pattern, kw.get("name"), out)
                    after = hide(self._content(name)) if scenario_write and not (isinstance(out, dict) and "deleted" in out) else None
                except ConfigError as exc:
                    raise ApiError(422, str(exc))
            if method in WRITES and pattern not in ("run", "admin", "mine", "/api/state", "/api/duplicates",
                                                    "/api/scenarios/{name}/manual",
                                                    "/api/scenarios/{name}/my-steps"):  # audited by projects.py
                # the scenario as it was and as it is (a copy: the new one; a delete: the one deleted)
                self.store.audit("scenario_" + _verb(method, pattern), name or pattern,
                                 before=before, after={"kind": "e2e", "project": str(folder), "edition": self.edition,
                                                       **({"scenario": after} if after else {}),
                                                       **({"from": kw["name"]} if kw.get("name") and name != kw["name"] else {})})
            return out
        return call


def first_run(folder):
    """A folder that is to become a scenario project: it is there, and its frameworks.json is missing or names no
    framework yet. Its screens say what to do first (the builder's 409 {"project": "frameworks"}, BUG-46)."""
    folder = Path(folder)
    if not folder.is_dir():
        return False
    file = folder / "frameworks.json"
    if not file.is_file():
        return True
    try:
        content = json.loads(file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(content, dict) and content.get("frameworks") in ({}, None, [])


def _verb(method, pattern):
    """The audit word of a write route: /api/scenarios/{name}/testdata/upload -> testdata_upload."""
    if (method, pattern) == ("POST", "/api/scenarios"):
        return "created"
    words = [w for w in pattern.split("/") if w and not w.startswith("{") and w not in ("api", "scenarios")]
    return "_".join(words) or "saved"


class _StudioProxy:
    """The e2e server's handlers call studio.<method>: the Studio of the project in use (it may change)."""
    def __init__(self, builder):
        self._builder = builder

    def __getattr__(self, name):
        if name in ("runs", "hidden_runs"):            # another project's runs are not listed or counted (NEW-215)
            return getattr(self._builder, name)
        if name == "frameworks_file":
            return None
        return getattr(self._builder.studio(), name)

