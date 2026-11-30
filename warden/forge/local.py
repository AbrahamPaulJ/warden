"""LocalForge: a stand-in for GitHub that lives in .warden/forge/, so the whole loop runs offline.

* origin.git   a bare git repo seeded from examples/sandbox-repo (two commits: a good one, then a
               "refactor" that breaks a test, so CI on main is red for a real reason);
* state.json   pull requests, issues, comments, reviews, labels and CI results;
* ../inbox/    event files; `poll_events` picks up the ones not handled yet.
Local CI runs the sandbox tests with TZ=Pacific/Auckland, like the GitHub workflow does.
"""
from __future__ import annotations

import json
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .. import proc
from ..events import Event
from ..workspace import Workspace
from .base import Forge, OpenedPR

GOOD_LINE = "    return parse_utc(stamp).astimezone(ZoneInfo(tz)).date().isoformat()"
BUGGY_LINE = "    return parse_utc(stamp).date().isoformat()"
CI_TZ = "Pacific/Auckland"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _force_rmtree(path: Path) -> None:
    """rmtree that also removes read-only files (git marks its objects read-only, which Windows refuses to delete)."""
    import os
    import stat

    def _retry(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onerror=_retry)


class LocalForge(Forge):
    name = "local"

    def __init__(self, home: Path, sandbox_src: Path, test_command: tuple[str, ...], test_timeout_s: int = 180):
        self.dir = home / "forge"
        self.inbox = home / "inbox"
        self.origin = self.dir / "origin.git"
        self.state_path = self.dir / "state.json"
        self.sandbox_src = sandbox_src
        self.test_command = test_command
        self.test_timeout_s = test_timeout_s

    # -- state --------------------------------------------------------------------------------
    def state(self) -> dict:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        return {"next_number": 100, "prs": {}, "issues": {}, "comments": [], "reviews": [], "labels": {}, "ci": []}

    def save(self, st: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(st, indent=2), encoding="utf-8")

    # -- seeding ------------------------------------------------------------------------------
    async def _git(self, cwd: Path, *args: str, date: str | None = None) -> proc.ProcResult:
        extra = {"GIT_TERMINAL_PROMPT": "0"}
        if date:   # fixed dates -> identical commit SHAs on every machine (recorded traces replay anywhere)
            extra.update({"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date})
        r = await proc.run(["git", "-c", "core.autocrlf=false", "-c", "init.defaultBranch=main", *args],
                           cwd=cwd, env=proc.clean_env(extra), timeout=60)
        if r.code != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {r.out[-400:]}")
        return r

    async def seed(self, force: bool = False) -> str:
        """Create origin.git from the sandbox. Returns the sha of main."""
        if self.origin.exists() and not force:
            return (await self._git(self.origin, "rev-parse", "main")).out.strip()
        if self.dir.exists():
            _force_rmtree(self.dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        await self._git(self.dir, "init", "--bare", "-q", str(self.origin))
        with tempfile.TemporaryDirectory(prefix="warden-seed-") as tmp:
            work = Path(tmp) / "repo"
            shutil.copytree(self.sandbox_src, work, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
            src = work / "src" / "duedate" / "__init__.py"
            buggy = src.read_text(encoding="utf-8")
            if BUGGY_LINE not in buggy:
                raise RuntimeError("sandbox source changed: expected the seeded bug line")
            src.write_text(buggy.replace(BUGGY_LINE, GOOD_LINE), encoding="utf-8", newline="")
            ident = ["-c", "user.name=Sam Rivera (fictional maintainer)", "-c", "user.email=sam@maintainers.example.com"]
            await self._git(work, "init", "-q")
            await self._git(work, "add", "-A")
            await self._git(work, *ident, "commit", "-q", "-m", "Initial import of duedate",
                            date="2026-11-20T09:00:00+00:00")
            src.write_text(buggy, encoding="utf-8", newline="")
            await self._git(work, *ident, "commit", "-q", "-am", "refactor: simplify format_due",
                            date="2026-11-27T19:30:00+00:00")
            await self._git(work, "remote", "add", "origin", str(self.origin))
            await self._git(work, "push", "-q", "origin", "main")
            sha = (await self._git(work, "rev-parse", "HEAD")).out.strip()
        self.save(self.state())
        return sha

    # -- CI -----------------------------------------------------------------------------------
    async def run_ci(self, ref: str) -> tuple[bool, str, str]:
        """Run the sandbox tests at `ref` like the GitHub workflow would. Returns (passed, sha, log)."""
        with tempfile.TemporaryDirectory(prefix="warden-ci-") as tmp:
            work = Path(tmp) / "ci"
            await self._git(Path(tmp), "clone", "-q", str(self.origin), str(work))
            await self._git(work, "checkout", "-q", ref)
            sha = (await self._git(work, "rev-parse", "HEAD")).out.strip()
            r = await proc.run(list(self.test_command), cwd=work, env=proc.clean_env({"TZ": CI_TZ, "CI": "true"}),
                               timeout=self.test_timeout_s)
        log = "\n".join([
            "[ci] job: test  runner: local-forge",
            f"[ci] checkout ok, commit {sha[:7]} ({ref})",
            f"[ci] env: CI=true TZ={CI_TZ}",
            "[ci] python -m pytest -q",
            r.out.rstrip(),
            f"[ci] exit code {r.code}",
        ])
        st = self.state()
        st["ci"].append({"ref": ref, "sha": sha, "passed": r.code == 0, "at": _now()})
        self.save(st)
        return r.code == 0, sha, log

    async def ci_main_to_inbox(self) -> Event | None:
        """Run CI on main; if it is red, drop a ci_failed event in the inbox (what a webhook would do)."""
        passed, sha, log = await self.run_ci("main")
        if passed:
            return None
        ev = Event(kind="ci_failed", id=f"ci-{sha[:10]}", title="CI failed on main: test job",
                   author="ci", author_trusted=True, ref=sha, log=log, source="local")
        ev.save(self.inbox / f"{ev.id}.json")
        return ev

    # -- Forge API ----------------------------------------------------------------------------
    async def poll_events(self, seen: set[str]) -> list[Event]:
        if not self.inbox.exists():
            return []
        out = []
        for f in sorted(self.inbox.glob("*.json")):
            ev = Event.load(f)
            if ev.id not in seen:
                out.append(ev)
        return out

    async def prepare_workspace(self, event: Event, dest: Path, ws_factory) -> Workspace:
        if not self.origin.exists():
            await self.seed()
        dest.parent.mkdir(parents=True, exist_ok=True)
        await self._git(dest.parent, "clone", "-q", str(self.origin), str(dest))
        ref = event.ref if event.kind == "ci_failed" and event.ref else "main"
        await self._git(dest, "checkout", "-q", ref)
        if event.kind == "ci_failed":
            await self._git(dest, "checkout", "-q", "-B", "work")
        return ws_factory(dest)

    def _num(self, event: Event) -> str:
        return str(event.number if event.number is not None else event.id)

    async def comment(self, event: Event, body: str) -> str:
        st = self.state()
        st["comments"].append({"on": self._num(event), "event": event.id, "body": body, "at": _now()})
        self.save(st)
        return f"comment posted on {event.kind} {self._num(event)}"

    async def review(self, event: Event, verdict: str, body: str, comments: list[dict] | None = None) -> str:
        st = self.state()
        st["reviews"].append({"pr": self._num(event), "event": event.id, "verdict": verdict, "body": body,
                              "comments": comments or [], "at": _now()})
        self.save(st)
        return f"review ({verdict}) posted on PR {self._num(event)}"

    async def add_labels(self, event: Event, labels: list[str]) -> str:
        st = self.state()
        cur = st["labels"].setdefault(self._num(event), [])
        for lab in labels:
            if lab not in cur:
                cur.append(lab)
        self.save(st)
        return f"labels on {self._num(event)}: {', '.join(cur)}"

    async def push_and_open_pr(self, ws: Workspace, branch: str, title: str, body: str) -> OpenedPR:
        r = await ws.git("push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        if r.code != 0:
            raise RuntimeError(f"push failed: {r.out[-300:]}")
        passed, sha, log = await self.run_ci(branch)
        st = self.state()
        num = st["next_number"]
        st["next_number"] = num + 1
        st["prs"][str(num)] = {"number": num, "branch": branch, "base": self.default_branch, "title": title,
                               "body": body, "sha": sha, "ci": "success" if passed else "failure",
                               "author": "warden-bot", "at": _now()}
        self.save(st)
        # CI on the PR has finished: queue the verify event, as GitHub mode does when the check runs complete
        base = {}
        if not passed:
            main_ok, _, main_log = await self.run_ci(self.default_branch)
            base = {} if main_ok else {"base-ci": main_log[-8000:]}
        Event(kind="own_pr_ci", id=f"verify-{num}-{sha[:7]}", number=num, title=f"CI finished on Warden PR #{num}",
              author="ci", author_trusted=True, ref=sha, ci_conclusion="success" if passed else "failure",
              attachments=base,
              log="" if passed else log[-4000:], source="local").save(self.inbox / f"verify-{num}.json")
        return OpenedPR(number=num, url=f"local://pr/{num}", ci="success" if passed else "failure")
