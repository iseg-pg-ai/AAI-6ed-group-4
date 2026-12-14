"""Offline unit tests for src.core.env_setup."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.core.env_setup import build_llama_env_updates, format_repo_relative_path, upsert_dotenv
from src.core.model_artifacts import KNOWN_GGUF_ARTIFACTS
from tests.conftest import try_symlink_or_skip


def test_build_llama_env_updates_and_repo_relative_path(tmp_path: Path) -> None:
    """build_llama_env_updates emits Profile 2 keys including COURSE_BACKEND_TAG and custom port."""
    art = KNOWN_GGUF_ARTIFACTS[0]
    inside = tmp_path / "models" / art.filename
    outside = Path("/opt/weights/custom.gguf")
    assert format_repo_relative_path(inside, tmp_path) == f"models/{art.filename}"
    assert format_repo_relative_path(outside, tmp_path) == "/opt/weights/custom.gguf"

    updates = build_llama_env_updates(art, ngl=99, port=8090)
    assert updates == {
        "COURSE_MODEL": "gemma4:e4b",
        "COURSE_BASE_URL": "http://127.0.0.1:8090/v1",
        "COURSE_API_KEY": "local",
        "COURSE_BACKEND_TAG": "llama.cpp",
        "COURSE_QUANTIZATION": "UD-Q8_K_XL",
        "LLAMA_MODEL_PATH": f"models/{art.filename}",
        "LLAMA_NGL": "99",
    }


def test_upsert_dotenv_creates_and_updates_preserving_comments_and_secrets(tmp_path: Path) -> None:
    """upsert_dotenv preserves comments/unrelated vars and comments out replaced non-default API keys."""
    dotenv = tmp_path / ".env"
    art = KNOWN_GGUF_ARTIFACTS[2]  # UD-Q4_K_XL
    updates = build_llama_env_updates(art, ngl=0)

    # Fresh creation
    keys = upsert_dotenv(dotenv, updates)
    assert "COURSE_BACKEND_TAG" in keys
    text = dotenv.read_text(encoding="utf-8")
    assert "COURSE_BACKEND_TAG=llama.cpp" in text
    assert f"LLAMA_MODEL_PATH=models/{art.filename}" in text

    # Existing .env with comments, unrelated var, duplicate key, and real Google API key
    dotenv.write_text(
        "# User config\n"
        "LOG_LEVEL=DEBUG\n"
        "export COURSE_MODEL=old-model\n"
        "COURSE_MODEL=gemini-2.5-flash\n"
        "COURSE_API_KEY=AIzaRealSecretKey123\n"
        "COURSE_BACKEND_TAG=google-ai-studio\n",
        encoding="utf-8",
    )
    upsert_dotenv(dotenv, updates)
    updated = dotenv.read_text(encoding="utf-8")
    assert "# User config" in updated
    assert "LOG_LEVEL=DEBUG" in updated
    assert "# [superseded by pull-model] export COURSE_MODEL=old-model" in updated
    assert "# [preserved by pull-model] COURSE_API_KEY=AIzaRealSecretKey123" in updated
    assert "\nCOURSE_API_KEY=local\n" in updated
    assert "\nCOURSE_BACKEND_TAG=llama.cpp\n" in updated
    assert not (tmp_path / ".env.bak").exists()


def test_upsert_dotenv_rejects_symlinks(tmp_path: Path) -> None:
    """upsert_dotenv refuses symlinked .env targets."""
    target = tmp_path / "real.env"
    target.write_text("LOG_LEVEL=INFO\n", encoding="utf-8")
    link = tmp_path / ".env"
    try_symlink_or_skip(target, link)
    with pytest.raises(ValueError, match="Symlink"):
        upsert_dotenv(link, {"COURSE_MODEL": "gemma4:e4b"})
