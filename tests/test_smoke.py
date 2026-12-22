"""Green-start smoke tests proving environment, imports, logging, and repository layout.

A failure on day 0 is unambiguously an environment setup issue; a failure on later work
packages is unambiguously a code regression. Keep this module fast, offline, and deterministic.

Ref: Docs/implementation_plan.md, section 5, WP-00.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import io
import logging
import sys
from pathlib import Path

import numpy as np
import openai
import pydantic
import pydantic_settings
import pytest
from hypothesis import strategies as st

import src
from src.core.logging import VALID_LOG_LEVELS, get_log_level, setup_logging


def test_package_is_importable_and_attaches_null_handler() -> None:
    """The src package is importable without installation and attaches a NullHandler."""
    assert src.__version__ == "0.1.0", f"expected version 0.1.0, got {src.__version__!r}"
    pkg_logger = logging.getLogger("src")
    has_null_handler = any(isinstance(handler, logging.NullHandler) for handler in pkg_logger.handlers)
    assert has_null_handler, "expected logging.NullHandler attached to logger 'src'"


def test_repository_layout_exists(repo_root: Path) -> None:
    """All WP-00 scaffolding and documentation files exist at expected paths."""
    expected_files = [
        "pyproject.toml",
        ".python-version",
        ".gitignore",
        ".gitattributes",
        ".env.example",
        ".pre-commit-config.yaml",
        ".github/workflows/ci.yml",
        ".dockerignore",
        "Dockerfile",
        "docker-compose.yml",
        ".devcontainer/devcontainer.json",
        "run",
        "run.bat",
        "AGENTS.md",
        "README.md",
        "models/.gitkeep",
        "Docs/implementation_plan.md",
        "src/__init__.py",
        "src/core/__init__.py",
        "src/core/logging.py",
    ]
    for relative_path in expected_files:
        full_path = repo_root / relative_path
        assert full_path.is_file(), f"missing expected WP-00 file: {relative_path}"


def test_get_log_level_resolves_valid_and_invalid_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """get_log_level normalizes valid levels and falls back safely on invalid values."""
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    assert get_log_level() == "INFO"

    monkeypatch.setenv("LOG_LEVEL", "  debug  ")
    assert get_log_level() == "DEBUG"

    monkeypatch.setenv("LOG_LEVEL", "NOT_A_REAL_LEVEL")
    assert get_log_level(default="WARNING") == "WARNING"

    monkeypatch.setenv("LOG_LEVEL", "BAD")
    assert get_log_level(default="ALSO_BAD") == "INFO"
    assert {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"} == VALID_LOG_LEVELS


def test_setup_logging_routes_formatted_output_to_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    """setup_logging formats records onto the supplied stream and respects level fallbacks."""
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    buffer = io.StringIO()

    setup_logging(level="DEBUG", stream=buffer)
    logger = logging.getLogger("src.test_smoke")
    logger.debug("smoke debug payload")

    output = buffer.getvalue()
    assert "[DEBUG] src.test_smoke: smoke debug payload" in output, f"unexpected log output: {output!r}"

    fallback_buffer = io.StringIO()
    setup_logging(level="INVALID_LEVEL", stream=fallback_buffer)
    logger.debug("fallback env level payload")
    assert "fallback env level payload" in fallback_buffer.getvalue()


def test_core_offline_dependencies_are_importable() -> None:
    """Core typed runtime and test dependencies resolve cleanly in the locked environment."""
    from langgraph.graph import StateGraph  # pyright: ignore[reportMissingTypeStubs]

    assert pydantic.__version__
    assert pydantic_settings.__version__
    assert openai.__version__
    assert importlib.metadata.version("langgraph")
    assert StateGraph is not None
    assert importlib.util.find_spec("langchain_openai") is None
    assert importlib.metadata.version("hypothesis")
    assert st.integers(min_value=0, max_value=10) is not None
    assert np.zeros((2, 2), dtype=np.float64).shape == (2, 2)


def test_tmp_workspace_fixture_creates_isolated_dirs(tmp_workspace: Path) -> None:
    """The tmp_workspace fixture provisions clean isolated eval/ and results/ directories."""
    assert (tmp_workspace / "eval" / "games" / "clean").is_dir()
    assert (tmp_workspace / "eval" / "games" / "attack").is_dir()
    assert (tmp_workspace / "results" / "runs").is_dir()


def test_all_source_modules_respect_300_line_ceiling(repo_root: Path) -> None:
    """Every Python module under src/ remains <= 300 lines per AGENTS.md."""
    src_files = sorted((repo_root / "src").rglob("*.py"))
    assert src_files, "expected Python modules under src/"
    for path in src_files:
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        rel = path.relative_to(repo_root)
        assert line_count <= 300, f"{rel} exceeded 300-line ceiling ({line_count} lines)"


@pytest.mark.slow
@pytest.mark.skipif(sys.platform == "win32", reason="TextWorld requires Linux, macOS, WSL2, or Docker")
def test_textworld_runtime_is_importable() -> None:
    """Opt-in live check confirming Microsoft TextWorld imports on this Linux/macOS host."""
    import textworld  # pyright: ignore[reportMissingImports, reportMissingTypeStubs]

    assert hasattr(textworld, "start"), "expected textworld.start entry point"
    assert hasattr(textworld, "EnvInfos"), "expected textworld.EnvInfos class"
