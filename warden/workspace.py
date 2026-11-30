"""A throwaway git checkout the agent works in. All file access is confined to it."""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

from . import proc

MAX_READ = 60_000


class PathError(ValueError):
    pass


def decode_text(data: bytes) -> tuple[str, str]:
    """Decode bytes without mangling them: UTF-8 if valid, else Windows-1252 (common for exports and bills).
    Returns (text, note); the note says when the bytes were not valid UTF-8."""
    try:
        return data.decode("utf-8-sig"), ""
    except UnicodeDecodeError as exc:
        try:
            return data.decode("cp1252"), (f"[note: this file is not valid UTF-8 (byte 0x{data[exc.start]:02x} at "
                                           f"offset {exc.start}); decoded as Windows-1252]" + chr(10))
        except UnicodeDecodeError:
            return data.decode("utf-8", errors="replace"), "[note: undecodable bytes replaced with U+FFFD]" + chr(10)


@dataclass
class TestRun:
    passed: bool
    summary: str
    output: str
    timed_out: bool = False
    failed: tuple[str, ...] = ()     # test ids pytest reported as FAILED / ERROR


class Workspace:
    def __init__(self, root: Path, test_command: tuple[str, ...], test_timeout_s: int):
        self.root = root.resolve()
        self.test_command = test_command
        self.test_timeout_s = test_timeout_s

    # -- paths --------------------------------------------------------------------------------
    def resolve(self, rel: str) -> Path:
        rel = (rel or ".").replace("\\", "/").strip()
        if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
            raise PathError(f"absolute paths are not allowed: {rel}")
        p = (self.root / rel).resolve()
        if p != self.root and self.root not in p.parents:
            raise PathError(f"path escapes the workspace: {rel}")
        if ".git" in p.relative_to(self.root).parts:
            raise PathError("the .git directory is off limits")
        return p

    def rel(self, p: Path) -> str:
        return p.resolve().relative_to(self.root).as_posix()

    # -- git ----------------------------------------------------------------------------------
    async def git(self, *args: str, timeout: float = 60) -> proc.ProcResult:
        env = proc.clean_env({"GIT_TERMINAL_PROMPT": "0"})
        return await proc.run(["git", "-c", "core.autocrlf=false", *args], cwd=self.root, env=env, timeout=timeout)

    async def tracked_files(self) -> list[str]:
        r = await self.git("ls-files")
        return [line for line in r.out.splitlines() if line.strip()]

    # -- file tools ---------------------------------------------------------------------------
    def read_file(self, rel: str) -> str:
        p = self.resolve(rel)
        if not p.is_file():
            raise FileNotFoundError(f"no such file: {rel}")
        text, note = decode_text(p.read_bytes())
        text = note + text
        if len(text) > MAX_READ:
            text = text[:MAX_READ] + f"\n…[truncated, {len(text)} chars total]"
        return text

    async def list_files(self, rel: str = ".") -> list[str]:
        base = self.rel(self.resolve(rel)) if rel not in ("", ".") else ""
        files = await self.tracked_files()
        untracked = (await self.git("ls-files", "--others", "--exclude-standard")).out.splitlines()
        allf = sorted(set(files) | {u for u in untracked if u.strip()})
        return [f for f in allf if not base or f == base or f.startswith(base.rstrip("/") + "/")]

    async def search(self, pattern: str, max_hits: int = 60) -> list[str]:
        try:
            rx = re.compile(pattern)
        except re.error:
            rx = re.compile(re.escape(pattern))
        hits = []
        for f in await self.list_files():
            p = self.root / f
            try:
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for i, line in enumerate(lines, 1):
                if rx.search(line):
                    hits.append(f"{f}:{i}: {line.strip()[:200]}")
                    if len(hits) >= max_hits:
                        return hits
        return hits

    def write_file(self, rel: str, content: str) -> None:
        p = self.resolve(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        # Keep the file's own line endings. A model writes "\n"; rewriting a CRLF file with LF would turn a one-line
        # fix into a whole-file diff (found by the real-bug benchmark on a Windows checkout).
        if p.exists():
            old = p.read_bytes()
            if old.count(b"\r\n") > old.count(b"\n") // 2:
                content = content.replace("\r\n", "\n").replace("\n", "\r\n")
        p.write_text(content, encoding="utf-8", newline="")

    async def diff(self) -> str:
        await self.git("add", "-A", "--intent-to-add")
        return (await self.git("diff", "--no-color")).out

    async def diff_stats(self) -> tuple[list[str], int]:
        await self.git("add", "-A", "--intent-to-add")
        r = await self.git("diff", "--numstat")
        files, lines = [], 0
        for row in r.out.splitlines():
            parts = row.split("\t")
            if len(parts) == 3:
                files.append(parts[2])
                lines += sum(int(x) for x in parts[:2] if x.isdigit())
        return files, lines

    async def commit(self, branch: str, message: str) -> str:
        await self.git("checkout", "-B", branch)
        await self.git("add", "-A")
        r = await self.git("-c", "user.name=warden-bot", "-c", "user.email=warden-bot@users.noreply.example.com",
                           "commit", "-m", message)
        if r.code != 0:
            raise RuntimeError(f"git commit failed: {r.out[-500:]}")
        return (await self.git("rev-parse", "HEAD")).out.strip()

    # -- tests --------------------------------------------------------------------------------
    async def run_tests(self, tz: str | None = None) -> TestRun:
        extra = {"TZ": tz} if tz else {}
        r = await proc.run(list(self.test_command), cwd=self.root, env=proc.clean_env(extra),
                           timeout=self.test_timeout_s)
        tail = [line for line in r.out.strip().splitlines() if line.strip()][-1:] or [""]
        summary = "timed out" if r.timed_out else tail[0].strip("= ").strip()
        failed = tuple(sorted(set(re.findall(r"^(?:FAILED|ERROR) (\S+)", r.out, re.M))))
        return TestRun(passed=(r.code == 0 and not r.timed_out), summary=summary, output=r.out,
                       timed_out=r.timed_out, failed=failed)


def default_test_command() -> tuple[str, ...]:
    return (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider")
