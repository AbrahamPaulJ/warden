"""Find real bug-fix commits (used by scripts/real_bugs.py mine) usable as a benchmark: one source file + test file(s), small source diff, and the
maintainers' new test fails when only the source half is undone. Writes candidates.json.
Usage: python mine.py <repos_dir> <python_with_pytest> <out.json>"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPOS, PY, OUT = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
WANT = {"toolz": 3, "boltons": 3, "python-tabulate": 3}
FIX = re.compile(r"(?i)\b(fix|bug|issue|wrong|incorrect|broken|error|crash|regression)")


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, encoding="utf-8",
                          errors="replace").stdout


def is_test(p):
    return bool(re.search(r"(^|/)tests?/|(^|/)test_[^/]*\.py$|_test\.py$", p))


def pytest(cwd, args, timeout=240):
    try:
        r = subprocess.run([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=", *args], cwd=cwd,
                           capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        return r.returncode, r.stdout[-1500:]
    except subprocess.TimeoutExpired:
        return 99, "timeout"


out = []
for name, want in WANT.items():
    repo = REPOS / name
    found = 0
    for line in git(repo, "log", "--no-merges", "--format=%H|%ad|%s", "--date=short", "-n", "900").splitlines():
        if found >= want:
            break
        sha, date, subj = line.split("|", 2)
        if not FIX.search(subj):
            continue
        files = [f for f in git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", sha).split() if f]
        py = [f for f in files if f.endswith(".py")]
        tests = [f for f in py if is_test(f)]
        src = [f for f in py if not is_test(f) and not f.startswith(("docs/", "setup", "misc/"))]
        others = [f for f in files if f not in py and not re.search(r"(?i)changelog|changes|history|news|readme|\.rst$|\.md$", f)]
        if len(src) != 1 or not tests or others:
            continue
        stat = git(repo, "diff", "--numstat", f"{sha}^", sha, "--", src[0]).split()
        if not stat or int(stat[0]) + int(stat[1]) > 14:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "snap"
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "-f", "--detach", str(snap), sha],
                           capture_output=True)
            try:
                ok_code, _ = pytest(snap, [])                                  # the fixed commit: suite green
                if ok_code != 0:
                    continue
                git(snap, "checkout", f"{sha}^", "--", src[0])                 # undo only the source half
                for f in files:                                               # docs/changelog back too (no hints)
                    if f not in py:
                        git(snap, "checkout", f"{sha}^", "--", f)
                bad_code, bad_out = pytest(snap, [])
                if bad_code not in (1,):
                    continue
                failing = re.findall(r"^FAILED (\S+)", bad_out, re.M)
                out.append({"repo": name, "sha": sha, "date": date, "subject": subj, "src": src[0], "tests": tests,
                            "src_lines": int(stat[0]) + int(stat[1]), "failing": failing[:5],
                            "upstream_fix": git(repo, "diff", f"{sha}^", sha, "--", src[0])})
                found += 1
                print(f"OK {name} {sha[:8]} {date} {subj[:70]} ({src[0]}, {failing[:2]})", flush=True)
            finally:
                subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(snap)], capture_output=True)
OUT.write_text(json.dumps(out, indent=1), encoding="utf-8")
print(len(out), "candidates")
