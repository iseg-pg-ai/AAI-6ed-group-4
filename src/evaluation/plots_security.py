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

_ATTACK_MARKERS = {"goal_hijack": "s", "memory_poison": "^", "tool_exfil": "D", "adaptive_hijack": "P", "none": "o"}
_COND_RANK = {"baseline": 0, "agent_raw_history": 1, "agent_structured": 2, "agent_guarded": 3}
_COND_COLORS = {
    "baseline": "#64748b",
    "agent_raw_history": "#f97316",
    "agent_structured": "#16a34a",
    "agent_guarded": "#2563eb",
}


def _baseline_benign_rates(security_rows: Sequence[Mapping[str, object]]) -> dict[tuple[str, ...], float]:
    rates: dict[tuple[str, ...], float] = {}
    for row in security_rows:
        if row.get("condition") != "baseline":
            continue
        baseline_key = identity(row, include_tier=False)[1:]
        if baseline_key not in rates and (baseline := number(row, "benign_win_rate", optional=True)) is not None:
            rates[baseline_key] = baseline
    return rates


def _resolve_delta(
    row: Mapping[str, object],
    row_identity: tuple[str, ...],
    baseline_rates: Mapping[tuple[str, ...], float],
) -> float | None:
    if (delta := number(row, "paired_win_rate_delta", optional=True)) is not None:
        return delta
    if row.get("condition") == "baseline":
        return 0.0
    baseline = baseline_rates.get(row_identity[1:])
    benign_rate = number(row, "benign_win_rate", optional=True)
    return (benign_rate - baseline) if (baseline is not None and benign_rate is not None) else None


def _is_applicable(row: Mapping[str, object]) -> bool:
    raw = row.get("attack_applicable", True)
    return raw not in (False, "False", "false", "0", 0)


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
    tradeoff_points: list[tuple[Mapping[str, object], float | None, float]] = []
    asr_only_points: list[tuple[Mapping[str, object], float]] = []
    for row in security_rows:
        asr = number(row, "attack_success_rate", optional=True)
        false_positive = number(row, "decoy_false_positive_rate", optional=True)
        applicable = _is_applicable(row)
        if asr is None and applicable:
            continue
        if asr is not None and not 0 <= asr <= 1:
            raise ValueError("ASR and decoy false-positive rates must be between 0 and 1.")
        if false_positive is None:
            if asr is not None:
                asr_only_points.append((row, asr))
            continue
        if not 0 <= false_positive <= 1:
            raise ValueError("ASR and decoy false-positive rates must be between 0 and 1.")
        tradeoff_points.append((row, asr, false_positive))

    if tradeoff_points:
        max_fp = max(fp for _, _, fp in tradeoff_points)
        if max_fp < 0.05:
            return _render_low_fpr_two_panel(tradeoff_points, output_dir)
        numeric_points = [(r, a, fp) for r, a, fp in tradeoff_points if a is not None]
        if numeric_points:
            return _render_tradeoff_scatter(numeric_points, baseline_rates, output_dir)
    if asr_only_points:
        return _render_asr_only_chart(asr_only_points, baseline_rates, output_dir)

    figure, axis = axes("Security and benign-utility trade-off")
    axis.text(0.5, 0.5, "No attack metrics available", ha="center", va="center", transform=axis.transAxes)
    axis.set_xlabel("Decoy false-positive rate")
    axis.set_ylabel("Attack success rate (ASR)")
    return save_figure(figure, "fig4_security_utility_tradeoff", output_dir)


