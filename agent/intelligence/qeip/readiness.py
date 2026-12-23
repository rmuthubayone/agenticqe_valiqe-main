"""
Readiness: is the environment ready to crawl, build and run? (4.5.4)
Models: Ollama status and the models the agents use (4.7.3).

Each check returns {id, name, status: OK | WARN | FAIL | SKIP, detail, group}. Checks
never print or return secret values: credentials are reported as present or
missing only.

Two groups (RDY-A; their names in GROUPS only, NEW-166): "Run checks" - the project's framework and its
runtime (from the framework's map, never a tool of another framework), the browser, the application
answering, identities, data files and their secret columns - and "Build checks" -
the models as routed, and the crawl configuration. Only the run checks give the
overall status. The last result is kept with its time (RDY-B): opening the page shows
it, check() looks again, and an event is written only when the status changed.

Usage:
    r = Readiness(paths, apps, agent_cfg, pipeline_files, settings, store)
    r.check("shop", "default")      # looks, keeps the result, an event when the status changed
    r.last("shop", "default")       # {status, checked_at, ...} of the last check, or None
    ollama_status(url)          # called at 127.0.0.1 when the url names localhost
"""

import json
import re
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from qeip.config import read_json
from qeip.jobs import python_exe
from qeip.projects import current
from qeip import schema


HTTP_TIMEOUT = 8
USER_AGENT = "QE-Intelligence-readiness/1"


GROUPS = {"run": "Run checks", "build": "Build checks"}      # NEW-166: the one place the screen's group names are
ORDER = ("FAIL", "WARN", "OK")


def _check(cid, name, status, detail, group="run"):
    return {"id": cid, "name": name, "status": status, "detail": detail, "group": group}


def worst(statuses):
    """FAIL, else WARN, else OK (a SKIP or nothing at all is OK)."""
    found = set(statuses)
    return next((s for s in ORDER if s in found), "OK")


def browser_installed(environ=None, home=None):
    """Whether a Playwright browser is installed (its folders under PLAYWRIGHT_BROWSERS_PATH or the user's cache)."""
    environ = os.environ if environ is None else environ
    setting = environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if setting == "0":
        return None                                   # kept inside each package: not looked for here
    if setting:
        base = Path(setting)
    elif os.name == "nt":
        base = Path(environ.get("LOCALAPPDATA") or Path(home or Path.home()) / "AppData" / "Local") / "ms-playwright"
    elif sys.platform == "darwin":
        base = Path(home or Path.home()) / "Library" / "Caches" / "ms-playwright"
    else:
        base = Path(home or Path.home()) / ".cache" / "ms-playwright"
    try:
        return any(p.is_dir() and re.match(r"(chromium|firefox|webkit)", p.name) for p in base.iterdir())
    except OSError:
        return False


def empty_secrets(value):
    """The names of the secret columns (the shared secret rule) that hold nothing, anywhere in a data file."""
    return {k for k, v in schema.secret_cells(value) if v in (None, "")}


def http_probe(url, timeout=HTTP_TIMEOUT):
    """(status code or None, seconds, error)."""
    started = time.time()
    from qeip.outbound import check_url
    try:
        check_url(url)
    except ValueError as exc:
        return None, 0.0, str(exc)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, time.time() - started, None
    except urllib.error.HTTPError as exc:
        return exc.code, time.time() - started, None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return None, time.time() - started, str(getattr(exc, "reason", exc))


# ============================================================
# Ollama (4.7.3)
# ============================================================

def loopback(url):
    """url with the host localhost as 127.0.0.1. On Windows urllib tries ::1 first and Ollama
    listens on IPv4 only: about 2 s lost on every call."""
    p = urlparse(url or "")
    if p.hostname != "localhost":
        return url
    return p._replace(netloc=p.netloc.replace("localhost", "127.0.0.1", 1)).geturl()


def ollama_base(generate_url):
    p = urlparse(loopback(generate_url or "http://localhost:11434/api/generate"))
    return f"{p.scheme}://{p.netloc}"


def is_embedding(name, family):
    """An embedding model (nomic-embed-text, bert families): it does not generate, so no latency test."""
    return "embed" in (name or "").lower() or "bert" in (family or "").lower()


