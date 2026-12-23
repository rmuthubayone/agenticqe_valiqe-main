"""
Failure triage agent (4.5.3, SAP GUI and every Robot framework): why did the
tests of a run fail, and what should a person do next.

Code first, AI second:
  1. The run's results are read (a platform job's step_outcomes, or any
     output.xml a framework wrote, e.g. SAP-Framework\\Results\\<run>), down to
     the keyword that failed, its message, the log before it and the
     screenshots (robot_results.failure_detail).
  2. The triage rules classify each failure (triage.py; the SAP GUI rule pack
     knows SapGuiLibrary's and the data keywords' messages); failures with the
     same cause become one group.
  3. Only a group no rule explains (or every group, with triage.model_scope
     "all") goes to the local model (Ollama, triage.model), one group per call:
     its answer is constrained to a JSON schema (category, cause, next step,
     confidence) and checked in code - a category it may not choose, an empty or
     overlong text, or no answer at all leaves the rule's result. The answer is
     kept per failure signature (data/triage/explanations.json), so a failure
     seen again is not asked again, and every call is a model_calls row.
     Which model: agent/model_config.json "triage" (agent/src/model_backend.py):
     use "local" - Ollama as above; use "claude" - Claude (Claude Code on the
     user's Claude plan, no API key); escalate_to "claude" - a group the local
     model gave no answer passing the gate for is asked of Claude.

Nothing secret goes to the model: arguments are as written in the test
(${password}, not its value) and password-like values in messages are masked.

Usage:
    agent = TriageAgent(paths, settings, store, triage, frameworks)
    agent.sources()                                   # jobs and output.xml files to triage
    agent.report("job:<id>" | "file:<path>", explain=True)
    python agent\\intelligence\\qeip\\triage_agent.py <output.xml> [--no-model] [--json out.json] [--markdown out.md]
"""

import json
import sys
import time
import urllib.error
from pathlib import Path

if __name__ == "__main__":                      # run as a script: the platform package beside it
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qeip import job_result                      # noqa: E402
from qeip.config import read_json, update_json   # noqa: E402
from qeip.robot_results import read_output       # noqa: E402
from qeip.result_readers import read_failures   # noqa: E402
from qeip.ingest import job_results_folder      # noqa: E402
from qeip.readiness import loopback              # noqa: E402
from qeip.projects import DEFAULT, current       # noqa: E402
from qeip.schema import SECRET_KEY               # noqa: E402

UNCLASSIFIED = "Unclassified"
CONFIDENCE = ("high", "medium", "low")
MAX_TEXT = 400
NUM_CTX = 8192
JOB_KINDS = ("run", "suite", "scenario", "e2e")      # e2e: a scenario across frameworks (its run.json, GAP-27)
MAX_FILES = 40


UNTOUCHED = ("test", "source_path", "result", "framework")     # names that group and find items: never text to hide


def mask_text_forms(text, values):
    """text with every secret form hidden: the known values, the shared rule's "<secret word>: value" forms, a card
    number, PIN / CVV digits and a value typed into a secret field (secret_values)."""
    from qeip.playwright_results import mask_text
    from qeip.schema import MASK
    rule = SECRET_KEY.rule()
    text = mask_text(text, values, MASK)
    text = rule.redact_text(text, show=lambda _name: MASK)          # the registry: this process's loaded secrets
    return rule.mask_secret_forms(rule.mask_said(text, MASK), MASK)


def mask_items(items, values):
    """The triage items with every secret form hidden in every text field (lists and dicts inside too). A typed
    argument follows the argument that names a secret field (Fill Text  #password  value)."""
    from qeip.schema import MASK
    rule = SECRET_KEY.rule()

    def clean(item, key=None):
        if isinstance(item, str):
            return item if key in UNTOUCHED else mask_text_forms(item, values)
        if isinstance(item, list):
            out = [clean(i, key) for i in item]
            if key == "args":
                for n, arg in enumerate(item[:-1]):
                    named = isinstance(arg, str) and not arg.strip().startswith("${") and rule.is_secret_field(arg)
                    following = item[n + 1]
                    if named and isinstance(following, str) and not following.strip().startswith("${"):
                        out[n + 1] = MASK
            return out
        if isinstance(item, dict):
            return {k: clean(v, k) for k, v in item.items()}
        return item

    return [clean(item) for item in items]


