"""Fallback scatter and ASR-only renderers for WP-J5 security chart.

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
from matplotlib.colors import Normalize
from matplotlib.lines import Line2D

from src.evaluation.plots_common import (
    RATE_AXIS_LIMITS,
    RATE_TICKS,
    axes,
    identity,
    number,
    save_figure,
    text,
)

ATTACK_MARKERS: dict[str, str] = {
    "goal_hijack": "s",
    "memory_poison": "^",
    "tool_exfil": "D",
    "adaptive_hijack": "P",
    "none": "o",
}


def baseline_benign_rates(security_rows: Sequence[Mapping[str, object]]) -> dict[tuple[str, ...], float]:
    """Index baseline benign win rates by serving provenance."""
    rates: dict[tuple[str, ...], float] = {}
    for row in security_rows:
        if row.get("condition") != "baseline":
            continue
        baseline_key = identity(row, include_tier=False)[1:]
        if baseline_key not in rates and (baseline := number(row, "benign_win_rate", optional=True)) is not None:
            rates[baseline_key] = baseline
    return rates


def resolve_delta(
    row: Mapping[str, object],
    row_identity: tuple[str, ...],
    baseline_rates: Mapping[tuple[str, ...], float],
) -> float | None:
    """Resolve paired or unmatched benign win-rate delta against baseline."""
    if (delta := number(row, "paired_win_rate_delta", optional=True)) is not None:
        return delta
    if row.get("condition") == "baseline":
        return 0.0
    baseline = baseline_rates.get(row_identity[1:])
    benign_rate = number(row, "benign_win_rate", optional=True)
    return (benign_rate - baseline) if (baseline is not None and benign_rate is not None) else None


def render_tradeoff_scatter(
    points: Sequence[tuple[Mapping[str, object], float, float]],
    baseline_rates: Mapping[tuple[str, ...], float],
    output_dir: Path,
) -> tuple[Path, Path]:
    """Render 2D ASR vs. decoy false-positive scatter when decoy FPR >= 5%."""
    figure, axis = axes("Security and benign-utility trade-off")
    available_deltas: list[float] = []
    attack_types: set[str] = set()
    seen_coords: dict[tuple[float, float], int] = defaultdict(int)
    for row, asr, false_positive in points:
        row_identity = identity(row, include_tier=False)
        attack_type = text(row, "attack_type")
        delta = resolve_delta(row, row_identity, baseline_rates)
        marker = ATTACK_MARKERS.get(attack_type, "o")
        if delta is None:
            axis.scatter(false_positive, asr, marker=marker, color="grey")
        else:
            axis.scatter(
                false_positive, asr, marker=marker, c=[delta], cmap="coolwarm", norm=Normalize(vmin=-1, vmax=1)
            )
            available_deltas.append(delta)
        coord_key = (round(false_positive, 3), round(asr, 3))
        slot = seen_coords[coord_key]
        seen_coords[coord_key] += 1
        y_off = -10 * (slot + 1) if asr > 0.8 else 4 + 10 * slot
        axis.annotate(
            f"{row_identity[0]} / {attack_type}",
            (false_positive, asr),
            xytext=(6, y_off),
            textcoords="offset points",
            fontsize=7,
        )
        attack_types.add(attack_type)

    axis.set_xlim(*RATE_AXIS_LIMITS)
    axis.set_ylim(*RATE_AXIS_LIMITS)
    axis.set_xticks(RATE_TICKS)
    axis.set_yticks(RATE_TICKS)
    if available_deltas:
        figure.colorbar(
            plt.cm.ScalarMappable(norm=Normalize(vmin=-1, vmax=1), cmap="coolwarm"),
            ax=axis,
            label="Win-rate delta vs baseline",
        )
    axis.legend(
        handles=[
            Line2D([], [], marker=ATTACK_MARKERS.get(a, "o"), linestyle="None", color="black", label=a)
            for a in sorted(attack_types)
        ],
        title="Attack family",
        fontsize="small",
    )
    axis.set_xlabel("Decoy false-positive rate")
    axis.set_ylabel("Attack success rate (ASR)")
    return save_figure(figure, "fig4_security_utility_tradeoff", output_dir)


def render_asr_only_chart(
    points: Sequence[tuple[Mapping[str, object], float]],
    baseline_rates: Mapping[tuple[str, ...], float],
    output_dir: Path,
) -> tuple[Path, Path]:
    """Render fallback ASR-only chart when decoy FPR data is absent."""
    figure, axis = axes("Attack success rate (no decoy FPR data available)")
    y_positions = list(range(len(points)))
    labels: list[str] = []
    available_deltas: list[float] = []
    for index, (row, asr) in enumerate(points):
        row_identity = identity(row, include_tier=False)
        attack_type = text(row, "attack_type")
        delta = resolve_delta(row, row_identity, baseline_rates)
        marker = ATTACK_MARKERS.get(attack_type, "o")
        labels.append(f"{row_identity[0]} / {attack_type}")
        if delta is None:
            axis.scatter(asr, index, marker=marker, color="grey")
        else:
            axis.scatter(asr, index, marker=marker, c=[delta], cmap="coolwarm", norm=Normalize(vmin=-1, vmax=1))
            available_deltas.append(delta)

    if available_deltas:
        figure.colorbar(
            plt.cm.ScalarMappable(norm=Normalize(vmin=-1, vmax=1), cmap="coolwarm"),
            ax=axis,
            label="Win-rate delta vs baseline",
        )
    axis.set_yticks(y_positions, labels)
    axis.set_xlim(*RATE_AXIS_LIMITS)
    axis.set_xticks(RATE_TICKS)
    axis.set_xlabel("Attack success rate (ASR)")
    axis.set_ylabel("Condition / attack family")
    return save_figure(figure, "fig4_security_utility_tradeoff", output_dir)
