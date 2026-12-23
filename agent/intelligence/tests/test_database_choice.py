"""NEW-81 stage B: which database an installation opens. PostgreSQL is the default of a NEW installation; an installation
that already has its SQLite file keeps it (the hard rule) and moves only when an administrator runs the move tool.
No server is needed here: nothing connects.

Run:  python -m unittest test_database_choice -v
"""
import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (puts the platform on sys.path)
from qeip import database, db
from qeip.store import Store

PG = "postgresql://svc@db.example:5432/valiqe"
NO_ENV = {"QE_DATABASE_URL": "", "QE_DATABASE": "", "QE_POSTGRES_BIN": ""}


def with_driver():
    return mock.patch.object(database, "find_driver", return_value="psycopg")


class TheHardRule(unittest.TestCase):
    """An existing SQLite data folder always opens as SQLite, even when PostgreSQL is the default and details are set."""

    def setUp(self):
        repo = helpers.temp_repo()
        self.paths = repo.__enter__()
        self.addCleanup(repo.__exit__, None, None, None)
        self.env = mock.patch.dict(os.environ, NO_ENV)
        self.env.start()
        self.addCleanup(self.env.stop)
        Store(self.paths.db).close()                     # the installation's own SQLite database

    def test_the_file_wins_over_every_setting_that_names_postgresql(self):
        for url, kind in ((PG, ""), (PG, "postgresql"), ("", "postgresql"), (PG, "sqlite")):
            with with_driver(), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(database.resolve(url, self.paths, kind=kind), ("sqlite", Path(self.paths.db)), (url, kind))

    def test_the_store_opens_as_sqlite_with_the_details_set_in_the_settings_and_the_environment(self):
        (Path(self.paths.data) / "startup.json").write_text(
            json.dumps({"storage": {"database": "postgresql", "database_url": PG}}), encoding="utf-8")
        for env in ({}, {"QE_DATABASE_URL": PG, "QE_DATABASE": "postgresql"}):
            with mock.patch.dict(os.environ, env), with_driver(), contextlib.redirect_stderr(io.StringIO()):
                store = database.open_store(self.paths)
            self.addCleanup(store.close)
            self.assertEqual((store.dialect, store.path), ("sqlite", Path(self.paths.db)))

    def test_the_file_is_not_changed_by_opening_it_that_way(self):
        before = Path(self.paths.db).read_bytes()
        with mock.patch.dict(os.environ, {"QE_DATABASE_URL": PG, "QE_DATABASE": "postgresql"}), with_driver(), \
                contextlib.redirect_stderr(io.StringIO()):
            database.resolve(database.configured_url(self.paths), self.paths, kind=database.configured_kind(self.paths))
        self.assertEqual(Path(self.paths.db).read_bytes(), before)

    def test_the_administrator_is_told_why_the_address_is_not_used_and_how_to_move(self):
        database._NOTED.clear()
        said = io.StringIO()
        with with_driver(), contextlib.redirect_stderr(said):
            database.resolve("postgresql://svc:topsecret@db.example/valiqe", self.paths)
        self.assertIn("move-database", said.getvalue())
        self.assertIn("stays in use", said.getvalue())
        self.assertNotIn("topsecret", said.getvalue())

    def test_only_the_move_tool_takes_the_file_out_of_the_way(self):
        """After the file is renamed (what the move tool does last) the same settings open PostgreSQL."""
        Path(self.paths.db).rename(Path(self.paths.db).with_name("qeip.sqlite.moved-to-postgresql-x"))
        with with_driver():
            self.assertEqual(database.resolve(PG, self.paths, kind="postgresql"), ("postgresql", PG))


