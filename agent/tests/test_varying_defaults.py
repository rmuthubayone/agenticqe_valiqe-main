"""
NEW-254: a test's data sheet default that differs between runs (an account ending, a balance, a date) is found at the
build by dated_values' one rule, recorded by the publish for the check before a run, and said in the build report.

Checks:
    model_builder.varying_data: a default holding a value two recordings of its page show differently, or a date,
    varies; a plain value, and a value seen in one recording only, do not (no rule on a value's shape)
    publish: the data record names the varying columns ("varies") and the publish warnings (the build report) say it,
    never the value; publish_data.varying_defaults reads them back for a data file; nothing for a test without one

    .venv/Scripts/python.exe -m unittest agent.tests.test_varying_defaults -v
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = str(Path(__file__).resolve().parent)
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import model_builder  # noqa: E402
import publish_data  # noqa: E402
import publish_engine as pe  # noqa: E402
from test_publish_engine import sign_in_model  # noqa: E402

CHECKING = "Everyday Checking ••••0005 — $20,000.00 available"


def option(scan, text):
    return {"key": f"from_option@{scan}", "tag": "option", "css_path": "form > select#from > option:nth-of-type(2)",
            "text": text, "scans": [scan]}


def pool(*elements):
    scans = sorted({s for e in elements for s in e["scans"]})
    return {"elements": list(elements),
            "metadata": {"sources": [{"scan": s, "url": "http://app.test/transfer"} for s in scans]}}


class VaryingData(unittest.TestCase):

    def test_a_default_two_recordings_show_differently_varies(self):
        elements = pool(option("a", CHECKING), option("b", CHECKING.replace("0005", "0006")))
        data = {"APP_URL": "http://app.test/", "FROM_ACCOUNT": CHECKING, "AMOUNT": "15000.00",
                "PAY_BY": "Pay by 2026-11-29"}
        self.assertEqual(model_builder.varying_data(data, elements), ["FROM_ACCOUNT", "PAY_BY"])

    def test_one_recording_teaches_no_record_value(self):
        data = {"FROM_ACCOUNT": CHECKING, "AMOUNT": "15000.00"}
        self.assertEqual(model_builder.varying_data(data, pool(option("a", CHECKING))), [],
                         "no rule on the value's shape: only what the recordings show differs")


class Publish(unittest.TestCase):

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.generated, self.apps = self.folder / "generated", self.folder / "Apps"

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def publish(self, model):
        (self.generated / "a").mkdir(parents=True, exist_ok=True)
        (self.generated / "a" / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
        return pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", ["playwright-ts"])

    def test_the_record_and_the_report_name_the_varying_column(self):
        model = sign_in_model("a")
        model["varies"] = ["USER"]
        _, warnings = self.publish(model)
        record = json.loads((self.apps / "shop" / pe.DATA_RECORD).read_text(encoding="utf-8"))
        self.assertEqual(record["Data/a.xlsx"]["varies"], ["User"])
        said = [w for w in warnings if "differs between runs" in w]
        self.assertEqual(said, ["Data/a.xlsx: the default of User differs between runs (a date or a record of the "
                                "application, as its recordings show): a scenario that runs the test must give it, "
                                "else the check before the run stops it"])
        self.assertNotIn("ann", said[0], "never the value")
        self.assertEqual(publish_data.varying_defaults(self.apps / "shop" / "Data" / "a.xlsx"), {"User": "ann"})
        _, again = self.publish(model)                      # the kept file of a later build: the same
        self.assertEqual(json.loads((self.apps / "shop" / pe.DATA_RECORD).read_text(encoding="utf-8"))
                         ["Data/a.xlsx"]["varies"], ["User"])
        self.assertTrue(any("differs between runs" in w for w in again))

    def test_a_test_without_one_records_none(self):
        _, warnings = self.publish(sign_in_model("a"))
        self.assertEqual(publish_data.varying_defaults(self.apps / "shop" / "Data" / "a.xlsx"), {})
        self.assertFalse([w for w in warnings if "differs between runs" in w])
        self.assertEqual(publish_data.varying_defaults(self.folder / "elsewhere.xlsx"), {})


if __name__ == "__main__":
    unittest.main()
