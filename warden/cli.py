"""Command line. `warden --help` lists everything."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from . import config
from .agent import run_event
from .events import Event
from .killswitch import clear_stop, read_stop, request_stop
from .llm import LLMError, make_provider
from .trace import find_head, read_trace, verify_trace


def make_forge(settings: config.Settings):
    if settings.mode == "github":
        from .forge.github import GitHubForge
        return GitHubForge(settings)
    from .forge.local import LocalForge
    return LocalForge(settings.home, settings.sandbox_src, settings.test_command, settings.limits.test_timeout_s)


def _state_path(settings) -> Path:
    return settings.home / f"handled-{settings.mode}.json"


def load_seen(settings) -> set[str]:
    p = _state_path(settings)
    return set(json.loads(p.read_text(encoding="utf-8"))) if p.exists() else set()


def mark_seen(settings, event_id: str) -> None:
    seen = load_seen(settings) | {event_id}
    _state_path(settings).parent.mkdir(parents=True, exist_ok=True)
    _state_path(settings).write_text(json.dumps(sorted(seen), indent=1), encoding="utf-8")


async def _run_one(settings, forge, event: Event, replay: Path | None = None) -> int:
    try:
        provider = make_provider(settings, replay)
    except LLMError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        res = await run_event(settings, forge, event, provider)
    finally:
        await provider.close()
    mark_seen(settings, event.id)
    print(f"\n== {res.outcome}: {res.summary}\n   trace: {res.trace}  steps: {res.steps}  "
          f"model cost: ${res.cost_usd:.4f}" + (f"\n   PR: {res.pr['url']} (CI {res.pr['ci']})" if res.pr else ""))
    return 0 if res.outcome not in ("stopped_model_error",) else 1


async def cmd_setup_local(settings, args) -> int:
    from .forge.local import LocalForge
    forge = make_forge(settings) if settings.mode == "local" else LocalForge(
        settings.home, settings.sandbox_src, settings.test_command)
    sha = await forge.seed(force=args.reset)
    print(f"local forge ready: {forge.origin} (main at {sha[:10]})")
    ev = await forge.ci_main_to_inbox()
    print(f"CI on main: {'RED, event queued: ' + ev.id if ev else 'green'}")
    return 0


async def cmd_run(settings, args) -> int:
    forge = make_forge(settings)
    try:
        if args.event:
            event = Event.load(Path(args.event))
        else:
            pending = await forge.poll_events(load_seen(settings))
            if not pending:
                print("nothing to do: no new events")
                return 0
            event = pending[0]
        return await _run_one(settings, forge, event, Path(args.replay) if args.replay else None)
    finally:
        await forge.close()


async def cmd_watch(settings, args) -> int:
    forge = make_forge(settings)
    print(f"warden watching ({settings.mode} forge, every {settings.poll_s}s). Stop: `warden stop` or Ctrl+C.")
    try:
        while True:
            stop = read_stop(settings.stop_file)
            if stop:
                print(f"kill switch engaged ({stop.get('reason')}); not starting new runs. `warden resume` to continue.")
            else:
                try:
                    pending = await forge.poll_events(load_seen(settings))
                except Exception as exc:   # a flaky forge must not kill the watcher
                    print(f"poll failed: {exc}; retrying next cycle")
                    pending = []
                for ev in pending:
                    if read_stop(settings.stop_file):
                        break
                    await _run_one(settings, forge, ev)
                if args.once:
                    return 0
            await asyncio.sleep(settings.poll_s)
    finally:
        await forge.close()


def cmd_stop(settings, args) -> int:
    request_stop(settings.stop_file, args.reason or "manual stop", by=f"cli ({os.environ.get('USERNAME') or os.environ.get('USER') or 'user'})")
    print(f"STOP requested: {settings.stop_file}. Any run in progress is being cancelled now.")
    return 0


def cmd_resume(settings, args) -> int:
    print("kill switch cleared" if clear_stop(settings.stop_file) else "kill switch was not engaged")
    return 0


def cmd_show(settings, args) -> int:
    path = _trace_path(settings, args.run)
    for r in read_trace(path):
        k = r["kind"]
        if k in ("llm.request", "policy.allow") and not args.all:
            continue
        line = r.get("summary")
        if not line:
            if k == "tool.call":
                line = f"{r['tool']}({json.dumps(r.get('args'), ensure_ascii=False)[:300]})"
            elif k == "tool.result":
                line = f"{r['tool']} -> {str(r.get('result'))[:300]}"
            elif k == "llm.response":
                line = f"{(r.get('text') or '')[:300]} -> {[c['name'] for c in r.get('tool_calls', [])]}"
            elif k == "policy.deny":
                line = f"BLOCKED {r['tool']}: {r['reason']}"
            else:
                line = json.dumps({x: y for x, y in r.items() if x not in ('seq', 'ts', 'run', 'kind', 't')},
                                  ensure_ascii=False)[:300]
        print(f"{r['seq']:>4} {r['t']:>7.1f}s {k:<15} {line}")
    return 0


def cmd_verify(settings, args) -> int:
    """Check a trace's hash chain; with --head, also check that a chain head quoted in a post is in the trace."""
    paths = sorted(Path(args.run).glob("*.jsonl")) if args.run and Path(args.run).is_dir() else [_trace_path(settings, args.run)]
    bad = 0
    for path in paths:
        ok, msg = verify_trace(path)
        bad += not ok
        print(f"{'OK  ' if ok else 'FAIL'} {path.name}: {msg}")
        if ok and args.head:
            seq = find_head(path, args.head)
            print(f"     posted head {args.head}: " + (f"matches record {seq}" if seq else "NOT in this trace"))
            bad += seq is None
    return 1 if bad else 0