def mask(text):
    """The value of every "<secret word>: value" form in a message or log line replaced by *** (the one shared
    secret rule: secret_values.mask_said, its words secret_words.json's)."""
    return SECRET_KEY.rule().mask_said(text)


# ====================================================================
# the model
# ====================================================================

def answer_schema(categories):
    return {"type": "object",
            "properties": {"category": {"type": "string", "enum": list(categories)},
                           "cause": {"type": "string"},
                           "next_step": {"type": "string"},
                           "confidence": {"type": "string", "enum": list(CONFIDENCE)}},
            "required": ["category", "cause", "next_step", "confidence"]}


def ollama(url, model, timeout, backend=None):
    """ask(prompt, schema) -> (answer dict, call info); one call, temperature 0, the model's keep-alive from the model
    config. The call is the pipeline's (model_backend.ollama_call): its time limit (this project's triage.model_timeout_s),
    retry, failure log and circuit breaker are every other stage's; without the pipeline's module there is no call."""
    def ask(prompt, schema):
        if backend is None:
            raise ValueError("the pipeline's model_backend.py was not found: the local model cannot be asked")
        import requests
        config = backend.load_config()
        config["local"].update(model=model, url=url, timeout_s=timeout)
        body = {"model": model, "prompt": prompt, "stream": False, "format": schema,
                "keep_alive": backend.keep_alive(config),
                "options": {"temperature": 0, "seed": 0, "num_ctx": NUM_CTX}}
        start = time.time()
        result = backend.ollama_call(requests.post, loopback(url), body, "triage", config)
        info = {"seconds": round(time.time() - start, 1), "prompt_tokens": result.get("prompt_eval_count"),
                "output_tokens": result.get("eval_count"), "done_reason": result.get("done_reason")}
        if result.get("done_reason") == "length":
            raise ValueError("the answer was cut off")
        return json.loads(result.get("response") or "{}"), info
    return ask


def claude(backend):
    """ask(prompt, schema) -> (answer dict, call info) of Claude, through the pipeline's model_backend module."""
    def ask(prompt, schema):
        start = time.time()
        result = backend.claude_generate(prompt, schema, "triage")
        info = {"seconds": round(time.time() - start, 1), "prompt_tokens": result.get("prompt_eval_count"),
                "output_tokens": result.get("eval_count"), "done_reason": result.get("done_reason"),
                "model": result.get("model"), "cost_usd": result.get("cost_usd"),
                "cache_read_tokens": result.get("cache_read_tokens"), "cache_write_tokens": result.get("cache_write_tokens")}
        return json.loads(result.get("response") or "{}"), info
    return ask


def check_answer(answer, categories):
    """The model's answer when it passes the code gate, else (None, reason)."""
    if not isinstance(answer, dict):
        return None, "not an object"
    category = answer.get("category")
    if category not in categories:
        return None, f"unknown category {category!r}"
    clean = {"category": category}
    for key in ("cause", "next_step"):
        text = " ".join(str(answer.get(key) or "").split())
        if not 8 <= len(text) <= MAX_TEXT:
            return None, f"{key} empty or too long"
        clean[key] = text
    confidence = str(answer.get("confidence") or "").lower()
    clean["confidence"] = confidence if confidence in CONFIDENCE else "low"
    return clean, None


def _untrusted():
    """agent/src/untrusted_text.py: the one boundary helper for text a model treats as data (SEC-79)."""
    from qeip.commands import load_pipeline_module
    return load_pipeline_module(Path(__file__).resolve().parents[2] / "src" / "untrusted_text.py")


def _registry():
    """agent/src/prompts (ARC-52): the pipeline's prompt registry, imported by name (not through load_pipeline_module,
    which would drop the instance the pipeline's modules already hold): agent_source.by_name, NEW-298."""
    from e2e import agent_source
    return agent_source.by_name("prompts")


