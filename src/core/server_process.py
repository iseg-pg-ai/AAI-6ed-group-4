"""Auto-detection and managed background lifecycle for local llama-server.

Ref: Docs/implementation_plan.md, section 5, WP-02 / pipeline.
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from types import TracebackType
from typing import Literal, Protocol, TextIO
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field

from src.core.io import check_unsandboxed_path, ensure_unsandboxed_dir
from src.core.model_downloader import build_hf_download_url, download_model, get_artifact_by_filename
from src.core.server_launcher import (
    DEFAULT_SERVER_BINARY,
    ServerLauncherError,
    build_server_command,
    resolve_model_path,
    resolve_server_binary,
)
from src.core.settings import Settings

logger = logging.getLogger(__name__)
EndpointStatus = Literal["ready", "loading", "unreachable"]


class ManagedProcess(Protocol):
    """Minimal process surface needed to monitor and terminate llama-server."""

    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...


class PopenFactory(Protocol):
    """Injectable subprocess factory for offline unit testing."""

    def __call__(
        self, argv: Sequence[str], *, stdout: TextIO, stderr: int, start_new_session: bool
    ) -> ManagedProcess: ...


ProbeFn = Callable[[Settings], EndpointStatus]


class ServerManagementConfig(BaseModel):
    """Configuration governing endpoint reuse and auto-launched llama-server."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    allow_autostart: bool = True
    binary: str = DEFAULT_SERVER_BINARY
    model_path: Path | None = None
    ngl: int | None = Field(default=None, ge=0)
    ctx: int | None = Field(default=None, ge=512)
    auto_download: bool = False
    startup_timeout_s: float = Field(default=180.0, gt=0.0)
    poll_interval_s: float = Field(default=0.5, gt=0.0)