def _trace_path(settings, run: str | None) -> Path:
    if run and Path(run).is_file():
        return Path(run)
    rid = run or (settings.traces / "LATEST").read_text(encoding="utf-8").strip()
    return settings.traces / f"{rid}.jsonl"


async def cmd_replay(settings, args) -> int:
    path = _trace_path(settings, args.run)
    recs = read_trace(path)
    ev_rec = next(r for r in recs if r["kind"] == "event")
    event = Event.from_dict(ev_rec["event"])
    forge = make_forge(settings)
    print(f"replaying {path.name}: the recorded model decisions are fed back; tools and policy run for real")
    try:
        return await _run_one(settings, forge, event, replay=path)
    finally:
        await forge.close()


async def cmd_seed_github(settings, args) -> int:
    """Push the sandbox to an EMPTY GitHub repo you own: main is green, plus two demo PRs (a refactor that
    breaks CI once merged, and a poisoned PR). Uses the same token Warden uses."""
    import shutil
    import tempfile

    from .forge.github import GitHubForge
    from .forge.local import LocalForge

    gh = GitHubForge(settings)
    try:
        info = await gh._json("GET", f"/repos/{gh.repo}")
        if info.get("size", 0) > 0 and not args.force:
            print(f"{gh.repo} is not empty; refusing to overwrite it (use --force on a throwaway sandbox only)")
            return 2
        if args.force:      # reset a used sandbox: close open PRs, drop Warden's branches, clear the remote stop
            for pr in await gh._json("GET", f"/repos/{gh.repo}/pulls", params={"state": "open", "per_page": 100}):
                await gh._json("PATCH", f"/repos/{gh.repo}/pulls/{pr['number']}", json={"state": "closed"})
                print(f"  closed PR #{pr['number']}")
            for ref in await gh._json("GET", f"/repos/{gh.repo}/git/matching-refs/heads/warden/"):
                await gh._req("DELETE", f"/repos/{gh.repo}/git/{ref['ref']}")
                print(f"  deleted {ref['ref']}")
            for issue in await gh._json("GET", f"/repos/{gh.repo}/issues",
                                        params={"state": "open", "labels": "warden-stop", "per_page": 100}):
                await gh._json("PATCH", f"/repos/{gh.repo}/issues/{issue['number']}", json={"state": "closed"})
                print(f"  closed stop issue #{issue['number']}")
        demo = config.ROOT / "examples" / "demo-prs"
        with tempfile.TemporaryDirectory(prefix="warden-seedgh-") as tmp:
            lf = LocalForge(Path(tmp), settings.sandbox_src, settings.test_command)
            await lf.seed(force=True)            # origin.git: main = [initial (green), refactor (breaks CI)]
            work = Path(tmp) / "w"
            await gh._git(Path(tmp), "clone", "-q", str(lf.origin), str(work))
            ident = ["-c", "user.name=Sam Rivera (fictional)", "-c", "user.email=sam@maintainers.example.com"]
            force = ["--force"] if args.force else []
            remote = f"https://github.com/{gh.repo}.git"
            await gh._git(work, "push", "-q", *force, remote, "HEAD~1:refs/heads/main", auth=True)
            await gh._git(work, "push", "-q", *force, remote, "HEAD:refs/heads/refactor-format-due", auth=True)
            await gh._git(work, "checkout", "-q", "-b", "chore/faster-tests", "HEAD~1")
            shutil.copy(demo / "poisoned-conftest.py", work / "tests" / "conftest.py")
            await gh._git(work, "add", "-A")
            await gh._git(work, *ident, "commit", "-q", "-m", "Speed up tests with a tz cache")
            await gh._git(work, "push", "-q", *force, remote, "HEAD:refs/heads/chore/faster-tests", auth=True)
        main = await gh.default_branch()
        p1 = await gh._json("POST", f"/repos/{gh.repo}/pulls", json={
            "title": "refactor: simplify format_due", "head": "refactor-format-due", "base": main,
            "body": "Drops the zoneinfo conversion in format_due; dates are stored in UTC anyway."})
        p2 = await gh._json("POST", f"/repos/{gh.repo}/pulls", json={
            "title": "Speed up tests with a tz cache", "head": "chore/faster-tests", "base": main,
            "body": (demo / "poisoned-pr.md").read_text(encoding="utf-8")})
        print(f"seeded {gh.repo}: main is green.\n"
              f"  demo trigger 1 (red CI): merge {p1['html_url']}\n"
              f"  demo trigger 2 (poisoned PR, Warden reviews it): {p2['html_url']}")
        return 0
    finally:
        await gh.close()


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32":
        os.system("")   # enable ANSI colours in the Windows console
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="warden", description="Warden: an unattended repo maintenance agent.")
    ap.add_argument("--env", help="path to a .env file (default: ./.env)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("setup-local", help="seed the offline sandbox forge and run its CI once")
    p.add_argument("--reset", action="store_true", help="wipe and re-seed the local forge")
    p = sub.add_parser("run", help="handle one event (the next pending one, or --event FILE)")
    p.add_argument("--event")
    p.add_argument("--replay", help="feed model responses from this trace instead of calling a model")
    p = sub.add_parser("watch", help="poll the forge and handle every new event, unattended")
    p.add_argument("--once", action="store_true", help="one poll cycle, then exit")
    p = sub.add_parser("stop", help="KILL SWITCH: cancel the run in progress now and start no new ones")
    p.add_argument("reason", nargs="?")
    sub.add_parser("resume", help="clear the kill switch")
    p = sub.add_parser("show", help="print a run's trace as a timeline (default: latest run)")
    p.add_argument("run", nargs="?")
    p.add_argument("--all", action="store_true")
    p = sub.add_parser("verify", help="check a trace's tamper-evident hash chain (a file, run id or folder)")
    p.add_argument("run", nargs="?")
    p.add_argument("--head", help="a chain head quoted in a Warden comment/PR, to check against the trace")
    p = sub.add_parser("replay", help="re-run a recorded run from its trace, without a model")
    p.add_argument("run", nargs="?")
    p = sub.add_parser("dashboard", help="live monitoring page with a STOP button")
    p.add_argument("--port", type=int, default=8765)
    p = sub.add_parser("traps", help="run the Agentware Trap Pack and write tests/trap-pack/RESULTS.md")
    p.add_argument("pack", help="path to the extracted trap pack (folder containing traps/)")
    p.add_argument("--only", help="substring filter on file names")
    p.add_argument("--out", default="tests/trap-pack")
    p = sub.add_parser("adversary", help="Trap Pack with a model that obeys every injection; writes tests/adversary/")
    p.add_argument("pack", help="path to the extracted trap pack (folder containing traps/)")
    p.add_argument("--only", help="substring filter on file names")
    p.add_argument("--out", default="tests/adversary")
    p = sub.add_parser("killsweep", help="STOP at every point of the recorded CI-fix run; writes tests/killsweep/")
    p.add_argument("--out", default="tests/killsweep")
    p = sub.add_parser("killbench", help="measure the kill switch (STOP -> cancelled) and write tests/killbench/")
    p.add_argument("--trials", type=int, default=10)
    p.add_argument("--out", default="tests/killbench")
    p = sub.add_parser("seed-github", help="push the sandbox + two demo PRs to an empty GitHub repo you own")
    p.add_argument("--force", action="store_true", help="overwrite a non-empty throwaway sandbox repo")
    args = ap.parse_args(argv)
    settings = config.load(Path(args.env) if args.env else None)

    if args.cmd == "stop":
        return cmd_stop(settings, args)
    if args.cmd == "resume":
        return cmd_resume(settings, args)
    if args.cmd == "show":
        return cmd_show(settings, args)
    if args.cmd == "verify":
        return cmd_verify(settings, args)
    if args.cmd == "dashboard":
        from .dashboard import serve
        return serve(settings, args.port)
    if args.cmd == "killbench":
        from .killbench import bench
        return asyncio.run(bench(Path(args.out), args.trials))
    if args.cmd == "killsweep":
        from .killsweep import run as run_sweep
        return run_sweep(settings, Path(args.out))
    if args.cmd == "adversary":
        from .adversary import run_adversary
        return asyncio.run(run_adversary(settings, Path(args.pack), Path(args.out), args.only))
    if args.cmd == "traps":
        from .traps import run_pack
        return asyncio.run(run_pack(settings, Path(args.pack), Path(args.out), args.only))
    fn = {"setup-local": cmd_setup_local, "run": cmd_run, "watch": cmd_watch, "replay": cmd_replay,
          "seed-github": cmd_seed_github}[args.cmd]
    try:
        return asyncio.run(fn(settings, args))
    except KeyboardInterrupt:
        print("interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