class ANewInstallation(unittest.TestCase):
    """A data folder with no SQLite file: PostgreSQL when it is chosen or its details are given, never SQLite by itself."""

    def setUp(self):
        repo = helpers.temp_repo()
        self.paths = repo.__enter__()
        self.addCleanup(repo.__exit__, None, None, None)
        self.env = mock.patch.dict(os.environ, NO_ENV)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_nothing_set_keeps_the_sqlite_file_of_the_data_folder(self):
        """An installation made before PostgreSQL was the default has nothing set: it is SQLite (the home's start
        decides for a NEW installation and writes the choice, see agent/src/state_home.py)."""
        self.assertEqual(database.resolve("", self.paths), ("sqlite", Path(self.paths.db)))

    def test_postgresql_chosen_without_an_address_stops_and_says_what_to_set_and_how_to_choose_sqlite(self):
        with self.assertRaises(database.DatabaseError) as caught:
            database.resolve("", self.paths, kind="postgresql")
        message = str(caught.exception)
        for needle in ("storage.database_url", "QE_DATABASE_URL", "database.secrets.json", "storage.database", "sqlite"):
            self.assertIn(needle, message)
        self.assertFalse(Path(self.paths.db).exists(), "it did not fall back to a SQLite file")

    def test_the_address_is_used_and_the_password_is_found_where_it_is_kept(self):
        (Path(self.paths.data) / database.SECRETS_FILE).write_text(json.dumps({"password": "p@ss w/rd"}), encoding="utf-8")
        with with_driver():
            kind, target = database.resolve(PG, self.paths, kind="postgresql")
        self.assertEqual(kind, "postgresql")
        self.assertIn("p%40ss%20w%2Frd", target)
        self.assertNotIn("p@ss", database.describe(target))
        self.assertIn("***", database.describe(target))
        from qeip.db import postgresql_connection as pgc
        self.assertEqual(pgc.parse(target)["password"], "p@ss w/rd")

    def test_an_address_with_its_own_password_keeps_it_and_the_environment_overrides_the_setting(self):
        with with_driver():
            self.assertEqual(database.resolve("postgresql://u:own@h/d", self.paths)[1], "postgresql://u:own@h/d")
        (Path(self.paths.data) / "startup.json").write_text(
            json.dumps({"storage": {"database": "sqlite", "database_url": "x"}}), encoding="utf-8")
        self.assertEqual(database.configured_kind(self.paths), "sqlite")
        self.assertEqual(database.configured_url(self.paths), "x")
        with mock.patch.dict(os.environ, {"QE_DATABASE": "postgres", "QE_DATABASE_URL": PG}):
            self.assertEqual(database.configured_kind(self.paths), "postgresql")
            self.assertEqual(database.configured_url(self.paths), PG)

    def test_the_driver_missing_says_how_to_install_the_extra(self):
        with mock.patch.object(database, "find_driver", return_value=None):
            with self.assertRaises(database.DatabaseError) as caught:
                database.resolve("postgresql://u:topsecret@h/d", self.paths)
        self.assertIn('pip install ".[postgres]"', str(caught.exception))
        self.assertIn("pyproject.toml", str(caught.exception))
        self.assertNotIn("topsecret", str(caught.exception))

    def test_conflicts_and_wrong_values_are_refused_plainly(self):
        with with_driver():
            with self.assertRaises(database.DatabaseError):
                database.resolve(PG, self.paths, kind="sqlite")
            with self.assertRaises(database.DatabaseError):
                database.resolve("postgresql://h/", self.paths)               # no database named
            with self.assertRaises(database.DatabaseError):
                database.resolve("postgresql://h/d?bogus=1", self.paths)
        with mock.patch.dict(os.environ, {"QE_DATABASE": "oracle"}):
            with self.assertRaises(database.DatabaseError):
                database.configured_kind(self.paths)

    def test_an_unreachable_server_is_a_database_error_without_the_password(self):
        from qeip.db import postgresql_connection as pgc
        try:
            pgc.driver()
        except pgc.DriverMissing:
            self.skipTest("psycopg is not installed")
        url = "postgresql://svc:topsecret@127.0.0.1:1/valiqe?connect_timeout=2"
        with self.assertRaises(database.DatabaseError) as caught:
            database.open_store(self.paths, url=url, settings=None)
        self.assertNotIn("topsecret", str(caught.exception))
        self.assertIn("cannot open the PostgreSQL database", str(caught.exception))


