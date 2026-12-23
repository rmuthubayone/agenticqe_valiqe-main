"""
The server's own log (GAP-105): data/logs/server.log, rotated (default 5 MB, 5 files kept), written with the logging
module. What it holds, and what never goes in:

    start and stop                 one line each, with the address and the edition
    requests (INFO)                request id, method, the route pattern (never the real path or query: ids and
                                   tokens can be in them), status, milliseconds, client address, signed-in name
    unhandled errors (ERROR)       the request id, the route and the traceback; the caller is given the same id
                                   ("reference") so a report of a failure finds its lines

No request or response body, header, cookie, token or password is ever written. The level is `server.log_level`
(DEBUG, INFO, WARNING, ERROR). Each line starts with the server's local time and its offset from UTC
(server_zone.py). A console keeps getting errors as before.
"""

import logging
import logging.handlers
import os
from pathlib import Path

from qeip.server_zone import ZonedFormatter

NAME = "valiqe"
FILE = "server.log"
FORMAT = "%(asctime)s %(levelname)s %(message)s"


def setup(logs_dir, level="INFO", max_mb=5, keep=5):
    """Attach the rotating file to the 'valiqe' logger (once per file). Returns the file's path."""
    folder = Path(logs_dir)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / FILE
    log = logging.getLogger(NAME)
    log.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    for handler in log.handlers:
        if getattr(handler, "baseFilename", None) == os.path.abspath(path):
            return path
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=max(1, int(max_mb)) * 1024 * 1024,
                                                   backupCount=max(1, int(keep)), encoding="utf-8", delay=True)
    handler.setFormatter(ZonedFormatter(FORMAT))
    log.addHandler(handler)
    return path


def close():
    """Detach and close the file handlers (tests, shutdown)."""
    log = logging.getLogger(NAME)
    for handler in list(log.handlers):
        log.removeHandler(handler)
        handler.close()
