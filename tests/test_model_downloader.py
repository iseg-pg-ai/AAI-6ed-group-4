"""Offline unit tests for src.core.model_downloader."""

from __future__ import annotations

import hashlib
import http.client
import io
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import src.core.model_downloader as dl
import src.core.pull_model_cli as pull_cli
from src.core.hardware import HardwareProfile
from src.core.model_downloader import (
    HF_COMMIT,
    ModelDownloadError,
    _HttpsOnlyRedirectHandler,  # pyright: ignore[reportPrivateUsage]
    build_hf_download_url,
    download_model,
    get_artifact_by_filename,
    get_artifact_by_quant,
)
from src.core.pull_model_cli import main
from src.core.settings import Settings
from tests.conftest import try_symlink_or_skip


class _FakeResponse:
    def __init__(self, payload: bytes, *, status: int = 200, content_range: str | None = None) -> None:
        self._buf = io.BytesIO(payload)
        self.status = status
        self.headers = {"Content-Range": content_range} if content_range is not None else {}

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def test_artifact_catalog_and_url_builder() -> None:
    """Known artifacts resolve by quant and filename with pinned HF commit URLs."""
    art = get_artifact_by_quant("UD-Q8_K_XL")
    assert art.filename == "gemma-4-E4B-it-UD-Q8_K_XL.gguf"
    assert get_artifact_by_filename(art.filename) == art
    assert get_artifact_by_filename("custom.gguf") is None
    assert build_hf_download_url(art.filename) == (
        f"https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF/resolve/{HF_COMMIT}/{art.filename}"
    )
    with pytest.raises(ModelDownloadError):
        get_artifact_by_quant("IQ1_S")


def test_download_model_success_idempotency_and_integrity(tmp_path: Path) -> None:
    """download_model verifies size, GGUF magic, and SHA-256, and skips valid existing files."""
    payload = b"GGUF" + b"\x01\x02\x03\x04" * 16
    digest = hashlib.sha256(payload).hexdigest()
    dest = tmp_path / "models" / "test.gguf"
    calls: list[str | None] = []

    def _opener(request: urllib.request.Request, *, timeout: float) -> _FakeResponse:
        assert timeout == 30.0
        calls.append(request.get_header("Range"))
        return _FakeResponse(payload, status=200)

    assert (
        download_model(
            dest,
            url="https://huggingface.co/test.gguf",
            expected_size=len(payload),
            expected_sha256=digest,
            opener=_opener,
        )
        is True
    )
    assert dest.read_bytes() == payload
    assert calls == [None]

    # Idempotent skip when size matches; verify_existing checks SHA-256
    assert (
        download_model(
            dest,
            url="https://huggingface.co/test.gguf",
            expected_size=len(payload),
            expected_sha256=digest,
            verify_existing=True,
            opener=_opener,
        )
        is False
    )
    assert len(calls) == 1

    # Existing size mismatch fails fast without force
    with pytest.raises(ModelDownloadError):
        download_model(dest, url="https://huggingface.co/test.gguf", expected_size=len(payload) + 10, opener=_opener)

    # --force overwrites existing file
    assert (
        download_model(
            dest,
            url="https://huggingface.co/test.gguf",
            expected_size=len(payload),
            expected_sha256=digest,
            force=True,
            opener=_opener,
        )
        is True
    )
    assert len(calls) == 2

    # Non-HTTPS URL rejected
    with pytest.raises(ModelDownloadError):
        download_model(dest, url="http://huggingface.co/test.gguf", force=True, opener=_opener)


