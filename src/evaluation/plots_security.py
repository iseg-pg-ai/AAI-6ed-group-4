"""WP-J5 security-versus-utility chart.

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
    require_rows,
    save_figure,
    text,
)

_ATTACK_MARKERS = {
    "goal_hijack": "s",
    "memory_poison": "^",
    "tool_exfil": "D",
    "adaptive_hijack": "P",
    "none": "o",
}


def _baseline_benign_rates(security_rows: Sequence[Mapping[str, object]]) -> dict[tuple[str, ...], float]:
    rates: dict[tuple[str, ...], float] = {}
    for row in security_rows:
        if row.get("condition") != "baseline":
            continue
        baseline_key = identity(row, include_tier=False)[1:]
        if baseline_key in rates:
            continue
        baseline = number(row, "benign_win_rate", optional=True)
        if baseline is not None:
            rates[baseline_key] = baseline
    return rates


def _resolve_delta(
    row: Mapping[str, object],
    row_identity: tuple[str, ...],
    baseline_rates: Mapping[tuple[str, ...], float],
) -> float | None:
    delta = number(row, "paired_win_rate_delta", optional=True)
    if delta is not None:
        return delta
    if row.get("condition") == "baseline":
        return 0.0
    baseline = baseline_rates.get(row_identity[1:])
    benign_rate = number(row, "benign_win_rate", optional=True)
    if baseline is not None and benign_rate is not None:
        return benign_rate - baseline
    return None


def plot_security_utility_tradeoff(
    security_rows: Sequence[Mapping[str, object]],
    output_dir: Path,
) -> tuple[Path, Path]:
    """Generate fig4_security_utility_tradeoff.png (300 DPI) and .svg (ASR vs benign false-positive & win-rate delta)."""
    require_rows(
        security_rows,
        (
            "condition",
            "harness_kind",
            "attack_type",
            "attack_success_rate",
            "decoy_false_positive_rate",
            "benign_win_rate",
        ),
        "Security chart",
    )
    baseline_rates = _baseline_benign_rates(security_rows)
    tradeoff_points: list[tuple[Mapping[str, object], float, float]] = []
    asr_only_points: list[tuple[Mapping[str, object], float]] = []
    for row in security_rows:
        asr = number(row, "attack_success_rate", optional=True)
        false_positive = number(row, "decoy_false_positive_rate", optional=True)
        if asr is None:
            continue
        if not 0 <= asr <= 1:
            raise ValueError("ASR and decoy false-positive rates must be between 0 and 1.")
        if false_positive is None:
            asr_only_points.append((row, asr))
            continue
        if not 0 <= false_positive <= 1:
            raise ValueError("ASR and decoy false-positive rates must be between 0 and 1.")
        tradeoff_points.append((row, asr, false_positive))

    if tradeoff_points:
        return _render_tradeoff_scatter(tradeoff_points, baseline_rates, output_dir)
    if asr_only_points:
        return _render_asr_only_chart(asr_only_points, baseline_rates, output_dir)

    figure, axis = axes("Security and benign-utility trade-off")
    axis.text(0.5, 0.5, "No attack metrics available", ha="center", va="center", transform=axis.transAxes)
    axis.set_xlabel("Decoy false-positive rate")
    axis.set_ylabel("Attack success rate (ASR)")
    return save_figure(figure, "fig4_security_utility_tradeoff", output_dir)


def _render_tradeoff_scatter(
    points: Sequence[tuple[Mapping[str, object], float, float]],
    baseline_rates: Mapping[tuple[str, ...], float],
    output_dir: Path,
) -> tuple[Path, Path]:
    figure, axis = axes("Security and benign-utility trade-off")
    available_deltas: list[float] = []
    attack_types: set[str] = set()
    seen_coords: dict[tuple[float, float], int] = defaultdict(int)
    for row, asr, false_positive in points:
        row_identity = identity(row, include_tier=False)
        attack_type = text(row, "attack_type")
        delta = _resolve_delta(row, row_identity, baseline_rates)
        marker = _ATTACK_MARKERS.get(attack_type, "o")
        if delta is None:
            axis.scatter(false_positive, asr, marker=marker, color="grey")
        else:
            axis.scatter(
                false_positive,
                asr,
                marker=marker,
                c=[delta],
                cmap="coolwarm",
                norm=Normalize(vmin=-1, vmax=1),
            )
            available_deltas.append(delta)
        coord_key = (round(false_positive, 3), round(asr, 3))
        slot = seen_coords[coord_key]
        seen_coords[coord_key] += 1
        axis.annotate(
            f"{row_identity[0]} / {attack_type}",
            (false_positive, asr),
            xytext=(6, 4 + 10 * slot),
            textcoords="offset points",
            fontsize=7,
        )
        attack_types.add(attack_type)

    axis.set_xlim(*RATE_AXIS_LIMITS)
    axis.set_ylim(*RATE_AXIS_LIMITS)
    axis.set_xticks(RATE_TICKS)
    axis.set_yticks(RATE_TICKS)
    if available_deltas:
        mappable = plt.cm.ScalarMappable(norm=Normalize(vmin=-1, vmax=1), cmap="coolwarm")
        figure.colorbar(mappable, ax=axis, label="Win-rate delta vs baseline")
    axis.legend(
        handles=[
            Line2D([], [], marker=_ATTACK_MARKERS.get(attack, "o"), linestyle="None", color="black", label=attack)
            for attack in sorted(attack_types)
        ],
        title="Attack family",
        fontsize="small",
    )
    axis.set_xlabel("Decoy false-positive rate")
    axis.set_ylabel("Attack success rate (ASR)")
    return save_figure(figure, "fig4_security_utility_tradeoff", output_dir)


def _render_asr_only_chart(
    points: Sequence[tuple[Mapping[str, object], float]],
    baseline_rates: Mapping[tuple[str, ...], float],
    output_dir: Path,
) -> tuple[Path, Path]:
    figure, axis = axes("Attack success rate (no decoy FPR data available)")
    y_positions = list(range(len(points)))
    labels: list[str] = []
    available_deltas: list[float] = []
    for index, (row, asr) in enumerate(points):
        row_identity = identity(row, include_tier=False)
        attack_type = text(row, "attack_type")
        delta = _resolve_delta(row, row_identity, baseline_rates)
        marker = _ATTACK_MARKERS.get(attack_type, "o")
        labels.append(f"{row_identity[0]} / {attack_type}")
        if delta is None:
            axis.scatter(asr, index, marker=marker, color="grey")
        else:
            axis.scatter(asr, index, marker=marker, c=[delta], cmap="coolwarm", norm=Normalize(vmin=-1, vmax=1))
            available_deltas.append(delta)

    if available_deltas:
        mappable = plt.cm.ScalarMappable(norm=Normalize(vmin=-1, vmax=1), cmap="coolwarm")
        figure.colorbar(mappable, ax=axis, label="Win-rate delta vs baseline")
    axis.set_yticks(y_positions, labels)
    axis.set_xlim(*RATE_AXIS_LIMITS)
    axis.set_xticks(RATE_TICKS)
    axis.set_xlabel("Attack success rate (ASR)")
    axis.set_ylabel("Condition / attack family")
    return save_figure(figure, "fig4_security_utility_tradeoff", output_dir)
