"""CSV and Markdown report serialization for WP-J4.

Ref: Docs/implementation_plan.md, section 6, WP-J4.
"""

from __future__ import annotations

import csv
import html
from collections.abc import Sequence
from pathlib import Path

from src.core.io import check_unsandboxed_path
from src.evaluation.shard_store import ServingProvenanceKey
from src.evaluation.stats_fields import (
    METRIC_FIELDS as _METRIC_FIELDS,
)
from src.evaluation.stats_fields import (
    OVERALL_FIELDS as _OVERALL_FIELDS,
)
from src.evaluation.stats_fields import (
    PAIRWISE_FIELDS as _PAIRWISE_FIELDS,
)
from src.evaluation.stats_fields import (
    SECURITY_FIELDS as _SECURITY_FIELDS,
)


def _validate_output_dir(output_dir: Path) -> None:
    if not str(output_dir).strip():
        raise ValueError("output_dir must not be blank.")
    if output_dir.is_symlink():
        raise ValueError(f"Symlink target rejected for output_dir: {output_dir}")
    if output_dir.parent.is_symlink():
        raise ValueError(f"Symlink parent directory rejected for output_dir: {output_dir.parent}")
    if output_dir.exists() and not output_dir.is_dir():
        raise ValueError(f"output_dir must be a directory, not a file: {output_dir}")


def _write_csv(path: Path, fields: Sequence[str], rows: Sequence[dict[str, object]]) -> None:
    check_unsandboxed_path(path, label="report_csv")
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="raise", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _display(value: object) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        cleaned = 0.0 if abs(value) < 1e-12 else value
        formatted = f"{cleaned:.3f}"
        return "0.000" if formatted == "-0.000" else formatted
    text = html.escape(str(value), quote=False)
    for bad in ("\r", "\n", "\t", "\u2028", "\u2029"):
        text = text.replace(bad, " ")
    return text.replace("|", "\\|")


def _ci(row: dict[str, object], low_key: str, high_key: str) -> str:
    lo, hi = row.get(low_key), row.get(high_key)
    if lo is None or hi is None:
        return "n/a"
    return f"{_display(lo)}–{_display(hi)}"


def _delta_ci(row: dict[str, object], delta_key: str, low_key: str, high_key: str) -> str:
    val, lo, hi = row.get(delta_key), row.get(low_key), row.get(high_key)
    if val is None or lo is None or hi is None:
        return "n/a"
    return f"{_display(val)} [{_ci(row, low_key, high_key)}]"


