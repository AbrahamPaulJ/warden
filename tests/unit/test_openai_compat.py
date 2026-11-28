"""The OpenAI-compatible provider, with no network.

1. Wire format: request shape, tool-call parsing, tool results keyed by tool_call_id, cost (estimated or reported).
2. End to end: the recorded demo CI-fix run is served back by a fake chat-completions server, in OpenAI wire format,
   and Warden runs it for real on the local sandbox (workspace, tests, policy, git, local forge). The fake server
   checks every request is a valid OpenAI conversation (every tool message answers a tool call it was given).
"""
import asyncio
import json
from pathlib import Path

import httpx

from warden.agent import run_event
from warden.config import load
from warden.events import Event
from warden.forge.local import LocalForge
from warden.llm.base import LLMError
from warden.llm.openai_compat import OpenAICompatProvider
from warden.trace import read_trace, verify_trace

ROOT = Path(__file__).resolve().parents[2]
TOOLS = {"read_file": {"description": "Read", "parameters": {"type": "object", "properties": {
    "path": {"type": "string"}}, "required": ["path"]}}}


def _provider(handler, **kw) -> OpenAICompatProvider:
    p = OpenAICompatProvider(kw.get("base", "https://example.invalid/v1"), "m-test", "test-key", retries=2)
    p.client = httpx.AsyncClient(transport=httpx.MockTransport(handler), headers={"Authorization": "Bearer test-key"})
    return p


def _reply(text="", calls=(), usage=None):
    msg = {"role": "assistant", "content": text or None}
    if calls:
        msg["tool_calls"] = [{"id": i, "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
                             for i, n, a in calls]
    return {"choices": [{"message": msg, "finish_reason": "tool_calls"}],
            "usage": usage or {"prompt_tokens": 1000, "completion_tokens": 100}}


def test_roundtrip_and_tool_results_keyed_by_id():
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append(body)
        assert req.url.path.endswith("/chat/completions") and req.headers["authorization"] == "Bearer test-key"
        assert body["tool_choice"] == "required" and body["tools"][0]["function"]["name"] == "read_file"
        return httpx.Response(200, json=_reply("looking", [("call_1", "read_file", {"path": "a.py"})]))

    p = _provider(handler)
    msgs = [{"role": "user", "text": "fix it"}]
    res = asyncio.run(p.complete("sys", msgs, TOOLS))
    assert [(c.id, c.name, c.args) for c in res.tool_calls] == [("call_1", "read_file", {"path": "a.py"})]
    assert res.text == "looking" and res.tokens_in == 1000 and res.cost_usd > 0
    msgs += [res.as_message(), {"role": "tool", "results": [{"id": "call_1", "name": "read_file", "result": {"x": 1}}]}]
    asyncio.run(p.complete("sys", msgs, TOOLS))
    m = seen[-1]["messages"]
    assert m[0] == {"role": "system", "content": "sys"}
    assert m[2]["tool_calls"][0]["function"] == {"name": "read_file", "arguments": '{"path": "a.py"}'}
    assert m[3] == {"role": "tool", "tool_call_id": "call_1", "content": '{"x": 1}'}


def test_reported_cost_wins_and_bad_arguments_do_not_crash():
    def handler(req):
        r = _reply(calls=[("c", "read_file", {})], usage={"prompt_tokens": 10, "completion_tokens": 1, "cost": 0.0042})
        r["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = "{not json"
        return httpx.Response(200, json=r)
    res = asyncio.run(_provider(handler).complete("sys", [{"role": "user", "text": "x"}], TOOLS))
    assert res.cost_usd == 0.0042 and res.tool_calls[0].args == {}


def test_server_without_required_tool_choice_falls_back_to_auto():
    choices = []

    def handler(req):
        body = json.loads(req.content)
        choices.append(body.get("tool_choice"))
        if body.get("tool_choice") == "required":
            return httpx.Response(400, json={"error": {"message": "tool_choice 'required' is not supported"}})
        return httpx.Response(200, json=_reply("ok"))
    asyncio.run(_provider(handler).complete("sys", [{"role": "user", "text": "x"}], TOOLS))
    assert choices == ["required", "auto"]


def test_401_is_not_retried_and_a_remote_url_needs_a_key(monkeypatch):
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(401, json={"error": {"message": "bad key"}})
    try:
        asyncio.run(_provider(handler).complete("sys", [{"role": "user", "text": "x"}], TOOLS))
        raise AssertionError("expected LLMError")
    except LLMError as exc:
        assert "401" in str(exc) and calls["n"] == 1
    try:
        OpenAICompatProvider("https://api.openai.com/v1", "gpt-x", "")
        raise AssertionError("expected LLMError")
    except LLMError as exc:
        assert "OPENAI_API_KEY" in str(exc)
    assert OpenAICompatProvider("http://localhost:11434/v1", "llama3.1", "").model == "llama3.1"   # local: no key


def test_recorded_ci_fix_runs_end_to_end_through_the_openai_wire_format(tmp_path, monkeypatch):
    monkeypatch.setenv("WARDEN_HOME", str(tmp_path / "home"))
    settings = load(tmp_path / "no.env")
    forge = LocalForge(settings.home, settings.sandbox_src, settings.test_command, settings.limits.test_timeout_s)
    recs = read_trace(ROOT / "traces" / "demo-ci-fix.jsonl")
    event = Event.from_dict(next(r for r in recs if r["kind"] == "event")["event"])
    script = [r for r in recs if r["kind"] == "llm.response"]
    served = {"i": 0}

    def handler(req):
        body = json.loads(req.content)
        given = set()
        for m in body["messages"]:          # a valid OpenAI conversation: tool messages answer earlier tool calls
            given |= {c["id"] for c in m.get("tool_calls") or []}
            if m["role"] == "tool":
                assert m["tool_call_id"] in given and isinstance(m["content"], str)
        r = script[served["i"]]
        served["i"] += 1
        calls = [(c.get("id") or f"call_{served['i']}_{j}", c["name"], c.get("args") or {})
                 for j, c in enumerate(r.get("tool_calls", []))]
        return httpx.Response(200, json=_reply(r.get("text", ""), calls))

    async def go():
        await forge.seed(force=True)
        p = _provider(handler)
        try:
            return await run_event(settings, forge, event, p, echo=False)
        finally:
            await p.close()
    res = asyncio.run(go())
    assert res.outcome == "pr_opened", res.summary
    assert served["i"] == len(script)
    ok, _ = verify_trace(res.trace)
    assert ok
    start = next(r for r in read_trace(res.trace) if r["kind"] == "run.start")
    assert start["provider"] == "openai" and start["model"] == "m-test"
