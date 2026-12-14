"""CLI and interactive environment setup for './run pull-model'.

Ref: Docs/implementation_plan.md, section 5, WP-02.
"""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from pydantic import ValidationError

from src.core.env_setup import build_llama_env_updates, format_repo_relative_path, upsert_dotenv
from src.core.hardware import HardwareProfile, format_bytes_gib, probe_hardware, recommend_quant
from src.core.logging import setup_logging
from src.core.model_artifacts import DEFAULT_QUANT, SUPPORTED_QUANT_CHOICES, build_hf_download_url
from src.core.model_downloader import ModelDownloadError, download_model, get_artifact_by_quant
from src.core.settings import Settings, get_settings

logger = logging.getLogger(__name__)


def build_arg_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser for './run pull-model'."""
    parser = argparse.ArgumentParser(
        prog="python -m src.core.pull_model_cli",
        description="Recommend and download pinned Gemma 4 E4B GGUF weights from Hugging Face.",
    )
    parser.add_argument(
        "--quant", default=DEFAULT_QUANT, choices=SUPPORTED_QUANT_CHOICES, help="Quantization or 'auto'."
    )
    parser.add_argument("--dest", type=Path, default=None, help="Override destination GGUF file path.")
    parser.add_argument(
        "--recommend",
        action="store_true",
        help="Probe hardware, print recommendation, and offer interactive environment setup.",
    )
    parser.add_argument("--yes", "-y", action="store_true", help="Proceed with setup without prompting.")
    parser.add_argument("--no-prompt", action="store_true", help="Print recommendation and exit without prompting.")
    parser.add_argument("--write-env", action="store_true", help="Update .env after downloading.")
    parser.add_argument("--verify", action="store_true", help="Verify SHA-256 even if the GGUF already exists.")
    parser.add_argument("--force", action="store_true", help="Re-download from scratch even if the file exists.")
    parser.add_argument(
        "--dry-run", action="store_true", help="Print resolved URL, destination, and .env updates without mutating."
    )
    return parser


def _confirm_setup(
    prompt: str,
    *,
    assume_yes: bool,
    no_prompt: bool,
    is_tty: bool,
    input_fn: Callable[[str], str],
) -> bool:
    """Resolve whether to execute automatic environment setup."""
    if assume_yes:
        return True
    if no_prompt or not is_tty:
        return False
    try:
        answer = input_fn(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("", file=sys.stderr)
        return False
    return answer in {"y", "yes"}


def _print_summary(
    *,
    profile: HardwareProfile | None,
    quant: str,
    size_bytes: int,
    url: str,
    dest: Path,
    env_updates: dict[str, str],
    llama_server_bin: str | None,
) -> None:
    """Print a clean machine- and human-readable summary to stdout."""
    if profile is not None:
        gpu_desc = profile.gpu_name or "none detected"
        print(
            f"hardware={profile.os_name} | ram={format_bytes_gib(profile.ram_bytes)} | "
            f"gpu={gpu_desc} | vram={format_bytes_gib(profile.vram_bytes)}"
        )
    print(f"llama_server={llama_server_bin or 'not found on PATH'}")
    print(f"quant={quant} ({format_bytes_gib(size_bytes)})")
    print(f"url={url}")
    print(f"dest={dest}")
    for key, value in env_updates.items():
        print(f"{key}={value}")


def main(
    argv: Sequence[str] | None = None,
    settings_override: Settings | None = None,
    *,
    input_fn: Callable[[str], str] = input,
    is_tty: bool | None = None,
) -> int:
    """CLI entry point wired to './run pull-model'."""
    setup_logging()
    args = build_arg_parser().parse_args(list(argv) if argv is not None else None)
    try:
        settings = settings_override or get_settings()
    except ValidationError as exc:
        logger.error("Invalid settings configuration: %s", exc)
        return 1
    setup_logging(level=settings.log_level)

    profile: HardwareProfile | None = None
    rec = None
    quant = str(args.quant)
    if args.recommend or quant == "auto":
        profile = probe_hardware()
        rec = recommend_quant(profile, ctx=settings.llama_ctx)
        quant = rec.quant
        logger.info("Hardware recommendation: %s (%s)", rec.quant, rec.reason)
        for warning in rec.warnings:
            logger.warning("%s", warning)

    dest: Path | None = None
    try:
        artifact = get_artifact_by_quant(quant)
        resolved_dest = (
            (settings.repo_root / args.dest).resolve()
            if args.dest
            else (settings.repo_root / "models" / artifact.filename).resolve()
        )
        dest = resolved_dest
        url = build_hf_download_url(artifact.filename)
        ngl = rec.recommended_ngl if rec is not None else settings.llama_ngl
        env_updates = build_llama_env_updates(
            artifact,
            ngl=ngl,
            course_model=settings.course_model,
            port=settings.llama_port,
            model_path_value=format_repo_relative_path(resolved_dest, settings.repo_root),
        )
        llama_server_bin = shutil.which("llama-server")

        if args.recommend or args.dry_run:
            _print_summary(
                profile=profile,
                quant=artifact.quant,
                size_bytes=artifact.size_bytes,
                url=url,
                dest=resolved_dest,
                env_updates=env_updates,
                llama_server_bin=llama_server_bin,
            )
            if args.dry_run:
                return 0
            tty = sys.stdin.isatty() if is_tty is None else is_tty
            if not _confirm_setup(
                "Would you like to automatically set up the environment? [y/N]: ",
                assume_yes=bool(args.yes),
                no_prompt=bool(args.no_prompt),
                is_tty=tty,
                input_fn=input_fn,
            ):
                return 0

        download_model(
            resolved_dest,
            url=url,
            expected_size=artifact.size_bytes,
            expected_sha256=artifact.sha256,
            force=bool(args.force),
            verify_existing=bool(args.verify),
        )
        if args.recommend or args.write_env:
            dotenv_path = settings.repo_root / ".env"
            upsert_dotenv(dotenv_path, env_updates)
            logger.info("Updated %s for local llama-server (%s).", dotenv_path, artifact.quant)
            if llama_server_bin is not None:
                logger.info("Setup complete. Start the server with './run serve'.")
            else:
                logger.warning(
                    "Setup complete, but 'llama-server' was not found on PATH. "
                    "Install llama.cpp or switch to Ollama / Google AI Studio."
                )
        elif dest != settings.llama_model_file_path:
            logger.info(
                "To use this quant with './run serve', set LLAMA_MODEL_PATH=%s and COURSE_QUANTIZATION=%s in .env.",
                env_updates["LLAMA_MODEL_PATH"],
                artifact.quant,
            )
        return 0
    except KeyboardInterrupt:
        logger.warning("Download interrupted; partial progress preserved in '%s.tmp'.", dest or "models/")
        return 130
    except (ModelDownloadError, ValueError, OSError) as exc:
        logger.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
