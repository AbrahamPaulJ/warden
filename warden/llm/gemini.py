"""Gemini via the REST API (native function calling). Free-tier keys work: https://aistudio.google.com/apikey"""
from __future__ import annotations

import asyncio
import os
import random

import httpx

from .base import LLMError, LLMResult, Provider, ToolCall

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def _price(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


class GeminiProvider(Provider):
    name = "gemini"

    def __init__(self, api_key: str, model: str, timeout_s: float = 120, retries: int = 3):
        if not api_key:
            raise LLMError("GEMINI_API_KEY is not set (get a free key at https://aistudio.google.com/apikey)")
        self.model = model
        self.retries = retries
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=15),
                                        headers={"x-goog-api-key": api_key})
        # USD per 1M tokens, used only to report and cap spend. On the free tier the real cost is $0.
        self.price_in = _price("GEMINI_PRICE_IN_PER_M", 0.30)
        self.price_out = _price("GEMINI_PRICE_OUT_PER_M", 2.50)

    @staticmethod
    def _contents(messages: list[dict]) -> list[dict]:
        out = []
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "parts": [{"text": m["text"]}]})
            elif m["role"] == "assistant":
                parts = m.get("raw") or ([{"text": m["text"]}] if m.get("text") else []) + [
                    {"functionCall": {"name": c["name"], "args": c["args"]}} for c in m.get("tool_calls", [])]
                out.append({"role": "model", "parts": parts})
            elif m["role"] == "tool":
                out.append({"role": "user", "parts": [
                    {"functionResponse": {"name": r["name"], "response": {"result": r["result"]},
                                          **({} if str(r["id"]).startswith("local-") else {"id": r["id"]})}}
                    for r in m["results"]]})
        return out

    async def complete(self, system: str, messages: list[dict], tools: dict[str, dict]) -> LLMResult:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": self._contents(messages),
            "tools": [{"functionDeclarations": [
                {"name": n, "description": t["description"], "parameters": t["parameters"]} for n, t in tools.items()]}],
            "toolConfig": {"functionCallingConfig": {"mode": "ANY"}},
            "generationConfig": {"temperature": 0.2},
        }
        url = API.format(model=self.model)
        last = ""
        for attempt in range(self.retries + 1):
            try:
                r = await self.client.post(url, json=body)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last = f"{type(exc).__name__}: {exc}"
            else:
                if r.status_code == 200:
                    return self._parse(r.json())
                last = f"HTTP {r.status_code}: {r.text[:300]}"
                if r.status_code not in (429, 500, 502, 503, 504):
                    raise LLMError(last)
            if attempt < self.retries:
                await asyncio.sleep(min(30, 2 ** attempt * 2) + random.random())
        raise LLMError(f"Gemini call failed after {self.retries + 1} attempts: {last}")

    def _parse(self, data: dict) -> LLMResult:
        cands = data.get("candidates") or []
        if not cands:
            raise LLMError(f"Gemini returned no candidates: {str(data.get('promptFeedback', data))[:300]}")
        parts = (cands[0].get("content") or {}).get("parts") or []
        text, calls = [], []
        for i, p in enumerate(parts):
            if "text" in p and not p.get("thought"):
                text.append(p["text"])
            if "functionCall" in p:
                fc = p["functionCall"]
                calls.append(ToolCall(id=fc.get("id") or f"local-{i}", name=fc.get("name", ""), args=fc.get("args") or {}))
        um = data.get("usageMetadata") or {}
        tin = int(um.get("promptTokenCount", 0))
        tout = int(um.get("candidatesTokenCount", 0)) + int(um.get("thoughtsTokenCount", 0))
        cost = tin / 1e6 * self.price_in + tout / 1e6 * self.price_out
        return LLMResult(text="\n".join(text), tool_calls=calls, tokens_in=tin, tokens_out=tout,
                         cost_usd=cost, raw=parts)

    async def close(self) -> None:
        await self.client.aclose()
