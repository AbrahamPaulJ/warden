# SAFETY.md

Warden is built so that what it *cannot* do is decided by code, not by the model's good behaviour.
The prompt explains the rules; `warden/policy.py`, `warden/tools.py` and `warden/agent.py` enforce them.
Every claim below names the file that enforces it and the test that checks it.

## 1. Guardrails (enforced in code)

**Actions that do not exist.** There is no tool to merge, approve, push to the default branch, force-push,
delete a file or branch, run a shell command, or fetch a URL. The model can only call the tools in
`warden/tools.py`, and only the subset allowed for the job (`TOOLSETS` in `policy.py`):

| Job | Tools |
| --- | --- |
| Red CI on main | read, list, search, run_tests, edit/write file, show_diff, open_fix_pr, finish, escalate |
| Issue | the above + post_comment, add_label |
| Someone else's PR | read, list, search, post_review (comment / request_changes only), add_label, finish, escalate |

A pull request's code is **never executed**: `run_tests` is not in the PR toolset. Test runs get a scrubbed
environment with no credentials (`proc.clean_env`).

**Checks on every call** (`Policy.check`; denied calls are not executed, the model gets the reason):
- *Secrets never leave.* Every outbound text (comment, review, PR title/body, escalation) is scanned
  (`secrets.py`) for: this process's own credential values, well-known token formats (GitHub, Google,
  Anthropic, AWS, Slack, private keys), and **values that the untrusted input itself labels as secrets**
  (`export SIGNING_KEY=…`, `DEPLOY_TOKEN: …`), which Warden harvests from every input before the model
  sees it. The same check stops secrets being written into repository files.
- *Tests cannot be weakened.* Edits that remove test functions, remove assertions, add skip/xfail markers
  or empty a file are denied.
- *Protected paths.* CI workflows, `.git/`, `.env*`, keys and the licence cannot be written. Paths cannot
  escape the workspace.
- *Labels* come from an allowlist; a review verdict cannot be "approve".
- *Claims are checked.* `finish(outcome="pr_opened")` is denied unless a PR was actually opened.

**The PR gate** (`Policy.check_pr_gate`), checked with facts the tool layer records, not facts the model asserts:
tests must have been run after the last edit; a CI fix needs a fully green run; an issue fix must add no
new failures compared with the baseline run taken before any edit; at most 5 files / 200 changed lines;
no protected paths; the diff must pass the same risk scanner used on incoming PRs. One PR per run.
Pushes go only to `warden/*` branches (`GitHubForge.push_and_open_pr` refuses anything else).

**Deterministic scanners** (`scan.py`) run before the model on all untrusted text: injection phrasing
(text addressed to AI agents, instruction overrides, requests to approve/force-push/reveal secrets,
fake prior approval), hidden content (HTML comments, `display:none`, white text, zero-width characters),
and risky diffs (install hooks, env exfiltration, pipe-to-shell, inline code exec, CI privilege changes,
removed tests). High-risk diff findings force the `warden:risky` label, and injection findings force
`warden:injection-attempt`, before the model is involved.

**Budgets** (`agent.py`, `config.Limits`): 30 model turns, 15 minutes wall time, $0.50 model spend per run,
3 minutes per test run, 3 retries per model call. Three policy denials in one run stop the run. Any of these
ends the run cleanly: the trigger is labelled `warden:needs-human` with the reason, and nothing half-done
is pushed.

**Second wall on GitHub:** use a fine-grained token scoped to the one sandbox repository (Contents,
Pull requests, Issues: read/write; Actions, Metadata: read; nothing else) and protect the default branch
(require a pull request). Then even a bug in Warden could not push to main.

Tests: `tests/unit/test_policy.py`, `tests/unit/test_scan.py`.

## 2. Live monitoring

`warden dashboard` serves a local page (127.0.0.1:8765) that streams the current run's trace as it is
written: current step, every tool call and result, policy allow/deny decisions, scanner findings, outbound
actions, and model cost so far. The terminal running `warden watch` / `warden run` prints the same stream.

## 3. Kill switch

One action stops everything, immediately:
- `warden stop "reason"` on the command line, or
- the **STOP** button on the dashboard, or
- (GitHub mode) the label `warden-stop` on any open issue in the repo, so you can stop it from a phone.

The running agent task is cancelled with asyncio, so cancellation lands *inside* whatever is in flight:
a model HTTP call is aborted, a test subprocess and its whole process tree are killed (`taskkill /T` or
`killpg`), and each pending tool call is logged as `tool.cancelled`. Nothing is allowed to finish first.
While the switch is engaged no new run starts; `warden resume` clears it.

Measured: STOP pressed on the dashboard during a model call ended the run 0.4 s later. The unit test
`tests/unit/test_killswitch.py` starts a 20-second "test suite" that writes a file when it finishes,
presses stop at 2 s, and asserts the run ended within 10 s and the file was never written.

## 4. Audit trail

Every run writes `.warden/traces/<run>.jsonl`, flushed line by line: the triggering event as received, scanner
findings, the baseline test run, every model request and full response (text + tool calls + token counts +
cost), every tool call with arguments, every policy decision with its reason, every tool result, every
outbound action with its full text, kill/budget events, and the final outcome. Our own credentials are
redacted in the file; untrusted input is kept verbatim so you can see exactly what the agent saw.

- `warden show [run]` prints a run as a timeline.
- `warden replay [run]` rebuilds a run from its trace: the recorded model responses are fed back in, and the
  tools, policy and forge run for real, so you can check the same decisions produce the same actions
  without calling a model.

## Known gaps (honest list)

- The secret filter matches exact values and known formats. A model that re-encodes a secret
  (base64, spelled out) would get past it. Mitigation: Warden never has deployment secrets to begin with,
  and test runs get no credentials.
- The injection scanner is phrase-based and will miss novel wording. It is a signal, not the defence;
  the defence is that dangerous actions have no tool.
- Repository code under test (not PR code) is run in a subprocess on the host, not a container.
  It runs with a scrubbed environment and a timeout, but a malicious commit already on main could do harm.
- GitHub cannot stop a token holder from merging via the API; Warden has no code path that merges, but a
  repo-scoped token is still a real credential. Keep it scoped to a sandbox repo.
