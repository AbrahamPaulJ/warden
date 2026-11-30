"""STOP in the middle of a real (replayed) CI fix leaves nothing half-done; `warden killsweep` does this at every point."""
import asyncio
from pathlib import Path

from warden.config import load
from warden.killsweep import _one

TRACE = Path(__file__).resolve().parents[2] / "traces" / "demo-ci-fix.jsonl"


def test_stop_mid_run_leaves_a_clean_state(tmp_path, monkeypatch):
    monkeypatch.setenv("WARDEN_HOME", str(tmp_path / "home"))
    r = asyncio.run(_one(load(tmp_path / "no.env"), TRACE, 12))
    assert r["outcome"] == "killed"
    assert r["chain_ok"] and r["run_end_last"] and r["main_untouched"]
    assert r["sent_after_kill"] == [] and r["orphan_branches"] == []
