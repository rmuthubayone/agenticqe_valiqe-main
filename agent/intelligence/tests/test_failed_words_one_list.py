"""NEW-195: the words that mean a run did not pass are one list (qeip/job_result.py FAILED_RUNS), sent in /api/session and
read by every screen through ui/js/failedwords.js. No screen file keeps a list of its own."""
import json
import re
import shutil
import subprocess
import unittest

import helpers  # noqa: F401  (puts qeip on the path)
from pathlib import Path

UI = Path(__file__).resolve().parents[1] / "ui" / "js"
SCRIPT = """
import { setFailedResults } from %s;
import { outsideSteps } from %s;
import { isFailedResult } from %s;
const fail = { keyword: "k", message: "m" };
const ask = (words) => {
  setFailedResults(words);
  return { step: outsideSteps([{ result: "BROKEN" }], { run: "FAIL", run_failure: fail }) === null,
           word: isFailedResult("broken"), timeout: isFailedResult("TIMEOUT") };
};
console.log(JSON.stringify({ own: ask(["BROKEN"]), default: ask(["FAIL", "ERROR", "TIMEOUT"]), none: ask(undefined) }));
"""


class FailedWordsOneListTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_list_drives_the_screens_decision(self):
        uri = lambda p: json.dumps((UI / p).as_uri())
        code = SCRIPT % (uri("failedwords.js"), uri("views/runfailure.js"), uri("failedwords.js"))
        done = subprocess.run(["node", "--input-type=module", "-e", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        out = json.loads(done.stdout)
        self.assertEqual(out["own"], {"step": True, "word": True, "timeout": False})
        self.assertEqual(out["default"], {"step": False, "word": False, "timeout": True})
        self.assertEqual(out["none"], {"step": False, "word": False, "timeout": False})

    def test_the_session_serves_the_one_list(self):
        from qeip import job_result
        src = (Path(__file__).resolve().parents[1] / "qeip" / "access_api.py").read_text(encoding="utf-8")
        self.assertEqual(src.count('"failed_results": list(job_result.FAILED_RUNS)'), 2, "signed-in and local answers")
        self.assertEqual(job_result.FAILED_RUNS, ("FAIL", "ERROR", "TIMEOUT"))

    def test_no_screen_keeps_a_list_of_failing_words(self):
        own = re.compile(r"""["']TIMEOUT["']|\["']?FAIL["']?\s*,\s*["']ERROR["']|result\s*===?\s*["']FAIL["']""")
        for path in sorted(UI.rglob("*.js")):
            if path.name == "failedwords.js":
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if line.lstrip().startswith("//"):
                    continue
                if path.name == "elements.js" and "MARKS" in line:        # display marks of each word, not a failing list
                    continue
                self.assertIsNone(own.search(line), f"{path.relative_to(UI)}:{n} keeps its own failing words: {line.strip()[:100]}")

    def test_the_server_code_reads_the_one_list(self):
        """No server module spells the failing words as a list of its own; variants are built from FAILED_RUNS."""
        from qeip import app_data, ci, job_result, triage
        self.assertEqual(app_data.FAILED_RESULTS, set(job_result.FAILED_RUNS))
        self.assertEqual(ci.FAILED_RESULTS, job_result.FAILED_OR_NOT_BUILT)
        self.assertEqual(set(job_result.FAILED_OR_NOT_BUILT), set(job_result.FAILED_RUNS) | {"NOT_BUILT"})
        self.assertLessEqual(set(job_result.FAILED_RUNS), triage.TRIAGED_RESULTS)
        own = re.compile(r"""["']TIMEOUT["']\s*,|,\s*["']TIMEOUT["']|["']FAIL["']\s*,\s*["'](?:ERROR|NOT_BUILT|FAILED)["']""")
        for path in sorted((UI.parents[1] / "qeip").glob("*.py")):
            if path.name == "job_result.py":
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if line.lstrip().startswith("#") or "RESULT_WORST" in line or "FAILED" in line and "TIMEOUT" in line and "status" in line:
                    continue
                self.assertIsNone(own.search(line), f"{path.name}:{n} keeps its own failing words: {line.strip()[:100]}")


if __name__ == "__main__":
    unittest.main()
