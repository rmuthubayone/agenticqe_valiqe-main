"""RUN-B: a run that failed outside the test's steps (setup, clean-up) says so under the step table, whichever framework
ran it. The decision is a small pure module (ui/js/views/runfailure.js), run here with node."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "ui" / "js" / "views" / "runfailure.js"
SCRIPT = """
import { outsideSteps, outsideStepsText } from %s;
import { setFailedResults } from %s;
setFailedResults(["FAIL", "ERROR", "TIMEOUT"]);   // the server's one list, sent in /api/session
const fail = { label: "Suite Teardown", keyword: "Close Browser", message: "browser already closed" };
const passed = [{ result: "PASS" }, { result: "PASS" }];
const out = {
  setup: outsideSteps(passed, { run: "FAIL", run_failure: fail }),
  step_failed: outsideSteps([{ result: "PASS" }, { result: "FAIL" }], { run: "FAIL", run_failure: fail }),
  other_word: outsideSteps([{ result: "TIMEOUT" }], { status: "FAIL", run_failure: fail }),
  passing: outsideSteps(passed, { run: "PASS", run_failure: fail }),
  none: outsideSteps(passed, { run: "FAIL" }),
  text: outsideStepsText(fail),
};
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class RunFailureLineTests(unittest.TestCase):
    def test_failed_outside_the_steps(self):
        code = SCRIPT % (json.dumps(MODULE.as_uri()), json.dumps(MODULE.parent.parent.joinpath("failedwords.js").as_uri()))
        done = subprocess.run(["node", "--input-type=module", "-e", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        out = json.loads(done.stdout)
        self.assertEqual(out["setup"]["keyword"], "Close Browser", "no failed step row: the failure is shown")
        self.assertIsNone(out["step_failed"], "a failed step row already says where")
        self.assertIsNone(out["other_word"], "any failed word counts, not one framework's")
        self.assertIsNone(out["passing"])
        self.assertIsNone(out["none"], "no recorded failure: nothing to show")
        self.assertEqual(out["text"], "Failed outside the steps in Close Browser: browser already closed")


if __name__ == "__main__":
    unittest.main()