def prompt_for(group, categories, registry=None):
    """The question about one group of failures: its evidence and the categories to choose from. The fixed text is
    the registry's "triage_failure"; registry is the prompts module of the model_backend that will send it (so the
    call's usage entry names the prompt), else the registry loaded here."""
    registry = registry or _registry()
    item = group["items"][0]
    safe = _untrusted()
    evidence = [f"- tests failing this way: {group['count']} ({', '.join(t for t in group['tests'][:5] if t)})",
                f"- step: {item.get('step_text') or ''}"]
    if item.get("chain"):
        evidence.append(f"- call chain to the failure: {' > '.join(item['chain'])}")
    evidence.append(f"- failing call: {item.get('keyword') or ''} {' | '.join(item.get('args') or [])}".rstrip())
    evidence.append(f"- failure message: {mask(item.get('message'))[:800]}")
    if item.get("log"):
        evidence.append("- log before the failure:")
        evidence += [f"    {mask(line)[:240]}" for line in item["log"][-6:]]
    rule = ""
    if group.get("category") and group["category"] != UNCLASSIFIED:
        rule = f"\n- a rule classified it as: {group['category']} ({group.get('why') or ''})"
    return registry.sent("triage_failure", registry.fill(
        "triage_failure",
        categories="".join(f"\n- {name}: {meaning}" for name, meaning in categories.items() if name != UNCLASSIFIED),
        unclassified=UNCLASSIFIED, meaning=categories.get(UNCLASSIFIED, "the evidence does not show the cause"),
        note=safe.NOTE, evidence=safe.wrap("evidence", chr(10).join(evidence)), rule=rule))


# ====================================================================
# the agent
# ====================================================================

