"""ARC-51: a route calls the public methods of Platform and its services, never a private one.

The check reads each route module as a syntax tree, so it also sees getattr(p.x, "_y"), an alias
(s = p.runner; s._y), a subscript (p.x["_y"]) and a '#' inside a string, which a text match misses.
"""
import ast
import unittest
from pathlib import Path

ROUTES = Path(__file__).resolve().parents[1] / "qeip" / "routes"
ROOTS = {"p"}


def _private(name):
    return isinstance(name, str) and name.startswith("_") and not name.startswith("__")


def _derived(node, names):
    """True when the expression is the platform object, a service reached from it, or an alias of one."""
    while True:
        if isinstance(node, ast.Name):
            return node.id in names
        if isinstance(node, (ast.Attribute, ast.Subscript)):
            node = node.value
        elif isinstance(node, ast.Call):
            node = node.func
        else:
            return False


def private_uses(source, roots=ROOTS):
    """Return 'line: text' for every private attribute reached from the platform object."""
    tree = ast.parse(source)
    names = set(roots)
    changed = True
    while changed:  # aliases, also chained ones, by name across the module (conservative)
        changed = False
        for n in ast.walk(tree):
            targets, value = [], None
            if isinstance(n, ast.Assign):
                targets, value = n.targets, n.value
            elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
                targets, value = [n.target], n.value
            if value is not None and _derived(value, names):
                for t in targets:
                    if isinstance(t, ast.Name) and t.id not in names:
                        names.add(t.id)
                        changed = True
    found = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute) and _private(n.attr) and _derived(n.value, names):
            found.append(f"{n.lineno}: .{n.attr}")
        elif isinstance(n, ast.Subscript) and _derived(n.value, names):
            s = n.slice
            if isinstance(s, ast.Constant) and _private(s.value):
                found.append(f"{n.lineno}: [{s.value!r}]")
        elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
              and n.func.id in ("getattr", "hasattr", "setattr", "delattr")
              and len(n.args) >= 2 and _derived(n.args[0], names)
              and isinstance(n.args[1], ast.Constant) and _private(n.args[1].value)):
            found.append(f"{n.lineno}: {n.func.id}(..., {n.args[1].value!r})")
    return found


class RoutesStayPublic(unittest.TestCase):
    def test_no_route_uses_a_private_platform_attribute(self):
        bad = [f"{f.name}:{u}" for f in sorted(ROUTES.glob("*.py"))
               for u in private_uses(f.read_text(encoding="utf8"))]
        self.assertEqual(bad, [])

    def test_the_check_sees_the_ways_a_text_match_missed(self):
        for src in ('x = p.runner._y', 'x = getattr(p.runner, "_y")', 's = p.runner\nx = s._y',
                    'x = p.runner["_y"]', 'x = p._y  # ok', 's = p.a\nt = s.b\nt._y()',
                    'x = "#"; y = p.runner._z', 'x = p.f()._y'):
            self.assertTrue(private_uses(src), src)

    def test_public_and_unrelated_code_passes(self):
        for src in ('x = p.runner.go()', 'x = other._y', 'x = "p._y"', 'x = p.runner.__class__',
                    'x = p.runner["name"]'):
            self.assertEqual(private_uses(src), [], src)


if __name__ == "__main__":
    unittest.main()
