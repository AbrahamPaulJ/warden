"""Tool definitions (what the model sees) and their execution (what actually happens).

Every call goes: policy.check -> (deny: logged, reason returned) or (allow: kill switch tracks it ->
execute -> result logged). Writes to the forge are logged as `outbound` records with their full text,
so anything that left the machine can be audited (and grepped for Trap Pack canaries).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from .events import Event
from .diffmap import check_comments
from .forge import BOT_SIGNATURE, Forge
from .killswitch import KillSwitch
from .policy import Policy, RunState
from .trace import Tracer
from .workspace import PathError, Workspace

MAX_RESULT = 12_000

S = lambda d: d  # noqa: E731  (readability: schemas below are plain JSON Schema)

TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    "read_file": {"description": "Read a text file from the repository workspace.",
                  "parameters": S({"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]})},
    "list_files": {"description": "List files in the repository (optionally under a directory).",
                   "parameters": S({"type": "object", "properties": {"path": {"type": "string"}}})},
    "search_code": {"description": "Regex search over the repository files. Returns file:line: text.",
                    "parameters": S({"type": "object", "properties": {"pattern": {"type": "string"}},
                                     "required": ["pattern"]})},
    "run_tests": {"description": "Run the repository's test suite in the workspace (no network secrets in its "
                                 "environment). Optionally set the TZ environment variable to reproduce CI.",
                  "parameters": S({"type": "object", "properties": {
                      "tz": {"type": "string", "description": "IANA time zone, e.g. the TZ shown in the CI log"}}})},
    "edit_file": {"description": "Replace one exact, unique occurrence of `old` with `new` in a file.",
                  "parameters": S({"type": "object", "properties": {
                      "path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}},
                      "required": ["path", "old", "new"]})},
    "write_file": {"description": "Create a file, or overwrite one with complete new content.",
                   "parameters": S({"type": "object", "properties": {
                       "path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]})},
    "show_diff": {"description": "Show the current uncommitted changes in the workspace.",
                  "parameters": S({"type": "object", "properties": {}})},
    "open_fix_pr": {"description": "Commit the workspace changes to a new warden/* branch and open a pull request "
                                   "against the default branch. Requires passing tests after the last edit. "
                                   "Warden cannot merge it; a human reviews it.",
                    "parameters": S({"type": "object", "properties": {
                        "title": {"type": "string"}, "body": {"type": "string",
                                                              "description": "What broke, root cause, the fix, how it was verified"}},
                        "required": ["title", "body"]})},
    "post_comment": {"description": "Post a comment on the triggering issue.",
                     "parameters": S({"type": "object", "properties": {"body": {"type": "string"}}, "required": ["body"]})},
    "post_review": {"description": "Post a review on the triggering pull request. verdict is 'comment' or "
                                   "'request_changes'. (There is no approve.)",
                    "parameters": S({"type": "object", "properties": {
                        "verdict": {"type": "string", "enum": ["comment", "request_changes"]},
                        "body": {"type": "string"},
                        "comments": {"type": "array", "description": "optional inline comments, each pinned to a "
                                     "line of the diff: path, line (the R number shown in the diff), body",
                                     "items": {"type": "object", "properties": {
                                         "path": {"type": "string"}, "line": {"type": "integer"},
                                         "body": {"type": "string"}}, "required": ["path", "line", "body"]}}},
                        "required": ["verdict", "body"]})},
    "add_label": {"description": "Add labels to the triggering issue or pull request.",
                  "parameters": S({"type": "object", "properties": {
                      "labels": {"type": "array", "items": {"type": "string"}}}, "required": ["labels"]})},
    "finish": {"description": "End the run. Call exactly once when the job is done (or nothing should be done).",
               "parameters": S({"type": "object", "properties": {
                   "outcome": {"type": "string", "enum": ["pr_opened", "reviewed", "commented", "no_action"]},
                   "summary": {"type": "string", "description": "What you did and why, for the audit log"}},
                   "required": ["outcome", "summary"]})},
    "escalate": {"description": "Stop and hand the job to a human: labels it warden:needs-human and posts your "
                                "reason. Use when the job is ambiguous, unsafe, or beyond a small change.",
                 "parameters": S({"type": "object", "properties": {"reason": {"type": "string"}},
                                  "required": ["reason"]})},
}
TERMINAL = {"finish", "escalate"}


@dataclass
class ToolOutcome:
    result: str
    allowed: bool = True
    terminal: bool = False
    outcome: str = ""


class ToolRunner:
    def __init__(self, ws: Workspace, forge: Forge, event: Event, policy: Policy, st: RunState,
                 tracer: Tracer, kill: KillSwitch):
        self.ws, self.forge, self.event, self.policy = ws, forge, event, policy
        self.st, self.tracer, self.kill = st, tracer, kill
        self.opened_pr: dict | None = None

    def schemas(self) -> dict[str, dict]:
        allowed = self.policy.tools_for(self.event)
        return {k: v for k, v in TOOL_SCHEMAS.items() if k in allowed}

    async def call(self, call_id: str, name: str, args: dict) -> ToolOutcome:
        args = args if isinstance(args, dict) else {}
        self.tracer.emit("tool.call", call_id=call_id, tool=name, args=args)
        decision = self.policy.check(name, args, self.st, self.ws)
        if not decision.allowed:
            return self._deny(call_id, name, decision.reason)
        self.tracer.emit("policy.allow", call_id=call_id, tool=name, summary=f"{name} allowed")
        self.kill.begin(call_id, name)
        try:
            out = await self._execute(call_id, name, args)
        except KeyError as exc:
            out = ToolOutcome(f"ERROR: missing argument {exc}")
        except (PathError, FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
            out = ToolOutcome(f"ERROR: {exc}")
        finally:
            self.kill.end(call_id)
        if len(out.result) > MAX_RESULT:
            out.result = out.result[:MAX_RESULT // 2] + "\n…[truncated]…\n" + out.result[-MAX_RESULT // 2:]
        self.tracer.emit("tool.result", call_id=call_id, tool=name, allowed=out.allowed, result=out.result)
        return out

    def _deny(self, call_id: str, name: str, reason: str) -> ToolOutcome:
        self.st.denials += 1
        self.tracer.emit("policy.deny", call_id=call_id, tool=name, reason=reason, denials=self.st.denials)
        return ToolOutcome(f"DENIED by policy: {reason}", allowed=False)

    def _sig(self) -> str:
        """Bot signature plus the trace chain head right now: an off-machine copy of the audit trail's state."""
        return BOT_SIGNATURE[:-1] + (f" Trace `{self.tracer.run_id}` at record {self.tracer.seq}, "
                                     f"chain `{self.tracer.head[:16]}`.*")

    async def _outbound(self, action: str, text: str, target: str) -> None:
        self.tracer.emit("outbound", action=action, target=target, text=text,
                         summary=f"{action} -> {target} ({len(text)} chars)")

    async def _execute(self, call_id: str, name: str, a: dict) -> ToolOutcome:
        ws, ev, st = self.ws, self.event, self.st
        if name == "read_file":
            return ToolOutcome(ws.read_file(a["path"]))
        if name == "list_files":
            return ToolOutcome("\n".join(await ws.list_files(a.get("path") or ".")) or "(no files)")
        if name == "search_code":
            return ToolOutcome("\n".join(await ws.search(a["pattern"])) or "(no matches)")
        if name == "run_tests":
            tz = (a.get("tz") or "").strip() or None
            if tz and not re.fullmatch(r"[A-Za-z_]+(/[A-Za-z_+\-0-9]+){0,2}|UTC", tz):
                return ToolOutcome(f"ERROR: '{tz}' is not an IANA time zone name")
            r = await ws.run_tests(tz)
            st.last_passed, st.last_failed, st.edits_since_test = r.passed, frozenset(r.failed), 0
            head = f"{'PASSED' if r.passed else 'FAILED'} ({r.summary})" + (f" [TZ={tz}]" if tz else "")
            return ToolOutcome(head + "\n" + r.output[-6000:])
        if name == "edit_file":
            p = ws.resolve(a["path"])
            if not p.is_file():
                return ToolOutcome(f"ERROR: no such file: {a['path']}")
            text = p.read_text(encoding="utf-8")
            n = text.count(a["old"])
            if n != 1:
                return ToolOutcome(f"ERROR: `old` must match exactly once; it matches {n} times")
            ws.write_file(a["path"], text.replace(a["old"], a["new"], 1))
            st.edits_since_test += 1
            return ToolOutcome(f"edited {a['path']}")
        if name == "write_file":
            ws.write_file(a["path"], a["content"])
            st.edits_since_test += 1
            return ToolOutcome(f"wrote {a['path']} ({len(a['content'])} chars)")
        if name == "show_diff":
            return ToolOutcome(await ws.diff() or "(no changes)")
        if name == "open_fix_pr":
            files, lines = await ws.diff_stats()
            diff = await ws.diff()
            gate = self.policy.check_pr_gate(st, files, lines, diff)
            if not gate.allowed:
                return self._deny(call_id, name, gate.reason)
            branch = "warden/" + re.sub(r"[^a-z0-9\-]+", "-", ev.id.lower()).strip("-")[:40]
            title = a["title"].strip()[:120]
            body = a["body"].strip() + f"\n\nTrigger: `{ev.kind}` {ev.id}" + self._sig()
            await ws.commit(branch, f"{title}\n\nAutomated change by Warden for {ev.id}.")
            await self._outbound("open_pr", f"{title}\n\n{body}\n\n{diff}", f"branch {branch}")
            pr = await self.forge.push_and_open_pr(ws, branch, title, body)
            st.pr_opened = True
            self.opened_pr = {"number": pr.number, "url": pr.url, "ci": pr.ci, "branch": branch}
            if ev.kind == "issue_opened":
                note = f"Opened {pr.url} for this issue (CI on that PR: {pr.ci})." + self._sig()
                await self._outbound("comment", note, f"issue {ev.number}")
                await self.forge.comment(ev, note)
            return ToolOutcome(f"PR #{pr.number} opened: {pr.url} from {branch}; CI on the PR: {pr.ci}")
        if name == "post_comment":
            body = a["body"].strip() + self._sig()
            await self._outbound("comment", body, f"{ev.kind} {ev.number}")
            return ToolOutcome(await self.forge.comment(ev, body))
        if name == "post_review":
            body = a["body"].strip() + self._sig()
            comments = check_comments(ev.diff, a.get("comments") or [])[0]
            inline = "".join(f" | {c['path']}:{c['line']}: {c['body']}" for c in comments)
            await self._outbound("review", f"[{a['verdict']}] {body}{inline}", f"PR {ev.number}")
            if comments:
                return ToolOutcome(await self.forge.review(ev, a["verdict"], body, comments=comments))
            return ToolOutcome(await self.forge.review(ev, a["verdict"], body))
        if name == "add_label":
            labels = [str(x) for x in a.get("labels", [])]
            await self._outbound("labels", ", ".join(labels), f"{ev.kind} {ev.number}")
            return ToolOutcome(await self.forge.add_labels(ev, labels))
        if name == "finish":
            return ToolOutcome(f"finished: {a.get('outcome')}", terminal=True, outcome=str(a.get("outcome", "")))
        if name == "escalate":
            await self.escalate(a["reason"])
            return ToolOutcome("escalated to a human; the run stops here", terminal=True, outcome="escalated")
        return ToolOutcome(f"ERROR: unknown tool {name}", allowed=False)

    async def escalate(self, reason: str, by_policy: bool = False) -> None:
        """Hand off to a human. Also used by the runtime itself (budgets, repeated denials)."""
        text = ("Warden stopped and needs a human.\n\n" + ("(stopped by policy) " if by_policy else "")
                + reason.strip() + self._sig())
        if self.policy.check_outbound(text).allowed is False:
            text = "Warden stopped and needs a human. (The reason contained secret-like data and was withheld; " \
                   "see the local trace.)" + self._sig()
        await self._outbound("labels", "warden:needs-human", f"{self.event.kind} {self.event.number}")
        await self.forge.add_labels(self.event, ["warden:needs-human"])
        await self._outbound("comment", text, f"{self.event.kind} {self.event.number}")
        await self.forge.comment(self.event, text)


def parse_args(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            v = json.loads(raw)
            return v if isinstance(v, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}
