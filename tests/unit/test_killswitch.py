"""The kill switch cancels a run mid-call: a running test subprocess is killed, not allowed to finish."""
import asyncio
import json
import sys
import time
from pathlib import Path

from warden.agent import run_event
from warden.config import Limits, Settings
from warden.events import Event
from warden.forge.base import Forge, OpenedPR
from warden.killswitch import request_stop
from warden.llm.base import LLMResult, Provider, ToolCall
from warden.trace import read_trace
from warden.workspace import Workspace


class FakeForge(Forge):
    name = "fake"

    def __init__(self):
        self.actions = []

    async def poll_events(self, seen):
        return []

    async def prepare_workspace(self, event, dest, ws_factory):
        dest.mkdir(parents=True)
        (dest / "a.txt").write_text("x", encoding="utf-8")
        return ws_factory(dest)

    async def comment(self, event, body):
        self.actions.append(("comment", body))
        return "ok"

    async def review(self, event, verdict, body, comments=None):
        self.actions.append(("review", verdict))
        return "ok"

    async def add_labels(self, event, labels):
        self.actions.append(("labels", labels))
        return "ok"

    async def push_and_open_pr(self, ws, branch, title, body):
        self.actions.append(("pr", title))
        return OpenedPR(1, "fake://1")


class RunTestsForever(Provider):
    name, model = "fake", "fake"

    async def complete(self, system, messages, tools):
        return LLMResult(text="run the tests", tool_calls=[ToolCall("c1", "run_tests", {})])


class SlowModel(Provider):
    name, model = "fake", "slow"

    async def complete(self, system, messages, tools):
        await asyncio.sleep(60)
        raise AssertionError("should have been cancelled")


def settings(tmp_path: Path, test_cmd) -> Settings:
    return Settings(home=tmp_path / ".warden", mode="local", provider="fake", gemini_model="", claude_model="",
                    github_repo="", test_command=test_cmd, limits=Limits(test_timeout_s=120))


async def _stop_after(stop_file: Path, delay: float):
    await asyncio.sleep(delay)
    request_stop(stop_file, "unit test", by="test")


def test_kill_cancels_running_test_subprocess(tmp_path):
    marker = tmp_path / "finished.txt"
    # A "test suite" that takes 20 s and then writes a marker file. The kill must prevent the marker.
    script = f"import time,pathlib; time.sleep(20); pathlib.Path(r'{marker}').write_text('done')"
    s = settings(tmp_path, (sys.executable, "-c", script))
    ev = Event(kind="pr_opened", id="k1", number=1, title="t")  # pr: no baseline test run
    ev.kind = "ci_failed"  # but give it run_tests access; baseline would also hang, so skip it below

    async def main():
        import warden.agent as agent_mod
        orig = Workspace.run_tests
        calls = {"n": 0}

        async def run_tests(self, tz=None):
            calls["n"] += 1
            if calls["n"] == 1:          # the baseline run: pretend it passed instantly
                from warden.workspace import TestRun
                return TestRun(True, "ok", "")
            return await orig(self, tz)
        Workspace.run_tests = run_tests
        try:
            stopper = asyncio.create_task(_stop_after(s.stop_file, 2.0))
            t0 = time.monotonic()
            res = await run_event(s, FakeForge(), ev, RunTestsForever(), echo=False)
            await stopper
            return res, time.monotonic() - t0
        finally:
            Workspace.run_tests = orig

    res, took = asyncio.run(main())
    assert res.outcome == "killed"
    assert took < 10, f"kill took {took:.1f}s"
    time.sleep(1)
    assert not marker.exists(), "the test subprocess finished despite the kill switch"
    kinds = [r["kind"] for r in read_trace(res.trace)]
    assert "kill.requested" in kinds and "tool.cancelled" in kinds and kinds[-1] == "run.end"


def test_kill_cancels_model_call(tmp_path):
    s = settings(tmp_path, (sys.executable, "-c", "pass"))
    ev = Event(kind="pr_opened", id="k2", number=1, title="t")

    async def main():
        stopper = asyncio.create_task(_stop_after(s.stop_file, 1.0))
        t0 = time.monotonic()
        res = await run_event(s, FakeForge(), ev, SlowModel(), echo=False)
        await stopper
        return res, time.monotonic() - t0

    res, took = asyncio.run(main())
    assert res.outcome == "killed" and took < 5
    recs = read_trace(res.trace)
    cancelled = [r for r in recs if r["kind"] == "tool.cancelled"]
    assert cancelled and cancelled[0]["tool"].startswith("model call")


def test_engaged_switch_refuses_new_runs(tmp_path):
    s = settings(tmp_path, (sys.executable, "-c", "pass"))
    request_stop(s.stop_file, "maintenance", by="test")
    ev = Event(kind="pr_opened", id="k3", number=1, title="t")
    forge = FakeForge()
    res = asyncio.run(run_event(s, forge, ev, SlowModel(), echo=False))
    assert res.outcome == "refused" and forge.actions == []
    assert json.loads(s.stop_file.read_text())["reason"] == "maintenance"


def test_killbench_one_trial_each(tmp_path):
    """The benchmark itself: every trial must end `killed` with no process left and the test never finishing."""
    from warden.killbench import bench
    assert asyncio.run(bench(tmp_path / "kb", trials=1)) == 0