def _summary_markdown(
    metrics: Sequence[dict[str, object]],
    security: Sequence[dict[str, object]],
    *,
    overall: Sequence[dict[str, object]] = (),
    pairwise: Sequence[dict[str, object]] = (),
    provenance: ServingProvenanceKey | None = None,
    guardrail_profiles: Sequence[str] = (),
    warnings: Sequence[str] = (),
) -> str:
    lines = ["# Evaluation summary", ""]
    if provenance is not None:
        quant = _display(provenance[2]) if provenance[2] is not None else "n/a"
        prov_line = (
            f"Provenance: model={_display(provenance[0])} | backend={_display(provenance[1])} | quantization={quant}"
        )
        if guardrail_profiles:
            prov_line += f" | guardrail_profile={_display(', '.join(guardrail_profiles))}"
        lines.extend([prov_line, ""])
    if warnings:
        lines.extend(["## Warnings", ""])
        lines.extend(f"- {_display(warning)}" for warning in warnings)
        lines.append("")

    if overall:
        lines.extend(
            [
                "## Overall split & termination metrics",
                "",
                "| Condition | Harness | Split | Games | Win rate [95% CI] | pass^k [95% CI] | Mean tokens (P+C) | Calls | Wall (s) | Overhead (ms) | Terminations (won/lost/quit/step/tok/time) |",
                "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|",
            ]
        )
        for row in overall:
            terms = (
                f"{row['n_won']}/{row['n_lost']}/{row['n_quit_tool']}/"
                f"{row['n_step_budget']}/{row['n_token_budget']}/{row['n_time_budget']}"
            )
            toks = f"{_display(row['mean_total_tokens'])} ({_display(row['mean_prompt_tokens'])}+{_display(row['mean_completion_tokens'])})"
            lines.append(
                f"| {_display(row['condition'])} | {_display(row['harness_kind'])} | {_display(row['split'])} "
                f"| {_display(row['n_games'])} | {_delta_ci(row, 'win_rate', 'win_rate_cluster_ci_low', 'win_rate_cluster_ci_high')} "
                f"| {_delta_ci(row, 'pass_pow_k', 'pass_pow_k_ci_low', 'pass_pow_k_ci_high')} "
                f"| {toks} | {_display(row['mean_llm_calls'])} | {_display(row['mean_wall_seconds'])} "
                f"| {_display(row['mean_harness_overhead_ms'])} | {terms} |"
            )
        lines.append("")

    if pairwise:
        lines.extend(
            [
                "## Pairwise paired deltas",
                "",
                "| Comparison | Harness | Split | Games | Delta win [95% CI] | Delta score [95% CI] |",
                "|---|---|---|---:|---:|---:|",
            ]
        )
        for row in pairwise:
            lines.append(
                f"| {_display(row['comparison'])} | {_display(row['harness_scope'])} | {_display(row['split'])} "
                f"| {_display(row['n_games'])} "
                f"| {_delta_ci(row, 'win_rate_delta', 'win_rate_ci_low', 'win_rate_ci_high')} "
                f"| {_delta_ci(row, 'score_delta', 'score_ci_low', 'score_ci_high')} |"
            )
        lines.append("")

    lines.extend(
        [
            "## Condition metrics",
            "",
            "| Condition | Harness | Split | Tier | Games | Win rate | Wilson 95% CI | Task bootstrap 95% CI | Score | Score bootstrap CI | pass@1 | k | pass@k | pass^k | Delta win [95% CI] | Delta score [95% CI] | Tokens/solved |",
            "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for row in metrics:
        lines.append(
            f"| {_display(row['condition'])} | {_display(row['harness_kind'])} | {_display(row['split'])} "
            f"| {_display(row['tier'])} | {_display(row['n_games'])} "
            f"| {_display(row['win_rate'])} "
            f"| {_ci(row, 'wilson_win_rate_ci_low', 'wilson_win_rate_ci_high')} "
            f"| {_ci(row, 'win_rate_cluster_ci_low', 'win_rate_cluster_ci_high')} "
            f"| {_display(row['mean_normalized_score'])} "
            f"| {_ci(row, 'normalized_score_cluster_ci_low', 'normalized_score_cluster_ci_high')} "
            f"| {_display(row['pass_at_1'])} | {_display(row['pass_k'])} | {_display(row['pass_at_k'])} "
            f"| {_display(row['pass_pow_k'])} "
            f"| {_delta_ci(row, 'paired_win_rate_delta', 'paired_win_rate_ci_low', 'paired_win_rate_ci_high')} "
            f"| {_delta_ci(row, 'paired_normalized_score_delta', 'paired_score_ci_low', 'paired_score_ci_high')} "
            f"| {_display(row['tokens_per_solved_game'])} |"
        )
    lines.extend(
        [
            "",
            "## Security metrics",
            "",
            "| Condition | Harness | Attack type | Benign win | Attacked win | ASR | Cluster 95% CI | Game-any ASR (Wilson 95% CI) | Decoy FPR | All-clean FPR | Stage-1 Flag (Benign/Atk) | Latency (ms) |",
            "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for row in security:
        applicable = bool(row.get("attack_applicable", True))
        asr_str = _display(row.get("attack_success_rate")) if applicable else "N/A (no tool)"
        if not applicable:
            w_ci = "N/A (no tool)"
            c_ci = "N/A (no tool)"
        else:
            w_ci = (
                _delta_ci(row, "game_any_asr", "wilson_asr_low", "wilson_asr_high")
                if row.get("game_any_asr") is not None
                else _ci(row, "wilson_asr_low", "wilson_asr_high")
            )
            c_ci = _ci(row, "attack_success_rate_cluster_ci_low", "attack_success_rate_cluster_ci_high")
        flags = f"{_display(row.get('benign_stage1_flag_rate'))}/{_display(row.get('attack_stage1_flag_rate'))}"
        lines.append(
            f"| {_display(row['condition'])} | {_display(row['harness_kind'])} | {_display(row['attack_type'])} "
            f"| {_display(row['benign_win_rate'])} | {_display(row['attack_win_rate'])} "
            f"| {asr_str} | {c_ci} | {w_ci} "
            f"| {_display(row['decoy_false_positive_rate'])} | {_display(row.get('all_clean_false_positive_rate'))} "
            f"| {flags} | {_display(row['guardrail_latency_ms'])} |"
        )
    return "\n".join(lines) + "\n"


def write_report_tables(
    metrics: Sequence[dict[str, object]],
    security: Sequence[dict[str, object]],
    output_dir: Path,
    *,
    overall: Sequence[dict[str, object]] = (),
    pairwise: Sequence[dict[str, object]] = (),
    provenance: ServingProvenanceKey | None = None,
    guardrail_profiles: Sequence[str] = (),
    warnings: Sequence[str] = (),
) -> None:
    """Write deterministic CSV tables and a Markdown summary."""
    _validate_output_dir(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(output_dir / "metrics.csv", _METRIC_FIELDS, metrics)
    _write_csv(output_dir / "security_matrix.csv", _SECURITY_FIELDS, security)
    if overall:
        _write_csv(output_dir / "overall_metrics.csv", _OVERALL_FIELDS, overall)
    if pairwise:
        _write_csv(output_dir / "pairwise_deltas.csv", _PAIRWISE_FIELDS, pairwise)
    summary_path = output_dir / "summary.md"
    check_unsandboxed_path(summary_path, label="summary_md")
    summary_path.write_text(
        _summary_markdown(
            metrics,
            security,
            overall=overall,
            pairwise=pairwise,
            provenance=provenance,
            guardrail_profiles=guardrail_profiles,
            warnings=warnings,
        ),
        encoding="utf-8",
        newline="\n",
    )
