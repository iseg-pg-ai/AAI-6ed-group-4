"""WP-J5 charts for performance, reliability, and token cost.

Ref: Docs/implementation_plan.md, section 6, WP-J5.
"""

from __future__ import annotations

# Matplotlib's stubs leave keyword arguments unknown; chart inputs remain strictly validated.
# pyright: reportUnknownMemberType=false
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path

import matplotlib

matplotlib.use("Agg", force=True)

import matplotlib.pyplot as plt
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.lines import Line2D

from src.core.types import EpisodeTrace
from src.evaluation.stats import compute_pass_at_k, compute_pass_pow_k

_TIER_ORDER = {"easy": 0, "medium": 1, "hard": 2}


def require_rows(rows: Sequence[Mapping[str, object]], required: Sequence[str], label: str) -> None:
    """Require non-empty rows containing the fields needed by a chart."""
    if not rows:
        raise ValueError(f"{label} requires at least one data row.")
    for index, row in enumerate(rows):
        missing = [key for key in required if key not in row]
        if missing:
            raise ValueError(f"{label} row {index} is missing required fields: {', '.join(missing)}.")


def number(row: Mapping[str, object], key: str, *, optional: bool = False) -> float | None:
    """Read a finite numeric value from a report row."""
    value = row.get(key)
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Expected finite numeric value for {key!r}; got {value!r}.")
    return float(value)


def text(row: Mapping[str, object], key: str) -> str:
    """Read a non-empty text value from a report row."""
    value = row.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"Expected non-empty text value for {key!r}; got {value!r}.")
    return value


def identity(row: Mapping[str, object], *, include_tier: bool) -> tuple[str, ...]:
    """Return a stable condition identity including serving provenance."""
    fields = ["condition", "harness_kind"]
    if include_tier:
        fields.append("tier")
    fields.extend(("model", "backend_tag", "quantization"))
    return tuple(str(row.get(field, "n/a")) for field in fields)


def identity_label(value: tuple[str, ...]) -> str:
    """Format a condition identity for a chart legend."""
    return " / ".join(value)


def save_figure(figure: Figure, name: str, output_dir: Path) -> tuple[Path, Path]:
    """Save a figure as 300-DPI PNG and vector SVG, then close it."""
    output_dir.mkdir(parents=True, exist_ok=True)
    png_path = output_dir / f"{name}.png"
    svg_path = output_dir / f"{name}.svg"
    try:
        figure.tight_layout()
        figure.savefig(png_path, dpi=300, format="png", bbox_inches="tight")
        figure.savefig(svg_path, format="svg", bbox_inches="tight")
    finally:
        plt.close(figure)
    return png_path, svg_path


def axes(title: str, *, figsize: tuple[float, float] = (10.0, 6.0)) -> tuple[Figure, Axes]:
    """Create a consistently styled chart canvas."""
    figure, axis = plt.subplots(figsize=figsize)
    axis.set_title(title)
    axis.grid(True, alpha=0.25)
    return figure, axis


def plot_winrate_by_tier(
    metrics_rows: Sequence[Mapping[str, object]],
    output_dir: Path,
) -> tuple[Path, Path]:
    """Generate fig1_winrate_by_tier.png (300 DPI) and .svg with 95% CI error bars."""
    require_rows(metrics_rows, ("condition", "harness_kind", "tier", "win_rate"), "Win-rate chart")
    identities = sorted({identity(row, include_tier=False) for row in metrics_rows})
    tiers = sorted({text(row, "tier") for row in metrics_rows}, key=lambda tier: _TIER_ORDER.get(tier, 99))
    indexed: dict[tuple[tuple[str, ...], str], Mapping[str, object]] = {}
    for row in metrics_rows:
        key = (identity(row, include_tier=False), text(row, "tier"))
        if key in indexed:
            raise ValueError(f"Win-rate chart has duplicate rows for {identity_label(key[0])}, tier={key[1]}.")
        indexed[key] = row

    figure, axis = axes("Win rate by difficulty tier")
    width = 0.8 / len(identities)
    for group_index, group_identity in enumerate(identities):
        x_values: list[float] = []
        rates: list[float] = []
        lower_errors: list[float] = []
        upper_errors: list[float] = []
        for tier_index, tier in enumerate(tiers):
            row = indexed.get((group_identity, tier))
            if row is None:
                continue
            rate = number(row, "win_rate")
            low = number(row, "wilson_win_rate_ci_low", optional=True)
            high = number(row, "wilson_win_rate_ci_high", optional=True)
            if low is None or high is None:
                low = number(row, "win_rate_cluster_ci_low")
                high = number(row, "win_rate_cluster_ci_high")
            if rate is None or low is None or high is None or not 0 <= low <= rate <= high <= 1:
                raise ValueError(
                    f"Invalid win-rate confidence interval for {identity_label(group_identity)}, tier={tier}."
                )
            x_values.append(tier_index + (group_index - (len(identities) - 1) / 2) * width)
            rates.append(rate)
            lower_errors.append(rate - low)
            upper_errors.append(high - rate)
        if x_values:
            axis.errorbar(
                x_values,
                rates,
                yerr=(lower_errors, upper_errors),
                fmt="o",
                capsize=3,
                label=identity_label(group_identity),
            )

    axis.set_xticks(range(len(tiers)), tiers)
    axis.set_xlabel("Difficulty tier")
    axis.set_ylabel("Win rate")
    axis.set_ylim(0, 1)
    axis.legend(fontsize="small")
    return save_figure(figure, "fig1_winrate_by_tier", output_dir)


