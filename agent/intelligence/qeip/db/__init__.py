"""
The database layer (NEW-81): every statement has a name, the program asks for it by name and writes no SQL.

Each database has exactly two files in this package:
    <name>_queries.sql      every named statement in that database's own SQL, schema included
    <name>_connection.py    connecting, parameters, locking, types, schema creation, column lists, backup and restore
statements.py is the neutral layer that loads the two and runs a statement by name; filters over a table are passed as
structured values (a dict, any_of, at_least ...), never as SQL text.

    from qeip import db
    dialect = db.load("sqlite")
    dialect.fetch_all(conn, "jobs.get", {"id": job_id})
    dialect.fetch_all(conn, "rows.select", table="step_outcomes", where={"test": t}, order="id desc", params={"limit": 20})
"""

from qeip.db.statements import (  # noqa: F401  (the layer's public names)
    Dialect, Queries, UnknownStatement, above, any_of, at_least, at_most, below, condition, equals_or_null,
    load, none_of, not_null, project_is, qualified, scope, search, starts_with)