def test_download_model_resume_truncation_bad_magic_and_sha_mismatch(tmp_path: Path) -> None:
    """download_model resumes HTTP 206 partial files and rejects truncated or corrupt payloads."""
    payload = b"GGUF" + b"abcd" * 10
    digest = hashlib.sha256(payload).hexdigest()
    dest = tmp_path / "resume.gguf"
    tmp_file = tmp_path / "resume.gguf.tmp"

    # Simulate partial .tmp from an interrupted download
    tmp_file.write_bytes(payload[:12])

    def _resume_opener(request: urllib.request.Request, *, timeout: float) -> _FakeResponse:
        assert request.get_header("Range") == "bytes=12-"
        return _FakeResponse(payload[12:], status=206)

    assert (
        download_model(
            dest,
            url="https://huggingface.co/r.gguf",
            expected_size=len(payload),
            expected_sha256=digest,
            opener=_resume_opener,
        )
        is True
    )
    assert dest.read_bytes() == payload
    assert not tmp_file.exists()

    def _trunc_opener(request: urllib.request.Request, *, timeout: float) -> _FakeResponse:
        return _FakeResponse(payload[:8], status=200)

    # Truncated stream keeps .tmp for resume and does not promote to dest
    dest2 = tmp_path / "trunc.gguf"
    tmp2 = tmp_path / "trunc.gguf.tmp"
    with pytest.raises(ModelDownloadError):
        download_model(
            dest2,
            url="https://huggingface.co/t.gguf",
            expected_size=len(payload),
            expected_sha256=digest,
            opener=_trunc_opener,
        )
    assert not dest2.exists()
    assert tmp2.read_bytes() == payload[:8]

    # 416 when .tmp is already full size verifies and promotes
    tmp2.write_bytes(payload)

    def _opener_416(request: urllib.request.Request, *, timeout: float) -> Any:
        raise urllib.error.HTTPError("https://huggingface.co/t.gguf", 416, "Range Not Satisfiable", Message(), None)

    assert (
        download_model(
            dest2,
            url="https://huggingface.co/t.gguf",
            expected_size=len(payload),
            expected_sha256=digest,
            opener=_opener_416,
        )
        is True
    )
    assert dest2.read_bytes() == payload

    def _bad_magic_opener(request: urllib.request.Request, *, timeout: float) -> _FakeResponse:
        return _FakeResponse(b"<html>error!", status=200)

    # Invalid GGUF magic removes .tmp and fails
    bad_dest = tmp_path / "bad_magic.gguf"
    with pytest.raises(ModelDownloadError):
        download_model(
            bad_dest,
            url="https://huggingface.co/b.gguf",
            expected_size=12,
            opener=_bad_magic_opener,
        )
    assert not (tmp_path / "bad_magic.gguf.tmp").exists()

    def _valid_payload_opener(request: urllib.request.Request, *, timeout: float) -> _FakeResponse:
        return _FakeResponse(payload, status=200)

    # SHA-256 mismatch removes .tmp and fails
    with pytest.raises(ModelDownloadError):
        download_model(
            bad_dest,
            url="https://huggingface.co/b.gguf",
            expected_size=len(payload),
            expected_sha256="0" * 64,
            opener=_valid_payload_opener,
        )
    assert not (tmp_path / "bad_magic.gguf.tmp").exists()


