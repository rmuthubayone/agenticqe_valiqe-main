"""
Framework data (framework_data.py, framework_publisher.py): the
published test reads its values (Get Data / data())  from the framework it is published to
(Apps/<app>/Data/<test>.xlsx), and a build keeps what a person put there.

    .venv\\Scripts\\python.exe -m unittest discover -s agent\\tests -p test_framework_data.py -v
"""

import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import framework_data  # noqa: E402
import framework_publisher  # noqa: E402
import run_stage  # noqa: E402


DATA = {"APP_URL": "http://localhost:5173/apply/status", "APPLICATION_REFERENCE": "APP-2026-000001",
        "LAST_NAME": "Rivera", "DATE_OF_BIRTH": "1990-06-15", "STATUS": "Completed"}
COLUMNS = {v: framework_publisher.data_column(v) for v in DATA if v != "APP_URL"}


def edit_sheet(path, column, value):
    """What a person does in Excel: one cell of data row 1 changed."""
    from openpyxl import load_workbook
    workbook = load_workbook(path)
    sheet = workbook["Data"]
    headers = [c.value for c in sheet[1]]
    sheet.cell(row=2, column=headers.index(column) + 1, value=value)
    workbook.save(path)


class Reading(unittest.TestCase):
    def test_a_date_reads_as_the_date_typed(self):
        self.assertEqual(framework_data.cell_text(datetime.datetime(1989, 7, 8)), "1989-07-08")
        self.assertEqual(framework_data.cell_text(datetime.datetime(1989, 7, 8, 9, 30)), "1989-07-08 09:30:00")
        self.assertEqual(framework_data.cell_text(7.0), "7")
        self.assertEqual(framework_data.cell_text(None), "")

    def test_values_by_column_and_none_without_a_file(self):
        with tempfile.TemporaryDirectory() as folder:
            apps = Path(folder) / "Apps"
            path = apps / "shop" / "Data" / "status.xlsx"
            framework_publisher.write_workbook(path, COLUMNS, DATA)
            edit_sheet(path, "Last Name", "Sekar")
            edit_sheet(path, "Date Of Birth", datetime.datetime(1989, 7, 8))
            values, file = framework_data.framework_values(apps, "shop", "status", list(COLUMNS) + ["OTHER"])
            self.assertEqual(file, path)
            self.assertEqual(values, {"APPLICATION_REFERENCE": "APP-2026-000001", "LAST_NAME": "Sekar",
                                      "DATE_OF_BIRTH": "1989-07-08", "STATUS": "Completed"},
                             "a variable with no column (OTHER) is left to the test case")
            self.assertEqual(framework_data.framework_values(apps, "shop", "missing", list(COLUMNS)), ({}, None))


class Publishing(unittest.TestCase):
    PARTS = {"test_name": "Status", "test_case": "", "locators": [], "keywords": [], "steps": [], "data": DATA}

    def publish(self, generated, apps, parts, **options):
        (generated / "status").mkdir(parents=True, exist_ok=True)
        (generated / "status" / "generated_test.parts.json").write_text(json.dumps(parts), encoding="utf-8")
        return framework_publisher.publish_framework("shop", "Shop", generated, apps, targets=["playwright-ts"],
                                                     test="status", **options)

    def test_a_build_keeps_the_frameworks_data_and_adds_a_new_column(self):
        with tempfile.TemporaryDirectory() as folder:
            generated, apps = Path(folder) / "generated", Path(folder) / "Apps"
            self.publish(generated, apps, self.PARTS)
            path = apps / "shop" / "Data" / "status.xlsx"
            edit_sheet(path, "Last Name", "Sekar")

            parts = json.loads(json.dumps(self.PARTS))
            parts["data"]["CUSTOMER_NUMBER"] = "C-1"
            _, warnings = self.publish(generated, apps, parts)
            row = framework_data.data_row(apps, "shop", "status")
            self.assertEqual(row["Last Name"], "Sekar", "the person's value is kept")
            self.assertEqual(row["Customer Number"], "C-1", "the column the test now needs is added")
            self.assertTrue(any("Customer Number" in w for w in warnings), warnings)

            self.publish(generated, apps, parts, reset_data=True)
            self.assertEqual(framework_data.data_row(apps, "shop", "status")["Last Name"], "Rivera",
                             "reset_data writes it again from the test case")


class DeadRunVariablesRetired(unittest.TestCase):
    def test_the_run_stage_no_longer_builds_data_variables_for_the_command_line(self):
        """DEC-13 (ARC-67): run_stage.framework_variables never ran and would have put values (passwords) on the
        Robot command line; the data layer of the published test reads the data file and the environment."""
        self.assertFalse(hasattr(run_stage, "framework_variables"))
        self.assertFalse(hasattr(run_stage, "ENVIRONMENT_FILE"))
        self.assertFalse(hasattr(orchestrator_module(), "framework_variables"))


    def test_a_robot_runs_command_line_carries_no_data_value(self):
        """ARC-67: the data values (passwords) reach a run only through the data file and the environment, never as
        --variable on the command line (run_command writes the command into run.log)."""
        import contextlib
        import types
        from unittest import mock
        orchestrator_module()                      # run_stage's shared names come from it
        value = "Pw-value-12345"
        seen = []
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            (tmp / "results").mkdir()
            (tmp / "s.robot").write_text("x", encoding="utf-8")
            args = types.SimpleNamespace(parallel=1, test_case="t", framework=None, framework_targets="robot",
                                         run="live", browser="headless", run_timeout=0, discover=0, apps_dir=None)
            context = {"args": args, "report": {"stages": {}}, "out": tmp, "logs": tmp, "build": tmp,
                       "paths": {"results": tmp / "results", "final_suite": tmp / "s.robot"}}
            with mock.patch.dict(os.environ, {"QE_SECRET_PASSWORD": value, "QE_DATA_PASSWORD": value}),                     mock.patch.multiple(run_stage, run_command=lambda c, n, argv, **k: seen.append(argv),
                                        check_suite=lambda p: [], reset_log=lambda *a: None,
                                        usage_logged=lambda *a: contextlib.nullcontext(), selfheal_summary=lambda c: None,
                                        selfheal_listener=lambda c, p=None: [], parallel_run=lambda a: False,
                                        timeout_report=lambda *a: {}),                     contextlib.suppress(KeyError):     # what follows a run that timed out is not under test
                run_stage.stage_run_robot(context)
        self.assertEqual(len(seen), 1, "the run command was built")
        self.assertFalse([a for a in seen[0] if value in str(a)], seen[0])
        variables = [seen[0][n + 1] for n, a in enumerate(seen[0]) if a == "--variable"]
        self.assertEqual(variables, ["HEADLESS:True"], "only the browser switch is a variable of the command line")


def orchestrator_module():
    import orchestrator
    return orchestrator


if __name__ == "__main__":
    unittest.main()
