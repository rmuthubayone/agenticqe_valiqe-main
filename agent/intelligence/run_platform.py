r"""
BayOne VALIQE: start the local server, as full VALIQE or as one of its editions (config/editions.json).

Usage (from the repository root, with the project venv):
    .venv\Scripts\python.exe agent\intelligence\run_platform.py [--port 8765] [--data DIR]
        [--cert server.pem --key server.key] [--host 0.0.0.0]
        [--edition valiqe | scenario_builder] [--scenario-folder DIR] [--import-builder DIR]

Then open http://127.0.0.1:8765/ . The server listens on 127.0.0.1 by default: it
starts crawls, builds and runs on this machine. --cert/--key (or QEIP_TLS_CERT /
QEIP_TLS_KEY) serve HTTPS, with the session cookie marked Secure. --host other than
this machine is refused unless HTTPS is on and sign-in is on; name the host names
people use in QEIP_ALLOWED_HOSTS.

Backup and restore work with the server stopped (a running portal refuses them): run_platform.py backup
[--data DIR] [--secrets]; run_platform.py restore FILE_OR_NAME --yes [--data DIR].

The first platform administrator (sign-in on) is made on the command line before the first start, with the server
stopped (SEC-113): run_platform.py create-admin NAME [--data DIR] [--password-file FILE | -]; the password is asked
for twice without showing it, or read from the file's first line (- : standard input). Until an administrator
exists the page offers to create one only on this machine.

An administrator moves an installation's SQLite database into an empty PostgreSQL database with run_platform.py
move-database [--to ADDRESS] [--data DIR] [--dry-run] (server stopped; docs/DEPLOYMENT.md).

An older database in the data folder is refused and left untouched unless --migrate is given, or the migrate
command is run first (run_platform.py migrate [--data DIR]); it prints the path of the backup copy it made.

--edition scenario_builder starts the same installation with only the Scenario Builder's
screens (dashboard, scenarios, runs, duplicates, same fields, administration); python -m e2e
serve starts it for the scenario folder it is started in. --import-builder carries the
users, roles and audit an older standalone Scenario Builder kept in DIR/.access over to
this data folder (repeatable: it adds only what is missing).
"""

import argparse
import logging
import mimetypes
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from qeip import editions                           # noqa: E402

# Windows may map .js to text/plain in the registry; module scripts need this.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")


LOCAL = editions.LOCAL


def build(port=None, data_dir=None, start_threads=True, host="127.0.0.1", cert=None, key=None, edition=None,
          scenario_folder=None, allow_migrate=False, behind_proxy=False, trusted_proxy=()):
    import os
    cert = cert or os.environ.get("QEIP_TLS_CERT")
    key = key or os.environ.get("QEIP_TLS_KEY")
    return editions.start(edition or editions.DEFAULT, port=port, data_dir=data_dir, host=host, cert=cert, key=key,
                          scenario_folder=scenario_folder, start_threads=start_threads, allow_migrate=allow_migrate,
                          behind_proxy=behind_proxy, trusted_proxy=trusted_proxy)


def migrate(data_dir=None):
    """Upgrade the data folder's database on purpose, after taking the folder's lock (no portal running on it).
    Returns (version now, backup path or None)."""
    from qeip.config import Paths
    from qeip.database import open_store
    from qeip.jobs import InstanceLock
    paths = Paths.discover(data_dir=data_dir)
    lock = InstanceLock(Path(paths.logs).parent / "jobs.lock")
    lock.acquire()
    try:
        store = open_store(paths, allow_migrate=True)       # the configured database (storage.database_url)
        try:
            return store.schema_version(), store.last_backup
        finally:
            store.close()
    finally:
        lock.release()


