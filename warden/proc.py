"""Subprocesses that die with the run: a timeout or a kill-switch cancel kills the whole process tree."""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ProcResult:
    code: int
    out: str
    timed_out: bool = False


class _WinJob:
    """Windows Job Object holding a subprocess and everything it starts. TerminateJobObject kills the whole
    tree in one call (no taskkill process to spawn), and KILL_ON_JOB_CLOSE means nothing outlives the run."""

    def __init__(self, proc: asyncio.subprocess.Process):
        import ctypes
        from ctypes import wintypes

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", ctypes.c_uint64 * 6),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k32.CreateJobObjectW.restype = wintypes.HANDLE
        self.k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        self.k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
        self.k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        self.job = self.k32.CreateJobObjectW(None, None)
        if not self.job:
            raise OSError("CreateJobObject failed")
        info = EXTENDED()
        info.BasicLimitInformation.LimitFlags = 0x2000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        self.k32.SetInformationJobObject(self.job, 9, ctypes.byref(info), ctypes.sizeof(info))
        popen = proc._transport.get_extra_info("subprocess")   # type: ignore[attr-defined]
        if not self.k32.AssignProcessToJobObject(self.job, int(popen._handle)):
            self.close()
            raise OSError("AssignProcessToJobObject failed")

    def kill(self) -> None:
        if self.job:
            self.k32.TerminateJobObject(self.job, 1)

    def close(self) -> None:
        if self.job:
            self.k32.CloseHandle(self.job)
            self.job = None


def _kill_tree(proc: asyncio.subprocess.Process, job: "_WinJob | None" = None) -> None:
    if job is not None and job.job:
        job.kill()                  # whole tree, one syscall; no taskkill needed
        return
    if proc.returncode is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass


async def run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None, timeout: float = 120,
              stdin: str | None = None, max_out: int = 200_000) -> ProcResult:
    kwargs: dict = {}
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    else:
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=str(cwd), env=env,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **kwargs)
    job = None
    if sys.platform == "win32":
        try:
            job = _WinJob(proc)
        except Exception:     # fall back to taskkill /T
            job = None
    try:
        out, _ = await asyncio.wait_for(
            proc.communicate(stdin.encode("utf-8") if stdin is not None else None), timeout)
    except asyncio.TimeoutError:
        _kill_tree(proc, job)
        await proc.wait()
        return ProcResult(-1, f"[timed out after {timeout:.0f}s; process tree killed]", timed_out=True)
    except asyncio.CancelledError:
        _kill_tree(proc, job)  # kill switch: the test run (or model CLI) dies now, it does not finish
        try:                   # reap it (already dead after the job kill; capped so a stop is never held up)
            await asyncio.wait_for(proc.wait(), 0.5)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass
        raise
    finally:
        if job is not None:
            job.close()        # KILL_ON_JOB_CLOSE: anything the run left behind dies with it
    text = out.decode("utf-8", "replace")
    if len(text) > max_out:
        text = text[:max_out // 2] + "\n…[output truncated]…\n" + text[-max_out // 2:]
    return ProcResult(proc.returncode or 0, text)


def clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for code we run (tests): only what a Python test run needs, no credentials at all."""
    keep = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE",
            "LANG", "LC_ALL", "PATHEXT", "COMSPEC", "PYTHONIOENCODING", "VIRTUAL_ENV")
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(extra or {})
    return env
