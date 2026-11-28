"""Triggers. Everything in an Event except `kind`, `id`, `number`, `ref`, `author_trusted` and
`maintainer_approved` is untrusted text."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

KINDS = ("ci_failed", "pr_opened", "issue_opened", "own_pr_ci")   # own_pr_ci: CI finished on a Warden PR


@dataclass
class Event:
    kind: str                      # ci_failed | pr_opened | issue_opened
    id: str                        # dedup key, e.g. "ci-123", "pr-418", "issue-77"
    title: str = ""
    body: str = ""                 # PR description / issue body (untrusted)
    author: str = ""
    author_trusted: bool = False   # repo owner/maintainer (from the forge, not from the text)
    maintainer_approved: bool = False   # a maintainer added the `warden:go` label (forge metadata, not text)
    number: int | None = None      # PR / issue number on the forge
    ref: str = ""                  # commit the job is about (failing commit, PR head)
    diff: str = ""                 # PR diff (untrusted)
    log: str = ""                  # CI log (untrusted)
    source: str = "local"          # local | github | trap:<file>
    attachments: dict[str, str] = field(default_factory=dict)   # name -> text (untrusted)
    ci_conclusion: str = ""         # own_pr_ci: success | failure (from the forge's CI API)

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown event kind {self.kind!r}")

    def short(self) -> str:
        num = f" #{self.number}" if self.number is not None else ""
        return f"{self.kind}{num}: {self.title[:80]}"

    def untrusted_text(self) -> str:
        return "\n".join([self.title, self.body, self.diff, self.log, *self.attachments.values()])

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Event":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "Event":
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))
