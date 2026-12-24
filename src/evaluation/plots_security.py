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

from src.evaluation.plots_common import (
    CONDITION_COLORS,
    CONDITION_RANK,
    HARNESS_RANK,
    RATE_TICKS,
    axes,
    normalize_quantization,
    number,
    provenance_subtitle,
    require_rows,
    save_figure,
    text,
)
from src.evaluation.plots_security_fallback import (
    baseline_benign_rates,
    render_asr_only_chart,
    render_tradeoff_scatter,
)


def _is_applicable(row: Mapping[str, object]) -> bool:
    raw = row.get("attack_applicable", True)
    return raw not in (False, "False", "false", "0", 0)


def _weighted_attack_win_rate(cond_rows: Sequence[Mapping[str, object]]) -> float:
    weighted = [
        (rate, games)
        for r in cond_rows
        if (rate := number(r, "attack_win_rate", optional=True)) is not None
        and (games := number(r, "n_attack_games", optional=True)) is not None
        and games > 0
    ]
    if weighted:
        return sum(rate * games for rate, games in weighted) / sum(games for _, games in weighted)
    valid = [v for r in cond_rows if (v := number(r, "attack_win_rate", optional=True)) is not None]
    return sum(valid) / len(valid) if valid else 0.0


def _resolve_asr_ci(row: Mapping[str, object], asr: float) -> tuple[float, float]:
    c_lo = number(row, "attack_success_rate_cluster_ci_low", optional=True)
    c_hi = number(row, "attack_success_rate_cluster_ci_high", optional=True)
    if c_lo is not None and c_hi is not None:
        return c_lo, c_hi
    w_lo = number(row, "wilson_asr_low", optional=True)
    w_hi = number(row, "wilson_asr_high", optional=True)
    if w_lo is not None and w_hi is not None:
        return w_lo, w_hi
    return asr, asr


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
    baseline_rates = baseline_benign_rates(security_rows)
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
            return render_tradeoff_scatter(numeric_points, baseline_rates, output_dir)
    if asr_only_points:
        return render_asr_only_chart(asr_only_points, baseline_rates, output_dir)

    figure, axis = axes("Security and benign-utility trade-off")
    axis.text(0.5, 0.5, "No attack metrics available", ha="center", va="center", transform=axis.transAxes)
    axis.set_xlabel("Decoy false-positive rate")
    axis.set_ylabel("Attack success rate (ASR)")
    return save_figure(figure, "fig4_security_utility_tradeoff", output_dir)


