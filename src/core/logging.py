"""Centralized logging configuration for AAI Group 4.

Provides uniform console formatting, environment-driven log levels routed to sys.stderr,
and deferred initialization strictly inside CLI main() entry points.

Ref: Docs/implementation_plan.md, section 5, WP-00.
"""

from __future__ import annotations

import logging
import logging.config
import os
import sys
from typing import Any, TextIO

#: Default log format with timestamps, severity, module name, and message.
DEFAULT_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
DEFAULT_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

#: Valid Python logging level names accepted from configuration.
VALID_LOG_LEVELS: frozenset[str] = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


def get_log_level(env_var: str = "LOG_LEVEL", default: str = "INFO") -> str:
    """Resolve and validate the effective log level from an environment variable.

    Args:
        env_var: Environment variable name to read.
        default: Fallback log level if unset or invalid.

    Returns:
        Upper-case valid log level name.
    """
    normalized_default = default.strip().upper()
    fallback = normalized_default if normalized_default in VALID_LOG_LEVELS else "INFO"
    raw = os.getenv(env_var, fallback).strip().upper()
    return raw if raw in VALID_LOG_LEVELS else fallback


def setup_logging(
    level: str | None = None,
    stream: TextIO | None = None,
) -> None:
    """Configure application-wide console logging routed to stderr by default.

    Args:
        level: Explicit log level name (e.g., 'DEBUG', 'INFO'). When None or invalid,
            falls back to the LOG_LEVEL environment variable (default: 'INFO').
        stream: Output stream for the console handler. Defaults to sys.stderr.
    """
    normalized_level = level.strip().upper() if level is not None else ""
    effective_level = normalized_level if normalized_level in VALID_LOG_LEVELS else get_log_level()
    target_stream: TextIO = stream if stream is not None else sys.stderr

    config: dict[str, Any] = {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "standard": {
                "format": DEFAULT_LOG_FORMAT,
                "datefmt": DEFAULT_DATE_FORMAT,
            },
        },
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "stream": target_stream,
                "formatter": "standard",
            },
        },
        "loggers": {
            "src": {
                "handlers": ["console"],
                "level": effective_level,
                "propagate": False,
            },
        },
        "root": {
            "handlers": ["console"],
            "level": "WARNING",
        },
    }
    logging.config.dictConfig(config)
