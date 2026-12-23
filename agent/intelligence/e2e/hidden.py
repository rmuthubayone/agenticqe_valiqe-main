"""Frameworks the platform hides (Administration › Frameworks › Hide) are hidden from the Scenario Builder too:
its framework lists, pickers and new steps leave them out, while a scenario that already uses one says so.

The platform tells its own Hidden object the root folders it hides (qeip/frameworks.py apply_active) and gives it to
the Studios it makes. The module-level functions work on a shared default, for the standalone Scenario Builder
(which has none to hide)."""

from pathlib import Path


class Hidden:
    """The hidden root folders, held by an object (ARC-49): a Studio owns one (Studio.hidden); the platform's own is
    `shared`, which the module functions below use, so a caller that names none behaves as before."""

    def __init__(self, roots=()):
        self._roots = frozenset()
        self.set_roots(roots)

    def set_roots(self, roots):
        self._roots = frozenset(str(Path(r).resolve()) for r in roots)

    def is_hidden(self, root):
        return bool(self._roots) and str(Path(root).resolve()) in self._roots

    def names(self, frameworks):
        """The names of the loaded frameworks (e2e.config.load_frameworks) that are hidden."""
        return sorted(n for n, f in frameworks.items() if self.is_hidden(f.root))


shared = Hidden()


def set_roots(roots):
    shared.set_roots(roots)


def is_hidden(root):
    return shared.is_hidden(root)


def names(frameworks):
    return shared.names(frameworks)
