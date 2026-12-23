"""
The scenario folder's administration, in both editions: the frameworks its scenarios use (frameworks.json, checked
as the builder reads it before it is written) and its settings (config.json). The bridge (qeip/e2e_bridge.py)
serves them to platform administrators under /api/e2e/admin/frameworks and /api/e2e/admin/settings and audits
every change in the platform's audit trail. The sign-in rules on the same screen are the platform's settings
(auth.*): one sign-in for both editions (ARC-26).

Usage:
    admin = FolderAdmin(folder, backups, audit, platform_settings)
    admin.frameworks(); admin.save_frameworks(body); admin.settings(); admin.save_settings(changes)
"""

import json
import shutil
import time
from pathlib import Path

from e2e import config as settings
from e2e import safefile
from qeip import schema
from qeip.frameworks import is_framework
from qeip.web import ApiError

# The folder's settings (config.json) on the Settings screen.
FOLDER_FIELDS = [
    {"key": "TEST_DATA_FORMAT", "label": "Test data format", "type": "enum", "choices": ["json", "excel"], "default": "json",
     "group": "Scenario data", "help": "The format a new scenario data sheet is written in; both are read"},
    {"key": "DATA_DELIMITER", "label": "Several values in one cell, split by", "type": "str", "default": ",",
     "group": "Scenario data"},
    {"key": "EXECUTION_REPORT", "label": "Execution report", "type": "list", "default": ["html"], "group": "Runs",
     "help": "One per line: html, pdf"},
    {"key": "REPORT_TITLE", "label": "Report title", "type": "str", "default": "", "group": "Runs",
     "help": "Empty: the folder's name"},
    {"key": "STEP_TIMEOUT_MINUTES", "label": "A step may run for at most (minutes)", "type": "int",
     "default": settings.TIMEOUT_DEFAULTS["STEP_TIMEOUT_MINUTES"], "min": 0, "max": 1440, "group": "Runs",
     "help": "A step still running then is ended, with what it started, and fails; the clean-up steps still run. "
             "0: no limit"},
    {"key": "RUN_TIMEOUT_MINUTES", "label": "A run may take at most (minutes)", "type": "int",
     "default": settings.TIMEOUT_DEFAULTS["RUN_TIMEOUT_MINUTES"], "min": 0, "max": 1440, "group": "Runs",
     "help": "Then the step running is ended and fails, the steps left do not run, and the clean-up steps still "
             "run. At most 1440 (a day: a run's lock and held data rows older than that count as left over). "
             "0: no limit"},
    {"key": "MATRIX_MAX_RUNS", "label": "A matrix run starts at most (runs)", "type": "int", "default": 25, "min": 1,
     "max": 200, "group": "Runs",
     "help": "A matrix run is one scenario over chosen environments x data rows, one run for each combination; "
             "more combinations than this are refused"},
    {"key": "API_HOSTS", "label": "Hosts API steps may call", "type": "map", "default": {}, "group": "Runs",
     "help": "Per environment (* for every environment): the hosts, separated by commas, as name, name:port or "
             "*.domain. A scenario's API step may call no other host."},
    {"key": "DB_CONNECTIONS", "label": "Database connections (database steps)", "type": "json", "json_type": "object",
     "default": {}, "group": "Runs",
     "help": "Per environment (* for every environment): connection name -> {driver: sqlite, postgres, mysql or "
             "odbc; database, host, port, user; password_secret: the NAME of a secret, never the password; "
             "allow_writes: true lets the step write, otherwise a database step only reads}."},
]
# The sign-in rules shown on the same screen: the platform's own settings (qeip/config.py SETTINGS_FIELDS), under
# the names the folder's config.json used for them before (SIGN_IN.*, carried over by qeip/editions.py).
SIGN_IN = {"SIGN_IN.session_hours": "auth.session_hours", "SIGN_IN.idle_minutes": "auth.idle_minutes",
           "SIGN_IN.min_password": "auth.min_password", "SIGN_IN.password_mix": "auth.password_mix"}
# The folders people may keep frameworks in (My frameworks, FEA-15): the platform's setting, on the same screen.
PLATFORM_KEYS = {**SIGN_IN, "FRAMEWORK_PLACES": "scenario.framework_places"}
KEYWORD_STEPS = list(settings.KEYWORD_STEP_KEYS)
# what the Frameworks form says per family (NEW-220): its map's "screen" words; a family without them has no such field
FAMILY_FORM_WORDS = ("python", "python_label", "python_own", "python_default", "keyword_steps", "keyword_steps_label")
# The framework settings the Frameworks form shows and edits (save_frameworks); any other key of an entry is kept.
FORM_KEYS = ("path", "python", "robot_options", "environment", "identifier", "keyword_steps", "ignore")


