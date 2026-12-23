"""
Patching a crawler or locator name where it is used.

The crawler is split into crawl_*.py parts (ARC-17) and the locator into locator_*.py parts (ARC-60); crawler.py
and locator_agent.py re-export every name. A part that imports a name (`from crawl_common import log`) holds its
own binding, so patching only `crawler.<name>` would not reach the parts that call it. `object(crawler, name, ...)`
(or `object(locator_agent, name, ...)`) patches the name in the entry module and in every part that holds the same
object, and behaves as `mock.patch.object` (context manager, `start`/`stop`, same mock back). Any other target
goes straight to `mock.patch.object`.
"""

import sys
from unittest import mock

PREFIXES = {"crawler": "crawl_", "locator_agent": "locator_"}
_NOT_PARTS = ("crawl_store", "crawl_scans")


def _holders(entry, name):
    original = getattr(entry, name)
    prefix = PREFIXES[entry.__name__]
    found = []
    for module_name, module in list(sys.modules.items()):
        if module is None or module_name == entry.__name__ or not module_name.startswith(prefix) or module_name in _NOT_PARTS:
            continue
        if getattr(module, name, None) is original:
            found.append(module)
    return found


class _Everywhere:
    def __init__(self, entry, name, args, kwargs):
        self.entry = entry
        self.name = name
        self.args = args
        self.kwargs = kwargs
        self.patches = []

    def start(self):
        holders = _holders(self.entry, self.name)
        first = mock.patch.object(self.entry, self.name, *self.args, **self.kwargs)
        value = first.start()
        self.patches = [first]
        for module in holders:
            patch = mock.patch.object(module, self.name, value)
            patch.start()
            self.patches.append(patch)
        return value

    def stop(self):
        for patch in reversed(self.patches):
            patch.stop()
        self.patches = []

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
        return False


def object(target, name, *args, **kwargs):          # noqa: A001 - mirrors mock.patch.object
    if getattr(target, "__name__", None) in PREFIXES and sys.modules.get(target.__name__) is target:
        return _Everywhere(target, name, args, kwargs)
    return mock.patch.object(target, name, *args, **kwargs)
