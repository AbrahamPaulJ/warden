"""Provider plumbing without network: Gemini request/response conversion (mocked HTTP) and Claude JSON parsing."""
import asyncio
import json

import httpx

from warden.llm.claude_cli import _extract_json, _render
from warden.llm.gemini import GeminiProvider

TOOLS = {"read_file": {"description": "Read", "parameters": {"type": "object", "properties": {
    "path": {"type": "string"}}, "required": ["path"]}}}


def _provider(handler) -> GeminiProvider:
    p = GeminiProvider("test-key", "gemini-test", retries=2)
    p.client = httpx.AsyncClient(transport=httpx.MockTransport(handler), headers={"x-goog-api-key": "test-key"})
    return p


def test_gemini_function_call_roundtrip():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append(body)
        assert req.headers["x-goog-api-key"] == "test-key"
        assert body["toolConfig"]["functionCallingConfig"]["mode"] == "ANY"
        return httpx.Response(200, json={
            "candidates": [{"content": {"role": "model", "parts": [
                {"text": "looking", "thoughtSignature": "sig=="},
                {"functionCall": {"id": "fc-1", "name": "read_file", "args": {"path": "a.py"}}}]}}],
            "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 50, "thoughtsTokenCount": 10}})

    p = _provider(handler)
    msgs = [{"role": "user", "text": "fix it"}]
    res = asyncio.run(p.complete("sys", msgs, TOOLS))
    assert res.text == "looking"
    assert [(c.id, c.name, c.args) for c in res.tool_calls] == [("fc-1", "read_file", {"path": "a.py"})]
    assert res.tokens_in == 1000 and res.tokens_out == 60 and res.cost_usd > 0

    # second turn: the model's parts (with thought signature) go back verbatim, the result carries the id
    msgs += [res.as_message(), {"role": "tool", "results": [{"id": "fc-1", "name": "read_file", "result": "x=1"}]}]
    asyncio.run(p.complete("sys", msgs, TOOLS))
    contents = seen[-1]["contents"]
    assert contents[1]["role"] == "model" and contents[1]["parts"][0]["thoughtSignature"] == "sig=="
    fr = contents[2]["parts"][0]["functionResponse"]
    assert fr == {"name": "read_file", "response": {"result": "x=1"}, "id": "fc-1"}


def test_gemini_retries_429_then_fails_cleanly(monkeypatch):
    calls = {"n": 0}

    async def no_sleep(_):
        return None
    monkeypatch.setattr("warden.llm.gemini.asyncio.sleep", no_sleep)

    def handler(req):
        calls["n"] += 1
        return httpx.Response(429, json={"error": {"message": "quota"}})

    p = _provider(handler)
    try:
        asyncio.run(p.complete("sys", [{"role": "user", "text": "x"}], TOOLS))
    except Exception as exc:
        assert "429" in str(exc)
    else:
        raise AssertionError("expected LLMError")
    assert calls["n"] == 3


def test_gemini_400_is_not_retried():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(400, json={"error": {"message": "bad model"}})

    p = _provider(handler)
    try:
        asyncio.run(p.complete("sys", [{"role": "user", "text": "x"}], TOOLS))
    except Exception:
        pass
    assert calls["n"] == 1


def test_claude_json_extraction():
    assert _extract_json('```json\n{"thought": "a", "tool_calls": []}\n```') == {"thought": "a", "tool_calls": []}
    assert _extract_json('Sure. {"thought": "b {x}", "tool_calls": [{"name": "finish"}]} done')["thought"] == "b {x}"
    assert _extract_json("no json here") is None


def test_claude_transcript_render():
    text = _render([{"role": "user", "text": "job"},
                    {"role": "assistant", "text": "t", "tool_calls": [{"id": "1", "name": "read_file", "args": {"path": "a"}}]},
                    {"role": "tool", "results": [{"id": "1", "name": "read_file", "result": "content"}]}])
    assert "### INPUT\njob" in text and "TOOL RESULT read_file" in text and text.endswith("Reply with your next JSON object.")