def offline_backup(command, argv):
    """backup / restore with the server stopped (the data folder's lock is taken, so a running portal refuses it).
    backup [--data DIR] [--secrets]: a full backup in the data folder's backups; prints its path.
    restore FILE_OR_NAME --yes [--data DIR]: a backup file (or the name of one already in the folder) is put back,
    after a safety backup of the current state. Prints what was restored."""
    from qeip.backup import Backups
    from qeip.config import Paths
    from qeip.database import DatabaseError, open_store
    from qeip.jobs import InstanceLock
    sub = argparse.ArgumentParser(prog=f"run_platform.py {command}")
    sub.add_argument("--data", default=None, help="data folder (default agent/intelligence/data)")
    if command == "backup":
        sub.add_argument("--secrets", action="store_true", help="include the secrets files (passwords, tokens)")
    else:
        sub.add_argument("backup", help="a backup file, or the name of one in the data folder's backups")
        sub.add_argument("--yes", action="store_true", help="confirm: restoring replaces the current data")
    args = sub.parse_args(argv)
    if command == "restore" and not args.yes:
        sys.exit("Restoring replaces the current data: run it again with --yes to confirm.")
    paths = Paths.discover(data_dir=args.data)
    lock = InstanceLock(Path(paths.logs).parent / "jobs.lock")
    try:
        lock.acquire()
    except RuntimeError as exc:
        sys.exit(str(exc))
    try:
        from qeip.store import SchemaOlder
        try:
            store = open_store(paths)
        except DatabaseError as exc:
            sys.exit(f"{command} stopped: {exc}")
        except SchemaOlder as exc:
            sys.exit(f"{command} stopped: {exc}\nRun `run_platform.py migrate` first: it keeps a copy "
                     "of the database as it is now before upgrading it.")
        try:
            backups = Backups(paths, store)
            if command == "backup":
                row = backups.create("command line", secrets=args.secrets)
                print(f"Backup made: {backups.folder / row['name']}  ({row['files']} files, secrets "
                      f"{'included' if row['secrets'] else 'left out'})")
                return 0
            name = args.backup
            if not (Path(name).name == name and (backups.folder / name).is_file()):
                source = Path(name)
                if not source.is_file():
                    sys.exit(f"No such backup: {name}")
                name = backups.import_file(source.read_bytes(), "command line")["name"]
            out = backups.restore(name, "command line", confirm=name)
            print(f"Restored {name}: {out['files']} files and the database. The state before is kept as "
                  f"{out['safety_backup']}. Start VALIQE again.")
            return 0
        except (KeyError, ValueError) as exc:
            sys.exit(f"{command} failed: {exc}")
        finally:
            store.close()
    finally:
        lock.release()


def read_password(source=None, ask=None):
    """The new administrator's password: the first line of a file (- : standard input), else asked twice without
    showing it. ValueError when the two typed differ or nothing was given."""
    if source:
        text = sys.stdin.readline() if source == "-" else Path(source).read_text(encoding="utf-8-sig")
        password = text.splitlines()[0] if text.splitlines() else ""
    else:
        import getpass
        ask = ask or getpass.getpass
        password = ask("Password: ")
        if ask("Password again: ") != password:
            raise ValueError("the two passwords differ")
    if not password:
        raise ValueError("no password was given")
    return password


def create_admin(argv, ask=None):
    """create-admin NAME [--data DIR] [--password-file FILE | -]: the first platform administrator, with the
    server stopped (the data folder's lock is taken). Refused once anybody can sign in."""
    from qeip.auth import ACTOR, Auth
    from qeip.config import Paths, Settings
    from qeip.jobs import InstanceLock
    from qeip.projects import Projects
    from qeip.roles import Roles
    from qeip.database import DatabaseError, open_store
    from qeip.store import SchemaOlder
    sub = argparse.ArgumentParser(prog="run_platform.py create-admin",
                                  description="Create the first platform administrator (sign-in on)")
    sub.add_argument("name", help="the administrator's sign-in name")
    sub.add_argument("--data", default=None, help="data folder (default agent/intelligence/data)")
    sub.add_argument("--password-file", default=None, metavar="FILE",
                     help="read the password from the file's first line (- : standard input) instead of asking")
    args = sub.parse_args(argv)
    paths = Paths.discover(data_dir=args.data)
    lock = InstanceLock(Path(paths.logs).parent / "jobs.lock")
    try:
        lock.acquire()
    except RuntimeError as exc:
        sys.exit(f"create-admin stopped: {exc}")
    try:
        try:
            store = open_store(paths)
        except DatabaseError as exc:
            sys.exit(f"create-admin stopped: {exc}")
        except SchemaOlder as exc:
            sys.exit(f"create-admin stopped: {exc}\nRun `run_platform.py migrate` first.")
        try:
            settings = Settings(paths, store)
            auth = Auth(paths, settings, store, Roles(paths, store), Projects(paths, store))
            if auth.has_users():
                sys.exit("create-admin stopped: sign-in is on already (or the users file cannot be read). "
                         "Administrators add people on Administration > Users.")
            try:
                password = read_password(args.password_file, ask)
                token = ACTOR.set("command line")
                try:
                    auth.create_user(args.name, password, platform_admin=True, temporary=False)
                finally:
                    ACTOR.reset(token)
            except (OSError, ValueError) as exc:
                problem = exc.args[0] if exc.args else exc
                if isinstance(problem, dict):
                    problem = "; ".join(f"{k}: {v}" for k, v in problem.items())
                sys.exit(f"create-admin stopped: {problem}")
            print(f"Platform administrator {args.name} created: sign-in is on. Start VALIQE and sign in.")
            return 0
        finally:
            store.close()
    finally:
        lock.release()


