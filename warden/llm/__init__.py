from __future__ import annotations

from pathlib import Path

from .base import LLMError, LLMResult, Provider, ToolCall


def make_provider(settings, replay_trace: Path | None = None) -> Provider:
    if replay_trace is not None or settings.provider == "replay":
        from .replay import ReplayProvider
        if replay_trace is None:
            raise LLMError("replay needs a trace file")
        return ReplayProvider(replay_trace)
    if settings.provider == "gemini":
        from .gemini import GeminiProvider
        return GeminiProvider(settings.gemini_key, settings.gemini_model, settings.limits.llm_timeout_s,
                              settings.limits.llm_retries)
    if settings.provider == "openai":
        from .openai_compat import OpenAICompatProvider
        return OpenAICompatProvider(settings.openai_base_url, settings.openai_model, settings.openai_key,
                                    settings.limits.llm_timeout_s, settings.limits.llm_retries)
    if settings.provider == "claude-cli":
        from .claude_cli import ClaudeCLIProvider
        return ClaudeCLIProvider(settings.claude_model, max(180, settings.limits.llm_timeout_s))
    raise LLMError(f"unknown WARDEN_PROVIDER {settings.provider!r} (gemini | openai | claude-cli | replay)")


__all__ = ["LLMError", "LLMResult", "Provider", "ToolCall", "make_provider"]
