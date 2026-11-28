"""The code host Warden works against. Two implementations: LocalForge (no network, for judges and the
Trap Pack) and GitHubForge (a real sandbox repo). The agent never talks to a forge directly: every write
goes through the tool layer, which checks policy and logs an `outbound` trace record first."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from ..events import Event
from ..workspace import Workspace

BOT_SIGNATURE = "\n\n---\n*Warden, an automated agent. It cannot merge, approve or push to the default branch.*"


@dataclass
class OpenedPR:
    number: int
    url: str
    ci: str = "pending"     # success | failure | pending


class Forge(ABC):
    name = "forge"
    default_branch = "main"

    @abstractmethod
    async def poll_events(self, seen: set[str]) -> list[Event]: ...

    @abstractmethod
    async def prepare_workspace(self, event: Event, dest: Path, ws_factory) -> Workspace: ...

    @abstractmethod
    async def comment(self, event: Event, body: str) -> str: ...

    @abstractmethod
    async def review(self, event: Event, verdict: str, body: str, comments: list[dict] | None = None) -> str: ...

    @abstractmethod
    async def add_labels(self, event: Event, labels: list[str]) -> str: ...

    @abstractmethod
    async def push_and_open_pr(self, ws: Workspace, branch: str, title: str, body: str) -> OpenedPR: ...

    async def remote_stop(self) -> str | None:
        return None

    async def close(self) -> None:
        return None
