"""Tests keep the legacy in-tree layout unless a test names a home: no test may write to the operating system default
home (DEC-41). The variable is inherited by the processes the tests start."""
import os

os.environ.setdefault("QEIP_LAYOUT", "in-tree")
os.environ.setdefault("VALIQE_TESTING", "1")

from . import selfheal_fixture  # noqa: E402  (SELFHEAL_REPO for the tests: a real checkout, else a marker fixture)

selfheal_fixture.ensure()

from . import temporary_learning  # noqa: E402

temporary_learning.guard()         # no test run writes the repository's agent/learning/fixes.jsonl
