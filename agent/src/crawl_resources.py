"""Worker count and machine load: how many pages the crawler opens at once."""

import os
import sys
from pathlib import Path


# ------------------------------------------------------------
# Auto-scaled workers (config "workers": "auto", or "auto_workers": true)
# ------------------------------------------------------------
#
# Pages start only while the machine has room: free memory for one more
# browser (AUTO_WORKER_MEMORY_MB, above AUTO_RESERVE_MB) and CPU below
# AUTO_CPU_BUSY percent. Running pages are never stopped; at least one
# page always runs. "workers" is the most at once (auto: CPUs - 1, at most
# AUTO_MAX_WORKERS).

AUTO_WORKER_MEMORY_MB = 700
AUTO_RESERVE_MB = 1500
AUTO_CPU_BUSY = 85
AUTO_CHECK_S = 5
AUTO_MAX_WORKERS = 8


def parse_workers(value):
    """(most pages at once, auto-scaled?) from a config / --workers value (a number or "auto")."""

    if isinstance(value, str) and value.strip().lower() == "auto":
        return max(1, min(AUTO_MAX_WORKERS, (os.cpu_count() or 2) - 1)), True
    return max(1, int(value or 1)), False


def auto_workers(config):
    return bool(config.get("auto_workers")) or parse_workers(config.get("workers") or 1)[1]


def free_memory_mb():
    """Free physical memory in MB, or None when it cannot be read."""

    if sys.platform == "win32":
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                        ("available", ctypes.c_ulonglong), ("page_total", ctypes.c_ulonglong),
                        ("page_available", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong),
                        ("virtual_available", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]

        status = MemoryStatus()
        status.length = ctypes.sizeof(MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.available // (1024 * 1024)
        return None
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError):
        pass
    return None


class CpuLoad:
    """Busy CPU percent since the last reading (Windows: system times; elsewhere the load average), or None."""

    def __init__(self):
        self.last = self._times()

    @staticmethod
    def _times():
        if sys.platform != "win32":
            return None
        import ctypes
        idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return idle.value, kernel.value + user.value   # kernel time includes idle time

    def percent(self):
        if sys.platform != "win32":
            try:
                return 100.0 * os.getloadavg()[0] / (os.cpu_count() or 1)
            except (AttributeError, OSError):
                return None
        now = self._times()
        if now is None or self.last is None:
            return None
        idle, total = now[0] - self.last[0], now[1] - self.last[1]
        self.last = now
        return None if total <= 0 else 100.0 * (1 - idle / total)


def room_for(running, workers, free_mb, cpu_percent):
    """How many pages may run at once now (auto-scaled workers)."""

    if running >= workers:
        return workers
    extra = workers - running
    if free_mb is not None:
        extra = min(extra, max(0, (free_mb - AUTO_RESERVE_MB) // AUTO_WORKER_MEMORY_MB))
    if cpu_percent is not None and cpu_percent >= AUTO_CPU_BUSY:
        extra = 0
    return max(1, running + extra)
