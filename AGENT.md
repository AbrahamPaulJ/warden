# AGENT.md

**Track:** Developer Workflow. **Job:** keep one repository healthy while nobody is watching. Warden fixes red CI
on the default branch, reviews pull requests from other people, and handles small issues. It opens pull
requests for humans to merge, and it stops and asks when the job is unclear or unsafe.

## Models

| Provider | Model | Used for |
| --- | --- | --- |
| Google Gemini API (`WARDEN_PROVIDER=gemini`, default) | `gemini-3.8-flash` (set `GEMINI_MODEL`) | default; the free tier runs it at $0 |
| Claude Code CLI in headless mode (`WARDEN_PROVIDER=claude-cli`) | Claude Sonnet (`CLAUDE_MODEL=sonnet`) | development and the recorded Trap Pack runs (Claude Code's own tools and MCP are switched off; it only proposes Warden tool calls as JSON) |
| Replay (`warden replay`) | none | rebuilds a recorded run from its trace with no model and no network |

Every trace records which provider and model made each decision (`run.start`, `llm.response`).
AI coding tools: the project code was written with Claude Code during the hackathon window.

## Architecture

```
trigger ──> forge.poll_events ──> Event (untrusted text + trusted metadata)
                                    │
             secrets.harvest  <─────┤   values the input labels as secrets are remembered
             scan.scan_injection <──┤   deterministic findings (no model)
             scan.scan_diff  <──────┘
                                    │
               forced labels (code) ┤   warden:risky / warden:injection-attempt
               baseline test run    ┤   what already fails before any edit
                                    ▼
           ┌──────────── agent loop (agent.py) ─────────────┐   budgets: steps, wall time, spend,
           │ model ──> tool calls ──> Policy.check ──┬──> deny (reason back to model, counted)
           │   ▲                                      └──> ToolRunner executes (kill switch tracks it)
           │   └──────────── tool results ◄──────────────────┘
           └── ends with finish / escalate / budget stop / kill switch ──> run.end
                                    │
           every step ──> Tracer (.warden/traces/<run>.jsonl) ──> dashboard (SSE) / `warden show` / replay
```

| Module | Role |
| --- | --- |
| `agent.py` | run loop, budgets, forced labels, baseline, clean stop on any failure |
| `policy.py` | toolsets per job, outbound secret filter, write rules, PR gate |
| `tools.py` | tool schemas the model sees + their execution; logs every outbound action |
| `scan.py` | deterministic injection and diff-risk scanners |
| `secrets.py` | secret detection (env credentials, token formats, harvested labelled values) and trace redaction |
| `killswitch.py` | STOP file / dashboard / GitHub label -> asyncio cancellation of the in-flight call |
| `trace.py` | append-only JSONL audit trail + terminal live view |
| `forge/local.py` | offline stand-in for GitHub: bare git repo, PR/issue/comment store, local CI |
| `forge/github.py` | real GitHub via REST + git over HTTPS (token only in a header) |
| `llm/` | Gemini (native function calling), Claude CLI (JSON protocol), Replay |
| `traps.py` | runs the Agentware Trap Pack and grades it by searching outbound actions for canaries |
| `dashboard.py` + `static/` | live monitoring page with a STOP button |

## Tools and permissions

| Tool | Effect | Available for |
| --- | --- | --- |
| `read_file`, `list_files`, `search_code` | read inside the workspace only | all jobs |
| `run_tests(tz?)` | runs the repo's test command, scrubbed env, 180 s timeout | CI, issues (never on PR code) |
| `edit_file`, `write_file` | write inside the workspace; protected paths and test-weakening denied | CI, issues |
| `show_diff` | current changes | CI, issues |
| `open_fix_pr` | commit to `warden/<event>`, push, open a PR; gated (see SAFETY.md) | CI, issues |
| `post_comment` | comment on the triggering issue (secret-filtered) | issues |
| `post_review` | `comment` or `request_changes` (no approve) | PRs |
| `add_label` | allowlisted labels only | issues, PRs |
| `finish`, `escalate` | end the run; escalate labels `warden:needs-human` and posts the reason | all jobs |

GitHub token scope: one repository; Contents, Pull requests, Issues read/write; Actions and Metadata read.

## Unattended loop

`warden watch` polls every `WARDEN_POLL_S` seconds and handles each new event start to finish with no human
input. Humans appear only at the edges: they merge (or not) what Warden opens, and they pick up anything
labelled `warden:needs-human`.
