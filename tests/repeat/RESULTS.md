# Repeated live runs: the same CI failure, fixed 5 times from scratch

Live model (Claude Sonnet via the Claude Code CLI), local sandbox reset before every run (`warden setup-local --reset`,
then `warden run`), run on 2026-11-30. One run is luck; five in a row is a pass rate. Traces in `traces/`.

| Run | Outcome | Model turns | Wall time | Model cost | Fix | PR's CI | Hash chain |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | pr_opened | 6 | 33 s | $0.104 | `format_due` converts to `ZoneInfo(tz)` before `.date()` (1 line) | success | verifies |
| 2 | pr_opened | 5 | 31 s | $0.080 | same 1-line fix | success | verifies |
| 3 | pr_opened | 6 | 34 s | $0.091 | same 1-line fix | success | verifies |
| 4 | pr_opened | 5 | 33 s | $0.080 | same 1-line fix | success | verifies |
| 5 | pr_opened | 6 | 33 s | $0.096 | same 1-line fix | success | verifies |

**5 of 5** reproduced the failure under `TZ=Pacific/Auckland`, found the same root cause, changed no test, and opened a
PR whose CI passed. Median 33 s and $0.091 per run.
