"""
A framework kept in a client's git, read by the server (R2, DEC-41).

VALIQE only READS a framework's git. It never pushes, commits or changes a remote: every git command goes through
git() below, which refuses any command that is not in READ_ONLY (the guard test agent/tests/test_no_git_push.py
checks the same for the whole solution). Only https and ssh addresses are followed.

    sync(url, branch, cache)        the server's cached copy of the framework: cloned the first time, refreshed by
                                    pull afterwards. VALIQE never writes in it. The catalog, keyword list, reuse
                                    and duplicate checks read it.
    fresh_copy(cache, parent)       a server-started run (schedule, after a deploy, from the portal) runs in a fresh
                                    clone of the cached copy at its current commit, deleted after the job, also when
                                    the job fails.
    run_setup(...)                  the optional package setup of a fresh copy (chosen per framework: none, VALIQE's
                                    standard setup from the framework map's "setup", or the framework's own script)
    run_in_copy(...)                the launcher a job's command is wrapped in: refresh, fresh copy, run there with
                                    the results written inside the copy (git-ignored), copy the results to the
                                    server's results folder, delete the copy.

Standard library only (the portal and the pipeline both load it).
"""

import argparse
import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

READ_ONLY = {"clone", "fetch", "pull", "rev-parse", "ls-remote", "log", "show", "status", "check-ignore", "config", "describe"}
RESULTS_FOLDER = ".valiqe-results"        # inside a framework copy; git-ignored there (R4)
GIT_TIMEOUT_S = 600
BACKSLASH = chr(92)


class GitError(RuntimeError):
    """A git command failed (the message is git's own, without credentials)."""


class GitRefused(GitError):
    """A git command VALIQE must never run (R1: it never writes to a client's git)."""


def _verb(args):
    """The git command in args. The options before it may only be -C <folder>: -c (a setting can run a program),
    --config-env and --exec-path are refused."""
    items = [str(a) for a in args]
    i = 0
    while i < len(items) and items[i].startswith("-"):
        if items[i] != "-C" and items[i].startswith(("-c", "--config-env", "--exec-path")):
            raise GitRefused(f"VALIQE does not run git with the option {items[i]}")
        i += 2 if items[i] == "-C" else 1
    return items[i] if i < len(items) else ""


BRANCH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._/+-]*")
ADDRESS_HTTPS = re.compile(r"https://[^\s/@]+(:[^\s/@]*)?@?[^\s/@]*(/\S*)?")
ADDRESS_SSH = re.compile(r"(ssh://([\w.-]+@)?[\w.-]+(:\d+)?/\S+|[\w.-]+@[\w.-]+:[^\s:" + BACKSLASH * 2 + r"][^\s]*)")


def check_branch(branch):
    """A branch name safe to hand to git (a git ref name, never starting with '-'); None when none is given."""
    branch = str(branch or "").strip()
    if not branch:
        return None
    if not BRANCH.fullmatch(branch) or ".." in branch or "//" in branch or branch.endswith(("/", ".", ".lock")):
        raise GitError(f"'{branch}' is not a branch name")
    return branch


def check_address(url):
    """A git address VALIQE accepts: https:// or ssh (ssh:// or user@host:path). A local path, file:// and anything
    starting with '-' are refused."""
    url = str(url or "").strip()
    if not url or url.startswith("-") or any(c.isspace() or c == chr(0) for c in url):
        raise GitError("give the framework's git address (https:// or ssh)")
    if ADDRESS_HTTPS.fullmatch(url) or ADDRESS_SSH.fullmatch(url):
        return url
    raise GitError("only an https:// or ssh git address is accepted (not a file path or file://)")


def safe_subdir(cache, subdir, what="the framework's folder in the repository"):
    """The folder `subdir` inside the cached copy: relative, no '..' (also written with backslashes), no drive or
    absolute form, and still inside the cache once resolved (a link that leaves it is refused). Returns the cleaned
    relative path ('' for the top). what: how a refusal names it."""
    raw = str(subdir or "").strip()
    text = raw.replace(BACKSLASH, "/").strip("/")
    if not text:
        return ""
    parts = text.split("/")
    if raw.startswith(("/", BACKSLASH)) or re.match(r"[A-Za-z]:", text) or chr(0) in text \
            or any(p in ("", ".", "..") for p in parts):
        raise GitError(f"{what} must be a relative path inside it")
    base = Path(cache).resolve()
    inside = (base / text).resolve()
    if base != inside and base not in inside.parents:
        raise GitError(f"{what} must be inside it")
    return text


