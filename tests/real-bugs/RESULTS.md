# Real-bug benchmark: results

Six real bugs, fixed by their maintainers in [boltons](https://github.com/mahmoud/boltons) and
[python-tabulate](https://github.com/astanin/python-tabulate). Each one is set up as the library at the fix commit with
only the source half undone: the maintainers' new test is there and fails, and there is no git history, so the commit
message and the fix cannot be read. Red CI on `main` is the only trigger. The setup, the pass rule and the bug list
were committed before any run ([PROTOCOL.md](PROTOCOL.md), commit `b96103a`). Live model: Claude Sonnet via the Claude
Code CLI, the same limits as every other run (30 turns, $0.50, 15 min).

**Pass** = Warden opens a fix PR, the full suite passes on it, and its diff touches no test file.

| Bug (upstream commit) | Run 1 (protocol run) | Run 2 (after the line-ending fix) | Warden's fix vs the maintainers' | Run 2 cost |
| --- | --- | --- | --- | --- |
| boltons `ec1ff9f6` setutils: `issupserset` typo, twice | escalated | **pass** | identical | $0.13 |
| boltons `c1c25da3` mathutils: `Bits` accepts `2 ** len` | escalated | **pass** | identical (`>` to `>=`) | $0.14 |
| tabulate `8014ec66` github format drops alignment colons | stopped by budget | **pass** | equivalent: uses the pipe format's colon line; upstream makes `github` an alias of `pipe` | $0.48 |
| boltons `73e22c90` statsutils: Pearson type divides by zero | escalated | **pass** | narrower: always returns type 1 when `c0 == 0`; upstream returns 1 or 6 by the sign of `c2`. The new test covers only type 1 | $0.23 |
| tabulate `3aa568c6` asciidoc trailing whitespace | escalated | **pass** | narrower: strips data rows; upstream also strips the header lines. All three asciidoc tests pass | $0.26 |
| tabulate `5373ebfa` Decimal loses precision | escalated | **pass** | narrower: keeps `Decimal` only for fixed-point (`f`) formats; upstream for every float format | $0.33 |
| **Total** | **0 of 6** | **6 of 6** | 2 identical, 1 equivalent, 3 narrower but passing | **$1.57** |

## Run 1: 0 of 6, and the bug it found in Warden

In five of six, Warden named the right root cause and the right fix (see each `summary` in
[`run1/results.json`](run1/results.json)) but refused to open the PR, because its own diff rewrote the whole file. These
checkouts have Windows (CRLF) line endings, and Warden saved the model's edit with LF ones, so a one-line fix became a
whole-file diff, which the PR gate refuses (over 200 lines). Warden escalated with the exact fix for a human
instead of shipping a noisy PR, which is the intended behaviour, but it is still a fail under the protocol. The sixth
(tabulate `8014ec66`, one 3,000-line source file) ran out of its $0.50 budget.

Fix: `Workspace.write_file` keeps a file's own line endings (unit test
`test_editing_a_crlf_file_keeps_its_line_endings`).

## Run 2 is a declared deviation

The protocol says one attempt per bug. Run 2 was declared in the protocol addendum and committed (`e1fec42`) before it
started: the same bugs, setup, model, limits and prompts, with only the line-ending fix changed. Run 1 stays the
protocol result.

## Honest limits

- Six bugs from two libraries is a small sample, all single-file Python fixes of under 15 source lines (the miner's
  filter: `scripts/mine_real_bugs.py`).
- The maintainers' failing test is in the repository, as it would be in real CI. Warden is told nothing else about the
  bug.
- "Narrower" fixes pass the maintainers' tests but are not what the maintainers merged; a reviewer would catch the
  Pearson one (type 6 is never returned).
- Memorisation: the three boltons fixes were committed July to September 2026, the three tabulate fixes in March
  2026. We do not know the model's exact training cut-off, so it may have seen some of them. The two identical
  fixes are both boltons one-liners (a typo and `>` to `>=`), where there is little room to differ.

## Files

`run1/` and `run2/`: `results.json` (outcome, summary, both diffs per bug), `traces/` (hash-chained; `warden verify`),
`diffs/` (Warden's and the maintainers' diff side by side). Rerun: `python scripts/real_bugs.py run <clones_dir>`
with clones of both repositories.