def plot_pass_k_decay(traces: Sequence[EpisodeTrace], output_dir: Path) -> tuple[Path, Path]:
    """Generate fig2_pass_k_decay.png (300 DPI) and .svg comparing pass@k vs pass^k."""
    if not traces:
        raise ValueError("pass-k chart requires at least one episode trace.")
    grouped: dict[tuple[str, ...], dict[str, list[EpisodeTrace]]] = defaultdict(lambda: defaultdict(list))
    seen: set[tuple[tuple[str, ...], str, int]] = set()
    for trace in traces:
        group_identity = (
            trace.condition,
            trace.harness_kind,
            trace.model,
            trace.backend_tag,
            trace.quantization or "none",
        )
        key = (group_identity, trace.game_id, trace.trial_idx)
        if key in seen:
            raise ValueError(f"Duplicate trace for game_id={trace.game_id!r}, trial_idx={trace.trial_idx}.")
        seen.add(key)
        grouped[group_identity][trace.game_id].append(trace)

    figure, axis = axes("Pass@k and pass^k reliability")
    colors = plt.get_cmap("tab10")
    max_k_global = 1
    for group_index, (group_identity, games) in enumerate(sorted(grouped.items())):
        trials_by_game = [
            [trace.won for trace in sorted(game_traces, key=lambda trace: trace.trial_idx)]
            for game_traces in games.values()
        ]
        max_k = min(5, min(len(wins) for wins in trials_by_game))
        max_k_global = max(max_k_global, max_k)
        ks = list(range(1, max_k + 1))
        pass_at = [sum(compute_pass_at_k(wins, k) for wins in trials_by_game) / len(trials_by_game) for k in ks]
        pass_pow = [sum(compute_pass_pow_k(wins, k) for wins in trials_by_game) / len(trials_by_game) for k in ks]
        color = colors(group_index % 10)
        label = identity_label(group_identity)
        axis.plot(ks, pass_at, marker="o", color=color, label=f"{label} pass@k")
        axis.plot(ks, pass_pow, marker="s", linestyle="--", color=color, label=f"{label} pass^k")

    axis.set_xlabel("k")
    axis.set_ylabel("Estimated success rate")
    axis.set_ylim(0, 1)
    axis.set_xticks(range(1, max_k_global + 1))
    axis.legend(fontsize="x-small")
    return save_figure(figure, "fig2_pass_k_decay", output_dir)


def plot_cost_accuracy_frontier(
    metrics_rows: Sequence[Mapping[str, object]],
    output_dir: Path,
) -> tuple[Path, Path]:
    """Generate fig3_cost_accuracy_frontier.png (300 DPI) and .svg for tokens/wall-time vs accuracy."""
    require_rows(
        metrics_rows,
        ("condition", "harness_kind", "mean_total_tokens", "mean_wall_seconds", "pass_pow_k", "win_rate"),
        "Cost chart",
    )
    figure, (token_axis, time_axis) = plt.subplots(1, 2, figsize=(14.0, 6.0))
    figure.suptitle("Cost and accuracy frontier (matching colors identify conditions)")
    for axis, title in ((token_axis, "Tokens per episode"), (time_axis, "Wall time per episode")):
        axis.set_title(title)
        axis.set_ylabel("Success rate")
        axis.set_ylim(0, 1)
        axis.grid(True, alpha=0.25)
    colors = plt.get_cmap("tab20")
    for index, row in enumerate(metrics_rows):
        row_identity = identity(row, include_tier=True)
        tokens = number(row, "mean_total_tokens")
        wall_seconds = number(row, "mean_wall_seconds")
        pass_pow = number(row, "pass_pow_k")
        win_rate = number(row, "win_rate")
        if (
            tokens is None
            or tokens < 0
            or wall_seconds is None
            or wall_seconds < 0
            or pass_pow is None
            or win_rate is None
            or not 0 <= pass_pow <= 1
            or not 0 <= win_rate <= 1
        ):
            raise ValueError(f"Invalid cost or accuracy metric for {identity_label(row_identity)}.")
        color = colors(index % 20)
        token_axis.scatter(tokens, pass_pow, marker="o", color=color, label=identity_label(row_identity))
        token_axis.scatter(tokens, win_rate, marker="^", color=color)
        time_axis.scatter(wall_seconds, pass_pow, marker="o", color=color)
        time_axis.scatter(wall_seconds, win_rate, marker="^", color=color)

    token_axis.set_xlabel("Mean total tokens per episode")
    time_axis.set_xlabel("Mean wall seconds per episode")
    group_legend = token_axis.legend(title="Condition / harness / tier", fontsize="xx-small", loc="best")
    token_axis.add_artist(group_legend)
    time_axis.legend(
        handles=[
            Line2D([], [], marker="o", linestyle="None", color="black", label="pass^k"),
            Line2D([], [], marker="^", linestyle="None", color="black", label="Win rate"),
        ],
        loc="lower right",
        title="Metric",
    )
    return save_figure(figure, "fig3_cost_accuracy_frontier", output_dir)
