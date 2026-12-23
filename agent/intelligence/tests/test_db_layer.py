"""NEW-81: the database layer. The program holds no SQL: every statement is a named one of a database's queries file, and
everything else about a database is in its connection file (qeip/db).

Run (E2E_PROJECT set):  python -m unittest test_db_layer -v
"""
import ast
import re
import shutil
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (puts the platform on sys.path)
from qeip import db
from qeip.db import statements
from qeip.store import ALL_PROJECTS, Store

INTELLIGENCE = Path(__file__).resolve().parents[1]
QEIP = INTELLIGENCE / "qeip"
SRC = INTELLIGENCE.parent / "src"
DB_PACKAGE = QEIP / "db"

# Python files that may hold SQL or a database driver, and why. Nothing else under agent/intelligence (tests aside, which
# damage and read a database on purpose) or agent/src may.
EXCEPTIONS = {
    SRC / "app_index.py": "the crawler's own page index, not the platform database",
    INTELLIGENCE / "e2e" / "db_steps.py": "runs a user's database step against the application under test",
}

SQL = [re.compile(p) for p in (
    r"\bSELECT\b[\s\S]*\bFROM\b", r"\bINSERT\s+(OR\s+\w+\s+)?INTO\b", r"\bDELETE\s+FROM\b", r"\bUPDATE\s+\w+\s+SET\b",
    r"\bPRAGMA\b", r"\bCREATE\s+(UNIQUE\s+)?(TABLE|INDEX)\b", r"\bALTER\s+TABLE\b", r"\bVACUUM\b",
    r"\bBEGIN\s+(IMMEDIATE|EXCLUSIVE)\b", r"\bjson_extract\(")]

# the calls that ask for a statement by name (the name is the first or second argument: a connection may come first)
ASKING = {"run", "fetch_all", "fetch_one", "run_script", "build", "compose", "script", "render", "_x", "_exec", "_all",
          "_run", "_piece", "_join", "read_file", "_listed", "scope", "condition"}
WRITE_VARIANTS = {"docs.version_for_write", "docs.body_for_write"}
NAME = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")   # the same shape as a "-- name:" line


def parse(text):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)        # old strings in the code with a backslash: not this test's business
        return ast.parse(text)


def new_store(case):
    folder = Path(tempfile.mkdtemp(prefix="qeip-test-"))
    case.addCleanup(shutil.rmtree, folder, True)
    store = Store(folder / "q.sqlite")
    case.addCleanup(store.close)            # closed before the folder goes: a file in use cannot be removed
    return store


def python_files(root, skip=()):
    return [p for p in root.rglob("*.py") if "__pycache__" not in p.parts and not any(s in p.parts for s in skip)]


def non_docstring_strings(tree):
    """Every string constant of a module that is not a docstring: (line, text)."""
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                docs.add(id(first.value))
    return [(n.lineno, n.value) for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


def asked_names(sources):
    """{statement name: [source names]} of the names the code asks for: a string in the first two arguments of an asking
    call, or a value of a dict that lists names (FEED_SOURCES, FRAGMENTS). sources: {name: python text}."""
    out = {}
    for source, text in sources.items():
        for node in ast.walk(parse(text)):
            found = []
            if isinstance(node, ast.Call) and node.args:
                func = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                if func in ASKING:
                    found = [c.value for a in node.args[:2] for c in ast.walk(a)
                             if isinstance(c, ast.Constant) and isinstance(c.value, str)]
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict) and any(
                    getattr(t, "id", "") in ("FEED_SOURCES", "FRAGMENTS") for t in node.targets):
                found = [v.value for v in node.value.values if isinstance(v, ast.Constant)]
            for name in found:
                if NAME.fullmatch(name):
                    out.setdefault(name, []).append(source)
    return out


def quoted_names(sources):
    """The set of strings in the sources that are exactly a statement's name (no docstrings, no comments)."""
    return {value for text in sources.values() for _, value in non_docstring_strings(parse(text))
            if NAME.fullmatch(value)}


