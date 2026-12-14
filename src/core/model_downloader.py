"""Idempotent, resumable, SHA-256-verified GGUF downloader for local llama-server.

Ref: Docs/implementation_plan.md, section 5, WP-02.
"""

from __future__ import annotations

import http.client
import logging
import os
import shutil
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Final, Protocol
from urllib.parse import urlparse

from src.core.hardware import format_bytes_gib
from src.core.io import check_unsandboxed_path, sha256_file
from src.core.model_artifacts import (
    BY_QUANT,
    DEFAULT_QUANT,
    HF_COMMIT,
    HF_REPO_ID,
    KNOWN_GGUF_ARTIFACTS,
    SUPPORTED_QUANT_CHOICES,
    GGUFArtifact,
    build_hf_download_url,
    get_artifact_by_filename,
)

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S: Final[float] = 30.0
_CHUNK_BYTES: Final[int] = 1024 * 1024
_DISK_HEADROOM_BYTES: Final[int] = 64 * 1024 * 1024


class ModelDownloadError(RuntimeError):
    """Raised when downloading, resuming, or verifying a GGUF model fails."""


__all__ = [
    "DEFAULT_QUANT",
    "GGUFArtifact",
    "HF_COMMIT",
    "HF_REPO_ID",
    "KNOWN_GGUF_ARTIFACTS",
    "ModelDownloadError",
    "SUPPORTED_QUANT_CHOICES",
    "build_hf_download_url",
    "download_model",
    "get_artifact_by_filename",
    "get_artifact_by_quant",
]


