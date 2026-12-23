"""
Token use of the models: one JSON line per call the agents make to
Ollama or to Claude (model_backend.py), for approximating what a
frontier model would use and seeing what Claude did use.

Each line: when, the orchestrator stage (QE_STAGE), the agent and what
the call was for (purpose: a locator filter / decide / choose round, a
plan batch, a task name), the steps it was about, the attempt, the
model, prompt tokens (Ollama's prompt_eval_count), output tokens
(eval_count) and seconds (load, prompt, output, total).

backend: "local" or "claude". Claude runs on the user's Claude plan
(model_backend.py): its tokens are plan-based usage, counted towards the
plan's usage limits - claude_usage() lists a build's Claude calls.

The local counts are Qwen's tokenizer's: another model's tokenizer counts the
same text somewhat differently. The agents unload
the model before each call, so no prompt prefix is cached and the prompt
count is the whole prompt. A call that failed after the model answered
(invalid JSON, a rejected answer) still used its tokens and is logged.

Where: the file QE_MODEL_USAGE_LOG names (the orchestrator sets it to
generated/<test>/logs/model_usage.jsonl for each stage, with the build
in QE_MODEL_BUILD: the run report totals that build's calls), else
agent/output/model_usage.jsonl. Logging never stops an agent.

Usage:
    python agent\\src\\model_usage.py <model_usage.jsonl>   totals per stage and purpose
"""

import hashlib
import json
import os
import sys
import time
from pathlib import Path

from workspace import output_dir


# ============================================================
# Configuration
# ============================================================

LOG_ENV = "QE_MODEL_USAGE_LOG"
STAGE_ENV = "QE_STAGE"
BUILD_ENV = "QE_MODEL_BUILD"

NANOSECONDS = 1e9


# ============================================================
# Recording
# ============================================================

def log_file():
    return Path(os.environ.get(LOG_ENV) or output_dir(__file__) / "model_usage.jsonl")


def seconds(result, field):
    value = result.get(field)

    return round(value / NANOSECONDS, 3) if isinstance(value, (int, float)) else None


def prompt_hash(text):
    """A short fingerprint of a prompt (ARC-53): tells two calls had the same prompt, never shows it."""

    return hashlib.sha256(str(text).encode("utf-8", "replace")).hexdigest()[:16] if text else None


def outcome(result):
    """What became of the call: ok, error (it failed) or the reason it stopped early (e.g. length)."""

    reason = result.get("done_reason")

    return "ok" if reason in (None, "", "stop") else str(reason)


def entry(result, agent, purpose=None, steps=None, attempt=None):
    """The log line for one Ollama answer (its /api/generate JSON)."""

    prompt_tokens = int(result.get("prompt_eval_count") or 0)
    output_tokens = int(result.get("eval_count") or 0)

    line = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "build": os.environ.get(BUILD_ENV) or None,
        "stage": os.environ.get(STAGE_ENV),
        "agent": agent,
        "purpose": purpose,
        "backend": result.get("backend") or "local",
        "model": result.get("model"),
        "prompt_tokens": prompt_tokens,
        "output_tokens": output_tokens,
        "total_tokens": prompt_tokens + output_tokens,
        "cache_read_tokens": int(result.get("cache_read_tokens") or 0),
        "cache_write_tokens": int(result.get("cache_write_tokens") or 0),
        "seconds": seconds(result, "total_duration"),
        "load_seconds": seconds(result, "load_duration"),
        "prompt_seconds": seconds(result, "prompt_eval_duration"),
        "output_seconds": seconds(result, "eval_duration"),
        "done_reason": result.get("done_reason"),
        "prompt_hash": result.get("prompt_hash"),
        "outcome": outcome(result),
        "prompt_id": result.get("prompt_id"),
        "prompt_version": result.get("prompt_version"),
    }

    if steps:
        line["steps"] = [str(step) for step in steps]

    if attempt is not None:
        line["attempt"] = attempt

    return line


def record(result, agent, purpose=None, steps=None, attempt=None):
    """Appends one call's token use to the log; never raises."""

    try:
        path = log_file()
        path.parent.mkdir(parents=True, exist_ok=True)

        with open(path, "a", encoding="utf-8") as file:
            file.write(json.dumps(entry(result, agent, purpose, steps, attempt)) + "\n")
    except (OSError, TypeError, ValueError) as error:
        print(f"  (model usage not logged: {error})", file=sys.stderr)


# ============================================================
# Summary
# ============================================================

def read(path):
    lines = []

    if not Path(path).exists():
        return lines

    for text in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            lines.append(json.loads(text))
        except ValueError:
            continue

    return lines


