"""
The neutral layer between the program and a database's two files (NEW-81).

The program holds no SQL. It asks a Dialect for a statement by name and passes named parameters; the SQL itself lives in
that database's queries file (<name>_queries.sql), and everything that is not SQL (connecting, placeholders, locking,
types, schema creation, column lists, backup and restore) in its connection file (<name>_connection.py). This module
only reads the queries file, fills the slots of a statement and expands a list parameter; it writes no SQL of its own.

A statement's text may hold {slots}. The program fills them with names it has checked (a table or column name, an ORDER
BY made of column names) or with a WHERE built from structured filters (see Where below); how each kind of filter is
written is itself a named statement of the file (filter.equals, filter.in ...), so a new database changes them in one
place.
"""

import functools
import importlib
import re
from pathlib import Path

HERE = Path(__file__).parent
DEFAULT_DIALECT = "sqlite"       # the database a data folder holds until the owner chooses another (stage B)
DEFAULT_PROJECT = "default"      # the project of a row that names none (the same word as qeip.projects.DEFAULT)
NAME_LINE = re.compile(r"^--\s*name:\s*([a-z][a-z0-9_]*\.[a-z][a-z0-9_]*)\s*$")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")                      # matched whole (fullmatch): no trailing newline
ORDER = re.compile(r"[A-Za-z_]\w*(\s+(asc|desc))?(\s*,\s*[A-Za-z_]\w*(\s+(asc|desc))?)*", re.IGNORECASE)
DECLARATION = re.compile(r"[A-Z]+( DEFAULT (-?[0-9]+(\.[0-9]+)?|'[A-Za-z0-9_ ]*'))?")   # a column type, maybe a default
LIST_PARAM = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)\[\]")             # :name[] in a statement declares a list parameter
SLOT = re.compile(r"\{([a-z_]+)\}")
NAMED_PARAM = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")


class UnknownStatement(KeyError):
    """The program asked for a statement the queries file does not hold."""


def identifier(text):
    """A table or column name; anything else (a way to smuggle SQL in) is refused."""
    if not isinstance(text, str) or not IDENTIFIER.fullmatch(text):
        raise ValueError(f"not a table or column name: {text!r}")
    return text


def declaration(text):
    """A column declaration for an added column: a type in capitals and, maybe, DEFAULT with a number or a short text."""
    if not isinstance(text, str) or not DECLARATION.fullmatch(text):
        raise ValueError(f"not a column declaration: {text!r}")
    return text


def order_by(text):
    """An ORDER BY of column names with asc / desc, e.g. "test, step_no desc"; nothing else is accepted."""
    if not isinstance(text, str) or not ORDER.fullmatch(text):
        raise ValueError(f"not a list of columns to order by: {text!r}")
    return text


