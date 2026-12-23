"""
Before a crawl: does every secret a crawl configuration names exist?  (GAP-101)

For each configuration: its "credentials_file" is there, every ${secret:name} it uses is a key of that file, and
every ${env:NAME} is set (in the environment or agent/.env). Only names are printed, never a value.

    python agent/src/secrets_check.py [config.json ...]      (no argument: every crawl_configs/*.json)

Exit code 0: nothing missing; 1: something is missing. Samples with fake values: crawl_configs/*.example.json
and agent/.env.example (copy, rename without ".example", fill in; the real files are git-ignored).
"""

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import secret_values  # noqa: E402
import state_home  # noqa: E402


def references(data):
    """(kind, name) of every ${secret:...} / ${env:...} in a config, any nesting."""
    found = set()
    if isinstance(data, str):
        found.update(secret_values.SECRET_REF_RE.findall(data))
    elif isinstance(data, list):
        for item in data:
            found |= references(item)
    elif isinstance(data, dict):
        for item in data.values():
            found |= references(item)
    return found


def env_file_names(path):
    """The variable names an .env file gives a value (names only)."""
    names = set()
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                name, _, value = line.partition("=")
                if value.strip().strip("\"'").strip():          # set but empty is missing
                    names.add(name.replace("export ", "").strip())
    except OSError:
        pass
    return names


def check_config(config_path, environ=None, env_file=None):
    """The problems of one config, as plain sentences ([] when all is there)."""
    environ = os.environ if environ is None else environ
    config_path = Path(config_path)
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"{config_path.name}: cannot be read ({type(exc).__name__})"]
    if not isinstance(config, dict):
        return [f"{config_path.name}: not a crawl configuration (its top level is not a JSON object)"]
    problems, refs = [], references(config)
    keys = None
    name = config.get("credentials_file")
    if name:
        path = Path(name)
        if not path.is_absolute():
            path = config_path.parent / path
        if not path.exists():
            problems.append(f"{config_path.name}: credentials file {name} not found")
        else:
            try:
                keys = set(secret_values.flat_secrets(json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, ValueError):
                problems.append(f"{config_path.name}: credentials file {name} is not valid JSON")
    for kind, ref in sorted(refs):
        if kind == "secret":
            if not name:
                problems.append(f"{config_path.name}: ${{secret:{ref}}} used but the config names no credentials_file")
            elif keys is not None and ref not in keys:
                problems.append(f"{config_path.name}: ${{secret:{ref}}} is not in {name}")
        elif kind == "env":
            # set but empty counts as missing: a crawl typing it would type nothing
            known = bool(environ.get(ref)) or ref in env_file_names(env_file or state_home.config_file(".env", HERE.parent / ".env"))
            if not known:
                problems.append(f"{config_path.name}: environment variable {ref} is not set (nor in agent/.env)")
    return problems


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    paths = [Path(a) for a in args] or sorted(
        f for f in state_home.crawl_configs(HERE.parent / "crawl_configs").glob("*.json") if not f.name.endswith((".example.json", ".secrets.json")))
    problems = [p for path in paths for p in check_config(path)]
    for line in problems:
        print(line)
    print(f"{len(paths)} configuration(s) checked, {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