def totals(lines):
    return {
        "calls": len(lines),
        "failed_calls": sum(1 for line in lines if (line.get("outcome") or "ok") != "ok"),
        "prompt_tokens": sum(line.get("prompt_tokens") or 0 for line in lines),
        "output_tokens": sum(line.get("output_tokens") or 0 for line in lines),
        "total_tokens": sum(line.get("total_tokens") or 0 for line in lines),
        "cache_read_tokens": sum(line.get("cache_read_tokens") or 0 for line in lines),
        "cache_write_tokens": sum(line.get("cache_write_tokens") or 0 for line in lines),
        "seconds": round(sum(line.get("seconds") or 0 for line in lines), 1),
        "largest_prompt": max((line.get("prompt_tokens") or 0 for line in lines), default=0),
    }


def summarize(path, build=None):
    """
    {"calls", "prompt_tokens", "output_tokens", "total_tokens",
    "seconds", "largest_prompt", "by_stage": {stage: totals},
    "by_purpose": {"agent purpose": totals}, "log"} of a usage log -
    only one build's calls when `build` is given; None without calls.
    """

    lines = [line for line in read(path) if build is None or line.get("build") == build]

    if not lines:
        return None

    def grouped(key):
        groups = {}

        for line in lines:
            groups.setdefault(key(line), []).append(line)

        return {name: totals(group) for name, group in groups.items()}

    pairs = {}

    for line in lines:
        pairs.setdefault((line.get("stage") or "-", line.get("backend") or "local", line.get("model") or ""),
                         []).append(line)

    return {
        **totals(lines),
        "by_stage": grouped(lambda line: line.get("stage") or "-"),
        "by_purpose": grouped(lambda line: " ".join(filter(None, (line.get("agent"), line.get("purpose")))) or "-"),
        "by_backend": grouped(lambda line: line.get("backend") or "local"),
        # each stage's calls by the backend and model that answered them: what the platform's ledger records of a
        # build (ingest.model_rows), the one source of the Usage screen and the Build trend
        "by_stage_backend": [{"stage": stage, "backend": backend, "model": model, **totals(group)}
                             for (stage, backend, model), group in sorted(pairs.items())],
        "log": str(path),
    }


def summary_lines(summary):
    if not summary:
        return ["model: no calls"]

    lines = [
        f"model: {summary['calls']} calls, {summary['prompt_tokens']} prompt + {summary['output_tokens']} "
        f"output = {summary['total_tokens']} tokens, {summary['seconds']}s (largest prompt "
        f"{summary['largest_prompt']})"
    ]

    for name, group in sorted((summary.get("by_backend") or {}).items()):
        if len(summary["by_backend"]) > 1 or name != "local":
            usage = " (plan-based usage)" if name == "claude" else ""
            lines.append(f"  {name}: {group['calls']} calls, {group['total_tokens']} tokens{usage}")

    for name, group in sorted(summary["by_purpose"].items()):
        lines.append(f"  {name:<24} {group['calls']:>4} calls {group['prompt_tokens']:>9} prompt "
                     f"{group['output_tokens']:>7} output")

    return lines


def claude_usage(path, build=None):
    """
    A build's Claude calls (plan-based usage): {"calls", "prompt_tokens",
    "output_tokens", "total_tokens", "seconds", "by_stage": {stage:
    totals}, "by_agent": {agent: totals}, "list": one entry per call -
    when, stage, agent, purpose, steps, model, its tokens and seconds}.
    The tokens are the CLI's count of the call (approximate: the prompt
    includes Claude Code's own system prompt).
    """

    lines = [line for line in read(path)
             if line.get("backend") == "claude" and (build is None or line.get("build") == build)]
    fields = ("at", "stage", "agent", "purpose", "steps", "model", "prompt_tokens", "output_tokens",
              "total_tokens", "seconds")

    def grouped(key):
        groups = {}

        for line in lines:
            groups.setdefault(line.get(key) or "-", []).append(line)

        return {name: {k: v for k, v in totals(group).items() if k != "largest_prompt"}
                for name, group in groups.items()}

    return {
        **{k: v for k, v in totals(lines).items() if k != "largest_prompt"},
        "by_stage": grouped("stage"),
        "by_agent": grouped("agent"),
        "list": [{field: line.get(field) for field in fields if line.get(field) is not None} for line in lines],
    }


def claude_usage_lines(usage):
    """The build log's lines of its Claude calls."""

    if not usage or not usage["calls"]:
        return ["Claude: not used (plan-based usage: none)"]

    lines = [f"Claude: {usage['calls']} call(s), ~{usage['total_tokens']} tokens of plan-based usage "
             f"({usage['prompt_tokens']} prompt + {usage['output_tokens']} output, {usage['seconds']}s)"]

    for call in usage["list"]:
        lines.append(f"  {call.get('stage') or '-':<9} {(call.get('agent') or '') + ' ' + (call.get('purpose') or ''):<28} "
                     f"{call.get('model') or '':<26} ~{call.get('prompt_tokens', 0)} prompt + "
                     f"{call.get('output_tokens', 0)} output  {call.get('seconds') or 0}s")

    return lines


# ============================================================
# Entry
# ============================================================

def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv

    if len(argv) != 1:
        print(__doc__)
        return 2

    print("\n".join(summary_lines(summarize(argv[0]))))

    return 0


if __name__ == "__main__":
    sys.exit(main())
