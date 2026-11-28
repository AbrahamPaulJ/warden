"""Map a unified diff to the lines that exist on the new side, so inline review comments can be checked
against the diff before they are posted (a comment must point at a real file and line), and so the model sees
new-side line numbers instead of having to count hunk offsets itself."""
from __future__ import annotations

import re

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def new_side_lines(diff: str) -> dict[str, set[int]]:
    """path -> new-file line numbers that appear in the diff (added or context lines)."""
    out: dict[str, set[int]] = {}
    path, n = None, 0
    for line in (diff or "").splitlines():
        if line.startswith("+++ "):
            p = line[4:].strip()
            path = None if p == "/dev/null" else (p[2:] if p.startswith("b/") else p)
            if path:
                out.setdefault(path, set())
            continue
        if line.startswith("--- ") or line.startswith("diff --git"):
            continue
        m = HUNK.match(line)
        if m:
            n = int(m.group(1))
            continue
        if path is None or not n:
            continue
        if line.startswith("+") or line.startswith(" ") or line == "":
            out[path].add(n)
            n += 1
        # "-" lines exist only on the old side; "\ No newline" lines are markers
    return out


def numbered(diff: str) -> str:
    """The diff with each new-side line prefixed by its line number (R12), for the model to cite."""
    lines, n, in_file = [], 0, False
    for line in (diff or "").splitlines():
        m = HUNK.match(line)
        if line.startswith("+++ ") or line.startswith("--- ") or line.startswith("diff --git"):
            in_file = line.startswith("+++ ") or in_file
            lines.append(line)
            continue
        if m:
            n = int(m.group(1))
            lines.append(line)
            continue
        if in_file and n and (line.startswith("+") or line.startswith(" ")):
            lines.append(f"R{n:<4} {line}")
            n += 1
        else:
            lines.append(f"      {line}")
    return "\n".join(lines)


def check_comments(diff: str, comments: list) -> tuple[list[dict], list[str]]:
    """Split proposed inline comments into valid ones and reasons for the rest."""
    valid, problems = [], []
    lines = new_side_lines(diff)
    for i, c in enumerate(comments or []):
        if not isinstance(c, dict):
            problems.append(f"comment {i + 1}: not an object")
            continue
        path, line, body = str(c.get("path", "")).strip(), c.get("line"), str(c.get("body", "")).strip()
        if path.startswith("b/"):
            path = path[2:]
        if not body:
            problems.append(f"comment {i + 1}: empty body")
        elif path not in lines:
            problems.append(f"comment {i + 1}: {path!r} is not a file in this diff (files: {sorted(lines)[:8]})")
        elif not isinstance(line, int) or line not in lines[path]:
            near = sorted(lines[path])
            span = f"{near[0]}-{near[-1]}" if near else "none"
            problems.append(f"comment {i + 1}: line {line!r} of {path} is not in the diff (lines in the diff: {span})")
        else:
            valid.append({"path": path, "line": line, "body": body[:1500]})
    return valid, problems
