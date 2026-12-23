"""The Scenario Builder's API: the routes of the scenario screens, registered by the VALIQE platform under /api/e2e
(qeip/e2e_bridge.py) in both editions - inside full VALIQE and as the Scenario Builder edition (python -m e2e serve,
qeip/editions.py). Behind it is the same code as the runner and the workbook (workbook.py, runner.py), across the
frameworks of the project's frameworks.json. Sign-in, roles, the audit, notifications and the run queue are the
platform's (ARC-26): runs, their progress and stopping are the bridge's routes.

A scenario on the page is a list of items, one per keyword or test, as the Builder sheet has rows:
    {id, framework, type: Keyword | Test, name, args: [...], assign, data: {}, variables: {}, capture: {},
     environment, identifier, notes, skip: [{no, keyword}] (a test: its lines left out),
     from: "Tests/x.robot" (a keyword call taken out of that test suite)}
Items with the same id, one under the other, are one step (keywords in one test, one login); a step's data,
variables, capture, environment and identifier are on its first item.

API (JSON, under /api/e2e on the platform):
    GET  /api/context                          frameworks, settings
    GET  /api/library[?refresh=1]              every test and keyword (read again when a framework file changed)
    GET  /api/scenarios                        the saved scenarios
    POST /api/scenarios                        {name, description}: a new, empty scenario
    GET  /api/scenarios/{name}                 the scenario as items
    PUT  /api/scenarios/{name}                 {scenario, updated}: saved (renamed when its name changed)
    POST /api/scenarios/{name}/copy | /delete  a copy; deleted (kept in Results/Deleted Scenarios)
    POST /api/state                            {scenario}: its steps, and what each needs, with what can fill it
    POST /api/duplicates                       {scenario}: saved scenarios repeating it; GET: among all saved ones
    GET  /api/scenarios/{name}/plan            the data flow (the runner's plan)
    GET  /api/scenarios/{name}/preview[?environment=]   the saved scenario's plan as a tree: steps in order, branches and
                                               loops, each step's stage and environment (e2e/plan_tree.py, GAP-65)
    GET  /api/scenarios/{name}/testdata        the columns it needs from outside, and its data sheet's rows
    PUT  /api/scenarios/{name}/testdata        {rows}: the data sheet written (TEST_DATA_FORMAT of config.json)
    POST /api/scenarios/{name}/testdata/set    {column, value}: one column of the data sheet, in every row
    GET  /api/scenarios/{name}/testdata/download?format=excel|json   the data sheet to fill in
    POST /api/scenarios/{name}/testdata/upload {file, content (base64)}: a filled-in sheet (.xlsx / .json) saved as
                                               the scenario's data sheet
    GET  /api/scenarios/{name}/check?rows=1,3&from=&until=&environment=   the check before a run: every step of
                                               every chosen data row planned (files, frameworks, values, secrets,
                                               references), in the run's environment when one is chosen
    GET  /api/environments                     the project's environments a run can be given (GAP-26)
    GET  /api/step-kinds                       the step kinds (e2e/step_kinds.py): their schemas, for the page's palette
    POST /api/step-kinds/{name}/check          {"settings"}: the settings a form made, checked (nothing saved)
    GET  /api/scenarios/{name}/export          the scenario as a file (GAP-26)
    POST /api/scenarios/import                 {file, name?, replace?}: an exported scenario into this folder
                                               (409 {clash}: a scenario of that name is there)
    GET  /api/scenarios/{name}/validation      the missed-step messages (e2e/step_checks.py), also in the answers of
                                               PUT /api/scenarios/{name} and of its check
    POST /api/scenarios/{name}/validation/dismiss {id, dismissed}: a message dismissed (or shown again)
    POST /api/scenarios/{name}/validation/add  {id}: the message's fix applied (its known step added, or its value
                                               re-linked to the column the test reads)
    GET  /api/runs?scenario=&requested_by=     the runs in Results, newest first (requested_by: of who asked for them)
    GET  /api/dashboard?days=&scenario=&mode=  the dashboard of the folder's runs (e2e/metrics.py)
    GET  /api/aliases, POST /api/aliases       remembered matches (one field: written into fields.json)
    GET  /api/fields, PUT /api/fields          the same fields of every scenario (fields.json), and the columns the
                                               frameworks read and write (to choose from)
"""
import base64
import json
import re
import shutil
import threading
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from e2e import config as settings
from e2e import families
from e2e import hidden
from e2e import safefile
from e2e import datasheet
from e2e.secret_columns import is_secret, kept_secrets, masked_row, masked_scenario
from e2e import step_kinds
from e2e import versions
from e2e import workbook as wb
from qeip.web import ApiError, Response

RUN_WORDS = ("run_options", "without_browser")   # the family maps' Run wording a scenario's screens show

STEP_FIELDS = ("data", "variables", "capture")
EXPORT_KIND = "VALIQE scenario"       # the "kind" of an exported scenario file (GAP-26)
OWN_KEYS = ("dismissed", "relinked")  # kept from the file by a save: messages dismissed, moved names confirmed


def project():
    """The scenario folder of this call (the request's, e2e.config.within_project)."""
    return settings.project_folder()


def scenario_path(name):
    problem = versions.name_problem(name)            # "." / "..", a trailing dot too (BUG-81)
    if problem:
        raise ApiError(400, problem, {"name": "invalid"})
    return project() / "Scenarios" / f"{name}.json"


def lines(values):
    return "\n".join(f"{k} = {v}" for k, v in (values or {}).items())


# ---------------------------------------------------------------- scenario <-> items

def page_title(kind, value):
    """The title the page shows for a step of a registry kind that has none of its own."""
    if kind.name == "checkpoint":
        return f"Confirm: {value.get('message', '')}" if isinstance(value, dict) else "Confirm"
    if kind.name == "wait":
        return f"Wait for {value} seconds"
    if kind.name == "api" and isinstance(value, dict):
        return f"{str(value.get('method') or 'GET').upper()} {value.get('url', '')}"
    try:
        return kind.title_of(value)
    except (KeyError, TypeError, ValueError):
        return kind.label


def to_items(content):
    """The page's items of a scenario (JSON content)."""
    items = []
    for step in content.get("steps", []):
        common = {"id": step.get("id", ""), "framework": step.get("framework", ""),
                  "data": dict(step.get("data", {})), "variables": dict(step.get("variables", {})),
                  "capture": dict(step.get("capture", {})), "environment": step.get("environment", ""),
                  "identifier": step.get("identifier", ""), "notes": step.get("comment", ""),
                  "disabled": bool(step.get("disabled"))}
        rules = {k: step[k] for k in settings.RUN_RULES if step.get(k) and step.get(k) != "main"}
        if rules:                       # retry, wait until, stage, an API call (GAP-27): kept as they are when the
            common["rules"] = rules     # page saves
        kind = step_kinds.of_entry(step)
        if kind is not None:                # wait, checkpoint, API, database...: the registry's kinds (ARC-58)
            common["rules"]["title"] = step.get("title") or ""
            items.append({**common, "type": kind.label, "framework": "", "args": [], "assign": "",
                          "name": step.get("title") or page_title(kind, step[kind.key])})
            continue
        if step.get("test"):
            suite = re.sub(r"\.robot$", "", step["test"], flags=re.I)
            for number, test in enumerate(step.get("tests") or ["*"]):
                item = dict(common) if number == 0 else {"id": common["id"], "framework": common["framework"],
                                                         "disabled": common["disabled"]}
                item.update(type="Test", name=f"{suite}{wb.TEST_SEPARATOR}{test}", args=[], assign="",
                            skip=wb.skip_items((step.get("skip") or {}).get(test)))
                items.append(item)
            continue
        calls = step.get("keywords") or [{k: step[k] for k in ("keyword", "args", "assign", "from") if k in step}]
        for number, call in enumerate(calls):
            call = {"keyword": call} if isinstance(call, str) else call
            item = dict(common) if number == 0 else {"id": common["id"], "framework": common["framework"],
                                                     "disabled": common["disabled"]}
            item.update(type="Keyword", name=call.get("keyword", ""), args=list(call.get("args", [])),
                        assign=call.get("assign", ""), **({"from": call["from"]} if call.get("from") else {}))
            items.append(item)
    return items


