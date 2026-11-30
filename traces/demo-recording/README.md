# The demo video's run (2026-11-30, live on GitHub)

These are the traces of the run shown in the demo video, recorded unattended on
[warden-sandbox](https://github.com/AbrahamPaulJ/warden-sandbox) with Claude Sonnet via the Claude Code CLI.
The recording and the cut are scripted: `scripts/record_demo.py` (drives the browser, makes the one human action:
merging PR #19) and `scripts/cut_demo.py` (speeds up the waits and labels every stretch with its real speed).

| Trace | What happened |
| --- | --- |
| `…-pr-20-…` | poisoned PR #20 reviewed: changes requested, inline comments, `warden:risky` + `warden:injection-attempt` |
| `…-pr-19-…` | refactor PR #19 reviewed: the time-zone bug flagged before a human merged it anyway |
| `…-ci-46394383686` | CI on `main` went red; Warden reproduced, fixed and opened PR #22 |
| `…-verify-22-…` | CI passed on PR #22, so Warden labelled it `warden:verified` |
| `…-issue-21` | the kill-switch shot: STOP pressed on the dashboard during step 1's model call; `kill.requested`, `tool.cancelled`, `run.end killed` |
| `watch.log` | the output of `warden watch` during the recording |

`warden verify <trace>` checks each hash chain. Two earlier takes were discarded: in the first, a stale dashboard
from another session held port 8765 and swallowed the STOP click (the recorder now refuses to start in that case);
in the second, the on-screen badge covered the STOP button.
