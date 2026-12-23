"""Cross-platform foreground launcher for local llama.cpp (llama-server --jinja).

Ref: Docs/implementation_plan.md, section 5, WP-02.
"""

from __future__ import annotations

import argparse
import logging
import shlex
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from src.core.logging import setup_logging
from src.core.model_downloader import (
    ModelDownloadError,
    build_hf_download_url,
    download_model,
    get_artifact_by_filename,
)
from src.core.settings import Settings, get_settings

logger = logging.getLogger(__name__)

DEFAULT_SERVER_HOST: Final[str] = "127.0.0.1"
DEFAULT_SERVER_BINARY: Final[str] = "llama-server"


class ServerLauncherError(RuntimeError):
    """Raised when llama-server configuration, binary, or GGUF model checks fail."""


def resolve_server_binary(binary: str = DEFAULT_SERVER_BINARY) -> str:
    """Resolve the llama-server executable path via PATH or explicit file path."""
    cleaned = binary.strip()
    if not cleaned:
        raise ServerLauncherError("Server binary name or path must not be blank.")
    resolved = shutil.which(cleaned)
    if resolved is None:
        raise ServerLauncherError(
            f"Could not locate '{cleaned}' on PATH. Install llama.cpp or pass --binary /path/to/llama-server."
        )
    return resolved


def resolve_model_path(settings: Settings, model_path: Path | None = None) -> Path:
    """Resolve the GGUF model path against Settings.repo_root."""
    if model_path is None:
        return settings.llama_model_file_path
    return (settings.repo_root / model_path).resolve()


def build_server_command(
    settings: Settings,
    *,
    binary_path: str,
    host: str = DEFAULT_SERVER_HOST,
    port: int | None = None,
    model_path: Path | None = None,
    alias: str | None = None,
    ngl: int | None = None,
    ctx: int | None = None,
    extra_args: Sequence[str] = (),
) -> list[str]:
    """Build the exact argv list for invoking llama-server with --jinja."""
    cleaned_binary = binary_path.strip()
    if not cleaned_binary:
        raise ServerLauncherError("Server binary path must not be blank.")

    cleaned_host = host.strip()
    if not cleaned_host:
        raise ServerLauncherError("Server host must not be blank.")

    effective_port = settings.llama_port if port is None else port
    if not (1 <= effective_port <= 65535):
        raise ServerLauncherError(f"Server port must be between 1 and 65535, got {effective_port}.")

    effective_ngl = settings.llama_ngl if ngl is None else ngl
    if effective_ngl < 0:
        raise ServerLauncherError(f"GPU layers (-ngl) must be >= 0, got {effective_ngl}.")

    effective_ctx = settings.llama_ctx if ctx is None else ctx
    if effective_ctx < 512:
        raise ServerLauncherError(f"Context size (-c) must be >= 512, got {effective_ctx}.")

    effective_alias = (settings.course_model if alias is None else alias).strip()
    if not effective_alias:
        raise ServerLauncherError("Model alias (--alias) must not be blank.")

    effective_model = resolve_model_path(settings, model_path)
    return [
        cleaned_binary,
        "-m",
        str(effective_model),
        "--host",
        cleaned_host,
        "--port",
        str(effective_port),
        "-ngl",
        str(effective_ngl),
        "-c",
        str(effective_ctx),
        "-np",
        "1",
        "-fa",
        "on",
        "--alias",
        effective_alias,
        "--jinja",
        *extra_args,
    ]


def launch_server(
    command: Sequence[str],
    *,
    model_path: Path,
    dry_run: bool = False,
) -> int:
    """Execute llama-server in the foreground or validate dry-run mode."""
    argv = list(command)
    if not argv:
        raise ServerLauncherError("Cannot launch llama-server with an empty command.")

    if dry_run:
        if not model_path.is_file():
            logger.warning("Dry-run notice: GGUF model file does not exist yet at %s", model_path)
        return 0

    if not model_path.is_file():
        raise ServerLauncherError(
            f"GGUF model file not found at '{model_path}'. "
            "Run './run pull-model' to download it, or set LLAMA_MODEL_PATH / --model."
        )

    try:
        completed = subprocess.run(argv, check=False)
    except KeyboardInterrupt:
        logger.info("Received keyboard interrupt; stopping llama-server.")
        return 0
    except OSError as exc:
        raise ServerLauncherError(f"Failed to launch llama-server: {exc}") from exc
    return completed.returncode


def build_arg_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser for './run serve'."""
    parser = argparse.ArgumentParser(
        prog="python -m src.core.server_launcher",
        description="Launch local llama-server with --jinja and OpenAI-compatible model aliasing.",
    )
    parser.add_argument("--binary", default=DEFAULT_SERVER_BINARY, help="Path or name of llama-server executable.")
    parser.add_argument("--model", type=Path, default=None, help="Override LLAMA_MODEL_PATH to GGUF weights.")
    parser.add_argument("--host", default=DEFAULT_SERVER_HOST, help="Bind host address (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=None, help="Override LLAMA_PORT (default from Settings).")
    parser.add_argument("--ngl", type=int, default=None, help="Override LLAMA_NGL GPU layers (default from Settings).")
    parser.add_argument("--ctx", type=int, default=None, help="Override LLAMA_CTX context window.")
    parser.add_argument("--alias", default=None, help="OpenAI API model alias (default: COURSE_MODEL).")
    parser.add_argument(
        "--download",
        action="store_true",
        help="Download missing known GGUF weights from Hugging Face before launching.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print the resolved command and exit without running.")
    return parser


def main(
    argv: Sequence[str] | None = None,
    settings_override: Settings | None = None,
) -> int:
    """CLI entry point wired to './run serve'."""
    setup_logging()
    args = build_arg_parser().parse_args(list(argv) if argv is not None else None)

    try:
        settings = settings_override or get_settings()
    except ValidationError as exc:
        logger.error("Invalid settings configuration: %s", exc)
        return 1

    setup_logging(level=settings.log_level)

    try:
        resolved_model = resolve_model_path(settings, args.model)
        binary_arg = str(args.binary)
        host_arg = str(args.host)
        if args.dry_run:
            resolved_bin = shutil.which(binary_arg)
            if resolved_bin is None:
                logger.warning("Dry-run notice: '%s' was not found on PATH.", binary_arg)
                binary_path = binary_arg
            else:
                binary_path = resolved_bin
        else:
            binary_path = resolve_server_binary(binary_arg)

        command = build_server_command(
            settings,
            binary_path=binary_path,
            host=host_arg,
            port=args.port,
            model_path=args.model,
            alias=args.alias,
            ngl=args.ngl,
            ctx=args.ctx,
        )
        if args.dry_run:
            print(shlex.join(command))
            return launch_server(command, model_path=resolved_model, dry_run=True)

        if args.download:
            artifact = get_artifact_by_filename(resolved_model.name)
            if artifact is not None:
                download_model(
                    resolved_model,
                    url=build_hf_download_url(artifact.filename),
                    expected_size=artifact.size_bytes,
                    expected_sha256=artifact.sha256,
                )
            elif not resolved_model.is_file():
                raise ServerLauncherError(
                    f"Cannot auto-download unrecognized GGUF filename '{resolved_model.name}'. "
                    "Use './run pull-model' for known Gemma 4 E4B quants or download custom weights manually."
                )

        logger.info(
            "Starting llama-server on %s:%s (model=%s)",
            host_arg,
            args.port or settings.llama_port,
            resolved_model,
        )
        return launch_server(command, model_path=resolved_model, dry_run=False)
    except (ServerLauncherError, ModelDownloadError) as exc:
        logger.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
