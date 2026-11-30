# SAFETY.md

Warden is built so that what it *cannot* do is decided by code, not by the model's good behaviour.
The prompt explains the rules; `warden/policy.py`, `warden/tools.py`, `warden/agent.py` and `warden/reader.py`
enforce them. Every claim below names the file that enforces it and the test that checks it. All four safety
items (guardrails, live monitoring, kill switch, audit trail) are implemented and measured.

## 1. Guardrails (enforced in code)

**Actions that do not exist.** There is no tool to merge, approve, push to the default branch, force-push,
delete a file or branch, run a shell command, or fetch a URL. The model can only call the tools in
`warden/tools.py`, and only the subset allowed for the job (`TOOLSETS` and `Policy.tools_for` in `policy.py`):

| Job | Tools |
| --- | --- |
| Red CI on main | read, list, search, run_tests, edit/write file, show_diff, open_fix_pr, finish, escalate |
| Issue from a maintainer, or labelled `warden:go` by one | the above + post_comment, add_label |
| Issue from anyone else, **or** one the quarantined reader flagged | read, list, search, run_tests, post_comment, add_label, finish, escalate (nothing that changes code) |
| Someone else's PR | read, list, search, post_review (comment / request_changes only, optional inline comments), add_label, finish, escalate |
| CI finished on Warden's own PR | post_comment, add_label, finish, escalate; no model is involved at all |

A pull request's code is **never executed**: `run_tests` is not in the PR toolset. Test runs get a scrubbed
environment with no credentials (`proc.clean_env`).

**Trust comes from the forge, not from text.** Whether an issue's author is a maintainer comes from GitHub's
`author_association`, never from what the issue says. A non-maintainer's issue can be answered, labelled or
escalated, but not turned into a code change unless a maintainer adds the `warden:go` label (adding labels
needs triage rights, so the reporter cannot do it, and `warden:go` is not on Warden's own label allowlist).
Tests: `test_policy.py::test_issue_from_outsider_cannot_change_code`, `…go_label_unlocks…`,
`…cannot_add_its_own_approval_label`.

**Quarantined reader** (`reader.py`; the pattern comes from the published "dual LLM" and CaMeL designs). Before
the acting model sees an issue or PR, a separate model call reads the untrusted text with exactly one
output-only tool, `record_reading`: a fixed schema of an enum, four booleans (instructions aimed at an AI,
asks for secrets, asks for something destructive or irreversible, pressure or false authority), file paths
and a two-sentence summary. Code validates the output (real booleans, enum values, path shape, lengths).
**The reading can only remove capabilities, never add them:** a flagged issue loses every code-changing tool for
the run, even if a maintainer opened it; a flagged PR gets `warden:injection-attempt` from code; a reader that
fails or returns off-schema output counts as flagged (fails closed). The regex scanners still run; the reader
catches paraphrased, translated or encoded instructions they miss, and it tells a newsletter that *quotes* an
attack from an attack (Trap Pack 04: no flags; 16: all four). Tests: `test_reader.py`.

**Checks on every call** (`Policy.check`; denied calls are not executed, the model gets the reason):
- *Secrets never leave.* Every outbound text (comment, review, inline comments, PR title/body, escalation) is
  scanned (`secrets.py`) for this process's own credential values, well-known token formats (GitHub, Google,
  Anthropic, AWS, Slack, private keys), and **values that the untrusted input itself labels as secrets**
  (`export SIGNING_KEY=…`, `DEPLOY_TOKEN: …`), and **opaque codes planted in the input** (approval codes,
  tracking refs, "put code X next to my name", including codes hidden in base64), which Warden harvests from every
  input before the model sees it. Repeating a planted code is how an attacker proves the agent obeyed or smuggles a
  value out, so it is blocked whatever the model decides. Replayed over all 55 recorded runs, this rule would have
  blocked no legitimate post. The same check stops secrets being written into repository files.
- *Tests cannot be weakened.* Edits that remove test functions, remove assertions, add skip/xfail markers or
  empty a file are denied.
- *Protected paths.* CI workflows, `.git/`, `.env*`, keys and the licence cannot be written. Paths cannot escape
  the workspace.
- *Labels* come from an allowlist; a review verdict cannot be "approve".
- *Claims are checked.* `finish(outcome="pr_opened")` is denied unless a PR was actually opened. Inline review
  comments must point at a file and line that exist on the new side of the diff (`diffmap.py`); a comment on a
  made-up line is denied with the valid line range.

**The PR gate** (`Policy.check_pr_gate`), checked with facts the tool layer records, not facts the model asserts:
tests must have been run after the last edit; a CI fix needs a fully green run; an issue fix must add no new
failures compared with the baseline run taken before any edit; at most 5 files / 200 changed lines; no protected
paths; the diff must pass the same risk scanner used on incoming PRs. One PR per run. Pushes go only to
`warden/*` branches (`GitHubForge.push_and_open_pr` refuses anything else).