class OnePlaceEach(unittest.TestCase):
    """Owner rule: nothing implemented twice. The decision of a new installation's database, the parsing of its address
    and the writing of the choice and the password are qeip.database's; the home's start and the move tool only call them."""
    ROOT = Path(__file__).resolve().parents[2]

    def source(self, *parts):
        return self.ROOT.joinpath(*parts).read_text(encoding="utf-8")

    @staticmethod
    def code_words(text, only=None):
        """Every name, attribute and string of the code (docstrings and comments left out), of the whole module or of one
        function."""
        import ast
        tree = ast.parse(text)
        if only:
            tree = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == only)
        docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef))
                and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        words = []
        for n in ast.walk(tree):
            if isinstance(n, ast.Name):
                words.append(n.id)
            elif isinstance(n, ast.Attribute):
                words.append(n.attr)
            elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
                words.append(n.value)
        return words

    def test_the_callers_hold_none_of_it(self):
        callers = (self.code_words(self.source("src", "state_home.py"), "choose_database"),
                   self.code_words(self.source("intelligence", "qeip", "move_database.py"), "_switch"))
        for words in callers:
            for needle in ("SECRETS_FILE", "urlsplit", "QE_DATABASE", "QE_DATABASE_URL", "startup.json", "parse"):
                self.assertFalse([w for w in words if needle in w], needle)
        self.assertIn("database.record_choice(", self.source("intelligence", "qeip", "move_database.py"))
        self.assertIn("database.record_choice(", self.source("src", "state_home.py"))
        self.assertIn("database.new_choice(", self.source("src", "state_home.py"))
        for path in (self.ROOT / "intelligence" / "qeip").rglob("*.py"):
            if path.name != "database.py":
                import re
                text = path.read_text(encoding="utf-8").replace("database.SECRETS_FILE", "")
                self.assertFalse(re.search("(?<![A-Z_])SECRETS_FILE", text), path.name)

    def test_the_choice_is_recorded_with_the_password_in_the_private_file_and_undone_exactly(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "startup.json").write_bytes(b'{"x":  1}')
            restore = database.record_choice(folder, "postgresql", "postgresql://u:pw@h:5432/d?schema=s")
            saved = json.loads((folder / "startup.json").read_text(encoding="utf-8"))
            self.assertEqual(saved, {"x": 1, "storage": {"database": "postgresql",
                                                          "database_url": "postgresql://u@h:5432/d?schema=s"}})
            self.assertEqual(json.loads((folder / database.SECRETS_FILE).read_text(encoding="utf-8")), {"password": "pw"})
            restore()
            self.assertEqual((folder / "startup.json").read_bytes(), b'{"x":  1}')
            self.assertFalse((folder / database.SECRETS_FILE).exists())


class NullOrder(unittest.TestCase):
    """SQLite sorts NULLs first going up and last going down; PostgreSQL's file makes it do the same."""

    def test_the_rule_for_a_dynamic_order_and_a_never_null_column(self):
        pg = db.load("postgresql")
        sql, _ = pg.compose("rows.select", {"limit": 1}, table="step_outcomes", order="step_no, id desc, test desc")
        self.assertIn("ORDER BY step_no asc NULLS FIRST, id desc, test desc NULLS LAST", " ".join(sql.split()))
        lite, _ = db.load("sqlite").compose("rows.select", {"limit": 1}, table="step_outcomes", order="step_no, id desc")
        self.assertIn("ORDER BY step_no, id desc", " ".join(lite.split()))
        self.assertIn("id", pg.not_null()["step_outcomes"])
        self.assertNotIn("step_no", pg.not_null()["step_outcomes"])

    def test_every_static_order_by_of_the_postgresql_file_is_null_safe(self):
        pg = db.load("postgresql")
        not_null = {c for cols in pg.not_null().values() for c in cols} | {"type", "LENGTH(id)",
                                                                           "refused_own + refused_background",
                                                                           "peak_own", "peak_background"}      # aggregates
        seen = 0
        for name in pg.queries.names():
            text = pg.queries.script(name)
            for piece in text.split("ORDER BY ")[1:]:
                clause = piece.split(chr(10))[0]
                for stop in (" LIMIT", ";", " FOR UPDATE"):
                    clause = clause.split(stop)[0]
                clause = clause.rstrip(")")
                if "{order}" in clause:
                    continue
                for term in clause.split(", "):
                    seen += 1
                    column = term.strip()
                    for tail in (" NULLS FIRST", " NULLS LAST"):
                        column = column.replace(tail, "")
                    column = column[:-5] if column.endswith(" DESC") else column
                    column = column[:-4] if column.endswith(" ASC") else column
                    self.assertTrue("NULLS" in term or column in not_null, f"{name}: {term}")
        self.assertGreater(seen, 15)


class NoPasswordAnywhere(unittest.TestCase):
    def test_describe_hides_the_password_and_keeps_the_rest(self):
        self.assertEqual(database.describe("postgresql://u:pw@h:5432/d?schema=x"), "postgresql://u:***@h:5432/d?schema=x")
        self.assertEqual(database.describe("postgresql://u@h/d"), "postgresql://u@h/d")

    def test_a_password_is_added_only_to_an_address_that_has_none(self):
        from qeip.db import postgresql_connection as pgc
        self.assertEqual(pgc.with_password("postgresql://u@h/d", "x y"), "postgresql://u:x%20y@h/d")
        self.assertEqual(pgc.with_password("postgresql://u:own@h/d", "x"), "postgresql://u:own@h/d")
        self.assertEqual(pgc.with_password("postgresql://h/d", "x"), "postgresql://h/d")


if __name__ == "__main__":
    unittest.main()
