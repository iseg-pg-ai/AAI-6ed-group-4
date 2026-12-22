"""WP-J5 charts for performance, reliability, and token cost.

Ref: Docs/implementation_plan.md, section 6, WP-J5.
"""

from __future__ import annotations

# Matplotlib's stubs leave keyword arguments unknown; chart inputs remain strictly validated.
# pyright: reportUnknownMemberType=false
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path

import matplotlib

matplotlib.use("Agg", force=True)

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

from src.core.types import EpisodeTrace
from src.evaluation.plots_common import (
    RATE_AXIS_LIMITS,
    RATE_TICKS,
    TIER_ORDER,
    axes,
    clean_split_rows,
    compact_label,
    identity,
    identity_label,
    normalize_quantization,
    number,
    require_rows,
    save_figure,
    text,
)
from src.evaluation.stats import compute_pass_at_k, compute_pass_pow_k, ensure_single_backend

_CI_TOL = 1e-9
_CONDITION_RANK = {"baseline": 0, "agent_raw_history": 1, "agent_structured": 2, "agent_guarded": 3}
_HARNESS_RANK = {"python": 0, "langgraph": 1}


def _identity_sort_key(group_identity: tuple[str, ...]) -> tuple[int, int, tuple[str, ...]]:
    return (_CONDITION_RANK.get(group_identity[0], 99), _HARNESS_RANK.get(group_identity[1], 99), group_identity)


