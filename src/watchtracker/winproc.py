"""Small process helpers: process liveness with PID-reuse protection,
single-instance file locks, and resource usage of the current process.

Windows: Win32 via ctypes. POSIX (Linux / Android under Chaquopy): /proc,
fcntl.flock and os.waitpid; the Windows code is unchanged."""

from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass

IS_WINDOWS = sys.platform == "win32"
if IS_WINDOWS:
    from ctypes import wintypes

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
ERROR_ACCESS_DENIED = 5
EPOCH_AS_FILETIME = 116444736000000000

if IS_WINDOWS:
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    _k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _k32.GetCurrentProcess.restype = wintypes.HANDLE


def _ft_to_int(ft) -> int:
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


@dataclass
class ProcInfo:
    alive: bool
    create_ms: int | None = None
    image: str | None = None


# -- POSIX (Linux / Android) ------------------------------------------------
# /proc is read through _PROC so tests can point it at a fake tree.
_PROC = "/proc"


def _clk_tck() -> int:
    try:
        return int(os.sysconf("SC_CLK_TCK")) or 100
    except (AttributeError, ValueError, OSError):
        return 100


def _boot_time_s() -> float | None:
    """Wall-clock time of the boot, in seconds: btime of /proc/stat, else derived
    from CLOCK_BOOTTIME (Android may hide /proc/stat from apps)."""
    try:
        with open(f"{_PROC}/stat", "rb") as fh:
            for line in fh:
                if line.startswith(b"btime "):
                    return float(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    try:
        import time
        return time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError):
        return None


def _read_proc_stat(pid: int) -> list[str] | None:
    """Fields of /proc/<pid>/stat after the command name: index 0 is field 3 (state),
    so field N is index N-3. None when the process is gone or unreadable."""
    try:
        with open(f"{_PROC}/{pid}/stat", "rb") as fh:
            raw = fh.read().decode("utf-8", "replace")
    except OSError:
        return None
    rp = raw.rfind(")")                 # the command name may contain spaces and parentheses
    if rp < 0:
        return None
    fields = raw[rp + 2:].split()
    return fields if len(fields) >= 20 else None


def _posix_process_info(pid: int) -> ProcInfo:
    fields = _read_proc_stat(pid)
    if fields is None:
        try:
            os.kill(pid, 0)             # exists but /proc/<pid> hidden (other uid / no /proc): liveness only
            return ProcInfo(True)
        except PermissionError:
            return ProcInfo(True)
        except OSError:
            return ProcInfo(False)
    if fields[0] in ("Z", "X", "x"):    # zombie / dead: no longer running
        return ProcInfo(False)
    create_ms = None
    boot = _boot_time_s()
    if boot is not None:
        try:
            create_ms = int((boot + int(fields[19]) / _clk_tck()) * 1000)
        except (ValueError, IndexError):
            pass
    return ProcInfo(True, create_ms, None)     # no image check: the player may be the app process itself


def process_info(pid: int) -> ProcInfo:
    if not pid or pid <= 0:
        return ProcInfo(False)
    if not IS_WINDOWS:
        return _posix_process_info(pid)
    h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        err = ctypes.get_last_error()
        # Access denied means it exists but belongs to someone else.
        return ProcInfo(err == ERROR_ACCESS_DENIED)
    try:
        code = wintypes.DWORD()
        if not _k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != STILL_ACTIVE:
            return ProcInfo(False)
        c, e, k, u = (wintypes.FILETIME() for _ in range(4))
        create_ms = None
        if _k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
            create_ms = (_ft_to_int(c) - EPOCH_AS_FILETIME) // 10000
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        image = buf.value if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else None
        return ProcInfo(True, create_ms, image)
    finally:
        _k32.CloseHandle(h)


def mpv_instance_alive(pid: int | None, started_at_ms: int | None) -> bool:
    """True if `pid` is still the mpv process that started the instance.

    A recycled PID belongs to a process created after the instance started,
    or to a different executable; both count as dead."""
    if not pid:
        return False
    info = process_info(int(pid))
    if not info.alive:
        return False
    if info.create_ms is not None and started_at_ms is not None and info.create_ms > started_at_ms + 5000:
        return False
    if info.image and not os.path.basename(info.image).lower().startswith("mpv"):
        return False
    return True


def native_instance_alive(pid: int | None, started_at_ms: int | None) -> bool:
    """`mpv_instance_alive` for a tracker that runs inside another program (the website's YouTube frame on a
    computer): the same process, whatever its executable."""
    if not pid:
        return False
    info = process_info(int(pid))
    if not info.alive:
        return False
    return not (info.create_ms is not None and started_at_ms is not None and info.create_ms > started_at_ms + 5000)


def pid_alive(pid: int | None) -> bool:
    return bool(pid) and process_info(int(pid)).alive


