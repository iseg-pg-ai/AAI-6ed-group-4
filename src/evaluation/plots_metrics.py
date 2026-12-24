"""WP-J5 capability and reliability charts (fig1 and fig2).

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
from matplotlib.axes import Axes

from src.core.types import EpisodeTrace
from src.evaluation.plots_common import (
    CONDITION_COLORS,
    CONDITION_MARKERS,
    RATE_AXIS_LIMITS,
    RATE_TICKS,
    TIER_ORDER,
    axes,
    clean_split_rows,
    compact_label,
    identity,
    identity_label,
    identity_sort_key,
    normalize_quantization,
    number,
    provenance_subtitle,
    require_rows,
    save_figure,
    text,
)
from src.evaluation.stats import compute_pass_at_k, compute_pass_pow_k, ensure_single_backend

_CI_TOL = 1e-9


def _place_end_labels(axis: Axes, x_end: float, items: Sequence[tuple[float, object, str]]) -> None:
    if not items:
        return
    ordered = sorted(items, key=lambda item: -item[0])
    placed_y: list[float] = []
    min_gap = 0.045
    for y_val, color, label in ordered:
        y_pos = min(1.03, y_val)
        if placed_y and placed_y[-1] - y_pos < min_gap:
            y_pos = max(0.02, placed_y[-1] - min_gap)
        placed_y.append(y_pos)
        axis.text(x_end + 0.05, y_pos, label, va="center", ha="left", fontsize=8.0, fontweight="bold", color=color)  # pyright: ignore[reportArgumentType]


def plot_winrate_by_tier(
    metrics_rows: Sequence[Mapping[str, object]],
    output_dir: Path,
) -> tuple[Path, Path]:
    """Generate fig1_winrate_by_tier.png (300 DPI) and .svg with 95% CI error bars."""
    rows = clean_split_rows(metrics_rows, "Win-rate chart")
    require_rows(rows, ("condition", "harness_kind", "tier", "win_rate"), "Win-rate chart")
    identities = sorted({identity(row, include_tier=False) for row in rows}, key=identity_sort_key)
    unique_conds = len({group[0] for group in identities}) == len(identities)
    single_harness = len({group[1] for group in identities}) == 1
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
    subtitle = provenance_subtitle(provenances)
    title = f"Win rate by difficulty tier (clean split; {ci_label})" + (f"\n{subtitle}" if subtitle else "")
    figure, axis = axes(title)
    for ti in range(len(tiers)):
        if ti % 2 == 1:
            axis.axvspan(ti - 0.5, ti + 0.5, color="#f8fafc", zorder=0)
        if ti < len(tiers) - 1:
            axis.axvline(ti + 0.5, color="#e2e8f0", linewidth=0.9, zorder=0)

    width = 0.56 / len(identities)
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
            series_color = CONDITION_COLORS.get(group_identity[0]) if unique_conds else None
            axis.errorbar(
                x_values,
                rates,
                yerr=(lower_errors, upper_errors),
                fmt="o",
                capsize=3,
                color=series_color,
                label=compact_label(group_identity, single_provenance=single_prov, single_harness=single_harness),
                zorder=3,
            )
            for x_val, rate, lo_err, hi_err in zip(x_values, rates, lower_errors, upper_errors, strict=True):
                if rate >= 0.995 and (lo_err + hi_err) < 1e-6:
                    axis.text(
                        x_val, 1.022, "1.00", ha="center", va="bottom", fontsize=7.5, color=series_color or "#0f172a"
                    )
                else:
                    axis.text(x_val + 0.025, rate, f"{rate:.2f}", ha="left", va="center", fontsize=7.5, color="#0f172a")

    axis.set_xticks(range(len(tiers)), tiers)
    axis.set_xlim(-0.5, len(tiers) - 0.5)
    axis.set_xlabel("Difficulty tier")
    axis.set_ylabel("Win rate")
    axis.set_ylim(*RATE_AXIS_LIMITS)
    axis.set_yticks(RATE_TICKS)
    axis.legend(fontsize=8.5, loc="lower left")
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
    single_harness = len({group[1] for group in grouped}) == 1
    subtitle = provenance_subtitle(provenances)

    figure, (ax_at, ax_pow) = plt.subplots(1, 2, figsize=(10.8, 4.6), sharey=True)
    suptitle = "Pass@k and pass^k reliability (clean split)" + (f"\n{subtitle}" if subtitle else "")
    figure.suptitle(suptitle)
    for axis, panel_title in ((ax_at, "pass@k (at least 1 of k)"), (ax_pow, "pass^k (all k of k)")):
        axis.set_title(panel_title)
        axis.set_xlabel("k (trials per game)")
        axis.set_ylim(*RATE_AXIS_LIMITS)
        axis.set_yticks(RATE_TICKS)
        axis.grid(True, alpha=0.25)
    ax_at.set_ylabel("Estimated success rate")

    colors = plt.get_cmap("tab10")
    unique_conds = len({group[0] for group in grouped}) == len(grouped)
    max_k_global = 1
    at_end_labels: list[tuple[float, object, str]] = []
    pow_end_labels: list[tuple[float, object, str]] = []
    for group_index, (group_identity, games) in enumerate(
        sorted(grouped.items(), key=lambda item: identity_sort_key(item[0]))
    ):
        trials_by_game = [
            [trace.won for trace in sorted(game_traces, key=lambda trace: trace.trial_idx)]
            for game_traces in games.values()
        ]
        max_k = min(5, min(len(wins) for wins in trials_by_game))
        max_k_global = max(max_k_global, max_k)
        ks = list(range(1, max_k + 1))
        pass_at = [sum(compute_pass_at_k(wins, k) for wins in trials_by_game) / len(trials_by_game) for k in ks]
        pass_pow = [sum(compute_pass_pow_k(wins, k) for wins in trials_by_game) / len(trials_by_game) for k in ks]
        color = (
            CONDITION_COLORS[group_identity[0]]
            if (unique_conds and group_identity[0] in CONDITION_COLORS)
            else colors(group_index % 10)
        )
        marker, ms = CONDITION_MARKERS.get(group_identity[0], ("o", 6.0))
        label = compact_label(group_identity, single_provenance=single_prov, single_harness=single_harness)
        ax_at.plot(ks, pass_at, marker=marker, markersize=ms, linewidth=1.8, color=color, label=label)
        ax_pow.plot(ks, pass_pow, marker=marker, markersize=ms, linestyle="--", linewidth=1.8, color=color)
        at_end_labels.append((pass_at[-1], color, f"{pass_at[-1]:.2f}"))
        pow_end_labels.append((pass_pow[-1], color, f"{pass_pow[-1]:.2f}"))

    _place_end_labels(ax_at, float(max_k_global), at_end_labels)
    _place_end_labels(ax_pow, float(max_k_global), pow_end_labels)
    x_right = max_k_global + 0.34 if max_k_global > 1 else 1.35
    x_left = 0.90 if max_k_global > 1 else 0.75
    for axis in (ax_at, ax_pow):
        axis.set_xticks(range(1, max_k_global + 1))
        axis.set_xlim(x_left, x_right)

    handles, labels = ax_at.get_legend_handles_labels()
    if handles:
        figure.legend(
            handles,
            labels,
            fontsize=8.5,
            loc="upper center",
            bbox_to_anchor=(0.5, -0.01),
            ncol=min(4, len(handles)),
            frameon=True,
        )
    return save_figure(figure, "fig2_pass_k_decay", output_dir)
