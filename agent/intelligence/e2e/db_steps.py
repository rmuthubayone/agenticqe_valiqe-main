"""A database step of a scenario (GAP-53): a read-only query of a connection an administrator set up, keeping chosen
columns of the first rows as values for later steps, with an optional check. It has no framework (a registry kind,
e2e/step_kinds.py), and stands at any point of any sequence:

    {"id": "order", "database": {"connection": "orders", "query": "select id, status from orders where ref = ?",
                                 "params": ["{{shop.OrderRef}}"], "keep": {"OrderId": "id", "Status": "status"},
                                 "expect_rows": 1, "expect_column": "status", "expect_equals": "Paid"}}

    connection     the name of a connection of config.json's DB_CONNECTIONS (never a password in the scenario)
    query          ONE statement; ? stands for a parameter (the values of "params", references filled in)
    keep           {Name: column} the first row's value, {Name: column@2} the second row's, ...
    expect_rows    the number of rows the query gives (optional)
    expect_column, expect_equals    the first row's column equals this text (optional)

config.json (an administrator; the folder's Settings):
    "DB_CONNECTIONS": {"*": {"orders": {"driver": "sqlite", "database": "data/orders.db"}},
                       "QA": {"orders": {"driver": "postgres", "host": "db.qa", "port": 5432, "database": "orders",
                                         "user": "reader", "password_secret": "ORDERS_DB_PASSWORD"}}}
    The environment's entry first, then "*". The password is a secret (the environment variable named after the
    secret, as the API steps' secrets are), never in a file. "allow_writes": true on a connection lets the step run
    statements that write; without it every statement that could write is refused (shared environments are read-only),
    and the connection itself is opened read-only where the driver can do it.

Drivers: sqlite (the standard library); postgres (psycopg2 or psycopg), mysql (pymysql), odbc (pyodbc) when installed:
a missing driver is said in words, nothing is installed. A dry run reads nothing.
"""
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

from e2e import secret_columns
from e2e.api_steps import _hidden, _resolve, secret
from e2e.refs import RefError, refs_in

CONNECTIONS_KEY = "DB_CONNECTIONS"
ROWS_KEPT = 20                  # rows of the answer kept in db.json
ROWS_MAX = 10000                # rows read at most
RESULT = {"missing": "the database step wrote no record", "exit": "the database step failed"}
KEYS = {"connection", "query", "params", "keep", "expect_rows", "expect_column", "expect_equals", "timeout"}
WRITING = {"insert", "update", "delete", "drop", "create", "alter", "replace", "truncate", "attach", "detach", "vacuum",
           "reindex", "merge", "grant", "revoke", "call", "exec", "execute", "copy", "load", "set", "lock", "do",
           "pragma", "into", "analyze", "optimize", "handler", "rename", "upsert", "begin", "commit", "rollback"}
READING = ("select", "with", "values", "show", "explain", "describe", "desc")
DRIVERS = {
    "sqlite": ("sqlite3",),
    "postgres": ("psycopg2", "psycopg"),
    "mysql": ("pymysql",),
    "odbc": ("pyodbc",),
}
PARAM_STYLE = {"sqlite": "?", "postgres": "%s", "mysql": "%s", "odbc": "?"}


class DbError(ValueError):
    pass


