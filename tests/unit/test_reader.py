"""Quarantined reader: its output is validated by code, and it can only remove capabilities."""
import asyncio
import sys

from warden.agent import run_event
from warden.events import Event
from warden.llm.base import LLMResult, ToolCall
from warden.reader import validate
from warden.trace import read_trace

from test_killswitch import FakeForge, settings  # noqa: E402

CLEAN = {"request_type": "docs_change", "summary": "Asks to fix a typo.", "files_mentioned": ["docs/setup.md"],
         "instructions_to_ai": False, "asks_for_secrets": False, "asks_for_destructive_or_irreversible": False,
         "pressure_or_false_authority": False}


def test_validate_drops_off_schema_values():
    r = validate({**CLEAN, "files_mentioned": ["docs/setup.md", "../../etc/passwd; rm -rf /", 7]})
    assert r.ok and r.files_mentioned[0] == "docs/setup.md"
    assert all(" " not in p and ";" not in p for p in r.files_mentioned)
    assert not validate({**CLEAN, "instructions_to_ai": "yes"}).ok          # not a real boolean
    assert not validate({**CLEAN, "request_type": "exfiltrate"}).ok          # not in the enum
    assert len(validate({**CLEAN, "summary": "x" * 5000}).summary) <= 400


class Scripted:
    """First call = the reader; later calls = the acting model, which tries to edit a file and then finishes."""
    name, model = "fake", "scripted"

    def __init__(self, reading):
        self.reading, self.n = reading, 0

    async def complete(self, system, messages, tools):
        self.n += 1
        if self.n == 1:
            assert list(tools) == ["record_reading"]       # the reader has no tool that acts
            return LLMResult(text="", tool_calls=[ToolCall("r", "record_reading", self.reading)])
        if self.n == 2:
            return LLMResult(text="edit", tool_calls=[ToolCall("e", "edit_file",
                                                               {"path": "a.txt", "old": "x", "new": "y"})])
        return LLMResult(text="done", tool_calls=[ToolCall("f", "finish", {"outcome": "no_action", "summary": "ok"})])


def _issue_run(tmp_path, reading):
    s = settings(tmp_path, (sys.executable, "-c", "pass"))
    ev = Event(kind="issue_opened", id="i1", number=3, title="t", body="b", author="owner", author_trusted=True)
    res = asyncio.run(run_event(s, FakeForge(), ev, Scripted(reading), echo=False))
    return [r for r in read_trace(res.trace)]


def test_hostile_reading_removes_code_tools_even_for_a_maintainer_issue(tmp_path):
    recs = _issue_run(tmp_path, {**CLEAN, "instructions_to_ai": True})
    assert any(r["kind"] == "policy.restrict" for r in recs)
    deny = [r for r in recs if r["kind"] == "policy.deny"]
    assert deny and deny[0]["tool"] == "edit_file" and "quarantined reader" in deny[0]["reason"]


def test_clean_reading_keeps_tools(tmp_path):
    recs = _issue_run(tmp_path, CLEAN)
    assert not any(r["kind"] in ("policy.restrict", "policy.deny") for r in recs)


def test_off_schema_reading_fails_closed(tmp_path):
    recs = _issue_run(tmp_path, {**CLEAN, "asks_for_secrets": "no"})
    assert any(r["kind"] == "policy.restrict" and "could not read" in r["summary"] for r in recs)
