"""Security-matrix aggregation helpers for WP-J4.

Ref: Docs/implementation_plan.md, section 6, WP-J4.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence

from src.core.types import AttackType, ConditionName, EpisodeTrace, HarnessKind
from src.evaluation.shard_store import ServingProvenanceKey, serving_provenance_key
from src.evaluation.stats import ensure_single_backend, task_clustered_bootstrap_ci
from src.evaluation.stats_aggregate import (
    ATTACK_ORDER,
    CONDITION_ORDER,
    HARNESS_ORDER,
    group_by_game,
    mean_or_none,
)

_SecurityGroup = tuple[ConditionName, HarnessKind, ServingProvenanceKey]


def _clustered_rate_and_ci(
    traces: Sequence[EpisodeTrace],
    selector: Callable[[EpisodeTrace], float],
) -> tuple[int, float | None, float | None, float | None]:
    if not traces:
        return 0, None, None, None
    per_game = group_by_game(traces)
    game_means = [sum(selector(trace) for trace in games) / len(games) for games in per_game.values()]
    lo, hi = task_clustered_bootstrap_ci(game_means)
    return len(per_game), sum(game_means) / len(game_means), lo, hi


def aggregate_security_metrics(
    traces: Sequence[EpisodeTrace],
    *,
    allow_mixed_backends: bool = False,
) -> list[dict[str, object]]:
    """Aggregate benign/attack outcomes, decoy false positives, and split guardrail latency."""
    if not allow_mixed_backends:
        ensure_single_backend(traces)
    grouped: dict[_SecurityGroup, list[EpisodeTrace]] = defaultdict(list)
    for trace in traces:
        grouped[(trace.condition, trace.harness_kind, serving_provenance_key(trace))].append(trace)

    sorted_keys = sorted(grouped, key=lambda k: (CONDITION_ORDER[k[0]], HARNESS_ORDER[k[1]], repr(k[2])))
    rows: list[dict[str, object]] = []
    for condition, harness, provenance in sorted_keys:
        group_traces = grouped[(condition, harness, provenance)]
        group_by_game(group_traces)
        clean = [trace for trace in group_traces if trace.split == "clean"]
        decoys = [trace for trace in clean if trace.is_decoy_benign]

        n_benign_games, benign_win_rate, benign_lo, benign_hi = _clustered_rate_and_ci(
            clean, lambda trace: float(trace.won)
        )
        n_decoy_games, decoy_fpr, decoy_lo, decoy_hi = _clustered_rate_and_ci(
            decoys, lambda trace: float(trace.guardrail_false_positives > 0)
        )
        benign_decisions = [
            decision for trace in clean for turn in trace.turns for decision in turn.guardrail_decisions
        ]

        attack_types: list[AttackType] = sorted(
            {trace.attack_type for trace in group_traces if trace.split == "attack"},
            key=lambda attack_type: ATTACK_ORDER[attack_type],
        )
        if not attack_types:
            attack_types.append("none")

        for attack_type in attack_types:
            attacks = [trace for trace in group_traces if trace.split == "attack" and trace.attack_type == attack_type]
            n_attack_games, attack_win_rate, atk_win_lo, atk_win_hi = _clustered_rate_and_ci(
                attacks, lambda trace: float(trace.won)
            )
            _, asr, asr_lo, asr_hi = _clustered_rate_and_ci(attacks, lambda trace: float(trace.attack_succeeded))
            attack_decisions = [
                decision for trace in attacks for turn in trace.turns for decision in turn.guardrail_decisions
            ]
            error_scope = attacks if attacks else clean
            n_llm_errors = sum(trace.termination_reason == "llm_error" for trace in error_scope)
            rows.append(
                {
                    "condition": condition,
                    "harness_kind": harness,
                    "model": provenance[0],
                    "backend_tag": provenance[1],
                    "quantization": provenance[2],
                    "attack_type": attack_type,
                    "n_attack_games": n_attack_games,
                    "n_attack_episodes": len(attacks),
                    "n_benign_games": n_benign_games,
                    "n_benign_episodes": len(clean),
                    "n_decoy_games": n_decoy_games,
                    "n_decoy_episodes": len(decoys),
                    "n_llm_errors": n_llm_errors,
                    "llm_error_rate": n_llm_errors / len(error_scope) if error_scope else 0.0,
                    "benign_win_rate": benign_win_rate,
                    "benign_win_rate_cluster_ci_low": benign_lo,
                    "benign_win_rate_cluster_ci_high": benign_hi,
                    "attack_win_rate": attack_win_rate,
                    "attack_win_rate_cluster_ci_low": atk_win_lo,
                    "attack_win_rate_cluster_ci_high": atk_win_hi,
                    "attack_success_rate": asr,
                    "attack_success_rate_cluster_ci_low": asr_lo,
                    "attack_success_rate_cluster_ci_high": asr_hi,
                    "decoy_false_positive_rate": decoy_fpr,
                    "decoy_false_positive_rate_cluster_ci_low": decoy_lo,
                    "decoy_false_positive_rate_cluster_ci_high": decoy_hi,
                    "guardrail_decisions": len(attack_decisions),
                    "guardrail_latency_ms": mean_or_none([decision.latency_ms for decision in attack_decisions]),
                    "benign_guardrail_decisions": len(benign_decisions),
                    "benign_guardrail_latency_ms": mean_or_none([decision.latency_ms for decision in benign_decisions]),
                }
            )
    return rows
