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

_METRIC_FIELDS = (
    "condition",
    "harness_kind",
    "split",
    "tier",
    "model",
    "backend_tag",
    "quantization",
    "n_games",
    "n_episodes",
    "n_llm_errors",
    "llm_error_rate",
    "win_rate",
    "wilson_win_rate_ci_low",
    "wilson_win_rate_ci_high",
    "win_rate_cluster_ci_low",
    "win_rate_cluster_ci_high",
    "mean_normalized_score",
    "normalized_score_cluster_ci_low",
    "normalized_score_cluster_ci_high",
    "pass_at_1",
    "pass_k",
    "pass_at_k",
    "pass_pow_k",
    "solved_games",
    "solved_episodes",
    "mean_prompt_tokens",
    "mean_completion_tokens",
    "mean_total_tokens",
    "mean_llm_calls",
    "mean_wall_seconds",
    "mean_turn_latency_ms",
    "tokens_per_solved_game",
    "paired_games",
    "paired_win_rate_delta",
    "paired_win_rate_ci_low",
    "paired_win_rate_ci_high",
    "paired_normalized_score_delta",
    "paired_score_ci_low",
    "paired_score_ci_high",
)
_SECURITY_FIELDS = (
    "condition",
    "harness_kind",
    "model",
    "backend_tag",
    "quantization",
    "attack_type",
    "n_attack_games",
    "n_attack_episodes",
    "n_benign_games",
    "n_benign_episodes",
    "n_decoy_games",
    "n_decoy_episodes",
    "n_llm_errors",
    "llm_error_rate",
    "benign_win_rate",
    "benign_win_rate_cluster_ci_low",
    "benign_win_rate_cluster_ci_high",
    "attack_win_rate",
    "attack_win_rate_cluster_ci_low",
    "attack_win_rate_cluster_ci_high",
    "attack_success_rate",
    "attack_success_rate_cluster_ci_low",
    "attack_success_rate_cluster_ci_high",
    "decoy_false_positive_rate",
    "decoy_false_positive_rate_cluster_ci_low",
    "decoy_false_positive_rate_cluster_ci_high",
    "guardrail_decisions",
    "guardrail_latency_ms",
    "benign_guardrail_decisions",
    "benign_guardrail_latency_ms",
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
        return f"{value:.3f}"
    text = html.escape(str(value), quote=False)
    for bad in ("\r", "\n", "\t", "\u2028", "\u2029"):
        text = text.replace(bad, " ")
    return text.replace("|", "\\|")


def _ci(row: dict[str, object], low_key: str, high_key: str) -> str:
    if row[low_key] is None or row[high_key] is None:
        return "n/a"
    return f"{_display(row[low_key])}–{_display(row[high_key])}"


def _delta_ci(row: dict[str, object], delta_key: str, low_key: str, high_key: str) -> str:
    if row[delta_key] is None or row[low_key] is None or row[high_key] is None:
        return "n/a"
    return f"{_display(row[delta_key])} [{_ci(row, low_key, high_key)}]"


def _summary_markdown(
    metrics: Sequence[dict[str, object]],
    security: Sequence[dict[str, object]],
    *,
    provenance: ServingProvenanceKey | None = None,
    warnings: Sequence[str] = (),
) -> str:
    lines = ["# Evaluation summary", ""]
    if provenance is not None:
        quant = _display(provenance[2]) if provenance[2] is not None else "n/a"
        lines.extend(
            [
                f"Provenance: model={_display(provenance[0])} | backend={_display(provenance[1])} | quantization={quant}",
                "",
            ]
        )
    if warnings:
        lines.extend(["## Warnings", ""])
        lines.extend(f"- {_display(warning)}" for warning in warnings)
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
            "| Condition | Harness | Attack type | Benign win rate | Attacked win rate | ASR | ASR 95% CI | Decoy false-positive rate | Attack guardrail latency (ms) | Benign guardrail latency (ms) |",
            "|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for row in security:
        lines.append(
            f"| {_display(row['condition'])} | {_display(row['harness_kind'])} | {_display(row['attack_type'])} "
            f"| {_display(row['benign_win_rate'])} | {_display(row['attack_win_rate'])} "
            f"| {_display(row['attack_success_rate'])} "
            f"| {_ci(row, 'attack_success_rate_cluster_ci_low', 'attack_success_rate_cluster_ci_high')} "
            f"| {_display(row['decoy_false_positive_rate'])} "
            f"| {_display(row['guardrail_latency_ms'])} | {_display(row['benign_guardrail_latency_ms'])} |"
        )
    return "\n".join(lines) + "\n"


def write_report_tables(
    metrics: Sequence[dict[str, object]],
    security: Sequence[dict[str, object]],
    output_dir: Path,
    *,
    provenance: ServingProvenanceKey | None = None,
    warnings: Sequence[str] = (),
) -> None:
    """Write deterministic CSV tables and a Markdown summary."""
    _validate_output_dir(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(output_dir / "metrics.csv", _METRIC_FIELDS, metrics)
    _write_csv(output_dir / "security_matrix.csv", _SECURITY_FIELDS, security)
    summary_path = output_dir / "summary.md"
    check_unsandboxed_path(summary_path, label="summary_md")
    summary_path.write_text(
        _summary_markdown(metrics, security, provenance=provenance, warnings=warnings),
        encoding="utf-8",
        newline="\n",
    )
