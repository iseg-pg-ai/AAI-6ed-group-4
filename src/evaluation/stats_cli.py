"""Command-line entry point for WP-J4 statistical analysis.

Ref: Docs/implementation_plan.md, section 6, WP-J4.
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence
from pathlib import Path

from src.core.logging import setup_logging
from src.core.settings import Settings, get_settings
from src.evaluation.shard_store import load_episode_traces
from src.evaluation.stats import write_tables

logger = logging.getLogger(__name__)


def main(argv: Sequence[str] | None = None, settings_override: Settings | None = None) -> int:
    """Run './run analyze' over one or more JSONL shards."""
    setup_logging()
    parser = argparse.ArgumentParser(
        prog="python -m src.evaluation.stats",
        description="Aggregate evaluation traces and write report tables.",
        allow_abbrev=False,
    )
    parser.add_argument("--runs", nargs="+", type=Path, default=(), help="JSONL trace shard path(s).")
    parser.add_argument("--out", type=Path, default=None, help="Override results/tables/ output directory.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        settings = settings_override or get_settings()
        setup_logging(level=settings.log_level)
        run_paths = args.runs or sorted(settings.results_runs_dir.glob("*.jsonl"))
        if not run_paths:
            raise FileNotFoundError(f"No JSONL run files found in {settings.results_runs_dir}; pass --runs.")
        traces = [trace for run_path in run_paths for trace in load_episode_traces(run_path)]
        if not traces:
            raise ValueError("Selected JSONL run files contain no EpisodeTrace records.")
        output_dir = args.out or settings.results_tables_dir
        write_tables(traces, output_dir)
    except (OSError, ValueError) as exc:
        logger.error("Analysis failed: %s", exc)
        return 1

    print(f"episodes={len(traces)} output_dir={output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
