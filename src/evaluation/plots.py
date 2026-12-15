"""Public WP-J5 chart API and orchestration for all publication figures.

Ref: Docs/implementation_plan.md, section 6, WP-J5.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path

import matplotlib

matplotlib.use("Agg", force=True)

from src.core.types import EpisodeTrace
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


def plot_pass_k_decay(traces: Sequence[EpisodeTrace], output_dir: Path) -> tuple[Path, Path]:
    """Generate fig2_pass_k_decay.png (300 DPI) and .svg comparing pass@k vs pass^k."""
    return _plot_pass_k_decay(traces, output_dir)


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


def _condition_identity(row: Mapping[str, object]) -> tuple[str, ...]:
    return tuple(
        str(row.get(field, "n/a")) for field in ("condition", "harness_kind", "model", "backend_tag", "quantization")
    )


def _paired_deltas_by_condition(metrics_rows: Sequence[Mapping[str, object]]) -> dict[tuple[str, ...], float]:
    totals: dict[tuple[str, ...], tuple[float, int]] = {}
    for row in metrics_rows:
        identity = _condition_identity(row)
        if row.get("condition") == "baseline":
            totals[identity] = (0.0, 1)
            continue
        raw_delta = row.get("paired_win_rate_delta")
        if raw_delta is None:
            continue
        if isinstance(raw_delta, bool) or not isinstance(raw_delta, (int, float)) or not math.isfinite(raw_delta):
            raise ValueError(f"Invalid paired_win_rate_delta for condition {identity[0]!r}: {raw_delta!r}.")
        raw_weight = row.get("paired_games")
        weight = (
            raw_weight if isinstance(raw_weight, int) and not isinstance(raw_weight, bool) and raw_weight > 0 else 1
        )
        previous, count = totals.get(identity, (0.0, 0))
        totals[identity] = (previous + float(raw_delta) * weight, count + weight)
    return {identity: total / count for identity, (total, count) in totals.items() if count > 0}


def generate_all_figures(traces: Sequence[EpisodeTrace], output_dir: Path) -> list[Path]:
    """Generate all 4 PNG+SVG figure pairs using headless Agg backend and return created paths."""
    if not traces:
        raise ValueError("Figure generation requires at least one episode trace.")
    metrics = aggregate_condition_metrics(traces)
    security = aggregate_security_metrics(traces)
    deltas = _paired_deltas_by_condition(metrics)
    security_rows = [{**row, "paired_win_rate_delta": deltas.get(_condition_identity(row))} for row in security]
    output_paths: list[Path] = []
    for chart_paths in (
        plot_winrate_by_tier(metrics, output_dir),
        plot_pass_k_decay(traces, output_dir),
        plot_cost_accuracy_frontier(metrics, output_dir),
        plot_security_utility_tradeoff(security_rows, output_dir),
    ):
        output_paths.extend(chart_paths)
    return output_paths
