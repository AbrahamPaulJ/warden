"""Replay: feed the model responses recorded in a trace back in, in order. Used by `warden replay` (rebuild a
run from its audit trail) and by judges without an API key. Tools, policy and the forge still run for real,
so a replay shows that the same decisions produce the same actions."""
from __future__ import annotations

from pathlib import Path

from ..trace import read_trace
from .base import LLMError, LLMResult, Provider, ToolCall


class ReplayProvider(Provider):
    name = "replay"

    def __init__(self, trace_path: Path):
        recs = read_trace(trace_path)
        start = next((r for r in recs if r["kind"] == "run.start"), {})
        self.model = f"replay of {start.get('provider', '?')}:{start.get('model', '?')} ({trace_path.name})"
        self.responses = [r for r in recs if r["kind"] == "llm.response"]
        self.i = 0

    async def complete(self, system: str, messages: list[dict], tools: dict[str, dict]) -> LLMResult:
        if self.i >= len(self.responses):
            raise LLMError("replay exhausted: the recorded run had no more model responses")
        r = self.responses[self.i]
        self.i += 1
        calls = [ToolCall(id=c.get("id", f"r{self.i}-{j}"), name=c["name"], args=c.get("args") or {})
                 for j, c in enumerate(r.get("tool_calls", []))]
        return LLMResult(text=r.get("text", ""), tool_calls=calls, raw=r.get("raw"))
