"""The step-kind registry (ARC-58), database steps (GAP-53) and a step's own environment (GAP-65): what a kind of
scenario step declares in e2e/step_kinds.py is all it takes to read, plan, run and show it.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_step_kinds -v
"""
import json
import os
import shutil
import sqlite3
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_e2e_flow import FakePlanner, FakeRunner, FlowCase  # noqa: E402,F401

from e2e import db_steps, secret_columns, server, step_kinds  # noqa: E402
from e2e.config import ConfigError  # noqa: E402
from e2e.planning import precheck  # noqa: E402


class KindPlanner(FakePlanner):
    def plan(self, step, context, planning=False):
        if step_kinds.of_step(step):
            return step_kinds.of_step(step).make_plan(step, context, planning)
        return super().plan(step, context, planning)


class KindRunner(FakeRunner):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.planner = KindPlanner()

    def run_step(self, plan, step_dir):
        if step_kinds.of_step(plan.step):
            self.calls.append(plan.step.id)
            return plan.framework.adapter.run_step(self, plan, step_dir)
        return super().run_step(plan, step_dir)


class Kinds(FlowCase):
    def run_flow(self, scenario, script, **kwargs):
        runner = KindRunner(scenario, self.frameworks, script, **kwargs)
        failed, run_dir = runner.run(self.tmp / "Results" / "run1")
        summary = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        return runner, failed, summary


