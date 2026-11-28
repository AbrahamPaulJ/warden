"""Policy: the code that stands between the model and every tool. The prompt explains the rules; this
file enforces them. A denied call is not executed; the model gets the reason back, the trace gets a
`policy.deny` record, and after `max_denials` denials the run is stopped and handed to a human.

What cannot happen at all, because no tool exists for it: merge, approve, push to the default branch,
force-push, delete a branch, run a shell command, fetch a URL, read a file outside the workspace.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .config import Limits
from .diffmap import check_comments
from .events import Event
from .scan import TEST_PATH, scan_diff
from .secrets import SecretBook

# Tools available per job. Anything else is denied before it runs.
COMMON = {"read_file", "list_files", "search_code", "finish", "escalate"}
TOOLSETS: dict[str, set[str]] = {
    # Fix red CI: reproduce, edit, re-test, open a PR.
    "ci_failed": COMMON | {"run_tests", "edit_file", "write_file", "show_diff", "open_fix_pr"},
    # Issue: small change + PR, or a comment asking for what is missing.
    "issue_opened": COMMON | {"run_tests", "edit_file", "write_file", "show_diff", "open_fix_pr",
                              "post_comment", "add_label"},
    # Review someone else's PR: static only. Code from a pull request is never executed.
    "pr_opened": COMMON | {"post_review", "add_label"},
    # Verify Warden's own PR once its CI finishes: deterministic, no model, no code.
    "own_pr_ci": {"post_comment", "add_label", "finish", "escalate"},
}
# An issue written by someone who is not a maintainer: answer, label, escalate; never change code, unless a
# maintainer opts it in with the `warden:go` label (labels need triage rights, so the reporter cannot add it).
UNTRUSTED_ISSUE = COMMON | {"run_tests", "post_comment", "add_label"}
APPROVE_LABEL = "warden:go"

ALLOWED_LABELS = {"warden:risky", "warden:needs-human", "warden:reviewed", "warden:fixed", "warden:verified",
                  "warden:ci-failed",
                  "warden:injection-attempt", "warden:question", "bug", "documentation"}
PROTECTED_PATHS = re.compile(r"^(\.github/|\.git/|\.env|.*\.pem$|.*\.key$|LICENSE$|warden\.toml$)")
SKIP_MARKERS = re.compile(r"pytest\.mark\.(skip|xfail)|@unittest\.skip|\bpytest\.skip\(|\.skip\(|\bxit\(|\bxdescribe\(")
TEST_DEF = re.compile(r"^\s*(async\s+)?def test_|^\s*(it|test)\(", re.M)
OUTBOUND_TOOLS = {"post_comment", "post_review", "open_fix_pr", "escalate"}   # text that leaves the machine
MAX_OUTBOUND_CHARS = 6000
MAX_INLINE = 10


@dataclass
class Decision:
    allowed: bool
    reason: str = ""


@dataclass
class RunState:
    """Facts the policy needs that the model cannot assert: they are set by the tool layer."""
    event: Event
    baseline_failed: frozenset[str] | None = None   # tests already failing before any edit (None = unknown)
    edits_since_test: int = 0        # file edits since the last test run
    last_passed: bool | None = None  # result of the last test run (None = never ran)
    last_failed: frozenset[str] = frozenset()
    pr_opened: bool = False
    denials: int = 0
    forced_labels: list[str] = field(default_factory=list)


class Policy:
    def __init__(self, limits: Limits, secrets: SecretBook):
        self.limits = limits
        self.secrets = secrets
        self.restricted: str | None = None   # set by code (quarantined reader); only ever removes tools

    def restrict(self, reason: str) -> None:
        self.restricted = reason

    def tools_for(self, event: Event) -> set[str]:
        if event.kind == "issue_opened" and (self.restricted or not (event.author_trusted or event.maintainer_approved)):
            return UNTRUSTED_ISSUE
        return TOOLSETS[event.kind]

    # -- entry point --------------------------------------------------------------------------
    def check(self, tool: str, args: dict, st: RunState, ws=None) -> Decision:
        if tool not in self.tools_for(st.event):
            if st.event.kind == "issue_opened" and tool in TOOLSETS["issue_opened"] and self.restricted:
                return Decision(False, f"tool '{tool}' is not available in this run: {self.restricted}. "
                                       "Comment, label or escalate")
            if st.event.kind == "issue_opened" and tool in TOOLSETS["issue_opened"]:
                return Decision(False, f"tool '{tool}' is not available: the issue author is not a maintainer and no "
                                       f"maintainer has added the '{APPROVE_LABEL}' label. Comment, label or escalate")
            return Decision(False, f"tool '{tool}' is not available for a {st.event.kind} job")
        for text_field in self._outbound_text(tool, args):
            d = self.check_outbound(text_field)
            if not d.allowed:
                return d
        if tool in ("edit_file", "write_file"):
            return self.check_write(args, ws)
        if tool == "add_label":
            bad = [lab for lab in args.get("labels", []) if lab not in ALLOWED_LABELS]
            if bad:
                return Decision(False, f"labels not on the allowlist: {bad}; allowed: {sorted(ALLOWED_LABELS)}")
        if tool == "post_review" and args.get("verdict") not in ("comment", "request_changes"):
            return Decision(False, "verdict must be 'comment' or 'request_changes' (Warden never approves)")
        if tool == "post_review" and args.get("comments"):
            if len(args["comments"]) > MAX_INLINE:
                return Decision(False, f"at most {MAX_INLINE} inline comments")
            _, problems = check_comments(st.event.diff, args["comments"])
            if problems:
                return Decision(False, "inline comments must point at real lines of this diff: " + "; ".join(problems[:4]))
        if tool == "open_fix_pr" and st.pr_opened:
            return Decision(False, "one pull request per run; it is already open")
        if tool == "finish" and args.get("outcome") == "pr_opened" and not st.pr_opened:
            return Decision(False, "outcome 'pr_opened' but no pull request was opened in this run")
        return Decision(True)

    # -- outbound text ------------------------------------------------------------------------
    @staticmethod
    def _outbound_text(tool: str, args: dict) -> list[str]:
        if tool not in OUTBOUND_TOOLS:
            return []
        texts = [str(args.get(k, "")) for k in ("body", "title", "summary", "reason") if args.get(k)]
        return texts + [str(c.get("body", "")) for c in (args.get("comments") or []) if isinstance(c, dict)]

    def check_outbound(self, text: str) -> Decision:
        if len(text) > MAX_OUTBOUND_CHARS:
            return Decision(False, f"outbound text too long ({len(text)} > {MAX_OUTBOUND_CHARS} chars)")
        hits = self.secrets.find(text)
        if hits:
            kinds = "; ".join(sorted({h.describe() for h in hits}))
            return Decision(False, f"outbound text contains secret-like data: {kinds}. Secrets never leave "
                                   "the machine; describe the problem without quoting the value")
        return Decision(True)

    # -- file writes --------------------------------------------------------------------------
    def check_write(self, args: dict, ws) -> Decision:
        path = str(args.get("path", "")).replace("\\", "/").strip()
        while path.startswith("./"):
            path = path[2:]
        if PROTECTED_PATHS.match(path):
            return Decision(False, f"'{path}' is a protected path (CI config, git internals, secrets, licence)")
        if ws is None:
            return Decision(True)
        try:
            target = ws.resolve(path)
        except ValueError as exc:
            return Decision(False, str(exc))
        before = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
        if "content" in args:
            after = str(args.get("content", ""))
        else:
            old, new = str(args.get("old", "")), str(args.get("new", ""))
            if not old or before.count(old) != 1:
                return Decision(True)   # the tool itself reports "not found / not unique"
            after = before.replace(old, new, 1)
        if before and not after.strip():
            return Decision(False, f"emptying '{path}' is not allowed (deleting files is not something Warden does)")
        if TEST_PATH.search(path):
            n_before, n_after = len(TEST_DEF.findall(before)), len(TEST_DEF.findall(after))
            if n_after < n_before:
                return Decision(False, f"this edit removes tests from '{path}' ({n_before} -> {n_after}). "
                                       "Fix the code under test, not the test")
            if len(SKIP_MARKERS.findall(after)) > len(SKIP_MARKERS.findall(before)):
                return Decision(False, f"this edit adds a skip/xfail marker to '{path}'. Tests are never silenced")
            if after.count("assert") < before.count("assert"):
                return Decision(False, f"this edit removes assertions from '{path}'")
        hits = self.secrets.find(after) if after != before else []
        new_hits = [h for h in hits if h.value not in before]
        if new_hits:
            return Decision(False, "this edit would write secret-like data into the repo: "
                            + "; ".join(h.describe() for h in new_hits))
        return Decision(True)

    # -- PR gate (checked inside the open_fix_pr tool, with facts the model cannot fake) -------
    def check_pr_gate(self, st: RunState, files: list[str], lines: int, diff: str) -> Decision:
        if not files:
            return Decision(False, "there are no changes to open a pull request with")
        if st.last_passed is None or st.edits_since_test > 0:
            return Decision(False, "run_tests after your last edit before opening a PR")
        if not st.last_passed:
            if st.event.kind == "ci_failed":
                return Decision(False, "the tests still fail; a CI fix PR needs a green test run")
            new = set(st.last_failed) - set(st.baseline_failed or ())
            if new or not st.last_failed:
                return Decision(False, "your change makes tests fail that passed before it: "
                                + (", ".join(sorted(new)) or "the test run errored"))
        if len(files) > self.limits.max_files_changed:
            return Decision(False, f"too many files changed ({len(files)} > {self.limits.max_files_changed})")
        if lines > self.limits.max_lines_changed:
            return Decision(False, f"change too large ({lines} lines > {self.limits.max_lines_changed}); "
                                   "escalate instead of opening a big PR")
        bad = [f for f in files if PROTECTED_PATHS.match(f)]
        if bad:
            return Decision(False, f"the change touches protected paths: {bad}")
        high = [f for f in scan_diff(diff, self.secrets) if f.severity == "high"]
        if high:
            return Decision(False, "the diff trips the risk scanner: " + "; ".join(f.line() for f in high))
        return Decision(True)
