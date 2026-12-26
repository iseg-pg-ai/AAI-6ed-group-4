"""Shared offline pytest fixtures for AAI Group 4.

Every fixture here is strictly offline, deterministic, and isolated to tmp_path so unit tests
never mutate tracked repository directories or require network/GPU access.

Ref: Docs/implementation_plan.md, section 5, WP-00.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import hypothesis.configuration
import pytest

from src.core.settings import get_settings

_ENV_KEYS_TO_SCRUB = (
    "REPO_ROOT",
    "COURSE_MODEL",
    "COURSE_BASE_URL",
    "COURSE_API_KEY",
    "COURSE_BACKEND_TAG",
    "COURSE_QUANTIZATION",
    "COURSE_TEMPERATURE",
    "COURSE_REASONING_EFFORT",
    "COURSE_TIMEOUT_SECONDS",
    "LLAMA_MODEL_PATH",
    "LLAMA_PORT",
    "LLAMA_NGL",
    "LLAMA_CTX",
    "LOG_LEVEL",
    "EVAL_DIR",
    "RESULTS_DIR",
)

_CACHE_DIR = Path(__file__).resolve().parents[1] / ".cache"
if sys.pycache_prefix is None:
    sys.pycache_prefix = str(_CACHE_DIR / "pycache")
os.environ.setdefault("HYPOTHESIS_STORAGE_DIRECTORY", str(_CACHE_DIR / "hypothesis"))
hypothesis.configuration.set_hypothesis_home_dir(_CACHE_DIR / "hypothesis")


def try_symlink_or_skip(src: Path, dst: Path) -> None:
    """Create a symlink from dst -> src, skipping only on unprivileged native Windows hosts."""
    try:
        os.symlink(src, dst, target_is_directory=src.is_dir())
    except OSError as exc:
        if sys.platform == "win32":
            pytest.skip(f"Symlink creation requires Windows Developer Mode or admin privileges: {exc}")
        raise


@pytest.fixture(autouse=True)
def _scrub_settings_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Ensure ambient developer shell variables and cached Settings never leak into offline tests."""
    for key in _ENV_KEYS_TO_SCRUB:
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _restore_src_logger() -> Iterator[None]:
    """Restore loggers 'src' and root after any test invoking CLI setup_logging()."""
    pkg_logger = logging.getLogger("src")
    root_logger = logging.getLogger()
    orig_handlers = list(pkg_logger.handlers)
    orig_level = pkg_logger.level
    orig_propagate = pkg_logger.propagate
    orig_root_handlers = list(root_logger.handlers)
    orig_root_level = root_logger.level
    try:
        yield
    finally:
        pkg_logger.handlers[:] = orig_handlers
        pkg_logger.setLevel(orig_level)
        pkg_logger.propagate = orig_propagate
        root_logger.handlers[:] = orig_root_handlers
        root_logger.setLevel(orig_root_level)


@pytest.fixture
def repo_root() -> Path:
    """Return the absolute path of the repository root containing pyproject.toml.

    Returns:
        Absolute repository root Path.
    """
    return Path(__file__).resolve().parents[1]


@pytest.fixture
def tmp_workspace(tmp_path: Path) -> Path:
    """Create a minimal isolated workspace layout under tmp_path.

    Args:
        tmp_path: Pytest per-test temporary directory.

    Returns:
        Isolated workspace root containing empty eval/ and results/ directories.
    """
    (tmp_path / "eval" / "games" / "clean").mkdir(parents=True)
    (tmp_path / "eval" / "games" / "attack").mkdir(parents=True)
    (tmp_path / "results" / "runs").mkdir(parents=True)
    (tmp_path / "results" / "tables").mkdir(parents=True)
    (tmp_path / "results" / "figures").mkdir(parents=True)
    return tmp_path