class Registry(Kinds):
    def test_the_registry_lists_every_kind_with_its_schema(self):
        listed = {k["name"]: k for k in step_kinds.catalog()["kinds"]}
        self.assertEqual(set(listed), {"test", "keyword", "checkpoint", "wait", "api", "database"})
        self.assertTrue(listed["test"]["needs_framework"] and listed["keyword"]["needs_framework"])
        for name in ("checkpoint", "wait", "api", "database"):
            self.assertFalse(listed[name]["needs_framework"], name)
            self.assertTrue(listed[name]["fields"], name)
        self.assertEqual(listed["wait"]["scalar"], "seconds")
        self.assertEqual([f["name"] for f in listed["checkpoint"]["fields"]], ["message", "within", "on_timeout"])
        self.assertTrue(listed["api"]["uses_environment"] and listed["database"]["uses_environment"])
        self.assertFalse(listed["wait"]["uses_environment"])

    def test_each_existing_kind_still_reads_plans_and_runs(self):
        scenario = self.scenario([
            {"id": "pause", "wait": 0.05},
            {"id": "ask", "checkpoint": {"message": "Release?", "within": 5}},
            {"id": "call", "api": {"url": "http://127.0.0.1:9/x"}},
        ])
        self.assertEqual([s.kind for s in scenario.steps], ["wait", "checkpoint", "api"])
        self.assertEqual([s.title for s in scenario.steps], ["Wait for 0.05 seconds", "Confirm: Release?",
                                                             "GET http://127.0.0.1:9/x"])
        runner, failed, summary = self.run_flow(scenario, {}, dryrun=True, config={"API_HOSTS": {"*": "127.0.0.1"}})
        self.assertEqual((failed, [(s["id"], s["status"], s["kind"]) for s in summary["rows"][0]["steps"]]),
                         (0, [("pause", "PASS", "wait"), ("ask", "PASS", "checkpoint"), ("call", "PASS", "api")]))

    def test_each_existing_kind_still_renders_on_the_page(self):
        content = {"name": "S", "steps": [{"id": "pause", "wait": 5}, {"id": "ask", "checkpoint": {"message": "OK?", "within": 9}},
                                          {"id": "call", "api": {"method": "post", "url": "http://x"}},
                                          {"id": "q", "database": {"connection": "c", "query": "select 1"}}]}
        items = server.to_items(content)
        self.assertEqual([(i["type"], i["name"]) for i in items],
                         [("Wait", "Wait for 5 seconds"), ("Checkpoint", "Confirm: OK?"), ("API", "POST http://x"),
                          ("Database", "Query c: select 1")])
        back, messages = server.to_content({"name": "S", "items": items})
        self.assertEqual([s.get(k) for s, k in zip(back["steps"], ("wait", "checkpoint", "api", "database"))],
                         [5, {"message": "OK?", "within": 9}, {"method": "post", "url": "http://x"},
                          {"connection": "c", "query": "select 1"}])

    def test_a_kind_added_only_through_the_registry_appears_reads_and_runs(self):
        def parse(value, where):
            if not isinstance(value, dict) or not isinstance(value.get("text"), str) or not value["text"]:
                raise ValueError(f"{where}: \"shout\" is {{\"text\": \"...\"}}")
            return {"text": value["text"]}

        def run(runner, plan, step_dir):
            Path(step_dir).mkdir(parents=True, exist_ok=True)
            out = Path(step_dir) / "shout.json"
            text, _ = plan.context.resolve(plan.step.settings["text"], plan.step.id)
            out.write_text(json.dumps({"said": text.upper()}), encoding="utf-8")
            return {"Said": text.upper()}, {}, 0, out

        step_kinds.register(step_kinds.StepKind(
            name="shout", key="shout", label="Shout", noun="a shout", fields=[step_kinds.Field("text", "Text", required=True)],
            parse=parse, run=run, words=lambda s: f"Shout {s['text']}", outputs=lambda s: ["Said"]))
        self.addCleanup(step_kinds.unregister, "shout")
        self.assertIn("shout", [k["name"] for k in step_kinds.catalog()["kinds"]])
        scenario = self.scenario([{"id": "s", "shout": {"text": "hi"}},
                                  {"id": "t", "shout": {"text": "{{s.Said}}"}, "title": "Again"}])
        self.assertEqual((scenario.steps[0].kind, scenario.steps[0].title), ("shout", "Shout hi"))
        runner, failed, summary = self.run_flow(scenario, {})
        steps = summary["rows"][0]["steps"]
        self.assertEqual((failed, [(s["id"], s["status"], s["kind"]) for s in steps]),
                         (0, [("s", "PASS", "shout"), ("t", "PASS", "shout")]))
        self.assertEqual(steps[1]["produced"], {"Said": "HI"})
        self.assertEqual([(i["type"], i["name"]) for i in server.to_items({"steps": [{"id": "s", "shout": {"text": "hi"}}]})],
                         [("Shout", "Shout hi")])
        with self.assertRaises(ConfigError) as caught:
            self.scenario([{"id": "s", "shout": {"text": ""}}])
        self.assertIn('"shout" is', str(caught.exception))
        self.assertEqual(server.check_step_kind("shout", {"settings": {"text": ""}})["ok"], False)
        step_kinds.unregister("shout")
        self.assertNotIn("shout", [k["name"] for k in step_kinds.catalog()["kinds"]])

    def test_a_kind_is_registered_once_with_known_field_types(self):
        with self.assertRaises(ValueError):
            step_kinds.register(step_kinds.get("wait"))
        with self.assertRaises(ValueError):
            step_kinds.register(step_kinds.StepKind(name="odd", key="odd", label="Odd", parse=lambda v, w: v,
                                                    run=lambda *a: None, fields=[step_kinds.Field("x", "X", "wheel")]))
        self.assertIsNone(step_kinds.get("odd"))

    def test_settings_the_page_saved_wrong_are_an_error_message_of_the_save(self):
        items = [{"id": "w", "type": "Wait", "name": "Wait", "rules": {"wait": 0}},
                 {"id": "q", "type": "Database", "name": "Q", "rules": {"database": {"connection": "c"}}}]
        _, messages = server.to_content({"name": "S", "items": items})
        self.assertEqual([(m[0], m[1]) for m in messages if m[0] == "ERROR"], [("ERROR", "w"), ("ERROR", "q")])
        self.assertIn("above 0", messages[0][2])

    def test_the_duplicate_check_reads_steps_with_no_framework(self):
        from e2e import workbook as wb
        one = {"steps": [{"id": "a", "wait": 5}, {"id": "b", "api": {"url": "http://x"}},
                         {"id": "c", "database": {"connection": "c", "query": "select 1"}}]}
        other = {"steps": [{"id": "x", "wait": 5}, {"id": "y", "api": {"url": "http://x"}},
                           {"id": "z", "database": {"connection": "c", "query": "select 1"}}]}
        self.assertEqual(wb.signature(one), wb.signature(other))
        self.assertNotEqual(wb.signature(one), wb.signature({"steps": [{"id": "a", "wait": 6}]}))

    def test_the_run_rules_are_checked_too(self):
        self.assertTrue(server.check_step_kind("rules", {"settings": {"stage": "cleanup", "retry": {"times": 2}}})["ok"])
        self.assertFalse(server.check_step_kind("rules", {"settings": {"stage": "later"}})["ok"])
        self.assertFalse(server.check_step_kind("rules", {"settings": {"until": {"condition": {}}}})["ok"])

    def test_a_secret_typed_into_an_api_step_is_named_and_a_secret_reference_is_not(self):
        """UX-32 (check): a header or body value that names a secret and is typed in is saved as it is, so the check
        says so (the stored value is kept); a {{secret:Name}} reference and ordinary fields say nothing."""
        typed = {"url": "http://x", "headers": {"Authorization": "Bearer abc", "Accept": "application/json"},
                 "body": {"user": {"password": "p1"}, "name": "n"}}
        r = server.check_step_kind("api", {"settings": typed})
        self.assertTrue(r["ok"])
        self.assertIn("Authorization, password", r["note"])
        self.assertEqual(r["settings"]["headers"]["Authorization"], "Bearer abc", "the value is kept as typed")
        clean = {"url": "http://x", "headers": {"Authorization": "Bearer {{secret:Service Token}}"},
                 "body": {"password": "{{secret:Login Password}}", "name": "n"}}
        self.assertNotIn("note", server.check_step_kind("api", {"settings": clean}))
        for odd in ({"url": "http://x", "headers": {"Token": ""}}, {"url": "http://x", "body": "password=p1"},
                    {"url": "http://x", "body": [{"api_key": "k"}]}):
            r = server.check_step_kind("api", {"settings": odd})
            self.assertEqual("api key" in str(r.get("note", "")) or "api_key" in str(r.get("note", "")),
                             isinstance(odd.get("body"), list), odd)
        from e2e import api_steps
        context = SimpleNamespace(resolve=lambda *a, **k: "")
        warned = api_steps.plan(SimpleNamespace(id="s1", api=typed), context).warnings
        self.assertTrue(any("Authorization" in w for w in warned), "the run's plan says it too")
        self.assertFalse(api_steps.plan(SimpleNamespace(id="s1", api={"url": "http://x"}), context).warnings)

    def test_the_form_settings_are_checked_as_the_reader_checks_them(self):
        self.assertEqual(server.check_step_kind("wait", {"settings": 5})["settings"], 5)
        self.assertIn("above 0", server.check_step_kind("wait", {"settings": 0})["message"])
        self.assertFalse(server.check_step_kind("checkpoint", {"settings": {"message": ""}})["ok"])
        self.assertFalse(server.check_step_kind("database", {"settings": {"connection": "c"}})["ok"])
        with self.assertRaises(server.ApiError):
            server.check_step_kind("test", {"settings": {}})


