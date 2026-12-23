"""
Agent configuration (4.7.2): every tunable parameter of every pipeline agent,
editable from forms.

Each parameter declares how its value reaches the pipeline (its route):
    cli     a flag added to the crawl / build / run command        applied
    env     an environment variable of the job's process            applied
    file    a key in a pipeline JSON file, written on save          applied
    module  a constant inside local_Agent.py, locator_agent.py or     applied when the
            runtime_scripts.py: written to data/agent_overrides.json  script calls
            and named by QE_AGENT_OVERRIDES on build / run jobs; the   qe_common.
            script replaces its constant (qe_common.overrides_for)     overrides_for

Defaults of module constants are read from the source files with ast (read
only), so the forms always show the real current value.

Overrides for cli / env / module parameters are kept in config/agents.json
({agent: {param: value}}); file parameters live in their file. A change to an
applied parameter that changes model answers makes the next build --fresh.

Usage:
    cfg = AgentConfig(paths)
    cfg.describe()                      # registry + values + status for the UI
    cfg.save("runner", {"parallel": 2}) # validated; returns the audit record
    cfg.effective("runner")             # {param: value} used by commands.py
"""

import ast
import hashlib
import json
import re

from qeip import schema
from qeip.config import read_json, write_json


# ============================================================
# Registry
# ============================================================

STAGE_NAMES = ["expand", "route", "prune", "merge", "plan", "locate", "pages", "generate", "publish", "run"]
# What each stage does, for a person (orchestrator.STAGE_TITLES); the ids above stay the log's [stage].
STAGE_TITLES = {
    "expand": "Enrich test cases", "plan": "Plan steps", "route": "Identify pages",
    "prune": "Clean the states", "merge": "Build element pool", "locate": "Find elements", "pages": "Assign pages",
    "generate": "Write code", "publish": "Publish", "run": "Run test",
}
# The build's steps a person picks (orchestrator.STAGE_GROUPS), each by its first stage's id:
# Identify pages and elements runs route, prune and merge; Plan steps, elements and pages
# runs plan, locate and pages.
BUILD_STEPS = ["expand", "route", "plan", "generate", "publish", "run"]
STEP_TITLES = {
    "expand": "Enrich Test Cases", "route": "Identify pages and elements",
    "plan": "Plan steps, elements and pages", "generate": "Write code",
    "publish": "Publish", "run": "Run test",
}
STEP_STAGES = {"route": ("route", "prune", "merge"), "plan": ("plan", "locate", "pages")}


def stage_title(stage):
    return STAGE_TITLES.get(stage, stage)


def build_step(stage):
    """The build step a stage runs in ("locate" -> "plan"); a step's own id is itself."""

    return next((step for step, stages in STEP_STAGES.items() if stage in stages), stage)


def step_last_stage(step):
    """The last stage a build step runs: where End at stops."""

    return STEP_STAGES.get(step, (step,))[-1]


def _p(key, label, type_, group, route, target=None, **extra):
    spec = {"key": key, "label": label, "type": type_, "group": group, "route": route,
            "target": target or key}
    spec.update(extra)
    return spec


def _module(file, key, label, type_, group, help_, **extra):
    return _p(key, label, type_, group, "module", f"{file}:{key}", help=help_,
              affects_cache=extra.pop("affects_cache", True), **extra)


def _run_limit(key, label, flag, help_):
    """A crawler run option with the type and range of the crawl config's limits.<key> (apps.CONFIG_FIELDS)."""
    from qeip.apps import CONFIG_FIELDS
    field = next(f for f in CONFIG_FIELDS if f["key"] == f"limits.{key}")
    return _p(key, label, field["type"], "Run options", "cli", flag, default=None,
              min=field.get("min"), max=field.get("max"), help=help_)


PLANNER = "local_Agent.py"
LOCATOR = "locator_agent.py"
GENERATOR = "runtime_scripts.py"      # the generated suite's settings (moved here from robot_generator.py, RUL-04)
SUPERVISOR = "supervisor.py"
SUPERVISE_MODES = ["fix", "report", "off"]

