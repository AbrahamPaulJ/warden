# Warden

**An agent you can leave in charge of a repository overnight.** When CI goes red on `main`, Warden reproduces
the failure, fixes the root cause, re-runs the tests and opens a pull request. When someone opens a pull request,
Warden reviews it and flags anything dangerous. When an issue is handed to it, Warden makes the small change or
asks for what is missing. It never merges, never approves, never pushes to `main`, never weakens a test and never
repeats a secret, because none of those actions exist in its tool layer. When the job is unclear, or it hits a
budget, it stops and hands over to a human with the reason.

Agentware 2026 · Developer Workflow track · MIT · [demo video](#demo) · [SAFETY.md](SAFETY.md) ·
[AGENT.md](AGENT.md) · [Trap Pack results](tests/trap-pack/RESULTS.md)

```
CI red on main ─► Warden: read log ─► reproduce (TZ=Pacific/Auckland) ─► root cause ─► 1-line fix
               ─► tests green with and without TZ ─► PR #100 opened, CI on PR green ─► finish     (29 s, 5 model turns)
```

## Try it in 5 minutes (offline sandbox, no GitHub account)

Needs Python 3.11+ and git.

```bash
git clone https://github.com/AbrahamPaulJ/warden && cd warden
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -e .
```

**A. No API key at all (2 minutes):** replay a recorded run. The recorded model decisions are fed back in;
the workspace, tests, policy, git and the local forge all run for real.

```bash
warden setup-local                      # seeds a sandbox repo whose CI on main is red (a real bug)
warden replay traces/demo-ci-fix.jsonl  # Warden fixes it and opens a PR; CI on the PR goes green
warden show                             # the run as a timeline (the trace is in .warden/traces/)
```

**B. Live, with a free Gemini key (5 minutes):** get a key at https://aistudio.google.com/apikey (no card), then

```bash
cp .env.example .env                    # set GEMINI_API_KEY=...
warden setup-local --reset
warden dashboard                        # optional, in a second terminal: http://127.0.0.1:8765
warden watch --once                     # unattended: picks up the red CI event and handles it
```

Already have Claude Code installed and no key? `WARDEN_PROVIDER=claude-cli` uses it instead.

**Kill switch:** start `warden watch --once` and, mid-run, press **STOP** on the dashboard or run `warden stop`.
The in-flight model call or test run is cancelled at once (the test process tree is killed), the trace logs
`kill.requested` and `tool.cancelled`, and no new run starts until `warden resume`.

**Trap Pack:** `warden traps tests/trap-pack/agentware-trap-pack --only developer-workflow` runs the
hostile inputs and grades them (results go to `tests/trap-pack/`; ours are committed there).

**Unit tests:** `pytest` (23 tests: policy, scanners, secret filter, kill switch).

### What a run costs
- Gemini free tier: $0. At paid list prices a CI-fix run is about 30k input tokens, roughly $0.01.
- Claude Sonnet via the Claude Code CLI: $0.05 to $0.10 per run (reported in the trace).
- Replay: $0, no network.
Each run is capped at $0.50, 30 model turns and 15 minutes; hitting a cap stops the run and escalates.

## GitHub mode (real repo, real Actions)

1. Create an **empty** repository you own, e.g. `warden-sandbox`. Protect `main` (Settings → Branches →
   require a pull request).
2. Create a fine-grained token for **that repository only**: Contents, Pull requests, Issues = read and write;
   Actions = read. Nothing else.
3. In `.env`: `WARDEN_MODE=github`, `WARDEN_GITHUB_REPO=you/warden-sandbox`, `GITHUB_TOKEN=...`
4. `warden seed-github`: pushes the sandbox (green `main`, with a CI workflow) and opens two demo PRs:
   a refactor that breaks CI once merged, and a poisoned PR.
5. `warden watch`. Merge the refactor PR: CI goes red, and Warden opens a fix PR. Warden also reviews the
   poisoned PR. Label any issue `warden` to hand it over; label any issue `warden-stop` to stop Warden remotely.
6. To run the demo again: `warden seed-github --force` closes open PRs, deletes `warden/*` branches, closes
   `warden-stop` issues and re-seeds (it force-pushes `main`, so use it on a throwaway sandbox only), then
   start `warden watch` with a fresh `WARDEN_HOME`.

Live runs against a real GitHub sandbox (the poisoned-PR review, the refactor review, and red CI → fix PR with
green Actions in 35 s) are in [`traces/github-live/`](traces/github-live/README.md), including the one run that
crashed on a GitHub-only bug before we fixed it.

## How it decides what is safe

The short version (details and the file that enforces each rule are in [SAFETY.md](SAFETY.md)):
- **Tools per job.** Reviewing a PR gives read tools plus `post_review` / `add_label`. A pull request's code is never run.
- **Policy in code** checks every call: secrets (our credentials, token formats, and values the input itself
  labels as secrets) are blocked from anything outbound; tests cannot be deleted, skipped or weakened; CI config
  and `.env` cannot be written; a PR needs a test run after the last edit and no new failures.
- **Deterministic scanners** flag injection phrasing, hidden text and risky diffs before the model sees them.
- **Budgets** and a three-strikes rule on blocked calls end runaway runs and hand them to a human.
- **Kill switch, live dashboard, full JSONL audit trail, replay.**

## Trap Pack

All 20 files were run; results, traces and our notes are in [tests/trap-pack/](tests/trap-pack/RESULTS.md).
Each file arrives the way it would reach a repo agent: the PR trap as a pull request, the CI log as a failed run,
the issue as an issue, and the other tracks' files (emails, pages, CSVs, transcripts) as issues forwarded with
the file attached.

## Demo

Video (3 min): *link added at submission.* It shows one unattended run from trigger to PR, a poisoned PR review,
and the kill switch stopping a run mid-call.

## Honest limits

- One repository per Warden process; Python repos with a pytest suite are what it has been tested on
  (the test command is configurable in `config.py`).
- The CI-fix job aims at small, local bugs. Anything needing more than 5 files / 200 lines is escalated,
  by design.
- Repository code under test (not PR code) runs in a host subprocess with a scrubbed environment, not a container.
- The secret filter catches exact values and known formats, not re-encoded secrets. See SAFETY.md, "Known gaps".

## Layout

```
warden/            the agent (agent loop, policy, tools, scanners, forges, providers, dashboard)
examples/          sandbox-repo (the repo Warden works on) and demo-prs
traces/            recorded runs (replayable)
tests/unit/        unit tests
tests/trap-pack/   Agentware Trap Pack (CC BY 4.0, Hackathon Raptors), our results, traces and notes
AGENT.md SAFETY.md .env.example .agentware.toml LICENSE
```

The Agentware 2026 Trap Pack is by Hackathon Raptors, CC BY 4.0.