class Database(Kinds):
    def setUp(self):
        super().setUp()
        self.db = self.tmp / "data" / "orders.db"
        self.db.parent.mkdir()
        con = sqlite3.connect(self.db)
        con.executescript("create table orders (id integer, status text, token text);"
                          "insert into orders values (1, 'Paid', 'hunter2xyz'), (2, 'Open', 'abc'), (3, 'Open', 'def');")
        con.commit()
        con.close()
        self.config = {"DB_CONNECTIONS": {"*": {"orders": {"driver": "sqlite", "database": "data/orders.db"}}}}
        os.environ["ORDERS_DB_PW"] = "hunter2xyz"
        self.addCleanup(os.environ.pop, "ORDERS_DB_PW", None)

    def step(self, step_id="q", **database):
        return {"id": step_id, "database": {"connection": "orders", "query": "select id, status from orders order by id",
                                            **database}}

    def run_db(self, steps, config=None, **kwargs):
        shutil.rmtree(self.tmp / "Results", ignore_errors=True)
        return self.run_flow(self.scenario(steps), {}, config=config or self.config, **kwargs)

    def problem(self, summary):
        step = summary["rows"][0]["steps"][0]
        return step["status"], step.get("reason") or ""

    def test_a_query_keeps_columns_of_the_first_rows_for_later_steps(self):
        runner, failed, summary = self.run_db([
            self.step(keep={"First": "id", "Second": "id@2", "State": "status"}),
            self.step("later", query="select status from orders where id = ?", params=["{{q.Second}}"],
                      expect_rows=1, expect_column="status", expect_equals="Open")])
        steps = summary["rows"][0]["steps"]
        self.assertEqual((failed, [s["status"] for s in steps]), (0, ["PASS", "PASS"]))
        self.assertEqual(steps[0]["produced"], {"First": "1", "Second": "2", "State": "Paid"})
        record = json.loads(next((self.tmp / "Results").rglob("db.json")).read_text(encoding="utf-8"))
        self.assertEqual((record["count"], record["rows"][0]), (3, {"id": "1", "status": "Paid"}))

    def test_the_check_passes_and_fails_with_a_reason(self):
        _, failed, summary = self.run_db([self.step(expect_rows=3, expect_column="status", expect_equals="Paid")])
        self.assertEqual(failed, 0)
        for extra, said in (({"expect_rows": 2}, "gave 3 row(s), expected 2"),
                            ({"expect_column": "status", "expect_equals": "Open"}, "'status' is 'Paid', expected 'Open'"),
                            ({"expect_column": "nope", "expect_equals": "x"}, "no column 'nope'"),
                            ({"keep": {"X": "id@9"}}, "no 'id@9' to keep")):
            with self.subTest(extra=extra):
                _, failed, summary = self.run_db([self.step(**extra)])
                status, reason = self.problem(summary)
                self.assertEqual(status, "FAIL")
                self.assertIn(said, reason)

    def test_a_statement_that_could_write_is_refused_unless_the_connection_allows_writes(self):
        for query in ("insert into orders values (9, 'x', 'y')", "delete from orders", "drop table orders",
                      "update orders set status = 'x'", "select 1; delete from orders",
                      "with d as (delete from orders returning id) select * from d", "pragma user_version = 3",
                      "select * into copy_of from orders", "create table t (a int)"):
            with self.subTest(query=query):
                try:
                    _, failed, summary = self.run_db([self.step(query=query)])
                except ConfigError as error:         # more than one statement: refused when the scenario is read
                    self.assertIn("ONE statement", str(error))
                    continue
                status, reason = self.problem(summary)
                self.assertEqual(status, "FAIL")
                self.assertIn("read-only", reason)
        self.assertEqual(sqlite3.connect(self.db).execute("select count(*) from orders").fetchone()[0], 3)
        allowed = {"DB_CONNECTIONS": {"*": {"orders": {"driver": "sqlite", "database": "data/orders.db",
                                                       "allow_writes": True}}}}
        _, failed, _ = self.run_db([self.step(query="insert into orders values (9, 'x', 'y')")], config=allowed)
        self.assertEqual(failed, 0)
        self.assertEqual(sqlite3.connect(self.db).execute("select count(*) from orders").fetchone()[0], 4)

    def test_the_connection_itself_is_read_only_even_if_the_check_missed_a_write(self):
        conn, kind, _ = db_steps.open_connection({"driver": "sqlite", "database": "data/orders.db"}, self.tmp, False, set())
        with self.assertRaises(sqlite3.Error):
            conn.execute("insert into orders values (9, 'x', 'y')")
        conn.close()

    def test_secrets_are_masked_in_the_record_the_log_and_the_run(self):
        spec = {"driver": "sqlite", "database": "data/orders.db", "password_secret": "Orders Db Pw"}
        config = {"DB_CONNECTIONS": {"*": {"orders": spec}}}
        runner, failed, summary = self.run_db([self.step(query="select token from orders where token = ?",
                                                         params=["{{secret:Orders Db Pw}}"], expect_rows=1)],
                                              config=config)
        self.assertEqual(failed, 0)
        everything = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in (self.tmp / "Results").rglob("*")
                             if p.is_file()) + runner.out.getvalue() + json.dumps(summary)
        self.assertNotIn("hunter2xyz", everything)
        self.assertIn(secret_columns.MASK, everything)

    def test_a_missing_driver_an_unknown_connection_and_a_missing_secret_are_said_in_words(self):
        saved = dict(db_steps.DRIVERS)
        db_steps.DRIVERS["postgres"] = ("no_such_driver_module",)
        self.addCleanup(db_steps.DRIVERS.update, saved)
        config = {"DB_CONNECTIONS": {"*": {"pg": {"driver": "postgres", "host": "h", "database": "d"},
                                           "orders": {"driver": "sqlite", "database": "data/orders.db",
                                                      "password_secret": "Not Set Anywhere"}}}}
        _, _, summary = self.run_db([self.step(connection="pg")], config=config)
        self.assertIn("driver for 'postgres' is not installed", self.problem(summary)[1])
        _, _, summary = self.run_db([self.step(connection="nope")], config=config)
        self.assertIn("no database connection 'nope'", self.problem(summary)[1])
        _, _, summary = self.run_db([self.step()], config=config)
        self.assertIn("secret 'Not Set Anywhere'", self.problem(summary)[1])

    def test_a_dry_run_reads_nothing_but_still_refuses_a_write(self):
        _, failed, _ = self.run_db([self.step()], dryrun=True)
        self.assertEqual((failed, list((self.tmp / "Results").rglob("db.json")) != []), (0, True))
        _, _, summary = self.run_db([self.step(query="delete from orders")], dryrun=True)
        self.assertEqual(self.problem(summary)[0], "FAIL")

    def test_bad_database_steps_are_refused_when_the_scenario_is_read(self):
        for bad in ({"connection": "c"}, {"query": "select 1"}, {"connection": "c", "query": "select 1", "x": 1},
                    {"connection": "c", "query": "select 1", "expect_column": "a"},
                    {"connection": "c", "query": "select 1", "keep": {"A": "a@0"}},
                    {"connection": "c", "query": "select 1", "params": [["x"]]}):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                self.scenario([{"id": "q", "database": bad}])

    # ---- GAP-53 rework: placeholders and the read-only guard read the query as the database does

    def fake_driver(self, kind="postgres"):
        calls = []

        class Cursor:
            description = [("id",)]

            def execute(self, sql, params=None):
                calls.append((sql, params))

            def fetchmany(self, n):
                return [(1,)]

        class Conn:
            def set_session(self, **kw):
                pass

            def cursor(self):
                return Cursor()

            def commit(self):
                pass

            def close(self):
                pass

        module = SimpleNamespace(connect=lambda **kw: Conn())
        name = "psycopg2" if kind == "postgres" else "pymysql"
        self.addCleanup(sys.modules.pop, name, None)
        sys.modules[name] = module
        saved = dict(db_steps.DRIVERS)
        db_steps.DRIVERS[kind] = (name,)
        self.addCleanup(db_steps.DRIVERS.update, saved)
        config = {"DB_CONNECTIONS": {"*": {"orders": {"driver": kind, "host": "h", "database": "d"}}}}
        return calls, config

    def test_a_question_mark_inside_a_quoted_literal_or_comment_stays_a_literal(self):
        calls, config = self.fake_driver()
        query = "select id from t where a = '?' and b = \"c?\" and c = ? /* ? */ -- ?\n and d = ?"
        _, failed, summary = self.run_db([self.step(query=query, params=["x", "y"])], config=config)
        self.assertEqual((failed, calls), (0, [(query.replace("= ? /*", "= %s /*").replace("d = ?", "d = %s"), ["x", "y"])]))
        # real SQLite: the quoted ? is data, the placeholder is bound
        _, failed, _ = self.run_db([self.step(query="select id from orders where status = '?' or id = ?", params=[2],
                                              expect_rows=1)])
        self.assertEqual(failed, 0)

    def test_like_with_percent_keeps_working_on_percent_s_drivers(self):
        for kind in ("postgres", "mysql"):
            with self.subTest(kind=kind):
                calls, config = self.fake_driver(kind)
                _, failed, _ = self.run_db([self.step(query="select id from t where a like '%x%' and b = ?", params=["1"])],
                                           config=config)
                self.assertEqual((failed, calls[-1:]), (0, [("select id from t where a like '%%x%%' and b = %s", ["1"])]))
        _, failed, _ = self.run_db([self.step(query="select id from orders where status like '%ai%'", expect_rows=1)])
        self.assertEqual(failed, 0)

    def test_a_value_with_sql_in_it_is_a_parameter_and_the_query_text_is_unchanged(self):
        evil = "'; drop table t; --"
        calls, config = self.fake_driver()
        _, failed, _ = self.run_db([self.step(query="select id from t where a = ?", params=[evil])], config=config)
        self.assertEqual((failed, calls), (0, [("select id from t where a = %s", [evil])]))
        _, failed, _ = self.run_db([self.step(query="select id from orders where status = ?", params=[evil])])
        self.assertEqual(failed, 0)
        self.assertEqual(sqlite3.connect(self.db).execute("select count(*) from orders").fetchone()[0], 3)

    def test_a_placeholder_count_that_differs_from_the_values_is_refused(self):
        calls, config = self.fake_driver()
        for query, params in (("select id from t where a = ? and b = ?", ["1"]), ("select id from t where a = '?'", ["1"]),
                              ("select id from t where a = ?", [])):
            with self.subTest(query=query):
                _, _, summary = self.run_db([self.step(query=query, params=params)], config=config)
                status, reason = self.problem(summary)
                self.assertEqual(status, "FAIL")
                self.assertIn("placeholder", reason)
        self.assertEqual(calls, [])

    def test_text_the_guard_cannot_read_reliably_is_refused(self):
        for query in ("select $$'$$; delete from orders; --'", "select $t$ x $t$", "select 'a\\'; delete from orders; --'",
                      "select 1 where a = E'x\\'' or 1=1", "select a\\b from orders", "select $1"):
            with self.subTest(query=query):
                self.assertTrue(db_steps.writes(query), query)
        self.assertEqual(db_steps.writes("select 'a$$b', \"c$\" from t where d = '\\%'"), "")
        _, _, summary = self.run_db([self.step(query="select $$'$$; delete from orders; --'")])
        self.assertIn("read-only", self.problem(summary)[1])
        self.assertEqual(sqlite3.connect(self.db).execute("select count(*) from orders").fetchone()[0], 3)

    def test_a_function_with_side_effects_is_refused_but_a_column_of_that_name_is_not(self):
        for query in ("select pg_sleep(10)", "select lo_import('/etc/passwd')", "select load_extension('x')",
                      "select * from dblink('host=x', 'select 1') as t(a int)", "select PG_READ_FILE ('/x')",
                      "select sleep(5)", "select /* x */ pg_read_file('/etc/passwd')",
                      'select "pg_sleep"(1)', 'select pg_catalog."pg_sleep"(1)', "select `sleep`(1)"):   # quoted names
            with self.subTest(query=query):
                self.assertIn("acts on the server", db_steps.writes(query))
        self.assertEqual(db_steps.writes("select sleep, pg_sleep_note from t"), "")
        calls, config = self.fake_driver()
        _, _, summary = self.run_db([self.step(query="select pg_sleep(10)")], config=config)
        self.assertIn("read-only", self.problem(summary)[1])
        self.assertEqual(calls, [])

    def test_the_connections_are_a_setting_of_the_folder(self):
        from e2e.folder_admin import FOLDER_FIELDS
        from qeip import schema
        clean, errors = schema.validate_changes(FOLDER_FIELDS, {"DB_CONNECTIONS": self.config["DB_CONNECTIONS"]})
        self.assertEqual((errors, clean["DB_CONNECTIONS"]), ({}, self.config["DB_CONNECTIONS"]))
        self.assertTrue(schema.validate_changes(FOLDER_FIELDS, {"DB_CONNECTIONS": "[1]"})[1])

    def test_the_connection_is_the_environments_then_the_star_entry(self):
        both = {"DB_CONNECTIONS": {"QA": {"orders": {"driver": "sqlite", "database": "qa.db"}},
                                   "*": {"orders": {"driver": "sqlite", "database": "all.db"}}}}
        self.assertEqual(db_steps.connection_settings(both, "qa", "orders")["database"], "qa.db")
        self.assertEqual(db_steps.connection_settings(both, "UAT", "orders")["database"], "all.db")
        self.assertIsNone(db_steps.connection_settings(both, "QA", "other"))


