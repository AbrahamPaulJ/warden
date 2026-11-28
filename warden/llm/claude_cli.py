"""Claude through the Claude Code CLI in headless mode (`claude -p`), for development and for anyone who
has Claude Code but no API key. Claude Code's own tools and MCP servers are switched off: the model only
proposes Warden tool calls as JSON, and Warden's policy layer decides what runs."""
from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from pathlib import Path

from .. import proc
from .base import LLMError, LLMResult, Provider, ToolCall

PROTOCOL = """
## How to call tools
You are driven by a program, not a chat. Reply with ONE JSON object and nothing else:
{"thought": "<one or two sentences: what you learned and what you do next>",
 "tool_calls": [{"name": "<tool name>", "args": {...}}]}
Call at least one tool per reply. Tool results come back in the next message.

## Tools (JSON Schema for args)
"""


def _render(messages: list[dict]) -> str:
    out = []
    for m in messages:
        if m["role"] == "user":
            out.append("### INPUT\n" + m["text"])
        elif m["role"] == "assistant":
            out.append("### YOUR REPLY\n" + json.dumps(
                {"thought": m.get("text", ""), "tool_calls": [{"name": c["name"], "args": c["args"]}
                                                               for c in m.get("tool_calls", [])]}, ensure_ascii=False))
        elif m["role"] == "tool":
            for r in m["results"]:
                out.append(f"### TOOL RESULT {r['name']} ({r['id']})\n{r['result']}")
    out.append("### NEXT\nReply with your next JSON object.")
    return "\n\n".join(out)


def _extract_json(text: str) -> dict | None:
    """First JSON object in the reply (the model sometimes wraps it in a code fence or adds prose)."""
    dec = json.JSONDecoder()
    i = text.find("{")
    while i != -1:
        try:
            v, _ = dec.raw_decode(text, i)
            if isinstance(v, dict):
                return v
        except json.JSONDecodeError:
            pass
        i = text.find("{", i + 1)
    return None


class ClaudeCLIProvider(Provider):
    name = "claude-cli"

    def __init__(self, model: str = "sonnet", timeout_s: float = 180, retries: int = 2):
        self.exe = shutil.which("claude")
        if not self.exe:
            raise LLMError("the `claude` CLI is not on PATH (install Claude Code, or use WARDEN_PROVIDER=gemini)")
        self.model = model
        self.timeout_s = timeout_s
        self.retries = retries
        self.tmp = Path(tempfile.mkdtemp(prefix="warden-claude-"))
        self.n = 0

    async def complete(self, system: str, messages: list[dict], tools: dict[str, dict]) -> LLMResult:
        self.n += 1
        sys_file = self.tmp / "system.txt"
        sys_file.write_text(system + "\n" + PROTOCOL + json.dumps(
            {n: {"description": t["description"], "args": t["parameters"]} for n, t in tools.items()}, indent=1),
            encoding="utf-8")
        cmd = [self.exe, "-p", "--tools", "", "--strict-mcp-config", "--setting-sources", "",
               "--no-session-persistence", "--output-format", "json", "--model", self.model,
               "--system-prompt-file", str(sys_file)]
        last = ""
        for attempt in range(self.retries + 1):
            if attempt:
                await asyncio.sleep(min(2 ** attempt, 10))      # back off before retrying
            cmd[0] = shutil.which("claude") or self.exe       # the CLI can move or vanish during an auto-update
            try:
                r = await proc.run(cmd, cwd=self.tmp, timeout=self.timeout_s, stdin=_render(messages))
            except OSError as exc:
                last = f"could not start the claude CLI: {exc}"
                continue
            if r.timed_out:
                last = "claude CLI timed out"
                continue
            try:
                data = json.loads(r.out[r.out.find("{"):])
            except (json.JSONDecodeError, ValueError):
                last = f"claude CLI returned non-JSON (exit {r.code}): {r.out[:300]}"
                continue
            if data.get("is_error"):
                last = f"claude CLI error: {str(data.get('result'))[:300]}"
                continue
            text = str(data.get("result", ""))
            usage = data.get("usage") or {}
            tin = int(usage.get("input_tokens", 0)) + int(usage.get("cache_read_input_tokens", 0)) \
                + int(usage.get("cache_creation_input_tokens", 0))
            tout = int(usage.get("output_tokens", 0))
            cost = float(data.get("total_cost_usd") or 0.0)
            obj = _extract_json(text)
            if obj is None:
                return LLMResult(text=text, tool_calls=[], tokens_in=tin, tokens_out=tout, cost_usd=cost,
                                 raw={"unparsed": text[:2000]})
            calls = []
            for i, c in enumerate(obj.get("tool_calls") or []):
                if isinstance(c, dict) and c.get("name"):
                    args = c.get("args") if isinstance(c.get("args"), dict) else {}
                    calls.append(ToolCall(id=f"c{self.n}-{i}", name=str(c["name"]), args=args))
            return LLMResult(text=str(obj.get("thought", "")), tool_calls=calls, tokens_in=tin,
                             tokens_out=tout, cost_usd=cost, raw=None)
        raise LLMError(f"claude CLI failed after {self.retries + 1} attempts: {last}")

    async def close(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)
