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
def _restore_src_logger() -> Iterator[None]:
    """Restore logger 'src' handlers and level after any test invoking CLI setup_logging()."""
    pkg_logger = logging.getLogger("src")
    orig_handlers = list(pkg_logger.handlers)
    orig_level = pkg_logger.level
    orig_propagate = pkg_logger.propagate
    try:
        yield
    finally:
        pkg_logger.handlers[:] = orig_handlers
        pkg_logger.setLevel(orig_level)
        pkg_logger.propagate = orig_propagate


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
