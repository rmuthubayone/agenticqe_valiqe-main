"""
BUG-10: a selector the build writes around a test value (a table row the data names)
works whatever quotes the value holds - single, double or both - and a '>>' in it is text, not a chain. Each target
writes the value as an XPath literal when the test runs: Robot (inline Python), Playwright TypeScript, and the
Python scripts translated from the Robot lines.

    python -m unittest agent.tests.test_build_quotes -v
"""

import json
import os
import re
import shutil
import subprocess
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import model_builder  # noqa: E402
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
import ts_script  # noqa: E402
import plugin_robot  # noqa: E402

VALUES = ["it's done", 'say "yes"', 'He said "it\'s" >> ok']
LITERAL = re.compile(r"'([^']*)'|\"([^\"]*)\"")


def read_literal(text):
    """The string an XPath literal (or concat() of literals) stands for."""

    text = text.strip()
    if text.startswith("concat("):
        return "".join(a if a is not None and a != "" or b is None else b
                       for a, b in LITERAL.findall(text[len("concat("):-1]))
    found = LITERAL.fullmatch(text)
    return found.group(1) if found.group(1) is not None else found.group(2)


def row_operand():
    """The raw selector of a row the data names: its value as an XPath literal made when the test runs."""

    template = ("xpath=//li[contains(normalize-space(.),'${amount}')]" + model_builder.FIRST_SHOWING)
    return model_builder.m.raw(*model_builder.row_parts(template, "${amount}"))


def chain(selector):
    """A Playwright selector's '>>' parts, quotes respected (as Playwright splits it)."""

    parts, current, quote, i = [], "", None, 0
    while i < len(selector):
        c = selector[i]
        if quote:
            quote = None if c == quote else quote
        elif c in "'\"":
            quote = c
        elif selector.startswith(">>", i):
            parts.append(current.strip())
            current, i = "", i + 2
            continue
        current += c
        i += 1
    return parts + [current.strip()]


def contained(selector):
    """The literal in the selector's first contains(normalize-space(.), <literal>)."""

    start = selector.index("contains(normalize-space(.),") + len("contains(normalize-space(.),")
    depth, i = 0, start
    while True:
        c = selector[i]
        if c in "'\"":
            i = selector.index(c, i + 1)
        elif c == "(":
            depth += 1
        elif c == ")":
            if depth == 0:
                return selector[start:i]
            depth -= 1
        i += 1


class Literals(unittest.TestCase):
    def test_a_literal_stands_for_its_text_whatever_its_quotes(self):
        for text in VALUES + ["plain", ""]:
            self.assertEqual(read_literal(model_builder.xpath_literal(text)), text)

    def test_label_words_with_a_quote_are_literals(self):
        selector = plugin_robot.cell(model_builder.label_scope_selector(["customer's", "total"]))
        self.assertIn("contains(" + model_builder.LOWER + ",\"customer's\")", selector)


class Targets(unittest.TestCase):
    """The selector each target writes, run with each value: one chain of three parts, the value as written."""

    def check(self, selector, value):
        parts = chain(selector)
        self.assertEqual(len(parts), 3, selector)
        self.assertEqual(parts[1:], ["visible=true", "nth=0"])
        self.assertEqual(read_literal(contained(selector)), value)

    def operands(self):
        return [row_operand()]

    def test_robot(self):
        for operand in self.operands():
            cell = plugin_robot.cell(operand)
            self.assertNotIn("${amount}", cell)
            inline = re.compile(r"\$\{\{(.*?)\}\}")
            for value in VALUES:
                selector = inline.sub(lambda found: eval(found.group(1).replace("$amount", "amount"),
                                                         {"amount": value}), cell)
                self.check(selector, value)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_typescript(self):
        for operand in self.operands():
            expression = ts_script.value(operand, {})
            for value in VALUES:
                done = subprocess.run(["node", "-e", f"const amount = {json.dumps(value)};"
                                                     f"process.stdout.write({expression});"],
                                      capture_output=True, text=True, encoding="utf-8", timeout=60)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.check(done.stdout, value)


class InABrowser(unittest.TestCase):
    def test_the_selectors_find_the_value_on_a_page(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        cells = [plugin_robot.cell(row_operand())]
        inline = re.compile(r"\$\{\{(.*?)\}\}")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                for value in VALUES:
                    shown = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
                    page.set_content(f"<ul><li><span>Customer's Total</span><strong>{shown}</strong></li>"
                                     f"<li><span>Other</span><b>x</b></li></ul>")
                    for cell in cells:
                        selector = inline.sub(lambda found: eval(found.group(1).replace("$amount", "amount"),
                                                                 {"amount": value}), cell)
                        self.assertEqual(page.locator(selector).count(), 1, selector)
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