def no_admin_note(platform, host):
    """The line printed at start while nobody can sign in."""
    if platform.auth.has_users():
        return ""
    return ("Sign-in is off: nobody can sign in yet. Create the first administrator with "
            "`run_platform.py create-admin NAME` (server stopped), or on the page from this machine "
            "(VALIQE answers only this machine until then).")


def install_stop_handlers(server):
    """A service stop (SIGTERM, a container stop, a console close on Windows: SIGBREAK) ends the server through
    the same clean-up as Ctrl+C (BUG-127): serve_forever returns, then main closes the server and the platform.
    Returns the signals handled; nothing is installed outside the main thread."""
    import signal
    import threading
    if threading.current_thread() is not threading.main_thread():
        return []
    stopping = threading.Event()

    def stop(signum, _frame):
        if stopping.is_set():
            return
        stopping.set()
        print(f"VALIQE: signal {signum} received, shutting down", flush=True)
        threading.Thread(target=server.shutdown, daemon=True, name="stop-server").start()   # not from the serving thread
    handled = []
    for name in ("SIGTERM", "SIGBREAK", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, stop)
                handled.append(name)
            except (ValueError, OSError):
                pass
    return handled


def move_database(argv):
    from urllib.parse import urlsplit
    """move-database [--to ADDRESS] [--data DIR] [--dry-run]: an administrator moves the data folder's SQLite database into
    an empty PostgreSQL database (qeip/move_database.py has what it checks and does). With the server stopped."""
    from qeip.config import Paths
    from qeip.jobs import InstanceLock
    from qeip.move_database import MoveRefused, move
    sub = argparse.ArgumentParser(prog="run_platform.py move-database",
                                  description="Move the data folder's SQLite database into an empty PostgreSQL database")
    sub.add_argument("--to", default=None, help="the PostgreSQL address, postgresql://user@host:5432/database (optional "
                                                "?schema=name). Default: QE_DATABASE_URL or storage.database_url. The "
                                                "password is not taken from here: use QE_DATABASE_URL, "
                                                "data/database.secrets.json or PGPASSWORD")
    sub.add_argument("--data", default=None, help="data folder (default agent/intelligence/data)")
    sub.add_argument("--dry-run", action="store_true", help="check everything and count what would be copied; write nothing")
    args = sub.parse_args(argv)
    if args.to and urlsplit(args.to).password:
        sys.exit("move-database stopped: do not put the password in the address (it would show in process lists): use "
                 "QE_DATABASE_URL, data/database.secrets.json or PGPASSWORD")
    paths = Paths.discover(data_dir=args.data)
    lock = InstanceLock(Path(paths.logs).parent / "jobs.lock")
    try:
        lock.acquire()
    except RuntimeError as exc:
        sys.exit(str(exc))
    try:
        move(paths, args.to, dry_run=args.dry_run)
    except MoveRefused as exc:
        sys.exit(f"move-database stopped: {exc}")
    finally:
        lock.release()
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "create-admin":         # run_platform.py create-admin NAME: with the server stopped
        return create_admin(argv[1:])
    if argv and argv[0] in ("backup", "restore"):  # run_platform.py backup | restore: with the server stopped
        return offline_backup(argv[0], argv[1:])
    if argv and argv[0] == "migrate":              # run_platform.py migrate [--data DIR]
        sub = argparse.ArgumentParser(prog="run_platform.py migrate",
                                      description="Upgrade the data folder's database to this VALIQE's version")
        sub.add_argument("--data", default=None, help="data folder (default agent/intelligence/data)")
        sub_args = sub.parse_args(argv[1:])
        try:
            new, backup = migrate(sub_args.data)
        except RuntimeError as exc:
            sys.exit(str(exc))
        print(f"Database is at version {new}." + (f" Upgraded. Backup of the old database: {backup}" if backup
                                                    else " No upgrade was needed."))
        return 0
    if argv and argv[0] == "rollback":             # run_platform.py rollback NAME [--data DIR] --yes: after an upgrade
        sub = argparse.ArgumentParser(prog="run_platform.py rollback",
                                      description="Put the database and settings back from the copy made before an "
                                                  "upgrade (qeip.v<old>-<time>.bak in the data folder); server stopped")
        sub.add_argument("name", help="the copy's file name (listed on the Backups screen)")
        sub.add_argument("--data", default=None, help="data folder (default agent/intelligence/data)")
        sub.add_argument("--yes", action="store_true", help="confirm: the current database is set aside")
        sub_args = sub.parse_args(argv[1:])
        if not sub_args.yes:
            sys.exit("Rolling back replaces the current database: run it again with --yes to confirm.")
        from qeip import upgrade
        from qeip.config import Paths
        from qeip.jobs import InstanceLock
        paths = Paths.discover(data_dir=sub_args.data)
        lock = InstanceLock(Path(paths.logs).parent / "jobs.lock")
        try:
            lock.acquire()
            try:
                print(upgrade.rollback(paths, sub_args.name))
            finally:
                lock.release()
        except (RuntimeError, ValueError) as exc:
            sys.exit(f"rollback stopped: {exc}")
        return 0
    if argv and argv[0] == "move-database":        # run_platform.py move-database [--to ADDRESS] [--data DIR] [--dry-run]
        return move_database(argv[1:])
    parser = argparse.ArgumentParser(description="BayOne VALIQE server")
    parser.add_argument("--port", type=int, default=None, help="default: settings (8765), or the edition's own")
    parser.add_argument("--data", default=None, help="data folder (default agent/intelligence/data)")
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on (default this machine only)")
    parser.add_argument("--cert", default=None, help="HTTPS certificate (PEM); with --key")
    parser.add_argument("--key", default=None, help="HTTPS private key (PEM); with --cert")
    parser.add_argument("--behind-proxy", action="store_true",
                        help="TLS ends at a reverse proxy: a network --host needs no --cert/--key, but sign-in and "
                             "--trusted-proxy (or QEIP_TRUSTED_PROXIES) are required (QEIP_BEHIND_PROXY=1 does the same)")
    parser.add_argument("--trusted-proxy", action="append", default=[], metavar="ADDR",
                        help="an address or network of a trusted reverse proxy; repeatable")
    parser.add_argument("--edition", default=editions.DEFAULT, choices=editions.names(),
                        help="full VALIQE (default) or the Scenario Builder edition")
    parser.add_argument("--scenario-folder", default=None, help="the scenario folder to work in (setting "
                                                                "scenario.project)")
    parser.add_argument("--import-builder", default=None, metavar="DIR",
                        help="carry over the users, roles and audit of a standalone Scenario Builder in DIR")
    parser.add_argument("--migrate", action="store_true",
                        help="upgrade an older database in the data folder at start (a copy is made first); "
                             "without it an older database is refused and left untouched")
    args = parser.parse_args(argv)
    from qeip.database import DatabaseError
    from qeip.state_version import StateNewer
    from qeip.store import SchemaOlder
    try:
        platform, server = build(args.port, args.data, host=args.host, cert=args.cert, key=args.key,
                                 edition=args.edition, scenario_folder=args.scenario_folder,
                                 allow_migrate=args.migrate, behind_proxy=args.behind_proxy,
                                 trusted_proxy=args.trusted_proxy)
    except (SchemaOlder, StateNewer, DatabaseError, RuntimeError) as exc:
        sys.exit(str(exc) if str(exc).startswith("VALIQE did not start") else f"VALIQE did not start: {exc}")
    from qeip import server_log                 # the server's own log, data/logs/server.log (GAP-105)
    logfile = server_log.setup(platform.paths.logs, platform.settings.get("server.log_level") or "INFO")
    logging.getLogger(server_log.NAME).info("started %s on port %s (log %s)", platform.edition.get("name"),
                                            platform.port, logfile.name)
    if args.import_builder:
        print(f"Carried over from {args.import_builder}: {editions.import_standalone(args.import_builder, platform)}")
    scheme = "https" if server.tls else "http"
    note = no_admin_note(platform, args.host)
    if note:
        print(note)
    print(f"{platform.edition.get('title') or 'BayOne VALIQE'}: {scheme}://127.0.0.1:{platform.port}/  (Ctrl+C stops)")
    install_stop_handlers(server)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        logging.getLogger(server_log.NAME).info("stopping")
        server.server_close()
        platform.close()
        server_log.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