def to_rows(items):
    """The Builder's rows of the page's items (what workbook.py converts and checks)."""
    rows = []
    for index, item in enumerate(items):
        row = {"Step ID": item.get("id", ""), "Framework": item.get("framework", ""), "Type": item.get("type", ""),
               "Test / Keyword": item.get("name", ""), "Save Result As": item.get("assign", "") or "",
               "Data": lines(item.get("data")), "Variables": lines(item.get("variables")),
               "Capture": lines(item.get("capture")), "Environment": item.get("environment", "") or "",
               "Identifier": item.get("identifier", "") or "", "Notes": item.get("notes", "") or "", "_row": index,
               "Skip": item.get("skip") or [], "From": item.get("from", "") or "",
               "Disabled": "Yes" if item.get("disabled") else "", "_rules": item.get("rules") or {}}
        for number, arg in enumerate(item.get("args") or [], 1):
            row[f"Arg {number}"] = "" if arg is None else str(arg)
        rows.append(row)
    return rows


def fields_of(scenario):
    return {"Scenario Name": scenario.get("name", ""), "Description": scenario.get("description", ""),
            "Tags": ", ".join(scenario.get("tags", [])),
            "Stop On Failure": "No" if scenario.get("stop_on_failure") is False else "Yes",
            "Scenario Data": lines(scenario.get("data")), "Shared": lines(scenario.get("shared"))}


def to_content(scenario):
    """(JSON content, messages) of the page's scenario; an empty scenario can be saved."""
    content, messages = wb.builder_to_scenario(fields_of(scenario), to_rows(scenario.get("items", [])))
    messages = [m for m in messages if m[1] != "steps"]          # "no steps": a new scenario has none yet
    return content, messages


def as_dicts(sheet):
    columns, rows = sheet
    return [r if isinstance(r, dict) else dict(zip(columns, r)) for r in rows]


def rows_of(value):
    """Data row numbers of a request: a list ([1, 3]) or a text ("1,3"); [] for every row."""
    if isinstance(value, (list, tuple)):
        items = value
    else:
        items = re.findall(r"\d+", str(value or ""))
    out = []
    for item in items:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            raise ApiError(400, f"rows: data row numbers, not '{item}'")
    return out


def run_request(body):
    """(values, requested_by) of a run request: values a {column: text} object ({} when not given), requested_by
    a name ("" when not given); ApiError 400 when either has the wrong shape."""
    values = body.get("values") or {}
    if not isinstance(values, dict) or not all(isinstance(k, str) and k.strip() for k in values) \
            or not all(v is None or isinstance(v, (str, int, float, bool)) for v in values.values()):
        raise ApiError(400, "values: an object of column -> value", {"values": "invalid"})
    requested_by = body.get("requested_by") or ""
    if not isinstance(requested_by, str) or len(requested_by) > 200:
        raise ApiError(400, "requested_by: a name (at most 200 characters)", {"requested_by": "invalid"})
    return {k.strip(): "" if v is None else str(v) for k, v in values.items()}, requested_by.strip()


MATRIX_MAX_RUNS = 25            # runs one matrix run starts at most (config.json MATRIX_MAX_RUNS)


def matrix_limit(config):
    """The most runs one matrix run may start: config.json's MATRIX_MAX_RUNS (default MATRIX_MAX_RUNS)."""
    value = (config or {}).get("MATRIX_MAX_RUNS", MATRIX_MAX_RUNS)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else MATRIX_MAX_RUNS


def _row(text):
    """The data row a request asks for (?row=N, default 1)."""
    try:
        return max(1, int(text or 1))
    except (TypeError, ValueError):
        raise ApiError(400, "row: a data row number (1 is the first row)", {"row": "invalid"})


def matrix_environments(value):
    """The environments of a matrix run (GAP-65): a list of names, each once; None when it is not asked for (no
    list), ApiError 400 when the list is wrong. How many runs it makes is checked by matrix_cells."""
    if value is None or value == []:
        return None
    if not isinstance(value, list) or not all(isinstance(e, str) and e.strip() and len(e.strip()) <= 100 for e in value):
        raise ApiError(400, "environments: a list of environment names", {"environments": "invalid"})
    return list(dict.fromkeys(e.strip() for e in value))


def matrix_rows(value):
    """The data rows of a matrix run: a list of row numbers (1 = first), each once; None when not asked for."""
    if value is None or value == []:
        return None
    if not isinstance(value, list) or not all(isinstance(r, int) and not isinstance(r, bool) and r >= 1 for r in value):
        raise ApiError(400, "matrix_rows: a list of data row numbers (1 is the first row)", {"matrix_rows": "invalid"})
    return list(dict.fromkeys(value))


def matrix_cells(environments, rows, limit):
    """The runs of a matrix run: [(environment or None, row or None)], environments in the order given, each over
    the rows in the order given (an axis not chosen counts once, as None). ApiError 400 above the limit."""
    cells = [(e, r) for e in (environments or [None]) for r in (rows or [None])]
    if len(cells) > limit:
        raise ApiError(400, f"a matrix run starts at most {limit} runs: {len(environments or [None])} environment(s) x "
                            f"{len(rows or [None])} data row(s) is {len(cells)}; choose fewer "
                            "(the limit is MATRIX_MAX_RUNS in the folder's settings)", {"matrix": "too many"})
    return cells


def run_environment(values):
    """The environment variables that give a run its values (none when there are none)."""
    from e2e.runner import VALUES_ENV
    return {VALUES_ENV: json.dumps(values, ensure_ascii=False)} if values else {}


def messages_of(messages):
    return [{"level": m[0], "where": m[1], "message": m[2]} for m in messages]


# ---------------------------------------------------------------- the scenario screens' work


def without_by_hand(found, by_hand):
    """A run's check without the problems of the steps a person does by hand (e2e/manual_steps.py): what they need is
    not checked, a person does them. The one place both the run's start and the page's Check leave them out."""
    by_hand = set(by_hand or ())
    if not by_hand or not isinstance(found, dict) or not found.get("problems"):
        return found
    kept = [p for p in found["problems"] if p.get("step") not in by_hand]
    return found if len(kept) == len(found["problems"]) else {**found, "problems": kept, "ok": not kept}


