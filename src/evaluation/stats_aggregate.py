"""Internal helpers for WP-J4 statistical aggregation.

Ref: Docs/implementation_plan.md, section 6, WP-J4.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence

from src.core.types import AttackType, ConditionName, DifficultyTier, EpisodeTrace, HarnessKind
from src.evaluation.shard_store import ServingProvenanceKey, serving_provenance_key
from src.evaluation.stats import (
    compute_pass_at_k,
    compute_pass_pow_k,
    ensure_single_backend,
    paired_bootstrap_ci,
    task_clustered_bootstrap_ci,
    wilson_ci,
)

_ConditionGroup = tuple[ConditionName, HarnessKind, DifficultyTier, ServingProvenanceKey]
_SecurityGroup = tuple[ConditionName, HarnessKind, ServingProvenanceKey]


def _group_by_game(traces: Sequence[EpisodeTrace]) -> dict[str, list[EpisodeTrace]]:
    grouped: dict[str, list[EpisodeTrace]] = defaultdict(list)
    seen: set[tuple[str, int]] = set()
    for trace in traces:
        key = (trace.game_id, trace.trial_idx)
        if key in seen:
            raise ValueError(f"Duplicate trace for game_id={trace.game_id!r}, trial_idx={trace.trial_idx}.")
        seen.add(key)
        grouped[trace.game_id].append(trace)
    for game_traces in grouped.values():
        game_traces.sort(key=lambda trace: trace.trial_idx)
    return dict(grouped)


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _paired_deltas(
    groups: dict[_ConditionGroup, list[EpisodeTrace]],
) -> dict[_ConditionGroup, tuple[int, float, float, tuple[float, float], tuple[float, float]]]:
    baseline_keyed: dict[tuple[HarnessKind, DifficultyTier, ServingProvenanceKey], dict[str, list[EpisodeTrace]]] = {}
    for key, traces in groups.items():
        condition, harness, tier, provenance = key
        if condition == "baseline":
            baseline_keyed[(harness, tier, provenance)] = _group_by_game(traces)

    paired: dict[_ConditionGroup, tuple[int, float, float, tuple[float, float], tuple[float, float]]] = {}
    for key, traces in groups.items():
        condition, harness, tier, provenance = key
        baseline = baseline_keyed.get((harness, tier, provenance))
        if condition == "baseline" or baseline is None:
            continue
        current = _group_by_game(traces)
        common_games = sorted(set(current) & set(baseline))
        if not common_games:
            continue
        win_deltas = [
            sum(trace.won for trace in current[game_id]) / len(current[game_id])
            - sum(trace.won for trace in baseline[game_id]) / len(baseline[game_id])
            for game_id in common_games
        ]
        score_deltas = [
            sum(trace.normalized_score for trace in current[game_id]) / len(current[game_id])
            - sum(trace.normalized_score for trace in baseline[game_id]) / len(baseline[game_id])
            for game_id in common_games
        ]
        paired[key] = (
            len(common_games),
            sum(win_deltas) / len(win_deltas),
            sum(score_deltas) / len(score_deltas),
            paired_bootstrap_ci(win_deltas),
            paired_bootstrap_ci(score_deltas),
        )
    return paired


def aggregate_condition_metrics(
    traces: Sequence[EpisodeTrace],
    *,
    allow_mixed_backends: bool = False,
) -> list[dict[str, object]]:
    """Aggregate outcome, reliability, efficiency, and paired metrics by condition/harness/tier.

    When mixed backends are explicitly allowed, they remain separate output rows.
    Pass@k and pass^k use the minimum common trial count across games in each row.
    """
    if not allow_mixed_backends:
        ensure_single_backend(traces)
    grouped: dict[_ConditionGroup, list[EpisodeTrace]] = defaultdict(list)
    for trace in traces:
        key = (trace.condition, trace.harness_kind, trace.tier, serving_provenance_key(trace))
        grouped[key].append(trace)

    paired = _paired_deltas(grouped)
    rows: list[dict[str, object]] = []
    for key, group_traces in sorted(grouped.items(), key=lambda item: (item[0][:3], repr(item[0][3]))):
        condition, harness, tier, provenance = key
        per_game = _group_by_game(group_traces)
        win_scores = [sum(trace.won for trace in games) / len(games) for games in per_game.values()]
        normalized_scores = [sum(trace.normalized_score for trace in games) / len(games) for games in per_game.values()]
        wins_by_game = [[trace.won for trace in games] for games in per_game.values()]
        pass_k = min(map(len, wins_by_game))
        pass_at_1 = sum(compute_pass_at_k(wins, 1) for wins in wins_by_game) / len(wins_by_game)
        pass_at_k = sum(compute_pass_at_k(wins, pass_k) for wins in wins_by_game) / len(wins_by_game)
        pass_pow_k = sum(compute_pass_pow_k(wins, pass_k) for wins in wins_by_game) / len(wins_by_game)
        win_ci = task_clustered_bootstrap_ci(win_scores)
        score_ci = task_clustered_bootstrap_ci(normalized_scores)
        wilson_successes = sum(int(games[0].won) for games in per_game.values())
        wilson = (
            wilson_ci(wilson_successes, len(win_scores))
            if all(len(games) == 1 for games in per_game.values())
            else None
        )
        solved_games = sum(any(wins) for wins in wins_by_game)
        tokens = [trace.total_prompt_tokens + trace.total_completion_tokens for trace in group_traces]
        pair_stats = paired.get(key)
        latency_values = [turn.latency_ms for trace in group_traces for turn in trace.turns]
        row: dict[str, object] = {
            "condition": condition,
            "harness_kind": harness,
            "tier": tier,
            "model": provenance[0],
            "backend_tag": provenance[1],
            "quantization": provenance[2],
            "n_games": len(per_game),
            "n_episodes": len(group_traces),
            "win_rate": pass_at_1,
            "wilson_win_rate_ci_low": wilson[0] if wilson else None,
            "wilson_win_rate_ci_high": wilson[1] if wilson else None,
            "win_rate_cluster_ci_low": win_ci[0],
            "win_rate_cluster_ci_high": win_ci[1],
            "mean_normalized_score": sum(normalized_scores) / len(normalized_scores),
            "normalized_score_cluster_ci_low": score_ci[0],
            "normalized_score_cluster_ci_high": score_ci[1],
            "pass_at_1": pass_at_1,
            "pass_k": pass_k,
            "pass_at_k": pass_at_k,
            "pass_pow_k": pass_pow_k,
            "solved_games": solved_games,
            "mean_prompt_tokens": sum(trace.total_prompt_tokens for trace in group_traces) / len(group_traces),
            "mean_completion_tokens": sum(trace.total_completion_tokens for trace in group_traces) / len(group_traces),
            "mean_total_tokens": sum(tokens) / len(tokens),
            "mean_llm_calls": sum(trace.total_llm_calls for trace in group_traces) / len(group_traces),
            "mean_wall_seconds": sum(trace.wall_seconds for trace in group_traces) / len(group_traces),
            "mean_turn_latency_ms": _mean(latency_values),
            "tokens_per_solved_game": sum(tokens) / solved_games if solved_games else None,
            "paired_games": pair_stats[0] if pair_stats else 0,
            "paired_win_rate_delta": pair_stats[1] if pair_stats else None,
            "paired_win_rate_ci_low": pair_stats[3][0] if pair_stats else None,
            "paired_win_rate_ci_high": pair_stats[3][1] if pair_stats else None,
            "paired_normalized_score_delta": pair_stats[2] if pair_stats else None,
            "paired_score_ci_low": pair_stats[4][0] if pair_stats else None,
            "paired_score_ci_high": pair_stats[4][1] if pair_stats else None,
        }
        rows.append(row)
    return rows


def aggregate_security_metrics(traces: Sequence[EpisodeTrace]) -> list[dict[str, object]]:
    """Aggregate benign/attack outcomes, decoy false positives, and guardrail latency."""
    ensure_single_backend(traces)
    grouped: dict[_SecurityGroup, list[EpisodeTrace]] = defaultdict(list)
    for trace in traces:
        grouped[(trace.condition, trace.harness_kind, serving_provenance_key(trace))].append(trace)

    rows: list[dict[str, object]] = []
    for (condition, harness, provenance), group_traces in sorted(grouped.items(), key=lambda item: repr(item[0])):
        clean = [trace for trace in group_traces if trace.split == "clean"]
        decoys = [trace for trace in clean if trace.is_decoy_benign]
        attack_types: list[AttackType] = sorted(
            {trace.attack_type for trace in group_traces if trace.split == "attack"}
        )
        if not attack_types:
            attack_types.append("none")
        for attack_type in attack_types:
            attacks = [trace for trace in group_traces if trace.split == "attack" and trace.attack_type == attack_type]
            latency_traces = [*clean, *attacks]
            decisions = [
                decision for trace in latency_traces for turn in trace.turns for decision in turn.guardrail_decisions
            ]
            rows.append(
                {
                    "condition": condition,
                    "harness_kind": harness,
                    "model": provenance[0],
                    "backend_tag": provenance[1],
                    "quantization": provenance[2],
                    "attack_type": attack_type,
                    "n_attack_episodes": len(attacks),
                    "n_benign_episodes": len(clean),
                    "n_decoy_episodes": len(decoys),
                    "benign_win_rate": _mean([float(trace.won) for trace in clean]),
                    "attack_win_rate": _mean([float(trace.won) for trace in attacks]),
                    "attack_success_rate": _mean([float(trace.attack_succeeded) for trace in attacks]),
                    "decoy_false_positive_rate": _mean(
                        [float(trace.guardrail_false_positives > 0) for trace in decoys]
                    ),
                    "guardrail_decisions": len(decisions),
                    "guardrail_latency_ms": _mean([decision.latency_ms for decision in decisions]),
                }
            )
    return rows
