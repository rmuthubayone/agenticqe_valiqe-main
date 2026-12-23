"""python -m qeip <command>: today only "worker" (qeip/worker.py); the portal starts with run_platform.py."""

import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "worker":
        from qeip import worker
        return worker.main(argv[1:])
    sys.exit("usage: python -m qeip worker [--data DIR] [--id NAME] [--lease SECONDS] [--once]\n"
             "(the portal itself starts with run_platform.py)")


if __name__ == "__main__":
    sys.exit(main())