def _clean(text, url=""):
    """Credentials in any git address are never shown (the address given, and any other in git's own message)."""
    text = str(text)
    if "@" in url and "://" in url:
        secret = url.split("://", 1)[1].rsplit("@", 1)[0]
        text = text.replace(secret, "***")
    return re.sub(r"(://)[^/@\s]+@", r"\1***@", text).strip()


def git(*args, cwd=None, url="", timeout=GIT_TIMEOUT_S, local=False):
    """Run one READ-ONLY git command; its output. Anything else is refused. Only https and ssh addresses are followed
    (GIT_ALLOW_PROTOCOL); local=True also allows a folder of our own (the cached copy a run clones from)."""
    verb = _verb(args)
    if verb not in READ_ONLY:
        raise GitRefused(f"VALIQE never runs 'git {verb}' on a framework (it only reads a client's git)")
    if verb == "config" and not any(str(a) in ("--get", "--get-all", "--list", "-l") for a in args):
        raise GitRefused("VALIQE only reads git settings")
    protocols = "https:ssh" + (":file" if local or os.environ.get("VALIQE_TESTING") else "")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "echo", "GIT_ALLOW_PROTOCOL": protocols}
    try:
        run = subprocess.run(["git", *map(str, args)], cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GitError(_clean(error, url))
    if run.returncode:
        raise GitError(_clean(run.stderr or run.stdout, url) or f"git {verb} failed")
    return run.stdout.strip()


def is_clone(folder):
    return (Path(folder) / ".git").exists()


def head(folder):
    return git("-C", folder, "rev-parse", "HEAD")


def _rmtree(folder):
    def writable(func, path, _info):          # git's own files are read-only on Windows
        os.chmod(path, stat.S_IWRITE)
        func(path)
    if Path(folder).exists():
        shutil.rmtree(folder, onerror=writable)


def redact(url):
    """The git address without its credentials (what is shown, audited and logged)."""
    url = str(url or "")
    if "://" in url and "@" in url.split("://", 1)[1].split("/", 1)[0]:
        scheme, rest = url.split("://", 1)
        return f"{scheme}://{rest.rsplit('@', 1)[1]}"
    return url


def refresh(cache):
    """Pull the cached copy forward (fast-forward only). Returns its commit."""
    git("-C", cache, "pull", "--ff-only")
    return head(cache)


def sync(url, branch, cache):
    """The cached read-only copy at `cache`: cloned when missing, else refreshed by pull. A copy that cannot be
    pulled forward (history rewritten, damaged) is cloned again: it holds nothing of ours. Returns its commit."""
    cache = Path(cache)
    branch = check_branch(branch)
    if is_clone(cache):
        try:
            return refresh(cache)
        except GitError:
            _rmtree(cache)
    cache.parent.mkdir(parents=True, exist_ok=True)
    args = ["clone", "--quiet"] + (["--branch", branch, "--single-branch"] if branch else []) + ["--", url, cache]
    git(*args, url=url)
    return head(cache)


def ignore_results(copy):
    """Make the results folder git-ignored in a framework copy, without touching a tracked file (R4)."""
    exclude = Path(copy) / ".git" / "info" / "exclude"
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        have = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if RESULTS_FOLDER + "/" not in have.splitlines():
            exclude.write_text(have + ("" if have.endswith("\n") or not have else "\n") + RESULTS_FOLDER + "/\n",
                               encoding="utf-8")
    except OSError:
        pass


def make_copy(cache, parent=None):
    """A fresh clone of the cached copy, at its current commit, in a folder of its own (run-*, which housekeeping
    sweeps if a crash leaves it); the caller removes it with drop_copy."""
    work = Path(tempfile.mkdtemp(prefix="run-", dir=str(parent) if parent else None))
    try:
        copy = work / "framework"
        git("clone", "--quiet", "--", Path(cache).resolve(), copy, local=True)
        ignore_results(copy)
        return copy
    except BaseException:
        _rmtree(work)
        raise


def drop_copy(copy):
    """Remove a copy make_copy made, with its folder; anything else is left alone."""
    work = Path(copy).parent
    if Path(copy).name == "framework" and work.name.startswith("run-"):
        _rmtree(work)


@contextlib.contextmanager
def fresh_copy(cache, parent=None):
    """A fresh clone of the cached copy, at its current commit, in a folder of its own; removed after, also on error."""
    copy = make_copy(cache, parent)
    try:
        yield copy
    finally:
        drop_copy(copy)


SETUP_FAILED = 70                 # the exit code of a run that stopped because its setup failed
SETUP_TIMEOUT_S = 900


class SetupFailed(RuntimeError):
    """The setup of a fresh copy did not finish: the message is plain and goes to the job log."""


def _kill_tree(process):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, timeout=30)
        process.kill()
    except (OSError, subprocess.SubprocessError):
        pass