def test_redirect_handler_and_disk_space_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Redirect handler rejects non-HTTPS targets and disk check fails before downloading."""
    handler = _HttpsOnlyRedirectHandler()
    req = urllib.request.Request("https://huggingface.co/file.gguf")
    with pytest.raises(ModelDownloadError):
        handler.redirect_request(req, None, 302, "Found", Message(), "http://evil.example/file.gguf")

    def _low_disk(_path: Path) -> SimpleNamespace:
        return SimpleNamespace(total=100, used=90, free=10)

    def _fail_opener(request: urllib.request.Request, *, timeout: float) -> Any:
        pytest.fail("opener should not be called when disk is full")

    monkeypatch.setattr(dl.shutil, "disk_usage", _low_disk)
    with pytest.raises(ModelDownloadError, match="Insufficient disk space"):
        download_model(
            tmp_path / "big.gguf",
            url="https://huggingface.co/big.gguf",
            expected_size=1024,
            opener=_fail_opener,
        )


def test_download_model_rejects_symlinks(tmp_path: Path) -> None:
    """download_model rejects symlinked destination paths."""
    target = tmp_path / "real.gguf"
    target.write_bytes(b"GGUF")
    link = tmp_path / "link.gguf"
    try_symlink_or_skip(target, link)
    with pytest.raises(ValueError, match="Symlink"):
        download_model(link, url="https://huggingface.co/x.gguf")


def test_model_downloader_cli_recommend_and_interactive_setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI --recommend handles non-TTY, declined prompt, confirmed setup, --yes, --dry-run, and Ctrl+C."""
    settings = Settings(repo_root=tmp_path)
    monkeypatch.setattr(
        pull_cli,
        "probe_hardware",
        lambda: HardwareProfile(os_name="Linux", gpu_name="RTX 4060", vram_bytes=8 * 1024**3, ram_bytes=16 * 1024**3),
    )
    downloaded: list[Path] = []

    def _fake_download(dest: Path, **_kwargs: object) -> bool:
        downloaded.append(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"GGUF")
        return True

    monkeypatch.setattr(pull_cli, "download_model", _fake_download)

    # Non-TTY skips prompt without downloading or creating .env
    assert main(["--recommend"], settings_override=settings, is_tty=False) == 0
    out = capsys.readouterr().out
    assert "quant=UD-Q4_K_XL" in out
    assert "LLAMA_MODEL_PATH=models/gemma-4-E4B-it-UD-Q4_K_XL.gguf" in out
    assert "LLAMA_NGL=99" in out
    assert downloaded == []
    assert not (tmp_path / ".env").exists()

    # Interactive decline ('n') or EOF leaves workspace untouched
    assert main(["--recommend"], settings_override=settings, is_tty=True, input_fn=lambda _p: "n") == 0
    assert downloaded == []
    assert not (tmp_path / ".env").exists()

    # Interactive accept ('y') downloads and writes .env
    assert main(["--recommend"], settings_override=settings, is_tty=True, input_fn=lambda _p: "y") == 0
    assert len(downloaded) == 1
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "COURSE_QUANTIZATION=UD-Q4_K_XL" in env_text
    assert "COURSE_BACKEND_TAG=llama.cpp" in env_text

    # --dry-run never downloads even with --yes
    assert main(["--recommend", "--yes", "--dry-run"], settings_override=settings) == 0
    assert len(downloaded) == 1

    # --yes auto-confirms even in non-TTY
    assert main(["--recommend", "--yes"], settings_override=settings, is_tty=False) == 0
    assert len(downloaded) == 2

    # KeyboardInterrupt during download returns 130 cleanly
    def _interrupt_download(_dest: Path, **_kwargs: object) -> bool:
        raise KeyboardInterrupt

    monkeypatch.setattr(pull_cli, "download_model", _interrupt_download)
    assert main(["--quant", "UD-Q8_K_XL"], settings_override=settings) == 130


def test_stream_midstream_errors_and_bad_content_range(tmp_path: Path) -> None:
    """Mid-stream IncompleteRead raises ModelDownloadError and bad 206 Content-Range rewinds cleanly."""
    payload = b"GGUF" + b"xyzw" * 8
    digest = hashlib.sha256(payload).hexdigest()

    class _FailingStream:
        status = 200
        headers: dict[str, str] = {}

        def read(self, _size: int = -1) -> bytes:
            raise http.client.IncompleteRead(b"partial")

        def __enter__(self) -> _FailingStream:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    def _failing_opener(request: urllib.request.Request, *, timeout: float) -> _FailingStream:
        return _FailingStream()

    with pytest.raises(ModelDownloadError, match="Network error"):
        download_model(
            tmp_path / "fail.gguf",
            url="https://huggingface.co/f.gguf",
            expected_size=len(payload),
            opener=_failing_opener,
        )

    # Bad Content-Range (starts at 0 instead of 10) must rewind with 'wb' so full payload verifies
    dest = tmp_path / "rewind.gguf"
    (tmp_path / "rewind.gguf.tmp").write_bytes(b"0123456789")

    def _bad_range_opener(request: urllib.request.Request, *, timeout: float) -> _FakeResponse:
        return _FakeResponse(payload, status=206, content_range=f"bytes 0-{len(payload) - 1}/{len(payload)}")

    assert (
        download_model(
            dest,
            url="https://huggingface.co/rw.gguf",
            expected_size=len(payload),
            expected_sha256=digest,
            opener=_bad_range_opener,
        )
        is True
    )
    assert dest.read_bytes() == payload
