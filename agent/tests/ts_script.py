"""Test helper: the script plug-in (plugin_script.py) written with Playwright TypeScript's map and language."""

import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import action_map  # noqa: E402
import plugin_script  # noqa: E402
from script_publisher import TYPESCRIPT  # noqa: E402


def emit_keyword(params, ops, entries, notes=(), amap=None, kinds=None, methods=None, defaults=None):
    """plugin_script.emit_keyword with playwright-ts's map unless amap is given (a map of actions only is
    written in this framework's language)."""

    own = action_map.load("playwright-ts")
    amap = own if amap is None else amap if isinstance(amap.get("language"), dict) else {**own, **amap}
    return plugin_script.emit_keyword(params, ops, entries, notes, amap, kinds, methods, defaults)


def value(operand, names):
    return plugin_script.value(operand, names, TYPESCRIPT)
