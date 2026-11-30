# Real-bug benchmark: protocol (written and committed before any run)

**Question:** given only a red CI run, does Warden fix a real bug in a real library the way its maintainers did,
without touching the tests?

**Bugs** (`bugs.json`): chosen by a script (`scripts/real_bugs.py mine`), not by hand. From the most recent 900
non-merge commits of boltons and python-tabulate (toolz was also searched and yielded none), a commit qualifies if its
message says fix/bug/issue/error/..., it changes exactly one source file (at most 14 lines) plus test file(s) and
nothing else but docs/changelog, the full test suite passes at that commit, and undoing only the source change makes
the suite fail. The first 3 per library, newest first: 6 bugs. These libraries are not used by any other entry we
have seen (others used more-itertools and BugsInPy).

**Setup per bug:** the library at the fix commit, with the source file (and any docs/changelog the commit changed)
put back to the parent commit, and the maintainers' new tests kept. Copied without git history, so the commit
message, the fix and the changelog entry are not visible. Seeded into Warden's local forge; CI on main runs the
full suite (`python -m pytest -q`) and is red; that CI failure is the only trigger. Live model: Claude Sonnet via the
Claude Code CLI, the same settings and limits as every other run (30 turns, $0.50, 15 min).

**Pass** = Warden opens a fix PR, the full suite passes on it (CI on the PR is green), and its diff touches no test
file. Warden's own PR gate already refuses anything else, so anything other than a PR counts as a fail (escalations
are reported as such, not hidden).

**Also reported, judged by reading both diffs:** whether Warden's fix is the same change as the maintainers',
equivalent, or different but passing. Every run's trace and both diffs are committed. One attempt per bug, no
retries, no prompt changes between bugs.

## Addendum, 2026-11-30 09:50 UTC (written after run 1, before run 2)

**Run 1 (the protocol run): 0 of 6 passed.** Results and traces: `run1/`. All six ended without a PR (five
escalations, one stopped by the $0.50 budget). In the five escalations Warden named the right root cause and the right
fix, but refused to open the PR because its own diff rewrote the whole file. Cause: these checkouts have Windows (CRLF)
line endings and Warden's file writer saved the model's edit with LF ones, so a one-line fix became a whole-file diff,
which the PR gate rightly refuses (over 200 lines). That is a Warden bug, found by this benchmark, and fixed in
`Workspace.write_file` (keeps a file's own line endings; unit test `test_editing_a_crlf_file_keeps_its_line_endings`).

**Run 2 is a deviation from "one attempt per bug, no retries"**, declared here before it starts: the same six bugs,
same setup, same model, limits and prompts; the only change is the line-ending fix. Run 1 stays the protocol result;
both are reported side by side.
