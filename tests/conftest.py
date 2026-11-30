"""Shared offline pytest fixtures for AAI Group 4.

Every fixture here is strictly offline, deterministic, and isolated to tmp_path so unit tests
never mutate tracked repository directories or require network/GPU access.

Ref: Docs/implementation_plan.md, section 5, WP-00.
"""

from __future__ import annotations

from pathlib import Path

import pytest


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