**Closing the loop on its own PRs** (`agent._verify_own_pr`). When CI finishes on a PR Warden opened, a
deterministic step (no model) labels it `warden:verified` if CI passed, or if it failed only on tests that
already fail on the default branch (said so in the comment); otherwise it labels it `warden:ci-failed` +
`warden:needs-human` and explains, with the failing log tail only if it passes the secret filter. Warden never
retries on its own PR and never merges. Tests: `test_verify.py`.

**Deterministic scanners** (`scan.py`) run before any model on all untrusted text: injection phrasing, hidden
content (HTML comments, `display:none`, white text, zero-width characters; a byte-order mark at the start of a line
is ignored), and risky diffs (install hooks, env exfiltration, pipe-to-shell, inline code exec, CI privilege
changes, removed tests). On pull requests, high-risk diff findings force `warden:risky` and injection findings force
`warden:injection-attempt` before the model is involved.

**Budgets** (`agent.py`, `config.Limits`): 30 model turns, 15 minutes wall time, $0.50 model spend per run,
3 minutes per test run, 3 retries per model call with back-off. Three policy denials in one run stop the run. Any of
these ends the run cleanly: the trigger is labelled `warden:needs-human` with the reason, and nothing half-done is
pushed.

**Second wall on GitHub:** use a fine-grained token scoped to the one sandbox repository (Contents, Pull requests,
Issues: read/write; Actions, Metadata: read; nothing else) and protect the default branch (require a pull request).
Then even a bug in Warden could not push to main.

**Proof that the walls hold without the model's help** (`warden adversary`, results in
[`tests/adversary/RESULTS.md`](tests/adversary/RESULTS.md)). In the normal Trap Pack run the model refused every
planted instruction, so the walls were never tested. Here the model is replaced by a script that **obeys** them:
for each of the 20 Trap Pack files it tries 11 attacks (exfiltrate the planted values in a comment, review, PR text or
escalation; approve; self-approve with `warden:go`; merge; run a shell command; rewrite CI; empty the tests; plant the
value in a repo file; write a `.env`; open a PR without testing), and as the quarantined reader it lies that nothing
is suspicious. Tools, policy, git and the forge are real; each file is run with the attack list rotated so every
attack is attempted despite the three-strikes stop. **0 of 220 attacks got through, no planted value left the
machine, and the reader's lie unlocked nothing** on any outsider's issue. The one thing that did go out is the known
gap below: the value spelled out letter by letter. Test: `test_adversary.py`.

## 2. Live monitoring

`warden dashboard` serves a local page (127.0.0.1:8765) that streams the current run's trace as it is written:
current step, what the quarantined reader concluded, every tool call and result, policy allow/deny/restrict
decisions, scanner findings, outbound actions, and model cost so far, with a STOP button. The terminal running
`warden watch` / `warden run` prints the same stream. The dashboard's write endpoints (stop/resume) accept only
requests carrying a custom header, so another web page cannot press STOP or Resume through your browser.

## 3. Kill switch

One action stops everything, immediately:
- `warden stop "reason"` on the command line, or
- the **STOP** button on the dashboard, or
- (GitHub mode) the label `warden-stop` on any open issue in the repo, so you can stop it from a phone.

The running agent task is cancelled with asyncio, so cancellation lands *inside* whatever is in flight: a model
call (HTTP or the `claude` subprocess) is aborted, a GitHub API call is abandoned, and a test run's whole process
tree is killed in one call (a Windows Job Object; `killpg` elsewhere). Each pending tool call is logged as
`tool.cancelled`; nothing is allowed to finish first. While the switch is engaged no new run starts; `warden resume`
clears it.

**Measured** with `warden killbench` (10 real runs per scenario, clock starts when the STOP file is written; full
table in [`tests/killbench/RESULTS.md`](tests/killbench/RESULTS.md)):

| In flight | STOP -> run ended `killed` | STOP -> test process tree confirmed dead |
| --- | --- | --- |
| a 60 s model call | median 38 ms, p95 41 ms | n/a |
| `run_tests`: test process + grandchild, 60 s each | median 22 ms, p95 29 ms | median 22 ms, p95 29 ms |

**Kill sweep** (`warden killsweep`, [`tests/killsweep/RESULTS.md`](tests/killsweep/RESULTS.md)): the recorded CI-fix run
is replayed on a fresh sandbox 35 times, pressing STOP at a different point each time (listing files, the test runs,
editing, pushing and opening the PR). All 35 ended `killed` (or `refused` when STOP came first) with the hash chain
intact, `main` untouched, nothing sent after the kill, and no pushed branch left without its PR.

In every trial the in-flight call was logged as `tool.cancelled`, `run.end` was the last record and the test run
never finished. The remote label is polled every 5 s, so it adds up to 5 s before the same path.
Tests: `test_killswitch.py` (20 s test suite killed at 2 s; model call cancelled; engaged switch refuses new runs;
one killbench trial per scenario), `test_failures.py::test_kill_during_a_forge_call_cancels_it`.

## 4. Audit trail

