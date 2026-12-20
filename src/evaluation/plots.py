"""Public WP-J5 chart API and orchestration for all publication figures.

Ref: Docs/implementation_plan.md, section 6, WP-J5.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import matplotlib

matplotlib.use("Agg", force=True)

from src.core.types import EpisodeTrace
from src.evaluation.plots_common import identity, number
from src.evaluation.plots_metrics import (
    plot_cost_accuracy_frontier as _plot_cost_accuracy_frontier,
)
from src.evaluation.plots_metrics import (
    plot_pass_k_decay as _plot_pass_k_decay,
)
from src.evaluation.plots_metrics import (
    plot_winrate_by_tier as _plot_winrate_by_tier,
)
from src.evaluation.plots_security import plot_security_utility_tradeoff as _plot_security_utility_tradeoff
from src.evaluation.stats import aggregate_condition_metrics, aggregate_security_metrics


def plot_winrate_by_tier(
    metrics_rows: Sequence[Mapping[str, object]],
    output_dir: Path,
) -> tuple[Path, Path]:
    """Generate fig1_winrate_by_tier.png (300 DPI) and .svg with 95% CI error bars."""
    return _plot_winrate_by_tier(metrics_rows, output_dir)


def plot_pass_k_decay(
    traces: Sequence[EpisodeTrace],
    output_dir: Path,
    *,
    allow_mixed_backends: bool = False,
) -> tuple[Path, Path]:
    """Generate fig2_pass_k_decay.png (300 DPI) and .svg comparing pass@k vs pass^k."""
    return _plot_pass_k_decay(traces, output_dir, allow_mixed_backends=allow_mixed_backends)


def plot_cost_accuracy_frontier(
    metrics_rows: Sequence[Mapping[str, object]],
    output_dir: Path,
) -> tuple[Path, Path]:
    """Generate fig3_cost_accuracy_frontier.png (300 DPI) and .svg (tokens vs pass^k / win rate)."""
    return _plot_cost_accuracy_frontier(metrics_rows, output_dir)


def plot_security_utility_tradeoff(
    security_rows: Sequence[Mapping[str, object]],
    output_dir: Path,
) -> tuple[Path, Path]:
    """Generate fig4_security_utility_tradeoff.png (300 DPI) and .svg (ASR vs benign false-positive & win-rate delta)."""
    return _plot_security_utility_tradeoff(security_rows, output_dir)


def _paired_deltas_by_condition(metrics_rows: Sequence[Mapping[str, object]]) -> dict[tuple[str, ...], float]:
    totals: dict[tuple[str, ...], tuple[float, int]] = {}
    for row in metrics_rows:
        if row.get("split", "clean") != "clean":
            continue
        row_identity = identity(row, include_tier=False)
        if row.get("condition") == "baseline":
            totals[row_identity] = (0.0, 1)
            continue
        delta = number(row, "paired_win_rate_delta", optional=True)
        if delta is None:
            continue
        raw_weight = number(row, "paired_games", optional=True)
        weight = int(raw_weight) if raw_weight is not None and raw_weight > 0 else 1
        previous, count = totals.get(row_identity, (0.0, 0))
        totals[row_identity] = (previous + delta * weight, count + weight)
    return {row_identity: total / count for row_identity, (total, count) in totals.items() if count > 0}


def generate_all_figures(traces: Sequence[EpisodeTrace], output_dir: Path) -> list[Path]:
    """Generate all 4 PNG+SVG figure pairs using headless Agg backend and return created paths."""
    if not traces:
        raise ValueError("Figure generation requires at least one episode trace.")
    metrics = aggregate_condition_metrics(traces)
    security = aggregate_security_metrics(traces)
    deltas = _paired_deltas_by_condition(metrics)
    security_rows = [
        {**row, "paired_win_rate_delta": deltas.get(identity(row, include_tier=False))} for row in security
    ]
    output_paths: list[Path] = []
    for chart_paths in (
        plot_winrate_by_tier(metrics, output_dir),
        plot_pass_k_decay(traces, output_dir),
        plot_cost_accuracy_frontier(metrics, output_dir),
        plot_security_utility_tradeoff(security_rows, output_dir),
    ):
        output_paths.extend(chart_paths)
    return output_paths