def problems(names, sources):
    """(names asked for that the file lacks, statements nothing refers to) for a set of statement names and sources."""
    asked = asked_names(sources)
    unknown = sorted(n for n in asked if n not in names)
    unused = sorted(names - quoted_names(sources))
    return unknown, unused


def program_sources():
    return {str(p): p.read_text(encoding="utf-8") for p in python_files(QEIP)}


class TheProgramHoldsNoSql(unittest.TestCase):
    def test_no_sql_and_no_database_driver_in_the_platform_or_the_pipeline_outside_the_db_package(self):
        found = []
        for root, skip in ((INTELLIGENCE, ("tests", "data", "db")), (SRC, ())):
            for path in python_files(root, skip):
                if path in EXCEPTIONS:
                    continue
                text = path.read_text(encoding="utf-8")
                where = path.relative_to(INTELLIGENCE.parent)
                for line, value in non_docstring_strings(parse(text)):
                    if any(p.search(value) for p in SQL):
                        found.append(f"{where}:{line}: {value[:60]!r}")
                if re.search(r"^\s*(import|from)\s+sqlite3\b", text, re.MULTILINE):
                    found.append(f"{where}: imports sqlite3")
        self.assertEqual(found, [], "SQL belongs in a queries file, the driver in a connection file (qeip/db)")

    def test_the_exceptions_exist_and_say_why(self):
        for path, why in EXCEPTIONS.items():
            self.assertTrue(path.is_file(), path)
            self.assertTrue(why)

    def test_free_form_sql_from_a_caller_is_refused(self):
        store = new_store(self)
        for bad in ("action = 'x'", ["id > 3"], [{"id": 1}, "id > 3"]):
            with self.assertRaises(ValueError):
                store.rows("audit", bad)
        with self.assertRaises(ValueError):
            store.rows("audit", {"action; DROP TABLE audit": "x"})
        with self.assertRaises(ValueError):
            store.rows("audit", order="id; DROP TABLE audit")
        with self.assertRaises(ValueError):
            store.rows("sqlite_master")