AGENTS = [
    {"id": "crawler", "name": "Crawler", "file": "crawler.py", "uses_model": False,
     "about": "Explores the application and records pages, states and transitions. "
              "Per-application settings (limits, deny lists, identities) are in "
              "Administration > Applications.",
     "params": [
         _p("workers", "Workers", "str", "Run options", "cli", "--workers", default="",
            pattern=r"(|auto|[1-9]\d?)", pattern_help="empty, auto or 1-99",
            help="Parallel browsers; empty uses the crawl config's value"),
         _p("max_hours", "Max hours", "float", "Run options", "cli", "--max-hours", default=None,
            min=0.05, max=72, help="Stop starting new pages after this; empty uses the config"),
         _p("rounds", "Rounds (site mode)", "int", "Run options", "cli", "--rounds", default=None,
            min=1, max=20, help="Restart from pages still missing something; empty uses the config"),
         _run_limit("max_depth", "Max depth", "--max-depth",
                    "Actions in from a page as opened, for this run; empty uses the config's limits.max_depth"),
         _run_limit("max_minutes_per_page", "Minutes per page", "--max-minutes-per-page",
                    "Time a page is crawled, for this run; empty uses the config's limits.max_minutes_per_page"),
         _run_limit("max_states_per_page", "States per page", "--max-states-per-page",
                    "States recorded on a page, for this run; empty uses the config's limits.max_states_per_page"),
         _p("quiet", "Quiet log", "bool", "Run options", "cli", "--quiet", default=False,
            help="No per-action progress lines"),
         _p("headed", "Show the browser", "bool", "Run options", "cli", "--headed", default=False),
     ]},
    {"id": "orchestrator", "name": "Orchestrator (build)", "file": "orchestrator.py",
     "uses_model": False,
     "about": "Turns test cases into Robot Framework scripts: " + ", ".join(
         f"{STEP_TITLES[s]} ({s})" for s in BUILD_STEPS[:-1]) + ". With End at = run, a run (Runner "
              "settings) follows the build and starts only when the build succeeds.",
     "params": [
         _p("start_at", "Start at stage", "enum", "Build", "cli", "--start-at", default="expand",
            choices=BUILD_STEPS[:-1]),
         _p("end_at", "End at stage", "enum", "Build", "cli", "--stop-after", default="run",
            choices=BUILD_STEPS, help="run: build, then run the tests (a run after the build); "
                                      "an earlier step: stop after it"),
         _p("overlap", "Tests at once", "int", "Build", "cli", "--overlap", default=1, min=1,
            max=8, help="Batch: tests built in parallel threads (model stages stay serial)"),
         _p("fresh", "Always ask the model again", "bool", "Build", "cli", "--fresh",
            default=False, help="Ignore reused plan / locate answers"),
         _p("discard_edits", "Discard edits made by hand", "bool", "Build", "cli", "--discard-edits",
            default=False, help="Drop the edits made by hand to the tests built now, and only theirs: their "
                                "test files as generated, and the page keywords only they use put back as "
                                "generated. Other tests' keywords and keywords written by hand are kept (the "
                                "test data sheet's values too)"),
         _p("reset_data", "Reset testers' data files", "bool", "Build", "cli", "--reset-data",
            default=False, help="Off (the default): a test's data file keeps the testers' values. On: the file is "
                                "written again from the test case, so the testers' values are replaced; the old "
                                "file is kept aside (in .agent/removed). Not repeated by Build again"),
         _p("framework", "Framework application", "str", "Build", "cli", "--framework",
            default="", help="The application of the project's framework the tests are published into "
                             "(Apps/<name>, framework_publisher.py); empty: the project's own application. "
                             "With none, the build is refused"),
         _module("orchestrator.py", "MODEL_STAGE_TIMEOUT_S", "Model stage time limit (s)", "int", "Build",
                 "A plan or locate stage running longer is stopped and the build fails there (0: no limit)",
                 min=0, max=86400, affects_cache=False),
     ]},
    {"id": "runner", "name": "Runner", "file": "orchestrator.py (run stage)", "uses_model": False,
     "about": "Runs the published suites with Robot Framework and records each step's result.",
     "params": [
         _p("mode", "Run mode", "enum", "Run", "cli", "--run", default="live",
            choices=["live", "dry"], help="dry: Robot --dryrun, nothing opens"),
         _p("browser", "Browser", "enum", "Run", "env", "QE_BROWSER", default="headless",
            choices=["headless", "headed"], help="Passed as QE_BROWSER and --headed/--headless"),
         _p("parallel", "Parallel processes", "int", "Run", "cli", "--parallel", default=1,
            min=1, max=16, help="Batch: one pabot run with this many processes"),
         _p("run_timeout", "Run timeout (s)", "int", "Run", "cli", "--run-timeout", default=900,
            min=0, max=86400, help="Per test; 0 = no limit"),
         _p("discover", "Discovery rounds", "int", "Run", "cli", "--discover", default=0, min=0, max=10,
            help="Live runs, no parallel: where a step fails because its page was not crawled, the page is "
                 "captured into the crawl and the test built again, at most this many rounds; 0: off"),
         _module(GENERATOR, "DEFAULT_TIMEOUT", "Browser timeout", "str", "Generated suite",
                 "Written into each suite as ${TIMEOUT}; takes effect on the next build", affects_cache=False,
                 pattern=r"\d+(\.\d+)?\s*(ms|s|sec|seconds|min|m)?",
                 pattern_help="a Robot time, e.g. 30s"),
         _module(GENERATOR, "DEFAULT_BROWSER_CHANNEL", "Browser channel", "enum",
                 "Generated suite", "${BROWSER_CHANNEL} of each suite; takes effect on the next build", affects_cache=False,
                 choices=["chromium", "chrome", "msedge", "firefox", "webkit"]),
         _module(GENERATOR, "COVER_CHECKS", "Click retries when covered", "int",
                 "Generated suite", "Click As User: checks while an element is covered; next build",
                 affects_cache=False, min=0, max=200),
         _module(GENERATOR, "COVER_PAUSE", "Pause between checks", "str", "Generated suite",
                 "Click As User pause; takes effect on the next build", affects_cache=False),
         _module(GENERATOR, "TEST_COMMENTS", "Comments in the test", "enum", "Generated suite",
                 "steps: one line per step (and 'not automated' under a step with no keyword); full: also each "
                 "step's build notes - warnings, evidence, suggestions. Next build", affects_cache=False,
                 choices=["steps", "full"]),
     ]},
    {"id": "planner", "name": "Planner", "file": PLANNER, "uses_model": True,
     "about": "Maps each test step to a capability (plan stage) with the local model.",
     "params": [
         _module(PLANNER, "MODEL", "Model", "str", "Model", "Ollama model name"),
         _module(PLANNER, "OLLAMA_URL", "Ollama URL", "str", "Model", "generate endpoint"),
         _module(PLANNER, "NUM_CTX", "Context size (tokens)", "int", "Model",
                 "Must equal the locator's, or Ollama reloads the model", min=2048, max=131072),
         _module(PLANNER, "MIN_OUTPUT_TOKENS", "Answer room (tokens)", "int", "Model",
                 "Context kept free for the answer", min=128, max=32768),
         _module(PLANNER, "REQUEST_TIMEOUT", "Request timeout (s)", "int", "Model",
                 "Per model call", min=10, max=7200, affects_cache=False),
         _module(PLANNER, "MAX_ATTEMPTS", "Attempts per batch", "int", "Retries",
                 "First call plus retries", min=1, max=10),
         _module(PLANNER, "RETRY_TEMPERATURE", "Retry temperature", "float", "Retries",
                 "First attempt uses 0", min=0, max=2),
         _module(PLANNER, "BATCH_STEPS", "Steps per model call", "int", "Batching",
                 "Smaller batches are slower but easier for a 3B model", min=1, max=50),
         _module(PLANNER, "MIN_STEP_TEXT_OVERLAP", "Re-align shifted answers at", "float",
                 "Matching", "Word overlap to re-align an answer to its step", min=0, max=1),
         _module(PLANNER, "MIN_TARGET_OVERLAP", "Shared capability overlap", "float",
                 "Matching", "Steps share a capability above this overlap", min=0, max=1),
         _module(PLANNER, "MAX_CODE_NAME_WORDS", "Keyword name words", "int", "Naming",
                 "Longest keyword name built from a label", min=1, max=20),
         _module(PLANNER, "MIN_STEM_LENGTH", "Prefix match length", "int", "Matching",
                 "Shortest common prefix counted as the same word", min=2, max=10),
         _module(PLANNER, "UNPLACED_PAGE", "Page for unplaced steps", "str", "Naming",
                 "Page name used when a step names no page"),
     ]},
    {"id": "locator", "name": "Locator", "file": LOCATOR, "uses_model": True,
     "about": "Finds the element for each step in the recorded scans with the local model.",
     "params": [
         _module(LOCATOR, "MODEL", "Model", "str", "Model", "Ollama model name"),
         _module(LOCATOR, "OLLAMA_URL", "Ollama URL", "str", "Model", "generate endpoint"),
         _module(LOCATOR, "NUM_CTX", "Context size (tokens)", "int", "Model",
                 "Must equal the planner's", min=2048, max=131072),
         _module(LOCATOR, "FILTER_OUTPUT_TOKENS", "Filter answer tokens", "int", "Model",
                 "num_predict of filter calls", min=32, max=8192),
         _module(LOCATOR, "DECIDE_OUTPUT_TOKENS", "Decide answer tokens", "int", "Model",
                 "num_predict of decide calls", min=32, max=8192),
         _module(LOCATOR, "REQUEST_TIMEOUT", "Request timeout (s)", "int", "Model",
                 "Per model call", min=10, max=7200, affects_cache=False),
         _module(LOCATOR, "UNLOAD_EVERY_CALL", "Unload model every call", "bool", "Model",
                 "Otherwise once per run"),
         _module(LOCATOR, "MAX_ATTEMPTS", "Attempts per call", "int", "Retries",
                 "Call plus retries", min=1, max=10),
         _module(LOCATOR, "RETRY_TEMPERATURE", "Retry temperature", "float", "Retries",
                 "First attempt uses 0", min=0, max=2),
         _module(LOCATOR, "MAX_BATCH_SIZE", "Elements per filter call", "int", "Candidate search",
                 "", min=5, max=500),
         _module(LOCATOR, "KEEP_PER_BATCH", "Kept per batch (top-k)", "int", "Candidate search",
                 "Candidates kept per step per call", min=1, max=20),
         _module(LOCATOR, "FINAL_POOL_SIZE", "Final pool size", "int", "Candidate search",
                 "Stop filtering at this many candidates", min=1, max=50),
         _module(LOCATOR, "MAX_ROUNDS", "Filter rounds", "int", "Candidate search", "",
                 min=1, max=20),
         _module(LOCATOR, "CHARS_PER_TOKEN_ESTIMATE", "Characters per token", "float",
                 "Prompt budget", "Used to fit prompts in the context", min=1, max=8),
         _module(LOCATOR, "MAX_EVIDENCE_TEXT", "Evidence text length", "int", "Prompt budget",
                 "Characters of element text sent", min=20, max=1000),
         _module(LOCATOR, "MAX_SECTION_TEXT", "Section text length", "int", "Prompt budget",
                 "", min=20, max=1000),
         _module(LOCATOR, "MAX_SEEN_ON", "Page-text evidence items", "int", "Prompt budget",
                 "", min=1, max=50),
         _module(LOCATOR, "MIN_PAGE_COVERAGE", "Page-name match", "float", "Evidence gates",
                 "Share of words needed to match a page name", min=0, max=1),
         _module(LOCATOR, "READ_PLACE_COVERAGE", "Read-step place words", "float",
                 "Evidence gates", "", min=0, max=1),
         _module(LOCATOR, "NAMED_COVERAGE", "Named element coverage", "float", "Evidence gates",
                 "Evidence gate for a named element", min=0, max=1),
         _module(LOCATOR, "TYPO_SIMILARITY", "Typo similarity", "float", "Diagnosis",
                 "Similarity reported as a likely typo", min=0, max=1),
         _module(LOCATOR, "MIN_TYPO_LENGTH", "Shortest typo word", "int", "Diagnosis", "",
                 min=1, max=20),
         _module(LOCATOR, "NEAR_MISS_COUNT", "Near misses reported", "int", "Diagnosis",
                 "Rejected candidates listed in a NO_MATCH", min=0, max=20),
     ]},
    {"id": "supervisor", "name": "Supervisor (Claude)", "file": SUPERVISOR, "uses_model": True,
     "about": "Claude checks what the route, plan, locate, pages, generate and run stages made, and fixes it "
              "where the evidence allows (plan-based usage of your Claude plan, no API key). fix: check and "
              "fix; report: findings only; off: not checked. Each build's Claude calls are in its "
              "claude_usage.json.",
     "params": [
         _module(SUPERVISOR, f"SUPERVISE_{stage.upper()}", f"Supervise {stage_title(stage)} ({stage})", "enum", "Stages",
                 help_, choices=SUPERVISE_MODES, affects_cache=False)
         for stage, help_ in (
             ("route", "Identify pages: the page state each step runs in and its tie to an element - a wrong "
                       "state or tie is dropped, a step the route missed is reported"),
             ("plan", "Keyword names and mapping: a keyword is renamed or a step uses another"),
             ("locate", "Chosen elements and open-first clicks: another checked candidate, NO_MATCH, a click dropped"),
             ("pages", "The page each keyword is placed on: a keyword is moved to the page its steps run on"),
             ("generate", "The keywords against their steps: the fix is made in plan / locate, then built again"),
             ("run", "A failed run's cause: the fix is made, then built and run again"),
         )
     ] + [
         _module(SUPERVISOR, "MAX_FIX_ROUNDS", "Fix rounds per build", "int", "Limits",
                 "How often a build runs again from an earlier stage for a fix", min=0, max=5,
                 affects_cache=False),
         _module(SUPERVISOR, "MAX_CANDIDATES", "Candidates shown per step", "int", "Limits",
                 "Locate check: other candidates listed for each step", min=1, max=20, affects_cache=False),
     ]},
    {"id": "gap_pages", "name": "Pages for gaps (models)", "file": "orchestrator.py", "uses_model": True,
     "about": "Identify pages: a step on no page the route reaches is offered, with the crawled pages that show "
              "its element, to the local model and then Claude (Models: gap_pages), which pick the page it happens "
              "on or none; the route goes on from that page. Code checks first: only pages showing the step's "
              "element are offered.",
     "params": [
         _module("orchestrator.py", "GAP_PAGES", "Pick pages for gaps in a build", "bool", "Build",
                 "On: a model picks among the crawled pages showing the step. Off: no model call; the step stays "
                 "a gap and Find elements searches the closest states"),
     ]},
    {"id": "run_heal", "name": "Heal during the run (models)", "file": "orchestrator.py", "uses_model": True,
     "about": "A build's run (with discovery): a step whose element does not show is healed while the test runs - "
              "the page scanned, the element found again as a discovery round finds it (code, then the local model, "
              "then Claude), the run goes on. After the run a step the build added (Enrich Test Cases) takes its new "
              "element at once; a step as written waits for review. What cannot be healed goes to the discovery "
              "rounds.",
     "params": [
         _module("orchestrator.py", "RUN_HEAL", "Heal steps during the run", "bool", "Build",
                 "On: a missing element is found again while the test runs. Off: the step fails and the discovery "
                 "rounds capture its page", affects_cache=False),
     ]},
    {"id": "concrete_steps", "name": "Make concrete (Claude)", "file": "concrete_steps.py", "uses_model": True,
     "about": "Abstract steps a build finds (no action word, several actions, no control named) are made "
              "concrete by Claude in a copy the build reads; the test case file is never changed. Proposals "
              "made earlier and your decisions on the Make concrete page apply either way.",
     "params": [
         _module("concrete_steps.py", "CONVERT_IN_BUILD", "Make abstract steps concrete in a build", "bool",
                 "Build", "On: Claude converts a test's abstract steps once per version of its steps. Off: no "
                          "Claude call; abstract steps are built as written"),
     ]},
    {"id": "test_data", "name": "Test data rules", "file": "test_data.json", "uses_model": False,
     "about": "Decides which quoted values in steps are data (keyword arguments) and which "
              "are fixed labels. Applied on save; used by every following build.",
     "params": [
         _p("marker", "Data marker", "str", "Rules", "file", "test_data.json:marker",
            required=True, help="A value between two markers is always data"),
         _p("min_repeated_items", "Minimum repeated items", "int", "Rules", "file",
            "test_data.json:min_repeated_items", min=1, max=100),
         _p("chrome_words", "Site chrome words", "list", "Words", "file",
            "test_data.json:chrome_words"),
         _p("data_kinds", "Data kinds", "objmap", "Data kinds", "file",
            "test_data.json:data_kinds",
            item=[{"key": "step_words", "label": "Step words", "type": "list"},
                  {"key": "element_words", "label": "Element words", "type": "list"}]),
     ]},
    {"id": "action_catalog", "name": "Action catalog", "file": "action_catalog.json",
     "uses_model": False,
     "about": "The actions steps can use and the words that name them; read by the planner, "
              "locator and test data rules. The orchestrator re-plans automatically when it "
              "changes.",
     "params": [
         _p("verify_phrases.phrases", "Verify phrases", "list", "Verify", "file",
            "action_catalog.json:verify_phrases.phrases"),
         _p("actions", "Actions", "objmap", "Actions", "file", "action_catalog.json:actions",
            fixed_keys=True,
            item=[{"key": "words", "label": "Words", "type": "list"},
                  {"key": "supported", "label": "Supported", "type": "bool"},
                  {"key": "changes_page", "label": "Changes the page", "type": "bool"},
                  {"key": "element", "label": "Element", "type": "enum",
                   "choices": ["none", "optional", "required"]},
                  {"key": "example", "label": "Example", "type": "str"}]),
     ]},
]

