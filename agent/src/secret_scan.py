"""
Pre-commit secret scanner (SEC-110): refuses a commit whose staged diff adds a line holding a secret value
from this clone's git-ignored secrets files (*.secrets.json, .env).

Run by tools/hooks/pre-commit. It prints the file and line of each hit, never the value. SKIP_SECRET_SCAN=1
lets a commit through (a false positive), with a warning.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

MIN_LENGTH = 6
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__"}


def _json_values(data):
    if isinstance(data, dict):
        for key, value in data.items():
            if not str(key).startswith("//"):
                yield from _json_values(value)
    elif isinstance(data, list):
        for value in data:
            yield from _json_values(value)
    elif isinstance(data, (str, int, float)) and not isinstance(data, bool):
        yield str(data)


def _env_values(text):
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        value = line.partition("=")[2].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        yield value


def secret_files(root):
    """The *.secrets.json and .env files under root."""
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name == ".env" or name.endswith(".secrets.json"):
                yield Path(folder) / name


def known_secrets(root):
    """The secret values (at least MIN_LENGTH characters) of the secrets files under root."""
    values = set()
    for path in secret_files(root):
        try:
            text = path.read_text(encoding="utf-8-sig")
            found = _env_values(text) if path.name == ".env" else _json_values(json.loads(text))
        except (OSError, ValueError):
            continue
        values.update(v for v in found if len(v) >= MIN_LENGTH)
    return values


def added_lines(diff):
    """(file, line number, text) of each line a `git diff -U0` adds."""
    name, number = None, 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            name = raw[4:].strip()
            name = name[2:] if name.startswith("b/") else name
        elif raw.startswith("@@"):
            match = re.search(r"\+(\d+)", raw)
            number = int(match.group(1)) if match else 0
        elif raw.startswith("+") and not raw.startswith("+++"):
            yield name, number, raw[1:]
            number += 1


def find_hits(diff, values):
    """(file, line) of each added line that holds one of the values; never the value."""
    return [(name, number) for name, number, text in added_lines(diff) if any(v in text for v in values)]


def scan(diff, root, environ=None, out=None):
    """Exit code for the hook: 0 clean (or skipped), 1 refused."""
    environ = os.environ if environ is None else environ
    out = out or sys.stderr
    if environ.get("SKIP_SECRET_SCAN") == "1":
        print("WARNING: SKIP_SECRET_SCAN=1, the staged changes were not checked for secrets.", file=out)
        return 0
    hits = find_hits(diff, known_secrets(root))
    if not hits:
        return 0
    print("Commit refused: a staged line holds a secret value from a secrets file (.env, *.secrets.json).", file=out)
    for name, number in hits:
        print(f"  {name}:{number}", file=out)
    print("Remove the value from the file. A false positive: SKIP_SECRET_SCAN=1 git commit ...", file=out)
    return 1


def main():
    root = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                          check=True).stdout.strip()
    diff = subprocess.run(["git", "diff", "--cached", "-U0", "--no-color"], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=True).stdout
    return scan(diff, root)


if __name__ == "__main__":
    sys.exit(main())