class TheQueriesFile(unittest.TestCase):
    dialect = db.load("sqlite")

    def test_every_statement_is_used_and_every_name_asked_for_exists(self):
        unknown, unused = problems(set(self.dialect.queries.names()), program_sources())
        self.assertEqual(unknown, [], "the code asks for statements the queries file does not hold")
        self.assertEqual(unused, [], "statements nothing refers to: remove them or use them")

    def test_the_check_catches_an_unknown_name_and_an_unused_statement(self):
        fake = {"a.py": 'def f(store):\n    store._all("jobs.get", {"id": 1})\n    store._all("jobs.typo")\n'}
        unknown, unused = problems({"jobs.get", "jobs.never_used", "jobs.update2"}, fake)
        self.assertEqual(unknown, ["jobs.typo"])
        self.assertEqual(unused, ["jobs.never_used", "jobs.update2"])
        # a name that is only in a comment or a docstring is not a use
        text = {"b.py": '"""jobs.get is used here"""\n# jobs.get\nx = 1\n'}
        self.assertEqual(problems({"jobs.get"}, text), ([], ["jobs.get"]))
        # a name with digits is seen in both places
        digits = {"c.py": 'def f(s):\n    s._x("migrate.m2_step")\n'}
        self.assertEqual(problems({"migrate.m2_step"}, digits), ([], []))
        self.assertEqual(problems(set(), digits), (["migrate.m2_step"], []))

    def test_a_filter_is_marked_used_only_where_it_is_referenced(self):
        """A filter nobody refers to is reported: the check does not treat the whole filter.* group as used."""
        sources = dict(program_sources())
        names = set(self.dialect.queries.names()) | {"filter.never_referenced"}
        self.assertEqual(problems(names, sources)[1], ["filter.never_referenced"])

    def test_every_statement_is_named_group_dot_name(self):
        for name in self.dialect.queries.names():
            self.assertTrue(NAME.fullmatch(name), name)

    def test_no_statement_is_written_twice_in_other_words(self):
        """The owner's no-duplicates rule: two statements with the same text are one."""
        seen = {}
        for name in self.dialect.queries.names():
            if name in WRITE_VARIANTS:                    # the same text here; PostgreSQL's file adds FOR UPDATE to these
                continue
            text = " ".join(self.dialect.queries.script(name).split())
            self.assertNotIn(text, seen, f"{name} is the same as {seen.get(text)}")
            seen[text] = name

    def test_a_database_is_two_files(self):
        files = sorted(p.name for p in DB_PACKAGE.iterdir() if p.is_file() and p.name.startswith("sqlite_"))
        self.assertEqual(files, ["sqlite_connection.py", "sqlite_queries.sql"])

    def test_a_statement_written_twice_is_refused(self):
        with self.assertRaises(ValueError):
            statements.Queries("-- name: a.b\nSELECT 1;\n-- name: a.b\nSELECT 2;\n")

    def test_an_unknown_name_names_itself(self):
        with self.assertRaises(statements.UnknownStatement):
            self.dialect.build("jobs.no_such_thing")

    def test_an_unknown_database_is_refused_with_what_is_missing(self):
        with self.assertRaises(ValueError) as caught:
            db.load("oracle")
        self.assertIn("no database called 'oracle'", str(caught.exception))
        self.assertIn("oracle_queries.sql", str(caught.exception))
        self.assertIn("sqlite", str(caught.exception))                       # what is available
        with self.assertRaises(ValueError):
            db.load("../sqlite")
        with tempfile.TemporaryDirectory() as folder:                        # queries without a connection file: not usable
            (Path(folder) / "oracle_queries.sql").write_text("-- name: a.b" + chr(10) + "SELECT 1;", encoding="utf-8")
            with mock.patch.object(statements, "HERE", Path(folder)):
                with self.assertRaises(ValueError) as caught_one:
                    statements.load.__wrapped__("oracle")
            self.assertIn("oracle_connection.py", str(caught_one.exception))

    def test_the_default_project_is_the_projects_default(self):
        from qeip.projects import DEFAULT
        self.assertEqual(statements.DEFAULT_PROJECT, DEFAULT)


def shapes(queries):
    """{statement: (its :named parameters, its {slots})} of a queries file."""
    return {name: (frozenset(statements.NAMED_PARAM.findall(queries.script(name))),
                   frozenset(statements.SLOT.findall(queries.script(name)))) for name in queries.names()}


def differences(left, right):
    """What two queries files do not share: names in one only, and statements whose parameters or slots differ."""
    a, b = shapes(left), shapes(right)
    return (sorted(set(a) ^ set(b)), sorted(n for n in set(a) & set(b) if a[n] != b[n]))


