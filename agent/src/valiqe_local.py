"""
The VALIQE local program (DEC-41): what runs on a tester's own machine, beside their own copy of a framework.

    python agent/src/valiqe_local.py connect --server https://valiqe.example.com    (asks for the access token)
    python agent/src/valiqe_local.py link <framework> <folder>      the folder is your own copy of that framework
    python agent/src/valiqe_local.py status
    python agent/src/valiqe_local.py get [<framework>] [--all]      write the generated tests into your copy
    python agent/src/valiqe_local.py send [<framework>] [--run <folder name>]   upload the results your framework wrote

What it will and will not do:
  - get writes only inside the linked folder (a path from the server is checked: relative, no "..", no drive, and
    still inside the folder once resolved, so no link can lead out of it). It never commits or runs any git command:
    you review what it listed and commit it yourself. A file you changed since it last wrote it is never replaced:
    the new version is written beside it with the ending ".valiqe-new" and listed, so you decide. Fetching the same
    delivery again does nothing.
  - send reads only the framework's results folder in your copy (".valiqe-results" in it, git-ignored there) and
    sends it to the server, which checks your project access and stores it as a run (history, KPIs, triage).
  - The access token is kept in local.secrets.json in the local program data folder (never in git, never printed
    or logged). Make the token in the portal (your menu > Access tokens) for your project with "View test cases,
    test data, builds and assets" and "Start runs and suite runs".

Local program data: %LOCALAPPDATA%\\VALIQE on Windows, ~/.local/share/valiqe elsewhere; VALIQE_LOCAL_HOME overrides
it (a test run must set it: it never uses the real folder). Standard library only.
"""

import argparse
import base64
import getpass
import hashlib
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import secret_values  # noqa: E402  (the one secret rule: what the run's tests typed into secret fields)
import framework_git  # noqa: E402  (its path check and results-folder ignore: one implementation)

HOME_ENV = "VALIQE_LOCAL_HOME"
TOKEN_ENV = "VALIQE_TOKEN"
CONFIG, SECRETS, DELIVERED = "local.json", "local.secrets.json", "delivered.json"
BESIDE = ".valiqe-new"             # the ending of a new version written beside a file the tester changed
TIMEOUT_S = 120
SEND_CAP = 26 * 1024 * 1024        # raw bytes of one upload (the server takes 28 MB)
SEND_FILES = 2000
SKIP_FOLDERS = {"node_modules", ".git"}


class LocalError(Exception):
    """Something the tester can fix; its text is shown as it is."""


# ============================================================
# Local program data
# ============================================================

def local_home(environ=None):
    """The local program data folder. VALIQE_LOCAL_HOME wins; a test run must name one (never the real folder)."""
    environ = os.environ if environ is None else environ
    given = str(environ.get(HOME_ENV) or "").strip()
    if given:
        return Path(given).expanduser().resolve()
    try:
        import state_home
        testing = state_home.under_test()
    except ImportError:
        testing = bool(environ.get("VALIQE_TESTING"))
    if testing:
        raise LocalError(f"a test run does not use the real local program data folder: set {HOME_ENV}")
    if os.name == "nt":
        base = environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "VALIQE"
    return Path.home() / ".local" / "share" / "valiqe"


