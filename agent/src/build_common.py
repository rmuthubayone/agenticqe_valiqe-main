"""
Helpers every stage uses: files, hashes, the stage commands and their logs, the models asked in turn and their
usage log.

Part of the build (ARC-12): orchestrator.py is the entry point. It imports this module, then sets the names in
_ENTRY_NAMES - its settings and folders, and the functions defined in it or in a part imported after this one
- before any function here is called. Every name here is a name of orchestrator too.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import learning_store
import model_backend
import secret_values
import model_usage

# Set by orchestrator.py (wire_parts) from its own names.
_ENTRY_NAMES = (
    "CODE_DIR",
    "DISCOVER_DENY",
    "GAP_PAGES",
    "RUN_HEAL",
    "MODEL_STAGE_TIMEOUT_S",
    "RUN_TIMEOUT",
)


class BuildSettings:
    """
    The switches of one build, read once from the command line and the module defaults (ARC-61): whether a step
    that no state shows is placed by a model's pick (gap_pages), whether a discovery run heals (run_heal) and
    whether a step that did what deny_actions name stops further rounds (discover_deny). Passed with the build's
    arguments, so two builds in one process do not share them.
    """

    __slots__ = ("gap_pages", "run_heal", "discover_deny")

    def __init__(self, gap_pages, run_heal, discover_deny):
        self.gap_pages, self.run_heal, self.discover_deny = bool(gap_pages), bool(run_heal), bool(discover_deny)

    def __eq__(self, other):
        return isinstance(other, BuildSettings) and all(getattr(self, n) == getattr(other, n) for n in self.__slots__)

    def __repr__(self):
        return "BuildSettings(" + ", ".join(f"{n}={getattr(self, n)}" for n in self.__slots__) + ")"


def build_settings(args=None):
    """
    The build's settings: the ones its arguments carry (set once at the start of a build, args.build_settings),
    else made from the module names GAP_PAGES, RUN_HEAL and DISCOVER_DENY (the defaults the platform's overrides
    set) and the run's --discover-allow-denied.
    """

    carried = getattr(args, "build_settings", None)
    if isinstance(carried, BuildSettings):
        return carried
    allowed = getattr(args, "discover_allow_denied", None)
    return BuildSettings(GAP_PAGES, RUN_HEAL, DISCOVER_DENY if allowed is None else not allowed)


class StageError(Exception):
    pass


# ============================================================
# Helpers
# ============================================================

def load(path):
    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def save(path, data):
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=4, ensure_ascii=False)


# A module whose code was split into parts (ARC-60): the entry file and the files that start with the prefix are one
# piece of code, so a change in any part changes the hash of the module and the build's reuse follows it.
CODE_PARTS = {"locator_agent.py": "locator_"}


def code_parts(path):
    """[path] and, for a module split into parts (CODE_PARTS), its part files, sorted by name."""
    path = Path(path)
    prefix = CODE_PARTS.get(path.name)
    return [path] + sorted(p for p in path.parent.glob(prefix + "*.py") if p.name != path.name) if prefix else [path]


def file_hash(path):
    """SHA-256 of the file with Windows line endings read as Unix ones, so worktrees whose git settings differ
    (autocrlf) find each other's reused results (ARC-65). A file with only Unix endings hashes as before. A module
    split into parts (code_parts) hashes its files together."""
    files = code_parts(path)
    if len(files) > 1:
        return hashlib.sha256("\n".join(f"{f.name} {_file_hash(f)}" for f in files).encode("utf-8")).hexdigest()
    return _file_hash(path)


def _file_hash(path):
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def agent(script):
    return [sys.executable, CODE_DIR / script]


def log_lines(log_file, pattern):
    """
    Lines of a stage log matching pattern (for the summary).
    """

    try:
        text = Path(log_file).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    return [
        re.sub(r"^WARNING:\s*", "", line.strip())
        for line in text.splitlines()
        if re.search(pattern, line)
    ]


# ============================================================
# Running stage commands
# ============================================================

def child_env():
    """
    The environment for the stages' processes. PYTHONIOENCODING is plain
    "utf-8": Robot Framework takes the variable as an encoding name, so the
    "utf-8:surrogateescape" some terminals set (encoding:errors, valid for
    Python) fails in robot with "unknown encoding" when its output is piped.
    """

    return {**os.environ, "PYTHONIOENCODING": "utf-8"}


from process_tree import KILL_GRACE_SECONDS, kill_tree, new_group_kwargs  # noqa: E402,F401  (BUG-129: one shared stop)


def run_process(command, log, timeout=None, env=None, cwd=None):
    """
    Runs a command, its output into the open log file. Returns its exit
    code, or None when it ran longer than `timeout` seconds and was
    stopped (with everything it started). env: variables added for it.
    """

    process = subprocess.Popen(
        [str(part) for part in command], stdout=log, stderr=subprocess.STDOUT, env={**child_env(), **(env or {})},
        cwd=cwd, **new_group_kwargs(),
    )
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(process)
        log.write(f"\nSTOPPED: still running after {timeout} s (--run-timeout)\n")
        return None


def usage_env(context, stage):
    """Where the stage's model calls log their tokens (model_usage.py): the test's log, its stage and build."""

    return {
        model_usage.LOG_ENV: str(context["logs"] / MODEL_USAGE_FILE),
        model_usage.STAGE_ENV: stage,
        model_usage.BUILD_ENV: context.get("build") or "",
        # The examples the stage's prompts are shown (learning_store.note_shown), kept in the build's own logs.
        learning_store.SHOWN_LOG_ENV: str(context["logs"] / SHOWN_LOG_FILE),
        # The test whose steps the model stages are shown corrections for (a replay holds its own out).
        learning_store.TEST_ENV: Path(context["out"]).name if context.get("out") else "",
        # The application the stage's records are learned in and its examples are of (NEW-322).
        learning_store.APP_ENV: learning_app(context),
        learning_store.PROJECT_ENV: learning_project(context),
    }


def learning_app(context):
    """The application a build learns in and is shown corrections of: its --framework APP (Apps/<APP>/); "" without
    one (nothing is shown, a record keeps no application)."""

    return str(getattr(context.get("args"), "framework", None) or "").strip()


def learning_project(context):
    """The project a build learns in and is shown corrections of: its job's (learning_store.current_project, which
    the portal sets for every job); "" for a build started outside the portal."""

    return learning_store.current_project()


REPORT_FILE = "run_report.json"     # <out>/: the build's report, where every stage writes its facts
LEARNING_SCOPE = "learning_scope"   # the report's {"app", "project"} the build learned in (learning_scope)


def learning_scope(context):
    """{"app", "project"} the build learns in (learning_app, learning_project), kept in its report (LEARNING_SCOPE) so
    a later hand-run step on the test's outputs (supervisor.py --undo) acts on this build's records."""

    return {"app": learning_app(context), "project": learning_project(context)}


def kept_learning_scope(out):
    """{"app", "project"} the build of the test's outputs out learned in, as its report keeps them (learning_scope);
    None for outputs of a build that kept none (made before builds kept it, or with no report)."""

    path = Path(out) / REPORT_FILE
    try:
        scope = json.loads(path.read_text(encoding="utf-8")).get(LEARNING_SCOPE) if path.exists() else None
    except (OSError, ValueError, AttributeError):
        return None
    return {"app": str(scope.get("app") or ""), "project": str(scope.get("project") or "")} \
        if isinstance(scope, dict) else None


def model_stage(context, stage, command, **kwargs):
    """run_command for a stage that calls a model, stopped after
    MODEL_STAGE_TIMEOUT_S (ARC-15)."""

    timeout = MODEL_STAGE_TIMEOUT_S or None
    code = run_command(context, stage, command, timeout=timeout, **kwargs)
    if code is None:
        raise StageError(f"{stage} ran longer than {MODEL_STAGE_TIMEOUT_S} s and was stopped "
                         f"(orchestrator.py MODEL_STAGE_TIMEOUT_S)")
    return code


def run_command(context, stage, command, allowed_codes=(0,), label=None,
                quiet=False, timeout=None, env=None, cwd=None):
    """
    Runs one stage command (or one part of a stage: label names the
    part), its output appended to logs/<stage>.log. quiet: no status
    line (a part before the last). Returns the exit code; None when it ran
    longer than `timeout` seconds and was stopped (stage status TIMEOUT).
    Raises StageError on failure.
    """

    log_file = context["logs"] / f"{stage}.log"
    report = context["report"]
    label = label or stage
    started = time.time()

    if not quiet:
        print(f"  [{stage}] ...", end="", flush=True)

    code = run_logged(log_file, command, timeout, env={**usage_env(context, stage), **(env or {})}, cwd=cwd,
                      test_case=context.get("test_case"))

    entry = report["stages"].setdefault(stage, {"seconds": 0, "log": str(log_file)})
    entry["seconds"] = round(entry["seconds"] + time.time() - started, 1)

    if code is None:
        entry["status"] = RUN_TIMEOUT
        entry["timeout_s"] = timeout
        return None

    if code not in allowed_codes:
        entry["status"] = "FAILED"

        if quiet:
            print(f"  [{stage}] ...", end="")

        print(f" FAILED at {label} - see {log_file}")
        raise StageError(f"{label} failed (exit {code}); see {log_file}")

    entry["status"] = "OK"

    if not quiet:
        print(f" ok ({entry['seconds']}s)")

    return code


def run_logged(log_file, command, timeout=None, env=None, cwd=None, append=True, runner=None, test_case=None):
    """NEW-46: the one way a command's output reaches a log file of the build: the command line and its output
    are written to `log_file` (appended, or replacing it with append=False), then this command's part of the
    log is cleaned of secret values (clean_log) before the command's stage goes on - nothing raw is left for a
    later copy (the failed attempt's logs). Every writer of a stage log goes through here.
    runner: the process runner a caller's module holds (the orchestrator's shared names; tests replace it), else
    run_process. test_case: the build's test case, whose secret data is hidden too (NEW-319)."""

    log_start = log_file.stat().st_size if append and log_file.exists() else 0
    try:
        with open(log_file, "a" if append else "w", encoding="utf-8") as log:
            log.write(f"$ {' '.join(str(part) for part in command)}\n")
            log.flush()
            return (runner or run_process)(command, log, timeout, env=env, cwd=cwd)
    finally:
        clean_log(log_file, log_start, test_case)   # also when the runner raised: what was written is cleaned


