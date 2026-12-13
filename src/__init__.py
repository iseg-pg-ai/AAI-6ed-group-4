"""Autonomous TextWorld interactive-fiction agent evaluated as a QA playtester under adversarial game content.

Ref: Docs/implementation_plan.md, section 5, WP-00.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

if sys.pycache_prefix is None:
    sys.pycache_prefix = str(Path(__file__).resolve().parents[1] / ".cache" / "pycache")

__version__ = "0.1.0"

# Attach NullHandler to the top-level package logger to prevent unconfigured log warnings
# when library modules are imported in tests or external scripts.
logging.getLogger("src").addHandler(logging.NullHandler())
