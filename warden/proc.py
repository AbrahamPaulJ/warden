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


def _kill_tree(proc: asyncio.subprocess.Process) -> None:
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
    try:
        out, _ = await asyncio.wait_for(
            proc.communicate(stdin.encode("utf-8") if stdin is not None else None), timeout)
    except asyncio.TimeoutError:
        _kill_tree(proc)
        await proc.wait()
        return ProcResult(-1, f"[timed out after {timeout:.0f}s; process tree killed]", timed_out=True)
    except asyncio.CancelledError:
        _kill_tree(proc)      # kill switch: the test run (or model CLI) dies now, it does not finish
        raise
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
