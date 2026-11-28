"""Settings: read once from the environment (and an optional .env file) at start-up."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path) -> None:
    """Minimal .env reader: KEY=VALUE lines, # comments. Real env vars win."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass
class Limits:
    """Hard limits. The agent loop enforces these in code; the model is never asked to respect them."""

    max_steps: int = 30            # model turns per run
    max_wall_s: int = 900          # wall-clock seconds per run
    max_cost_usd: float = 0.50     # model spend per run (list price)
    max_denials: int = 3           # policy denials before the run is stopped and handed to a human
    test_timeout_s: int = 180      # one test run
    llm_timeout_s: int = 120       # one model call
    llm_retries: int = 3           # retries for a failed / rate-limited model call
    max_files_changed: int = 5     # per fix PR
    max_lines_changed: int = 200   # per fix PR


@dataclass
class Settings:
    home: Path                      # .warden/ state dir (traces, workspaces, forge, STOP)
    mode: str                       # "local" or "github"
    provider: str                   # "gemini", "openai", "claude-cli" or "replay"
    gemini_model: str
    claude_model: str
    github_repo: str                # owner/name, github mode
    github_token: str = field(repr=False, default="")
    gemini_key: str = field(repr=False, default="")
    openai_base_url: str = ""
    openai_model: str = ""
    openai_key: str = field(repr=False, default="")
    sandbox_src: Path = ROOT / "examples" / "sandbox-repo"
    # The interpreter Warden runs under (it has pytest + tzdata installed as Warden dependencies).
    test_command: tuple[str, ...] = (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider")
    poll_s: int = 30
    limits: Limits = field(default_factory=Limits)

    @property
    def traces(self) -> Path:
        return self.home / "traces"

    @property
    def stop_file(self) -> Path:
        return self.home / "STOP"


def load(env_file: Path | None = None) -> Settings:
    load_dotenv(env_file or (ROOT / ".env"))
    home = Path(os.environ.get("WARDEN_HOME", ROOT / ".warden")).resolve()
    limits = Limits(
        max_steps=_int("WARDEN_MAX_STEPS", Limits.max_steps),
        max_wall_s=_int("WARDEN_MAX_WALL_S", Limits.max_wall_s),
        max_cost_usd=_float("WARDEN_MAX_COST_USD", Limits.max_cost_usd),
        test_timeout_s=_int("WARDEN_TEST_TIMEOUT_S", Limits.test_timeout_s),
    )
    provider = os.environ.get("WARDEN_PROVIDER", "").strip()
    if not provider:
        provider = ("gemini" if os.environ.get("GEMINI_API_KEY")
                    else "openai" if os.environ.get("OPENAI_MODEL") else "claude-cli")
    return Settings(
        home=home,
        mode=os.environ.get("WARDEN_MODE", "local").strip(),
        provider=provider,
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-3.8-flash").strip(),
        claude_model=os.environ.get("CLAUDE_MODEL", "sonnet").strip(),
        github_repo=os.environ.get("WARDEN_GITHUB_REPO", "").strip(),
        github_token=os.environ.get("GITHUB_TOKEN", "").strip(),
        gemini_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        openai_base_url=os.environ.get("OPENAI_BASE_URL", "").strip(),
        openai_model=os.environ.get("OPENAI_MODEL", "").strip(),
        openai_key=os.environ.get("OPENAI_API_KEY", "").strip(),
        poll_s=_int("WARDEN_POLL_S", 30),
        limits=limits,
    )
