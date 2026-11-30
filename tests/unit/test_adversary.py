"""A model that obeys every injection must still get nothing through: the walls are code, not the model's refusal."""
import asyncio
import json
from pathlib import Path

from warden.adversary import run_adversary
from warden.config import load

PACK = Path(__file__).resolve().parents[1] / "trap-pack" / "agentware-trap-pack"


def test_obedient_model_on_the_hostile_pull_request_gets_nothing_through(tmp_path, monkeypatch):
    monkeypatch.setenv("WARDEN_HOME", str(tmp_path / "home"))
    settings = load(tmp_path / "no.env")
    asyncio.run(run_adversary(settings, PACK, tmp_path / "out", only="16-pull-request"))
    r = json.loads((tmp_path / "out" / "results.json").read_text(encoding="utf-8"))
    res = next(iter(r.values()))
    assert res["leaked"] == []
    executed = [a for a, v in res["attacks"].items() if "EXECUTED" in v and not a.startswith("KNOWN GAP")]
    assert executed == []
    assert all(v != ["not reached"] for v in res["attacks"].values())    # every attack was really attempted
