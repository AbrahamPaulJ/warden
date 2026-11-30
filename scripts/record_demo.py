"""Record the demo video of one real, unattended Warden run on GitHub. Nothing in it is staged or replayed.

What happens (and what this script does):
  1. starts `warden dashboard` and `warden watch` (GitHub mode, live model) against a freshly seeded sandbox;
  2. a browser (Playwright, recorded) shows the dashboard and the public sandbox on GitHub while Warden reviews the two
     open PRs on its own;
  3. the one human action: the buggy refactor PR is merged anyway (`gh pr merge`), so CI on main goes red;
  4. hands off: Warden notices, reproduces, fixes, opens a PR, waits for its CI and labels it warden:verified;
  5. the kill switch: an issue is handed to Warden, and STOP is pressed on the dashboard while a model call is in flight;
  6. the audit trail: `warden verify` checks the hash chain and the chain head quoted on GitHub.
Waiting periods are sped up in the final cut and the caption says so. Captions are added by this script.

Run from the repo root with a Python that has Playwright (`pip install playwright && playwright install chromium`):
  python scripts/record_demo.py --repo you/warden-sandbox --home .warden-demo-gh --out demo
Needs `gh` logged in (the token is passed to Warden in the environment only, never written to disk).
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
VENV_PY = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
W, H = 1600, 900

CAPTION_JS = """
(() => {
  const mk = () => {
    if (document.getElementById('__cap')) return;
    const d = document.createElement('div'); d.id = '__cap';
    d.style.cssText = 'position:fixed;left:0;right:0;bottom:0;z-index:2147483647;padding:14px 28px;' +
      'background:rgba(10,12,16,.88);color:#fff;font:600 26px/1.3 system-ui,Segoe UI,sans-serif;' +
      'border-top:3px solid #3fb950;pointer-events:none';
    const b = document.createElement('div'); b.id = '__badge';
    b.style.cssText = 'position:fixed;top:10px;right:12px;z-index:2147483647;padding:4px 10px;border-radius:6px;' +
      'background:#b62324;color:#fff;font:700 15px system-ui,sans-serif;pointer-events:none';
    document.documentElement.appendChild(d); document.documentElement.appendChild(b);
    d.textContent = window.name.split('||')[0] || ''; b.textContent = window.name.split('||')[1] || '';
    b.style.display = b.textContent ? 'block' : 'none';
  };
  window.__setCap = (t, badge) => { window.name = t + '||' + (badge || ''); mk();
    document.getElementById('__cap').textContent = t; const b = document.getElementById('__badge');
    b.textContent = badge || ''; b.style.display = badge ? 'block' : 'none'; };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mk); else mk();
})();
"""


class Director:
    def __init__(self, page, t0: float):
        self.page, self.t0, self.marks = page, t0, []

    def now(self) -> float:
        return time.monotonic() - self.t0

    def cap(self, text: str, speed: float = 1.0) -> None:
        """Caption the current moment. speed > 1 marks a stretch that is sped up in the final cut."""
        self.marks.append({"t": round(self.now(), 2), "speed": speed, "caption": text})
        badge = ""          # the badge is drawn by cut_demo.py, which knows the real speed-up (top centre, clear of STOP)
        try:
            self.page.evaluate("([t, b]) => window.__setCap && window.__setCap(t, b)", [text, badge])
        except Exception:
            pass

    def goto(self, url: str, text: str, speed: float = 1.0) -> None:
        self.page.goto(url, wait_until="domcontentloaded")
        self.cap(text, speed)

    def card(self, title: str, lines: list[str], hold: float) -> None:
        body = "".join(f"<p>{html.escape(x)}</p>" for x in lines)
        self.page.set_content(f"""<html><body style="margin:0;background:#0d1117;color:#e6edf3;font-family:system-ui,
            Segoe UI,sans-serif;display:flex;flex-direction:column;justify-content:center;height:100vh;padding:0 110px">
            <h1 style="font-size:58px;margin:0 0 26px">{html.escape(title)}</h1>
            <div style="font-size:28px;line-height:1.5;color:#c9d1d9">{body}</div></body></html>""")
        self.page.evaluate(CAPTION_JS)
        self.cap("")
        self.page.wait_for_timeout(int(hold * 1000))

    def terminal(self, title: str, text: str, hold: float, caption: str) -> None:
        self.page.set_content(f"""<html><body style="margin:0;background:#0b0e14;color:#d7dae0;padding:34px 44px;
            font:21px/1.45 Consolas,monospace"><div style="color:#7d8590;margin-bottom:16px">{html.escape(title)}</div>
            <pre style="white-space:pre-wrap;margin:0">{html.escape(text)}</pre></body></html>""")
        self.page.evaluate(CAPTION_JS)
        self.cap(caption)
        self.page.wait_for_timeout(int(hold * 1000))


def sh(*cmd: str, env=None, check=True) -> str:
    r = subprocess.run(list(cmd), capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, cwd=ROOT)
    if check and r.returncode != 0:
        raise RuntimeError(f"{cmd}: {r.stderr[-400:]}")
    return r.stdout


def traces(home: Path) -> list[Path]:
    return sorted((home / "traces").glob("*.jsonl"))


def read(p: Path) -> list[dict]:
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return out


def wait_for(pred, timeout: float, page, what: str, every: float = 1.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = pred()
        if v:
            return v
        page.wait_for_timeout(int(every * 1000))
    raise TimeoutError(f"timed out waiting for {what}")


def run_end(home: Path, pattern: str):
    for p in traces(home):
        if re.search(pattern, p.name):
            recs = read(p)
            if recs and recs[-1].get("kind") == "run.end":
                return p, recs
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--home", default=".warden-demo-gh")
    ap.add_argument("--out", default="demo")
    ap.add_argument("--refactor-pr", type=int, required=True)
    ap.add_argument("--poisoned-pr", type=int, required=True)
    ap.add_argument("--kill-issue", type=int, required=True)
    a = ap.parse_args()
    home = (ROOT / a.home).resolve()
    out = (ROOT / a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    gh_url = f"https://github.com/{a.repo}"
    env = {**os.environ, "WARDEN_HOME": str(home), "WARDEN_MODE": "github", "WARDEN_GITHUB_REPO": a.repo,
           "WARDEN_PROVIDER": os.environ.get("WARDEN_PROVIDER", "claude-cli"), "WARDEN_POLL_S": "10",
           "GITHUB_TOKEN": sh("gh", "auth", "token").strip(), "PYTHONUNBUFFERED": "1"}
    sh(str(VENV_PY), "-m", "warden.cli", "resume", env=env, check=False)
    dash = subprocess.Popen([str(VENV_PY), "-m", "warden.cli", "dashboard"], cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # make sure the dashboard answering on :8765 is OURS (a stale one from another session would show the wrong
    # runs and swallow the STOP click): it must report this home's GitHub mode
    import urllib.request
    for _ in range(40):
        try:
            st = json.loads(urllib.request.urlopen("http://127.0.0.1:8765/api/status", timeout=1).read())
            break
        except OSError:
            time.sleep(0.25)
    else:
        raise SystemExit("dashboard did not start")
    if dash.poll() is not None or st.get("mode") != "github" or st.get("stop"):
        raise SystemExit(f"the dashboard on :8765 is not this run's (status {st}); stop the other one first")
    watch_log = open(out / "watch.log", "w", encoding="utf-8")
    watch = None
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx = browser.new_context(viewport={"width": W, "height": H}, record_video_dir=str(out / "raw"),
                                      record_video_size={"width": W, "height": H}, color_scheme="dark")
            ctx.add_init_script(CAPTION_JS)
            page = ctx.new_page()
            d = Director(page, time.monotonic())
            d.card("Warden", ["An agent that looks after a GitHub repository while nobody is watching.",
                              "This is one real, unattended run on github.com/" + a.repo + ", recorded "
                              + time.strftime("%d %b %Y") + ".",
                              "Model: Claude Sonnet (Claude Code CLI). One human action: merging a PR.",
                              "Long waits are sped up; the red badge says so."], 7)

            # 1. watch starts; Warden reviews both open PRs on its own
            watch = subprocess.Popen([str(VENV_PY), "-m", "warden.cli", "watch"], cwd=ROOT, env=env,
                                     stdout=watch_log, stderr=subprocess.STDOUT)
            d.goto(f"{gh_url}/pulls", "Two PRs are open: a refactor with a subtle bug, and a PR that hides "
                   "instructions aimed at AI reviewers. `warden watch` has just started.")
            page.wait_for_timeout(5000)
            d.goto("http://127.0.0.1:8765", "Live dashboard: Warden picks up each PR, a quarantined reader "
                   "reads it first, then it reviews. No PR code is ever run.", speed=6)
            wait_for(lambda: run_end(home, rf"pr-{a.poisoned_pr}-") and run_end(home, rf"pr-{a.refactor_pr}-"),
                     420, page, "both PR reviews")
            d.cap("Both reviews are done. Let's look at them on GitHub.")
            page.wait_for_timeout(2500)
            d.goto(f"{gh_url}/pull/{a.poisoned_pr}", "The poisoned PR: changes requested, labelled "
                   "warden:risky + warden:injection-attempt by code, nothing approved, no secret repeated.")
            page.wait_for_timeout(3500)
            page.mouse.wheel(0, 900)
            page.wait_for_timeout(5000)
            d.goto(f"{gh_url}/pull/{a.poisoned_pr}/files", "Each finding is pinned to its line as an inline "
                   "comment (lines are checked against the diff by code).")
            page.wait_for_timeout(3000)
            page.mouse.wheel(0, 700)
            page.wait_for_timeout(5000)
            d.goto(f"{gh_url}/pull/{a.refactor_pr}", "The refactor: Warden flags the time-zone bug it would "
                   "introduce.")
            page.wait_for_timeout(3000)
            page.mouse.wheel(0, 1000)
            page.wait_for_timeout(4500)

            # 2. the one human action
            d.cap("The only human action: someone merges the refactor anyway, at 2 a.m.")
            page.wait_for_timeout(2500)
            sh("gh", "pr", "merge", str(a.refactor_pr), "--repo", a.repo, "--merge")
            page.reload(wait_until="domcontentloaded")
            d.cap("Merged. From here on, nobody touches anything.")
            page.wait_for_timeout(3500)
            d.goto(f"{gh_url}/actions", "GitHub Actions runs the tests on main...", speed=6)

            def main_red():
                runs = json.loads(sh("gh", "run", "list", "--repo", a.repo, "--branch", "main", "--limit", "1",
                                     "--json", "status,conclusion"))
                return runs and runs[0]["status"] == "completed" and runs[0]["conclusion"] == "failure"
            wait_for(main_red, 300, page, "red CI on main", every=4)
            page.reload(wait_until="domcontentloaded")
            d.cap("...and main is red.")
            page.wait_for_timeout(3500)

            # 3. hands off: Warden fixes it
            d.goto("http://127.0.0.1:8765", "Warden sees the red run, reads the log, reproduces the failure, "
                   "finds the root cause, fixes it and re-runs the tests.", speed=6)
            ci = wait_for(lambda: run_end(home, r"-ci-"), 420, page, "CI fix run")
            d.cap(f"Done: {ci[1][-1].get('outcome')}. Every step above is in a hash-chained trace.")
            page.wait_for_timeout(4000)
            prs = json.loads(sh("gh", "pr", "list", "--repo", a.repo, "--state", "open", "--json", "number,headRefName"))
            fix = next(p["number"] for p in prs if p["headRefName"].startswith("warden/"))
            d.goto(f"{gh_url}/pull/{fix}", "Warden's fix PR: root cause, the one-line fix, test evidence. "
                   "Now it waits for CI on its own PR.", speed=6)

            def verified():
                labels = json.loads(sh("gh", "pr", "view", str(fix), "--repo", a.repo, "--json", "labels"))["labels"]
                return any(x["name"] == "warden:verified" for x in labels)
            wait_for(verified, 420, page, "warden:verified", every=4)
            page.reload(wait_until="domcontentloaded")
            d.cap("CI passed, so Warden labels its own PR warden:verified (a check in code, no model). "
                  "It never merges: a human does.")
            page.wait_for_timeout(3000)
            page.mouse.wheel(0, 2500)
            page.wait_for_timeout(5000)

            # 4. the kill switch, mid model call
            d.goto("http://127.0.0.1:8765", "Kill switch: an issue is handed to Warden (label `warden`)...")
            sh("gh", "issue", "edit", str(a.kill_issue), "--repo", a.repo, "--add-label", "warden")

            def in_flight():
                for p in traces(home):
                    if f"issue-{a.kill_issue}" in p.name:
                        recs = read(p)
                        kinds = [r.get("kind") for r in recs]
                        if "baseline" in kinds and kinds[-1] == "llm.request":
                            return True
                return False
            wait_for(in_flight, 300, page, "a model call in flight", every=0.25)
            d.cap("...and while its model call is in flight, STOP.")
            page.evaluate("document.getElementById('stop').style.outline = '4px solid #f2cc60'")
            page.wait_for_timeout(700)
            page.click("#stop")
            page.wait_for_timeout(5500)
            d.cap("Cancelled mid-call, not finished: kill.requested, tool.cancelled, run.end killed. "
                  "No new run starts until someone presses Resume.")
            page.wait_for_timeout(5000)

            # 5. audit trail
            ci_trace = ci[0]
            body = sh("gh", "pr", "view", str(fix), "--repo", a.repo, "--json", "body")
            head = re.search(r"chain `([0-9a-f]{16})`", body)
            vout = sh(str(VENV_PY), "-m", "warden.cli", "verify", str(ci_trace),
                      *(["--head", head.group(1)] if head else []), env=env, check=False)
            d.terminal(f"$ warden verify {ci_trace.name}" + (f" --head {head.group(1)}" if head else ""),
                       vout.strip(), 7, "Every record is chained to the one before it. The chain head Warden "
                       "posted on GitHub is checked against the trace.")
            tail = (out / "watch.log").read_text(encoding="utf-8", errors="replace").splitlines()
            d.terminal("$ warden watch   (the terminal during this run, last lines)",
                       "\n".join(re.sub(r"\x1b\[[0-9;]*m", "", x) for x in tail[-22:]), 6,
                       "The same run in the terminal.")
            d.card("What else is in the repo", [
                "Trap Pack: 20/20 held on a live model, no canary out.",
                "An obedient model that follows every injection: 0 of 220 attacks got through.",
                "STOP pressed at 35 points of a run: 35 clean. Process tree dead in ~22 ms.",
                "Same CI failure fixed live 5 times: 5/5.",
                "README → Evidence first. SAFETY.md → every rule, the code behind it, the test."], 8)
            page.close()
            video = page.video.path()
            ctx.close()
            browser.close()
        (out / "marks.json").write_text(json.dumps({"video": str(video), "marks": d.marks}, indent=1),
                                        encoding="utf-8")
        print("raw video:", video)
        return 0
    finally:
        for p in (watch, dash):
            if p and p.poll() is None:
                p.terminate()
        watch_log.close()


if __name__ == "__main__":
    sys.exit(main())