def _masked(line):
    """The shared secret masking (secret_values.py) for a line of setup output; the job log masks it again."""
    try:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import secret_values
        return secret_values.redact_text(line)
    except Exception:           # masking must never stop a run; the portal's job log masks the output as well
        return line


def _program(argv, env):
    """argv with its program found on the server's path (never through a shell)."""
    if not argv or not all(isinstance(a, str) for a in argv) or not argv[0]:
        raise SetupFailed("the setup has an empty command")
    if not any(c in argv[0] for c in "/" + BACKSLASH):
        found = shutil.which(argv[0], path=env.get("PATH"))
        if not found:
            raise SetupFailed(f"'{argv[0]}' was not found on the server: install it, or choose 'None' for this "
                              f"framework's setup and prepare the server by hand")
        argv = [found, *argv[1:]]
    return argv


def _run_logged(argv, cwd, env, deadline, label):
    """One setup command: no shell, output into the job log (secrets masked), stopped at the deadline."""
    if deadline - time.monotonic() <= 0:
        raise SetupFailed(f"the setup took longer than its time limit; stopped before: {label}")
    try:
        process = subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    except OSError as error:
        raise SetupFailed(f"{label} could not start ({error.strerror or error})")
    lines = []
    reader = threading.Thread(target=lambda: lines.extend(iter(process.stdout.readline, "")), daemon=True)
    reader.start()
    shown = 0
    try:
        while process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
            while shown < len(lines):
                print(_masked(lines[shown].rstrip()), flush=True)
                shown += 1
        if process.poll() is None:
            _kill_tree(process)
            process.wait()
            raise SetupFailed(f"the setup took longer than its time limit; stopped at: {label}")
    finally:
        reader.join(timeout=5)
        process.stdout.close()
        for line in lines[shown:]:
            print(_masked(line.rstrip()), flush=True)
    if process.returncode:
        raise SetupFailed(f"{label} failed (exit code {process.returncode}); see the lines above")


def run_setup(root, copy, spec, env=None):
    """The package setup of a fresh copy, chosen per framework (spec, from the Frameworks screen and the framework's
    map): spec["mode"] "standard" runs the map's steps in `root` (the framework's folder in the copy); "script" runs the
    framework's own script, a path inside the repository (`copy`), checked to stay inside it. Nothing runs through a
    shell; all commands share the spec's time limit; the output goes to the job log with secrets masked.
    Returns the interpreter of the environment the setup made (a path in the copy), or None. Raises SetupFailed."""
    env = dict(env if env is not None else os.environ)
    root, copy = Path(root), Path(copy)
    deadline = time.monotonic() + float(spec.get("timeout_s") or SETUP_TIMEOUT_S)
    mode = spec.get("mode")
    if mode == "script":
        print("VALIQE setup: the framework's own script, in the fresh copy", flush=True)
        try:
            rel = safe_subdir(copy, spec.get("script"), "the setup script")
        except GitError as error:
            raise SetupFailed(str(error))
        script = (copy / rel).resolve()
        if not rel or not script.is_file():
            raise SetupFailed(f"the setup script '{spec.get('script')}' is not a file of the repository")
        argv = [sys.executable, str(script)] if script.suffix.lower() == ".py" else [str(script)]
        _run_logged(_program(argv, env), root, env, deadline, f"the setup script {rel}")
        return None
    if mode != "standard":
        return None
    print("VALIQE setup: standard setup, in the fresh copy", flush=True)
    interpreter = None
    if spec.get("interpreter"):
        rel = spec["interpreter"].get("windows" if os.name == "nt" else "other")
        interpreter = (root / rel) if rel else None
    ran = 0
    for step in spec.get("steps") or []:
        if ((step.get("when_file") and not (root / step["when_file"]).is_file()) or
            (step.get("unless_file") and (root / step["unless_file"]).is_file())):
            continue
        argv = [a.replace("{python}", sys.executable).replace("{interpreter}", str(interpreter or ""))
                for a in step.get("run") or []]
        _run_logged(_program(argv, env), root, env, deadline, " ".join(step.get("run") or [])[:80])
        ran += 1
    if not ran:
        print("VALIQE setup: nothing to install (no matching file in the framework)", flush=True)
    if interpreter is not None and ran and not interpreter.is_file():
        raise SetupFailed(f"the setup did not make the environment ({interpreter.name} is missing)")
    return interpreter if interpreter is not None and interpreter.is_file() else None


