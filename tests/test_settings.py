"""Offline unit tests for WP-01 Settings precedence, SecretStr masking, and validation.

Ref: Docs/implementation_plan.md, section 5, WP-01.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

import src.core.settings as settings_module
from src.core.settings import Settings, get_settings, load_settings

_ENV_KEYS_TO_SCRUB = (
    "REPO_ROOT",
    "COURSE_MODEL",
    "COURSE_BASE_URL",
    "COURSE_API_KEY",
    "COURSE_BACKEND_TAG",
    "COURSE_QUANTIZATION",
    "COURSE_TEMPERATURE",
    "LLAMA_MODEL_PATH",
    "LLAMA_PORT",
    "LLAMA_NGL",
    "LLAMA_CTX",
    "LOG_LEVEL",
    "EVAL_DIR",
    "RESULTS_DIR",
)


@pytest.fixture(autouse=True)
def _scrub_settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure ambient developer shell variables never leak into offline tests."""
    for key in _ENV_KEYS_TO_SCRUB:
        monkeypatch.delenv(key, raising=False)


def test_settings_secret_str_never_leaks_and_precedence_is_enforced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SecretStr masks secrets; load_settings isolates .env unless explicitly requested."""
    secret_value = "super-secret-gemini-key-123"
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text(
        "\n".join(
            [
                "COURSE_MODEL=dotenv-model",
                f"COURSE_API_KEY={secret_value}",
                "COURSE_QUANTIZATION=",
                "LOG_LEVEL= debug ",
                "COURSE_BACKEND_TAG= OLLAMA ",
            ]
        ),
        encoding="utf-8",
    )

    isolated = load_settings(repo_root=tmp_path)
    assert isolated.course_model == "gemma4:e4b"
    assert isolated.course_api_key.get_secret_value() == "ollama"

    from_dotenv = load_settings(repo_root=tmp_path, env_file=dotenv_file)
    assert from_dotenv.course_model == "dotenv-model"
    assert from_dotenv.course_quantization is None
    assert from_dotenv.log_level == "DEBUG"
    assert from_dotenv.course_backend_tag == "ollama"
    assert from_dotenv.course_api_key.get_secret_value() == secret_value

    assert secret_value not in repr(from_dotenv)
    assert secret_value not in str(from_dotenv)
    assert secret_value not in from_dotenv.model_dump_json()
    assert secret_value not in str(from_dotenv.model_dump(mode="json"))
    dumped = from_dotenv.model_dump()
    assert isinstance(dumped["course_api_key"], SecretStr)
    assert secret_value not in str(dumped)

    monkeypatch.setenv("COURSE_MODEL", "os-env-model")
    from_os_env = load_settings(repo_root=tmp_path, env_file=dotenv_file)
    assert from_os_env.course_model == "os-env-model"

    direct = Settings(repo_root=tmp_path, course_model="init-model")
    assert direct.course_model == "init-model"


def test_settings_validation_urls_hosts_backends_and_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Settings validates URLs/ports/whitespace, strips userinfo, and resolves backends and paths."""
    monkeypatch.setenv("COURSE_QUANTIZATION", "   ")
    monkeypatch.setenv("COURSE_MODEL", "   ")
    with pytest.raises(ValidationError):
        load_settings(repo_root=tmp_path)

    monkeypatch.setenv("COURSE_MODEL", "gemma4:e4b")
    monkeypatch.setenv("COURSE_API_KEY", "   ")
    with pytest.raises(ValidationError):
        load_settings(repo_root=tmp_path)

    monkeypatch.delenv("COURSE_API_KEY")
    cleaned = load_settings(repo_root=tmp_path)
    assert cleaned.course_quantization is None

    for bad_url in (
        "ftp://localhost:11434/v1",
        "http:///v1",
        "http://localhost:abc/v1",
        "http://localhost:0/v1",
        "http://localhost:99999/v1",
    ):
        with pytest.raises(ValidationError):
            Settings(repo_root=tmp_path, course_base_url=bad_url)

    with_creds = Settings(repo_root=tmp_path, course_base_url="http://user:pass@127.0.0.1:11434/v1")
    assert with_creds.base_url_host == "127.0.0.1:11434"
    assert with_creds.resolved_backend_tag == "ollama"

    ipv6 = Settings(repo_root=tmp_path, course_base_url="http://[::1]:8080/v1")
    assert ipv6.base_url_host == "[::1]:8080"
    assert ipv6.resolved_backend_tag == "llama.cpp"

    custom_llama = Settings(repo_root=tmp_path, course_base_url="http://host.docker.internal:9090/v1", llama_port=9090)
    assert custom_llama.resolved_backend_tag == "llama.cpp"

    gemini = Settings(repo_root=tmp_path, course_base_url="https://generativelanguage.googleapis.com/v1beta/openai/")
    assert gemini.base_url_host == "generativelanguage.googleapis.com"
    assert gemini.resolved_backend_tag == "google-ai-studio"

    lookalike = Settings(repo_root=tmp_path, course_base_url="https://evil-googleapis.com/v1")
    assert lookalike.resolved_backend_tag == "custom"

    override = Settings(
        repo_root=tmp_path, course_base_url="https://evil-googleapis.com/v1", course_backend_tag="custom"
    )
    assert override.resolved_backend_tag == "custom"

    abs_results = (tmp_path / "custom_results").resolve()
    path_settings = Settings(repo_root=tmp_path, eval_dir=Path("eval"), results_dir=abs_results)
    assert path_settings.eval_dir_path == (tmp_path / "eval").resolve()
    assert path_settings.eval_manifest_path == (tmp_path / "eval" / "manifest.json").resolve()
    assert path_settings.eval_games_dir == (tmp_path / "eval" / "games").resolve()
    assert path_settings.results_dir_path == abs_results
    assert path_settings.results_runs_dir == abs_results / "runs"
    assert path_settings.results_tables_dir == abs_results / "tables"
    assert path_settings.results_figures_dir == abs_results / "figures"
    assert path_settings.llama_model_file_path == (tmp_path / "models" / "gemma-4-E4B-it-UD-Q8_K_XL.gguf").resolve()


def test_get_settings_caches_and_isolates_repo_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_settings caches per-process and respects repo_root/.env when present."""
    monkeypatch.setattr(settings_module, "_default_repo_root", lambda: tmp_path)
    get_settings.cache_clear()
    try:
        first = get_settings()
        second = get_settings()
        assert first is second
        assert first.repo_root == tmp_path
        assert first.course_model == "gemma4:e4b"

        (tmp_path / ".env").write_text("COURSE_MODEL=from-cached-dotenv\n", encoding="utf-8")
        get_settings.cache_clear()
        third = get_settings()
        assert third is not first
        assert third.course_model == "from-cached-dotenv"
    finally:
        get_settings.cache_clear()
