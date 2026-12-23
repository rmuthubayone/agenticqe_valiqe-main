"""
Parity: the scan files here compared with the copy they were taken from
(a developer check; selfheal never needs the source at run time).

Usage:
    python -m selfheal.scan.parity <folder holding the source scan files>
    exit 0: every file the same; 1: a file differs or is missing
"""

import argparse
import hashlib
import sys
from pathlib import Path

from selfheal.scan import SCAN_DIR, SCAN_FILES

COPIED = SCAN_FILES + ("LICENSE", "NOTICE", "playwright-aria.version.json")


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def differences(source_dir):
    """[file name, ...] of the copies that differ from (or are missing in) source_dir."""

    found = []
    for name in COPIED:
        source, copy = Path(source_dir) / name, SCAN_DIR / name
        if not source.exists() or not copy.exists() or digest(source) != digest(copy):
            found.append(name)
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compare the scan files with their source copy.")
    parser.add_argument("source_dir", type=Path)
    args = parser.parse_args(argv)
    found = differences(args.source_dir)
    for name in found:
        print(f"DIFFERS: {name}")
    print("the scan files are the same as their source" if not found else f"{len(found)} file(s) differ")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