AGENT_BY_ID = {a["id"]: a for a in AGENTS}
FILE_TARGETS = {"test_data.json", "action_catalog.json"}


# ============================================================
# Reading module constants (read only)
# ============================================================

# A constant set from the model config's one place (ARC-55: MODEL = model_backend.local_model()): its value is that
# function's answer, read from the pipeline's own model_backend beside the file.
MODEL_CONFIG_CALLS = ("local_model", "local_url", "embed_model")


def _model_config_value(path, node):
    if not (isinstance(node, ast.Call) and not node.args and not node.keywords
            and isinstance(node.func, ast.Attribute) and node.func.attr in MODEL_CONFIG_CALLS
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "model_backend"):
        raise ValueError("not a model config call")
    from qeip.commands import load_pipeline_module
    try:
        return getattr(load_pipeline_module(path.parent / "model_backend.py"), node.func.attr)()
    except Exception as error:          # noqa: BLE001 - an unreadable config is a value left out, as before
        raise ValueError(str(error)) from error


# A script whose code was split into parts (ARC-60): its settings may be in any of the files that start with the prefix.
PART_PREFIXES = {"locator_agent.py": "locator_"}


def source_files(path):
    """[path] and, for a script split into parts (PART_PREFIXES), its part files, sorted by name."""
    prefix = PART_PREFIXES.get(path.name)
    return [path] + sorted(p for p in path.parent.glob(prefix + "*.py") if p.name != path.name) if prefix else [path]


