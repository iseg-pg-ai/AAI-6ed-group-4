"""Shared symlink-safe JSONL I/O, sandbox containment, and SHA-256 helpers.

Ref: Docs/implementation_plan.md, section 4, WP-05 / WP-08.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO


def _reject_sandbox_symlinks(target: Path, sandbox_root: Path) -> None:
    """Reject any symlink component strictly beneath sandbox_root."""
    rel = target.relative_to(sandbox_root)
    cursor = sandbox_root
    for part in rel.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"Symlink component rejected inside sandbox: {cursor}")


def check_unsandboxed_path(path: Path, *, label: str = "path") -> None:
    """Reject blank, symlink, parent-symlink, or directory targets without walking to '/'."""
    if not str(path).strip():
        raise ValueError(f"{label} must not be blank.")
    if path.is_symlink():
        raise ValueError(f"Symlink target rejected for {label}: {path}")
    if path.parent.is_symlink():
        raise ValueError(f"Symlink parent directory rejected for {label}: {path.parent}")
    if path.is_dir():
        raise ValueError(f"{label} must be a file, not a directory: {path}")


def resolve_sandboxed_jsonl_path(target_path: Path, sandbox_dir: Path | None, *, label: str = "path") -> Path:
    """Resolve target_path with pre-resolve symlink checks and optional sandbox containment."""
    if not str(target_path).strip():
        raise ValueError(f"{label} must not be blank.")
    if target_path.is_symlink():
        raise ValueError(f"Symlink target rejected for {label}: {target_path}")

    if sandbox_dir is None:
        check_unsandboxed_path(target_path, label=label)
        resolved = target_path.resolve(strict=False)
        if resolved.is_dir():
            raise ValueError(f"{label} must be a file, not a directory: {resolved}")
        return resolved

    sandbox_root = sandbox_dir.resolve(strict=False)
    if sandbox_root.exists() and not sandbox_root.is_dir():
        raise ValueError(f"sandbox_dir must be a directory: {sandbox_root}")

    anchored = target_path if target_path.is_absolute() else (sandbox_root / target_path)
    if anchored.is_symlink():
        raise ValueError(f"Symlink target rejected for {label}: {anchored}")

    # Check intermediate components strictly below sandbox_root for both relative and absolute paths.
    if anchored.is_relative_to(sandbox_root):
        _reject_sandbox_symlinks(anchored, sandbox_root)

    resolved = anchored.resolve(strict=False)
    if not resolved.is_relative_to(sandbox_root) or resolved == sandbox_root:
        raise ValueError(f"{label} escapes sandbox_dir {sandbox_root}: {resolved}")
    if resolved.is_dir():
        raise ValueError(f"{label} must be a file, not a directory: {resolved}")
    return resolved


def append_jsonl_line(
    target_path: Path,
    json_line: str,
    *,
    sandbox_root: Path | None = None,
    label: str = "jsonl_path",
) -> None:
    """Atomically append one LF-terminated JSONL line using O_NOFOLLOW and symlink guards."""
    if sandbox_root is not None:
        _reject_sandbox_symlinks(target_path, sandbox_root)
        resolved = target_path
    else:
        check_unsandboxed_path(target_path, label=label)
        resolved = target_path.resolve(strict=False)
        if resolved.is_dir():
            raise ValueError(f"{label} must be a file, not a directory: {resolved}")

    resolved.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(resolved, flags, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json_line + "\n")


@contextmanager
def open_nofollow_rb(path: Path, *, label: str = "path") -> Generator[BinaryIO, None, None]:
    """Open an existing regular file for binary reading with O_NOFOLLOW protection."""
    check_unsandboxed_path(path, label=label)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as handle:
        yield handle


def truncate_file_nofollow(path: Path, offset: int, *, label: str = "path") -> None:
    """Truncate a regular file to byte offset using O_NOFOLLOW."""
    check_unsandboxed_path(path, label=label)
    fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "r+b") as handle:
        handle.truncate(offset)


def ensure_unsandboxed_dir(path: Path, *, label: str = "dir") -> None:
    """Validate and create a directory without traversing a symlinked leaf or parent."""
    if not str(path).strip():
        raise ValueError(f"{label} must not be blank.")
    if path.is_symlink():
        raise ValueError(f"Symlink target rejected for {label}: {path}")
    if path.parent.is_symlink():
        raise ValueError(f"Symlink parent directory rejected for {label}: {path.parent}")
    if path.exists() and not path.is_dir():
        raise ValueError(f"{label} must be a directory, not a file: {path}")
    path.mkdir(parents=True, exist_ok=True)


def write_text_nofollow(path: Path, text: str, *, label: str = "path") -> None:
    """Atomically create/overwrite a UTF-8 LF text file using O_NOFOLLOW protection."""
    ensure_unsandboxed_dir(path.parent, label=f"{label}_dir")
    check_unsandboxed_path(path, label=label)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def sha256_file(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest using 64 KB streaming chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()
