"""
Carrying over the old Single-framework scripts into the Scenario Builder's scenarios (ARC-26 stage 3, SEC-47).

There is one scenario model: the Scenario Builder's (e2e/, a project's scenario folder: Scenarios/<name>.json). A
single-framework script was one of those scenarios whose steps all use one framework (its screen is removed; the
carried-over scripts are listed on Scenarios). The scripts the old screen kept before in the platform's data folder (data/scenarios/<id>.json, one
file per script, with its framework and the project it was made in) are carried over here, into the scenario folder
of each project they belong to:

    a script belongs to the project it was made in ("project"); an older one to the projects whose frameworks hold
    its framework, and one naming no framework to the Default project only (the rule SEC-47 set)
    its framework is found in the folder's frameworks.json by its folder; none there: it waits (not carried over)
    its keyword steps, one under the other, become one keyword step of that framework (one test, as the script was
    written as one test); a fixed value is the argument as it was, an argument with none reads the column named
    after it ({{Name}}); a step in words takes the keywords built for it, and one not built yet is kept as a
    step turned off holding its words
    its data row becomes the scenario's data (Environment and Identifier: each step's); a secret-looking column's
    value is not written into the folder: its argument reads the secret ({{secret:Name}}), to be set as a secret
    the name stays; when the folder has a scenario of that name already, the import is named
    "<name> (single-framework script)"; when that is taken too, the script waits and is reported

Nothing is lost or overwritten: the old files are not changed or deleted, no scenario is overwritten, and what was
carried over is kept in data/scenarios/carried_over.json (script id and folder), so it runs at every start and adds
only what is missing. A script waiting (no scenario folder yet, its framework not in frameworks.json, a name taken)
is tried again at the next start.

Usage:
    carry_over(platform)    # {"carried": [...], "waiting": [...]}
"""

import json
import re
import time
from pathlib import Path

from qeip.config import read_json, write_json

ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
FIXED = ("Environment", "Identifier")
SUFFIX = " (single-framework script)"
NAME_MAX = 120


def old_scripts(data_dir):
    """The old scripts' files (data/scenarios/<id>.json), read only."""
    root = Path(data_dir) / "scenarios"
    out = []
    for path in sorted(root.glob("*.json")) if root.is_dir() else []:
        content = read_json(path, None)
        if isinstance(content, dict) and ID.fullmatch(str(content.get("id") or "")):
            out.append(content)
    return out


def human(name):
    """expected_price / expectedPrice / ${expected price} -> Expected Price (the column an argument reads)."""
    base = re.sub(r"^[$@&]\{|\}$", "", str(name))
    base = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", base)
    words = re.sub(r"[_\-.]+", " ", base).split()
    return " ".join(w[:1].upper() + w[1:] for w in words) or "Value"


def plain(name):
    """An argument's name as two spellings compare: ${Product} and product alike."""
    return re.sub(r"^[$@&]\{|\}$", "", str(name)).split("=")[0].strip().lower()


class Converter:
    """One script as the Scenario Builder's scenario content, in framework `framework` (its frameworks.json name),
    with the framework's keywords from the Library (items: [{type, name, file, args: [{name, default}]}])."""

    def __init__(self, framework, items, is_secret):
        self.framework, self.is_secret = framework, is_secret
        self.keywords = {}
        for item in items:
            if item.get("framework") == framework and item.get("type") == "Keyword":
                self.keywords.setdefault(item["name"].lower(), []).append(item)
        self.secrets = []

    def keyword(self, keyword_id, call):
        """(name, library item or None) of a call by its old catalog id (<file>::<name>) or call (<Resource>.<Name>)."""
        file, _, name = str(keyword_id or "").rpartition("::")
        if not name:
            name = str(call or "").rsplit(".", 1)[-1]
        found = self.keywords.get(name.lower()) or []
        file = file.replace("\\", "/").lower()
        item = next((i for i in found if file.endswith(i["file"].lower())), found[0] if found else None)
        return (item["name"] if item else name.strip()), item

    def reference(self, arg_name):
        column = human(arg_name)
        if self.is_secret(column):
            self.secrets.append(column)
            return "{{secret:" + column + "}}"
        return "{{" + column + "}}"

    def call(self, keyword_id, call, values=None, args=None):
        """A keyword call {keyword, args}: args as built (a step in words), else from the fixed values."""
        name, item = self.keyword(keyword_id, call)
        if args is not None:
            return {"keyword": name, "args": [str(a) for a in args]}
        fixed = {plain(k): str(v) for k, v in (values or {}).items()}
        for embedded in re.findall(r"\$\{([^}]+)\}", name):        # an argument inside the name
            if plain(embedded) in fixed:
                name = name.replace("${" + embedded + "}", fixed.pop(plain(embedded)))
        if item is None:                         # gone from the framework: its values as they were, in order
            return {"keyword": name, "args": list(fixed.values())}
        out, waiting = [], []
        for arg in item.get("args") or []:
            key = plain(arg["name"].replace(" (several)", ""))
            if key in fixed:
                out += waiting + [fixed[key]]
                waiting = []
            elif arg.get("default") is None and not arg["name"].endswith("(several)"):
                out += waiting + [self.reference(arg["name"])]
                waiting = []
            else:
                waiting.append(arg["default"] if arg.get("default") is not None else "")
        return {"keyword": name, "args": out}

    def content(self, script, name):
        data = {str(k): str(v) for k, v in (script.get("data") or {}).items() if isinstance(v, (str, int, float))
                and str(v) != ""}
        common = {k.lower(): data.pop(k) for k in list(data) if k in FIXED}
        for column in [c for c in data if self.is_secret(c)]:
            data.pop(column)
            self.secrets.append(column)
        steps, calls, notes = [], [], []

        def step(**fields):
            entry = {"id": f"step{len(steps) + 1}", "framework": self.framework, **fields}
            entry.update({k: v for k, v in common.items() if v})
            steps.append(entry)

        def close():
            if calls:
                step(keywords=list(calls), **({"comment": "; ".join(notes)} if notes else {}))
                calls.clear()
                notes.clear()

        for number, old in enumerate(script.get("steps") or [], 1):
            if not isinstance(old, dict):
                continue
            if old.get("note"):
                notes.append(f"{number}: {old['note']}")
            if old.get("type") == "keyword":
                calls.append(self.call(old.get("keyword_id"), old.get("call"), old.get("values")))
            elif old.get("type") == "sentence":
                built = [c for c in (old.get("built") or {}).get("calls") or [] if isinstance(c, dict)]
                if built:
                    calls.extend(self.call(c.get("keyword_id"), c.get("call"), args=c.get("args") or []) for c in built)
                else:                            # not built yet: kept, turned off, with its words
                    close()
                    step(keyword=str(old.get("text") or "").strip() or "Step in words", disabled=True,
                         comment="A step in words, not built yet: replace it with keywords of the framework")
        close()
        return {"name": name, "description": str(script.get("description") or ""), "data": data, "steps": steps}


