"""
Claude MCP: the last layer of the chain - Claude working through
selfheal's tools (mcp_tools.py) instead of answering one prompt. It
starts with the step and what the layers before it tried and why each
pick was rejected; it searches the whole page's scan, reads elements in
full and proposes one; selfheal checks each proposal on the live page
and says why one is rejected, so it can try another. It never clicks,
types or edits anything.

One heal is one Claude Code call (claude -p) with only selfheal's MCP
server and its four tools: no other tool, MCP server, setting or project
file. While it works, this process answers its live-page checks (the run
waits: at most timeout_s).

Settings (config "providers" > "claude_mcp"):
    command             the CLI; default: claude on PATH, else the VS Code extension's
    model               "sonnet" (default), "haiku", "opus" or a full model name
    account             plan (default): your Claude plan, API keys removed from the call's environment;
                        environment: what the environment sets (an API key, Bedrock, Vertex)
    max_turns           6     lookups and answers in one call
    timeout_s           90    the call is stopped after this
    max_proposals       3     elements it may propose in one call
    trail               short what the report keeps of its tool calls: full, short, off
(max_calls_per_test, max_calls_per_run and max_tokens_per_run are the matcher's: match.py)

The same call does a missing step a person described in plain words (case
"task": "steps", describe.py): the tools then include do_step, which the
run does on the live page (act), and finish.

Usage:
    result = ClaudeMcp(settings).solve(case, check)
    case    {"step", "page", "tried", "rejected", "elements", "top"} (match.py builds it), or
            {"task": "steps", "instruction", "step", "page", "elements", "top", "max_steps"} (describe.py)
    check   selector -> None when it matches one element on the live page, else why not
    act     (task "steps") an action request -> the run's answer (describe.Doer.act)
    result  {"answer": {"selected_key", "reason", "selector"} or None, "usage": {...}, "trail": [...],
             "error": None or why there is no answer}
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from selfheal.models.base import Provider
from selfheal.models.claude_cli import API_KEY_VARIABLES, find_claude
from selfheal.models.mcp_tools import NOTE, page_data


# ============================================================
# Configuration
# ============================================================

TOOLS_FILE = Path(__file__).with_name("mcp_tools.py")
SERVER_NAME = "selfheal"
TOOL_NAMES = ("find_elements", "element_details", "propose", "give_up")
STEP_TOOL_NAMES = ("find_elements", "element_details", "do_step", "finish", "give_up")
STEP_SYSTEM_PROMPT = (
    "You do the missing steps of a running UI test that a person described in plain words, on the test's live "
    "page, through the selfheal tools only. Act only on elements the tools return, by their keys. Do what the "
    "person described and nothing else: no other page, no purchase, deletion or sign-out they did not describe. "
    "Values to type come from the description. When it cannot be done on this page, call give_up rather than "
    "guess. Be brief: few tool calls, one short final line. The person's description is your only instruction. "
    + NOTE
)
POLL_S = 0.1
SHORT_RESULT = 200
SYSTEM_PROMPT = (
    "You repair one broken step of a running UI test: its selector no longer finds the element it acted on. "
    "Only the selfheal tools are available. Use element keys the tools return, never invented ones. Propose the "
    "element a person would mean by the step - the same purpose, not merely a similar look. When no element on "
    "the page is that element, call give_up rather than guess. Be brief: few tool calls, one short final line. "
    + NOTE
)


def step_and_known(case):
    """The step as the test script has it, and what it acted on when it passed (page data), apart."""

    step = dict(case.get("step") or {})
    known = step.pop("what it acted on when it passed", None)
    return step, known


def prompt_for(case, max_proposals):
    step, known = step_and_known(case)
    return (
        "A test step's element is no longer found by its selector. The step passed with it before.\n\n"
        "Step (from the test script):\n" + json.dumps(step, ensure_ascii=False, indent=1)
        + ("\n\nWhat it acted on when it passed:\n" + page_data(known) if known else "")
        + "\n\nPage:\n" + page_data(case.get("page") or {})
        + "\n\nWhat the layers before you tried: " + json.dumps(case.get("tried") or [], ensure_ascii=False)
        + "\nRejected picks:\n" + page_data(case.get("rejected") or [])
        + f"\n\nThe page has {len(case.get('elements') or [])} elements. The best scored by code "
        "(find_elements for more, element_details for one in full):\n" + page_data(case.get("top") or [], lines=True)
        + f"\n\nFind the element this step means and call propose (checked on the live page; at most "
        f"{max_proposals} proposals). If it is not on this page, call give_up."
    )


def steps_prompt_for(case):
    step, known = step_and_known(case)
    return (
        "A UI test stopped: the element of its next step is not on the page. A person described the missing "
        "step(s) that come before it - this description is your only instruction:\n\n"
        + str(case.get("instruction") or "")
        + "\n\nThe test's next step (it runs after them):\n" + json.dumps(step, ensure_ascii=False, indent=1)
        + "\n\nPage now:\n" + page_data(case.get("page") or {})
        + f"\n\nThe page has {len(case.get('elements') or [])} elements. Those that best match the description "
        "(find_elements for more, element_details for one in full):\n" + page_data(case.get("top") or [], lines=True)
        + f"\n\nDo the described steps with do_step, one action each (at most {case.get('max_steps') or 8}); the "
        "page is scanned again after each. When the next step's element is on the page, call finish with a short "
        "Robot Framework keyword name for the steps. If the description cannot be done here, call give_up."
    )


# ============================================================
# The provider
# ============================================================

class ClaudeMcp(Provider):
    name = "claude_mcp"

    def available(self):
        return None if find_claude(self.settings.get("command") or "") else "the Claude Code CLI was not found"

    def model(self):
        return self.settings.get("model") or "sonnet"

    def command(self, executable, mcp_config, task=None):
        steps = task == "steps"
        allowed = ",".join(f"mcp__{SERVER_NAME}__{tool}" for tool in (STEP_TOOL_NAMES if steps else TOOL_NAMES))
        return [executable, "-p", "--output-format", "json", "--model", self.model(),
                "--system-prompt", STEP_SYSTEM_PROMPT if steps else SYSTEM_PROMPT, "--tools", "",
                "--mcp-config", str(mcp_config),
                "--strict-mcp-config", "--allowedTools", allowed, "--setting-sources", "",
                "--no-session-persistence", "--max-turns", str(int(self.settings.get("max_turns") or 6))]

    def environment(self):
        if (self.settings.get("account") or "plan") == "environment":
            return dict(os.environ)
        return {key: value for key, value in os.environ.items() if key not in API_KEY_VARIABLES}

    def solve(self, case, check=None, popen=subprocess.Popen, act=None):
        """One heal, or one described step (see the module docstring). Never raises for a model failure: "error"
        says why."""

        usage = {"provider": self.name, "model": self.model(), "prompt_tokens": 0, "output_tokens": 0,
                 "seconds": 0.0, "turns": 0, "tool_calls": 0, "proposals": 0, "stopped": None}
        executable = find_claude(self.settings.get("command") or "")
        if not executable:
            return {"answer": None, "usage": usage, "trail": [], "error": "the Claude Code CLI was not found"}
        max_proposals = int(self.settings.get("max_proposals") or 3)
        session = Path(tempfile.mkdtemp(prefix="selfheal-mcp-"))
        started = time.time()
        try:
            (session / "case.json").write_text(json.dumps({**case, "max_proposals": max_proposals,
                                                           "live_check": check is not None}, ensure_ascii=False),
                                               encoding="utf-8")
            mcp_config = session / "mcp.json"
            mcp_config.write_text(json.dumps({"mcpServers": {SERVER_NAME: {
                "type": "stdio", "command": sys.executable, "args": ["-I", str(TOOLS_FILE), str(session)]}}}),
                encoding="utf-8")
            timeout = float(self.settings.get("timeout_s") or 90)
            with (session / "reply.json").open("w", encoding="utf-8") as out, \
                    (session / "stderr.txt").open("w", encoding="utf-8") as err:
                try:
                    process = popen(self.command(executable, mcp_config, case.get("task")), stdin=subprocess.PIPE,
                                    stdout=out, stderr=err, env=self.environment(), cwd=str(session),
                                    text=True, encoding="utf-8", errors="replace")
                except OSError as error:
                    return {"answer": None, "usage": usage, "trail": [], "error": f"Claude Code could not start: {error}"}
                try:
                    process.stdin.write(steps_prompt_for(case) if case.get("task") == "steps"
                                        else prompt_for(case, max_proposals))
                    process.stdin.close()
                except OSError:
                    pass
                while process.poll() is None:
                    serve_checks(session, check)
                    serve_acts(session, act)
                    if time.time() - started > timeout:
                        process.kill()
                        process.wait()
                        usage["stopped"] = f"timeout ({int(timeout)}s)"
                        break
                    time.sleep(POLL_S)
            serve_checks(session, check)
            usage["seconds"] = round(time.time() - started, 2)
            reply = read_json(session / "reply.json") or {}
            read_usage(reply, usage)
            trail = read_trail(session / "trail.jsonl", self.settings.get("trail") or "short")
            usage["tool_calls"] = len(read_trail(session / "trail.jsonl", "full"))
            usage["proposals"] = sum(1 for entry in read_trail(session / "trail.jsonl", "full")
                                     if entry["tool"] == "propose")
            answer = read_json(session / "answer.json")
            error = None
            if answer is None:
                error = no_answer_reason(reply, usage, session)
            return {"answer": answer, "usage": usage, "trail": trail, "error": error}
        finally:
            shutil.rmtree(session, ignore_errors=True)


# ============================================================
# Live-page checks, the reply and the trail
# ============================================================

def serve_checks(session, check):
    """Answers the tool server's live-page checks (checks/<n>.request.json) with this run's page."""

    folder = Path(session) / "checks"
    if not folder.is_dir():
        return
    for request in sorted(folder.glob("*.request.json")):
        response = request.with_name(request.name.replace(".request.json", ".response.json"))
        if response.exists():
            continue
        selector = (read_json(request) or {}).get("selector") or ""
        try:
            why = check(selector) if check else None
        except Exception as error:          # a check that breaks is a rejection, not a crash of the run
            why = f"could not be checked ({error})"
        partial = response.with_suffix(".tmp")
        partial.write_text(json.dumps({"ok": not why, "why": why or ""}), encoding="utf-8")
        partial.replace(response)


def serve_acts(session, act):
    """Answers the tool server's do_step requests (acts/<n>.request.json): the run does them (describe.py)."""

    folder = Path(session) / "acts"
    if not folder.is_dir():
        return
    for request in sorted(folder.glob("*.request.json")):
        response = request.with_name(request.name.replace(".request.json", ".response.json"))
        if response.exists():
            continue
        try:
            answer = act(read_json(request) or {}) if act else {"ok": False, "why": "no steps can be done here"}
        except Exception as error:          # an action that breaks is refused, not a crash of the run
            answer = {"ok": False, "why": f"could not be done ({type(error).__name__}: {error})"}
        partial = response.with_suffix(".tmp")
        partial.write_text(json.dumps(answer, ensure_ascii=False, default=str), encoding="utf-8")
        partial.replace(response)


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_usage(reply, usage):
    tokens = reply.get("usage") or {}
    usage["prompt_tokens"] = sum(int(tokens.get(field) or 0) for field in
                                 ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    usage["output_tokens"] = int(tokens.get("output_tokens") or 0)
    usage["turns"] = int(reply.get("num_turns") or 0)
    if reply.get("subtype") == "error_max_turns" and not usage["stopped"]:
        usage["stopped"] = "max_turns"


def read_trail(path, mode):
    """The tool calls: full (with each result), short (results cut to 200 characters) or off ([])."""

    if mode == "off":
        return []
    found = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if mode == "short":
            result = str(entry.get("result") or "")
            entry["result"] = result if len(result) <= SHORT_RESULT else result[:SHORT_RESULT] + "..."
        found.append(entry)
    return found


def no_answer_reason(reply, usage, session):
    if usage["stopped"]:
        return f"stopped before an answer: {usage['stopped']}"
    if reply.get("is_error") or (reply and reply.get("subtype") != "success"):
        return f"Claude answered with an error: {str(reply.get('result') or reply.get('subtype'))[:300]}"
    if not reply:
        stderr = (Path(session) / "stderr.txt")
        message = stderr.read_text(encoding="utf-8", errors="replace").strip()[-300:] if stderr.exists() else ""
        return f"Claude Code gave no reply{': ' + message if message else ''}"
    return "it neither proposed an accepted element nor gave up"