class Studio:
    edition = None          # the edition serving it (qeip/editions.py), for the screens its messages name
    hidden_runs = None      # every run of the folder is the folder's (on the platform: another project's are not)
    """The scenario screens' work in one scenario folder (the bridge keeps one per folder). Runs are not here: they
    are jobs of the platform's run queue (qeip/e2e_bridge.py)."""

    def __init__(self, frameworks_file=None, hidden_frameworks=None):
        self.frameworks_file = frameworks_file
        self.hidden = hidden_frameworks or hidden.shared      # the platform gives its own (e2e/hidden.py)
        self.lock = threading.Lock()
        self.catalog = None                 # (stamp, items, messages)
        self.crawl = None                   # the platform's crawl graphs (qeip/crawl_graphs.py), for step_checks

    def frameworks(self):
        """frameworks.json's frameworks. None yet (a new folder: no file, or one naming none): 409 with
        detail.project "frameworks", which the page turns into its first-run screen (BUG-46)."""
        path = Path(self.frameworks_file or project() / "frameworks.json")
        if not path.is_file() or _names_none(path):
            raise ApiError(409, "No automation frameworks yet: the scenarios' steps come from the frameworks that "
                                "frameworks.json names. An administrator adds them on Frameworks.",
                           {"project": "frameworks"})
        return settings.load_frameworks(self.frameworks_file)

    def config(self):
        return settings.settings()

    # ---------------- catalog ----------------

    def stamp(self, frameworks):
        """What the catalog was read from: frameworks.json and, per framework, what its family's adapter reads (its
        test files and their times)."""
        parts = [str(self.frameworks_file or project() / "frameworks.json")]
        for name, fw in frameworks.items():
            parts.append(f"{name}:{fw.kind}:{fw.root}:{fw.adapter.stamp(fw)}:{fw.ignore}")
        path = Path(parts[0])
        parts.append(str(path.stat().st_mtime if path.is_file() else 0))
        return "|".join(parts)

    def library(self, refresh=False):
        frameworks = self.frameworks()
        stamp = self.stamp(frameworks)
        with self.lock:
            if refresh or self.catalog is None or self.catalog[0] != stamp:
                items, messages = wb.catalog_items(frameworks)
                self.catalog = (stamp, items, messages)
            _, items, messages = self.catalog
        gone = set(self.hidden.names(frameworks))
        # a hidden framework (Administration › Frameworks) offers no steps for new use: its items stay, marked, so a
        # scenario that already uses one still finds its step and says the framework is hidden
        return {"items": [{**i, "hidden": True} if i.get("framework") in gone else i for i in items],
                "messages": messages_of(messages),
                "frameworks": [n for n, f in frameworks.items() if f.root.is_dir() and n not in gone],
                "hidden_frameworks": sorted(gone),
                # what the Run tab says of each family of the folder's frameworks (NEW-207: words are the maps')
                "families": families.screen_words(RUN_WORDS, {f.kind for f in frameworks.values()})}

    # ---------------- scenarios ----------------

    def list(self):
        """The scenarios."""
        rows = []
        gone = set(self.hidden.names(self.frameworks()))
        for item in as_dicts(wb.scenario_list(self.frameworks())["Scenarios"]):
            file = project() / "Scenarios" / f"{item['Scenario']}.json"
            frameworks = [f for f in str(item.get("Frameworks", "")).split(", ") if f]
            rows.append({"name": item["Scenario"], "description": item.get("Description", ""),
                         "steps": item.get("Steps", 0), "frameworks": frameworks,
                         "hidden_frameworks": [f for f in frameworks if f in gone],
                         "test_data": item.get("Test Data", ""), "updated": file.stat().st_mtime})
        dupes = {}
        for d in wb.duplicates(self.frameworks()):
            dupes.setdefault(d["Scenario"], d)
            dupes.setdefault(d["Match"], {**d, "Match": d["Scenario"]})
        for row in rows:
            row["duplicate"] = dupes.get(row["name"])
        return {"scenarios": sorted(rows, key=lambda r: -r["updated"])}

    def create(self, body):
        name = (body.get("name") or "").strip()
        path = scenario_path(name)
        if path.exists():
            raise ApiError(409, f"a scenario '{name}' exists already", {"name": "exists"})
        content = {"name": name, "description": body.get("description", ""), "steps": []}
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        versions.keep(path, content, "created")
        return {"name": name}

    def missing_frameworks(self, content):
        """SCN-G: the frameworks the scenario's steps name that frameworks.json no longer has (sorted). Such a scenario
        is read-only: a step of it must never be bound to another framework's keyword of the same name."""
        named = {s.get("framework") for s in (content.get("steps") if isinstance(content, dict) else None) or []
                 if isinstance(s, dict) and s.get("framework")}
        return sorted(named - set(self.frameworks()))

    def declared_args(self, framework, keyword):
        """The argument specs a framework's keyword declares (its catalog's, as the data flow reads them); [] when
        the framework or keyword is unknown."""
        try:
            fw = self.frameworks().get(framework)
        except ApiError:
            return []
        if fw is None or not keyword:
            return []
        found = wb.shared(fw.root, keywords=fw.keywords).locate(keyword)
        return found[0].arguments if found else []

    def get(self, name, reveal=True):
        """reveal: whether the asker sees secrets (sees_secrets); else the secrets typed into the scenario are hidden
        (SCN-C), and saving such a copy keeps the stored values (kept_secrets)."""
        path = scenario_path(name)
        if not path.is_file():
            raise ApiError(404, f"no scenario '{name}'")
        content = settings.read_json(path, "Scenario")
        if not reveal:
            content = masked_scenario(content, self.declared_args)
        return {"name": path.stem, "description": content.get("description", ""), "tags": content.get("tags", []),
                "stop_on_failure": content.get("stop_on_failure", True), "data": content.get("data", {}),
                "shared": content.get("shared", {}), "items": to_items(content), "updated": path.stat().st_mtime,
                "missing_frameworks": self.missing_frameworks(content),
                "hidden_frameworks": sorted({i.get("framework") for i in content.get("steps") or []
                                             if isinstance(i, dict)} & set(self.hidden.names(self.frameworks()))),
                **{k: content[k] for k in settings.SCENARIO_KEPT if content.get(k)}}

    def save(self, name, body):
        old = scenario_path(name)
        scenario = body.get("scenario") or {}
        if not old.is_file():
            raise ApiError(404, f"no scenario '{name}'")
        if body.get("updated") is not None and abs(old.stat().st_mtime - float(body["updated"])) > 0.001:
            raise ApiError(409, "the scenario was changed elsewhere since it was opened: open it again")
        content, messages = to_content(scenario)
        self.check_step_environments(content.get("steps"))
        kept = settings.read_json(old, "Scenario")
        content = kept_secrets(content, kept)          # a place sent back hidden keeps its stored secret (SCN-C)
        lost = self.missing_frameworks(kept)
        if lost:
            raise ApiError(409, f"the scenario names the framework(s) {', '.join(lost)}, which frameworks.json no longer "
                                "has: it is read-only, so no step is bound to another framework's keyword. Add the "
                                "framework again, or make a new scenario", {"frameworks": lost})
        gone = set(self.hidden.names(self.frameworks()))
        if gone:                      # a hidden framework (Administration › Frameworks): no new steps of it
            had = {(s.get("id"), s.get("framework")) for s in (kept.get("steps") if isinstance(kept, dict) else None) or []
                   if isinstance(s, dict)}
            fresh = sorted({s.get("framework") for s in content.get("steps") or []
                            if isinstance(s, dict) and s.get("framework") in gone
                            and (s.get("id"), s.get("framework")) not in had})
            if fresh:
                raise ApiError(400, f"the framework(s) {', '.join(fresh)} are hidden (Administration › Frameworks): "
                                    "a hidden framework offers no new steps; steps already in the scenario stay",
                               {"frameworks": fresh})
        content.pop("relinked", None)               # confirmed only by a Re-link (with_fix), never by a save
        for key in OWN_KEYS:                        # NEW-253: a save neither confirms a moved name nor takes it back
            if isinstance(kept, dict) and kept.get(key):
                content[key] = kept[key]
        for key in settings.SCENARIO_KEPT:                        # branches and loops... as they were (GAP-27)
            if isinstance(kept, dict) and kept.get(key) and key not in scenario:
                content[key] = kept[key]
            elif scenario.get(key):
                content[key] = scenario[key]
            elif key in scenario:                  # sent empty: the last one was removed on the page
                content.pop(key, None)
        if content.get("flow"):                # the kept branches and loops name steps: all must still be there (BUG-77)
            ids = [s.get("id") or f"step{n}" for n, s in enumerate(content.get("steps") or [], 1)
                   if isinstance(s, dict)]
            try:
                settings._flow(content["flow"], ids, "the flow")
            except settings.ConfigError as error:
                raise ApiError(422, f"the scenario cannot be saved, its branches and loops do not fit its steps "
                                    f"({error}): change the branches and loops, or put the step back")
        new = scenario_path(content.get("name", ""))
        errors = [m for m in messages if m[0] == "ERROR"]
        if errors:
            raise ApiError(422, "the scenario cannot be saved: " + "; ".join(f"{m[1]}: {m[2]}" for m in errors),
                           {m[1]: m[2] for m in errors})
        if new != old and new.exists():
            raise ApiError(409, f"a scenario '{new.stem}' exists already", {"name": "exists"})
        new.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if new != old:
            versions.moved(old.stem, new.stem)                   # its versions go with it
        versions.keep(new, content, "saved" if new == old else f"saved as {new.stem} (was {old.stem})")
        if new != old:
            old.unlink()
            for ext in (".json", ".xlsx"):                     # its data sheet goes with it
                data = project() / "Test Data" / f"{old.stem}{ext}"
                if data.is_file() and not (project() / "Test Data" / f"{new.stem}{ext}").exists():
                    data.rename(project() / "Test Data" / f"{new.stem}{ext}")
        problems, checked = [], None
        if content["steps"]:
            checked = wb.checked(content, self.frameworks(), self.config())
            problems = checked[1]
        return {"name": new.stem, "updated": new.stat().st_mtime, "messages": messages_of(messages + problems),
                "duplicates": wb.duplicates(self.frameworks(), content),
                **self.validation(new.stem, content, checked)}

    # ---------------- validation: missed steps (e2e/step_checks.py) ----------------

    def validation(self, name, content=None, checked=None):
        """The saved scenario's validation messages (content: as just saved; checked: its wb.checked)."""
        from e2e import step_checks
        if content is None:
            path = scenario_path(name)
            if not path.is_file():
                raise ApiError(404, f"no scenario '{name}'")
            content = settings.read_json(path, "Scenario")
        return step_checks.validate(content, self.frameworks(), self.config(), checked=checked, crawl=self.crawl)

    def _message(self, name, body):
        found = next((m for m in self.validation(name)["validation"] if m["id"] == body.get("id")), None)
        if found is None:
            raise ApiError(404, "no such validation message on this scenario now: open it again")
        return found

    def _write(self, name, content, note="saved"):
        path = scenario_path(name)
        path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        versions.keep(path, content, note)
        return {"name": name, "updated": path.stat().st_mtime, **self.validation(name, content)}

    # ---------------- versions, requirement and defect links (GAP-27) ----------------

    def _existing(self, name):
        path = scenario_path(name)
        if not path.is_file():
            raise ApiError(404, f"no scenario '{name}'")
        return settings.read_json(path, "Scenario")

    def versions(self, name):
        self._existing(name)
        return {"name": name, "versions": versions.listed(name)}

    def version(self, name, version_id):
        try:
            return {"name": name, "id": version_id, "content": versions.content(name, version_id)}
        except versions.NoVersion:
            raise ApiError(404, f"no version '{version_id}' of '{name}'")

    def compare(self, name, a, b=None):
        self._existing(name)
        try:
            return versions.compare(name, a or "current", b or "current")
        except versions.NoVersion as missing:
            raise ApiError(404, f"no version {missing} of '{name}'")

    def restore(self, name, version_id):
        """An earlier version back as the scenario (itself a save: the version it replaces is kept too)."""
        self._existing(name)
        try:
            content = versions.content(name, version_id)
        except versions.NoVersion:
            raise ApiError(404, f"no version '{version_id}' of '{name}'")
        content = dict(content, name=name)
        return self._write(name, content, f"restored the version of {version_id}")

    def links(self, name, body):
        """Saves the scenario's requirement and defect links: {requirements: [...], defects: [...]}."""
        content = self._existing(name)
        for kind in settings.LINK_KINDS:
            if kind in body:
                try:
                    found = settings.links(body.get(kind), kind, kind)
                except settings.ConfigError as error:
                    raise ApiError(422, str(error), {kind: str(error)})
                if found:
                    content[kind] = found
                else:
                    content.pop(kind, None)
        if "data_reservation" in body:     # how a run holds its data rows (GAP-27)
            try:
                found = settings.data_reservation(body["data_reservation"], "data_reservation")
            except settings.ConfigError as error:
                raise ApiError(422, str(error), {"data_reservation": str(error)})
            if found and found != {"take": settings.TAKES[0]}:
                content["data_reservation"] = found
            else:
                content.pop("data_reservation", None)
        if "independent" in body:          # runs side by side with other independent scenarios
            if not isinstance(body["independent"], bool):
                raise ApiError(422, "\"independent\" is true or false", {"independent": "true or false"})
            if body["independent"]:
                content["independent"] = True
            else:
                content.pop("independent", None)
        out = self._write(name, content, "links changed" if set(body) & set(settings.LINK_KINDS) else
                          "independent" if content.get("independent") else "not independent")
        return {**out, **{k: content.get(k, []) for k in settings.LINK_KINDS},
                "independent": bool(content.get("independent")),
                "data_reservation": content.get("data_reservation") or {}}

    def dismiss(self, name, body):
        """{id, dismissed: true | false}: a validation message dismissed (kept in the scenario), or shown again."""
        message = self._message(name, body)
        content = settings.read_json(scenario_path(name), "Scenario")
        dismissed = [d for d in content.get("dismissed") or [] if d != message["id"]]
        if body.get("dismissed", True):
            dismissed.append(message["id"])
        content["dismissed"] = dismissed
        return self._write(name, content)

    def add_step(self, name, body):
        """{id}: a validation message's fix, asked for by the person: its known step added to the scenario (its keyword
        call), or the step's value re-linked to the column its test reads (NEW-128)."""
        from e2e import step_checks
        message = self._message(name, body)
        if not message.get("fix"):
            raise ApiError(409, "this message has no fix VALIQE can apply by itself. It can re-link a value to its column or rebuild the test, "
                           "and you can choose another test for the step")
        content = settings.read_json(scenario_path(name), "Scenario")
        return self._write(name, step_checks.with_fix(content, message["fix"]))

    def copy(self, name):
        source = self.get(name)
        from qeip.name_words import words
        target = words().with_word(f"{name} (copy)", lambda c: scenario_path(c).exists())   # a clash gets a word, never a counter
        content = settings.read_json(scenario_path(name), "Scenario")
        content["name"] = target
        scenario_path(target).write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        versions.keep(scenario_path(target), content, f"copied from {name}")
        return {"name": target, "from": source["name"]}

    def delete(self, name, with_data=True):
        path = scenario_path(name)
        if not path.is_file():
            raise ApiError(404, f"no scenario '{name}'")
        keep = project() / "Results" / "Deleted Scenarios"
        keep.mkdir(parents=True, exist_ok=True)
        stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
        shutil.move(str(path), keep / f"{name}-{stamp}.json")
        versions.removed(name, keep, stamp)             # its versions go with it: a new one of its name starts afresh
        if with_data:                                  # its test data sheet, of every extension, goes to the bin too
            for old in datasheet.all_sheets(project() / "Test Data", path.stem):
                shutil.move(str(old), keep / f"{name}-{datetime.now():%Y%m%d-%H%M%S}-data{old.suffix}")
        return {"deleted": name, "kept": str(keep)}

    # ---------------- what the steps need ----------------

    def state(self, body):
        scenario = body.get("scenario") or {}
        rows = to_rows(scenario.get("items", []))
        if not rows:
            return {"steps": [], "needs": [], "messages": []}
        sheets = wb.state_of(fields_of(scenario), rows, self.frameworks(), self.config())
        return {"steps": as_dicts(sheets["Steps"]), "needs": as_dicts(sheets["Needs"]),
                "messages": messages_of(sheets["Messages"][1])}

    def duplicates(self, body=None):
        frameworks = self.frameworks()
        if body is None:
            return {"pairs": wb.duplicates(frameworks)}
        content, _ = to_content(body.get("scenario") or {})
        return {"matches": wb.duplicates(frameworks, content) if content["steps"] else []}

    def check_step_environments(self, steps):
        """A step may name an environment other than its run's (GAP-65), but one the project has: ApiError 422 naming
        the step and the environments there are. Not checked while the project lists none (nothing to compare to)."""
        try:
            known = {e["name"] for e in self.environments()["environments"]}
        except ApiError:                    # no frameworks to read yet: the run's own check says so (BUG-46)
            return
        if not known:
            return
        lower = {k.lower() for k in known}
        bad = [(s.get("id") or f"step {n}", str(s["environment"]).strip()) for n, s in enumerate(steps or [], 1)
               if isinstance(s, dict) and str(s.get("environment") or "").strip()
               and str(s["environment"]).strip().lower() not in lower]
        if bad:
            raise ApiError(422, "; ".join(f"step '{i}' runs in environment '{e}', which this project does not have"
                                          for i, e in bad) + f" (it has: {', '.join(sorted(known))})",
                           {"environment": [e for _, e in bad]})

    def preview(self, name, environment=None, row=1):
        """The saved scenario's plan as a tree to read (GAP-65, e2e/plan_tree.py); nothing is run. Each step also
        carries what the planner (the one a run uses, e2e.planning.plan_scenario) plans for it with data row
        `row`: the values it takes, its errors and warnings."""
        from e2e import plan_tree
        if not scenario_path(name).is_file():
            raise ApiError(404, f"no scenario '{name}'")
        try:
            scenario = settings.load_scenario(scenario_path(name), self.frameworks())
        except settings.EmptyScenario as error:
            return {"scenario": name, "environment": environment or "", "steps": [], "environments": [], "count": 0,
                    "message": str(error)}
        except settings.ConfigError as error:
            raise ApiError(409, str(error), {"scenario": "invalid"})
        environment = (environment or "").strip() or None
        from e2e.planning import plan_json, plan_scenario
        try:
            planned = plan_json(scenario, *plan_scenario(scenario, self.frameworks(), self.config(), row=row,
                                                         environment=environment))
        except ValueError as error:                 # a row the data does not have
            return {**plan_tree.tree(scenario, environment), "row": row, "rows": 0, "problem": str(error),
                    "matrix_limit": matrix_limit(self.config())}
        tree = plan_tree.tree(scenario, environment, planned["steps"])
        tree.update(row=row, rows=planned["rows"], data=planned["data"], matrix_limit=matrix_limit(self.config()),
                    errors=sum(len(s["errors"]) for s in planned["steps"]),
                    warnings=sum(len(s["warnings"]) for s in planned["steps"]),
                    left_out=[s["id"] for s in planned["steps"] if s["disabled"]])
        return tree

    def plan(self, name):
        sheets, rc = wb.check(self.frameworks(), self.config(), name=scenario_path(name).stem)
        return {"plan": as_dicts(sheets["Data Plan"]) if "Data Plan" in sheets else [],
                "messages": messages_of(sheets["Messages"][1]), "ok": rc == 0}

    # ---------------- test data ----------------

    def test_data(self, name, reveal=True):
        """reveal False: secret columns' values hidden (a person who may not edit the test data)."""
        from e2e.runner import FIRST, data_needs
        config = self.config()
        try:
            scenario = settings.load_scenario(scenario_path(name), self.frameworks())
        except settings.EmptyScenario as error:      # a new scenario: no steps, so no data needed yet (BUG-46)
            fmt = datasheet.extension(config.get("TEST_DATA_FORMAT", "json"))
            return {"file": f"{scenario_path(name).stem}{fmt}", "exists": False,
                    "format": "excel" if fmt == ".xlsx" else "json", "columns": [], "rows": [{}], "defaults": {},
                    "secrets_hidden": not reveal, "version": "", "empty": True, "message": str(error)}
        existing, scenario_rows, needed = data_needs(scenario, self.frameworks(), config)
        values = datasheet.read_rows(existing, config.get("DATA_DELIMITER", ",")) if existing else []
        # the frameworks' format: Environment and Identifier first (empty: each step's own are used)
        columns = list(dict.fromkeys(list(FIRST) + list(needed) + [c for row in values for c in row]))
        fmt = (existing.suffix if existing else datasheet.extension(config.get("TEST_DATA_FORMAT", "json")))
        return {"file": existing.name if existing else f"{name}{fmt}", "exists": existing is not None,
                "format": "excel" if fmt == ".xlsx" else "json",
                "columns": [{"name": c, "needed_by": needed.get(c, []) or (["any step without its own (optional)"]
                                                                          if c in FIRST else []),
                             "needed": c in needed} for c in columns],
                "rows": (values if reveal else [masked_row(v) for v in values]) or [{}],
                "defaults": {k: v for k, v in (scenario_rows[0] if scenario_rows else {}).items() if not is_secret(k)},   # SCN-C: a secret column has no example, whoever looks
                "secrets_hidden": not reveal,
                "version": safefile.version(existing) if existing else ""}

    def save_test_data(self, name, body, target=None):
        from e2e.runner import _requirements
        current = self.test_data(name)
        rows = [{k: v for k, v in row.items() if k} for row in body.get("rows") or [{}]] or [{}]
        columns = [c["name"] for c in current["columns"]]
        columns += [c for row in rows for c in row if c not in columns]
        target = target or project() / "Test Data" / current["file"]
        safefile.check(target, body.get("version"), "The test data")        # BUG-45: never over another's save
        target.parent.mkdir(parents=True, exist_ok=True)
        datasheet.write_sheet(target, rows, columns)
        _requirements(target, {c["name"]: c["needed_by"] for c in current["columns"] if c["needed"]}, rows[0])
        return {"file": target.name, "rows": len(rows), "version": safefile.version(target)}

    def set_test_data(self, name, body):
        """One column of the scenario's data sheet given one value, in every row (the sheet made when there is none):
        Data flow's "Value". When the rows hold different values in that column (one run per row, each its own),
        nothing is written (409, detail rows: how many would change) unless body "all_rows" is true."""
        from e2e.runner import FIRST
        column = str(body.get("column") or "").strip()
        if not column:
            raise ApiError(400, "column: the data sheet column to set")
        value = body.get("value")
        # the sheet itself, not the saved scenario: a scenario being built may not be saved (or valid) yet
        config = self.config()
        stem = scenario_path(name).stem
        target = datasheet.find_sheet(project() / "Test Data", stem,
                                      datasheet.extension(config.get("TEST_DATA_FORMAT", "json")))
        if target is None:
            target = project() / "Test Data" / f"{stem}{datasheet.extension(config.get('TEST_DATA_FORMAT', 'json'))}"
            rows, columns = [{}], list(FIRST)
        else:
            rows = datasheet.read_rows(target, config.get("DATA_DELIMITER", ",")) or [{}]
            columns = list(dict.fromkeys(list(FIRST) + [c for row in rows for c in row]))
        new = "" if value is None else str(value)
        kept = {str(row.get(column)) for row in rows if row.get(column) not in (None, "")}
        if len(kept) > 1 and not body.get("all_rows"):
            changing = sum(1 for row in rows if row.get(column) not in (None, "") and str(row.get(column)) != new)
            raise ApiError(409, f"the {len(rows)} data rows hold different values in '{column}': setting it changes "
                                f"{changing} of them to the same value",
                           {"rows": len(rows), "changing": changing, "column": column})
        for row in rows:
            row[column] = new
        datasheet.write_sheet(target, rows, columns + ([column] if column not in columns else []))
        return {"file": target.name, "rows": len(rows), "column": column}

    def download_test_data(self, name, fmt, reveal=True):
        """The data sheet to fill in, as it is now (or empty with the columns it needs): Excel or JSON; reveal
        False: secret columns hidden."""
        import tempfile
        current = self.test_data(name, reveal)
        ext = ".xlsx" if fmt == "excel" else ".json"
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / f"{scenario_path(name).stem}{ext}"
            self.save_test_data(name, {"rows": current["rows"]}, target)
            content = target.read_bytes()
        return Response(content, content_type=CONTENT_TYPES[ext],
                        headers={"Content-Disposition": f'attachment; filename="{quote(target.name)}"'})

    def upload_test_data(self, name, body):
        """A filled-in sheet: its rows (sheet Data, else the first sheet) saved as the scenario's data sheet, in that
        sheet's format (TEST_DATA_FORMAT when the scenario has none yet)."""
        import tempfile
        file_name = Path(body.get("file") or "").name
        ext = Path(file_name).suffix.lower()
        if ext not in CONTENT_TYPES:
            raise ApiError(400, "upload an Excel (.xlsx) or JSON (.json) data sheet")
        try:
            content = base64.b64decode(body.get("content") or "", validate=True)
        except ValueError as error:
            raise ApiError(400, f"the file could not be read: {error}")
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / f"upload{ext}"
            source.write_bytes(content)
            try:
                rows = datasheet.read_rows(source, self.config().get("DATA_DELIMITER", ","))
            except Exception as error:  # noqa: BLE001 - not a data sheet: said on the page
                sheet = None
                if ext == ".xlsx":
                    import openpyxl
                    book = openpyxl.load_workbook(source, read_only=True)
                    sheet = book.sheetnames[0] if datasheet.SHEET not in book.sheetnames else None
                    book.close()
                if sheet is None:
                    raise ApiError(400, f"{file_name} is not a data sheet: {error}")
                rows = datasheet.read_rows(source, self.config().get("DATA_DELIMITER", ","), sheet=sheet)
        rows = [{k: ("" if v is None else v) for k, v in row.items() if k} for row in rows
                if any(v not in (None, "") for v in row.values())]
        if not rows:
            raise ApiError(400, f"{file_name} has no rows of data")
        current = self.test_data(name)
        saved = self.save_test_data(name, {"rows": rows})
        known = {c["name"] for c in current["columns"]}
        return {**saved, "unknown": [c for c in dict.fromkeys(k for r in rows for k in r) if c not in known],
                "empty": [c["name"] for c in current["columns"] if c["needed"]
                          and not any(str(r.get(c["name"], "")).strip() for r in rows)]}

    # ---------------- same fields ----------------

    def fields(self):
        """fields.json's groups, and every column a framework's tests and keywords read or write ("Orders: Article")."""
        lib = self.library()
        known = sorted({f"{i['framework']}: {c}" for i in lib["items"] for c in i["reads"] + i["writes"]},
                       key=str.lower)
        return {"groups": settings.load_same_fields(), "columns": known, "frameworks": lib["frameworks"],
                "version": safefile.version(project() / "fields.json")}

    def save_fields(self, body):
        groups = body.get("groups")
        if not isinstance(groups, list):
            raise ApiError(400, "groups: a list of {name, fields}")
        safefile.check(project() / "fields.json", body.get("version"), "The same fields")     # BUG-45
        saved = settings.save_same_fields(groups)
        old = project() / "aliases.json"
        if old.is_file():                       # its matches are in the groups now
            old.unlink()
        return {"groups": saved, "version": safefile.version(project() / "fields.json")}

    # ---------------- runs ----------------

    def check(self, name, rows=None, start=None, until=None, values=None, environment=None):
        """The check before a run (e2e.runner.precheck): every step of every chosen data row planned, nothing run
        (values: the run's own, over the sheet's; environment: the one chosen for the run)."""
        from e2e.config import ConfigError
        from e2e.runner import precheck
        path = scenario_path(name)
        if not path.is_file():
            raise ApiError(404, f"no scenario '{name}'")
        try:
            scenario = settings.load_scenario(path, self.frameworks())
        except ConfigError as error:            # a new scenario without steps (BUG-46), or a file that is wrong
            return {"ok": False, "rows": [], "steps": 0, "environments": [], "data": "", "warnings": [],
                    "empty": isinstance(error, settings.EmptyScenario),
                    "problems": [{"rows": [], "no": None, "step": "", "framework": "", "title": "",
                                  "message": str(error)}]}
        found = precheck(scenario, self.frameworks(), self.config(), rows=rows or None, start=start or None,
                         until=until or None, results_root=project() / "Results", values=values,
                         environment=environment or None, edition=self.edition, hidden=self.hidden_runs)
        return {**found, **self.validation(name)}        # the missed-step messages too (they do not stop a run)

    def environments(self):
        """The project's environments a run can be given (GAP-26): those of its frameworks' common data (the rows
        a framework's tests start from, by Environment), each with the frameworks that have it."""
        found = {}
        for name, fw in self.frameworks().items():
            try:
                file = fw.common_data_file if fw.root.is_dir() else None
                rows = datasheet.read_rows(file, fw.delimiter) if file else []
            except Exception:  # noqa: BLE001 - a sheet that cannot be read offers nothing
                rows = []
            for row in rows:
                value = str(row.get("Environment") or "").strip()
                if value:
                    found.setdefault(value, set()).add(name)
        return {"environments": [{"name": k, "frameworks": sorted(v)} for k, v in sorted(found.items())]}

    # ---------------- export and import (GAP-26) ----------------

    def export(self, name):
        """The scenario as a file to take to another project or installation: its own content (steps, data,
        shared values) and its test data sheet (ARC-42), the values of secret columns left empty."""
        path = scenario_path(name)
        if not path.is_file():
            raise ApiError(404, f"no scenario '{name}'")
        content = settings.read_json(path, "Scenario")
        content.pop("dismissed", None)              # the moved names confirmed go with its references (NEW-253)
        out = {"kind": EXPORT_KIND, "name": name, "scenario": content}
        sheet = datasheet.find_sheet(project() / "Test Data", path.stem,
                                     datasheet.extension(self.config().get("TEST_DATA_FORMAT", "json")))
        if sheet:
            try:
                rows = datasheet.read_rows(sheet, self.config().get("DATA_DELIMITER", ","))
            except Exception:  # noqa: BLE001 - a sheet that cannot be read is left out, the scenario still goes
                rows = None
            if rows is not None:
                out["test_data"] = {"columns": list(dict.fromkeys(c for row in rows for c in row)),
                                    "rows": [{k: ("" if is_secret(k) else v) for k, v in row.items()} for row in rows]}
        body = json.dumps(out, indent=2, ensure_ascii=False)
        return Response(body.encode("utf-8"), content_type="application/json; charset=utf-8",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}.scenario.json"})

    def import_(self, body):
        """{file: <an exported scenario>, name?: a new name, replace?: true}: the scenario into this project's folder
        (the project chosen) only. A name taken: 409 {"clash": name} - the person renames it or replaces the one
        there (that one is kept in Results/Deleted Scenarios). Its frameworks must be this project's. A test data
        sheet of that name already there (of any extension) is asked about as well (ARC-43): 409 {"clash": name,
        "test_data": [file names]} - replace_data: true replaces it (the old ones are kept in Results/Deleted
        Scenarios), keep_data: true leaves it and imports the scenario without the file's data."""
        file = body.get("file")
        if isinstance(file, str):
            try:
                file = json.loads(file)
            except ValueError:
                raise ApiError(400, "the file is not a scenario export (not JSON)", {"file": "invalid"})
        content = file.get("scenario") if isinstance(file, dict) and file.get("kind") == EXPORT_KIND else None
        if not isinstance(content, dict) or not isinstance(content.get("steps"), list):
            raise ApiError(400, "the file is not a scenario export", {"file": "invalid"})
        name = str(body.get("name") or file.get("name") or content.get("name") or "").strip()
        path = scenario_path(name)
        frameworks = self.frameworks()
        known = set(frameworks) | set(getattr(frameworks, "unset", {}))
        others = sorted({s.get("framework") for s in content["steps"] if isinstance(s, dict)
                         and s.get("framework") and s["framework"] not in known})
        if others:
            raise ApiError(422, f"the scenario uses framework(s) this project does not have: {', '.join(others)}",
                           {"frameworks": others})
        if path.exists() and not body.get("replace"):
            raise ApiError(409, f"a scenario '{name}' exists already: give the import another name, or replace it",
                           {"clash": name})
        sheet = file.get("test_data")
        if sheet is not None and not (isinstance(sheet, dict) and isinstance(sheet.get("rows"), list)
                                      and all(isinstance(r, dict) for r in sheet["rows"])):
            raise ApiError(400, "the file's test data is not a list of rows", {"file": "invalid"})
        data_folder = project() / "Test Data"
        if body.get("keep_data"):
            sheet = None                                # the person keeps the data there: the file's is left out
        old_sheets = datasheet.all_sheets(data_folder, name) if sheet else []
        if old_sheets and not body.get("replace_data"):
            have = ", ".join(f"'{f.name}'" for f in old_sheets)
            raise ApiError(409, f"a test data sheet {have} exists already: replace it, keep it, or give the import "
                                f"another name", {"clash": name, "test_data": [f.name for f in old_sheets]})
        # NEW-257: what the file says was confirmed or dismissed is never trusted: the person importing confirms the
        # moved names again (the pre-run check blocks until then); the file's own OWN_KEYS are all dropped here
        content = {k: v for k, v in content.items() if k not in OWN_KEYS}
        content["name"] = name
        check = path.with_name(f".import-{uuid.uuid4().hex}.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        check.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        try:
            settings.load_scenario(check, frameworks)
        except (settings.EmptyScenario, settings.NotSetUp):
            pass                                    # still a scenario: no steps yet, or a framework not set up
        except settings.ConfigError as error:
            raise ApiError(422, f"the file's scenario cannot be read: {error}", {"file": "invalid"})
        finally:
            check.unlink(missing_ok=True)
        replaced = None
        if path.exists():
            replaced = self.delete(name, with_data=False)["kept"]
        path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        versions.keep(path, content, "imported")
        data_file = None
        if sheet:
            keep = project() / "Results" / "Deleted Scenarios"
            for old in old_sheets:                      # every old sheet, whatever its extension, kept like the scenario's
                keep.mkdir(parents=True, exist_ok=True)
                shutil.move(str(old), keep / f"{name}-{datetime.now():%Y%m%d-%H%M%S}-data{old.suffix}")
            data_file = data_folder / f"{name}{datasheet.extension(self.config().get('TEST_DATA_FORMAT', 'json'))}"
            datasheet.write_sheet(data_file, sheet["rows"] or [{}], sheet.get("columns") or None)
        return {"name": name, "replaced": bool(replaced), "test_data": data_file.name if data_file else None}

    def not_set_up(self, name, by_hand=()):
        """The frameworks the scenario's steps use that the person has not set up yet (FEA-15): sorted names. by_hand:
        the ids of the steps this run does by hand (e2e/manual_steps.py): their frameworks are not needed."""
        path = scenario_path(name)
        try:
            unset = getattr(self.frameworks(), "unset", {})
        except (ApiError, settings.ConfigError):    # no frameworks to read yet: the run's own check says so
            return []
        try:
            content = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
        except ValueError:
            return []
        steps = content.get("steps") if isinstance(content, dict) else None
        return sorted({s.get("framework") for s in steps or [] if isinstance(s, dict) and not s.get("disabled")
                       and s.get("framework") in unset and s.get("id") not in by_hand})

    def hosts_refused(self, name, body):
        """DEC-07: the message of a server this scenario's API steps name that no list allows, or None (a dry run is
        not checked in full: only this). A scenario or range that cannot be read is left to the run's own refusal."""
        from e2e import api_steps
        from e2e.planning import end_index, start_index
        try:
            scenario = settings.load_scenario(scenario_path(name), self.frameworks())
            first = start_index(scenario, body.get("from") or None)
            end = end_index(scenario, body.get("until") or None, first)
        except (settings.ConfigError, ValueError):
            return None
        return api_steps.scenario_message(scenario, self.config(), body.get("environment") or None, first, end,
                                          self.edition)

    def refuse_unchecked(self, name, body):
        """A live run starts only when its check finds nothing missing (422 with the check, nothing run); a dry run
        goes ahead - but not of a scenario without steps (nothing to run). Neither starts while a step's framework
        is not set up for the person (409, FEA-15): they are told before, not by a failed run. Returns the live
        run's check (its environments gate the run's approval, SEC-72); None for a dry run. body "by_hand": the ids
        of the steps this run does by hand (set by the platform, e2e/manual_steps.py): what they need is not checked,
        a person does them."""
        by_hand = set(body.get("by_hand") or ())
        missing = self.not_set_up(name, by_hand)
        if missing:
            raise ApiError(409, f"The run was not started: {settings.not_set_up_text(missing)}",
                           {"not_set_up": missing})
        if body.get("mode") == "dry":
            path = scenario_path(name)
            if path.is_file() and _no_steps(path):
                found = self.check(name)
                raise ApiError(422, f"The run was not started: {found['problems'][0]['message']}", {"check": found})
            refused = self.hosts_refused(name, body)
            if refused:                         # DEC-07: strict for a dry run too
                raise ApiError(422, refused, {"hosts": True})
            return
        found = self.check(name, rows_of(body.get("rows")), body.get("from"), body.get("until"), body.get("values"),
                           body.get("environment"))
        if found.get("hosts_message"):          # DEC-07: said as it is, not as one problem among others
            raise ApiError(422, found["hosts_message"], {"check": found, "hosts": True})
        found = without_by_hand(found, by_hand)
        if not found["ok"]:
            count = len(found["problems"])
            raise ApiError(422, f"The run was not started: the check found {count} problem{'s' if count != 1 else ''}"
                                f" to fix first ({found['problems'][0]['message']}"
                                f"{' ...' if count > 1 else ''})", {"check": found})
        return found

    def runs(self, scenario=None, latest=False, requested_by=None, hidden=None):
        """The newest 30 runs (of a scenario, or of the folder); latest: the newest run of every scenario, however
        many runs there are (BUG-47: the Scenarios list showed 'not run' for a scenario past the newest 30);
        requested_by: only the runs asked for by that name (a Teams user...); hidden: groups.visible (another
        project's runs are left out before the newest 30 and each scenario's latest are taken, NEW-215)."""
        from e2e.runner import execution_report_page
        results = project() / "Results"
        found, seen = [], set()
        from e2e.groups import newest_first, visible
        for folder in visible(newest_first(results.glob("*-*")) if results.is_dir() else [], hidden):
            summary = folder / "run.json"
            if not summary.is_file():           # going on, or ended before it finished (BUG-44)
                entry = unfinished_run(folder, results)
                if entry and (not scenario or entry["scenario"] == scenario) and \
                        not (requested_by and entry["requested_by"] != requested_by) and \
                        not (latest and entry["scenario"] in seen):
                    seen.add(entry["scenario"])
                    found.append(entry)
                continue
            try:
                data = json.loads(summary.read_text(encoding="utf-8"))
            except (OSError, ValueError):            # a run still writing it, or a broken file: not listed
                continue
            if scenario and Path(data.get("file", "")).stem != scenario and data.get("scenario") != scenario:
                continue
            if requested_by and data.get("requested_by") != requested_by:
                continue
            if latest:
                if data.get("scenario") in seen:
                    continue
                seen.add(data.get("scenario"))
            steps = [s for row in data.get("rows", []) for s in row.get("steps", [])]
            rel = quote(folder.relative_to(results).as_posix())       # a link: "Order To Warehouse-..." has spaces
            execution = execution_report_page(folder)
            ran = [s for s in steps if s.get("status") != "SKIPPED"]  # commented out, before the start, after the end
            found.append({"folder": rel, "scenario": data.get("scenario"), "started": data.get("started"),
                          "finished": data.get("finished"), "requested_by": data.get("requested_by"), "by": data.get("by") or None,
                          "values": data.get("values", {}),
                          "failed": data.get("failed_steps", 0), "steps": len(ran),
                          "skipped": len(steps) - len(ran), "started_from": data.get("started_from"),
                          "ended_at": data.get("ended_at"),
                          "dry": bool(data.get("dry")),
                          "status": "STOPPED" if data.get("stopped") else
                          "PASS" if not data.get("failed_steps") else "FAIL",
                          "log": f"/results/{rel}/log.html" if (folder / "log.html").is_file() else None,
                          "report": f"/results/{rel}/report.html" if (folder / "report.html").is_file() else None,
                          "execution": f"/results/{quote(execution.relative_to(results).as_posix())}"
                          if execution else None,
                          "console": f"/results/{rel}/console.txt" if (folder / "console.txt").is_file() else None,
                          "detail": [{"step": s["id"], "no": n, "title": s.get("title", ""),
                                      "framework": s["framework"], "status": s["status"],
                                      "reason": s.get("reason", ""), "produced": s.get("produced", {}),
                                      "row": row.get("row", 1), "error": s.get("error"),
                                      "values_from": s.get("values_from"), "values_at": s.get("values_at"),
                                      "values_report": reused_report(results, folder, s.get("values_from")),
                                      "screenshot": result_link(rel, s.get("screenshot")),
                                      **({"manual": s["manual"]} if s.get("manual") else {}),
                                      **({"answer": s["answer"]} if s.get("answer") else {})}
                                     for row in data.get("rows", []) for n, s in enumerate(row.get("steps", []), 1)],
                          "first_failure": first_failure_of(data, rel),
                          **({"stopped_because": data["stopped_because"]} if data.get("stopped_because") else {})})
            if len(found) >= 30 and not latest:
                break
        return {"runs": found}


def reused_report(results, folder, origin):
    """GAP-67: the link to the report of the run a skipped step's values were reused from (None: no such run left)."""
    # only a run folder beside this one (the runner writes its folder name; a hand-edited run.json naming a path
    # elsewhere gets no link rather than failing the whole list)
    if not origin or not isinstance(origin, str) or "/" in origin or "\\" in origin or origin in (".", ".."):
        return None
    for page in ("report.html", "log.html"):
        if (folder.parent / origin / page).is_file():
            return f"/results/{quote((folder.parent / origin).relative_to(results).as_posix())}/{page}"
    return None


def unfinished_run(folder, results):
    """A run without run.json, from the record the run queue keeps in its folder (job.json): going on (RUNNING), or
    ended without its results (FAIL: refused at its start, crashed, or interrupted when the platform or the machine
    stopped), with why. None: not a run of the builder."""
    from e2e import jobstate
    job = jobstate.load(folder)
    if not job:
        return None
    rel = quote(folder.relative_to(results).as_posix())
    try:
        started = datetime.fromtimestamp(float(job.get("started"))).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        started = None
    ended = job.get("status") != "RUNNING"
    status = "STOPPED" if job.get("status") == "STOPPED" else "FAIL" if ended else "RUNNING"
    return {"folder": rel, "scenario": job.get("scenario"), "started": started, "failed": int(ended),
            "steps": 0, "skipped": 0, "started_from": None, "ended_at": None, "status": status,
            "interrupted": ended, "dry": job.get("mode") == "dry", "by": job.get("by") or None,
            "requested_by": job.get("requested_by") or None, "values": {}, "log": None,
            "report": None, "execution": None,
            "console": f"/results/{rel}/{jobstate.CONSOLE}" if (folder / jobstate.CONSOLE).is_file() else None,
            "detail": [],
            "first_failure": {"row": None, "no": None, "step": "", "title": "", "framework": "",
                              "reason": jobstate.reason(job, folder), "screenshot": None} if ended else None}


def _names_none(path):
    """frameworks.json that names no framework yet ({"frameworks": {}}); a file that cannot be read is said by
    load_frameworks itself."""
    try:
        content = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(content, dict) and content.get("frameworks") in ({}, None, [])


def _no_steps(path):
    try:
        content = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(content, dict) and content.get("steps") == []


def result_link(rel, path):
    """The link of a file of a run's folder (rel: the run's folder in Results, quoted): /results/<rel>/<path>."""
    if not path or ".." in Path(str(path)).parts:
        return None
    return f"/results/{rel}/{quote(str(path))}"


def first_failure_of(data, rel):
    """The first step of a run that failed (e2e.runner.first_failed_step), its screenshot as a link."""
    from e2e.runner import first_failed_step
    found = first_failed_step(data)
    if found:
        found["screenshot"] = result_link(rel, found.get("screenshot"))
    return found


def context(studio):
    """The folder's frameworks as this person has them (place: the project's path, "mine", or "missing": not set up
    by them yet, FEA-15), its data format and folder."""
    frameworks = studio.frameworks()
    return {"frameworks": [{"name": n, "kind": f.kind, "path": str(f.root), "found": f.root.is_dir(), "place": f.place,
                            "hidden": studio.hidden.is_hidden(f.root)}
                           for n, f in frameworks.items()]
            + [{"name": n, "kind": k, "path": "", "found": False, "place": "missing"}
               for n, k in getattr(frameworks, "unset", {}).items()],
            "test_data_format": studio.config().get("TEST_DATA_FORMAT", "json"), "project": str(project())}


def check_step_kind(name, content):
    """The settings a page's form made for a step of this kind, checked as the scenario reader would: {"ok": true,
    "settings"} or {"ok": false, "message"} (UX-32: the page says what is wrong before it saves)."""
    value = content.get("settings") if isinstance(content, dict) else None
    if name == "rules":             # the run rules of any step: stage, retry, wait-until (with its light check)
        try:
            rules = value if isinstance(value, dict) else {}
            if rules.get("stage", "main") not in settings.STAGES:
                raise settings.ConfigError("\"stage\" is setup (run first), main or cleanup (run last, always)")
            return {"ok": True, "settings": {"retry": settings._retry(rules.get("retry"), "the step"),
                                              "until": settings._until(rules.get("until"), "the step"),
                                              "stage": rules.get("stage", "main")}}
        except (ValueError, settings.ConfigError) as error:
            return {"ok": False, "message": str(error)}
    kind = step_kinds.get(name)
    if kind is None or kind.needs_framework:
        raise ApiError(404, f"no step kind '{name}'")
    try:
        found = kind.parse(value, "the step")
        return {"ok": True, "settings": found, "title": kind.title_of(found),
                **({"note": kind.note(found)} if kind.note and kind.note(found) else {})}
    except ValueError as error:
        return {"ok": False, "message": str(error)}


def register(router, studio):
    def body(request):
        return request.json()

    router.add("GET", "/api/context", lambda r: context(studio))
    router.add("GET", "/api/library", lambda r: studio.library(r.arg("refresh") == "1"))
    router.add("GET", "/api/scenarios", lambda r: studio.list())
    router.add("POST", "/api/scenarios", lambda r: studio.create(body(r)))
    router.add("GET", "/api/scenarios/{name}", lambda r, name: studio.get(name, sees_secrets(r)))
    router.add("PUT", "/api/scenarios/{name}", lambda r, name: studio.save(name, body(r)))
    router.add("POST", "/api/scenarios/{name}/copy", lambda r, name: studio.copy(name))
    router.add("GET", "/api/scenarios/{name}/versions", lambda r, name: studio.versions(name))
    router.add("GET", "/api/scenarios/{name}/versions/compare", lambda r, name: studio.compare(name, r.arg("from"),
                                                                                                r.arg("to")))
    router.add("GET", "/api/scenarios/{name}/versions/{version}", lambda r, name, version: studio.version(name, version))
    router.add("POST", "/api/scenarios/{name}/versions/{version}/restore",
               lambda r, name, version: studio.restore(name, version))
    router.add("PUT", "/api/scenarios/{name}/links", lambda r, name: studio.links(name, body(r)))
    router.add("POST", "/api/scenarios/{name}/delete", lambda r, name: studio.delete(name))
    router.add("GET", "/api/scenarios/{name}/plan", lambda r, name: studio.plan(name))
    router.add("GET", "/api/scenarios/{name}/preview",
               lambda r, name: studio.preview(name, r.arg("environment") or None, _row(r.arg("row"))))
    router.add("GET", "/api/scenarios/{name}/testdata", lambda r, name: studio.test_data(name, sees_secrets(r)))
    router.add("PUT", "/api/scenarios/{name}/testdata", lambda r, name: studio.save_test_data(name, body(r)))
    router.add("POST", "/api/scenarios/{name}/testdata/set", lambda r, name: studio.set_test_data(name, body(r)))
    router.add("GET", "/api/scenarios/{name}/testdata/download",
               lambda r, name: studio.download_test_data(name, r.arg("format", "excel"), sees_secrets(r)))
    router.add("POST", "/api/scenarios/{name}/testdata/upload", lambda r, name: studio.upload_test_data(name, body(r)))
    router.add("GET", "/api/scenarios/{name}/validation", lambda r, name: studio.validation(name))
    router.add("POST", "/api/scenarios/{name}/validation/dismiss", lambda r, name: studio.dismiss(name, body(r)))
    router.add("POST", "/api/scenarios/{name}/validation/add", lambda r, name: studio.add_step(name, body(r)))
    router.add("GET", "/api/scenarios/{name}/check", lambda r, name: studio.check(
        name, rows_of(r.arg("rows")), r.arg("from") or None, r.arg("until") or None,
        environment=r.arg("environment") or None))
    router.add("GET", "/api/environments", lambda r: studio.environments())
    router.add("GET", "/api/step-kinds", lambda r: step_kinds.catalog())
    router.add("POST", "/api/step-kinds/{name}/check", lambda r, name: check_step_kind(name, body(r)))
    router.add("GET", "/api/scenarios/{name}/export", lambda r, name: studio.export(name))
    router.add("POST", "/api/scenarios/import", lambda r: studio.import_(body(r)))
    router.add("POST", "/api/state", lambda r: studio.state(body(r)))
    router.add("POST", "/api/duplicates", lambda r: studio.duplicates(body(r)))
    router.add("GET", "/api/duplicates", lambda r: studio.duplicates())
    router.add("GET", "/api/runs", lambda r: studio.runs(r.arg("scenario"), latest=r.arg("latest") == "1",
                                                        requested_by=r.arg("requested_by") or None))
    router.add("GET", "/api/aliases", lambda r: {"aliases": settings.load_aliases()})
    router.add("POST", "/api/aliases", lambda r: {"aliases": settings.save_alias(body(r)["name"], body(r)["alias"])})
    router.add("GET", "/api/testdata-file/{name}", lambda r, name: download(name, sees_secrets(r)))
    router.add("GET", "/api/fields", lambda r: studio.fields())
    router.add("PUT", "/api/fields", lambda r: studio.save_fields(body(r)))
    from e2e import metrics             # the Dashboard of the folder's runs, in both editions
    router.add("GET", "/api/dashboard", lambda r: metrics.dashboard(      # the asking project's runs (NEW-215)
        project() / "Results", r.arg("days", "30"), r.arg("scenario") or None, r.arg("mode", "live"),
        hidden=studio.hidden_runs, scenarios=project() / "Scenarios"))     # a deleted scenario's runs: not counted


CONTENT_TYPES = {".json": "application/json",
                 ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


def sees_secrets(req):
    """Whether the asking person sees secret test-data values: anyone while sign-in is off, else a person who may
    edit the scenario test data (asb.testdata) or a platform administrator."""
    user = getattr(req, "user", None)
    if not user:
        return True
    return bool(user.get("platform_admin")) or "asb.testdata" in (user.get("perms") or ())


def download(name, reveal=True):
    target = project() / "Test Data" / Path(name).name
    if not target.is_file():
        raise ApiError(404, "no such data sheet")
    content = target.read_bytes()
    if not reveal and target.suffix.lower() in CONTENT_TYPES:
        import tempfile
        rows = datasheet.read_rows(target)
        columns = list(dict.fromkeys(c for row in rows for c in row))
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / target.name
            datasheet.write_sheet(copy, [masked_row(row) for row in rows], columns)
            content = copy.read_bytes()
    return Response(content, content_type=CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream"),
                    headers={"Content-Disposition": f'attachment; filename="{quote(target.name)}"'})


PAGE = Path(__file__).resolve().parent / "page"             # the Scenario Builder edition's page
SHARED = Path(__file__).resolve().parents[1] / "ui"          # VALIQE's screens, served to that page under /shared/


def serve(port=8780, open_browser=True, cert=None, key=None, data=None):
    """python -m e2e serve: VALIQE in its Scenario Builder edition (qeip/editions.py) for the scenario folder it is
    started in (E2E_PROJECT, else the working folder): the same platform, sign-in, audit, notifications and run
    queue as full VALIQE, with only the Scenario Builder's screens. Its data folder is the scenario folder's .access
    (where the standalone kept its users), unless data names another."""
    import os
    import webbrowser
    from qeip import editions
    folder = settings.project_folder().resolve()
    platform, server = editions.start("scenario_builder", port=port, data_dir=data or folder / ".access",
                                      scenario_folder=folder, cert=cert or os.environ.get("QEIP_TLS_CERT"),
                                      key=key or os.environ.get("QEIP_TLS_KEY"))
    url = f"{'https' if server.tls else 'http'}://127.0.0.1:{server.server_address[1]}/"
    print(f"VALIQE Scenario Builder: {url}  (Ctrl+C or close this window to stop)", flush=True)
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        platform.close()