def belongs(script, pid, allowed_roots, resolve):
    """The script is project `pid`'s (SEC-47): the one it was made in; an older one, the projects whose frameworks
    hold its framework (allowed_roots None: every one); one naming no framework, the Default project's only."""
    from qeip.projects import DEFAULT
    if script.get("project"):
        return script["project"] == pid
    if not script.get("framework"):
        return pid == DEFAULT
    return allowed_roots is None or resolve(script["framework"]).resolve() in allowed_roots


def carry_over(platform):
    """Every old script into its projects' scenario folders, once; {"carried": [...], "waiting": [...]}."""
    scripts = old_scripts(platform.paths.data)
    report = {"carried": [], "waiting": []}
    if not scripts:
        return report
    from e2e.config import within_project
    from e2e.secret_columns import is_secret
    from qeip.auth import PROJECT
    from qeip.e2e_bridge import folder_key
    from qeip.web import ApiError
    record_file = platform.paths.data / "scenarios" / "carried_over.json"
    record = read_json(record_file, {}) or {}
    for project in platform.projects.list(archived=True):
        pid = project["id"]
        mark = PROJECT.set(pid)
        try:
            roots_allowed = _allowed_roots(platform)
            mine = [s for s in scripts if belongs(s, pid, roots_allowed, platform.paths.resolve)]
            if not mine:
                continue
            try:
                folder = platform.e2e.project()
            except ApiError as exc:
                report["waiting"] += [{"script": s["name"], "project": pid, "why": str(exc)} for s in mine]
                continue
            with within_project(folder):
                try:
                    frameworks = platform.e2e.studio().frameworks()
                    items = platform.e2e.studio().library()["items"]
                except ApiError as exc:
                    report["waiting"] += [{"script": s["name"], "project": pid, "why": str(exc)} for s in mine]
                    continue
                roots = {}
                for name, fw in frameworks.items():
                    roots.setdefault(Path(fw.root).resolve(), name)
                for script in mine:
                    key = f"{script['id']}|{folder_key(folder)}"
                    if key in record:
                        continue
                    framework = script.get("framework") or str(platform.paths.framework)
                    name = roots.get(platform.paths.resolve(framework).resolve())
                    if name is None:
                        report["waiting"].append({"script": script["name"], "project": pid,
                                                  "why": f"its framework {framework} is not in the folder's frameworks.json"})
                        continue
                    target = _free_name(script["name"])
                    if target is None:
                        report["waiting"].append({"script": script["name"], "project": pid,
                                                  "why": "the folder has scenarios of its name and of its import's name"})
                        continue
                    converter = Converter(name, items, is_secret)
                    content = converter.content(script, target)
                    from e2e.server import scenario_path
                    path = scenario_path(target)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                    record[key] = {"script": script["id"], "name": target, "folder": str(folder), "project": pid,
                                   "at": time.time(), "secrets": sorted(set(converter.secrets))}
                    write_json(record_file, record)
                    platform.store.audit("scenario_created", target, after={
                        "kind": "e2e", "project": str(folder), "edition": platform.e2e.edition, "scenario": content,
                        "carried_over_from": {"script": script["id"], "name": script["name"]}}, actor="system")
                    report["carried"].append({"script": script["name"], "scenario": target, "project": pid,
                                              "secrets": sorted(set(converter.secrets))})
        finally:
            PROJECT.reset(mark)
    if report["carried"] or report["waiting"]:
        platform.store.event("scripts_carried_over",
                             f"Single-framework scripts: {len(report['carried'])} carried over into the scenario "
                             f"folders, {len(report['waiting'])} waiting",
                             severity="warn" if report["waiting"] else "info")
    return report


def _allowed_roots(platform):
    """The request's project's framework folders; None: every one."""
    if platform.projects.allowed_frameworks() is None:
        return None
    return {Path(f["root"]).resolve() for f in platform.frameworks.list()}


def _free_name(name):
    """The script's name, else its import's name, when no scenario of the folder has it (None: both taken)."""
    from e2e.server import scenario_path
    name = str(name).strip()
    for candidate in (name[:NAME_MAX], name[:NAME_MAX - len(SUFFIX)] + SUFFIX):
        try:
            if not scenario_path(candidate).exists():
                return candidate
        except Exception:  # noqa: BLE001 - a name the folder cannot hold as a file
            continue
    return None
