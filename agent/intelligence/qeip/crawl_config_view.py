"""
Crawl configuration, read-only (4.3.6): what a crawl of the application in
an environment would use, setting by setting, with where each value comes
from:

    config            the application's crawl config (agent/crawl_configs/<app>.json)
    environment       the environment's start URL / allowed domains (data/envs/<app>.<env>.json)
    defaults.json     the shared defaults (crawler.py with_defaults: a top-level key the
                      config does not have; "use_defaults": false: none)
    config + defaults a list joined from both
    crawler default   not set: the crawler's own default (apps.config_fields: the
                      crawler's tables, read from crawler.py)

The config's own "//key" comments are shown as the setting's note. Secret
values never leave the server: inputs and type values are masked by name,
any value under a secret-looking key is masked, ${secret:...} and ${env:...}
references are shown (they are names, not values). Identities, pages,
journeys and pre-actions are summarised (names, addresses, step counts).
Also: keys of the config or the defaults no setting names (a nested one too),
the limits each kind of page gets, the file's time against the last crawl
(changed since?), and the config saves of the audit log.

effective(): the config as the crawler gets it (crawler.load_config in a
subprocess: the defaults joined, journeys and recordings added as pages),
masked the same way.

Usage:
    CrawlConfigView(paths, apps, store, recordings).view("shop", "default")
    CrawlConfigView(...).effective("shop", "default")
"""

import json
import re
import subprocess

from qeip import schema
from qeip.apps import MASKED_MAPS, config_fields, crawler_constants
from qeip.config import read_json
from qeip.jobs import python_exe

SUMMARISED = ("identities", "pages", "journeys", "pre_actions", "journey_pre_actions")
LIMIT_KEYS_TABLE = "PAGE_LIMITS"

# The crawler's load_config, run with the pipeline's python (src_dir, config path).
LOAD_CONFIG = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import crawler
config = crawler.load_config(sys.argv[2])
print("\n@@CONFIG@@" + json.dumps(config, default=str))
"""

# The shared defaults and the config merged with them, by the crawler's own functions (src_dir, the portal's
# defaults file; the config on stdin). The installation's copy gets what shipped later from the code tree's file.
SHARED_DEFAULTS = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import crawl_pages
raw = json.loads(sys.stdin.read())
print("\n@@DEFAULTS@@" + json.dumps({
    "defaults": crawl_pages.shared_defaults(sys.argv[2], True),
    "merged": crawl_pages.with_defaults(raw, sys.argv[2], True)}, default=str))
"""
_SHARED = {}


mask_deep = schema.mask_deep     # values under secret-looking keys, a password an action types


def _comment(raw, key):
    parts = key.split(".")
    parent = schema.get_path(raw, ".".join(parts[:-1])) if len(parts) > 1 else raw
    return parent.get("//" + parts[-1]) if isinstance(parent, dict) else None


def _action_text(a):
    if not isinstance(a, dict):
        return str(a)[:120]
    target = a.get("target")
    if isinstance(target, dict):
        target = target.get("css") or target.get("text") or json.dumps(target)[:80]
    words = [a.get("type") or ("expect" if "expect" in a else "crawl" if "crawl" in a else "step")]
    if target:
        words.append(str(target)[:100])
    if "value" in a:
        v = a["value"]
        words.append("= " + (schema.MASK if isinstance(v, str) and v and not v.startswith("${")
                             and schema.SECRET_KEY.search(str(a.get("field") or target or "")) else str(v)[:60]))
    if "expect" in a:
        words.append(json.dumps(a["expect"])[:100])
    if "crawl" in a:
        words.append(f"crawl {a['crawl']}" if not isinstance(a["crawl"], bool) else "crawl here")
    return " ".join(words)


