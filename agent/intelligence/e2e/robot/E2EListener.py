"""Listener of an E2E step's Robot run (attached by the E2E runner, never by a framework): records what the step
produces, for the steps after it.

    the write keyword                   every value a test writes to its data sheet: the call of the data library's
                                        keyword that writes it (the framework family's "write_library", e.g. the
                                        frameworks' Data.resource writes through DataSource's Update Test Data File;
                                        its column and value are its arguments "write_library_column" / "_value")
    capture                             the step's "capture" (column -> Robot variable), read when each test ends

Each value is one JSON line {"column", "value", "test", "how"} in the file given as the listener's argument; the
capture expressions come from a JSON file, the second argument (optional, may be empty); the write keyword from a
third, a JSON file {"write_library", "write_library_column", "write_library_value"} (none: no written values are
recorded):
    --listener "E2EListener.py;<outputs.jsonl>;<capture.json>;<listener.json>"
The values are not logged here.

Where the run is, for the run's progress on the page: progress.json beside the outputs file, written as each test
and each of its top-level lines (setup, keywords, teardown) starts:
    {"tests": 2, "test_no": 1, "test": "...", "line": 3, "lines": 12, "keyword": "Add Product To Cart", "at": <time>}
"""
import json
import time
from pathlib import Path

from robot.api import logger
from robot.libraries.BuiltIn import BuiltIn


class E2EListener:
    ROBOT_LISTENER_API_VERSION = 3

    def __init__(self, outputs, capture=None, settings=None):
        self.outputs = Path(outputs)
        self.capture = {}
        if capture and Path(capture).is_file():
            self.capture = json.loads(Path(capture).read_text(encoding="utf-8"))
        watch = json.loads(Path(settings).read_text(encoding="utf-8")) if settings and Path(settings).is_file() else {}
        self.write_keyword = watch.get("write_library")
        self.write_column = int(watch.get("write_library_column") or 0)
        self.write_value = int(watch.get("write_library_value") or 0)
        self.test = None
        self.progress_file = self.outputs.parent / "progress.json"
        self.progress = {"tests": 0, "test_no": 0, "test": None, "line": 0, "lines": 0, "keyword": None}
        self.depth = 0

    def start_suite(self, data, result):
        if not self.progress["tests"]:
            self.progress["tests"] = data.test_count
            self._write_progress()

    def start_test(self, data, result):
        self.test = result.name
        lines = len(data.body) + bool(data.setup) + bool(data.teardown)
        self.progress.update(test_no=self.progress["test_no"] + 1, test=result.name, line=0, lines=lines, keyword=None)
        self.depth = 0
        self._write_progress()

    # every keyword and control structure (FOR, IF ...) starts and ends here, when no more specific method is
    # defined: a line of the test is one at depth 1
    def start_body_item(self, data, result):
        self.depth += 1
        if self.test is not None and self.depth == 1:
            name = getattr(data, "name", None) or str(getattr(data, "type", "")).title()
            self.progress.update(line=self.progress["line"] + 1, keyword=name)
            self._write_progress()

    def end_body_item(self, data, result):
        self.depth = max(0, self.depth - 1)

    def end_library_keyword(self, data, implementation, result):
        self.end_body_item(data, result)                    # a library keyword ends here, not in end_body_item
        if not self.write_keyword or implementation.name != self.write_keyword or not result.passed or \
                len(data.args) <= max(self.write_column, self.write_value):
            return
        builtin = BuiltIn()
        column = builtin.replace_variables(data.args[self.write_column])
        value = builtin.replace_variables(data.args[self.write_value])
        self._record(str(column), value, "write")

    def end_test(self, data, result):
        builtin = BuiltIn()
        for column, expression in self.capture.items():
            try:
                value = builtin.replace_variables(expression)
            except Exception as error:  # the variable does not exist in this test
                logger.warn(f"E2E capture '{column}': {expression} not available ({error})")
                continue
            self._record(column, value, "capture")
        self.test = None

    def _write_progress(self):
        try:
            self.progress_file.write_text(json.dumps({**self.progress, "at": time.time()}, ensure_ascii=False),
                                          encoding="utf-8")
        except OSError:
            pass                                            # progress is only shown: the run goes on

    def _record(self, column, value, how):
        try:
            json.dumps(value)
        except (TypeError, ValueError):
            value = str(value)
        line = {"column": column, "value": value, "test": self.test, "how": how}
        with self.outputs.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")