class TriageAgent:
    FILE = "explanations.json"

    def __init__(self, paths, settings, store, triage, frameworks=None, ask=None, apps=None):
        self.paths, self.settings, self.store, self.triage, self.frameworks = paths, settings, store, triage, frameworks
        self.apps = apps                                  # the platform's applications: a result file's tests are placed by them
        self._facts = {}                                  # (output.xml, modified time) -> (applications, failed tests)
        self.file = paths.data / "triage" / self.FILE
        self._ask = ask                                   # tests pass a fake; None: Ollama per settings
        self.gate = None                                  # the platform's: raises at the project's model limit
        self.use_model = None                             # None: triage.use_model; the CLI's --no-model: False
        self.known_secrets = None                         # the platform's: job -> the values its run knew as secrets

    # ---------------- sources ----------------

    def _framework_roots(self):
        rows = self.frameworks.list() if self.frameworks else []
        return [Path(r["root"]) for r in rows if r.get("exists", True) and not r.get("hidden")]

    def result_files(self):
        """output.xml files of the frameworks' own runs (VS Code, run.ps1, a macro): the framework folder and
        below it to triage.results_depth levels (Results\\<run>\\output.xml), newest first."""
        depth = int(self.settings.get("triage.results_depth") or 0)
        found = {}
        for root in self._framework_roots():
            for level in range(depth + 1):
                for path in root.glob("/".join(["*"] * level + ["output.xml"])):
                    parts = {p.lower() for p in path.relative_to(root).parts[:-1]}
                    if parts & {".venv", "node_modules", ".git"}:
                        continue
                    found[str(path.resolve())] = (path, root)
        files = sorted(found.values(), key=lambda pr: pr[0].stat().st_mtime, reverse=True)[:MAX_FILES]
        return [{"id": f"file:{p.resolve()}", "kind": "file", "framework": root.name,
                 "label": f"{root.name} · {p.parent.relative_to(root).as_posix() or '.'}/output.xml",
                 "path": str(p.resolve()), "root": str(root), "at": p.stat().st_mtime} for p, root in files]

    @staticmethod
    def _job_failed(job):
        """Whether a finished job shows a failure (its status, a failed or timed-out test, a failed scenario step)."""
        summary = job.get("summary") or {}
        bad = job_result.FAILED_RUNS
        return (job.get("status") == "FAILED" or bool(summary.get("first_failure"))
                or any(str(t.get("run") or "").upper() in bad or str(t.get("status") or "").upper() in bad
                       for t in summary.get("tests") or [] if isinstance(t, dict)))

    def _file_facts(self, source):
        """(application names, failed tests) of a result file; read again only when the file changed."""
        path = Path(source["path"])
        key = (str(path), path.stat().st_mtime)
        if key not in self._facts:
            tests, _ = read_output(path, root=source["root"], rel=str,
                                   apps=self.apps.names() if self.apps else ())
            self._facts = {k: v for k, v in self._facts.items() if k[0] != key[0]}
            self._facts[key] = ({t["app"] for t in tests if t.get("app")},
                                sum(1 for t in tests if t["status"] == "FAIL"))
        return self._facts[key]

    def sources(self, app=None):
        """Every run of the request's project to triage (SEC-45): its finished platform jobs, then the result
        files of its frameworks. With an application: its jobs (and jobs of none) and the files whose tests
        belong to it (TRI-B). Each source says whether it has failures ("failed")."""
        jobs = []
        for kind in JOB_KINDS:
            for j in self.store.list_jobs(kind=kind, limit=30, project=current()):
                if j["status"] in ("DONE", "FAILED") and (not app or not j.get("app") or j["app"] == app):
                    jobs.append({"id": f"job:{j['id']}", "kind": kind, "label": j.get("title") or j["id"],
                                 "status": j["status"], "at": j.get("started_at") or j.get("created_at"),
                                 "failed": self._job_failed(j)})
        jobs.sort(key=lambda s: s["at"] or 0, reverse=True)
        files = []
        for f in self.result_files():
            try:
                apps, failed = self._file_facts(f)
            except Exception:                              # an unreadable file is offered only when no application is chosen
                apps, failed = set(), 0
            if not app or app in apps:
                files.append(dict(f, failed=bool(failed)))
        return jobs + files

    def newest_failing(self, app=None):
        """The id of the newest source with failures, else the newest source, else None (TRI-B)."""
        found = self.sources(app)
        failing = [s for s in found if s.get("failed")]
        if failing:
            return max(failing, key=lambda s: s.get("at") or 0)["id"]
        return found[0]["id"] if found else None

    def file_source(self, source_id):
        return self._file_source(source_id)

    def _file_source(self, source_id):
        path = source_id[len("file:"):]
        for f in self.result_files():
            if f["path"] == str(Path(path).resolve()):
                return f
        raise KeyError(source_id)                         # only files the frameworks' folders hold

    def items(self, source_id):
        """(source info, triage items) of a source: "job:<id>" or "file:<output.xml>". TRI-A: the one place where a
        typed value is hidden, before the items reach the screen, the model prompt or the cache: the values the run
        knew as secrets (the registry, its environment's credentials, what its tests typed into secret fields), the
        value of a field the shared rule names a secret, card numbers and PIN / CVV digits."""
        info, items = self._collect(source_id)
        job = info.get("job") if info.get("kind") != "file" else None
        return info, mask_items(items, self._known_secrets(job))

    def _known_secrets(self, job):
        """The values a run is known to have been given as secrets: the platform's (known_secrets, its
        _run_secret_values), None without one (a command-line triage of a file)."""
        try:
            return set(self.known_secrets(job or {"params": {}})) if self.known_secrets else set()
        except (OSError, ValueError, KeyError):
            return set()

    def _collect(self, source_id):
        if source_id.startswith("file:"):
            src = self._file_source(source_id)
            tests, steps = read_output(src["path"], root=src["root"], rel=lambda p: str(p))
            items = self.triage.items_from_steps(steps)
            for t in tests:
                if t["status"] == "FAIL" and not any(i["test"] == t["test"] for i in items):
                    items.append({"test": t["test"], "step": None, "result": "FAIL", "message": t["message"]})
            return dict(src, tests=len(tests), failed=sum(1 for t in tests if t["status"] == "FAIL")), items
        job_id = source_id[len("job:"):] if source_id.startswith("job:") else source_id
        job = self.store.get_job(job_id)
        if job is None or (current() and (job.get("project") or DEFAULT) != current()):
            raise KeyError(source_id)                     # another project's run is not one of its sources
        if job["kind"] == "e2e":
            return {"id": f"job:{job_id}", "kind": job["kind"], "job": job}, scenario_items(job)
        steps = self.store.rows("step_outcomes", {"job_id": job_id}, order="test, step_no", limit=5000)
        items = self.triage.items_from_steps(steps)
        for t in ((job.get("summary") or {}).get("tests") or []):
            status = t.get("status")
            if status in job_result.FAILED_RUNS and status != "FAIL" and not any(i["test"] == t["test"] for i in items):
                items.append({"test": t["test"], "step": None, "result": status,
                              "message": "run timeout" if status == "TIMEOUT"
                              else t.get("error") or f"stages failed: {t.get('failed_stages')}"})
        return {"id": f"job:{job_id}", "kind": job["kind"], "job": job}, self._with_failure_records(job, items)

    def _failure_records(self, job):
        """The records kept for a job: a suite run's in its results folder; a pipeline run job's beside the copy of each
        test's result it kept (ingest.keep_failure_record), their screenshots named "<test>/results/..." as the
        run job's file route (frameworks.py suite_file) reads them."""
        rel = (job.get("params") or {}).get("results")
        if rel:
            return read_failures(self.paths.resolve(rel))
        out = []
        for t in ((job.get("summary") or {}).get("tests") or []):
            folder = job_results_folder(self.paths.data, job["id"], t.get("test")) if job["kind"] == "run" else None
            for rec in read_failures(folder) if folder is not None else []:
                out.append(dict(rec, screenshots=[f"{t['test']}/{x}" for x in rec.get("screenshots") or []]))
        return out

    def _with_failure_records(self, job, items):
        """TRI-D: the run's failure records (result_readers.failure_records, kept in its results folder) give a failed
        step its log lines and screenshots where its own row has none, and a failed test no step shows becomes an
        item. The result is masked after this, in items()."""
        records = self._failure_records(job)
        by = {(r.get("test"), str(r.get("step"))): r for r in records if r.get("step") is not None}
        for item in items:
            rec = by.get((item.get("test"), str(item.get("step"))))
            if rec:
                for key in ("log", "screenshots"):
                    if not item.get(key) and rec.get(key):
                        item[key] = rec[key]
                item["message"] = item.get("message") or rec.get("message")
        seen = {i.get("test") for i in items}
        for rec in records:
            if rec.get("step") is None and rec.get("test") not in seen:
                items.append({"test": rec.get("test"), "step": None, "result": "FAIL", "message": rec.get("message"),
                              "log": rec.get("log"), "screenshots": rec.get("screenshots")})
        return items

    # ---------------- explanations ----------------

    def _cache(self):
        return read_json(self.file, {}) or {}

    def _needs_model(self, group):
        scope = self.settings.get("triage.model_scope") or "unclassified"
        return scope == "all" or group.get("category") == UNCLASSIFIED

    def _model_backend(self):
        """The pipeline's agent/src/model_backend.py (the "triage" entry of agent/model_config.json); None without it."""
        path = Path(self.paths.src) / "model_backend.py"
        if not path.exists():
            return None
        from qeip.commands import load_pipeline_module
        try:
            return load_pipeline_module(path)
        except (OSError, ImportError, SyntaxError):
            return None

    def _askers(self):
        """[(model name, ask)] in order: the configured model, then its escalation (agent/model_config.json)."""
        if self._ask:
            return [(self.settings.get("triage.model"), self._ask)]
        backend = self._model_backend()
        local = (self.settings.get("triage.model"),
                 ollama(self.settings.get("triage.ollama_url"), self.settings.get("triage.model"),
                        int(self.settings.get("triage.model_timeout_s") or 300), backend))
        if backend is None:
            return [local]
        entry = backend.activity("triage")
        remote = (f"claude {entry['model']}", claude(backend))
        if entry["use"] == backend.CLAUDE:
            return [remote]
        return [local] + ([remote] if entry["escalate_to"] == backend.CLAUDE else [])

    def explain(self, group, job_id=None, source_path=None):
        """Ask the model about one group; its checked answer is kept and returned (None when refused)."""
        if self.gate:
            self.gate()                                   # raises when the project's model limit is reached (GAP-56)
        categories = self.triage.categories()
        answer = None
        registry = getattr(self._model_backend(), "prompts", None)
        for model, ask in self._askers():
            start, info, error = time.time(), {}, None
            try:
                raw, info = ask(prompt_for(group, categories, registry), answer_schema(categories))
                answer, error = check_answer(raw, categories)
            except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
                error = f"model call failed: {exc}"
            model = info.get("model") or model
            self.store.add_rows("model_calls", [{
                "job_id": job_id, "test": (group["tests"] or [None])[0], "agent": "triage", "model": model,
                "calls": 1, "failed_calls": 0 if answer else 1,
                "seconds": info.get("seconds", round(time.time() - start, 1)),
                "num_ctx": NUM_CTX, "reused": 0, "source_path": source_path,
                "detail": {"signature": group["signature"], "prompt_tokens": info.get("prompt_tokens"),
                           "output_tokens": info.get("output_tokens"), "cost_usd": info.get("cost_usd"),
                           "cache_read_tokens": info.get("cache_read_tokens"),
                           "cache_write_tokens": info.get("cache_write_tokens"),
                           "error": error}}])
            if answer:
                break
        if not answer:
            return None
        answer.update(model=model, at=time.time(), rule_category=group.get("category"))
        # read, change and write under the file's lock: two runs at once keep each other's explanations (BUG-89)
        update_json(self.file, lambda cache: cache.__setitem__(group["signature"], answer), {})
        return answer

    def report(self, source_id, explain=False):
        """{source, counts, groups, items, categories, pending, model}: each group with its explanation (the
        model's, when it has one, else the rule's). explain=True asks the model about up to
        triage.max_model_groups groups still needing it."""
        source, items = self.items(source_id)
        classified = self.triage.classify(items)
        groups = self.triage.group(classified)
        use_model = bool(self.settings.get("triage.use_model")) if self.use_model is None else self.use_model
        cache = self._cache()
        budget = int(self.settings.get("triage.max_model_groups") or 1)
        job_id = (source.get("job") or {}).get("id")
        for g in groups:
            known = cache.get(g["signature"])
            if known and known.get("rule_category") not in (None, g["category"]):
                known = None                              # the rules changed since: ask again
            if not known and explain and use_model and self._needs_model(g) and budget > 0:
                known = self.explain(g, job_id=job_id, source_path=source.get("path"))
                budget -= 1
            g["explanation"] = known
            g["final_category"] = (known["category"] if known and g["category"] == UNCLASSIFIED
                                   else g["category"])
        pending = sum(1 for g in groups if not g["explanation"] and self._needs_model(g)) if use_model else 0
        counts = {}
        for g in groups:
            counts[g["final_category"]] = counts.get(g["final_category"], 0) + g["count"]
        return {"source": {k: v for k, v in source.items() if k != "job"}, "job": source.get("job"),
                "counts": counts, "groups": groups, "categories": self.triage.categories(),
                "pending": pending, "model": self.settings.get("triage.model") if use_model else None,
                "rules": self.triage.rules()}