class UrlOpener(Protocol):
    """Minimal callable protocol for opening HTTP/HTTPS requests (injectable in tests)."""

    def __call__(self, request: urllib.request.Request, *, timeout: float) -> Any: ...


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP redirects that downgrade away from HTTPS."""

    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> urllib.request.Request | None:
        if urlparse(newurl).scheme.lower() != "https":
            raise ModelDownloadError(f"Blocked non-HTTPS redirect target: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_opener(request: urllib.request.Request, *, timeout: float) -> Any:
    """Open an HTTPS request using an HTTPS-only redirect handler."""
    return urllib.request.build_opener(_HttpsOnlyRedirectHandler()).open(request, timeout=timeout)


def get_artifact_by_quant(quant: str) -> GGUFArtifact:
    """Look up a pinned GGUF artifact by quantization tag."""
    artifact = BY_QUANT.get(quant)
    if artifact is None:
        raise ModelDownloadError(f"Unknown quantization '{quant}'. Supported: {', '.join(BY_QUANT)}")
    return artifact


def _verify_gguf_file(path: Path, *, expected_size: int | None, expected_sha256: str | None) -> None:
    """Verify exact byte size (when known), GGUF magic header, and SHA-256."""
    actual_size = path.stat().st_size
    if expected_size is not None and actual_size != expected_size:
        raise ModelDownloadError(f"Size mismatch for {path}: expected {expected_size} bytes, got {actual_size} bytes.")
    with path.open("rb") as handle:
        magic = handle.read(4)
    if magic != b"GGUF":
        raise ModelDownloadError(f"Invalid GGUF header in {path}: expected b'GGUF', got {magic!r}.")
    if expected_sha256 is not None:
        actual_sha = sha256_file(path)
        if actual_sha.lower() != expected_sha256.lower():
            raise ModelDownloadError(f"SHA-256 mismatch for {path}: expected {expected_sha256}, got {actual_sha}.")


def _is_valid_range_response(response: Any, resume_offset: int) -> bool:
    """Return True only when HTTP 206 Content-Range matches resume_offset."""
    if resume_offset <= 0 or getattr(response, "status", 200) != 206:
        return False
    headers = getattr(response, "headers", None)
    if headers is None:
        return True
    content_range = headers.get("Content-Range")
    if content_range is None:
        return True
    return str(content_range).strip().lower().startswith(f"bytes {resume_offset}-")


def _stream_to_tmp(
    url: str, tmp_path: Path, *, resume_offset: int, expected_size: int | None, timeout: float, opener: UrlOpener
) -> None:
    """Download or resume HTTP Range stream into tmp_path."""
    headers = {"User-Agent": "aai-6ed-group-4/0.1"}
    if resume_offset > 0:
        headers["Range"] = f"bytes={resume_offset}-"
    try:
        response_cm = opener(urllib.request.Request(url, headers=headers), timeout=timeout)
        with response_cm as response:
            mode = "ab" if _is_valid_range_response(response, resume_offset) else "wb"
            written = resume_offset if mode == "ab" else 0
            next_log_pct = 10
            with tmp_path.open(mode) as handle:
                while chunk := response.read(_CHUNK_BYTES):
                    handle.write(chunk)
                    written += len(chunk)
                    if expected_size and expected_size > 0:
                        pct = int((written * 100) / expected_size)
                        while pct >= next_log_pct <= 100:
                            logger.info(
                                "Download progress: %d%% (%s / %s)",
                                next_log_pct,
                                format_bytes_gib(written),
                                format_bytes_gib(expected_size),
                            )
                            next_log_pct += 10
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and expected_size is not None and resume_offset == expected_size:
            return
        raise ModelDownloadError(f"HTTP {exc.code} downloading {url}: {exc.reason}") from exc
    except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
        raise ModelDownloadError(f"Network error downloading {url}: {exc}") from exc


def download_model(
    destination: Path,
    *,
    url: str,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
    force: bool = False,
    verify_existing: bool = False,
    timeout: float = DEFAULT_TIMEOUT_S,
    opener: UrlOpener = _default_opener,
) -> bool:
    """Idempotently download and verify a GGUF file into destination."""
    if urlparse(url).scheme.lower() != "https":
        raise ModelDownloadError(f"Only HTTPS download URLs are permitted, got: {url}")
    check_unsandboxed_path(destination, label="destination")
    if destination.is_file() and not force:
        if expected_size is not None and destination.stat().st_size != expected_size:
            raise ModelDownloadError(
                f"Existing model at {destination} has size {destination.stat().st_size} bytes "
                f"(expected {expected_size}). Re-run with --force to replace it."
            )
        if verify_existing:
            _verify_gguf_file(destination, expected_size=expected_size, expected_sha256=expected_sha256)
        logger.info("Model already present at %s; skipping download.", destination)
        return False

    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = destination.with_name(f"{destination.name}.tmp")
    check_unsandboxed_path(tmp_path, label="tmp_path")
    if force and tmp_path.exists():
        tmp_path.unlink()

    resume_offset = tmp_path.stat().st_size if tmp_path.is_file() else 0
    if expected_size is not None and resume_offset > expected_size:
        tmp_path.unlink()
        resume_offset = 0

    needed = (expected_size - resume_offset) if expected_size is not None else 0
    if needed > 0:
        free_bytes = shutil.disk_usage(destination.parent).free
        if free_bytes < needed + _DISK_HEADROOM_BYTES:
            raise ModelDownloadError(
                f"Insufficient disk space in {destination.parent}: "
                f"{format_bytes_gib(free_bytes)} free, need {format_bytes_gib(needed + _DISK_HEADROOM_BYTES)}."
            )

    if expected_size is None or resume_offset < expected_size:
        _stream_to_tmp(
            url, tmp_path, resume_offset=resume_offset, expected_size=expected_size, timeout=timeout, opener=opener
        )

    try:
        _verify_gguf_file(tmp_path, expected_size=expected_size, expected_sha256=expected_sha256)
    except ModelDownloadError:
        if expected_size is None or not tmp_path.exists() or tmp_path.stat().st_size >= expected_size:
            tmp_path.unlink(missing_ok=True)
        raise

    os.replace(tmp_path, destination)
    logger.info("Downloaded and verified model at %s", destination)
    return True