def read_constants(path, names):
    """{name: literal value} of top-level assignments (a model config call counts: its value); unreadable ones are
    left out. A script split into parts is read as a whole: the first assignment found wins."""
    found = {}
    for file in source_files(path):
        try:
            tree = ast.parse(file.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id in names:
                try:
                    found.setdefault(node.targets[0].id, ast.literal_eval(node.value))
                except ValueError:
                    try:
                        found.setdefault(node.targets[0].id, _model_config_value(file, node.value))
                    except ValueError:
                        pass
    return found


def _comment(data, path):
    """The '//key' comment written next to a key in a pipeline JSON file."""
    parts = path.split(".")
    parent = schema.get_path(data, ".".join(parts[:-1])) if len(parts) > 1 else data
    if isinstance(parent, dict):
        note = parent.get("//" + parts[-1])
        return note if isinstance(note, str) else None
    return None


# ============================================================
# AgentConfig
# ============================================================

class AgentConfig:
    FILE = "agents.json"

    def __init__(self, paths):
        self.paths = paths
        self.file = paths.config / self.FILE
        if not self.file.exists():
            write_json(self.file, {})

    # ---------------- storage ----------------

    def overrides(self):
        return read_json(self.file, {}) or {}

    def _file_path(self, name):
        if name in FILE_TARGETS:      # the rules the portal edits: in QEIP_HOME's config when that is set (GAP-94)
            from qeip.config import state_home
            return state_home().config_file(name, self.paths.src / name)
        return self.paths.src / name

    def module_applied(self, file):
        """True when the script reads QE_AGENT_OVERRIDES (qe_common.overrides_for)."""
        try:
            text = "\n".join(part.read_text(encoding="utf-8") for part in source_files(self.paths.src / file))
        except OSError:
            return False
        return re.search(r'overrides_for\(\(?[^)]*"' + re.escape(file) + '"', text) is not None

    def overrides_by_file(self):
        """{script file: {CONSTANT: value}} of overridden module parameters."""
        out = {}
        over_all = self.overrides()
        for agent in AGENTS:
            over = over_all.get(agent["id"], {})
            for p in agent["params"]:
                if p["route"] == "module" and p["key"] in over:
                    file, name = p["target"].split(":")
                    out.setdefault(file, {})[name] = over[p["key"]]
        return out

    def write_overrides_file(self):
        """Write data/overrides/<hash>.json for a job; None when nothing is overridden."""
        data = self.overrides_by_file()
        if not data:
            return None
        blob = json.dumps(data, sort_keys=True)
        # named by content: a queued job keeps the values it was queued with
        path = self.paths.data / "overrides" / f"{hashlib.sha256(blob.encode('utf-8')).hexdigest()[:12]}.json"
        if not path.exists():
            write_json(path, data)
        return path

    def _file_data(self, name):
        return read_json(self._file_path(name), {}) or {}

    def _defaults(self, agent):
        """Default value of every parameter of an agent."""
        out = {}
        modules = {}
        for p in agent["params"]:
            if p["route"] == "module":
                file, name = p["target"].split(":")
                modules.setdefault(file, set()).add(name)
        consts = {f: read_constants(self.paths.src / f, names) for f, names in modules.items()}
        for p in agent["params"]:
            if p["route"] == "module":
                file, name = p["target"].split(":")
                out[p["key"]] = consts[file].get(name)
            elif p["route"] != "file":
                out[p["key"]] = p.get("default")
        return out

    # ---------------- values ----------------

    def effective(self, agent_id):
        agent = AGENT_BY_ID[agent_id]
        values = self._defaults(agent)
        over = self.overrides().get(agent_id, {})
        for p in agent["params"]:
            if p["route"] == "file":
                file, key = p["target"].split(":", 1)
                values[p["key"]] = schema.get_path(self._file_data(file), key)
            elif p["key"] in over:
                values[p["key"]] = over[p["key"]]
        return values

    def describe(self):
        """Registry with defaults, overrides, help from file comments and status."""
        out = []
        over_all = self.overrides()
        for agent in AGENTS:
            defaults = self._defaults(agent)
            over = over_all.get(agent["id"], {})
            params = []
            for p in agent["params"]:
                item = dict(p)
                if p["route"] == "file":
                    file, key = p["target"].split(":", 1)
                    data = self._file_data(file)
                    item["value"] = schema.get_path(data, key)
                    item["default"] = None
                    item["overridden"] = False
                    note = _comment(data, key)
                    if note and not item.get("help"):
                        item["help"] = note
                    item["applied"] = True
                else:
                    item["default"] = defaults.get(p["key"])
                    item["overridden"] = p["key"] in over
                    item["value"] = over.get(p["key"], item["default"])
                    item["applied"] = p["route"] != "module" or \
                        self.module_applied(p["target"].split(":")[0])
                params.append(item)
            out.append({k: agent[k] for k in ("id", "name", "file", "uses_model", "about")}
                       | {"params": params, "warnings": self.cross_checks(agent["id"])})
        return out

    def cross_checks(self, agent_id):
        warnings = []
        if agent_id in ("planner", "locator"):
            plan, loc = self.effective("planner"), self.effective("locator")
            if plan.get("NUM_CTX") != loc.get("NUM_CTX"):
                warnings.append("Planner and locator context sizes differ: Ollama reloads the "
                                "model between the plan and locate stages.")
            if plan.get("OLLAMA_URL") != loc.get("OLLAMA_URL"):
                warnings.append("Planner and locator use different Ollama URLs.")
            url = (plan if agent_id == "planner" else loc).get("OLLAMA_URL") or ""
            if "//localhost" in url:
                warnings.append("The Ollama URL names localhost: on Windows each call tries IPv6 (::1) first, "
                                "where Ollama does not listen, and loses about 2 s. "
                                + url.replace("//localhost", "//127.0.0.1", 1)
                                + " avoids it (a new URL makes the next build ask the model again).")
        return warnings

    # ---------------- saving ----------------

    def save(self, agent_id, changes):
        """changes {param: value | None (reset)}. Returns (before, after); ValueError(errors)."""
        agent = AGENT_BY_ID.get(agent_id)
        if agent is None:
            raise ValueError({"agent": f"unknown agent {agent_id}"})
        specs = agent["params"]
        clean, errors = schema.validate_changes(specs, changes)
        by_key = {p["key"]: p for p in specs}
        if agent_id == "action_catalog" and "actions" in clean and clean["actions"] is not None:
            current = self._file_data("action_catalog.json").get("actions", {})
            if set(clean["actions"]) != {k for k in current}:
                errors["actions"] = "actions cannot be added or removed here"
        if errors:
            raise ValueError(errors)
        before, after = {}, {}
        over_all = self.overrides()
        over = over_all.setdefault(agent_id, {})
        file_writes = {}
        for key, value in clean.items():
            spec = by_key[key]
            if spec["route"] == "file":
                if value is None:
                    errors[key] = "file values cannot be reset; enter a value"
                    continue
                file, path = spec["target"].split(":", 1)
                data = file_writes.setdefault(file, self._file_data(file))
                before[key] = schema.get_path(data, path)
                schema.set_path(data, path, value)
                after[key] = value
            else:
                before[key] = over.get(key)
                if value is None:
                    over.pop(key, None)
                else:
                    over[key] = value
                after[key] = value
        if errors:
            raise ValueError(errors)
        for file, data in file_writes.items():
            write_json(self._file_path(file), data, backup_dir=self.paths.backups)
        if not over:
            over_all.pop(agent_id, None)
        write_json(self.file, over_all)
        return before, after

    # ---------------- cache ----------------

    def cache_key(self):
        """Hash of applied parameters that change plan / locate answers.

        Only applied routes count: a saved-but-not-applied value changes nothing
        in the pipeline, so it must not force --fresh."""
        values = {}
        for agent in AGENTS:
            eff = None
            for p in agent["params"]:
                if not p.get("affects_cache"):
                    continue
                if p["route"] in ("cli", "env") or (
                        p["route"] == "module" and self.module_applied(p["target"].split(":")[0])):
                    eff = eff or self.effective(agent["id"])
                    values[f"{agent['id']}.{p['key']}"] = eff.get(p["key"])
        blob = json.dumps(values, sort_keys=True, default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
