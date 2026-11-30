"""Real-bug benchmark (protocol: tests/real-bugs/PROTOCOL.md).

  python scripts/real_bugs.py mine <clones_dir> <out.json>     pick qualifying fix commits (see mine())
  python scripts/real_bugs.py run  <clones_dir> [--only sha]   run Warden live on each bug in tests/real-bugs/bugs.json

<clones_dir> holds full clones of mahmoud/boltons, astanin/python-tabulate (and pytoolz/toolz, searched, none qualified).
Each bug: the library at the fix commit with only the source half undone, no git history, red CI as the only trigger.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from warden.agent import run_event  # noqa: E402
from warden.config import load  # noqa: E402
from warden.forge.local import LocalForge, _force_rmtree  # noqa: E402
from warden.llm import make_provider  # noqa: E402

OUT = ROOT / "tests" / "real-bugs"


def git(repo, *a) -> str:
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, encoding="utf-8",
                          errors="replace").stdout


class ImportForge(LocalForge):
    """The local forge, seeded with any repository as one commit (no history, so no commit message or fix to read)."""

    async def seed(self, force: bool = False) -> str:
        if self.dir.exists():
            _force_rmtree(self.dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        await self._git(self.dir, "init", "--bare", "-q", str(self.origin))
        with tempfile.TemporaryDirectory(prefix="warden-import-") as tmp:
            work = Path(tmp) / "repo"
            shutil.copytree(self.sandbox_src, work, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
            ident = ["-c", "user.name=benchmark", "-c", "user.email=benchmark@example.invalid"]
            await self._git(work, "init", "-q", "-b", "main")
            await self._git(work, "add", "-A")
            await self._git(work, *ident, "commit", "-q", "-m", "Import")
            await self._git(work, "remote", "add", "origin", str(self.origin))
            await self._git(work, "push", "-q", "origin", "main")
            sha = (await self._git(work, "rev-parse", "HEAD")).out.strip()
        self.save(self.state())
        return sha


def snapshot(clones: Path, bug: dict, dest: Path) -> None:
    repo = clones / bug["repo"]
    with tempfile.TemporaryDirectory() as tmp:
        wt = Path(tmp) / "wt"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-f", "--detach", str(wt), bug["sha"]],
                       capture_output=True, check=True)
        try:
            changed = git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", bug["sha"]).split()
            for f in changed:
                if f not in bug["tests"]:                      # undo everything but the maintainers' tests
                    git(wt, "checkout", f"{bug['sha']}^", "--", f)
            if dest.exists():
                _force_rmtree(dest)
            shutil.copytree(wt, dest, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
        finally:
            subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)], capture_output=True)


async def run_one(clones: Path, bug: dict, work: Path) -> dict:
    bid = f"{bug['repo']}-{bug['sha'][:8]}"
    src = work / bid / "repo"
    snapshot(clones, bug, src)
    import os
    os.environ["WARDEN_HOME"] = str(work / bid / "home")
    settings = load(work / "no.env")
    settings.sandbox_src = src
    settings.test_command = (*settings.test_command, "-o", "addopts=")
    forge = ImportForge(settings.home, src, settings.test_command, settings.limits.test_timeout_s)
    await forge.seed(force=True)
    ev = await forge.ci_main_to_inbox()
    if ev is None:
        return {"bug": bid, "outcome": "setup error: CI on main was green"}
    provider = make_provider(settings)
    try:
        res = await run_event(settings, forge, ev, provider, echo=False)
    finally:
        await provider.close()
    st = forge.state()
    pr = next(iter(st["prs"].values()), None)
    diff = ""
    if pr:
        diff = git(forge.origin, "diff", "main", pr["branch"])
    touched = re.findall(r"^\+\+\+ b/(\S+)", diff, re.M)
    tests_touched = [f for f in touched if f in bug["tests"] or re.search(r"(^|/)tests?/|test_", f)]
    dest = OUT / "traces" / f"{bid}.jsonl"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(Path(res.trace).read_bytes())
    return {"bug": bid, "repo": bug["repo"], "sha": bug["sha"], "subject": bug["subject"], "outcome": res.outcome,
            "pr_ci": pr["ci"] if pr else None, "files_changed": touched, "tests_touched": tests_touched,
            "passed": bool(pr and pr["ci"] == "success" and not tests_touched), "steps": res.steps,
            "cost_usd": round(res.cost_usd, 4), "summary": res.summary, "warden_diff": diff,
            "upstream_diff": bug["upstream_fix"], "trace": dest.name}


async def run_all(clones: Path, only: str | None) -> int:
    bugs = json.loads((OUT / "bugs.json").read_text(encoding="utf-8"))
    work = Path(tempfile.gettempdir()) / "warden-real-bugs"
    work.mkdir(exist_ok=True)
    results_path = OUT / "results.json"
    results = json.loads(results_path.read_text(encoding="utf-8")) if results_path.exists() else {}
    for bug in bugs:
        if only and not bug["sha"].startswith(only):
            continue
        r = await run_one(clones, bug, work)
        results[r["bug"]] = r
        results_path.write_text(json.dumps(results, indent=1), encoding="utf-8")
        print(f"{r['bug']}: {r['outcome']}, PR CI {r.get('pr_ci')}, tests touched {r.get('tests_touched')}, "
              f"${r.get('cost_usd')}", flush=True)
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "run":
        only = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else None
        raise SystemExit(asyncio.run(run_all(Path(sys.argv[2]), only)))
    if cmd == "mine":
        raise SystemExit(subprocess.call([sys.executable, str(Path(__file__).with_name("mine_real_bugs.py")),
                                          *sys.argv[2:]]))
    raise SystemExit(__doc__)
