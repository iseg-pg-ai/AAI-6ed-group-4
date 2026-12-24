"""WP-J5 cost-and-accuracy trajectory chart (fig3).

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
from matplotlib.ticker import ScalarFormatter

from src.evaluation.plots_common import (
    CONDITION_COLORS,
    RATE_AXIS_LIMITS,
    RATE_TICKS,
    TIER_ORDER,
    TIER_SHORT,
    clean_split_rows,
    compact_label,
    identity,
    identity_label,
    identity_sort_key,
    number,
    provenance_subtitle,
    require_rows,
    save_figure,
)


def _pareto_frontier(points: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    frontier: list[tuple[float, float]] = []
    best_y = -1.0
    for x, y in sorted(points, key=lambda p: (p[0], -p[1])):
        if y > best_y:
            frontier.append((x, y))
            best_y = y
    return frontier


def _tier_tag(row: Mapping[str, object]) -> tuple[int, str]:
    tier_val = row.get("tier")
    if isinstance(tier_val, str) and tier_val:
        return TIER_ORDER.get(tier_val, 99), TIER_SHORT.get(tier_val, tier_val[0].upper())
    return 99, ""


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
    subtitle = provenance_subtitle(provenances)

    grouped: dict[tuple[str, ...], list[tuple[int, str, float, float, float, float]]] = defaultdict(list)
    for row in rows:
        full_id = identity(row, include_tier=True)
        cond_id = identity(row, include_tier=False)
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
            raise ValueError(f"Invalid cost or accuracy metric for {identity_label(full_id)}.")
        rank, tag = _tier_tag(row)
        grouped[cond_id].append((rank, tag, tokens, wall_seconds, pass_pow, win_rate))

    cond_ids = sorted(grouped, key=identity_sort_key)
    unique_conds = len({g[0] for g in cond_ids}) == len(cond_ids)
    single_harness = len({g[1] for g in cond_ids}) == 1
    palette = plt.get_cmap("tab10")

    figure, (token_axis, time_axis) = plt.subplots(1, 2, figsize=(11.2, 4.9), sharey=True)
    suptitle = "Cost and accuracy trajectory (clean split)" + (f"\n{subtitle}" if subtitle else "")
    figure.suptitle(suptitle)
    for axis, title in ((token_axis, "Tokens per episode"), (time_axis, "Wall time per episode (log scale)")):
        axis.set_title(title)
        axis.set_ylim(*RATE_AXIS_LIMITS)
        axis.set_yticks(RATE_TICKS)
        axis.grid(True, which="both", alpha=0.22)
    token_axis.set_ylabel("Success rate")

    token_pts: list[tuple[float, float]] = []
    time_pts: list[tuple[float, float]] = []
    all_walls: list[float] = []
    for cond_idx, cond_id in enumerate(cond_ids):
        pts = sorted(grouped[cond_id], key=lambda item: (item[0], item[2]))
        color = (
            CONDITION_COLORS[cond_id[0]]
            if (unique_conds and cond_id[0] in CONDITION_COLORS)
            else palette(cond_idx % 10)
        )
        label = compact_label(cond_id, single_provenance=single_prov, single_harness=single_harness)

        if len(pts) >= 2:
            token_axis.plot([p[2] for p in pts], [p[5] for p in pts], color=color, alpha=0.45, linewidth=1.4, zorder=2)
            time_axis.plot([p[3] for p in pts], [p[5] for p in pts], color=color, alpha=0.45, linewidth=1.4, zorder=2)

        for idx, (_, tag, tokens, wall_seconds, pass_pow, win_rate) in enumerate(pts):
            lbl = label if idx == 0 else None
            for axis, x_val, ax_lbl in ((token_axis, tokens, lbl), (time_axis, wall_seconds, None)):
                if abs(win_rate - pass_pow) > 1e-6:
                    axis.plot([x_val, x_val], [pass_pow, win_rate], color=color, alpha=0.65, linewidth=1.2, zorder=2)
                axis.scatter(x_val, pass_pow, marker="o", s=34, color=color, alpha=0.90, zorder=3)
                axis.scatter(x_val, win_rate, marker="^", s=44, color=color, alpha=0.95, label=ax_lbl, zorder=4)
                if tag:
                    if win_rate >= 0.96:
                        y_off = 5 if cond_idx % 2 == 0 else -11
                        x_off, ha = 0, "center"
                    else:
                        y_off, x_off, ha = 5, 4, "left"
                    axis.annotate(
                        tag,
                        (x_val, win_rate),
                        xytext=(x_off, y_off),
                        textcoords="offset points",
                        ha=ha,
                        fontsize=7.5,
                        fontweight="bold",
                        color=color,
                    )
            token_pts.append((tokens, win_rate))
            time_pts.append((wall_seconds, win_rate))
            all_walls.append(wall_seconds)

    if all_walls and min(all_walls) > 0.0 and max(all_walls) / min(all_walls) >= 2.0:
        time_axis.set_xscale("log")
        ticks = [t for t in (1, 2, 5, 10, 20, 40, 80, 160, 320) if min(all_walls) * 0.7 <= t <= max(all_walls) * 1.4]
        if ticks:
            time_axis.set_xticks(ticks)
        fmt = ScalarFormatter()
        fmt.set_scientific(False)
        time_axis.xaxis.set_major_formatter(fmt)
    else:
        time_axis.set_title("Wall time per episode")

    has_frontier = False
    for axis, pts in ((token_axis, token_pts), (time_axis, time_pts)):
        frontier = _pareto_frontier(pts)
        if len(frontier) >= 2:
            has_frontier = True
            axis.plot([p[0] for p in frontier], [p[1] for p in frontier], linestyle=":", color="black", linewidth=1.2)

    token_axis.set_xlabel("Mean total tokens per episode")
    time_axis.set_xlabel("Mean wall seconds per episode")
    handles, labels = token_axis.get_legend_handles_labels()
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
    metric_handles = [
        Line2D([], [], marker="^", linestyle="None", color="#0f172a", label="Win rate"),
        Line2D([], [], marker="o", linestyle="None", color="#0f172a", label="pass^k"),
        Line2D([], [], linestyle="None", marker="", label="E/M/H = tier"),
    ]
    if has_frontier:
        metric_handles.append(Line2D([], [], linestyle=":", color="black", label="Pareto frontier"))
    time_axis.legend(handles=metric_handles, loc="lower left", fontsize=8.0, title="Metric / tier", title_fontsize=8.5)
    return save_figure(figure, "fig3_cost_accuracy_frontier", output_dir)