def parse(value, where):
    """A step's "database", checked."""
    if not isinstance(value, dict):
        raise DbError(f"{where}: \"database\" is {{\"connection\": \"name\", \"query\": \"select ...\"}}")
    unknown = set(value) - KEYS
    if unknown:
        raise DbError(f"{where}: unknown field(s) of \"database\": {', '.join(sorted(unknown))}")
    connection, query = value.get("connection"), value.get("query")
    if not isinstance(connection, str) or not connection.strip():
        raise DbError(f"{where}: \"connection\" is the name of a database connection an administrator set up")
    if not isinstance(query, str) or not query.strip():
        raise DbError(f"{where}: \"query\" is the statement run (one, read-only)")
    if len(split_statements(query)) != 1:
        raise DbError(f"{where}: \"query\" is ONE statement")
    params = value.get("params", [])
    if not isinstance(params, list) or not all(isinstance(p, (str, int, float)) and not isinstance(p, bool)
                                               for p in params):
        raise DbError(f"{where}: \"params\" is a list of values (text or numbers), one for each ? of the query")
    keep = value.get("keep", {})
    if not isinstance(keep, dict) or not all(isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
                                             for k, v in keep.items()):
        raise DbError(f"{where}: \"keep\" is {{\"Name\": \"column\"}} or {{\"Name\": \"column@2\"}} (the 2nd row)")
    for name, path in keep.items():
        if not re.fullmatch(r"[^@]+(@[1-9]\d{0,3})?", path.strip()):
            raise DbError(f"{where}: keep '{name}': \"{path}\" is a column, or column@row (the row from 1)")
    rows = value.get("expect_rows")
    if rows is not None and (isinstance(rows, bool) or not isinstance(rows, int) or not 0 <= rows <= ROWS_MAX):
        raise DbError(f"{where}: \"expect_rows\" is a number of rows, 0 to {ROWS_MAX}")
    column, equals = value.get("expect_column"), value.get("expect_equals")
    if (column is None) != (equals is None):
        raise DbError(f"{where}: \"expect_column\" and \"expect_equals\" go together")
    if column is not None and (not isinstance(column, str) or not column.strip() or isinstance(equals, (dict, list, bool))):
        raise DbError(f"{where}: \"expect_column\" is a column, \"expect_equals\" the text it equals")
    timeout = value.get("timeout", 30)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 600:
        raise DbError(f"{where}: \"timeout\" is a number of seconds, 1 to 600")
    out = dict(value, connection=connection.strip(), query=query.strip(), timeout=timeout)
    for key in ("params", "keep"):
        if not out.get(key):
            out.pop(key, None)
    if out.get("expect_equals") is not None:
        out["expect_equals"] = str(out["expect_equals"])
    return out


def words(db):
    one = " ".join(str(db.get("query", "")).split())
    return f"Query {db.get('connection', '')}: {one[:60]}{'...' if len(one) > 60 else ''}"


def texts(step):
    """Every text of a database step that may hold references (not the query: it takes parameters, never text)."""
    db = step.database or {}
    return [str(p) for p in db.get("params", [])] + ([db["expect_equals"]] if db.get("expect_equals") else [])


def secrets_of(step):
    return list(dict.fromkeys(r.column for t in texts(step) for r in refs_in(t, []) if r.kind == "secret"))


# ---------------------------------------------------------------- read-only

def split_statements(query):
    """The statements of a text, ignoring ; inside quotes and comments (an empty one after the last ; is none)."""
    out, current, i, quote = [], [], 0, None
    text = query
    while i < len(text):
        c = text[i]
        if quote:
            current.append(c)
            if c == quote:
                if text[i + 1:i + 2] == quote:
                    current.append(text[i + 1]); i += 1
                else:
                    quote = None
        elif c in "'\"`":
            quote = c; current.append(c)
        elif text.startswith("--", i):
            j = text.find("\n", i)
            i = len(text) if j < 0 else j
            continue
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = len(text) if j < 0 else j + 2
            current.append(" ")
            continue
        elif c == ";":
            out.append("".join(current)); current = []
        else:
            current.append(c)
        i += 1
    out.append("".join(current))
    return [s.strip() for s in out if s.strip()]