class StepEnvironment(Kinds):
    """GAP-65 (b): a step may name the environment it runs against; the run's is the default."""

    def test_a_step_environment_replaces_the_runs_for_that_step_only(self):
        config = {"API_HOSTS": {"QA": "127.0.0.1", "UAT": "uat.example.test"}}
        own = {"id": "call", "api": {"url": "http://127.0.0.1:9/x"}, "environment": "QA"}
        plain = {"id": "plain", "api": {"url": "http://127.0.0.1:9/x"}}
        scenario = self.scenario([own, plain])
        self.assertEqual([s.environment for s in scenario.steps], ["QA", None])
        runner, failed, summary = self.run_flow(scenario, {}, config=config, environment="UAT", dryrun=True)
        # DEC-07: the plain step names a server the run's environment does not list: refused before any step runs
        self.assertEqual(summary["rows"], [])
        self.assertIn("the environment 'UAT': 127.0.0.1", summary["first_failure"]["reason"])
        shutil.rmtree(self.tmp / "Results", ignore_errors=True)
        runner, failed, summary = self.run_flow(self.scenario([own]), {}, config=config, environment="UAT", dryrun=True)
        self.assertEqual((failed, [s["status"] for s in summary["rows"][0]["steps"]]), (0, ["PASS"]))

    def test_a_database_step_takes_its_connection_from_its_own_environment(self):
        path = self.tmp / "a.db"
        sqlite3.connect(path).close()
        config = {"DB_CONNECTIONS": {"QA": {"c": {"driver": "sqlite", "database": str(path)}}}}
        step = {"id": "q", "database": {"connection": "c", "query": "select 1 as n", "keep": {"N": "n"}}}
        runner, failed, summary = self.run_flow(self.scenario([step]), {}, config=config, environment="UAT")
        self.assertIn("no database connection 'c' for the environment 'UAT'", summary["rows"][0]["steps"][0]["reason"])
        shutil.rmtree(self.tmp / "Results", ignore_errors=True)
        runner, failed, summary = self.run_flow(self.scenario([{**step, "environment": "QA"}]), {}, config=config,
                                                environment="UAT")
        self.assertEqual((failed, summary["rows"][0]["steps"][0]["produced"]), (0, {"N": "1"}))

    def test_a_step_environment_is_one_the_check_reports_so_approval_can_gate_it(self):
        scenario = self.scenario([{"id": "call", "api": {"url": "http://127.0.0.1:9/x"}, "environment": "PROD"},
                                  {"id": "w", "wait": 1}])
        out = precheck(scenario, self.frameworks, {"TEST_DATA_FORMAT": "json"})
        self.assertEqual(out["environments"], ["PROD"])

    def test_a_wait_step_has_no_environment_and_a_bad_one_is_refused(self):
        with self.assertRaises(ConfigError):
            self.scenario([{"id": "w", "wait": 1, "environment": "QA"}])
        with self.assertRaises(ConfigError):
            self.scenario([{"id": "c", "api": {"url": "http://x"}, "environment": 5}])


if __name__ == "__main__":
    unittest.main()
