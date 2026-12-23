"""
Claude through the Claude Code CLI (claude -p): the user's own Claude
plan, no API key - ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN are removed
from the call's environment. No tools, no MCP servers, no settings or
project files are read (the call runs in the temp folder).

Settings (config "providers" > "claude"):
    command     the CLI; default: claude on PATH, else the VS Code extension's
    model       "sonnet" (default), "haiku", "opus" or a full model name
    timeout_s   120
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from selfheal.models.base import SYSTEM_PROMPT, ModelError, Provider, json_answer


EXTENSION_GLOB = "anthropic.claude-code-*"
EXTENSION_BINARY = ("resources", "native-binary")
API_KEY_VARIABLES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


def version_key(path):
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", str(path))
    return tuple(int(part) for part in match.groups()) if match else (0, 0, 0)


def find_claude(command=""):
    """The Claude Code CLI: the command given, else claude on PATH, else the VS Code extension's; None if none."""

    if command:
        return shutil.which(command) or (command if Path(command).exists() else None)
    found = shutil.which("claude")
    if found:
        return found
    name = "claude.exe" if os.name == "nt" else "claude"
    extensions = Path.home() / ".vscode" / "extensions"
    binaries = [folder.joinpath(*EXTENSION_BINARY, name) for folder in extensions.glob(EXTENSION_GLOB)]
    binaries = sorted((b for b in binaries if b.exists()), key=version_key, reverse=True)
    return str(binaries[0]) if binaries else None


class ClaudeCli(Provider):
    name = "claude"

    def available(self):
        return None if find_claude(self.settings.get("command") or "") else "the Claude Code CLI was not found"

    def command(self, executable, schema):
        command = [executable, "-p", "--output-format", "json", "--model", self.settings.get("model") or "sonnet",
                   "--system-prompt", SYSTEM_PROMPT, "--tools", "", "--strict-mcp-config", "--setting-sources", "",
                   "--no-session-persistence"]
        if isinstance(schema, dict):
            command += ["--json-schema", json.dumps(schema)]
        return command

    def ask(self, prompt, schema, run=subprocess.run):
        executable = find_claude(self.settings.get("command") or "")
        if not executable:
            raise ModelError("the Claude Code CLI was not found")
        env = {key: value for key, value in os.environ.items() if key not in API_KEY_VARIABLES}
        timeout = int(self.settings.get("timeout_s") or 120)
        started = time.time()
        try:
            completed = run(self.command(executable, schema), input=prompt, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=timeout, env=env, cwd=tempfile.gettempdir())
        except subprocess.TimeoutExpired as error:
            raise ModelError(f"Claude did not answer in {timeout}s") from error
        except OSError as error:
            raise ModelError(f"Claude Code could not start: {error}") from error
        try:
            reply = json.loads(completed.stdout or "")
        except ValueError as error:
            message = (completed.stderr or completed.stdout or "").strip()[-300:]
            raise ModelError(f"Claude Code failed (exit {completed.returncode}): {message}") from error
        if reply.get("is_error") or reply.get("subtype") != "success":
            raise ModelError(f"Claude answered with an error: {str(reply.get('result') or reply.get('subtype'))[:300]}")

        if reply.get("structured_output") is not None:
            answer = reply["structured_output"]
        else:
            answer = json_answer(reply.get("result"))
        usage = reply.get("usage") or {}
        return answer, {
            "provider": self.name, "model": self.settings.get("model") or "sonnet",
            "prompt_tokens": sum(int(usage.get(field) or 0) for field in
                                 ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
            "output_tokens": int(usage.get("output_tokens") or 0),
            "seconds": round(time.time() - started, 2),
        }