class Queries:
    """The named statements of one queries file."""

    def __init__(self, text, source=""):
        self.source = source
        self._text, self._doc = {}, {}
        name, lines = None, []

        def close():
            if name is not None:
                doc = []
                while lines and lines[0].lstrip().startswith("--"):
                    doc.append(lines.pop(0).lstrip()[2:].strip())
                while lines and (not lines[-1].strip() or lines[-1].lstrip().startswith("--")):
                    lines.pop()                    # a section's heading under the last statement is not part of it
                self._text[name] = "\n".join(lines).strip()
                self._doc[name] = " ".join(doc)

        for line in text.splitlines():
            found = NAME_LINE.match(line.strip())
            if found:
                close()
                name, lines = found.group(1), []
                if name in self._text:
                    raise ValueError(f"{source}: statement {name} is written twice")
            elif name is not None:
                lines.append(line)
        close()

    def names(self):
        return sorted(self._text)

    def has(self, name):
        return name in self._text

    def doc(self, name):
        return self._doc[name]

    def script(self, name):
        """The raw text of a block (a script of several statements, or one statement as written)."""
        try:
            return self._text[name]
        except KeyError:
            raise UnknownStatement(f"{self.source}: no statement named {name!r}") from None

    def fragment(self, name, **slots):
        """The text of a piece of a statement (a filter) with its {slots} filled; its parameters are left as written."""
        sql = self.script(name)
        return SLOT.sub(lambda m: str(slots[m.group(1)]), sql[:-1].rstrip() if sql.endswith(";") else sql)

    def render(self, name, params=None, **slots):
        """(sql, parameters) of a named statement: the {slots} filled, each list parameter expanded to one named
        parameter per value (:statuses[] -> :statuses_0, :statuses_1). A statement declares a list parameter by writing
        it :name[]; a list for any other parameter, or a single value for a declared list, is a TypeError."""
        sql = self.script(name)
        sql = sql[:-1].rstrip() if sql.endswith(";") else sql

        def fill(match):
            if match.group(1) not in slots:
                raise KeyError(f"{name}: no value for the slot {{{match.group(1)}}}")
            return str(slots[match.group(1)])

        sql = SLOT.sub(fill, sql)
        params = dict(params or {})
        declared = set(LIST_PARAM.findall(sql))
        for key, value in params.items():
            if isinstance(value, (list, tuple, set, frozenset)) and key not in declared and re.search(
                    r"(?<![:\w]):" + re.escape(key) + r"(?![\w\[])", sql):
                raise TypeError(f"{name}: the parameter {key} is a single value but a list was given")
        for key in declared:
            if not isinstance(params.get(key), (list, tuple, set, frozenset)):
                raise TypeError(f"{name}: the parameter {key} is a list but {type(params.get(key)).__name__} was given")
            values = list(params.pop(key))
            names = [f"{key}_{i}" for i in range(len(values))]
            sql = re.sub(r"(?<![:\w]):" + re.escape(key) + r"\[\]", ", ".join(f":{n}" for n in names) or "NULL", sql)
            params.update(zip(names, values))
        return sql, params


# ---------------------------------------------------------------- structured filters

# the queries file's statement that writes each kind of filter
FRAGMENTS = {"equals": "filter.equals", "in": "filter.in", "is_null": "filter.is_null", "not_null": "filter.not_null",
             "at_least": "filter.at_least", "at_most": "filter.at_most", "above": "filter.above",
             "below": "filter.below", "equals_or_null": "filter.equals_or_null", "project_is": "filter.project_is",
             "starts_with": "filter.like", "ends_with": "filter.like", "search": "filter.search"}

class Op:
    """A condition on a column other than "equals": made by the functions below."""

    def __init__(self, kind, value=None):
        self.kind, self.value = kind, value


def at_least(value):
    return Op("at_least", value)


def at_most(value):
    return Op("at_most", value)


def above(value):
    return Op("above", value)


def below(value):
    return Op("below", value)


def equals_or_null(value):
    return Op("equals_or_null", value)


def not_null():
    return Op("not_null")


def project_is(project):
    """The rows of a project; rows of no project are the default project's."""
    return Op("project_is", project)


def starts_with(text):
    return Op("starts_with", text)


def search(text):
    """The column (empty when it has no value) starts with the text, which is matched literally."""
    return Op("search", text)


def qualified(names, separators):
    """The column is one of these names, or ends with a separator then one of them ("case::name")."""
    return Op("qualified", (list(names), list(separators)))


class Group:
    def __init__(self, kind, items):
        self.kind, self.items = kind, list(items)


class Named:
    """A condition the queries file names itself (feed.audit_job_folded)."""

    def __init__(self, name):
        self.name = name


class Scope:
    """A project's share of a table kept per job, or of the events (scope.* in the file)."""

    def __init__(self, name, project):
        self.name, self.project = name, project


def any_of(*wheres):
    return Group("or", wheres)


def none_of(*wheres):
    return Group("not", [Group("or", wheres)])


def condition(name):
    return Named(name)


def scope(name, project):
    return Scope(name, project)


