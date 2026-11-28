"""Any OpenAI-compatible chat-completions endpoint (standard function calling).

One provider covers OpenAI, OpenRouter, Groq, DeepSeek, Together, Gemini's OpenAI endpoint, and local servers such
as Ollama, LM Studio or vLLM. Set OPENAI_BASE_URL, OPENAI_MODEL and (unless the server is local) OPENAI_API_KEY.
"""
from __future__ import annotations

import asyncio
import json
import os
import random

import httpx

from .base import LLMError, LLMResult, Provider, ToolCall

DEFAULT_BASE = "https://api.openai.com/v1"


def _price(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _text(content) -> str:
    """`content` is a string on most servers, a list of parts on some."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


class OpenAICompatProvider(Provider):
    name = "openai"

    def __init__(self, base_url: str, model: str, api_key: str = "", timeout_s: float = 120, retries: int = 3):
        if not model:
            raise LLMError("OPENAI_MODEL is not set (e.g. gpt-5-mini, or openrouter/auto, or llama3.1 for Ollama)")
        base = (base_url or DEFAULT_BASE).rstrip("/")
        local = base.startswith(("http://localhost", "http://127.0.0.1", "http://[::1]"))
        if not api_key and not local:
            raise LLMError(f"OPENAI_API_KEY is not set for {base} (only a local server can run without a key)")
        self.url = base + "/chat/completions"
        self.model = model
        self.retries = retries
        self.tool_choice = os.environ.get("OPENAI_TOOL_CHOICE", "required")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=15), headers=headers)
        # USD per 1M tokens, used to report spend and enforce the per-run cap. The defaults are deliberately on the
        # high side for a small model so the cap errs early; set them to your model's prices (0 for a local model).
        # If the server reports the real cost (OpenRouter does: usage.cost), that is used instead.
        self.price_in = _price("OPENAI_PRICE_IN_PER_M", 1.0)
        self.price_out = _price("OPENAI_PRICE_OUT_PER_M", 4.0)

    @staticmethod
    def _messages(system: str, messages: list[dict]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant":
                msg: dict = {"role": "assistant", "content": m.get("text") or None}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                          "function": {"name": c["name"], "arguments": json.dumps(c["args"])}}
                                         for c in m["tool_calls"]]
                out.append(msg)
            elif m["role"] == "tool":
                for r in m["results"]:
                    res = r["result"]
                    out.append({"role": "tool", "tool_call_id": r["id"],
                                "content": res if isinstance(res, str) else json.dumps(res, default=str)})
        return out

    def _body(self, system: str, messages: list[dict], tools: dict[str, dict]) -> dict:
        body = {
            "model": self.model,
            "messages": self._messages(system, messages),
            "tools": [{"type": "function", "function": {"name": n, "description": t["description"],
                                                         "parameters": t["parameters"]}} for n, t in tools.items()],
            "temperature": 0.2,
        }
        if self.tool_choice and self.tool_choice != "none":
            body["tool_choice"] = self.tool_choice
        return body

    async def complete(self, system: str, messages: list[dict], tools: dict[str, dict]) -> LLMResult:
        last = ""
        for attempt in range(self.retries + 1):
            body = self._body(system, messages, tools)
            try:
                r = await self.client.post(self.url, json=body)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last = f"{type(exc).__name__}: {exc}"
            else:
                if r.status_code == 200:
                    return self._parse(r.json())
                last = f"HTTP {r.status_code}: {r.text[:300]}"
                if r.status_code == 400 and self.tool_choice == "required" and "tool_choice" in r.text:
                    self.tool_choice = "auto"         # some servers only accept "auto"; the loop nudges instead
                    continue
                if r.status_code not in (408, 409, 429, 500, 502, 503, 504):
                    raise LLMError(last)
            if attempt < self.retries:
                await asyncio.sleep(min(30, 2 ** attempt * 2) + random.random())
        raise LLMError(f"model call to {self.url} failed after {self.retries + 1} attempts: {last}")

    def _parse(self, data: dict) -> LLMResult:
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"model returned no choices: {str(data.get('error', data))[:300]}")
        msg = choices[0].get("message") or {}
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                args = raw_args if isinstance(raw_args, dict) else json.loads(raw_args)
            except json.JSONDecodeError:
                args = {}                      # the tool then rejects the call and tells the model why
            if not isinstance(args, dict):
                args = {}
            calls.append(ToolCall(id=tc.get("id") or f"local-{i}", name=fn.get("name", ""), args=args))
        usage = data.get("usage") or {}
        tin = int(usage.get("prompt_tokens", 0) or 0)
        tout = int(usage.get("completion_tokens", 0) or 0)
        reported = usage.get("cost")
        cost = float(reported) if isinstance(reported, (int, float)) else tin / 1e6 * self.price_in + tout / 1e6 * self.price_out
        return LLMResult(text=_text(msg.get("content")), tool_calls=calls, tokens_in=tin, tokens_out=tout,
                         cost_usd=cost, raw=None)

    async def close(self) -> None:
        await self.client.aclose()