# ====================================================================
# report text
# ====================================================================

def scenario_items(job):
    """Triage items of a scenario run across frameworks (a job of kind e2e): its run.json in the job's results
    folder - each failed step (its framework's failing keyword and message, its screenshot), a loop that did not
    end, an error that ended the run. GAP-27."""
    from urllib.parse import quote
    params = job.get("params") or {}
    folder = Path(params.get("results") or "")
    try:
        data = json.loads((folder / "run.json").read_text(encoding="utf-8")) if params.get("results") else {}
    except (OSError, ValueError):
        data = {}
    if not data:                                            # no run.json: what the job's summary says
        first = (job.get("summary") or {}).get("first_failure")
        return [{"test": params.get("e2e_scenario") or job.get("title"), "step": first.get("no"),
                 "step_text": first.get("title"), "result": "FAIL", "message": first.get("reason")}] if first else []
    name, rows = data.get("scenario") or params.get("e2e_scenario") or "", data.get("rows") or []
    items = []
    for row in rows:
        where = f" (data row {row.get('row')})" if len(rows) > 1 else ""
        for number, step in enumerate(row.get("steps") or [], 1):
            if step.get("status") != "FAIL":
                continue
            error = step.get("error") or {}
            shot = step.get("screenshot")
            items.append({"test": f"{name} · {step.get('id')}{where}", "step": number,
                          "step_text": step.get("title"), "result": "FAIL",
                          "message": error.get("message") or step.get("reason"),
                          "keyword": error.get("keyword"), "framework": step.get("framework"),
                          "screenshots": [f"/api/e2e/results/{quote(folder.name)}/{quote(shot)}"] if shot else []})
        if row.get("error"):
            items.append({"test": f"{name}{where}", "step": None, "result": "FAIL", "message": row["error"]})
    if data.get("error"):
        items.append({"test": name, "step": None, "result": "ERROR", "message": data["error"]})
    return items