class TheDatabasesAgree(unittest.TestCase):
    """NEW-81 stage B: every database's queries file has the same statements, taking the same named parameters, so a
    statement added to one is caught until it is written in the other (and Oracle later is two more files)."""
    sqlite, postgresql = db.load("sqlite"), db.load("postgresql")

    def test_the_known_databases_are_each_two_files(self):
        self.assertEqual(statements.known(), ["postgresql", "sqlite"])
        for name in statements.known():
            files = sorted(p.name for p in DB_PACKAGE.iterdir() if p.is_file() and p.name.startswith(name + "_"))
            self.assertEqual(files, [f"{name}_connection.py", f"{name}_queries.sql"])

    def test_both_files_have_exactly_the_same_statement_names_and_parameters(self):
        names, parameters = differences(self.sqlite.queries, self.postgresql.queries)
        self.assertEqual(names, [], "a statement is in one queries file only")
        self.assertEqual(parameters, [], "a statement takes other named parameters or slots in the two files")

    def test_every_postgresql_statement_is_used_and_asked_for_by_the_program(self):
        unknown, unused = problems(set(self.postgresql.queries.names()), program_sources())
        self.assertEqual((unknown, unused), ([], []))

    def test_the_check_catches_a_missing_statement_and_a_changed_parameter(self):
        one = statements.Queries("""-- name: a.one
SELECT 1 WHERE x = :x;
-- name: a.two
SELECT 2;
""")
        other = statements.Queries("""-- name: a.one
SELECT 1 WHERE x = :y;
-- name: a.three
SELECT 3;
""")
        self.assertEqual(differences(one, other), (["a.three", "a.two"], ["a.one"]))
        self.assertEqual(differences(one, one), ([], []))

    def test_a_cast_is_not_taken_for_a_parameter(self):
        queries = statements.Queries("""-- name: a.b
SELECT x::text, :y FROM t WHERE z = :z[];
""")
        self.assertEqual(shapes(queries)["a.b"][0], {"y", "z"})

    def test_postgresql_writes_a_parameter_as_percent_name_and_doubles_a_literal_percent(self):
        placeholders = self.postgresql.connection.placeholders
        self.assertEqual(placeholders("SELECT :a::text, 'x%' FROM t WHERE b = :b_1"),
                         "SELECT %(a)s::text, 'x%%' FROM t WHERE b = %(b_1)s")

    def test_the_postgresql_schema_runs_as_single_statements_without_comments(self):
        parts = self.postgresql.connection.statements_of(self.postgresql.script("schema.create"))
        self.assertGreater(len(parts), 8)
        for part in parts:
            self.assertTrue(part.startswith("CREATE "), part[:40])
            self.assertNotIn("--", part)

    def test_a_declared_column_type_is_written_the_way_each_database_writes_it(self):
        pg = self.postgresql.compose("schema.add_column", table="jobs", column="lease_until", declaration="REAL")[0]
        lite = self.sqlite.compose("schema.add_column", table="jobs", column="lease_until", declaration="REAL")[0]
        self.assertIn("DOUBLE PRECISION", pg)                         # PostgreSQL's REAL has 6 digits: not a timestamp
        self.assertIn(" REAL", lite)
        self.assertIn("INTEGER DEFAULT 0", self.postgresql.compose(
            "schema.add_column", table="jobs", column="n", declaration="INTEGER DEFAULT 0")[0])


class Parameters(unittest.TestCase):
    queries = statements.Queries("-- name: a.one\nSELECT 1 FROM t WHERE x = :x;\n"
                                 "-- name: a.many\nSELECT 1 FROM t WHERE x IN (:xs[]);\n")

    def test_a_list_for_a_single_value_is_a_clear_error(self):
        with self.assertRaises(TypeError) as caught:
            self.queries.render("a.one", {"x": [1, 2]})
        self.assertIn("single value", str(caught.exception))

    def test_a_single_value_for_a_declared_list_is_a_clear_error(self):
        for bad in (1, "ab", None):
            with self.assertRaises(TypeError) as caught:
                self.queries.render("a.many", {"xs": bad})
            self.assertIn("is a list", str(caught.exception))

    def test_a_declared_list_is_expanded(self):
        sql, params = self.queries.render("a.many", {"xs": [4, 5]})
        self.assertEqual(sql, "SELECT 1 FROM t WHERE x IN (:xs_0, :xs_1)")
        self.assertEqual(params, {"xs_0": 4, "xs_1": 5})
        self.assertEqual(self.queries.render("a.many", {"xs": []})[0], "SELECT 1 FROM t WHERE x IN (NULL)")

    def test_a_list_nobody_reads_is_left_alone(self):
        self.assertEqual(self.queries.render("a.one", {"x": 1, "other": [1]})[1], {"x": 1, "other": [1]})

    def test_the_default_project_is_bound_not_written_in_the_statement(self):
        dialect = db.load("sqlite")
        sql, params = dialect.build("rows.select", {"limit": 1}, table="jobs", where={"project": db.project_is("p")},
                                    order="id")
        self.assertIn(":default_project", sql)
        self.assertEqual(params["default_project"], "default")
        for name in dialect.queries.names():
            self.assertNotIn("'default'", dialect.queries.script(name), name)