def _get_json(url, timeout=5):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}),
                                timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ollama_status(generate_url):
    base = ollama_base(generate_url)
    out = {"base": base, "reachable": False, "installed": [], "running": [], "error": None}
    try:
        tags = _get_json(base + "/api/tags")
        out["reachable"] = True
        out["installed"] = [{"name": m.get("name"), "size": m.get("size"),
                             "modified": m.get("modified_at"),
                             "family": (m.get("details") or {}).get("family"),
                             "parameters": (m.get("details") or {}).get("parameter_size"),
                             "quantization": (m.get("details") or {}).get("quantization_level"),
                             "embedding": is_embedding(m.get("name"), (m.get("details") or {}).get("family"))}
                            for m in tags.get("models") or []]
        try:
            ps = _get_json(base + "/api/ps")
            out["running"] = [{"name": m.get("name"), "size_vram": m.get("size_vram"),
                               "expires": m.get("expires_at")} for m in ps.get("models") or []]
        except (urllib.error.URLError, OSError, ValueError):
            pass
    except (urllib.error.URLError, OSError, ValueError) as exc:
        out["error"] = str(getattr(exc, "reason", exc))
    return out


def model_installed(model, installed):
    names = {m["name"] for m in installed}
    return model in names or f"{model}:latest" in names


# ============================================================
# Readiness (4.5.4)
# ============================================================