def clean_log(log_file, start, test_case=None):
    """The part of a stage log written since `start` with the build's secret values hidden: the one value set
    the build report hides (secret_values.redact_report - the credentials' values, QE_SECRET_* and the test case's
    secret data; a number secret only where it stands alone, a short one only quoted), so a value a page or a
    command printed does not stay in the log."""

    from safe_files import replace_with

    try:
        data = log_file.read_bytes()
        text = data[start:].decode("utf-8", errors="replace")
        clean = secret_values.redact_report(text, test_case)
        if clean != text:                        # a whole new log, never a half-written one
            replace_with(log_file, lambda spare: spare.write_bytes(data[:start] + clean.encode("utf-8")))
    except OSError as error:                     # cleaning never fails the stage
        print(f"  (the log {log_file.name} could not be cleaned of secret values: {type(error).__name__})")


def reset_log(context, stage):
    (context["logs"] / f"{stage}.log").write_text("", encoding="utf-8")


def ask_models(prompt, schema, activity, purpose, logs, build, accept, stage="discover"):
    """
    The local model's answer, else Claude's when the activity escalates
    (model_config.json): (value, backend) of the first answer accept(answer)
    takes - accept returns (taken, value) - else (None, None). A backend
    that fails or answers what accept does not take hands on to the next.
    """

    for escalated in (False, True):
        if escalated and not model_backend.escalates(activity):
            break
        backend = model_backend.backend_for(activity, escalated)
        try:
            with usage_logged(logs, build, stage):
                result = model_backend.generate(prompt, schema, activity, escalated=escalated)
                model_usage.record(result, activity, purpose=purpose)
            taken, value = accept(json.loads(result["response"]))
        except Exception as error:      # the next backend, else none
            print(f"  [{stage}] {backend} gave no answer: {str(error)[:120]}")
            continue
        if taken:
            return value, backend
        print(f"  [{stage}] {backend}'s answer was not one it could give")
    return None, None


class usage_logged:
    """Model calls made in this process logged as the build's (model_usage.py), stage "discover" or `stage`."""

    def __init__(self, logs, build, stage="discover"):
        self.env = {model_usage.LOG_ENV: str(Path(logs) / MODEL_USAGE_FILE), model_usage.STAGE_ENV: stage,
                    model_usage.BUILD_ENV: build}

    def __enter__(self):
        self.saved = {name: os.environ.get(name) for name in self.env}
        os.environ.update(self.env)

    def __exit__(self, *exc):
        for name, value in self.saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


# The models' usage, logged per build

SHOWN_LOG_FILE = "learning_shown.jsonl"       # <out>/logs/: the examples each stage's prompts were shown, one line per prompt
MODEL_USAGE_FILE = "model_usage.jsonl"         # <out>/logs/: the models' tokens (local and Claude), one line per call
CLAUDE_USAGE_FILE = "claude_usage.json"        # <out>/: this build's Claude calls, each with its tokens (plan-based usage)
CLAUDE_USAGE_DIR = "claude_usage"              # <out>/logs/claude_usage/<build>.json: every build's and run's