def _pareto_frontier(points: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    frontier: list[tuple[float, float]] = []
    best_y = -1.0
    for x, y in sorted(points, key=lambda p: (p[0], -p[1])):
        if y > best_y:
            frontier.append((x, y))
            best_y = y
    return frontier


def _provenance_subtitle(provenances: set[tuple[str, ...]]) -> str | None:
    if len(provenances) != 1:
        return None
    prov = next(iter(provenances))
    return f"model={prov[0]} | backend={prov[1]} | quantization={prov[2]}"


def plot_winrate_by_tier(
    metrics_rows: Sequence[Mapping[str, object]],
    output_dir: Path,
) -> tuple[Path, Path]:
    """Generate fig1_winrate_by_tier.png (300 DPI) and .svg with 95% CI error bars."""
    rows = clean_split_rows(metrics_rows, "Win-rate chart")
    require_rows(rows, ("condition", "harness_kind", "tier", "win_rate"), "Win-rate chart")
    identities = sorted({identity(row, include_tier=False) for row in rows}, key=_identity_sort_key)
    provenances = {group[-3:] for group in identities}
    single_prov = len(provenances) == 1
    tiers = sorted({text(row, "tier") for row in rows}, key=lambda tier: TIER_ORDER.get(tier, 99))
    indexed: dict[tuple[tuple[str, ...], str], Mapping[str, object]] = {}
    for row in rows:
        key = (identity(row, include_tier=False), text(row, "tier"))
        if key in indexed:
            raise ValueError(f"Win-rate chart has duplicate rows for {identity_label(key[0])}, tier={key[1]}.")
        indexed[key] = row

    use_wilson = all(
        number(row, "wilson_win_rate_ci_low", optional=True) is not None
        and number(row, "wilson_win_rate_ci_high", optional=True) is not None
        for row in rows
    )
    ci_label = "95% Wilson CI" if use_wilson else "95% task-clustered bootstrap CI"
    subtitle = _provenance_subtitle(provenances)
    title = f"Win rate by difficulty tier ({ci_label})" + (f"\n{subtitle}" if subtitle else "")
    figure, axis = axes(title)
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
            if use_wilson:
                low = number(row, "wilson_win_rate_ci_low")
                high = number(row, "wilson_win_rate_ci_high")
            else:
                low = number(row, "win_rate_cluster_ci_low")
                high = number(row, "win_rate_cluster_ci_high")
            if (
                rate is None
                or low is None
                or high is None
                or not 0.0 <= low <= high <= 1.0
                or not 0.0 <= rate <= 1.0
                or low > rate + _CI_TOL
                or high < rate - _CI_TOL
            ):
                raise ValueError(
                    f"Invalid win-rate confidence interval for {identity_label(group_identity)}, tier={tier}."
                )
            x_values.append(tier_index + (group_index - (len(identities) - 1) / 2) * width)
            rates.append(rate)
            lower_errors.append(max(0.0, rate - low))
            upper_errors.append(max(0.0, high - rate))
        if x_values:
            axis.errorbar(
                x_values,
                rates,
                yerr=(lower_errors, upper_errors),
                fmt="o",
                capsize=3,
                label=compact_label(group_identity, single_provenance=single_prov),
            )

    axis.set_xticks(range(len(tiers)), tiers)
    axis.set_xlabel("Difficulty tier")
    axis.set_ylabel("Win rate")
    axis.set_ylim(*RATE_AXIS_LIMITS)
    axis.set_yticks(RATE_TICKS)
    axis.legend(fontsize="small")
    return save_figure(figure, "fig1_winrate_by_tier", output_dir)


def plot_pass_k_decay(
    traces: Sequence[EpisodeTrace],
    output_dir: Path,
    *,
    allow_mixed_backends: bool = False,
) -> tuple[Path, Path]:
    """Generate fig2_pass_k_decay.png (300 DPI) and .svg comparing pass@k vs pass^k on clean games."""
    if not traces:
        raise ValueError("pass-k chart requires at least one episode trace.")
    if not allow_mixed_backends:
        ensure_single_backend(traces)
    clean_traces = [trace for trace in traces if trace.split == "clean"]
    if not clean_traces:
        raise ValueError("pass-k chart requires at least one clean-split episode trace.")

    grouped: dict[tuple[str, ...], dict[str, list[EpisodeTrace]]] = defaultdict(lambda: defaultdict(list))
    seen: set[tuple[tuple[str, ...], str, int]] = set()
    for trace in clean_traces:
        group_identity = (
            trace.condition,
            trace.harness_kind,
            trace.model,
            trace.backend_tag,
            normalize_quantization(trace.quantization),
        )
        key = (group_identity, trace.game_id, trace.trial_idx)
        if key in seen:
            raise ValueError(f"Duplicate trace for game_id={trace.game_id!r}, trial_idx={trace.trial_idx}.")
        seen.add(key)
        grouped[group_identity][trace.game_id].append(trace)

    provenances = {group[-3:] for group in grouped}
    single_prov = len(provenances) == 1
    subtitle = _provenance_subtitle(provenances)
    title = "Pass@k and pass^k reliability (clean split)" + (f"\n{subtitle}" if subtitle else "")
    figure, axis = axes(title)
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
        label = compact_label(group_identity, single_provenance=single_prov)
        axis.plot(ks, pass_at, marker="o", color=color, label=f"{label} pass@k")
        axis.plot(ks, pass_pow, marker="s", linestyle="--", color=color, label=f"{label} pass^k")

    axis.set_xlabel("k")
    axis.set_ylabel("Estimated success rate")
    axis.set_ylim(*RATE_AXIS_LIMITS)
    axis.set_yticks(RATE_TICKS)
    axis.set_xticks(range(1, max_k_global + 1))
    axis.legend(fontsize="x-small")
    return save_figure(figure, "fig2_pass_k_decay", output_dir)


def plot_cost_accuracy_frontier(
    metrics_rows: Sequence[Mapping[str, object]],
    output_dir: Path,
) -> tuple[Path, Path]:
    """Generate fig3_cost_accuracy_frontier.png (300 DPI) and .svg for tokens/wall-time vs accuracy."""
    rows = clean_split_rows(metrics_rows, "Cost chart")
    require_rows(
        rows,
        ("condition", "harness_kind", "mean_total_tokens", "mean_wall_seconds", "pass_pow_k", "win_rate"),
        "Cost chart",
    )
    provenances = {identity(row, include_tier=True)[-3:] for row in rows}
    single_prov = len(provenances) == 1
    subtitle = _provenance_subtitle(provenances)
    figure, (token_axis, time_axis) = plt.subplots(1, 2, figsize=(14.0, 6.2))
    suptitle = "Cost and accuracy frontier (clean split)" + (f" — {subtitle}" if subtitle else "")
    figure.suptitle(suptitle)
    for axis, title in ((token_axis, "Tokens per episode"), (time_axis, "Wall time per episode")):
        axis.set_title(title)
        axis.set_ylabel("Success rate")
        axis.set_ylim(*RATE_AXIS_LIMITS)
        axis.set_yticks(RATE_TICKS)
        axis.grid(True, alpha=0.25)

    palette = [plt.get_cmap("tab20")(i) for i in range(20)] + [plt.get_cmap("Set2")(i) for i in range(8)]
    token_pts: list[tuple[float, float]] = []
    time_pts: list[tuple[float, float]] = []
    for index, row in enumerate(rows):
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
        color = palette[index % len(palette)]
        label = compact_label(row_identity, single_provenance=single_prov)
        token_axis.scatter(tokens, pass_pow, marker="o", color=color, label=label)
        token_axis.scatter(tokens, win_rate, marker="^", color=color)
        time_axis.scatter(wall_seconds, pass_pow, marker="o", color=color)
        time_axis.scatter(wall_seconds, win_rate, marker="^", color=color)
        token_pts.append((tokens, win_rate))
        time_pts.append((wall_seconds, win_rate))

    for axis, pts in ((token_axis, token_pts), (time_axis, time_pts)):
        frontier = _pareto_frontier(pts)
        if len(frontier) >= 2:
            axis.plot([p[0] for p in frontier], [p[1] for p in frontier], linestyle=":", color="black", linewidth=1.2)

    token_axis.set_xlabel("Mean total tokens per episode")
    time_axis.set_xlabel("Mean wall seconds per episode")
    handles, labels = token_axis.get_legend_handles_labels()
    if handles:
        figure.legend(
            handles,
            labels,
            title="Condition / harness / tier",
            fontsize="x-small",
            loc="upper center",
            bbox_to_anchor=(0.5, -0.02),
            ncol=min(3, len(handles)),
        )
    time_axis.legend(
        handles=[
            Line2D([], [], marker="o", linestyle="None", color="black", label="pass^k"),
            Line2D([], [], marker="^", linestyle="None", color="black", label="Win rate"),
            Line2D([], [], linestyle=":", color="black", label="Pareto frontier"),
        ],
        loc="lower right",
        title="Metric",
    )
    return save_figure(figure, "fig3_cost_accuracy_frontier", output_dir)
