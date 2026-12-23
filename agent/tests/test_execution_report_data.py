"""The values a Playwright test records for its execution report (NEW-269): one reader (agent/src/execution_report_data.py),
and the writers (script_support/ts|js/executionReport) agree with it.

    .venv/Scripts/python.exe -m unittest agent.tests.test_execution_report_data
"""
import base64
import json
import re
import sys
import unittest
from pathlib import Path

AGENT = Path(__file__).resolve().parent.parent
_SRC = str(AGENT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import execution_report_data as data  # noqa: E402

SUPPORT = AGENT / "src" / "script_support"
WRITERS = (SUPPORT / "ts" / "executionReport.ts", SUPPORT / "js" / "executionReport.js")


def attachment(entry):
    return {"name": data.ATTACHMENT, "contentType": "application/json",
            "body": base64.b64encode(json.dumps(entry).encode()).decode()}


class TheWritersAgreeWithTheReader(unittest.TestCase):

    def test_the_published_support_files_name_the_records_as_the_reader_reads_them(self):
        import script_language
        for framework, path in (("playwright-ts", "support/executionReport.ts"),
                                ("playwright-js", "support/executionReport.js")):
            amap = json.loads((AGENT / "src" / "framework_maps" / f"{framework}.json").read_text(encoding="utf-8"))
            text = script_language.runtime_files(amap)[path]
            self.assertIn(f"const DATA = {json.dumps(data.ATTACHMENT)};", text, framework)

    def test_each_kind_and_the_step_it_was_made_in_are_written(self):
        for writer in WRITERS:
            text = writer.read_text(encoding="utf-8")
            self.assertIn(f"const DATA = {json.dumps(data.ATTACHMENT)};", text, writer.name)
            for kind in data.KINDS:
                self.assertIn(f'kind: "{kind}"', text, writer.name)
            self.assertIn(f"{{ {data.STEP}: title, {data.OCCURRENCE} }}", text, writer.name)

    def test_a_check_step_is_named_by_the_reports_one_rule(self):
        for writer in WRITERS:
            found = re.search(r"^const CHECK_NAME = /(.+)/i;", writer.read_text(encoding="utf-8"), re.M)
            self.assertEqual(found.group(1), data.CHECK_NAME.pattern, writer.name)
        report = (AGENT / "intelligence" / "e2e" / "robot" / "ExecutionReport.py").read_text(encoding="utf-8")
        self.assertIn(f"CHECK = re.compile(r'{data.CHECK_NAME.pattern}', re.I)", report)


class Reading(unittest.TestCase):

    def result(self, *records, steps=None):
        return {"steps": steps or [], "attachments": [attachment(r) for r in records] + [
            {"name": "screenshot", "contentType": "image/png", "body": "AAAA"},
            {"name": data.ATTACHMENT, "contentType": "application/json", "body": "not base64 json"}]}

    def test_records_in_order_and_unreadable_ones_left_out(self):
        one = {"kind": "input", "values": {"A": "1"}}
        two = {"kind": "check", "field": "Text", "expected": "x", "actual": "x", "status": "PASS"}
        self.assertEqual(data.records(self.result(one, {"kind": "other"}, two)), [one, two])

    def test_a_record_goes_to_the_step_and_the_time_it_was_made_in(self):
        steps = [{"title": "Open"}, {"title": "Check", "steps": [{"title": "inner"}]}, {"title": "Check"}]
        self.assertEqual([s["title"] for s in data.steps({"steps": steps})], ["Open", "Check", "inner", "Check"])
        first = {"kind": "check", "step": "Check", "occurrence": 1}
        second = {"kind": "check", "step": "Check", "occurrence": 2}
        loose = {"kind": "input", "values": {}}
        self.assertEqual(data.placed(self.result(loose, first, second, steps=steps)),
                         [(None, loose), (1, first), (3, second)])

    def test_unnamed_records_fill_the_check_steps_only_when_they_fit(self):
        steps = [{"title": "Open"}, {"title": "Verify A"}, {"title": "Verify B"}]
        a, b = {"kind": "check", "field": "A"}, {"kind": "check", "field": "B"}
        self.assertEqual(data.placed(self.result(a, b, steps=steps)), [(1, a), (2, b)])
        self.assertEqual(data.placed(self.result(a, steps=steps)), [(None, a)], "one short: no guess")


class HiddenValues(unittest.TestCase):
    """secret_values.hidden_values: what a run's redaction hid, found again from the text as it was (a run's
    report made again hides the same values)."""

    def test_the_values_behind_each_reference(self):
        import secret_values
        self.assertEqual(secret_values.hidden_values("${secret:run.0}780", "123456780"), {"123456"})
        self.assertEqual(secret_values.hidden_values("a ${env:PW} b ${secret:x}", "a pw1 b s2"), {"pw1", "s2"})
        self.assertEqual(secret_values.hidden_values("plain", "plain"), set())
        self.assertEqual(secret_values.hidden_values("${secret:run.0}780", "999"), set(), "no match, no guess")
        self.assertEqual(secret_values.hidden_values("${secret:run.0}", "x") | set(), {"x"})


if __name__ == "__main__":
    unittest.main()