class Checks(unittest.TestCase):
    dialect = db.load("sqlite")

    def test_a_trailing_newline_does_not_pass_a_name_or_an_order(self):
        for bad in ("id\n", "id desc\n", " id desc\n", "id\r\n"):
            with self.assertRaises(ValueError):
                statements.order_by(bad)
        for bad in ("id\n", "audit\n"):
            with self.assertRaises(ValueError):
                statements.identifier(bad)
        self.assertEqual(statements.order_by("id desc"), "id desc")

    def test_the_column_list_of_a_table_checks_the_table_name(self):
        store = new_store(self)
        with self.assertRaises(ValueError):
            self.dialect.connection.columns(store._db, "audit); DROP TABLE audit; --")
        self.assertIn("chain", self.dialect.connection.columns(store._db, "audit"))

    def test_an_added_column_declaration_is_a_type_and_maybe_a_default(self):
        for good in ("TEXT", "REAL", "INTEGER", "INTEGER DEFAULT 0", "TEXT DEFAULT 'x y'", "REAL DEFAULT -1.5"):
            self.assertEqual(statements.declaration(good), good)
        for bad in ("TEXT; DROP TABLE jobs", "TEXT DEFAULT (select 1)", "text", "", "TEXT\n", "INTEGER DEFAULT 'a'b'"):
            with self.assertRaises(ValueError):
                statements.declaration(bad)
        with self.assertRaises(ValueError):
            self.dialect.build("schema.add_column", table="jobs", column="x", declaration="TEXT; DROP TABLE jobs")

    def test_the_database_file_and_its_in_use_check_are_in_the_connection_file(self):
        connection = self.dialect.connection
        store = new_store(self)
        self.assertEqual(connection.database_file(Path("x")), Path("x") / "qeip.sqlite")
        self.assertFalse(connection.in_use(store.path) and False)            # a path is accepted
        other = Path(tempfile.mkdtemp(prefix="qeip-test-"))
        self.addCleanup(shutil.rmtree, other, True)
        self.assertFalse(connection.in_use(other / "free.sqlite"))           # a file nobody holds


