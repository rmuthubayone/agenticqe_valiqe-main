"""
Offline tests of the script support files script_publisher.py points to: the value helpers every script
framework's runtime shares.

    python -m unittest discover -s agent\\tests -p "test_script_publisher.py"
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import script_publisher as publisher  # noqa: E402



class SupportFunctions(unittest.TestCase):
    """The Python support's value helpers."""

    def test_support_functions(self):
        sys.path.insert(0, str(publisher.SUPPORT_DIR))
        try:
            import web_common
        finally:
            sys.path.remove(str(publisher.SUPPORT_DIR))
        self.assertEqual(web_common.value_only("Order: 123 · Paid"), "123")
        self.assertEqual(web_common.value_only("123"), "123")

    def test_a_pattern_value_is_escaped_once_where_the_locator_is_filled(self):
        """The keyword's regex_escape and fill() both escaped it: "Standard Basic" became a backslash-space regex
        that matches a backslash, never the text. fill() escapes by place, so the keyword passes the value on."""
        sys.path.insert(0, str(publisher.SUPPORT_DIR))
        try:
            import web_common
        finally:
            sys.path.remove(str(publisher.SUPPORT_DIR))
        template = "role=checkbox[name=/{{plan_type_pattern}}/i] >> visible=true >> nth=0"
        for value, expected in (("Standard Basic", r"Standard\ Basic"), ("A/B (2)", r"A\/B\ \(2\)")):
            filled = web_common.fill(template, {"plan_type_pattern": web_common.regex_escape(value)})
            self.assertEqual(filled, f"role=checkbox[name=/{expected}/i] >> visible=true >> nth=0")
            self.assertNotIn("\\\\", filled, "escaped twice")
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_typescript_support_fills_a_pattern_value_the_same_way(self):
        """The TypeScript support escapes a value by the place it fills. Its functions run in node from a copy
        written here, so the test reads nothing but the support file."""
        source = (publisher.SUPPORT_DIR / "ts" / "webCommon.ts").read_text(encoding="utf-8")

        def piece(name):
            found = re.search(rf"^export function {name}\(.*?^\}}\n", source, re.M | re.S)
            self.assertIsNotNone(found, name)
            return found.group(0).replace("export ", "", 1)

        template = "role=checkbox[name=/{{plan_type_pattern}}/i] >> visible=true >> nth=0"
        code = [re.search(r"^const PLACEHOLDER = .*$", source, re.M).group(0),
                re.search(r"^type Params = .*$", source, re.M).group(0)]
        code += [piece(n) for n in ("placeholderPlaces", "escapeValue", "fill", "regexEscape")]
        code.append(f"const template = {json.dumps(template)};")
        code.append('for (const v of ["Standard Basic", "A/B (2)"]) '
                    "console.log(JSON.stringify(fill(template, { plan_type_pattern: regexEscape(v) })));")
        with tempfile.TemporaryDirectory() as folder:
            probe = Path(folder) / "probe.ts"
            probe.write_text("\n".join(code), encoding="utf-8")
            done = subprocess.run(["node", "--no-warnings", "--experimental-strip-types", str(probe)],
                                  capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines(), [
            json.dumps("role=checkbox[name=/Standard Basic/i] >> visible=true >> nth=0"),
            json.dumps(r"role=checkbox[name=/A\/B \(2\)/i] >> visible=true >> nth=0")])
