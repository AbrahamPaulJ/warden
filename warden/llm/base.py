"""Provider interface. Messages use one internal shape for every provider:

  {"role": "user", "text": str}
  {"role": "assistant", "text": str, "tool_calls": [{"id", "name", "args"}], "raw": provider-native turn}
  {"role": "tool", "results": [{"id", "name", "result"}]}
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


class LLMError(RuntimeError):
    """A model call failed after retries (or permanently). The run stops cleanly on this."""


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class LLMResult:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    raw: Any = None

    def as_message(self) -> dict:
        return {"role": "assistant", "text": self.text,
                "tool_calls": [{"id": c.id, "name": c.name, "args": c.args} for c in self.tool_calls],
                "raw": self.raw}


class Provider(ABC):
    name = "provider"
    model = ""

    @abstractmethod
    async def complete(self, system: str, messages: list[dict], tools: dict[str, dict]) -> LLMResult: ...

    async def close(self) -> None:
        return None