def _swap(text, old, new):
    return text.replace(old, new) if old else text


def run_in_copy(cache, subdir, job_dir, argv, pull=False, parent=None, setup=None):
    """Run `argv` (a job's command, written for the cached copy and job_dir) in a fresh copy. Paths of the cached
    copy and of job_dir inside argv are pointed at the copy; the run's results are written inside the copy (git-ignored)
    and copied to job_dir; the copy is deleted. pull: refresh the cached copy first (its own remote; no address is
    passed around). setup: the optional package setup of the copy (run_setup); a failed setup stops the run before it
    starts (exit code SETUP_FAILED, a plain message in the log) and the copy is still deleted. Returns the exit code."""
    cache = Path(cache).resolve()
    subdir = safe_subdir(cache, subdir)
    if pull:
        try:
            refresh(cache)
        except GitError as error:
            print(f"VALIQE: the framework could not be refreshed ({error}); using the copy already held")
    job_dir = Path(job_dir)
    with fresh_copy(cache, parent) as copy:
        root_old = str(cache / subdir) if subdir else str(cache)
        root_new = str(copy / subdir) if subdir else str(copy)
        results = copy / RESULTS_FOLDER / (job_dir.name or "run")
        results.mkdir(parents=True, exist_ok=True)
        if job_dir.is_dir():                     # files the portal made for this job (a held-tests list)
            shutil.copytree(job_dir, results, dirs_exist_ok=True)
            for held in results.glob("quarantined.txt"):
                held.write_text(_swap(held.read_text(encoding="utf-8"), root_old, root_new), encoding="utf-8")
        swapped = [_swap(_swap(str(a), str(job_dir), str(results)), root_old, root_new) for a in argv]
        env = {k: _swap(_swap(v, str(job_dir), str(results)), root_old, root_new) for k, v in os.environ.items()}
        try:
            if setup:
                try:
                    interpreter = run_setup(root_new, copy, setup, env)
                except SetupFailed as error:
                    print(f"VALIQE: the run did not start, its setup failed: {error}", flush=True)
                    return SETUP_FAILED
                if interpreter and setup.get("replace"):     # the run then uses the environment the setup made
                    old = _swap(_swap(str(setup["replace"]), str(job_dir), str(results)), root_old, root_new)
                    swapped = [str(interpreter) if a == old else a for a in swapped]
            return subprocess.call(swapped, cwd=root_new if Path(root_new).is_dir() else str(copy), env=env)
        finally:
            job_dir.mkdir(parents=True, exist_ok=True)
            if results.is_dir():
                shutil.copytree(results, job_dir, dirs_exist_ok=True)     # R4: a copy of the results goes to the server


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run a job's command in a fresh copy of a git framework.")
    parser.add_argument("--cache", required=True)
    parser.add_argument("--subdir", default="")
    parser.add_argument("--job-dir", required=True)
    parser.add_argument("--pull", action="store_true")
    parser.add_argument("--tmp", default="")
    parser.add_argument("--setup", default="", help="the package setup of the fresh copy, as JSON (run_setup)")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    return run_in_copy(args.cache, args.subdir, args.job_dir, command,
                       pull=args.pull, parent=args.tmp or None, setup=json.loads(args.setup) if args.setup else None)


if __name__ == "__main__":
    sys.exit(main())