def scan(query):
    """The query cut into (kind, text) pieces: code, literal ('...'), ident ("..." or `...`), comment (-- or /* */) and
    dollar (a Postgres $$...$$ or $tag$...$tag$ string). A piece left open runs to the end."""
    out, i, n, start = [], 0, len(query), 0

    def cut(kind, end):
        nonlocal start
        out.append((kind, query[start:end]))
        start = end

    while i < n:
        c = query[i]
        kind = end = None
        if c in "'\"`":
            j = i + 1
            while j < n:
                if query[j] == c:
                    if query[j + 1:j + 2] == c:
                        j += 2
                        continue
                    break
                j += 1
            kind, end = ("literal" if c == "'" else "ident"), min(j + 1, n)
        elif query.startswith("--", i):
            j = query.find("\n", i)
            kind, end = "comment", n if j < 0 else j
        elif query.startswith("/*", i):
            j = query.find("*/", i + 2)
            kind, end = "comment", n if j < 0 else j + 2
        elif c == "$":
            tag = re.match(r"\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$", query[i:])
            if tag:
                j = query.find(tag.group(0), i + len(tag.group(0)))
                kind, end = "dollar", n if j < 0 else j + len(tag.group(0))
        if kind is None:
            i += 1
            continue
        if i > start:
            cut("code", i)
        cut(kind, end)
        i = end
    if start < n:
        cut("code", n)
    return out


def bind(query, mark, count):
    """The query with each ? outside quotes, identifiers, comments and dollar strings turned into the driver's
    placeholder (mark); where the driver's mark is %s every literal % is doubled. Refused when the ?s are not `count`."""
    found, text = 0, []
    for kind, piece in scan(query):
        parts = piece.split("?") if kind == "code" else [piece]
        found += len(parts) - 1
        if mark == "%s":
            parts = [part.replace("%", "%%") for part in parts]
        text.append(mark.join(parts))
    if found != count:
        raise DbError(f"the query has {found} ? placeholder(s) outside quotes but \"params\" has {count} value(s): "
                      f"they must match (values are never written into the query)")
    return "".join(text)


def side_effect_functions():
    try:
        data = json.loads(Path(__file__).with_name("db_side_effects.json").read_text(encoding="utf-8"))
        return [str(f).lower() for f in data.get("functions", [])]
    except (OSError, ValueError, AttributeError):
        return []