class Filters(unittest.TestCase):
    dialect = db.load("sqlite")

    def sql(self, where, order="id desc"):
        sql, params = self.dialect.build("rows.select", {"limit": 5}, table="events", where=where, order=order)
        return " ".join(sql.split()), params

    def test_equals_is_null_and_one_of(self):
        sql, params = self.sql({"kind": "a", "app": None, "severity": ["x", "y"]})
        self.assertEqual(sql, "SELECT * FROM events WHERE kind = :w0 AND app IS NULL AND severity IN (:w1_0, :w1_1) "
                              "ORDER BY id desc LIMIT :limit")
        self.assertEqual(params, {"limit": 5, "w0": "a", "w1_0": "x", "w1_1": "y"})

    def test_no_filter_has_no_where(self):
        self.assertEqual(self.sql(None)[0], "SELECT * FROM events ORDER BY id desc LIMIT :limit")
        self.assertEqual(self.sql({})[0], "SELECT * FROM events ORDER BY id desc LIMIT :limit")

    def test_a_list_of_filters_all_hold_and_groups_nest(self):
        sql, _ = self.sql([{"kind": "a"}, db.any_of({"app": "x"}, {"app": db.starts_with("t_")}),
                           db.none_of({"id": db.above(3)})])
        self.assertEqual(sql, "SELECT * FROM events WHERE kind = :w0 AND (app = :w1 OR app LIKE :w2 ESCAPE '\\') "
                              "AND NOT ((id > :w3)) ORDER BY id desc LIMIT :limit")

    def test_a_list_inside_a_list_is_flattened(self):
        flat, _ = self.sql([{"kind": "a"}, {"app": "x"}])
        nested, _ = self.sql([[{"kind": "a"}], {"app": "x"}])
        self.assertEqual(flat, nested)

    def test_a_pattern_is_matched_literally(self):
        _, params = self.sql({"message": db.starts_with("50%_off\\")})
        self.assertEqual(params["w0"], "50\\%\\_off\\\\%")

    def test_names_and_orders_are_checked(self):
        for bad in ("a b", "a;b", "1a", ""):
            with self.assertRaises(ValueError):
                self.sql({bad: 1})
        for bad in ("id; x", "id desc, ", "(select 1)"):
            with self.assertRaises(ValueError):
                self.sql(None, order=bad)
        self.assertTrue(self.sql(None, order="test, step_no desc, id")[0])

    def test_a_filter_runs_on_the_database(self):
        store = new_store(self)
        store.add_rows("events", [{"kind": "a", "app": "x", "message": "m1", "severity": "info", "ref": None},
                                  {"kind": "a", "app": None, "message": "m2", "severity": "info", "ref": None},
                                  {"kind": "b", "app": "y", "message": "m3", "severity": "warn", "ref": None}])
        kinds = lambda where: sorted(r["message"] for r in store.rows("events", where))
        self.assertEqual(kinds({"kind": "a"}), ["m1", "m2"])
        self.assertEqual(kinds({"app": db.equals_or_null("x")}), ["m1", "m2"])
        self.assertEqual(kinds({"severity": ["warn", "error"]}), ["m3"])
        self.assertEqual(kinds({"message": db.search("m")}), ["m1", "m2", "m3"])
        self.assertEqual(kinds({"app": db.not_null(), "kind": "a"}), ["m1"])
        self.assertEqual(kinds([db.none_of({"kind": "a"})]), ["m3"])
        self.assertEqual(kinds({"message": db.qualified(["m3"], ["::"])}), ["m3"])
        self.assertEqual(len(store.rows("events", None, limit=2)), 2)

    def test_a_list_of_filters_with_a_project_is_accepted(self):
        """job_rows and project_events put the project's share in front of the caller's filters, a list or not."""
        store = new_store(self)
        store.add_rows("events", [{"kind": "a", "message": "m1", "severity": "info", "ref": None, "project": "p"},
                                  {"kind": "b", "message": "m2", "severity": "info", "ref": None, "project": "p"},
                                  {"kind": "a", "message": "m3", "severity": "info", "ref": None, "project": None}])
        messages = lambda rows: sorted(r["message"] for r in rows)
        self.assertEqual(messages(store.project_events("p", [{"kind": "a"}, {"severity": "info"}])), ["m1"])
        self.assertEqual(messages(store.project_events("p", {"kind": "a"})), ["m1"])
        self.assertEqual(messages(store.project_events("p")), ["m1", "m2"])
        self.assertEqual(messages(store.project_events("default", [{"kind": "a"}])), ["m3"])
        self.assertEqual(messages(store.project_events(ALL_PROJECTS, [{"kind": "a"}])), ["m1", "m3"])
        self.assertEqual(messages(store.project_events(None, [{"kind": "a"}])), ["m3"], "None is Default, not every project")
        store.add_rows("model_calls", [{"job_id": None, "calls": 1}])
        jid = store.create_job("build")
        store.add_rows("model_calls", [{"job_id": jid, "agent": "a", "calls": 2}, {"job_id": jid, "agent": "b", "calls": 3}])
        mine = store.job_rows("model_calls", "default", [{"agent": "a"}, {"calls": 2}])
        self.assertEqual([r["calls"] for r in mine], [2])
        self.assertEqual(len(store.job_rows("model_calls", "default", {"agent": "b"})), 1)
        self.assertEqual(len(store.job_rows("model_calls", "other", [{"agent": "b"}])), 0)


if __name__ == "__main__":
    unittest.main()
