"""Offline unit tests for src/core/server_launcher.py ('./run serve').

Ref: Docs/implementation_plan.md, section 5, WP-02.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import src.core.server_launcher as launcher
from src.core.server_launcher import (
    ServerLauncherError,
    build_server_command,
    launch_server,
    main,
    resolve_model_path,
    resolve_server_binary,
)
from src.core.settings import Settings


def test_resolve_server_binary_and_model_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """resolve_server_binary validates PATH lookup and resolve_model_path resolves against repo_root."""
    with pytest.raises(ServerLauncherError):
        resolve_server_binary("   ")

    def _which_none(_name: str) -> None:
        return None

    def _which_bin(name: str) -> str:
        return f"/usr/local/bin/{name}"

    monkeypatch.setattr(launcher.shutil, "which", _which_none)
    with pytest.raises(ServerLauncherError):
        resolve_server_binary("llama-server")

    monkeypatch.setattr(launcher.shutil, "which", _which_bin)
    assert resolve_server_binary("llama-server") == "/usr/local/bin/llama-server"

    settings = Settings(repo_root=tmp_path)
    assert resolve_model_path(settings) == (tmp_path / "models" / "gemma-4-E4B-it-UD-Q8_K_XL.gguf").resolve()
    assert resolve_model_path(settings, Path("custom/model.gguf")) == (tmp_path / "custom" / "model.gguf").resolve()


def test_build_server_command_defaults_overrides_and_validation(tmp_path: Path) -> None:
    """build_server_command emits deterministic --jinja/--alias flags and validates bounds."""
    settings = Settings(repo_root=tmp_path, course_model="gemma4:e4b", llama_port=8080, llama_ngl=99, llama_ctx=8192)
    cmd = build_server_command(settings, binary_path="/opt/bin/llama-server")
    assert cmd == [
        "/opt/bin/llama-server",
        "-m",
        str((tmp_path / "models" / "gemma-4-E4B-it-UD-Q8_K_XL.gguf").resolve()),
        "--host",
        "127.0.0.1",
        "--port",
        "8080",
        "-ngl",
        "99",
        "-c",
        "8192",
        "-np",
        "1",
        "-fa",
        "on",
        "--alias",
        "gemma4:e4b",
        "--jinja",
    ]

    override_cmd = build_server_command(
        settings,
        binary_path="llama-server",
        host="0.0.0.0",
        port=9090,
        model_path=Path("weights/custom.gguf"),
        alias="custom-alias",
        ngl=0,
        ctx=4096,
        extra_args=("--threads", "8"),
    )
    assert override_cmd[-3:] == ["--jinja", "--threads", "8"]
    assert "--host" in override_cmd and "0.0.0.0" in override_cmd
    assert "--alias" in override_cmd and "custom-alias" in override_cmd

    invalid_cases: list[dict[str, Any]] = [
        {"binary_path": "   "},
        {"binary_path": "llama-server", "host": "  "},
        {"binary_path": "llama-server", "port": 0},
        {"binary_path": "llama-server", "port": 70000},
        {"binary_path": "llama-server", "ngl": -1},
        {"binary_path": "llama-server", "ctx": 256},
        {"binary_path": "llama-server", "alias": "  "},
    ]
    for kwargs in invalid_cases:
        with pytest.raises(ServerLauncherError):
            build_server_command(settings, **kwargs)


def test_launch_server_dry_run_live_interrupt_and_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """launch_server handles dry-run, missing GGUF, return codes, KeyboardInterrupt, and OSError."""
    model_file = tmp_path / "model.gguf"
    with pytest.raises(ServerLauncherError):
        launch_server((), model_path=model_file)

    assert launch_server(["llama-server", "--jinja"], model_path=model_file, dry_run=True) == 0

    with pytest.raises(ServerLauncherError):
        launch_server(["llama-server", "--jinja"], model_path=model_file, dry_run=False)

    model_file.write_bytes(b"GGUF")

    def _fake_run_ok(cmd: list[str], *, check: bool) -> SimpleNamespace:
        assert check is False
        assert cmd == ["llama-server", "--jinja"]
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", _fake_run_ok)
    assert launch_server(["llama-server", "--jinja"], model_path=model_file) == 0

    def _fake_run_interrupt(cmd: list[str], *, check: bool) -> SimpleNamespace:
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess, "run", _fake_run_interrupt)
    assert launch_server(["llama-server", "--jinja"], model_path=model_file) == 0

    def _fake_run_oserror(cmd: list[str], *, check: bool) -> SimpleNamespace:
        raise OSError("permission denied")

    monkeypatch.setattr(subprocess, "run", _fake_run_oserror)
    with pytest.raises(ServerLauncherError):
        launch_server(["llama-server", "--jinja"], model_path=model_file)


def test_server_launcher_main_cli_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """main() supports --dry-run stdout output, live launch, and clean exit=1 on errors."""

    def _which_none(_name: str) -> None:
        return None

    def _which_bin(name: str) -> str:
        return f"/usr/bin/{name}"

    def _run_ok(_cmd: list[str], check: bool = False) -> SimpleNamespace:
        assert check is False
        return SimpleNamespace(returncode=0)

    settings = Settings(repo_root=tmp_path)
    monkeypatch.setattr(launcher.shutil, "which", _which_none)

    assert main(["--dry-run", "--host", "0.0.0.0"], settings_override=settings) == 0
    stdout = capsys.readouterr().out
    assert "--jinja" in stdout
    assert "--host 0.0.0.0" in stdout
    assert "--alias gemma4:e4b" in stdout

    # Live run fails cleanly with exit code 1 when binary is missing
    assert main([], settings_override=settings) == 1

    # Live run succeeds when binary and GGUF exist
    model_file = settings.llama_model_file_path
    model_file.parent.mkdir(parents=True)
    model_file.write_bytes(b"GGUF")
    monkeypatch.setattr(launcher.shutil, "which", _which_bin)
    monkeypatch.setattr(subprocess, "run", _run_ok)
    assert main(["--port", "8090"], settings_override=settings) == 0

    # Invalid Settings (e.g. bad COURSE_BASE_URL) exits cleanly with 1
    monkeypatch.setenv("COURSE_BASE_URL", "ftp://bad-host")
    monkeypatch.setattr(launcher, "get_settings", lambda: Settings(repo_root=tmp_path))
    assert main(["--dry-run"]) == 1


def test_server_launcher_download_flag_behavior(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--download checks binary first, skips on --dry-run, rejects unknown filenames, and downloads known GGUFs."""
    settings = Settings(repo_root=tmp_path)
    download_calls: list[Path] = []

    def _fake_download(dest: Path, **_kwargs: object) -> bool:
        download_calls.append(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"GGUF")
        return True

    def _which_none(_name: str) -> None:
        return None

    def _which_bin(name: str) -> str:
        return f"/usr/bin/{name}"

    def _run_ok(_cmd: list[str], check: bool = False) -> SimpleNamespace:
        assert check is False
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(launcher, "download_model", _fake_download)

    # Missing binary fails fast BEFORE downloading
    monkeypatch.setattr(launcher.shutil, "which", _which_none)
    assert main(["--download"], settings_override=settings) == 1
    assert download_calls == []

    # --download --dry-run never downloads
    assert main(["--download", "--dry-run"], settings_override=settings) == 0
    assert download_calls == []

    # Binary present + unrecognized custom GGUF filename fails cleanly
    monkeypatch.setattr(launcher.shutil, "which", _which_bin)
    assert main(["--download", "--model", "models/custom.gguf"], settings_override=settings) == 1
    assert download_calls == []

    # Binary present + known default GGUF downloads then launches (even if a truncated stub exists)
    settings.llama_model_file_path.parent.mkdir(parents=True, exist_ok=True)
    settings.llama_model_file_path.write_bytes(b"BAD")
    monkeypatch.setattr(subprocess, "run", _run_ok)
    assert main(["--download"], settings_override=settings) == 0
    assert download_calls == [settings.llama_model_file_path]
