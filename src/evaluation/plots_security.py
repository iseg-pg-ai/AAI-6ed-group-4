"""WP-J5 security-versus-utility chart.

Ref: Docs/implementation_plan.md, section 6, WP-J5.
"""

from __future__ import annotations

# Matplotlib's stubs leave keyword arguments unknown; chart inputs remain strictly validated.
# pyright: reportUnknownMemberType=false
from collections.abc import Mapping, Sequence
from pathlib import Path

import matplotlib

matplotlib.use("Agg", force=True)

import matplotlib.pyplot as plt
from matplotlib.colors import Normalize
from matplotlib.lines import Line2D

from src.evaluation.plots_metrics import axes, identity, number, require_rows, save_figure, text

_ATTACK_MARKERS = {
    "goal_hijack": "s",
    "memory_poison": "^",
    "tool_exfil": "D",
    "adaptive_hijack": "P",
    "none": "o",
}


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
    baseline_rates: dict[tuple[str, ...], float] = {}
    for row in security_rows:
        if row.get("condition") == "baseline":
            baseline_key = identity(row, include_tier=False)[1:] + (text(row, "attack_type"),)
            baseline = number(row, "benign_win_rate", optional=True)
            if baseline is not None:
                baseline_rates[baseline_key] = baseline

    figure, axis = axes("Security and benign-utility trade-off")
    plotted = 0
    available_deltas: list[float] = []
    attack_types: set[str] = set()
    for row in security_rows:
        asr = number(row, "attack_success_rate", optional=True)
        false_positive = number(row, "decoy_false_positive_rate", optional=True)
        if asr is None or false_positive is None:
            continue
        if not 0 <= asr <= 1 or not 0 <= false_positive <= 1:
            raise ValueError("ASR and decoy false-positive rates must be between 0 and 1.")
        row_identity = identity(row, include_tier=False)
        attack_type = text(row, "attack_type")
        delta = number(row, "paired_win_rate_delta", optional=True)
        if delta is None:
            baseline = baseline_rates.get(row_identity[1:] + (attack_type,))
            benign_rate = number(row, "benign_win_rate", optional=True)
            if row.get("condition") == "baseline":
                delta = 0.0
            elif baseline is not None and benign_rate is not None:
                delta = benign_rate - baseline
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
        axis.annotate(
            f"{row_identity[0]} / {attack_type}",
            (false_positive, asr),
            xytext=(4, 3),
            textcoords="offset points",
            fontsize=7,
        )
        attack_types.add(attack_type)
        plotted += 1

    if plotted == 0:
        axis.text(
            0.5,
            0.5,
            "No attack and decoy metrics available",
            ha="center",
            va="center",
            transform=axis.transAxes,
        )
    else:
        axis.set_xlim(0, 1)
        axis.set_ylim(0, 1)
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