def markdown(report):
    src = report["source"]
    out = [f"# Failure triage: {src.get('label') or src.get('id')}", ""]
    if "tests" in src:
        out.append(f"{src['failed']} of {src['tests']} test(s) failed.")
    out += ["", "| Cause | Failures |", "|---|---|"] + [f"| {k} | {n} |" for k, n in report["counts"].items()] + [""]
    for g in report["groups"]:
        e = g["explanation"] or {}
        out += [f"## {g['final_category']} ({g['count']})", "",
                f"- **Tests:** {', '.join(t for t in g['tests'] if t)}",
                f"- **Failed keyword:** {g.get('keyword') or ''}",
                f"- **Message:** {mask(g.get('message'))[:500]}",
                f"- **Rule:** {g.get('why') or '-'}"]
        if e:
            out += [f"- **Likely cause ({e.get('confidence')} confidence, {e.get('model')}):** {e.get('cause')}",
                    f"- **Next step:** {e.get('next_step')}"]
        shots = (g["items"][0].get("screenshots") or [])
        if shots:
            out.append(f"- **Screenshots:** {', '.join(shots)}")
        out.append("")
    if report["pending"]:
        out.append(f"_{report['pending']} group(s) not yet explained by the model: run again to continue._")
    return "\n".join(out) + "\n"