class FileLock:
    """Non-blocking exclusive lock on a file; released automatically if the
    process dies, so a crash never leaves a stale lock behind."""

    def __init__(self, path):
        self.path = path
        self._fh = None

    def acquire(self) -> bool:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fh = open(self.path, "a+b")
        try:
            if IS_WINDOWS:
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self._fh = fh
        return True

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            if IS_WINDOWS:
                import msvcrt
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self._fh.close()
        self._fh = None

    def held_elsewhere(self) -> bool:
        if self._fh is not None:
            return False
        if self.acquire():
            self.release()
            return False
        return True


UNKNOWN_EXIT = -1


class ProcessWatch:
    """A process started by someone else (e.g. mpv started by the MovieBox
    bridge), watched like a Popen: poll() is None while it runs, then its exit
    code. The handle is opened at once and kept, so the pid cannot be reused
    under us."""

    SYNCHRONIZE = 0x00100000

    def __init__(self, pid: int):
        self.pid = pid
        self._h = None
        self._code = None
        self._start_ms = None
        if IS_WINDOWS and pid:
            self._h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | self.SYNCHRONIZE, False, pid) or None
        if not IS_WINDOWS and pid:
            self._start_ms = process_info(pid).create_ms     # pid-reuse guard: there is no handle to keep
        if self._h is None and not pid_alive(pid):
            # Already gone before it could be watched. Its exit code is lost - and 0 ("closed by the viewer") would be a
            # guess: a stream that fails at once ends mpv before its pid gets here.
            self._code = UNKNOWN_EXIT if IS_WINDOWS else 0

    def _poll_posix(self) -> int | None:
        try:                            # our own child: reap it for the real exit code
            done, status = os.waitpid(self.pid, os.WNOHANG)
            if done:
                self._code = os.waitstatus_to_exitcode(status)
                return self._code
            return None
        except ChildProcessError:       # not our child: /proc / signal-0 liveness only
            pass
        info = process_info(self.pid)
        if info.alive and not (self._start_ms is not None and info.create_ms is not None
                               and info.create_ms != self._start_ms):
            return None
        self._code = 0
        return self._code

    def poll(self) -> int | None:
        if self._code is not None:
            return self._code
        if not IS_WINDOWS:
            return self._poll_posix()
        if self._h is None:             # no access: liveness only
            if pid_alive(self.pid):
                return None
            self._code = UNKNOWN_EXIT
            return self._code
        code = wintypes.DWORD()
        if _k32.GetExitCodeProcess(self._h, ctypes.byref(code)) and code.value == STILL_ACTIVE:
            return None
        self._code = int(code.value)
        _k32.CloseHandle(self._h)
        self._h = None
        return self._code

    def __del__(self):
        if self._h is not None and IS_WINDOWS:
            _k32.CloseHandle(self._h)


if IS_WINDOWS:
    class _PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]


def process_usage(pid: int) -> dict:
    """CPU seconds and memory of another process (for measurements)."""
    if not IS_WINDOWS:
        return _posix_usage(pid)
    h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return {"cpu_seconds": None, "working_set_mb": None, "peak_working_set_mb": None}
    try:
        return _usage(h)
    finally:
        _k32.CloseHandle(h)


def self_usage() -> dict:
    """CPU seconds and memory of the current process."""
    if not IS_WINDOWS:
        return _posix_usage(os.getpid())
    return _usage(_k32.GetCurrentProcess())


def _posix_usage(pid: int) -> dict:
    out = {"cpu_seconds": None, "working_set_mb": None, "peak_working_set_mb": None}
    fields = _read_proc_stat(pid)
    if fields is not None:
        try:
            out["cpu_seconds"] = (int(fields[11]) + int(fields[12])) / _clk_tck()      # utime + stime
        except (ValueError, IndexError):
            pass
    try:
        with open(f"{_PROC}/{pid}/status", "rb") as fh:
            for line in fh.read().decode("utf-8", "replace").splitlines():
                if line.startswith("VmRSS:"):
                    out["working_set_mb"] = int(line.split()[1]) / 1024
                elif line.startswith("VmHWM:"):
                    out["peak_working_set_mb"] = int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    return out


def _usage(h) -> dict:
    out = {"cpu_seconds": None, "working_set_mb": None, "peak_working_set_mb": None}
    c, e, k, u = (wintypes.FILETIME() for _ in range(4))
    if _k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
        out["cpu_seconds"] = (_ft_to_int(k) + _ft_to_int(u)) / 1e7
    try:
        psapi = ctypes.WinDLL("psapi")
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
        pmc = _PMC()
        pmc.cb = ctypes.sizeof(_PMC)
        if psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            out["working_set_mb"] = pmc.WorkingSetSize / 1048576
            out["peak_working_set_mb"] = pmc.PeakWorkingSetSize / 1048576
    except OSError:
        pass
    return out