class Where:
    """Compiles structured filters into the text of a WHERE, with its parameters.

    A filter is a dict {column: value} (all of them must hold; a value is a plain value for equals, None for is null, a
    list for one of, or an operation above), a group (any_of, none_of), a named condition or a scope; or a list of
    these, all of which must hold."""

    def __init__(self, queries, like_escape="\\", prefix="w"):
        self.q, self.escape, self.prefix = queries, like_escape, prefix
        self.params, self._n = {}, 0

    def sql(self, where):
        """"WHERE ..." of the filters, or "" when there are none."""
        conditions = self._all(where)
        return self.q.fragment("filter.where", conditions=conditions) if conditions else ""

    def _param(self, value):
        name = f"{self.prefix}{self._n}"
        self._n += 1
        self.params[name] = value
        return name

    def _piece(self, name, **slots):
        return self.q.fragment(name, **slots)

    def _join(self, name, parts):
        parts = [p for p in parts if p]
        out = parts[0] if parts else ""
        for part in parts[1:]:
            out = self._piece(name, left=out, right=part)
        return out

    def _all(self, where):
        if where is None:
            return ""
        items = where if isinstance(where, list) else [where]
        return self._join("filter.and", [self._all(i) if isinstance(i, list) else self._one(i) for i in items])

    def _one(self, item):
        if isinstance(item, dict):
            return self._join("filter.and", [self._column(c, v) for c, v in item.items()])
        if isinstance(item, Group):
            parts = [self._all(i) for i in item.items]
            if item.kind == "not":
                return self._piece("filter.not", term=parts[0]) if parts[0] else ""
            return self._piece("filter.group", term=self._join("filter.or", parts)) if parts and any(parts) else ""
        if isinstance(item, Named):
            return self.q.script(item.name).rstrip(";")
        if isinstance(item, Scope):
            return self._piece(item.name, param=self._param(item.project))
        raise ValueError(f"not a filter: {item!r}")

    def _column(self, column, value):
        column = identifier(column)
        if isinstance(value, Op):
            return self._op(column, value)
        if value is None:
            return self._piece(FRAGMENTS["is_null"], column=column)
        if isinstance(value, (list, tuple, set, frozenset)):
            return self._piece(FRAGMENTS["in"], column=column, param=self._param(list(value)))
        return self._piece(FRAGMENTS["equals"], column=column, param=self._param(value))

    def like(self, text):
        """A pattern text matches literally (the escape character, % and _ are escaped)."""
        e = self.escape
        return text.replace(e, e + e).replace("%", e + "%").replace("_", e + "_")

    def _op(self, column, op):
        kind, value = op.kind, op.value
        if kind == "not_null":
            return self._piece(FRAGMENTS[kind], column=column)
        if kind == "qualified":
            names, separators = value
            pieces = []
            for n in names:
                pieces.append(self._column(column, n))
                pieces += [self._op(column, Op("ends_with", s + n)) for s in separators]
            return self._piece("filter.group", term=self._join("filter.or", pieces))
        if kind in ("starts_with", "ends_with", "search"):
            pattern = "%" + self.like(value) if kind == "ends_with" else self.like(value) + "%"
            return self._piece(FRAGMENTS[kind], column=column, param=self._param(pattern))
        return self._piece(FRAGMENTS[kind], column=column, param=self._param(value))


# ---------------------------------------------------------------- one database