def sign_in_fields():
    from qeip.config import SETTINGS_FIELDS
    by_key = {f["key"]: f for f in SETTINGS_FIELDS}
    return [{**by_key[platform], "key": own, "group": "Sign-in" if own in SIGN_IN else "Frameworks"}
            for own, platform in PLATFORM_KEYS.items()
            if platform in by_key]


class FolderAdmin:
    def __init__(self, folder, backups, audit, platform_settings):
        self.folder = Path(folder)
        self.backups = Path(backups)
        self.audit = audit                       # store.audit(action, target, before, after)
        self.platform_settings = platform_settings

    # ---------------- Frameworks (frameworks.json) ----------------

    def _file(self):
        return self.folder / "frameworks.json"

    def _content(self):
        path = self._file()
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {"frameworks": {}}

    @staticmethod
    def _kind(entry, root):
        """The family of a framework: its record's "type", else what detects its folder ("" when none does)."""
        from e2e import families
        try:
            return entry.get("type") or families.detect(root) or ""
        except (families.Unrecognised, OSError):
            return ""

    def frameworks(self):
        """The frameworks the scenarios use, as frameworks.json names them (each with its folder found or not),
        and the framework folders found next to this one that are not used yet (the registry to add from)."""
        content = self._content()
        rows, used = [], set()
        for name, entry in (content.get("frameworks") or {}).items():
            entry = {"path": entry} if isinstance(entry, str) else dict(entry or {})
            if not entry.get("path"):           # each person gives its folder (My frameworks, FEA-15)
                rows.append({"name": name, **entry, "root": "", "found": None, "own_python": False,
                             "per_person": True, "kind": entry.get("type") or ""})
                continue
            root = (self._file().parent / entry["path"]).resolve()
            used.add(root)
            rows.append({"name": name, **entry, "root": str(root), "found": root.is_dir(),
                         "own_python": (root / ".venv").is_dir(), "kind": self._kind(entry, root)})
        found = []
        workspace = self.folder.resolve().parent
        for folder in sorted(p for p in workspace.iterdir() if p.is_dir() and not p.name.startswith(".")) if workspace.is_dir() else []:
            root = folder.resolve()
            if root == self.folder.resolve() or root in used:
                continue
            try:
                ok = is_framework(root)
            except OSError:
                ok = False
            if ok:
                found.append({"name": folder.name,           # no record yet: the folder's own name, which can be edited
                              "path": Path("..", folder.name).as_posix(), "root": str(root)})
        from e2e import families
        return {"file": str(self._file()), "ignore": content.get("ignore") or [], "frameworks": rows, "found": found,
                "keyword_steps": KEYWORD_STEPS, "version": safefile.version(self._file()),
                # which families' steps take the extra run options (NEW-207: the words are the family maps')
                "families": families.screen_words(("run_options",) + FAMILY_FORM_WORDS)}

    def save_frameworks(self, body):
        """{ignore: [...], frameworks: {name: {path, python, robot_options, environment, identifier,
        keyword_steps, ignore}}}: checked as the builder reads it before frameworks.json is replaced."""
        if not isinstance(body.get("frameworks"), dict) or not body["frameworks"]:
            raise ApiError(400, "validation failed", {"frameworks": "name at least one framework"})
        entries = {}
        stored = self._content().get("frameworks") or {}
        for name, entry in body["frameworks"].items():
            name = str(name).strip()
            if not name or not isinstance(entry, dict):
                raise ApiError(400, "validation failed", {"frameworks": f"framework '{name}': a name and settings"})
            entries[name] = {k: v for k, v in entry.items() if k in FORM_KEYS + ("type",) and v not in (None, "", [], {})}
            # what the form does not show is kept as it was - its "type" above all (BUG-41: a Playwright
            # framework saved from the form stayed Playwright only by luck of its folder's files)
            before = stored.get(name) if isinstance(stored.get(name), dict) else {}
            for key, value in before.items():
                if key not in FORM_KEYS and key not in entries[name]:
                    entries[name][key] = value
        content = {**self._content(), "ignore": body.get("ignore") or [], "frameworks": entries}
        if not content["ignore"]:
            content.pop("ignore")
        check = self._file().with_name(".frameworks.check.json")   # beside it: paths are relative to the file
        check.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        try:
            settings.load_frameworks(check)
        except settings.ConfigError as exc:
            raise ApiError(400, f"frameworks.json would not load: {exc}", {"frameworks": str(exc)})
        finally:
            check.unlink(missing_ok=True)
        before = self._content()
        safefile.check(self._file(), body.get("version"), "frameworks.json")     # BUG-45: never over another's save
        self._backup(self._file())
        safefile.write_text(self._file(), json.dumps(content, indent=2, ensure_ascii=False) + "\n")
        self.audit("frameworks_saved", "frameworks.json", before=before.get("frameworks"),
                   after={"frameworks": entries, "folder": str(self.folder)})
        return self.frameworks()

    def save_project_frameworks(self, body):
        """{frameworks: [{name, kind}], version}: the project's frameworks by name and kind (its administrators,
        FEA-15). A new one has no folder of the project's: each person says where their copy is (My frameworks).
        What else an entry holds (its path, keyword-step setup...) is kept. A framework a scenario's step uses is
        not removed (409 naming the scenarios)."""
        from e2e import families
        given = body.get("frameworks")
        if not isinstance(given, list) or not given:
            raise ApiError(400, "validation failed", {"frameworks": "name at least one framework"})
        stored = self._content().get("frameworks") or {}
        entries = {}
        for item in given:
            name = str((item or {}).get("name") or "").strip() if isinstance(item, dict) else ""
            kind = str(item.get("kind") or "").strip() if isinstance(item, dict) else ""
            if not name or len(name) > 60 or any(c in name for c in '\\/:*?"<>|'):
                raise ApiError(400, "validation failed", {"frameworks": f"'{name}': a name of up to 60 characters, "
                                                                        "without \\ / : * ? \" < > |"})
            if name in entries:
                raise ApiError(400, "validation failed", {"frameworks": f"'{name}' is named twice"})
            if kind not in families.names():
                raise ApiError(400, "validation failed",
                               {"frameworks": f"'{name}': its kind is {' or '.join(families.names())}"})
            before = stored.get(name)
            entry = {"path": before} if isinstance(before, str) else dict(before or {})
            entry["type"] = kind
            entries[name] = entry
        removed = sorted(set(stored) - set(entries))
        users = {}
        for path in sorted((self.folder / "Scenarios").glob("*.json")):
            try:
                content = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            for step in (content.get("steps") or []) if isinstance(content, dict) else []:
                if isinstance(step, dict) and step.get("framework") in removed:
                    users.setdefault(step["framework"], set()).add(path.stem)
        if users:
            raise ApiError(409, "a scenario still uses " + "; ".join(
                f"{n} ({', '.join(sorted(s))})" for n, s in sorted(users.items())), {"in_use": sorted(users)})
        content = {**self._content(), "frameworks": entries}
        before = self._content()
        safefile.check(self._file(), body.get("version"), "frameworks.json")
        self._backup(self._file())
        safefile.write_text(self._file(), json.dumps(content, indent=2, ensure_ascii=False) + "\n")
        self.audit("project_frameworks_saved", "frameworks.json", before=before.get("frameworks"),
                   after={"frameworks": {n: e["type"] for n, e in entries.items()}, "folder": str(self.folder)})
        return self.frameworks()

    # ---------------- The folder's settings (config.json) and the sign-in rules ----------------

    def _config(self):
        path = self.folder / "config.json"
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}

    def settings(self):
        raw = self._config()
        values = {f["key"]: schema.get_path(raw, f["key"]) for f in FOLDER_FIELDS}
        values.update({own: self.platform_settings.get(key) for own, key in PLATFORM_KEYS.items()})
        return {"fields": FOLDER_FIELDS + sign_in_fields(), "values": values}

    def save_settings(self, changes):
        clean, errors = schema.validate_changes(FOLDER_FIELDS + sign_in_fields(), changes)
        if errors:
            raise ApiError(400, "validation failed", errors)
        platform = {PLATFORM_KEYS[k]: v for k, v in clean.items() if k in PLATFORM_KEYS}
        own = {k: v for k, v in clean.items() if k not in PLATFORM_KEYS}
        raw = self._config()
        before = {k: schema.get_path(raw, k) for k in own}
        before.update({k: self.platform_settings.get(PLATFORM_KEYS[k]) for k in clean if k in PLATFORM_KEYS})
        if own:
            for key, value in own.items():
                if value is None:
                    schema.del_path(raw, key)
                else:
                    schema.set_path(raw, key, value)
            self._backup(self.folder / "config.json")
            (self.folder / "config.json").write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n",
                                                     encoding="utf-8")
        if platform:
            self.platform_settings.save(platform)
        self.audit("settings_saved", "config.json", before=before, after=clean)
        return self.settings()

    def _backup(self, path):
        if path.is_file():
            self.backups.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, self.backups / f"{path.stem}.{time.strftime('%Y%m%d-%H%M%S')}{path.suffix}")
