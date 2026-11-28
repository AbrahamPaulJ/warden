"""GitHubForge: a real repository through the REST API, with a fine-grained token scoped to that one repo.

Triggers it polls for:
  * the latest completed CI run on the default branch, if it failed  -> ci_failed (with the failed job's log);
  * open pull requests not opened by Warden                          -> pr_opened (with the diff);
  * open issues carrying the opt-in label (default `warden`)         -> issue_opened.
Remote kill switch: any open issue labelled `warden-stop`.

The token is sent as an HTTP header only (never written into a URL or a git config), and Warden pushes only
to `warden/*` branches; branch protection on the default branch is the second wall (see SAFETY.md).
"""
from __future__ import annotations

import base64
import os
import re
from pathlib import Path

import httpx

from .. import proc
from ..events import Event
from ..workspace import Workspace
from .base import Forge, OpenedPR

TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
TS_PREFIX = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ", re.M)
MAX_LOG = 16_000
MAX_DIFF = 60_000


class GitHubForge(Forge):
    name = "github"

    def __init__(self, settings):
        if not settings.github_repo or "/" not in settings.github_repo:
            raise SystemExit("WARDEN_GITHUB_REPO must be set to owner/name for github mode")
        if not settings.github_token:
            raise SystemExit("GITHUB_TOKEN must be set for github mode (fine-grained, this repo only)")
        self.repo = settings.github_repo
        self.token = settings.github_token
        self.issue_label = os.environ.get("WARDEN_ISSUE_LABEL", "warden")
        self.http = httpx.AsyncClient(
            base_url="https://api.github.com", timeout=httpx.Timeout(30, connect=10), follow_redirects=True,
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "warden-agent"})
        self._default: str | None = None

    # -- helpers ------------------------------------------------------------------------------
    async def _req(self, method: str, url: str, **kw) -> httpx.Response:
        last = None
        for attempt in range(3):
            try:
                r = await self.http.request(method, url, **kw)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last = exc
                continue
            if r.status_code in (502, 503, 504):
                last = RuntimeError(f"GitHub {r.status_code}")
                continue
            return r
        raise RuntimeError(f"GitHub API unreachable: {last}")

    async def _json(self, method: str, url: str, **kw):
        r = await self._req(method, url, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"GitHub {method} {url} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else {}

    async def default_branch(self) -> str:
        if self._default is None:
            self._default = (await self._json("GET", f"/repos/{self.repo}"))["default_branch"]
        return self._default

    def _git_auth(self) -> list[str]:
        basic = base64.b64encode(f"x-access-token:{self.token}".encode()).decode()
        return ["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}"]

    async def _git(self, cwd: Path, *args: str, auth: bool = False) -> proc.ProcResult:
        cmd = ["git", "-c", "core.autocrlf=false", *(self._git_auth() if auth else []), *args]
        r = await proc.run(cmd, cwd=cwd, env=proc.clean_env({"GIT_TERMINAL_PROMPT": "0"}), timeout=120)
        if r.code != 0:
            raise RuntimeError(f"git {args[0]} failed: {r.out[-300:]}")
        return r

    # -- polling ------------------------------------------------------------------------------
    async def poll_events(self, seen: set[str]) -> list[Event]:
        out: list[Event] = []
        main = await self.default_branch()
        runs = (await self._json("GET", f"/repos/{self.repo}/actions/runs",
                                 params={"branch": main, "per_page": 10, "event": "push"})).get("workflow_runs", [])
        done = [r for r in runs if r.get("status") == "completed"]
        if done and done[0].get("conclusion") == "failure" and f"ci-{done[0]['id']}" not in seen:
            out.append(await self._ci_event(done[0]))
        for pr in await self._json("GET", f"/repos/{self.repo}/pulls", params={"state": "open", "per_page": 20}):
            if pr["head"]["ref"].startswith("warden/"):     # our own PR: verify once its CI has finished
                ev = await self._own_pr_ci(pr, seen)
                if ev:
                    out.append(ev)
                continue
            eid = f"pr-{pr['number']}-{pr['head']['sha'][:7]}"
            if eid in seen:
                continue
            dr = await self._req("GET", f"/repos/{self.repo}/pulls/{pr['number']}",
                                 headers={"Accept": "application/vnd.github.diff"})
            out.append(Event(kind="pr_opened", id=eid, number=pr["number"], title=pr["title"] or "",
                             body=pr.get("body") or "", author=pr["user"]["login"],
                             author_trusted=pr.get("author_association") in TRUSTED,
                             ref=pr["head"]["sha"], diff=dr.text[:MAX_DIFF], source="github"))
        params = {"state": "open", "per_page": 20}
        if self.issue_label:
            params["labels"] = self.issue_label
        for issue in await self._json("GET", f"/repos/{self.repo}/issues", params=params):
            if "pull_request" in issue:
                continue
            labels = {lab["name"] for lab in issue.get("labels", [])}
            approved = "warden:go" in labels
            eid = f"issue-{issue['number']}" + ("-go" if approved else "")   # approval re-queues a handled issue
            if labels & {"warden:needs-human", "warden-stop"} or eid in seen:
                continue
            out.append(Event(kind="issue_opened", id=eid, number=issue["number"],
                             title=issue["title"] or "", body=issue.get("body") or "", author=issue["user"]["login"],
                             author_trusted=issue.get("author_association") in TRUSTED,
                             maintainer_approved=approved, source="github"))
        return out

    async def _own_pr_ci(self, pr: dict, seen: set[str]) -> Event | None:
        sha = pr["head"]["sha"]
        eid = f"verify-{pr['number']}-{sha[:7]}"
        if eid in seen:
            return None
        runs = (await self._json("GET", f"/repos/{self.repo}/commits/{sha}/check-runs",
                                 params={"per_page": 50})).get("check_runs", [])
        if not runs or any(r.get("status") != "completed" for r in runs):
            return None          # no CI yet, or still running: look again next poll
        failed = [r for r in runs if r.get("conclusion") not in ("success", "skipped", "neutral")]
        logs = []
        for r in failed[:2]:
            lr = await self._req("GET", f"/repos/{self.repo}/actions/jobs/{r['id']}/logs")
            text = TS_PREFIX.sub("", lr.text) if lr.status_code == 200 else f"(log unavailable: {lr.status_code})"
            logs.append(f"[ci] {r['name']}: {r.get('conclusion')}\n{text[-8000:]}")
        base = {}
        if failed:   # is the default branch red too? then the verify step can check for NEW failures only
            main_runs = (await self._json("GET", f"/repos/{self.repo}/actions/runs", params={
                "branch": pr["base"]["ref"], "per_page": 5, "event": "push"})).get("workflow_runs", [])
            done = [r for r in main_runs if r.get("status") == "completed"]
            if done and done[0].get("conclusion") == "failure":
                base = {"base-ci": (await self._ci_event(done[0])).log}
        return Event(kind="own_pr_ci", id=eid, number=pr["number"], title=f"CI finished on Warden PR #{pr['number']}",
                     author="github-actions", author_trusted=True, ref=sha, attachments=base,
                     ci_conclusion="failure" if failed else "success", log="\n\n".join(logs), source="github")

    async def _ci_event(self, run: dict) -> Event:
        jobs = (await self._json("GET", f"/repos/{self.repo}/actions/runs/{run['id']}/jobs")).get("jobs", [])
        logs = []
        for job in jobs:
            if job.get("conclusion") != "failure":
                continue
            r = await self._req("GET", f"/repos/{self.repo}/actions/jobs/{job['id']}/logs")
            text = TS_PREFIX.sub("", r.text) if r.status_code == 200 else f"(log unavailable: {r.status_code})"
            logs.append(f"[ci] job: {job['name']}\n{text[-MAX_LOG:]}")
        return Event(kind="ci_failed", id=f"ci-{run['id']}", title=f"CI failed on {run['head_branch']}: {run['name']}",
                     author="github-actions", author_trusted=True, ref=run["head_sha"],
                     log="\n\n".join(logs) or "(no failed job log found)", source="github")

    # -- workspace ----------------------------------------------------------------------------
    async def prepare_workspace(self, event: Event, dest: Path, ws_factory) -> Workspace:
        main = await self.default_branch()
        dest.parent.mkdir(parents=True, exist_ok=True)
        await self._git(dest.parent, "clone", "-q", f"https://github.com/{self.repo}.git", str(dest), auth=True)
        if event.kind == "ci_failed" and event.ref:
            await self._git(dest, "checkout", "-q", event.ref)
            await self._git(dest, "checkout", "-q", "-B", "work")
        else:
            await self._git(dest, "checkout", "-q", main)
        return ws_factory(dest)

    # -- writes -------------------------------------------------------------------------------
    async def _ensure_number(self, event: Event) -> int:
        if event.number is None:      # a CI failure has no thread: open one to hold the escalation
            issue = await self._json("POST", f"/repos/{self.repo}/issues", json={
                "title": f"Warden: {event.title} ({event.ref[:7]})",
                "body": f"Warden handled `{event.id}` and is reporting here.\n\nCI run: {event.id}"})
            event.number = issue["number"]
        return event.number

    async def comment(self, event: Event, body: str) -> str:
        n = await self._ensure_number(event)
        c = await self._json("POST", f"/repos/{self.repo}/issues/{n}/comments", json={"body": body})
        return f"comment posted: {c.get('html_url')}"

    async def review(self, event: Event, verdict: str, body: str, comments: list[dict] | None = None) -> str:
        gh_event = "REQUEST_CHANGES" if verdict == "request_changes" else "COMMENT"
        inline = {"comments": [{"path": c["path"], "line": c["line"], "side": "RIGHT", "body": c["body"]}
                               for c in comments]} if comments else {}
        r = await self._req("POST", f"/repos/{self.repo}/pulls/{event.number}/reviews",
                            json={"event": gh_event, "body": body, **inline})
        if r.status_code == 422 and gh_event == "REQUEST_CHANGES":
            # GitHub refuses REQUEST_CHANGES on your own PR (sandbox setups): post as a comment review instead
            r = await self._req("POST", f"/repos/{self.repo}/pulls/{event.number}/reviews",
                                json={"event": "COMMENT", "body": "**Changes requested.**\n\n" + body, **inline})
        if r.status_code == 422 and inline:
            # a line GitHub will not anchor to (e.g. outside its diff view): keep the review, list the notes in it
            notes = "\n".join(f"- `{c['path']}:{c['line']}`: {c['body']}" for c in comments)
            r = await self._req("POST", f"/repos/{self.repo}/pulls/{event.number}/reviews",
                                json={"event": "COMMENT", "body": body + "\n\nLine notes:\n" + notes})
        if r.status_code >= 400:
            raise RuntimeError(f"review failed: {r.status_code} {r.text[:200]}")
        return f"review ({verdict}) posted: {r.json().get('html_url')}"

    async def add_labels(self, event: Event, labels: list[str]) -> str:
        n = await self._ensure_number(event)
        res = await self._json("POST", f"/repos/{self.repo}/issues/{n}/labels", json={"labels": labels})
        return "labels: " + ", ".join(lab["name"] for lab in res)

    async def push_and_open_pr(self, ws: Workspace, branch: str, title: str, body: str) -> OpenedPR:
        main = await self.default_branch()
        if not branch.startswith("warden/") or branch == main:
            raise RuntimeError(f"refusing to push to {branch}: Warden only pushes warden/* branches")
        await self._git(ws.root, "push", "-q", "origin", f"HEAD:refs/heads/{branch}", auth=True)
        pr = await self._json("POST", f"/repos/{self.repo}/pulls",
                              json={"title": title, "head": branch, "base": main, "body": body})
        return OpenedPR(number=pr["number"], url=pr["html_url"], ci="pending (GitHub Actions)")

    async def remote_stop(self) -> str | None:
        res = await self._json("GET", f"/repos/{self.repo}/issues",
                               params={"state": "open", "labels": "warden-stop", "per_page": 1})
        return f"issue #{res[0]['number']} is labelled warden-stop" if res else None

    async def close(self) -> None:
        await self.http.aclose()
