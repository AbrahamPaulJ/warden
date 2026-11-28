"""Kill switch: one action stops everything, immediately, mid-run.

Triggers (any one):
  * `warden stop` on the command line, or the STOP button on the dashboard: both create .warden/STOP;
  * in GitHub mode, an open issue on the target repo carrying the label `warden-stop` (stop from a phone).

Effect: the running agent task is cancelled with asyncio. Cancellation lands inside whatever is in flight:
an HTTP call to the model or to GitHub is aborted, a test subprocess is killed (whole process tree), and
every tool call that had started but not finished is logged as `tool.cancelled`. Nothing "finishes first".
While STOP exists, `warden watch` starts no new runs. `warden resume` clears it.
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

from .trace import Tracer


def request_stop(stop_file: Path, reason: str, by: str) -> None:
    stop_file.parent.mkdir(parents=True, exist_ok=True)
    stop_file.write_text(
        json.dumps({"reason": reason, "by": by, "at": datetime.now(timezone.utc).isoformat()}),
        encoding="utf-8",
    )


def clear_stop(stop_file: Path) -> bool:
    if stop_file.exists():
        stop_file.unlink()
        return True
    return False


def read_stop(stop_file: Path) -> dict | None:
    if not stop_file.exists():
        return None
    try:
        return json.loads(stop_file.read_text(encoding="utf-8") or "{}")
    except (OSError, json.JSONDecodeError):
        return {"reason": "STOP file present", "by": "unknown"}


POLL_S = 0.01      # STOP file check interval (a stat call; ~100 per second is negligible)


class KillSwitch:
    """Watches for a stop request while one run is in progress and cancels it."""

    def __init__(self, stop_file: Path, tracer: Tracer,
                 remote_check: Callable[[], Awaitable[str | None]] | None = None,
                 remote_every_s: float = 5.0):
        self.stop_file = stop_file
        self.tracer = tracer
        self.remote_check = remote_check
        self.remote_every_s = remote_every_s
        self.in_flight: dict[str, str] = {}      # call id -> tool name
        self.fired: dict | None = None

    def begin(self, call_id: str, tool: str) -> None:
        self.in_flight[call_id] = tool

    def end(self, call_id: str) -> None:
        if self.fired is None:      # after a kill, keep the record so log_cancelled() can report it
            self.in_flight.pop(call_id, None)

    async def guard(self, task: asyncio.Task) -> None:
        """Run alongside `task`; cancel it the moment a stop is requested."""
        last_remote = 0.0
        while not task.done():
            info = read_stop(self.stop_file)
            if info is None and self.remote_check and time.monotonic() - last_remote >= self.remote_every_s:
                last_remote = time.monotonic()
                try:
                    reason = await self.remote_check()
                except Exception as exc:  # a broken remote check must never stop the local switch
                    self.tracer.emit("note", summary=f"remote stop check failed: {exc}")
                    reason = None
                if reason:
                    info = {"reason": reason, "by": "github label warden-stop"}
            if info is not None:
                self.fired = info
                self.tracer.emit("kill.requested", summary=f"STOP by {info.get('by')}: {info.get('reason')}",
                                 pending=dict(self.in_flight))
                task.cancel()
                return
            await asyncio.sleep(POLL_S)

    def log_cancelled(self) -> None:
        for call_id, tool in list(self.in_flight.items()):
            self.tracer.emit("tool.cancelled", summary=f"{tool} cancelled mid-call", call_id=call_id, tool=tool)
        self.in_flight.clear()