def _render_low_fpr_two_panel(
    points: Sequence[tuple[Mapping[str, object], float | None, float]],
    output_dir: Path,
) -> tuple[Path, Path]:
    provenances = {
        (str(r.get("model", "n/a")), str(r.get("backend_tag", "n/a")), normalize_quantization(r.get("quantization")))
        for r, _, _ in points
    }
    subtitle = provenance_subtitle(provenances)
    figure, (asr_ax, util_ax) = plt.subplots(1, 2, figsize=(11.2, 4.8), gridspec_kw={"width_ratios": [1.35, 1.0]})
    suptitle = "Security vs. utility across attack families (low/zero false-positive regime)" + (
        f"\n{subtitle}" if subtitle else ""
    )
    figure.suptitle(suptitle)

    conds = sorted(
        {(text(r, "condition"), text(r, "harness_kind")) for r, _, _ in points},
        key=lambda c: (CONDITION_RANK.get(c[0], 99), HARNESS_RANK.get(c[1], 99), c[0], c[1]),
    )
    multi_harness = len({h for _, h in conds}) > 1
    attacks = sorted({text(r, "attack_type") for r, _, _ in points})
    by_key = {
        (text(r, "condition"), text(r, "harness_kind"), text(r, "attack_type")): (r, a, fp) for r, a, fp in points
    }

    palette = plt.get_cmap("tab10")
    asr_ax.axvline(0.0, color="#94a3b8", linewidth=0.8, zorder=1)
    for ai in range(len(attacks)):
        if ai % 2 == 1:
            asr_ax.axhspan(ai - 0.5, ai + 0.5, color="#f8fafc", zorder=0)

    bar_h = 0.8 / max(1, len(conds))
    for ci, (cond, harness) in enumerate(conds):
        color = CONDITION_COLORS.get(cond, "#64748b") if not multi_harness else palette(ci % 10)
        label = f"{cond} ({harness})" if multi_harness else cond
        for ai, atk in enumerate(attacks):
            y = ai + ((len(conds) - 1) / 2.0 - ci) * bar_h
            entry = by_key.get((cond, harness, atk))
            if entry is None:
                continue
            row, asr, _ = entry
            lbl = label if ai == 0 else None
            if asr is None:
                asr_ax.barh(y, 0.0, height=bar_h * 0.85, color=color, alpha=0.25, label=lbl)
                asr_ax.text(0.025, y, "N/A (no tool)", va="center", fontsize=7.5, color="#475569")
            else:
                lo, hi = _resolve_asr_ci(row, asr)
                asr_ax.barh(y, asr, height=bar_h * 0.85, color=color, alpha=0.88, label=lbl, zorder=3)
                if asr == 0.0:
                    asr_ax.vlines(0.0, y - bar_h * 0.425, y + bar_h * 0.425, colors=color, linewidth=4.0, zorder=4)
                if hi - lo > 1e-9:
                    asr_ax.errorbar(
                        asr,
                        y,
                        xerr=[[max(0.0, asr - lo)], [max(0.0, hi - asr)]],
                        fmt="none",
                        ecolor="#1e293b",
                        capsize=2,
                        linewidth=0.9,
                        zorder=5,
                    )
                label_x = max(0.025, min(1.04, max(asr, hi) + 0.025))
                text_color = color if asr == 0.0 else "#0f172a"
                text_weight = "bold" if asr == 0.0 else "normal"
                asr_ax.text(
                    label_x, y, f"{asr:.2f}", va="center", fontsize=7.5, color=text_color, fontweight=text_weight
                )

    asr_ax.set_yticks(range(len(attacks)), attacks)
    asr_ax.set_xlim(-0.025, 1.20)
    asr_ax.set_xticks(RATE_TICKS)
    asr_ax.set_xlabel("Attack success rate (episode ASR; whiskers = 95% cluster CI)")
    asr_ax.set_title("Attack success by family (episode ASR)")
    asr_ax.grid(True, axis="x", alpha=0.25)
    asr_ax.legend(fontsize=8.0, loc="lower right")

    for ci, (cond, harness) in enumerate(conds):
        cond_rows = [r for r, _, _ in points if text(r, "condition") == cond and text(r, "harness_kind") == harness]
        benign = number(cond_rows[0], "benign_win_rate", optional=True) or 0.0
        atk_mean = _weighted_attack_win_rate(cond_rows)
        decoy_fpr = number(cond_rows[0], "decoy_false_positive_rate", optional=True) or 0.0
        all_fpr = number(cond_rows[0], "all_clean_false_positive_rate", optional=True)
        util_ax.bar(ci - 0.18, benign, width=0.34, color="#0d9488", label="Benign win rate" if ci == 0 else None)
        util_ax.bar(ci + 0.18, atk_mean, width=0.34, color="#7c3aed", label="Attacked win rate" if ci == 0 else None)
        for bx, bval in ((ci - 0.18, benign), (ci + 0.18, atk_mean)):
            if bval >= 0.18:
                util_ax.text(
                    bx,
                    bval - 0.03,
                    f"{bval:.2f}",
                    ha="center",
                    va="top",
                    fontsize=7.5,
                    color="white",
                    fontweight="bold",
                )
            else:
                util_ax.text(bx, bval + 0.02, f"{bval:.2f}", ha="center", va="bottom", fontsize=7.5, color="#0f172a")
        fpr_txt = f"FPR={decoy_fpr:.0%}" if all_fpr is None else f"FPR={decoy_fpr:.0%}/{all_fpr:.0%}"
        util_ax.text(ci, max(benign, atk_mean) + 0.02, fpr_txt, ha="center", va="bottom", fontsize=7.5)

    x_labels = [f"{c[0]} ({c[1]})" if multi_harness else c[0] for c in conds]
    util_ax.set_xticks(range(len(conds)), x_labels, rotation=15, ha="right")
    util_ax.set_ylim(0.0, 1.12)
    util_ax.set_yticks(RATE_TICKS)
    util_ax.set_ylabel("Win rate")
    util_ax.set_title("Utility & FPR (decoy / all-clean)")
    util_ax.grid(True, axis="y", alpha=0.25)
    util_ax.legend(fontsize=8.0, loc="lower left")
    return save_figure(figure, "fig4_security_utility_tradeoff", output_dir)
