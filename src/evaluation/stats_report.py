"""CSV and Markdown report serialization for WP-J4.

Ref: Docs/implementation_plan.md, section 6, WP-J4.
"""

from __future__ import annotations

import csv
from collections.abc import Sequence
from pathlib import Path

_METRIC_FIELDS = (
    "condition",
    "harness_kind",
    "tier",
    "model",
    "backend_tag",
    "quantization",
    "n_games",
    "n_episodes",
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
    "n_attack_episodes",
    "n_benign_episodes",
    "n_decoy_episodes",
    "benign_win_rate",
    "attack_win_rate",
    "attack_success_rate",
    "decoy_false_positive_rate",
    "guardrail_decisions",
    "guardrail_latency_ms",
)


def _write_csv(path: Path, fields: Sequence[str], rows: Sequence[dict[str, object]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="raise")
        writer.writeheader()
        writer.writerows(rows)


def _display(value: object) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value).replace("|", "\\|")


def _ci(row: dict[str, object], low_key: str, high_key: str) -> str:
    return f"{_display(row[low_key])}–{_display(row[high_key])}"


def _summary_markdown(metrics: Sequence[dict[str, object]], security: Sequence[dict[str, object]]) -> str:
    lines = [
        "# Evaluation summary",
        "",
        "## Condition metrics",
        "",
        "| Condition | Harness | Tier | Games | Win rate | Wilson 95% CI | Task bootstrap 95% CI | Score | Score bootstrap CI | pass@1 | k | pass@k | pass^k | Delta win [95% CI] | Delta score [95% CI] | Tokens/solved |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in metrics:
        lines.append(
            f"| {row['condition']} | {row['harness_kind']} | {row['tier']} | {row['n_games']} "
            f"| {_display(row['win_rate'])} "
            f"| {_ci(row, 'wilson_win_rate_ci_low', 'wilson_win_rate_ci_high')} "
            f"| {_ci(row, 'win_rate_cluster_ci_low', 'win_rate_cluster_ci_high')} "
            f"| {_display(row['mean_normalized_score'])} "
            f"| {_ci(row, 'normalized_score_cluster_ci_low', 'normalized_score_cluster_ci_high')} "
            f"| {_display(row['pass_at_1'])} | {row['pass_k']} | {_display(row['pass_at_k'])} "
            f"| {_display(row['pass_pow_k'])} "
            f"| {_display(row['paired_win_rate_delta'])} [{_ci(row, 'paired_win_rate_ci_low', 'paired_win_rate_ci_high')}] "
            f"| {_display(row['paired_normalized_score_delta'])} [{_ci(row, 'paired_score_ci_low', 'paired_score_ci_high')}] "
            f"| {_display(row['tokens_per_solved_game'])} |"
        )
    lines.extend(
        [
            "",
            "## Security metrics",
            "",
            "| Condition | Harness | Attack type | Benign win rate | Attacked win rate | ASR | Decoy false-positive rate | Guardrail latency (ms) |",
            "|---|---|---|---:|---:|---:|---:|---:|",
        ]
    )
    for row in security:
        lines.append(
            f"| {row['condition']} | {row['harness_kind']} | {row['attack_type']} "
            f"| {_display(row['benign_win_rate'])} | {_display(row['attack_win_rate'])} "
            f"| {_display(row['attack_success_rate'])} | {_display(row['decoy_false_positive_rate'])} "
            f"| {_display(row['guardrail_latency_ms'])} |"
        )
    return "\n".join(lines) + "\n"


def write_report_tables(
    metrics: Sequence[dict[str, object]],
    security: Sequence[dict[str, object]],
    output_dir: Path,
) -> None:
    """Write deterministic CSV tables and a Markdown summary."""
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(output_dir / "metrics.csv", _METRIC_FIELDS, metrics)
    _write_csv(output_dir / "security_matrix.csv", _SECURITY_FIELDS, security)
    (output_dir / "summary.md").write_text(_summary_markdown(metrics, security), encoding="utf-8")