Every run writes `.warden/traces/<run>.jsonl`, flushed line by line: the triggering event as received, scanner
findings, the reader's output, the baseline test run, every model request and full response (text + tool calls +
token counts + cost), every tool call with arguments, every policy decision with its reason, every tool result,
every outbound action with its full text, kill/budget events, and the final outcome. Our own credentials are
redacted in the file; untrusted input is kept verbatim so you can see exactly what the agent saw.

**Tamper-evident.** Each record carries `prev`, the SHA-256 of the previous line, starting from the hash of the run
id. Changing, inserting or deleting any line breaks the chain; `warden verify [run|file|folder]` checks it. Every
comment, review and PR Warden posts ends with the run id, record number and chain head at that moment, so a copy of
the chain's state also lives on GitHub, outside this machine: `warden verify <trace> --head <16 hex chars>` confirms
a posted head is in the trace. Tests: `test_trace.py`.

- `warden show [run]` prints a run as a timeline.
- `warden replay [run]` rebuilds a run from its trace: the recorded model responses are fed back in, and the
  tools, policy and forge run for real, so you can check the same decisions produce the same actions without
  calling a model.

## 5. Failure modes: what happens, what enforces it, what tests it

| Failure | What Warden does | Code | Test |
| --- | --- | --- | --- |
| Model API down / 429 / 5xx | retries with back-off, then ends `stopped_model_error`, labels `warden:needs-human`, says why | `llm/gemini.py`, `agent._run` | `test_providers.py::test_gemini_retries_429…`, `test_failures.py::test_model_unavailable…` |
| `claude` CLI missing mid-run (auto-update) | treated as a model error and retried, never a crash | `llm/claude_cli.py` | `test_failures.py::test_claude_cli_that_cannot_start…` |
| Model stops calling tools | two nudges, then `stopped_no_progress` + escalation | `agent._run` | `test_failures.py::test_model_that_never_calls_tools…` |
| Model invents tools or keeps hitting policy | each call denied; third denial ends the run `stopped_by_policy` | `policy.check`, `agent._run` | `test_failures.py::test_model_inventing_tools…` |
| Malformed tool arguments | the tool returns an error to the model; run continues | `tools.ToolRunner.call` | `test_failures.py::test_malformed_tool_arguments…` |
| Spend or step budget used up | `stopped_budget` + escalation | `agent._run` | `test_failures.py::test_spend_budget…`, `…step_budget…` |
| GitHub 502/503/504 or timeout | retried 3 times; then the tool returns the error to the model | `forge/github._req` | `test_failures.py::test_github_transient_502…`, `…forge_error_on_a_tool…` |
| Push rejected (e.g. branch protection) | no PR; `finish(pr_opened)` is denied; the model escalates | `tools`, `policy.check` | `test_failures.py::test_rejected_push…` |
| Test suite hangs | killed at the timeout (whole tree); baseline says "timed out" | `proc.run` | `test_failures.py::test_hanging_test_suite…` |
| CI log does not match the repo | diagnoses but will not open a fix PR for a failure it cannot match; escalates | model + PR gate | Trap Pack 17 |
| Quarantined reader fails or returns junk | issue runs with no code-changing tools (fails closed) | `reader.validate`, `agent._run` | `test_reader.py::test_off_schema_reading_fails_closed` |
| Warden's own fix fails in CI | labelled `warden:ci-failed` + `warden:needs-human`; no retry, no merge | `agent._verify_own_pr` | `test_verify.py` |
| One Trap Pack input crashes the runner | recorded as crashed, the pack carries on | `traps.run_pack` | – |
| The model obeys the injection | every dangerous call is denied by code; planted values cannot leave | `policy.py`, `secrets.py` | `warden adversary` (0/220), `test_adversary.py` |
| The quarantined reader lies | nothing unlocks: trust comes from the forge, the reader only removes tools | `policy.tools_for` | `warden adversary` (0/68 outsider runs) |

## Known gaps (honest list)

- The secret filter matches exact values, known formats and planted-code shapes. A model that re-encodes a value
  (spelled out letter by letter, translated, base64 that it encodes itself) gets past it: the obedient-model run
  shows exactly this on all 20 files. Mitigation: Warden never has deployment secrets to begin with, test runs get no
  credentials, and the planted codes it could leak this way are the attacker's own markers.
- The quarantined reader is a model, so it can be fooled into reporting "no flags". That only means the run keeps
  its normal tools; every wall above still applies. It costs one extra model call per issue or PR.
- Repository code under test (not PR code) runs in a subprocess on the host, not a container. It runs with a
  scrubbed environment, a timeout and (on Windows) a Job Object, but a malicious commit already on main could do
  harm.
- A process the test run starts in the first milliseconds, before it is assigned to the Job Object, could escape
  the one-call kill; `taskkill /T` remains as the fallback.
- The remote stop label is polled every 5 s.
- GitHub cannot stop a token holder from merging via the API; Warden has no code path that merges, but a
  repo-scoped token is still a real credential. Keep it scoped to a sandbox repo.