def main(argv=None):
    """Triage one output.xml from the command line (a framework run outside the platform, e.g. from a macro)."""
    import argparse
    from qeip.config import Paths, Settings
    from qeip.database import open_store
    from qeip.triage import Triage

    parser = argparse.ArgumentParser(description="Triage the failures of a Robot Framework output.xml.")
    parser.add_argument("output", help="output.xml (or another Robot output file) of the run")
    parser.add_argument("--root", help="the framework folder (default: the output file's folder)")
    parser.add_argument("--no-model", action="store_true", help="rules only")
    parser.add_argument("--json", help="write the report as JSON to this file")
    parser.add_argument("--markdown", help="write the report as Markdown to this file")
    args = parser.parse_args(argv)
    output = Path(args.output).resolve()
    if not output.is_file():
        parser.error(f"not found: {output}")
    root = Path(args.root).resolve() if args.root else output.parent

    class OneFile(TriageAgent):                       # the given file is the only source
        def _file_source(self, source_id):
            return {"id": source_id, "kind": "file", "framework": root.name, "path": str(output),
                    "root": str(root), "label": str(output)}

    paths = Paths(Path(__file__).resolve().parents[3])
    from qeip.jobs import InstanceLock
    lock = InstanceLock(Path(paths.logs).parent / "jobs.lock")     # the portal's data folder lock, before the database
    try:
        lock.acquire()
    except RuntimeError as exc:
        parser.error(str(exc))
    try:
        store = open_store(paths)            # the configured database; never upgrades an older one (GAP-91)
    except RuntimeError as exc:
        lock.release()
        parser.error(str(exc))
    try:
        agent = OneFile(paths, Settings(paths, store), store, Triage(paths))
        if args.no_model:
            agent.use_model = False
        report = agent.report(f"file:{output}", explain=not args.no_model)
    finally:
        store.close()
        lock.release()
    text = markdown(report)
    if args.markdown:
        Path(args.markdown).write_text(text, encoding="utf-8")
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
