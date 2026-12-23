"""Stopping a process and everything it started, and reading when a process began (BUG-129, DEC-15).

One copy for the build helper, the job runner and the scenario runner. Standard library only: the portal loads
this file by its path (it does not put agent/src on sys.path).

    new_group_kwargs()         Popen arguments that give a process its own group (use for every process killed later)
    kill_tree(process)         a Popen: its tree is ended and the process reaped
    kill_pid(pid)              a process id only (a job found again after a restart)
    process_started(pid)       when the process began (epoch seconds), or None

Linux/macOS: SIGTERM to the process group, a short wait, SIGKILL to what is left (a browser or node that ignores
TERM). Windows: taskkill /T (polite), a short wait, then taskkill /T /F.
"""
import os
import subprocess
import time

KILL_GRACE_SECONDS = 3.0        # how long a tree gets to end on the polite signal before it is killed
REAP_SECONDS = 30


def _is_windows():
    return os.name == "nt"


# ---------------------------------------------------------------- Windows process calls (ctypes)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
_EPOCH_DELTA_100NS = 116444736000000000     # 1601-01-01 to 1970-01-01 in 100 ns steps


def _open_process(pid):
    import ctypes
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
    return kernel, handle


def _windows_started(pid):
    """Start time through GetProcessTimes: no child process is spawned."""
    import ctypes
    from ctypes import wintypes
    kernel, handle = _open_process(pid)
    if not handle:
        return None
    try:
        created, ended, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        kernel.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended),
                                      ctypes.byref(kernel_time), ctypes.byref(user_time)):
            return None
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
        return (ticks - _EPOCH_DELTA_100NS) / 1e7
    finally:
        kernel.CloseHandle(handle)


def _windows_started_powershell(pid):
    """The fallback when ctypes cannot read it (a restricted host): one PowerShell call."""
    out = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         f"$p = Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue; "
         "if ($p) { [DateTimeOffset]::new($p.StartTime).ToUnixTimeMilliseconds() }"],
        capture_output=True, text=True, timeout=20, check=False).stdout.strip()
    return int(out) / 1000.0 if out.isdigit() else None


def process_started(pid):
    """When the process with this id started (epoch seconds), or None: no such process, or not known here."""
    if not pid:
        return None
    try:
        if _is_windows():
            try:
                return _windows_started(pid)
            except (OSError, AttributeError, ValueError, ImportError):
                return _windows_started_powershell(pid)
        with open(f"/proc/{int(pid)}/stat", encoding="utf-8") as f:
            ticks = int(f.read().rsplit(")", 1)[1].split()[19])
        with open("/proc/stat", encoding="utf-8") as f:
            boot = next(int(line.split()[1]) for line in f if line.startswith("btime"))
        return boot + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, StopIteration, subprocess.SubprocessError):
        return None


def _windows_alive(pid, denied_is_alive=False):
    try:
        import ctypes
        kernel, handle = _open_process(pid)
        if not handle:
            return denied_is_alive and ctypes.GetLastError() == 5         # access denied: it runs, as someone else
        try:
            code = ctypes.c_ulong()
            kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    except (OSError, AttributeError, ImportError):
        out = subprocess.run(["tasklist", "/FI", f"PID eq {int(pid)}", "/NH"], capture_output=True, text=True,
                             check=False).stdout
        return str(int(pid)) in out.split()


def process_alive(pid):
    """True while the process runs, asked without signalling it (os.kill ends a process on Windows); a process of
    another user (access denied) runs. The one liveness check (the scenario run and row locks use it too)."""
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if _is_windows():
        return _windows_alive(pid, denied_is_alive=True)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _taskkill(pid, force):
    args = ["taskkill", "/T"] + (["/F"] if force else []) + ["/PID", str(int(pid))]
    return subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False).returncode


# ---------------------------------------------------------------- stopping

def _wait_until(done, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if done():
            return True
        time.sleep(0.1)
    return done()


def _kill_windows(pid, process, grace):
    if _taskkill(pid, force=False) == 0:        # a headless process refuses the polite request: no wait then
        _wait_until(lambda: not _windows_alive(pid), grace)
    if process is not None:
        try:
            process.wait(timeout=0.01)
            return
        except subprocess.TimeoutExpired:
            pass
    elif not _windows_alive(pid):
        return
    _taskkill(pid, force=True)


def _kill_one(pid, process, grace):
    import signal

    def gone():
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    if process is not None:
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
    else:
        _wait_until(gone, grace)
    if process is not None and process.poll() is not None:
        return
    if not gone():
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _kill_posix(pid, process, grace):
    import signal
    try:
        group = os.getpgid(pid)
        if group == os.getpgrp():            # the caller's own group (a process started without one of its own):
            _kill_one(pid, process, grace)   # signal that process only, never the group the caller is in
            return
        os.killpg(group, signal.SIGTERM)
    except OSError:
        if process is not None:
            process.kill()
        return

    def group_gone():
        try:
            os.killpg(group, 0)
        except OSError:
            return True
        return False

    if process is not None:
        try:
            process.wait(timeout=grace)         # reaps the leader, so the group check below can see it end
        except subprocess.TimeoutExpired:
            pass
        _wait_until(group_gone, 0.5)
    else:
        _wait_until(group_gone, grace)
    if not group_gone():
        try:
            os.killpg(group, signal.SIGKILL)
        except OSError:
            pass


def new_group_kwargs():
    """Popen arguments that put the process in a group (POSIX: a session) of its own, so kill_pid / kill_tree end it
    and what it starts together without touching the caller's group."""
    if _is_windows():
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def kill_pid(pid, process=None, grace=None):
    """End the process `pid` and everything it started: polite first, then forced after `grace` seconds."""
    grace = KILL_GRACE_SECONDS if grace is None else grace
    if _is_windows():
        _kill_windows(pid, process, grace)
    else:
        _kill_posix(pid, process, grace)


def kill_tree(process, grace=None):
    """End a Popen's process tree and reap it."""
    kill_pid(process.pid, process, grace)
    try:
        process.wait(timeout=REAP_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
