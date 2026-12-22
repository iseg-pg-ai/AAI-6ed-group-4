"""Environment-driven settings and provenance helpers for AAI Group 4.

Reads COURSE_MODEL, COURSE_BASE_URL, COURSE_API_KEY, and runtime path overrides
via pydantic-settings with secret masking and test-isolated dotenv loading.

Ref: Docs/implementation_plan.md, section 3, WP-01.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import ClassVar
from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.core.types import BackendTagSetting, LogLevel, NonBlankStr, ReasoningEffort, ResolvedBackendTag


def _default_repo_root() -> Path:
    """Return the repository root directory containing src/."""
    return Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Immutable application settings resolved from env vars and optional .env files."""

    model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(
        frozen=True,
        extra="ignore",
        allow_inf_nan=False,
        env_file=None,
        env_file_encoding="utf-8",
        env_ignore_empty=True,
    )

    repo_root: Path = Field(default_factory=_default_repo_root)
    course_model: NonBlankStr = "gemma4:e4b"
    course_base_url: str = "http://localhost:11434/v1"
    course_api_key: SecretStr = Field(default=SecretStr("ollama"))
    course_backend_tag: BackendTagSetting = "auto"
    course_quantization: str | None = None
    course_temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    course_reasoning_effort: ReasoningEffort | None = None
    course_timeout_seconds: float = Field(default=180.0, gt=0.0)

    llama_model_path: Path = Path("models/gemma-4-E4B-it-UD-Q8_K_XL.gguf")
    llama_port: int = Field(default=8080, ge=1, le=65535)
    llama_ngl: int = Field(default=0, ge=0)
    llama_ctx: int = Field(default=8192, ge=512)

    log_level: LogLevel = "INFO"
    eval_dir: Path = Path("eval")
    results_dir: Path = Path("results")

    @field_validator("course_base_url")
    @classmethod
    def _validate_course_base_url(cls, value: str) -> str:
        cleaned = value.strip()
        parsed = urlparse(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("COURSE_BASE_URL must be an http/https URL with a valid host")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("COURSE_BASE_URL contains an invalid port") from exc
        if port is not None and not (1 <= port <= 65535):
            raise ValueError("COURSE_BASE_URL port must be between 1 and 65535")
        return cleaned

    @field_validator("course_api_key")
    @classmethod
    def _validate_course_api_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("COURSE_API_KEY must not be blank or whitespace-only")
        return value

    @field_validator("course_quantization", mode="before")
    @classmethod
    def _normalize_quantization(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("course_reasoning_effort", mode="before")
    @classmethod
    def _normalize_reasoning_effort(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip().lower()
            return stripped or None
        return value

    @field_validator("course_backend_tag", mode="before")
    @classmethod
    def _normalize_backend_tag(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @property
    def eval_dir_path(self) -> Path:
        """Resolved directory containing frozen evaluation artifacts."""
        return (self.repo_root / self.eval_dir).resolve()

    @property
    def eval_manifest_path(self) -> Path:
        """Resolved path to eval/manifest.json."""
        return self.eval_dir_path / "manifest.json"

    @property
    def eval_games_dir(self) -> Path:
        """Resolved directory containing compiled clean and attack .z8 games."""
        return self.eval_dir_path / "games"

    @property
    def results_dir_path(self) -> Path:
        """Resolved directory containing run traces, tables, and figures."""
        return (self.repo_root / self.results_dir).resolve()

    @property
    def results_runs_dir(self) -> Path:
        """Resolved directory containing JSONL EpisodeTrace run files."""
        return self.results_dir_path / "runs"

    @property
    def results_tables_dir(self) -> Path:
        """Resolved directory containing generated CSV/Markdown tables."""
        return self.results_dir_path / "tables"

    @property
    def results_figures_dir(self) -> Path:
        """Resolved directory containing generated PNG/SVG figures."""
        return self.results_dir_path / "figures"

    @property
    def llama_model_file_path(self) -> Path:
        """Resolved path to the local GGUF model file for llama-server."""
        return (self.repo_root / self.llama_model_path).resolve()

    @property
    def base_url_host(self) -> str:
        """Sanitized host[:port] extracted from COURSE_BASE_URL without userinfo or path."""
        parsed = urlparse(self.course_base_url)
        host = parsed.hostname or ""
        formatted_host = f"[{host}]" if ":" in host else host
        return f"{formatted_host}:{parsed.port}" if parsed.port is not None else formatted_host

    @property
    def resolved_backend_tag(self) -> ResolvedBackendTag:
        """Resolve 'auto' backend tag from COURSE_BASE_URL host and port."""
        if self.course_backend_tag != "auto":
            return self.course_backend_tag
        parsed = urlparse(self.course_base_url)
        host = (parsed.hostname or "").lower()
        port = parsed.port
        if host == "generativelanguage.googleapis.com" or host.endswith(".googleapis.com"):
            return "google-ai-studio"
        if port == 11434:
            return "ollama"
        if host in {"localhost", "127.0.0.1", "::1", "host.docker.internal"} and port in {8080, self.llama_port}:
            return "llama.cpp"
        return "custom"


def load_settings(
    repo_root: Path | None = None,
    *,
    env_file: Path | str | None = None,
) -> Settings:
    """Instantiate Settings with explicit repo_root and opt-in dotenv loading.

    Args:
        repo_root: Optional repository root override for resolving relative paths.
        env_file: Optional dotenv file path. Defaults to None so tests stay isolated
            from any local developer .env file.

    Returns:
        Validated immutable Settings instance.
    """
    if env_file is None:
        return Settings(repo_root=repo_root) if repo_root is not None else Settings()

    class _EnvScopedSettings(Settings):
        model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(
            frozen=True,
            extra="ignore",
            allow_inf_nan=False,
            env_file=env_file,
            env_file_encoding="utf-8",
            env_ignore_empty=True,
        )

    return _EnvScopedSettings(repo_root=repo_root) if repo_root is not None else _EnvScopedSettings()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached repository Settings, reading repo_root/.env when present."""
    root = _default_repo_root()
    dotenv_path = root / ".env"
    return load_settings(
        repo_root=root,
        env_file=dotenv_path if dotenv_path.is_file() else None,
    )