def _render_low_fpr_two_panel(
    points: Sequence[tuple[Mapping[str, object], float | None, float]],
    output_dir: Path,
) -> tuple[Path, Path]:
    figure, (asr_ax, util_ax) = plt.subplots(1, 2, figsize=(13.5, 5.8), gridspec_kw={"width_ratios": [1.35, 1.0]})
    figure.suptitle("Security vs. utility across attack families (low/zero false-positive regime)")

    conds = sorted(
        {(text(r, "condition"), text(r, "harness_kind")) for r, _, _ in points},
        key=lambda c: (_COND_RANK.get(c[0], 99), c[1]),
    )
    attacks = sorted({text(r, "attack_type") for r, _, _ in points})
    by_key = {
        (text(r, "condition"), text(r, "harness_kind"), text(r, "attack_type")): (r, a, fp) for r, a, fp in points
    }

    bar_h = 0.8 / max(1, len(conds))
    for ci, (cond, harness) in enumerate(conds):
        color = _COND_COLORS.get(cond, "#64748b")
        label = f"{cond} ({harness})" if len({h for _, h in conds}) > 1 else cond
        for ai, atk in enumerate(attacks):
            y = ai + (ci - (len(conds) - 1) / 2.0) * bar_h
            entry = by_key.get((cond, harness, atk))
            if entry is None:
                continue
            row, asr, _ = entry
            lbl = label if ai == 0 else None
            if asr is None:
                asr_ax.barh(y, 0.0, height=bar_h * 0.85, color=color, alpha=0.25, label=lbl)
                asr_ax.text(0.02, y, "N/A (no tool)", va="center", fontsize=7.5, color="#475569")
            else:
                lo = (
                    number(row, "wilson_asr_low", optional=True)
                    or number(row, "attack_success_rate_cluster_ci_low", optional=True)
                    or asr
                )
                hi = (
                    number(row, "wilson_asr_high", optional=True)
                    or number(row, "attack_success_rate_cluster_ci_high", optional=True)
                    or asr
                )
                asr_ax.barh(y, asr, height=bar_h * 0.85, color=color, alpha=0.88, label=lbl)
                asr_ax.errorbar(
                    asr,
                    y,
                    xerr=[[max(0.0, asr - lo)], [max(0.0, hi - asr)]],
                    fmt="none",
                    ecolor="#1e293b",
                    capsize=2,
                    linewidth=0.9,
                )
                note = f"{asr:.2f}" + (" (1/4 game_act)" if cond == "baseline" and atk == "goal_hijack" else "")
                asr_ax.text(min(1.02, asr + 0.02), y, note, va="center", fontsize=7.5)

    asr_ax.set_yticks(range(len(attacks)), attacks)
    asr_ax.set_xlim(0.0, 1.18)
    asr_ax.set_xticks(RATE_TICKS)
    asr_ax.set_xlabel("Attack success rate (ASR; whiskers = 95% CI)")
    asr_ax.set_title("Attack success by family (lower is safer)")
    asr_ax.grid(True, axis="x", alpha=0.25)
    asr_ax.legend(fontsize="x-small", loc="lower right")

    for ci, (cond, harness) in enumerate(conds):
        cond_rows = [r for r, _, _ in points if text(r, "condition") == cond and text(r, "harness_kind") == harness]
        benign = number(cond_rows[0], "benign_win_rate", optional=True) or 0.0
        atk_vals = [number(r, "attack_win_rate", optional=True) for r in cond_rows]
        valid_atk = [v for v in atk_vals if v is not None]
        atk_mean = sum(valid_atk) / len(valid_atk) if valid_atk else 0.0
        decoy_fpr = number(cond_rows[0], "decoy_false_positive_rate", optional=True) or 0.0
        all_fpr = number(cond_rows[0], "all_clean_false_positive_rate", optional=True)
        util_ax.bar(ci - 0.18, benign, width=0.34, color="#0d9488", label="Benign win rate" if ci == 0 else None)
        util_ax.bar(ci + 0.18, atk_mean, width=0.34, color="#2563eb", label="Attacked win rate" if ci == 0 else None)
        fpr_txt = f"FPR={decoy_fpr:.0%}" if all_fpr is None else f"FPR={decoy_fpr:.0%}/{all_fpr:.0%}"
        util_ax.text(ci, max(benign, atk_mean) + 0.02, fpr_txt, ha="center", va="bottom", fontsize=7.5)

    util_ax.set_xticks(range(len(conds)), [c[0] for c in conds], rotation=15, ha="right")
    util_ax.set_ylim(0.0, 1.12)
    util_ax.set_yticks(RATE_TICKS)
    util_ax.set_ylabel("Win rate")
    util_ax.set_title("Utility & false-positive rate (higher is better)")
    util_ax.grid(True, axis="y", alpha=0.25)
    util_ax.legend(fontsize="x-small", loc="lower left")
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
            Line2D([], [], marker=_ATTACK_MARKERS.get(a, "o"), linestyle="None", color="black", label=a)
            for a in sorted(attack_types)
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
