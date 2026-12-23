"""ARC-62: the list screens' shared text search (ui/js/list.js), run in Node."""
import shutil
import subprocess
import unittest
from pathlib import Path

LIST = (Path(__file__).resolve().parents[1] / "ui" / "js" / "list.js").as_uri()
CHECK = f"""
// ui.js (imported by list.js) listens on the page's document when it loads: a stand-in for Node
globalThis.document = {{ addEventListener() {{}}, documentElement: {{}} }};
globalThis.MutationObserver = class {{ observe() {{}} }};
const {{ textMatch }} = await import("{LIST}");
const ok = textMatch("", "x") && textMatch("  ", null) && textMatch(" Log ", "Login page")
  && textMatch("zz", "a", "xZZy") && !textMatch("zz", "a", undefined, "b") && textMatch("a b", "A B c");
process.exit(ok ? 0 : 1);
"""


@unittest.skipUnless(shutil.which("node"), "Node is not installed")
class TextMatch(unittest.TestCase):
    def test_empty_matches_all_else_any_field_case_insensitive(self):
        r = subprocess.run(["node", "--input-type=module", "-e", CHECK], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