def _read(path, default):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def _write(path, data, private=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    guard = path.parent / ".gitignore"
    if not guard.exists():
        guard.write_text("*.secrets.json\n", encoding="utf-8")
    atomic(path, json.dumps(data, indent=1).encode("utf-8"))
    if private:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def atomic(path, data):
    """Write bytes to path through a temporary file beside it: a file is never half written."""
    path = Path(path)
    fd, name = tempfile.mkstemp(prefix=".valiqe-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.replace(name, path)
    except BaseException:
        try:
            os.unlink(name)
        except OSError:
            pass
        raise


class State:
    """The tester's settings (server, links) and secret (token), and what was written for each delivery."""

    def __init__(self, home):
        self.home = Path(home)

    @property
    def config(self):
        return _read(self.home / CONFIG, {})

    def save(self, config):
        _write(self.home / CONFIG, config)

    @property
    def token(self):
        return str(_read(self.home / SECRETS, {}).get("token") or "")

    def save_token(self, token):
        _write(self.home / SECRETS, {"token": token}, private=True)

    @property
    def delivered(self):
        return _read(self.home / DELIVERED, {})

    def save_delivered(self, data):
        _write(self.home / DELIVERED, data)


# ============================================================
# The server
# ============================================================

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the token to another address: refused."""

    def redirect_request(self, *args, **kwargs):
        return None


def clean_server(address):
    text = str(address or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password \
            or parsed.path or parsed.query or parsed.fragment:
        raise LocalError("the server address is like https://valiqe.example.com (http or https, no path)")
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and not (host == "localhost" or host == "::1" or host.startswith("127.")):
        raise LocalError("the server address must start with https: with http your access token would travel unprotected "
                         "(http is accepted only for this machine, localhost)")
    return text


class Server:
    def __init__(self, address, token):
        self.address, self.token = clean_server(address), token
        self.opener = urllib.request.build_opener(_NoRedirect)

    def call(self, path, body=None, method=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.address + path, data=data, headers=headers,
                                         method=method or ("POST" if data is not None else "GET"))
        try:
            with self.opener.open(request, timeout=TIMEOUT_S) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            with error:
                raw = error.read()
            try:
                body = json.loads(raw)
                why = body.get("error") or ""
                detail = body.get("detail")
                if isinstance(detail, dict) and detail:
                    why += ": " + "; ".join(f"{k}: {v}" for k, v in detail.items())
            except (ValueError, AttributeError):
                why = ""
            if error.code in (301, 302, 303, 307, 308):
                why = "the server answered with a redirect, which is not followed (the token stays with this address)"
            hint = {401: "the access token is not valid (unknown, expired or revoked): make a new one and connect again",
                    403: "this token may not do that"}.get(error.code, "")
            raise LocalError(f"the server said {error.code}: {why or hint or 'no reason given'}"
                             + (f" ({hint})" if why and hint and error.code == 401 else ""))
        except (urllib.error.URLError, OSError) as error:
            raise LocalError(f"could not reach {self.address}: {getattr(error, 'reason', error)}")


# ============================================================
# Paths: the one rule for everything written
# ============================================================

RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(1, 10)), *(f"LPT{n}" for n in range(1, 10))}
BAD_CHARACTERS = set('<>:"|?*')


def holdable(rel):
    """A name every machine can hold (the delivery is refused for all of them alike, so it reads the same everywhere):
    no Windows device name (CON, NUL, COM1 ..., also with an ending), no trailing dot or space, none of < > : " | ? *
    (':' also opens a hidden stream), no control character. LocalError otherwise."""
    for part in str(rel).split("/"):
        stem = part.split(".")[0].rstrip(" ").upper()
        if stem in RESERVED or part != part.rstrip(". ") or any(c in BAD_CHARACTERS or ord(c) < 32 for c in part):
            raise LocalError(f"the server sent a file name this machine cannot hold ({part!r} in {str(rel)[:80]!r}): "
                             "nothing of that delivery was written")


def inside(base, rel):
    """rel below base, checked (relative, no '..', no drive or absolute form, inside base once resolved: a link
    inside the folder cannot lead out of it). LocalError otherwise."""
    holdable(str(rel).replace(chr(92), "/").strip("/"))      # as sent: safe_subdir would trim a trailing space away
    try:
        text = framework_git.safe_subdir(base, rel)
    except framework_git.GitError:
        raise LocalError(f"the server sent a path that is not inside your folder: {str(rel)[:80]!r}")
    if not text:
        raise LocalError("the server sent a file with no name")
    holdable(text)
    return text


def target_of(root, rel):
    """The file for rel in root, or LocalError when it, or a folder above it inside root, is a link."""
    rel = inside(root, rel)
    path = Path(root)
    for part in rel.split("/"):
        path = path / part
        if path.is_symlink():
            raise LocalError(f"{rel} goes through a link in your copy: not written")
    return rel, path


def sha(data):
    return hashlib.sha256(data).hexdigest()


# ============================================================
# Commands
# ============================================================

def connected(state):
    config = state.config
    if not config.get("server") or not state.token:
        raise LocalError("not connected yet: run connect first")
    return Server(config["server"], state.token)


def cmd_connect(state, args, out):
    token = args.token or os.environ.get(TOKEN_ENV) or getpass.getpass("Access token (not shown): ")
    token = token.strip()
    if not token:
        raise LocalError("an access token is needed (portal: your menu > Access tokens)")
    server = Server(args.server, token)
    who = server.call("/api/local/whoami")
    config = state.config
    config.update(server=server.address, user=who.get("name"), project=who.get("project"),
                  project_name=who.get("project_name"))
    state.save(config)
    state.save_token(token)
    out(f"Connected to {server.address} as {who.get('name')} in project {who.get('project_name') or who.get('project')}.")
    have = set(who.get("permissions") or [])
    for perm, need in (("build.view", "get the generated tests"), ("exec.run", "send results")):
        if have and perm not in have:
            out(f"This token cannot {need}: make one with the permission {perm}.")


def cmd_link(state, args, out):
    server = connected(state)
    rows = {r["name"]: r for r in server.call("/api/local/frameworks").get("frameworks", [])}
    row = rows.get(args.framework)
    if row is None:
        raise LocalError(f"no framework {args.framework} in your project; the project has: {', '.join(rows) or 'none'}")
    folder = Path(args.folder).expanduser().resolve()
    if not folder.is_dir():
        raise LocalError(f"{folder} is not a folder")
    if folder.parent == folder or folder == Path.home().resolve():
        raise LocalError("link the folder of your copy of the framework, not a drive or your home folder")
    git = row.get("git") or {}
    subdir = framework_git.safe_subdir(folder, git.get("subdir") or "") if git else ""
    config = state.config
    config.setdefault("links", {})[row["name"]] = {
        "folder": str(folder), "subdir": subdir, "target": row.get("target"),
        "results": framework_git.RESULTS_FOLDER, "results_file": row.get("results_file")}
    state.save(config)
    if (folder / ".git").exists():
        framework_git.ignore_results(folder)       # the results folder is git-ignored in the copy (a plain file edit)
    out(f"{row['name']} is linked to {folder}. Results are read from {framework_git.RESULTS_FOLDER}/ in it.")


def cmd_status(state, args, out):
    config = state.config
    if not config.get("server"):
        out("Not connected. Run connect first.")
        return
    out(f"Server: {config['server']}   Person: {config.get('user')}   Project: {config.get('project_name') or config.get('project')}")
    try:
        server = connected(state)
        server.call("/api/local/whoami")
        out("The token is valid.")
    except LocalError as error:
        server = None
        out(f"The token could not be checked: {error}")
    links = config.get("links") or {}
    if not links:
        out("No framework is linked yet: run link <framework> <folder>.")
    delivered = state.delivered
    for name, link in links.items():
        done = len((delivered.get(name) or {}).get("deliveries") or {})
        line = f"{name}: {link['folder']}   fetched {done} delivery(ies)"
        if server:
            try:
                rows = server.call(f"/api/local/deliveries?framework={urllib.parse.quote(name)}").get("deliveries", [])
                line += f", {sum(1 for r in rows if not (delivered.get(name) or {}).get('deliveries', {}).get(r['id']))} waiting"
            except LocalError as error:
                line += f" (waiting deliveries unknown: {error})"
        out(line)


def _plan(root, files, written):
    """What each file of a delivery needs, checked before anything is written: [(rel, path, action, data)].
    A file the tester changed since it was written, or one VALIQE never wrote, is never replaced."""
    plan = []
    for entry in files:
        rel, path = target_of(root, entry.get("path"))
        data = base64.b64decode(str(entry.get("content") or ""), validate=True)
        if entry.get("sha256") and sha(data) != entry["sha256"]:
            raise LocalError(f"{rel} did not arrive whole: fetch again")
        if not path.exists():
            plan.append((rel, path, "written", data))
            continue
        if not path.is_file():
            raise LocalError(f"{rel} is not a file in your copy: not written")
        have = sha(path.read_bytes())
        if have == sha(data):
            plan.append((rel, path, "unchanged", data))
        elif written.get(rel) == have:                  # still as VALIQE wrote it: the newer version replaces it
            plan.append((rel, path, "updated", data))
        else:                                           # yours: the new version is written beside it
            beside = path.with_name(path.name + BESIDE)
            if beside.is_symlink():
                raise LocalError(f"{rel}{BESIDE} is a link: not written")
            plan.append((rel, beside, "beside", data))
    return plan


def cmd_get(state, args, out):
    server = connected(state)
    links = state.config.get("links") or {}
    names = [args.framework] if args.framework else list(links)
    if not names:
        raise LocalError("no framework is linked yet: run link <framework> <folder>")
    delivered = state.delivered
    failed = False
    for name in names:
        link = links.get(name)
        if link is None:
            raise LocalError(f"{name} is not linked: run link {name} <folder>")
        root = Path(link["folder"])
        if link.get("subdir"):
            root = root / link["subdir"]
        if not root.is_dir():
            raise LocalError(f"{root} no longer exists: link {name} again")
        record = delivered.setdefault(name, {"deliveries": {}, "written": {}})
        query = "&all=1" if args.all else ""
        rows = server.call(f"/api/local/deliveries?framework={urllib.parse.quote(name)}{query}").get("deliveries", [])
        waiting = [r for r in rows if r["id"] not in record["deliveries"]]
        if not waiting:
            out(f"{name}: nothing new to fetch.")
            continue
        for row in reversed(waiting):                   # oldest first: a newer build's file wins
            got = server.call(f"/api/local/deliveries/{urllib.parse.quote(row['id'])}/files")
            try:
                plan = _plan(root, got.get("files") or [], record["written"])
            except (LocalError, ValueError) as error:    # nothing of this delivery is written
                out(f"{name}: delivery {row['id']} was not written: {error}")
                failed = True
                continue
            counts = {}
            try:
                for rel, path, action, data in plan:
                    if action != "unchanged":
                        path.parent.mkdir(parents=True, exist_ok=True)
                        atomic(path, data)
                        if action != "beside":
                            record["written"][rel] = sha(data)
                    counts[action] = counts.get(action, 0) + 1
                    shown = rel + (BESIDE if action == "beside" else "")
                    note = {"written": "new", "updated": "updated", "unchanged": "same as yours",
                            "beside": "you changed this file: the new version is written beside it"}[action]
                    out(f"  {shown}  ({note})")
            except OSError as error:
                try:
                    state.save_delivered(delivered)      # what was written is known, so the next get tells yours from ours
                except OSError:
                    pass
                out(f"{name}: delivery {row['id']} stopped part way ({error.strerror or error}): fix that and get again")
                failed = True
                continue
            record["deliveries"][row["id"]] = {"files": len(plan)}
            state.save_delivered(delivered)
            try:
                server.call(f"/api/local/deliveries/{urllib.parse.quote(row['id'])}/fetched", {})
            except LocalError as error:
                out(f"  (the server could not be told it was fetched: {error})")
            out(f"{name}: delivery {row['id']} ({row.get('app')}) written into {root}: "
                + ", ".join(f"{n} {a}" for a, n in sorted(counts.items())) + ". Review it and commit it yourself.")
    if failed:
        raise LocalError("some deliveries were not written (see above)")


def _results_folder(link, run):
    folder = Path(link["folder"])
    _, base = target_of(folder, link.get("results") or framework_git.RESULTS_FOLDER)
    if not base.is_dir():
        raise LocalError(f"{base} does not exist: run your framework so it writes its results there")
    wanted = link.get("results_file")
    if run:
        _, one = target_of(base, run)
        if not one.is_dir():
            raise LocalError(f"no run folder {run} in {base}")
        return one
    if wanted and (base / wanted).is_file():
        return base
    runs = [d for d in base.iterdir() if d.is_dir() and not d.is_symlink() and (not wanted or (d / wanted).is_file())]
    if not runs:
        raise LocalError(f"no results ({wanted or 'a results file'}) found in {base}")
    return max(runs, key=lambda d: d.stat().st_mtime)


def cmd_send(state, args, out):
    server = connected(state)
    links = state.config.get("links") or {}
    name = args.framework or (next(iter(links)) if len(links) == 1 else "")
    link = links.get(name)
    if link is None:
        raise LocalError("name a linked framework: " + (", ".join(links) or "none is linked yet"))
    folder = _results_folder(link, args.run)
    files, total = [], 0
    # DEC-32: values the tests typed into secret fields: in the run's folder, and in the results folder above it (where a
    # run that was given no folder of its own writes them: the runtimes' fallback)
    _, base = target_of(Path(link["folder"]), link.get("results") or framework_git.RESULTS_FOLDER)
    typed = secret_values.typed_secret_values(folder) | secret_values.typed_secret_values(base, tree=False)
    for here, dirs, names in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_FOLDERS and not os.path.islink(os.path.join(here, d)))
        for item in sorted(names):
            path = Path(here) / item
            if path.is_symlink() or not path.is_file() or item == secret_values.TYPED_SECRETS_FILE:
                continue                                      # the typed secrets never leave this machine
            data = path.read_bytes()
            if typed and path.suffix.lower() in secret_values.TEXT_SUFFIXES:
                try:
                    data = secret_values.mask_values(data.decode("utf-8"), typed).encode("utf-8")
                except UnicodeDecodeError:
                    pass
            total += len(data)
            if total > SEND_CAP or len(files) >= SEND_FILES:
                raise LocalError("the results are too big to send in one go: keep the run folder to its report, "
                                 "results file and screenshots")
            files.append({"path": path.relative_to(folder).as_posix(), "content": base64.b64encode(data).decode("ascii")})
    answer = server.call("/api/local/results", {"framework": name, "name": folder.name, "files": files,
                                                "exit_code": args.exit_code})
    left = answer.get("skipped") or []
    out(f"Sent {len(files) - len(left)} file(s) of {folder.name}; the server recorded run {answer.get('job')}."
        + (f" Left out (not result files): {len(left)}." if left else ""))


def main(argv=None, out=print):
    parser = argparse.ArgumentParser(prog="valiqe_local", description="The VALIQE local program.")
    sub = parser.add_subparsers(dest="command", required=True)
    connect = sub.add_parser("connect", help="the server address and your access token")
    connect.add_argument("--server", required=True)
    connect.add_argument("--token", default="", help=f"better: leave it out (asked), or set {TOKEN_ENV}")
    link = sub.add_parser("link", help="a framework on the server, to your own copy of it")
    link.add_argument("framework")
    link.add_argument("folder")
    sub.add_parser("status", help="what is connected and linked")
    get = sub.add_parser("get", help="write the generated tests into your linked copy")
    get.add_argument("framework", nargs="?")
    get.add_argument("--all", action="store_true", help="also the builds other people in the project started")
    send = sub.add_parser("send", help="upload the results your framework wrote")
    send.add_argument("framework", nargs="?")
    send.add_argument("--run", default="", help="the results folder to send (default: the newest)")
    send.add_argument("--exit-code", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        state = State(local_home())
        {"connect": cmd_connect, "link": cmd_link, "status": cmd_status, "get": cmd_get, "send": cmd_send}[args.command](
            state, args, out)
    except LocalError as error:
        out(f"VALIQE: {error}")
        return 1
    except OSError as error:
        out(f"VALIQE: a file could not be read or written ({error.strerror or error}): the command stopped there")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