class CrawlConfigView:
    def __init__(self, paths, apps, app_data, store, recordings):
        self.paths, self.apps, self.app_data = paths, apps, app_data
        self.store, self.recordings = store, recordings

    def _defaults(self, raw):
        """(the shared defaults without notes, with notes, the config merged with them): the crawler's own
        crawl_pages.shared_defaults / with_defaults, run with the pipeline's python (not imported here)."""
        path = self.paths.shared_configs / "defaults.json"     # shared by every workspace
        if not raw.get("use_defaults", True) or not path.exists():
            return {}, None, dict(raw)
        d = self._shared(path, raw)
        if d is None:       # the crawler could not be run: the file as it is, listed apart, not merged
            d = {"defaults": read_json(path, {}) or {}, "merged": dict(raw)}
        full = d["defaults"]
        defaults = {k: v for k, v in full.items() if not k.startswith("//")}
        merged = d["merged"]
        return defaults, full, merged

    def _shared(self, path, raw):
        # every file the merge reads: the installation's defaults, the shipped ones it is filled from, the code
        stamp = tuple(f.stat().st_mtime if f.exists() else 0 for f in (
            path, self.paths.src / "crawler.py", self.paths.src / "crawl_pages.py",
            self.paths.agent / "crawl_configs" / "defaults.json"))
        key = (str(path), stamp, json.dumps(raw, sort_keys=True, default=str))
        if key in _SHARED:
            return _SHARED[key]
        try:
            r = subprocess.run([python_exe(self.paths.repo), "-c", SHARED_DEFAULTS, str(self.paths.src), str(path)],
                               input=json.dumps(raw, default=str), capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=120, cwd=str(self.paths.src))
            marker = (r.stdout or "").rfind("@@DEFAULTS@@")
            out = None if r.returncode or marker < 0 else json.loads(r.stdout[marker + len("@@DEFAULTS@@"):])
        except (OSError, subprocess.TimeoutExpired, ValueError):
            out = None
        if out is not None:
            if len(_SHARED) > 50:
                _SHARED.clear()
            _SHARED[key] = out
        return out

    def view(self, app, env="default"):
        raw = self.apps.raw_config(app)
        defaults, defaults_raw, merged = self._defaults(raw)
        fields = config_fields(self.paths.src)
        e = self.apps.environment(app, env)
        rows = []
        for f in fields:
            key = f["key"]
            if key in SUMMARISED or key.split(".")[0] in ("identities",):
                continue
            own = schema.get_path(raw, key)
            value, source = schema.get_path(merged, key), None
            top = key.split(".")[0]
            if key == "start_url" and e.get("start_url") and e["start_url"] != own:
                value, source = e["start_url"], "environment"
            elif key == "allowed_domains" and e.get("allowed_domains") and e["allowed_domains"] != own:
                value, source = e["allowed_domains"], "environment"
            elif own is not None:
                joined = key == top and isinstance(own, list) and isinstance(defaults.get(key), list)
                source = "config + defaults.json" if joined else "config"
            elif value is not None:
                source = "defaults.json"      # a top-level key the config does not have (with_defaults)
            elif f.get("default") is not None:
                value, source = f["default"], "crawler default"
            if key in MASKED_MAPS:
                value = schema.mask_map(value)
            note = _comment(raw, key) or (_comment(defaults_raw, key) if defaults_raw and source == "defaults.json" else None)
            rows.append({"key": key, "label": f["label"], "group": f["group"], "help": f.get("help"),
                         "type": f["type"], "value": mask_deep(value, key), "source": source, "note": note})
        keys = [f["key"] for f in fields]
        other = [{"key": k, "value": mask_deep(v, k.split(".")[-1]), "note": _comment(raw, k), "source": "config"}
                 for k, v in _unnamed(raw, keys)]
        other += [{"key": k, "value": mask_deep(v, k.split(".")[-1]), "note": _comment(defaults_raw, k),
                   "source": "defaults.json"} for k, v in _unnamed(defaults, keys) if k.split(".")[0] not in raw]
        return {
            "app": app, "env": env, "about": raw.get("//"),
            "file": self._file(app), "environment": e, "settings": rows, "other": other,
            "identities": self._identities(raw), "pages": self._pages(raw),
            "journeys": self._journeys(raw), "recordings": self._recordings(app, env),
            "pre_actions": [_action_text(a) for a in raw.get("pre_actions") or []],
            "journey_pre_actions": [_action_text(a) for a in raw.get("journey_pre_actions") or []],
            "journey_pre_actions_note": raw.get("//journey_pre_actions"),
            "defaults_used": bool(defaults), "history": self._history(app),
            "limits_by_page": self._limits_by_page(raw, merged, fields),
        }

    def effective(self, app, env="default"):
        """The config the crawler gets (its load_config), masked; error: why it could not be read."""
        path = self.apps.environment_config(app, env)
        out = {"app": app, "env": env, "path": self.paths.rel(path), "config": None, "error": None}
        try:
            r = subprocess.run([python_exe(self.paths.repo), "-c", LOAD_CONFIG, str(self.paths.src), str(path)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                               cwd=str(self.paths.src))
        except (OSError, subprocess.TimeoutExpired) as exc:
            out["error"] = f"the crawler could not be run: {exc}"
            return out
        marker = (r.stdout or "").rfind("@@CONFIG@@")
        if r.returncode or marker < 0:
            lines = [x for x in (r.stderr or r.stdout or "").strip().splitlines() if x.strip()]
            out["error"] = lines[-1] if lines else f"exit code {r.returncode}"
            return out
        config = json.loads(r.stdout[marker + len("@@CONFIG@@"):])
        # The crawler's own bookkeeping (_...) and the "//" comments (it ignores them) left out.
        config = {k: v for k, v in config.items() if not k.startswith(("_", "//"))}
        for key in MASKED_MAPS:
            if key in config:
                config[key] = schema.mask_map(config[key])
        out["config"] = mask_deep(config)
        out["pages"] = len(config.get("pages") or [])
        return out

    # ---------------- parts ----------------

    def _limits_by_page(self, raw, merged, fields):
        """The limits each kind of page gets, each value with where it comes from (crawler.py PageCrawl:
        a page's own limits over the config's; site mode: site.page_limits over both, the popups page
        site.popup_page_limits over the crawler's POPUP_PAGE_LIMITS over all)."""
        consts = crawler_constants(self.paths.src)
        base = consts.get(LIMIT_KEYS_TABLE) or {}
        site = merged.get("site") if isinstance(merged.get("site"), dict) else None
        layers = [("crawler default", base), ("limits", merged.get("limits") or {})]
        if site is not None:
            layers.append(("site.page_limits", site.get("page_limits") or {}))

        def column(name, extra=()):
            values = {}
            for source, table in layers + list(extra):
                for k in base:
                    if isinstance(table, dict) and k in table:
                        values[k] = {"value": table[k], "from": source}
            return {"name": name, "values": values}

        out = [column("A page found in site mode" if site is not None else "A page")]
        if site is not None and site.get("scan_popups", True) is not False:
            out.append(column("The popups page", [("crawler popups page", consts.get("POPUP_PAGE_LIMITS") or {}),
                                                 ("site.popup_page_limits", site.get("popup_page_limits") or {})]))
        for page in raw.get("pages") or []:
            if isinstance(page, dict) and isinstance(page.get("limits"), dict) and page["limits"]:
                out.append(column(f"Page {page.get('name')}", [("the page's limits", page["limits"])]))
        return {"keys": [{"key": k, "label": next((f["label"] for f in fields if f["key"] == "limits." + k), k)}
                         for k in base], "pages": out}

    def _file(self, app):
        path = self.apps.config_path(app)
        try:
            src = self.app_data.source(app)
        except KeyError:
            src = None
        from qeip.projects import current
        jobs = self.store.list_jobs(kind="crawl", app=app, limit=1, project=current())    # SEC-48
        job = jobs[0] if jobs else None
        crawled_at = max([x for x in ((src or {}).get("at"), job and (job.get("ended_at") or job.get("started_at"))) if x],
                         default=None)
        modified = path.stat().st_mtime
        return {"path": self.paths.rel(path), "modified_at": modified, "last_crawl_at": crawled_at,
                "crawl_source": src["id"] if src else None,
                "last_crawl_job": job["id"] if job else None,
                "last_crawl_config": (job.get("params") or {}).get("config") if job else None,
                "changed_since_crawl": bool(crawled_at and modified > crawled_at)}

    @staticmethod
    def _identities(raw):
        out = []
        for name, ident in (raw.get("identities") or {}).items():
            ident = ident if isinstance(ident, dict) else {}
            refs = sorted(set(schema_refs(ident)))
            out.append({"name": name, "login_url": ident.get("login_url"),
                        "steps": [_action_text(a) for a in ident.get("login") or []],
                        "signed_in": mask_deep(ident.get("signed_in")), "deny_actions": ident.get("deny_actions") or [],
                        "secrets": refs, "default": raw.get("identity") == name})
        return out

    @staticmethod
    def _pages(raw):
        return [{"name": p.get("name"), "url": p.get("url"), "reach": [_action_text(a) for a in p.get("reach") or []],
                 "limits": p.get("limits")} for p in raw.get("pages") or [] if isinstance(p, dict)]

    @staticmethod
    def _journeys(raw):
        out = []
        for j in raw.get("journeys") or []:
            if not isinstance(j, dict):
                continue
            steps = j.get("steps") or []
            out.append({"name": j.get("name"), "steps": [_action_text(s) for s in steps],
                        "checkpoints": sum(1 for s in steps if isinstance(s, dict) and "crawl" in s),
                        "pre_actions": len(j.get("pre_actions") or []) if "pre_actions" in j else None})
        return out

    def _recordings(self, app, env):
        try:
            folder = self.recordings.folder(app, env)
        except Exception:     # no recordings folder: nothing to list
            return {"folder": None, "count": 0, "names": []}
        names = sorted(p.name for p in folder.glob("*.recording.json")) if folder and folder.is_dir() else []
        return {"folder": self.paths.rel(folder) if folder else None, "count": len(names), "names": names[:50]}

    def _history(self, app):
        rows = self.store.rows("audit", {"action": "config_saved", "target": f"crawl_config:{app}"},
                               order="id desc", limit=20)
        out = []
        for r in rows:
            before, after = r.get("before") or {}, r.get("after") or {}
            out.append({"at": r.get("ts"), "actor": r.get("actor"),
                        "changes": [{"key": k, "before": mask_deep(before.get(k), k), "after": mask_deep(after.get(k), k)}
                                    for k in sorted(set(before) | set(after))]})
        return out


def _unnamed(obj, keys, prefix=""):
    """(dotted key, value) of the keys under obj no setting names - nested ones too."""
    if not isinstance(obj, dict):
        return
    for k, v in obj.items():
        if k.startswith("//"):
            continue
        path = prefix + k
        if path in keys or path in SUMMARISED or path.split(".")[0] == "identities" \
                or any(path.startswith(key + ".") for key in keys):
            continue
        if isinstance(v, dict) and any(key.startswith(path + ".") for key in keys):
            yield from _unnamed(v, keys, path + ".")
        else:
            yield path, v


def schema_refs(value):
    """${secret:name} / ${env:NAME} references anywhere in a value."""
    if isinstance(value, dict):
        for v in value.values():
            yield from schema_refs(v)
    elif isinstance(value, list):
        for v in value:
            yield from schema_refs(v)
    elif isinstance(value, str):
        yield from re.findall(r"\$\{(?:secret|env):[^}]+\}", value)