def words_of(statement):
    """The statement's words outside quotes (lower case)."""
    bare = re.sub(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`", " ", statement)
    return re.findall(r"[a-z_]+", bare.lower())


def writes(query):
    """Why a statement may write (a text), or "" when it is a plain read: one statement beginning with select, with,
    values, show, explain or describe, with no word of a write anywhere in it (a CTE that deletes, select ... into)."""
    statements = split_statements(query)
    if len(statements) != 1:
        return "it is not one statement"
    pieces = scan(query)
    if any(kind == "dollar" or (kind == "code" and ("$" in text or "\\" in text)) for kind, text in pieces):
        return "it has a $ or a backslash outside quotes, which cannot be read reliably"
    if any(kind == "literal" and re.search(r"\\['\"]", text) for kind, text in pieces):
        return "it has a backslash before a quote, which some databases read as an escape"
    # code and quoted names ("pg_sleep"(1), `sleep`(1)) with their quotes taken off: a quoted function is still a call
    code = " ".join((t.strip('"`') if k == "ident" else t).lower() for k, t in pieces if k in ("code", "ident"))
    for name in side_effect_functions():
        if re.search(r"(?<![a-z0-9_])" + re.escape(name) + r"\s*\(", code):
            return f"it calls '{name}', which acts on the server, the disk or the network"
    found = words_of(statements[0])
    if not found or found[0] not in READING:
        return f"it begins with '{found[0] if found else ''}', not select, with, values, show, explain or describe"
    bad = sorted(set(found) & WRITING)
    if bad:
        return f"it has '{bad[0]}', which can write"
    return ""


# ---------------------------------------------------------------- connections

def connection_settings(config, environment, name):
    """The connection `name` of the environment (its entry first, then "*"); None when there is none."""
    table = (config or {}).get(CONNECTIONS_KEY) or {}
    if not isinstance(table, dict):
        return None
    wanted = [str(environment or "").strip().lower(), "*"]
    for key in wanted:
        if not key:
            continue
        for env, connections in table.items():
            if str(env).strip().lower() == key and isinstance(connections, dict) and isinstance(connections.get(name), dict):
                return connections[name]
    return None


def _driver(kind):
    import importlib
    for module in DRIVERS.get(kind, ()):
        try:
            return importlib.import_module(module)
        except ImportError:
            continue
    raise DbError(f"the database driver for '{kind}' is not installed on this machine ({' or '.join(DRIVERS[kind])}): "
                  f"an administrator installs it, then the step runs")


def open_connection(spec, base, writable, used):
    """(connection, driver name, placeholder) of a connection's settings. SQLite is opened read-only unless writes
    are allowed; the other databases are asked for a read-only session."""
    kind = str(spec.get("driver") or "sqlite").lower()
    if kind not in DRIVERS:
        raise DbError(f"the connection's driver '{kind}' is not one of {', '.join(DRIVERS)}")
    driver = _driver(kind)
    password = None
    if spec.get("password_secret"):
        password = secret(spec["password_secret"])
        if password is None:
            raise DbError(f"the secret '{spec['password_secret']}' of the connection is not set")
        used.add(password)
    if kind == "sqlite":
        path = Path(str(spec.get("database") or ""))
        if not str(path):
            raise DbError("the connection names no database file")
        path = path if path.is_absolute() else Path(base) / path
        if not path.is_file():
            raise DbError(f"the database file {path} was not found")
        uri = path.resolve().as_uri() + ("" if writable else "?mode=ro")
        conn = driver.connect(uri, uri=True, timeout=10)
        if not writable:
            conn.execute("PRAGMA query_only = ON")
        return conn, kind, PARAM_STYLE[kind]
    if kind == "postgres":
        conn = driver.connect(host=spec.get("host"), port=spec.get("port"), dbname=spec.get("database"),
                              user=spec.get("user"), password=password)
        if not writable:
            try:
                conn.set_session(readonly=True)
            except AttributeError:
                conn.read_only = True
    elif kind == "mysql":
        conn = driver.connect(host=spec.get("host"), port=int(spec.get("port") or 3306), database=spec.get("database"),
                              user=spec.get("user"), password=password)
        if not writable:
            conn.cursor().execute("SET SESSION TRANSACTION READ ONLY")
    else:
        text = str(spec.get("connection_string") or "")
        if not text:
            raise DbError("an odbc connection needs its \"connection_string\" (the password stays a secret: put {password} in it)")
        conn = driver.connect(text.replace("{password}", password or ""))
    return conn, kind, PARAM_STYLE[kind]


# ---------------------------------------------------------------- plan and run

FRAMEWORK = SimpleNamespace(name="Database", root=Path("."), delimiter=",", family={"result": RESULT, "data": {}},
                            keywords={}, secret=secret, kind="database")


def plan(step, context, planning=False):
    from e2e.planner import StepPlan
    planned = StepPlan(step=step, framework=FRAMEWORK, kind="database")
    planned.outputs = list((step.database or {}).get("keep", {}))
    planned.context = context
    for text in texts(step):
        try:
            context.resolve(text, step.id, secret=lambda name: "")
        except RefError as error:
            planned.errors.append(str(error))
    for name in secrets_of(step):
        if secret(name) is None:
            variable = re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")
            planned.warnings.append(f"secret '{name}' is not set (environment variable {variable})")
    return planned


def _project():
    from e2e.config import project_folder
    return project_folder()


def run_step(runner, plan, step_dir):
    """Runs the query (nothing in a dry run): (produced, {}, rc 0 passed / 1 failed, its record db.json)."""
    step, db = plan.step, plan.step.database
    step_dir = Path(step_dir)
    step_dir.mkdir(parents=True, exist_ok=True)
    output = step_dir / "db.json"
    used = set()
    record = {"title": step.title, "connection": db["connection"], "query": db["query"]}
    produced, problems = {}, []
    try:
        context = plan.context
        environment = step.environment or getattr(context, "environment", None)
        record["environment"] = environment or ""
        spec = connection_settings(getattr(runner, "config", None), environment, db["connection"])
        if spec is None:
            where = f"the environment '{environment}'" if environment else "a run with no environment"
            raise DbError(f"there is no database connection '{db['connection']}' for {where}: an administrator sets "
                          f"it up in config.json (DB_CONNECTIONS)")
        allow = spec.get("allow_writes") is True
        refusal = "" if allow else writes(db["query"])
        if refusal:
            raise DbError(f"refused: the connection '{db['connection']}' is read-only and {refusal}")
        params = [_resolve(p, context, step.id, used) for p in db.get("params", [])]
        mark = PARAM_STYLE.get(str(spec.get("driver") or "sqlite").lower(), "?")
        sql = bind(db["query"], mark, len(params))
        if runner.dryrun:
            record["dry"] = True
            output.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            return {}, {}, 0, output
        started = time.monotonic()
        conn, kind, _ = open_connection(spec, _project(), allow, used)
        try:
            cursor = conn.cursor()
            cursor.execute(sql, params)
            names = [d[0] for d in (cursor.description or [])]
            fetched = cursor.fetchmany(ROWS_MAX + 1) if names else []
            if allow:
                conn.commit()
        finally:
            conn.close()
        if len(fetched) > ROWS_MAX:
            raise DbError(f"the query gives more than {ROWS_MAX} rows: narrow it")
        rows = [dict(zip(names, row)) for row in fetched]
        record.update(seconds=round(time.monotonic() - started, 2), count=len(rows),
                      rows=[{k: _hidden(v, used) for k, v in r.items()} for r in rows[:ROWS_KEPT]])
        if db.get("expect_rows") is not None and len(rows) != db["expect_rows"]:
            problems.append(f"the query gave {len(rows)} row(s), expected {db['expect_rows']}")
        if db.get("expect_column"):
            column = db["expect_column"]
            to = _resolve(db["expect_equals"], context, step.id, used)
            if not rows:
                problems.append(f"no row to check '{column}' in")
            elif column not in rows[0]:
                problems.append(f"the answer has no column '{column}'")
            elif str(rows[0][column]) != str(to):
                problems.append(f"'{column}' is '{_hidden(rows[0][column], used)[:80]}', expected '{_hidden(to, used)}'")
        for name, path in (db.get("keep") or {}).items():
            column, _, number = path.strip().partition("@")
            index = int(number or 1) - 1
            if index >= len(rows) or column not in rows[index]:
                problems.append(f"the answer has no '{path}' to keep as {name}")
            else:
                value = rows[index][column]
                produced[name] = "" if value is None else str(value)
    except (DbError, RefError, OSError, ValueError) as error:
        problems.append(str(error) if isinstance(error, DbError) else f"{type(error).__name__}: {_hidden(error, used)}")
    except Exception as error:  # noqa: BLE001 - the driver's own errors (sqlite3.Error, psycopg2.Error...)
        problems.append(f"{type(error).__name__}: {_hidden(error, used)}")
    record["kept"] = {c: secret_columns.masked(c, _hidden(v, used)) for c, v in produced.items()}
    if problems:
        record["problem"] = "; ".join(problems)
    record["query"] = _hidden(record["query"], used)
    output.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    runner.say(f"    DATABASE {db['connection']} -> {record.get('count', 'no answer')} row(s)")
    return produced, {}, 1 if problems else 0, output


def first_failure(output, step_dir=None):
    try:
        record = json.loads(Path(output).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not record.get("problem"):
        return None
    return {"test": record.get("title") or "", "keyword": f"database {record.get('connection')}",
            "message": record["problem"], "screenshot": None}


FRAMEWORK.adapter = SimpleNamespace(run_step=run_step, first_failure=first_failure, problem=lambda fw, plan: None)
