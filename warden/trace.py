"""Audit trail: one JSONL file per run, flushed line by line so the dashboard can tail it live.

Every record has: seq, ts (UTC ISO), t (seconds since run start), run, kind, and kind-specific data.
Kinds: run.start, event, llm.request, llm.response, llm.error, tool.call, policy.allow, policy.deny,
tool.result, tool.cancelled, scan.findings, budget.exceeded, kill.requested, run.end, note.
The full model input/output is recorded, so `warden replay` can re-run a run without calling a model.

Tamper evidence: every record carries `prev`, the SHA-256 of the previous line as written (the first record's
`prev` is the SHA-256 of the run id). Editing, inserting or deleting any line breaks the chain from that point;
`warden verify` checks it. Every comment, review and PR Warden posts quotes the chain head at that moment, so a
copy of the head also lives on the forge, outside this machine.
"""
from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .secrets import SecretBook

COLORS = {
    "run.start": "\033[1;36m", "run.end": "\033[1;36m", "event": "\033[36m",
    "llm.response": "\033[35m", "tool.call": "\033[33m", "tool.result": "\033[32m",
    "policy.deny": "\033[1;31m", "tool.cancelled": "\033[1;31m", "kill.requested": "\033[1;31m",
    "budget.exceeded": "\033[1;31m", "scan.findings": "\033[1;33m", "llm.error": "\033[31m",
}
RESET = "\033[0m"


def new_run_id(prefix: str) -> str:
    return f"{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{prefix}"


class Tracer:
    def __init__(self, traces_dir: Path, run_id: str, secrets: SecretBook, echo: bool = True):
        traces_dir.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.path = traces_dir / f"{run_id}.jsonl"
        self.secrets = secrets
        self.echo = echo
        self.seq = 0
        self.t0 = time.monotonic()
        self.cost_usd = 0.0
        self.tokens_in = 0
        self.tokens_out = 0
        self.head = _sha(run_id)        # hash of the last line written (genesis: hash of the run id)
        self._lock = threading.Lock()
        self._fh = self.path.open("a", encoding="utf-8")
        (traces_dir / "LATEST").write_text(run_id, encoding="utf-8")

    def emit(self, kind: str, **data: Any) -> dict:
        with self._lock:
            self.seq += 1
            rec = {
                "seq": self.seq,
                "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "t": round(time.monotonic() - self.t0, 3),
                "run": self.run_id,
                "kind": kind,
                **data,
                "cost_usd": round(self.cost_usd, 6),
                "prev": self.head,
            }
            line = self.secrets.redact_real(json.dumps(rec, ensure_ascii=False, default=str))
            self.head = _sha(line)
            self._fh.write(line + "\n")
            self._fh.flush()
        if self.echo:
            self._print(kind, data)
        return rec

    def add_usage(self, tokens_in: int, tokens_out: int, cost: float) -> None:
        self.tokens_in += tokens_in
        self.tokens_out += tokens_out
        self.cost_usd += cost

    def close(self) -> None:
        with self._lock:
            if not self._fh.closed:
                self._fh.close()

    # -- terminal live view -------------------------------------------------------------------
    def _print(self, kind: str, data: dict) -> None:
        summary = data.get("summary") or _one_line(kind, data)
        color = COLORS.get(kind, "")
        stamp = f"{time.monotonic() - self.t0:6.1f}s"
        text = self.secrets.redact_real(f"{color}{stamp} {kind:<15}{RESET} {summary}")
        try:
            print(text, flush=True)
        except UnicodeEncodeError:
            print(text.encode(sys.stdout.encoding or "ascii", "replace").decode(sys.stdout.encoding or "ascii"), flush=True)


def _one_line(kind: str, data: dict) -> str:
    if kind == "tool.call":
        args = json.dumps(data.get("args", {}), ensure_ascii=False)
        return f"{data.get('tool')}({args[:140]}{'…' if len(args) > 140 else ''})"
    if kind == "tool.result":
        res = str(data.get("result", ""))
        return f"{data.get('tool')} -> {res[:160].replace(chr(10), ' ')}{'…' if len(res) > 160 else ''}"
    if kind == "policy.deny":
        return f"BLOCKED {data.get('tool')}: {data.get('reason')}"
    if kind == "llm.response":
        txt = (data.get("text") or "").strip().replace("\n", " ")
        calls = ", ".join(c.get("name", "?") for c in data.get("tool_calls", []))
        return f"{txt[:120]}{' …' if len(txt) > 120 else ''} [{calls}]"
    keep = {k: v for k, v in data.items() if k not in ("messages", "system", "tools", "raw")}
    s = json.dumps(keep, ensure_ascii=False, default=str)
    return s[:200] + ("…" if len(s) > 200 else "")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def verify_trace(path: Path) -> tuple[bool, str]:
    """Check the hash chain. Returns (ok, message)."""
    lines = [ln.rstrip("\r") for ln in path.read_text(encoding="utf-8").split("\n") if ln.strip()]
    if not lines:
        return False, "empty trace"
    first = json.loads(lines[0])
    if "prev" not in first:
        return False, "trace has no hash chain (written before chaining was added)"
    expect = _sha(first.get("run", ""))
    for i, line in enumerate(lines, 1):
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            return False, f"line {i}: not valid JSON"
        if rec.get("prev") != expect:
            return False, (f"line {i} (seq {rec.get('seq')}, {rec.get('kind')}): chain broken; this line or the "
                           "one before it was changed, added or removed")
        if rec.get("seq") != i:
            return False, f"line {i}: seq {rec.get('seq')} out of order"
        expect = _sha(line)
    return True, f"{len(lines)} records, chain intact, head {expect}"


def find_head(path: Path, head_prefix: str) -> int | None:
    """Return the seq whose line hashes to a head starting with `head_prefix` (as quoted in a post), or None."""
    lines = [ln.rstrip("\r") for ln in path.read_text(encoding="utf-8").split("\n") if ln.strip()]
    for i, line in enumerate(lines, 1):
        if _sha(line).startswith(head_prefix):
            return i
    return None


def read_trace(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out