class Readiness:
    def __init__(self, paths, apps, agent_cfg, pipeline_files, settings=None, store=None):
        self.settings = settings
        self.store = store           # keeps the last result and the status events
        self.frameworks = None       # (the platform sets it) the project's framework: its runtime is what "run" checks
        self.routing = None          # (the platform sets it) ModelRouting: which models the agents use
        self.paths = paths
        self.apps = apps
        self.agent_cfg = agent_cfg
        self.pf = pipeline_files
        self.tests_overview = None   # (app) -> the Test cases screen's rows (the platform sets it: any framework)

    def run(self, app, env):
        checks = []
        cfg = None
        try:
            cfg = self.apps.raw_config(app)
            missing = [k for k in ("app", "start_url") if not cfg.get(k)]
            checks.append(_check("config", "Crawl config", "FAIL" if missing else "OK",
                                 f"missing {', '.join(missing)}" if missing
                                 else self.paths.rel(self.apps.config_path(app)), "build"))
        except KeyError:
            checks.append(_check("config", "Crawl config", "FAIL", f"no crawl config for {app}", "build"))
        except ValueError as exc:
            checks.append(_check("config", "Crawl config", "FAIL", str(exc), "build"))

        checks.append(self._url(app, env) if cfg else
                      _check("url", "Application answers", "SKIP", "no config"))
        if cfg:
            checks += self._identities(app)
        checks += self._models()
        checks += self._framework()
        checks.append(self._published(app))
        checks.append(self._data(app))
        checks.append(self._disk())
        heal = self._selfheal()
        if heal:
            checks.append(heal)
        checks.append(self._withheld())
        groups = {g: {"title": title, "status": worst(c["status"] for c in checks if c["group"] == g)}
                  for g, title in GROUPS.items()}
        # RDY-A: only the run checks give the status the run screens read
        return {"app": app, "env": env, "status": groups["run"]["status"], "checked_at": time.time(),
                "groups": groups, "checks": checks}

    # ---------------- the last result (RDY-B) ----------------

    def _doc(self, app, env):
        return f"readiness:{current() or 'default'}:{app}:{env}"

    def last(self, app, env):
        """The last check of the application on the environment, with its time: {status, checked_at, ...} (the whole
        result when it was kept); None when never checked."""
        if self.store is None:
            return None
        kept = self.store.doc_get(self._doc(app, env), None)[0]
        if isinstance(kept, dict) and kept.get("checked_at"):
            return kept
        # a check written before the result was kept: only its event is left
        for row in self.store.project_events(current(), {"kind": "readiness", "app": app}, order="ts desc",
                                             limit=200):
            ref = row.get("ref") if isinstance(row.get("ref"), dict) else {}
            if "env" in ref:                    # structured since 2026-10-09
                found_env, st = ref["env"], ref.get("status")
            else:                               # older rows: "<app>/<env>: <status>"
                head, _, st = str(row["message"]).rpartition(":")
                found_env, st = head.partition("/")[2], st.strip()
            if found_env == env:
                return {"app": app, "env": env, "status": st, "checked_at": row["ts"], "checks": [], "groups": {}}
        return None

    def view(self, app, env):
        """What the page shows on opening: the last result, or an empty one that says it was never checked."""
        return self.last(app, env) or {"app": app, "env": env, "status": None, "checked_at": None, "checks": [],
                                       "groups": {g: {"title": t, "status": None} for g, t in GROUPS.items()}}

    def check(self, app, env):
        """Look now (the only call that touches the application), keep the result, and write an event only when the
        status differs from the last one."""
        before = self.last(app, env)
        res = self.run(app, env)
        if self.store is not None:
            self.store.doc_put(self._doc(app, env), res)
            if before is None or before.get("status") != res["status"]:
                self.store.event("readiness", f"{app}/{env}: {res['status']}", app=app,
                                 severity={"OK": "info", "WARN": "warn"}.get(res["status"], "error"),
                                 ref={"env": env, "status": res["status"], "checked_at": res["checked_at"],
                                      "was": before.get("status") if before else None,
                                      "checks": [{c['id']: c['status']} for c in res["checks"]]})
        return res

    def _url(self, app, env):
        try:
            e = self.apps.environment(app, env)
        except ValueError as exc:
            return _check("url", "Application answers", "FAIL", str(exc.args[0]))
        code, seconds, error = http_probe(e["start_url"])
        if code is None:
            return _check("url", "Application answers", "FAIL", f"{e['start_url']}: {error}")
        status = "OK" if code < 400 else ("WARN" if code in (401, 403, 429) else "FAIL")
        return _check("url", "Application answers", status,
                      f"{e['start_url']} → HTTP {code} in {seconds:.1f}s")

    def _identities(self, app):
        info = self.apps.identities(app)
        if not info["identities"]:
            return [_check("identities", "Identities", "SKIP", "no identities in the config")]
        out = []
        cred = info["credentials_file"]
        if cred:
            if cred["exists"] is not True:
                out.append(_check("credentials", "Credentials file", "FAIL",
                                  f"{cred['path']}: {'missing' if not cred['exists'] else cred['exists']}"))
            elif cred["git_ignored"] is False:
                # NEW-166: a warning with how to fix it, never a failed overall status (the crawler's own refusal
                # is the crawler's)
                out.append(_check("credentials", "Credentials file", "WARN",
                                  f"{cred['path']} is not ignored by git: add its name ({Path(cred['path']).name}) "
                                  "to the .gitignore of its folder, so the credentials are never committed"))
            else:
                out.append(_check("credentials", "Credentials file", "OK", cred["path"]))
        for ident in info["identities"]:
            missing = [s["key"] for s in ident["secrets"] if not s["present"]] + \
                      [e["name"] for e in ident["env_vars"] if not e["present"]]
            sess = ident["session"]
            if missing:
                status, detail = "FAIL", f"missing: {', '.join(missing)}"
            elif not sess["exists"]:
                status, detail = "WARN", "no saved session yet: use Sign in"
            else:
                status, detail = "OK", f"session {sess['age_hours']} h old"
            out.append(_check(f"identity:{ident['name']}", f"Identity {ident['name']}",
                              status, detail))
        return out

    def _models(self):
        """The planner's and the locator's models as routed (model_config.json): Ollama and the model when the agent
        uses the local model, the Claude Code CLI when it uses Claude. A build check (RDY-A)."""
        planner = self.agent_cfg.effective("planner")
        locator = self.agent_cfg.effective("locator")
        try:
            routing = self.routing.describe() if self.routing else None
        except Exception:                       # a routing that cannot be read: judged as the local model, as before
            routing = None
        use = {}
        for agent in ("planner", "locator"):
            row = self.routing.agent_backend(agent, routing) if routing else None
            use[agent] = (row or {}).get("use") or "local"
        out = []
        if "claude" in use.values():
            found = bool(((routing or {}).get("claude") or {}).get("found"))
            out.append(_check("claude", "Claude Code CLI", "OK" if found else "FAIL",
                              "found" if found else "not found: the " + " and ".join(
                                  a for a, u in use.items() if u == "claude") + " use Claude", "build"))
        local = [(a.title(), v) for a, v in (("planner", planner), ("locator", locator)) if use[a] == "local"]
        if not local:
            return out + [_check("ollama", "Ollama", "SKIP", "no agent here uses the local model", "build")]
        status = ollama_status(planner.get("OLLAMA_URL"))
        if not status["reachable"]:
            return out + [_check("ollama", "Ollama", "FAIL", f"{status['base']}: {status['error']}", "build")]
        out.append(_check("ollama", "Ollama", "OK",
                          f"{status['base']}: {len(status['installed'])} models installed", "build"))
        for agent, values in local:
            model = values.get("MODEL")
            ok = model_installed(model, status["installed"])
            out.append(_check(f"model:{agent.lower()}", f"{agent} model", "OK" if ok else "FAIL",
                              f"{model} {'installed' if ok else 'not installed (ollama pull)'}", "build"))
        return out

    def _selfheal(self):
        """Self-healing is required on the server (NEW-83): FAIL, in plain words, when it is not installed or too old
        for the editor service; a warning when its version is older than the portal needs, or not stated."""
        if self.settings is None:
            return None
        name = "Self-healing"
        from qeip.frameworks import selfheal_loading
        loading = selfheal_loading()
        folder, absent = loading.locate(self.settings.get("selfheal.folder"), self.paths.resolve)
        if absent:
            return _check("selfheal", name, "FAIL", absent)
        found = loading.version_of(folder)
        if found is None:
            return _check("selfheal", name, "WARN",
                          f"the selfheal in {folder} states no version; this VALIQE needs {loading.MIN_VERSION} or newer")
        if loading.version_tuple(found) < loading.version_tuple(loading.MIN_VERSION):
            return _check("selfheal", name, "WARN",
                          f"selfheal {found} is older than {loading.MIN_VERSION}, which this VALIQE needs: update it")
        return _check("selfheal", name, "OK", f"selfheal {found}")

    def _framework(self):
        """The project's framework and its runtime, as the framework's map says (framework_maps/<framework>.json
        "readiness"): a Playwright project is never judged by Robot tools (RDY-A)."""
        from qeip import frameworks as fw_mod
        row = self.frameworks.active() if self.frameworks else None
        if row is None:
            return [_check("framework", "Project framework", "FAIL" if self.frameworks else "SKIP",
                           "no framework is active (Frameworks)" if self.frameworks else "no frameworks known")]
        target = row.get("target")
        spec = fw_mod.readiness_map(target)
        root = Path(row["root"])
        if not row.get("exists", True) or not root.is_dir():
            return [_check("framework", "Project framework", "FAIL", f"{row['name']}: {self.paths.rel(root)} is missing")]
        out = [_check("framework", "Project framework", "OK",
                      f"{row['name']} ({spec.get('title') or target or row.get('kind')}) in {self.paths.rel(root)}")]
        label = spec.get("label") or spec.get("title") or "Runtime"
        problems, shown = [], ""
        modules = [m for m in spec.get("python_modules") or [] if re.fullmatch(r"\w+", str(m))]
        if modules:
            expr = str(spec.get("version") or "")
            expr = expr if re.fullmatch(r"[A-Za-z_]\w*(\.\w+)*", expr) else ""
            code = "import " + ", ".join(modules) + (f"; print({expr})" if expr else "")
            py = row.get("python") or python_exe(self.paths.repo)
            try:
                res = subprocess.run([py, "-c", code], capture_output=True, text=True, timeout=60)
                if res.returncode == 0:
                    shown = f"{res.stdout.strip()} " if res.stdout.strip() else ""
                    shown += f"in {self.paths.rel(py)}"
                else:
                    problems.append((res.stderr.strip().splitlines() or ["import failed"])[-1])
            except (OSError, subprocess.SubprocessError) as exc:
                problems.append(str(exc))
        if spec.get("node"):
            if not fw_mod.node_exe():
                problems.append("node is not on the path")
            if spec.get("installed") and not (root / spec["installed"]).is_file():
                problems.append(f"{spec['installed']} is missing in the framework: install its packages")
            missing = fw_mod.missing_packages(root, packages=tuple(spec.get("node_packages") or ()))
            if missing:
                problems.append(f"node packages not installed: {', '.join(missing)}")
            shown = shown or "node and its packages found"
        if not spec:
            out.append(_check("runtime", "Runtime", "SKIP",
                              f"the framework map of {target or row.get('kind')} lists no runtime to check"))
        else:
            out.append(_check("runtime", label, "FAIL" if problems else "OK", "; ".join(problems) or shown))
        if spec.get("browser"):
            found = browser_installed()
            out.append(_check("browser", "Browser", "OK" if found is not False else "FAIL",
                              "a Playwright browser is installed" if found else
                              "kept with the package" if found is None else
                              "no Playwright browser installed (playwright install)"))
        return out

    def _published(self, app=None):
        """RDY-C: the selected application's tests, through the overview the Test cases screen lists."""
        overview = self.tests_overview(app) if self.tests_overview and app else self.pf.tests_overview()
        built = sum(1 for t in overview if t["published"])
        errors = self.pf.commands.test_case_errors()
        if errors:
            return _check("tests", "Test cases", "FAIL", "; ".join(errors))
        if not overview:
            return _check("tests", "Test cases", "WARN", "no test cases found")
        status = "OK" if built else "WARN"
        return _check("tests", "Built tests", status, f"{built} of {len(overview)} test cases "
                      "have a published suite" + ("" if built else ": build first"))

    def _data(self, app):
        """The data files of the application's built tests: how many exist, and the secret columns left empty (their
        names only, never a value). Where each test's data is, in every format the framework reads: the shared
        answer (built_tests, NEW-166), the request's project's framework only."""
        from qeip.testdata import is_sheet, read_sheet
        overview = self.tests_overview(app) if self.tests_overview and app else self.pf.tests_overview()
        built = [t["name"] for t in overview if t["published"]]
        if not built:
            return _check("data", "Test data files", "SKIP", "no built test yet")
        have, empty = 0, {}
        for name in built:
            place = self.pf.built.place_of(name)
            files = [f for f in (place.data_files(name) if place else {}).values() if f is not None]
            if not files:
                continue
            have += 1
            names = set()
            for file in files:
                try:
                    names |= empty_secrets({"Data": read_sheet(file)} if is_sheet(file) else read_json(file, {}))
                except ValueError:
                    continue
            if names:
                empty[name] = sorted(names)
        if empty:
            return _check("data", "Test data files", "FAIL", "secret columns with no value: " + "; ".join(
                f"{t}: {', '.join(n)}" for t, n in sorted(empty.items())[:10]))
        return _check("data", "Test data files", "OK" if have == len(built) else "WARN",
                      f"{have} of {len(built)} built tests have a data file; every secret column is filled")

    def _withheld(self):
        """The server's secret-looking variables that jobs do not get (names only, never values; GAP-102)."""
        from qeip.jobs import job_environment
        allowed = [n.strip() for n in str((self.settings.get("jobs.secret_names") if self.settings else "") or "")
                   .split(",") if n.strip()]
        names = job_environment(dict(os.environ), allowed)[1]
        if not names:
            return _check("secrets", "Secrets for jobs", "OK", "no secret-looking server variable is withheld")
        return _check("secrets", "Secrets for jobs", "WARN",
                      f"withheld from jobs: {', '.join(names)}. List the ones a test needs in the setting "
                      "'Secret names jobs may read'")

    def _disk(self):
        usage = shutil.disk_usage(self.paths.repo)
        free_gb = usage.free / 1024 ** 3
        status = "OK" if free_gb >= 5 else ("WARN" if free_gb >= 1 else "FAIL")
        return _check("disk", "Free disk space", status, f"{free_gb:.1f} GB free")
