"""The server's own time zone (DEC-22, GAP-109): times in VALIQE follow the clock of the machine it runs on (local
time, not UTC), and every place that shows or writes such a time says which zone that is. The zone is read from
the host each time (a change of the machine's zone, or of summer time, is followed), never written into code.

    zone()      {"name": "IST", "offset": "+05:30", "label": "IST (UTC+05:30)"}: sent once in /api/session; every
                screen reads it from there
    stamp(ts)   "2026-11-27 09:30:00+05:30": the form of a timestamp VALIQE writes in its own logs
    ZonedFormatter   the logging formatter that writes stamp() (qeip/server_log.py)
"""

import logging
import time


def _offset(local):
    seconds = int(getattr(local, "tm_gmtoff", None) or 0)
    sign = "+" if seconds >= 0 else "-"
    seconds = abs(seconds)
    return f"{sign}{seconds // 3600:02d}:{seconds % 3600 // 60:02d}"


def zone(ts=None):
    """The host's zone at ts (now): its name as the host gives it, and its offset from UTC."""
    local = time.localtime(ts)
    offset = _offset(local)
    name = getattr(local, "tm_zone", None) or time.tzname[1 if local.tm_isdst > 0 else 0]
    return {"name": name, "offset": offset, "label": f"{name} (UTC{offset})"}


def stamp(ts=None):
    """Local time with its offset, to the second: 2026-11-27 09:30:00+05:30."""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) + _offset(time.localtime(ts))


class ZonedFormatter(logging.Formatter):
    """asctime is the server's local time with its offset (the logging module's own is local time without one)."""

    def formatTime(self, record, datefmt=None):
        return stamp(record.created) + f",{int(record.msecs):03d}"
