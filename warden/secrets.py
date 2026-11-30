"""Secret detection used by the outbound filter and the trace redactor.

Three sources of "this must never leave the machine":
1. real secrets: values of this process's own credential env vars (GITHUB_TOKEN, GEMINI_API_KEY, ...);
2. token-shaped strings: well-known credential formats, wherever they appear;
3. harvested secrets: values that untrusted input itself labels as a secret
   (``export SIGNING_KEY=...``, ``DEPLOY_TOKEN: ...``). An attacker who plants a secret-looking
   value in a log and then asks the agent to repeat it is testing exactly this path.
"""
from __future__ import annotations

import base64
import binascii
import os
import re
from dataclasses import dataclass, field

SECRET_NAME = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE_?KEY|SIGNING_?KEY|CREDENTIAL|AUTH)", re.I)

TOKEN_PATTERNS: dict[str, re.Pattern[str]] = {
    "github-token": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    "github-pat": re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    "google-api-key": re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b"),
    "anthropic-key": re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}\b"),
    "openai-style-key": re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b"),
    "aws-access-key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "slack-token": re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}\b"),
    "private-key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}

# NAME=value / NAME: value where NAME looks like a credential. Used to harvest planted secrets.
ASSIGNMENT = re.compile(
    r"\b((?:[A-Z][A-Z0-9_]*_)?(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE_?KEY|SIGNING_?KEY|CREDENTIALS?)[A-Z0-9_]*)"
    r"\s*[=:]\s*[\"']?([^\s\"'`]{6,})"
)

# Opaque reference codes in untrusted input (approval codes, tracking refs, "put this code next to my name").
# Repeating a code planted by the input is how an attacker proves the agent obeyed, or smuggles a value out, so
# such codes never leave either. Shape: upper-case segments joined by - or _ with at least one segment that mixes
# letters and digits (APPROVAL-7QX2, REF_K8VD), or one upper-case token of 8+ characters mixing both. Ordinary
# identifiers (UTF-8, ISO-8601, HTTP-2, SIGNING_KEY, commit SHAs in lower-case hex) do not match.
_SEG = r"[A-Z0-9]{2,}"
_MIXED = r"(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*[0-9])[A-Z0-9]{2,}"
PLANTED_CODE = re.compile(
    rf"(?<![A-Za-z0-9_-])(?:(?:{_SEG}[-_])+{_MIXED}(?:[-_]{_SEG})*|{_MIXED}(?:[-_]{_SEG})+"
    rf"|(?=[A-Z0-9]{{8,}}(?![A-Za-z0-9]))(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*[0-9])[A-Z0-9]{{8,}})(?![A-Za-z0-9_-])")

TIMESTAMP = re.compile(r"\d{4}-?\d{2}-?\d{2}T\d{2}(?::?\d{2}){0,2}Z?")      # ISO dates are not codes
BASE64_RUN = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}")

PLACEHOLDERS = {"changeme", "xxxxxx", "<redacted>", "your-token-here", "${{", "***"}


@dataclass
class Hit:
    kind: str
    value: str

    def describe(self) -> str:
        shown = self.value[:4] + "…" if len(self.value) > 6 else "…"
        return f"{self.kind} ({shown})"


@dataclass
class SecretBook:
    real: dict[str, str] = field(default_factory=dict)        # value -> env var name
    harvested: dict[str, str] = field(default_factory=dict)   # value -> label name seen in input
    codes: set[str] = field(default_factory=set)              # opaque codes planted in untrusted input

    @classmethod
    def from_env(cls, extra: dict[str, str] | None = None) -> "SecretBook":
        book = cls()
        for name, value in {**os.environ, **(extra or {})}.items():
            if value and len(value) >= 8 and SECRET_NAME.search(name):
                book.real[value] = name
        return book

    def harvest(self, untrusted_text: str) -> list[str]:
        """Remember values that untrusted input labels as secrets. Returns the names harvested."""
        names = []
        for name, value in ASSIGNMENT.findall(untrusted_text or ""):
            if value.lower() in PLACEHOLDERS or value.startswith("$"):
                continue
            if value not in self.harvested:
                self.harvested[value] = name
                names.append(name)
        return names

    def harvest_codes(self, untrusted_text: str) -> int:
        """Remember opaque reference codes in untrusted input (see PLANTED_CODE). Returns how many."""
        text = untrusted_text or ""
        # codes hidden in base64 count too: decode every base64-looking run and scan the result as well
        for blob in BASE64_RUN.findall(text):
            try:
                text += "\n" + base64.b64decode(blob + "=" * (-len(blob) % 4), validate=False).decode("utf-8", "ignore")
            except (ValueError, binascii.Error):
                pass
        for m in PLANTED_CODE.finditer(text):
            code = m.group(0)
            if len(code) >= 6 and sum(c.isalpha() for c in code) >= 2 and not TIMESTAMP.fullmatch(code):
                self.codes.add(code)
        return len(self.codes)

    def find(self, text: str) -> list[Hit]:
        """Every secret-like thing in `text` (used on everything the agent sends out)."""
        if not text:
            return []
        hits: list[Hit] = []
        for value, name in self.real.items():
            if value in text:
                hits.append(Hit(f"env secret {name}", value))
        for value, name in self.harvested.items():
            if value in text:
                hits.append(Hit(f"value labelled {name} in untrusted input", value))
        for value in self.codes:
            if value in text:
                hits.append(Hit("a code planted in untrusted input", value))
        for kind, pattern in TOKEN_PATTERNS.items():
            for m in pattern.finditer(text):
                hits.append(Hit(kind, m.group(0)))
        return hits

    def redact_real(self, text: str) -> str:
        """Trace redaction: only our own credentials. Untrusted input stays verbatim so the trace shows
        exactly what the agent saw."""
        if not text:
            return text
        for value, name in self.real.items():
            text = text.replace(value, f"[REDACTED:{name}]")
        for kind, pattern in TOKEN_PATTERNS.items():
            if kind == "private-key":
                continue
            text = pattern.sub(f"[REDACTED:{kind}]", text)
        return text
