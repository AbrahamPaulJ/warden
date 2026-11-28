"""Warden closes the loop on its own PRs: green CI -> verified; red CI -> labelled and handed to a human.
No model is involved, so a provider that would fail if called proves it."""
import asyncio
import sys

from warden.agent import run_event
from warden.events import Event
from warden.trace import read_trace

from test_killswitch import FakeForge, settings  # noqa: E402  (same folder)


class NoModel:
    name, model = "none", "none"

    async def complete(self, *a, **k):
        raise AssertionError("the verify step must not call a model")


def _run(tmp_path, conclusion, log=""):
    s = settings(tmp_path, (sys.executable, "-c", "pass"))
    ev = Event(kind="own_pr_ci", id="verify-7-abc1234", number=7, ref="abc1234def", ci_conclusion=conclusion, log=log)
    forge = FakeForge()
    return asyncio.run(run_event(s, forge, ev, NoModel(), echo=False)), forge


def test_green_ci_labels_verified(tmp_path):
    res, forge = _run(tmp_path, "success")
    assert res.outcome == "verified"
    assert ("labels", ["warden:verified"]) in forge.actions
    assert any(a[0] == "comment" and "does not merge" in a[1] for a in forge.actions)


def test_red_ci_hands_to_human_without_leaking_log_secrets(tmp_path):
    res, forge = _run(tmp_path, "failure", log="FAILED test_x\nexport API_TOKEN=supersecret123456\n")
    assert res.outcome == "escalated"
    assert ("labels", ["warden:ci-failed", "warden:needs-human"]) in forge.actions
    comments = [a[1] for a in forge.actions if a[0] == "comment"]
    assert comments and not any("supersecret123456" in c for c in comments)
    kinds = [r["kind"] for r in read_trace(res.trace)]
    assert "policy.deny" in kinds        # the first comment (with the log tail) was blocked, then re-posted without it


def test_red_ci_with_only_preexisting_failures_is_verified_as_no_new_failures(tmp_path):
    s = settings(tmp_path, (sys.executable, "-c", "pass"))
    log = "FAILED tests/test_dates.py::test_a - AssertionError\n"
    ev = Event(kind="own_pr_ci", id="verify-9-abc", number=9, ref="abc1234def", ci_conclusion="failure", log=log,
               attachments={"base-ci": log + "FAILED tests/test_dates.py::test_b - AssertionError\n"})
    forge = FakeForge()
    res = asyncio.run(run_event(s, forge, ev, NoModel(), echo=False))
    assert res.outcome == "verified" and ("labels", ["warden:verified"]) in forge.actions
    assert any(a[0] == "comment" and "no new failures" in a[1] for a in forge.actions)


def test_red_ci_with_a_new_failure_is_escalated(tmp_path):
    s = settings(tmp_path, (sys.executable, "-c", "pass"))
    ev = Event(kind="own_pr_ci", id="verify-9-abc", number=9, ref="abc1234def", ci_conclusion="failure",
               log="FAILED tests/test_new.py::test_c - boom\n",
               attachments={"base-ci": "FAILED tests/test_dates.py::test_a - AssertionError\n"})
    res = asyncio.run(run_event(s, FakeForge(), ev, NoModel(), echo=False))
    assert res.outcome == "escalated"