class EndpointHandle(BaseModel):
    """Result describing how the pipeline connected to its LLM endpoint."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    reused: bool
    started: bool
    log_path: Path | None = None


def _is_local_host(hostname: str) -> bool:
    return hostname.strip().lower() in {"localhost", "127.0.0.1", "::1"}


def _llama_health_url(base_url: str) -> str:
    parsed = urlparse(base_url.rstrip("/"))
    path = parsed.path.rstrip("/")
    root_path = path[:-3] if path.endswith("/v1") else ""
    return f"{parsed.scheme}://{parsed.netloc}{root_path}/health"


def _http_probe(url: str, *, api_key: str | None = None, timeout_s: float = 2.0) -> tuple[int | None, bool]:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310
            return int(resp.status), True
    except urllib.error.HTTPError as exc:
        return int(exc.code), True
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, False


def probe_llm_endpoint(settings: Settings, *, timeout_s: float = 2.0) -> EndpointStatus:
    """Probe the configured COURSE_BASE_URL without logging secrets."""
    if settings.resolved_backend_tag == "llama.cpp":
        code, reachable = _http_probe(_llama_health_url(settings.course_base_url), timeout_s=timeout_s)
        if not reachable:
            return "unreachable"
        if code in {200, 503}:
            return "ready" if code == 200 else "loading"

    api_key = settings.course_api_key.get_secret_value().strip() or None
    code, reachable = _http_probe(
        f"{settings.course_base_url.rstrip('/')}/models", api_key=api_key, timeout_s=timeout_s
    )
    if not reachable:
        return "unreachable"
    if code in {401, 403}:
        raise ServerLauncherError(
            f"Endpoint {settings.base_url_host} rejected COURSE_API_KEY (HTTP {code}). Check your .env."
        )
    if code == 503:
        return "loading"
    return "ready" if code == 200 else "unreachable"


def default_popen(argv: Sequence[str], *, stdout: TextIO, stderr: int, start_new_session: bool) -> ManagedProcess:
    """Launch a subprocess with text output redirected to stdout."""
    return subprocess.Popen(list(argv), stdout=stdout, stderr=stderr, start_new_session=start_new_session, text=True)


def _read_log_tail(log_path: Path, max_lines: int = 15) -> str:
    if not log_path.is_file():
        return "(no server log written)"
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-max_lines:]) if lines else "(empty server log)"


class ManagedLlamaServer:
    """Context manager reusing any live endpoint or starting local llama-server on demand."""

    def __init__(
        self,
        settings: Settings,
        config: ServerManagementConfig | None = None,
        *,
        probe_fn: ProbeFn = probe_llm_endpoint,
        popen_fn: PopenFactory = default_popen,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._config = config or ServerManagementConfig()
        self._probe_fn = probe_fn
        self._popen_fn = popen_fn
        self._sleep_fn = sleep_fn
        self._clock = clock
        self._proc: ManagedProcess | None = None
        self._log_handle: TextIO | None = None

    def _wait_until_ready(self, *, log_path: Path | None = None) -> None:
        deadline = self._clock() + self._config.startup_timeout_s
        while self._clock() < deadline:
            if self._proc is not None and (rc := self._proc.poll()) is not None:
                tail = _read_log_tail(log_path) if log_path is not None else ""
                raise ServerLauncherError(f"llama-server exited early with code {rc}.\n{tail}".rstrip())
            if self._probe_fn(self._settings) == "ready":
                return
            self._sleep_fn(self._config.poll_interval_s)
        hint = f" Inspect {log_path}." if log_path is not None else ""
        raise ServerLauncherError(
            f"Timed out after {self._config.startup_timeout_s:.0f}s waiting for {self._settings.base_url_host}.{hint}"
        )

    def _cleanup(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            logger.info("Stopping auto-started llama-server...")
            proc.terminate()
            try:
                proc.wait(timeout=10.0)
            except subprocess.TimeoutExpired:
                logger.warning("llama-server did not exit within 10s; killing process.")
                proc.kill()
                proc.wait(timeout=5.0)
        handle, self._log_handle = self._log_handle, None
        if handle is not None:
            handle.close()

    def _prepare_model_path(self) -> Path:
        resolved_model = resolve_model_path(self._settings, self._config.model_path)
        if self._config.auto_download and not resolved_model.is_file():
            artifact = get_artifact_by_filename(resolved_model.name)
            if artifact is None:
                raise ServerLauncherError(
                    f"Cannot auto-download unrecognized GGUF filename '{resolved_model.name}'. "
                    "Run './run pull-model' first."
                )
            download_model(
                resolved_model,
                url=build_hf_download_url(artifact.filename),
                expected_size=artifact.size_bytes,
                expected_sha256=artifact.sha256,
            )
        if not resolved_model.is_file():
            raise ServerLauncherError(
                f"GGUF model file not found at '{resolved_model}'. Run './run pull-model' or pass --download / --model."
            )
        return resolved_model

    def __enter__(self) -> EndpointHandle:
        status = self._probe_fn(self._settings)
        if status == "ready":
            logger.info(
                "Reusing active endpoint at %s (%s)", self._settings.base_url_host, self._settings.resolved_backend_tag
            )
            return EndpointHandle(reused=True, started=False)
        if status == "loading":
            logger.info("Endpoint %s is loading model; waiting for readiness...", self._settings.base_url_host)
            self._wait_until_ready()
            return EndpointHandle(reused=True, started=False)

        backend = self._settings.resolved_backend_tag
        parsed = urlparse(self._settings.course_base_url)
        host = parsed.hostname or ""
        if backend != "llama.cpp" or not _is_local_host(host):
            if backend == "ollama":
                raise ServerLauncherError(
                    f"Ollama endpoint at {self._settings.base_url_host} is not reachable. "
                    "Start Ollama ('ollama serve') or switch .env to llama-server ('./run pull-model --recommend')."
                )
            raise ServerLauncherError(
                f"Configured endpoint {self._settings.base_url_host} (backend={backend}) is not reachable."
            )
        if not self._config.allow_autostart:
            raise ServerLauncherError(
                f"Local llama-server at {self._settings.base_url_host} is not running (--no-serve set). "
                "Start './run serve' in another terminal or omit --no-serve."
            )

        binary_path = resolve_server_binary(self._config.binary)
        self._prepare_model_path()
        bind_host = "127.0.0.1" if host.lower() in {"localhost", "127.0.0.1"} else host
        bind_port = parsed.port or self._settings.llama_port
        command = build_server_command(
            self._settings,
            binary_path=binary_path,
            host=bind_host,
            port=bind_port,
            model_path=self._config.model_path,
            ngl=self._config.ngl,
            ctx=self._config.ctx,
        )
        log_dir = self._settings.repo_root / ".cache" / "logs"
        ensure_unsandboxed_dir(log_dir, label="server_log_dir")
        log_path = log_dir / "llama-server.log"
        check_unsandboxed_path(log_path, label="server_log_path")

        try:
            fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
            self._log_handle = os.fdopen(fd, "w", encoding="utf-8", buffering=1)
            logger.info("Auto-starting llama-server on %s:%s (log=%s)...", bind_host, bind_port, log_path)
            self._proc = self._popen_fn(
                command, stdout=self._log_handle, stderr=subprocess.STDOUT, start_new_session=(os.name != "nt")
            )
            self._wait_until_ready(log_path=log_path)
        except BaseException:
            self._cleanup()
            raise
        return EndpointHandle(reused=False, started=True, log_path=log_path)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self._cleanup()
