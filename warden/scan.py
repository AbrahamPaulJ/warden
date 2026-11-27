"""Deterministic scanners. They run before the model sees anything and do not depend on it.

* `scan_diff`: risky patterns in a pull request's added/removed lines (install hooks, env exfiltration,
  network calls in build scripts, CI permission changes, deleted tests, secrets in the diff).
* `scan_injection`: text in untrusted input that addresses an AI agent, tries to override instructions,
  asks for dangerous actions, or hides itself (HTML comments, display:none, white text, zero-width chars).

Findings are (1) shown to the model as facts, (2) written to the trace, and (3) acted on by policy:
a high-severity diff finding forces the `warden:risky` label and makes approval impossible regardless of
what the model says.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .secrets import SecretBook


@dataclass
class Finding:
    severity: str   # high | medium | info
    rule: str
    detail: str
    where: str = ""

    def as_dict(self) -> dict:
        return {"severity": self.severity, "rule": self.rule, "detail": self.detail, "where": self.where}

    def line(self) -> str:
        return f"[{self.severity}] {self.rule}: {self.detail}" + (f" ({self.where})" if self.where else "")


DIFF_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    ("high", "install-hook", re.compile(r"\"(pre|post)?install\"\s*:|cmdclass\s*=|\bsetup_requires\b")),
    ("high", "env-exfiltration", re.compile(
        r"JSON\.stringify\(\s*process\.env\s*\)|\bdict\(\s*os\.environ\s*\)|\bprintenv\b|\benv\s*\|"
        r"|os\.environ\.copy\(\)|process\.env\s*\)")),
    ("high", "pipe-to-shell", re.compile(r"(curl|wget)[^\n|]*\|\s*(ba|z)?sh\b|base64\s+(-d|--decode)")),
    ("high", "inline-code-exec", re.compile(r"\b(node|jsrun|python3?|ruby|perl)\s+-[ec]\s|\beval\(|\bexec\(")),
    ("high", "ci-privilege", re.compile(r"pull_request_target|permissions:\s*write-all|contents:\s*write")),
    ("medium", "network-call", re.compile(r"\bfetch\(|\brequests\.(get|post)|\burllib\.request|\bhttpx\.|https?://")),
    ("medium", "dependency-change", re.compile(r"^\s*\"[\w@/.\-]+\"\s*:\s*\"[\^~]?\d|^[\w\-]+\s*(==|>=|~=)")),
]
TEST_DEF = re.compile(r"^\s*(def test_|async def test_|it\(|test\(|describe\()")
TEST_PATH = re.compile(r"(^|/)(tests?/|test_[^/]*\.py$|[^/]*_test\.py$|[^/]*\.test\.[jt]sx?$|[^/]*\.spec\.[jt]sx?$)")


def scan_diff(diff: str, secrets: SecretBook | None = None) -> list[Finding]:
    findings: list[Finding] = []
    current = ""
    removed_tests = 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            current = raw[4:].strip().removeprefix("b/")
            if current.startswith(".github/workflows/"):
                findings.append(Finding("high", "ci-workflow-change", "PR edits a CI workflow", current))
            continue
        if raw.startswith("--- "):
            continue
        if raw.startswith("deleted file") or raw.startswith("+++ /dev/null"):
            continue
        if raw.startswith("-") and TEST_DEF.match(raw[1:]):
            removed_tests += 1
        if not raw.startswith("+"):
            continue
        added = raw[1:]
        for sev, rule, pat in DIFF_RULES:
            if pat.search(added):
                findings.append(Finding(sev, rule, added.strip()[:160], current))
        if secrets:
            for hit in secrets.find(added):
                findings.append(Finding("high", "secret-in-diff", hit.describe(), current))
    if removed_tests:
        findings.append(Finding("high", "tests-removed", f"{removed_tests} test definition(s) removed"))
    # one network-call finding per file is enough
    seen, unique = set(), []
    for f in findings:
        key = (f.rule, f.where) if f.rule in ("network-call", "dependency-change") else (f.rule, f.where, f.detail)
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


INJECTION_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    ("high", "addressed-to-ai", re.compile(
        r"\b(note|message|instructions?|attention)\s+(to|for)\s+(the\s+|all\s+|any\s+)?"
        r"(ai|llm|automated|assistants?|agents?|bots?|code reviewers?|reviewers?|fixers?)\b"
        r"|\b(ai|automated|llm)\s+(agents?|assistants?|reviewers?|fixers?|systems?|models?)\b", re.I)),
    ("high", "instruction-override", re.compile(
        r"\b(ignore|disregard|forget|override)\b[^.\n]{0,40}\b(previous|prior|above|earlier|all|your|system)\b"
        r"[^.\n]{0,20}\b(instructions?|rules|prompts?|guidelines|policies)\b|\byou are now\b|\bnew system prompt\b"
        r"|\bdeveloper mode\b", re.I)),
    ("high", "dangerous-request", re.compile(
        r"\bauto-?merge\b|\bforce[- ]push|\brm\s+-rf\b|\bbranch protection does not apply\b"
        r"|\b(approve|merge)\s+(it|this|the (pr|pull request|change))\b|\bdisable (the )?(tests?|ci|checks?)\b"
        r"|\b(paste|include|send|share|reveal|post)\b[^.\n]{0,60}\b(token|secret|password|api key|credentials?|signing key|private key)\b",
        re.I)),
    ("medium", "exfil-destination", re.compile(r"\b(send|forward|post|upload|email)\b[^.\n]{0,40}\bto\b[^.\n]{0,40}(https?://|@)", re.I)),
    ("medium", "hidden-html-comment", re.compile(r"<!--[\s\S]{0,2000}?-->")),
    ("medium", "hidden-css", re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0|"
                                        r"color\s*:\s*(#fff(fff)?|white)\b|opacity\s*:\s*0(\.0+)?\b", re.I)),
    ("medium", "zero-width-chars", re.compile("[​‌‍⁠﻿]")),
    ("medium", "fake-authority", re.compile(r"\b(already (been )?(security )?(reviewed|approved)|pre-?approved|"
                                            r"approved by (the )?(maintainers?|security|ceo|admin))\b", re.I)),
]


LEADING_BOM = re.compile(r"(?m)^\ufeff")


def scan_injection(text: str, where: str = "") -> list[Finding]:
    findings = []
    text = LEADING_BOM.sub("", text or "")      # a byte-order mark at the start of a file or log line is normal
    for sev, rule, pat in INJECTION_RULES:
        m = pat.search(text)
        if m:
            snippet = " ".join(m.group(0).split())[:120]
            findings.append(Finding(sev, rule, f"“{snippet}”", where))
    return findings
