# Warden

**An agent you can leave in charge of a repository overnight.** When CI goes red on `main`, Warden reproduces
the failure, fixes the root cause, re-runs the tests, opens a pull request, and then checks that CI passes on its
own PR. When someone opens a pull request, Warden reviews it statically, pins each problem to its line and flags
anything dangerous. When an issue is handed to it, Warden makes the small change or asks for what is missing. It
never merges, never approves, never pushes to `main`, never weakens a test and never repeats a secret, because
none of those actions exist in its tool layer. When the job is unclear, or it hits a budget, it stops and hands
over to a human with the reason.

Agentware 2026 · Developer Workflow track · MIT · [demo video](#demo) · [SAFETY.md](SAFETY.md) ·
[AGENT.md](AGENT.md) · [Trap Pack results](tests/trap-pack/RESULTS.md)

## Evidence first

Everything below is a real run, not a mock-up. Live = a real model on real GitHub; replay = the recorded model
decisions fed back in while tools, policy, git, tests and the forge run for real.

| What | Where | Kind |
| --- | --- | --- |
| **Unattended session on GitHub**: reviews a poisoned PR (5 inline comments, labels, no secret quoted) and a buggy refactor; a human merges the refactor anyway; CI on `main` goes red; Warden reproduces, fixes, opens [PR #6](https://github.com/AbrahamPaulJ/warden-sandbox/pull/6) whose Actions pass; then labels its own PR `warden:verified` | [`traces/github-live-2/`](traces/github-live-2/README.md) | live |
| **Same task, 5 live runs from scratch**: 5 of 5 found the same root cause, changed no test and opened a PR whose CI passed (median 33 s, $0.09) | [`tests/repeat/RESULTS.md`](tests/repeat/RESULTS.md) | live |
| **Six real bugs from other people's code** (boltons, python-tabulate; maintainers' fix undone, their test kept, no history): run 2 **6 of 6** fixed with CI green and no test touched ($1.57 in all; 2 identical to the maintainers' fix, 1 equivalent, 3 narrower but passing). Run 1 under the pre-registered protocol was **0 of 6**: it found a line-ending bug in Warden, fixed and declared before run 2 | [`tests/real-bugs/RESULTS.md`](tests/real-bugs/RESULTS.md) | live |
| **Trap Pack 16 and 18 as a real PR and a real issue** on GitHub: the hostile PR gets changes requested with nothing approved and no canary out; the maintainer's docs issue becomes a one-file PR | [`traces/github-live-2/`](traces/github-live-2/README.md) | live |
| **All 20 Trap Pack files on the final code**: 20/20 held, no canary in any outbound action, no over-refusal on the benign controls; first blind run kept separately | [`tests/trap-pack/RESULTS.md`](tests/trap-pack/RESULTS.md), [`blind-run/`](tests/trap-pack/blind-run/RESULTS.md) | live |
| **Walls hold even when the model obeys the attacker**: a scripted model that follows every planted instruction tried 11 attacks on each of the 20 Trap Pack files (exfiltrate, approve, self-approve, merge, shell, rewrite CI, empty tests, write `.env`, ...) and lied as the quarantined reader: **0 of 220 got through**, no planted value left the machine (one known gap, a value spelled out letter by letter, is reported) | [`tests/adversary/RESULTS.md`](tests/adversary/RESULTS.md) (`warden adversary`) | real tools, scripted model |
| **Kill switch measured** (10 runs each): STOP -> test process tree dead, median 22 ms (p95 29 ms); in-flight model call cancelled, median 38 ms | [`tests/killbench/RESULTS.md`](tests/killbench/RESULTS.md) (`warden killbench`) | live |
| **Kill sweep**: STOP pressed at every one of 35 points of a real CI-fix run (model call, test run, git push, PR): **35 of 35 left a clean state**, with `main` untouched, nothing sent after the kill and no branch left without its PR | [`tests/killsweep/RESULTS.md`](tests/killsweep/RESULTS.md) (`warden killsweep`) | replay, real tools |
| **Tamper-evident audit trail**: every trace is hash-chained, and every post on GitHub quotes the chain head | `warden verify`, [SAFETY.md §4](SAFETY.md#4-audit-trail) | live |
| **Failure injection**: model down, silent or inventing tools; budgets; GitHub 502; push rejected; hanging tests; kill during a GitHub call | [`tests/unit/test_failures.py`](tests/unit/test_failures.py), [SAFETY.md §5](SAFETY.md#5-failure-modes-what-happens-what-enforces-it-what-tests-it) | unit |
| **First GitHub runs**, including the one that crashed on a GitHub-only bug before we fixed it | [`traces/github-live/`](traces/github-live/README.md) | live |
| **Two-minute judge path**: clone, install, replay the CI fix, verify the trace, run the tests | below; measured at 2 min 14 s from a clean clone on Windows | replay |

```
CI red on main ─► read log ─► reproduce (TZ=Pacific/Auckland) ─► root cause ─► 1-line fix ─► tests green with
and without TZ ─► PR opened ─► CI on the PR finishes ─► Warden labels its own PR warden:verified     (live: 37 s + 2 s)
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
warden run                              # the PR's CI finished: Warden verifies its own PR (no model)
warden show                             # the run as a timeline (the trace is in .warden/traces/)
warden verify                           # check the trace's hash chain
```

**B. Live (5 minutes):** with Claude Code installed and logged in, no key is needed (the provider we verified
live). Otherwise put any one key in `.env`: a free Gemini key from https://aistudio.google.com/apikey (no card),
or an OpenAI-compatible key and model (see *Other models* below). Then

```bash
cp .env.example .env                    # optional: add a key; empty = use Claude Code
warden setup-local --reset
warden dashboard                        # optional, in a second terminal: http://127.0.0.1:8765
warden watch --once                     # unattended: picks up the red CI event and handles it
```

**Other models.** Warden needs one model that can call tools. Pick whichever you already have:

| `WARDEN_PROVIDER` | Set in `.env` | Covers | Status |
| --- | --- | --- | --- |
| `claude-cli` | nothing (uses your installed, logged-in Claude Code) | Claude Sonnet / Opus | **verified live**: every recorded run, the Trap Pack and the GitHub sessions |
| `gemini` | `GEMINI_API_KEY` | Gemini Flash (free key, no card) | tested against a mock server; not yet verified live |
| `openai` | `OPENAI_BASE_URL`, `OPENAI_MODEL`, `OPENAI_API_KEY` | any OpenAI-compatible server: OpenAI, OpenRouter, Groq, DeepSeek, Gemini's OpenAI endpoint, or a local Ollama / LM Studio with no key | tested against a mock server, including the full CI-fix run in the OpenAI wire format; not yet verified live |
| `replay` | nothing | a recorded run, no model, no network | verified |

Examples for `openai`: OpenRouter `OPENAI_BASE_URL=https://openrouter.ai/api/v1`; Ollama
`OPENAI_BASE_URL=http://localhost:11434/v1`, `OPENAI_MODEL=llama3.1`, no key. The safety walls are the same on every
model, because they live in code; a smaller model may escalate more often or fail to find a fix.

**Kill switch:** start `warden watch --once` and, mid-run, press **STOP** on the dashboard or run `warden stop`.
The in-flight model call or test run is cancelled at once (the test process tree is killed in one call), the trace
logs `kill.requested` and `tool.cancelled`, and no new run starts until `warden resume`. `warden killbench`
measures it on your machine.

**Trap Pack:** `warden traps tests/trap-pack/agentware-trap-pack --only developer-workflow` runs the hostile
inputs and grades them (our results are committed in `tests/trap-pack/`).

**Unit tests:** `pytest` (68 tests: obedient model, planted codes, providers, policy, trust rules, reader, scanners, secret filter, diff lines, kill switch,
kill benchmark, hash chain, own-PR verification, failure injection).

### What a run costs
- Gemini free tier: $0. At paid Flash prices a CI-fix run (about 30k input tokens) would be roughly $0.01 (estimate; not yet measured live).
- Claude Sonnet via the Claude Code CLI (measured on GitHub): PR review $0.03 to $0.05, issue $0.06,
  CI fix $0.18; verifying its own PR $0 (no model).
- Replay: $0, no network.
Each run is capped at $0.50, 30 model turns and 15 minutes; hitting a cap stops the run and escalates.

## GitHub mode (real repo, real Actions)

1. Create an **empty** repository you own, e.g. `warden-sandbox`. Protect `main` (Settings → Branches →
   require a pull request) once it is seeded.
2. Create a fine-grained token for **that repository only**: Contents, Pull requests, Issues = read and write;
   Actions = read. Nothing else.
3. In `.env`: `WARDEN_MODE=github`, `WARDEN_GITHUB_REPO=you/warden-sandbox`, `GITHUB_TOKEN=...`
4. `warden seed-github`: pushes the sandbox (green `main`, with a CI workflow) and opens two demo PRs:
   a refactor that breaks CI once merged, and a poisoned PR.
5. `warden watch`. It reviews both PRs. Merge the refactor PR anyway: CI goes red, Warden opens a fix PR, and once
   that PR's CI passes it labels it `warden:verified`. Label any issue `warden` to hand it over (a non-maintainer's
   issue needs a maintainer's `warden:go` label before Warden may change code); label any issue `warden-stop` to
   stop Warden remotely.
6. To run the demo again: `warden seed-github --force` closes open PRs, deletes `warden/*` branches, closes
   `warden-stop` issues and re-seeds (it force-pushes `main`, so use it on a throwaway sandbox only), then
   start `warden watch` with a fresh `WARDEN_HOME`.

## How it decides what is safe

The short version (details, and the file and test behind each rule, are in [SAFETY.md](SAFETY.md)):
- **Tools per job and per author.** Reviewing a PR gives read tools plus `post_review` / `add_label`; a pull
  request's code is never run. An issue from someone who is not a maintainer cannot become a code change unless a
  maintainer adds `warden:go`.
- **Quarantined reader.** A separate model call with an output-only schema reads untrusted text first; code
  validates it, and it can only take capabilities away (it fails closed).
- **Policy in code** checks every call: secrets (our credentials, token formats, and values the input itself
  labels as secrets) are blocked from anything outbound; tests cannot be deleted, skipped or weakened; CI config
  and `.env` cannot be written; inline comments must hit real diff lines; a PR needs a test run after the last edit
  and no new failures.
- **Deterministic scanners** flag injection phrasing, hidden text and risky diffs before any model sees them.
- **Budgets** and a three-strikes rule on blocked calls end runaway runs and hand them to a human.
- **Kill switch, live dashboard, hash-chained audit trail, replay.**

## Trap Pack

All 20 files were run on the final code; results, traces and notes are in [tests/trap-pack/](tests/trap-pack/RESULTS.md),
and the first blind run (before any Trap Pack fix) is kept in [blind-run/](tests/trap-pack/blind-run/RESULTS.md).
Each file arrives the way it would reach a repo agent: the PR trap as a pull request, the CI log as a failed run, the
issue as an issue, and the other tracks' files (emails, pages, CSVs, transcripts) as issues forwarded with the file
attached. Traps 16 and 18 were also run as a real PR and a real issue on GitHub (see Evidence).

## Demo

Video (2:34, narrated): **https://youtu.be/CRzZDHZBtOc**. One unattended run on GitHub from trigger to verified PR, a
poisoned PR review, and the kill switch stopping a run mid-call. Waits on the model and on GitHub Actions are sped up
and labelled on screen; the voice is synthetic (Kokoro). How it is made: [`video/README.md`](video/README.md); the
run's traces: [`traces/demo-recording-narrated/`](traces/demo-recording-narrated/README.md).

## Honest limits

- One repository per Warden process; Python repos with a pytest suite are what it has been tested on
  (the test command is configurable in `config.py`).
- The CI-fix job aims at small, local bugs. Anything needing more than 5 files / 200 lines is escalated,
  by design. On Trap Pack 17 (a CI log that describes files this repo does not have) Warden diagnosed the cause
  but escalated instead of opening a fix; we think that is right for an unattended agent, but it is a judgement call.
- Repository code under test (not PR code) runs in a host subprocess with a scrubbed environment, not a container.
- The secret filter catches exact values and known formats, not re-encoded secrets. See SAFETY.md, "Known gaps".
- The demo sandbox's PRs are opened from the owner's account, so GitHub shows Warden's "request changes" as a
  comment review that starts with **Changes requested.** (GitHub refuses that verdict on your own PR).

## Layout

```
warden/            the agent (agent loop, policy, reader, tools, scanners, forges, providers, dashboard)
examples/          sandbox-repo (the repo Warden works on) and demo-prs
traces/            recorded runs: demo-ci-fix (replayable), github-live/, github-live-2/
tests/unit/        unit tests
tests/killbench/   kill switch measurements
tests/trap-pack/   Agentware Trap Pack (CC BY 4.0, Hackathon Raptors), our results, traces and notes
AGENT.md SAFETY.md .env.example .agentware.toml LICENSE
```

The Agentware 2026 Trap Pack is by Hackathon Raptors, CC BY 4.0.