class Dialect:
    """One database: its queries file and its connection file, and the way to run a statement of the first."""

    def __init__(self, name, connection, queries):
        self.name, self.connection, self.queries = name, connection, queries

    def has(self, name):
        return self.queries.has(name)

    def script(self, name):
        return self.queries.script(name)

    def compose(self, name, params=None, where=None, order=None, prefix="w", **slots):
        """(sql, parameters) of a statement with its slots, filters and lists filled, in the queries file's own
        parameter form. where: structured filters (their parameters are named with the prefix, so several filtered
        parts can share one statement); order: column names."""
        params = dict(params or {})
        if where is not None or "{where}" in self.queries.script(name):
            compiled = Where(self.queries, getattr(self.connection, "LIKE_ESCAPE", "\\"), prefix)
            slots["where"] = compiled.sql(where)
            params.update(compiled.params)
        if order is not None:
            slots["order"] = order_by(order)
            hook = getattr(self.connection, "null_order", None)        # a database that sorts NULLs the other way round
            if hook:
                slots["order"] = hook(slots["order"], self.not_null().get(slots.get("table"), ()))
        for key in ("table", "column"):
            if key in slots:
                slots[key] = identifier(slots[key])
        if "declaration" in slots:
            written = declaration(slots["declaration"])
            for kind, other in getattr(self.connection, "TYPES", {}).items():       # this database's own name for a type
                written = re.sub(rf"^{kind}(?=\s|$)", other, written)
            slots["declaration"] = written
        sql, params = self.queries.render(name, params, **slots)
        if re.search(r"(?<![:\w]):default_project(?!\w)", sql):      # a row of no project belongs to the default one
            params.setdefault("default_project", DEFAULT_PROJECT)
        return sql, params

    def not_null(self):
        """{table: columns that are never NULL}, from the schema of the queries file, for a database that needs it."""
        if not hasattr(self, "_not_null"):
            reader = getattr(self.connection, "not_null_columns", None)
            names = [n for n in self.queries.names() if n == "schema.create" or n.startswith("migrate.create_")]
            self._not_null = reader(chr(10).join(self.queries.script(n) for n in names)) if reader else {}
        return self._not_null

    def build(self, name, params=None, **kw):
        """(sql, parameters) ready for this database's driver (see compose)."""
        sql, params = self.compose(name, params, **kw)
        return self.connection.placeholders(sql), params

    def run(self, db, name, params=None, **kw):
        """Run a named statement on a connection; the cursor."""
        sql, params = self.build(name, params, **kw)
        return db.execute(sql, params)

    def fetch_all(self, db, name, params=None, **kw):
        return self.run(db, name, params, **kw).fetchall()

    def fetch_one(self, db, name, params=None, **kw):
        return self.run(db, name, params, **kw).fetchone()

    def read_file(self, path, name, params=None):
        """The rows (dicts) of a named query on another database file of this kind, opened to read only and closed
        again; the driver's error (this dialect's connection.Error) when it cannot be read."""
        conn = self.connection.open_file_readonly(path)
        try:
            return [dict(r) for r in self.fetch_all(conn, name, params)]
        finally:
            conn.close()

    def run_script(self, db, name):
        """A block of several statements (the schema)."""
        self.connection.run_script(db, self.queries.script(name))


def known():
    """The databases with both files."""
    return sorted(p.name[:-len("_queries.sql")] for p in HERE.glob("*_queries.sql")
                  if (HERE / (p.name[:-len("_queries.sql")] + "_connection.py")).is_file())


@functools.lru_cache(maxsize=None)
def load(name=DEFAULT_DIALECT):
    """The dialect of the database called name: its connection module and its queries file. A database without both
    files is refused with what is missing."""
    queries_file = HERE / f"{name}_queries.sql"
    if not re.fullmatch(r"[a-z]+", str(name)) or name not in known():
        missing = ([f for f in (f"{name}_queries.sql", f"{name}_connection.py") if not (HERE / f).is_file()]
                   if re.fullmatch(r"[a-z]+", str(name)) else [f"{name}_queries.sql", f"{name}_connection.py"])
        raise ValueError(f"no database called {name!r}: a database needs both its files in qeip/db "
                         f"(missing: {', '.join(missing) or 'none'}; available: {', '.join(known())})")
    connection = importlib.import_module(f"qeip.db.{name}_connection")
    return Dialect(name, connection, Queries(queries_file.read_text(encoding="utf-8"), str(queries_file)))
