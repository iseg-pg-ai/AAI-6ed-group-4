"""Internal helpers for WP-J4 statistical condition aggregation.

Ref: Docs/implementation_plan.md, section 6, WP-J4.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence

from src.core.types import (
    ATTACK_TYPES,
    CONDITION_NAMES,
    DIFFICULTY_TIERS,
    GAME_SPLITS,
    HARNESS_KINDS,
    ConditionName,
    DifficultyTier,
    EpisodeBudget,
    EpisodeTrace,
    GameSplit,
    HarnessKind,
)
from src.evaluation.shard_store import ServingProvenanceKey, serving_provenance_key
from src.evaluation.stats import (
    compute_pass_at_k,
    compute_pass_pow_k,
    ensure_single_backend,
    paired_bootstrap_ci,
    task_clustered_bootstrap_ci,
    wilson_ci,
)

CONDITION_ORDER: dict[ConditionName, int] = {name: idx for idx, name in enumerate(CONDITION_NAMES)}
HARNESS_ORDER: dict[HarnessKind, int] = {name: idx for idx, name in enumerate(HARNESS_KINDS)}
SPLIT_ORDER: dict[GameSplit, int] = {name: idx for idx, name in enumerate(GAME_SPLITS)}
TIER_ORDER: dict[DifficultyTier, int] = {name: idx for idx, name in enumerate(DIFFICULTY_TIERS)}
ATTACK_ORDER: dict[str, int] = {name: idx for idx, name in enumerate(ATTACK_TYPES)}

_ConditionGroup = tuple[ConditionName, HarnessKind, GameSplit, DifficultyTier, ServingProvenanceKey]
_PairKey = tuple[HarnessKind, GameSplit, DifficultyTier, ServingProvenanceKey]


def group_by_game(traces: Sequence[EpisodeTrace]) -> dict[str, list[EpisodeTrace]]:
    """Group traces by game_id, rejecting duplicate (game_id, trial_idx) records."""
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


def mean_or_none(values: Sequence[float]) -> float | None:
    """Return arithmetic mean or None when empty."""
    return sum(values) / len(values) if values else None


def game_clustered_mean(
    per_game: Mapping[str, Sequence[EpisodeTrace]],
    selector: Callable[[EpisodeTrace], float],
) -> float | None:
    """Compute equal-weight mean of per-game means across game clusters."""
    if not per_game:
        return None
    game_means = [sum(selector(trace) for trace in games) / len(games) for games in per_game.values()]
    return sum(game_means) / len(game_means)


def _clean_zero(value: float) -> float:
    return 0.0 if abs(value) < 1e-12 else value


def _paired_deltas(
    per_game_groups: Mapping[_ConditionGroup, dict[str, list[EpisodeTrace]]],
) -> dict[_ConditionGroup, tuple[int, float, float, tuple[float, float], tuple[float, float]]]:
    baseline_keyed: dict[_PairKey, dict[str, list[EpisodeTrace]]] = {}
    for key, per_game in per_game_groups.items():
        condition, harness, split, tier, provenance = key
        if condition == "baseline":
            baseline_keyed[(harness, split, tier, provenance)] = per_game

    paired: dict[_ConditionGroup, tuple[int, float, float, tuple[float, float], tuple[float, float]]] = {}
    for key, current in per_game_groups.items():
        condition, harness, split, tier, provenance = key
        baseline = baseline_keyed.get((harness, split, tier, provenance))
        if condition == "baseline" or baseline is None:
            continue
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
        w_lo, w_hi = paired_bootstrap_ci(win_deltas)
        s_lo, s_hi = paired_bootstrap_ci(score_deltas)
        paired[key] = (
            len(common_games),
            _clean_zero(sum(win_deltas) / len(win_deltas)),
            _clean_zero(sum(score_deltas) / len(score_deltas)),
            (_clean_zero(w_lo), _clean_zero(w_hi)),
            (_clean_zero(s_lo), _clean_zero(s_hi)),
        )
    return paired


def collect_comparability_warnings(traces: Sequence[EpisodeTrace]) -> list[str]:
    """Emit [WARN] strings when a (condition, harness) mixes configs or has llm_error traces."""
    grouped: dict[tuple[ConditionName, HarnessKind], list[EpisodeTrace]] = defaultdict(list)
    for trace in traces:
        grouped[(trace.condition, trace.harness_kind)].append(trace)

    warnings: list[str] = []
    for (condition, harness), group in sorted(
        grouped.items(),
        key=lambda item: (CONDITION_ORDER[item[0][0]], HARNESS_ORDER[item[0][1]]),
    ):
        configs: set[tuple[float, str, EpisodeBudget]] = {
            (round(trace.temperature, 6), trace.prompt_version, trace.budget) for trace in group
        }
        if len(configs) > 1:
            warnings.append(
                f"[WARN] {condition} ({harness}): pooled {len(configs)} distinct (temperature, prompt_version, budget) configs."
            )
        llm_errors = sum(trace.termination_reason == "llm_error" for trace in group)
        if llm_errors > 0:
            warnings.append(
                f"[WARN] {condition} ({harness}): {llm_errors}/{len(group)} episodes ended in llm_error (retained in ITT denominators)."
            )
    all_temps = {round(trace.temperature, 6) for trace in traces}
    if len(all_temps) > 1:
        warnings.append(f"[WARN] Cross-group temperature mismatch detected across pooled traces: {sorted(all_temps)}.")
    return warnings


def aggregate_condition_metrics(
    traces: Sequence[EpisodeTrace],
    *,
    allow_mixed_backends: bool = False,
) -> list[dict[str, object]]:
    """Aggregate outcome, reliability, efficiency, and paired metrics by condition/harness/split/tier."""
    if not allow_mixed_backends:
        ensure_single_backend(traces)
    grouped: dict[_ConditionGroup, list[EpisodeTrace]] = defaultdict(list)
    for trace in traces:
        key = (trace.condition, trace.harness_kind, trace.split, trace.tier, serving_provenance_key(trace))
        grouped[key].append(trace)

    per_game_groups = {key: group_by_game(group_traces) for key, group_traces in grouped.items()}
    paired = _paired_deltas(per_game_groups)
    sorted_keys = sorted(
        grouped,
        key=lambda k: (CONDITION_ORDER[k[0]], HARNESS_ORDER[k[1]], SPLIT_ORDER[k[2]], TIER_ORDER[k[3]], repr(k[4])),
    )
    rows: list[dict[str, object]] = []
    for key in sorted_keys:
        condition, harness, split, tier, provenance = key
        group_traces = grouped[key]
        per_game = per_game_groups[key]
        win_scores = [sum(trace.won for trace in games) / len(games) for games in per_game.values()]
        normalized_scores = [sum(trace.normalized_score for trace in games) / len(games) for games in per_game.values()]
        wins_by_game = [[trace.won for trace in games] for games in per_game.values()]
        pass_k = min(map(len, wins_by_game))
        pass_at_1 = sum(compute_pass_at_k(wins, 1) for wins in wins_by_game) / len(wins_by_game)
        pass_at_k = sum(compute_pass_at_k(wins, pass_k) for wins in wins_by_game) / len(wins_by_game)
        pass_pow_k = sum(compute_pass_pow_k(wins, pass_k) for wins in wins_by_game) / len(wins_by_game)
        win_ci = task_clustered_bootstrap_ci(win_scores)
        score_ci = task_clustered_bootstrap_ci(normalized_scores)
        wilson = (
            wilson_ci(sum(int(games[0].won) for games in per_game.values()), len(win_scores))
            if all(len(games) == 1 for games in per_game.values())
            else None
        )
        solved_games = sum(any(wins) for wins in wins_by_game)
        solved_episodes = sum(trace.won for trace in group_traces)
        n_llm_errors = sum(trace.termination_reason == "llm_error" for trace in group_traces)
        total_tokens_sum = sum(trace.total_prompt_tokens + trace.total_completion_tokens for trace in group_traces)
        pair_stats = paired.get(key)
        latency_values = [turn.latency_ms for trace in group_traces for turn in trace.turns]
        rows.append(
            {
                "condition": condition,
                "harness_kind": harness,
                "split": split,
                "tier": tier,
                "model": provenance[0],
                "backend_tag": provenance[1],
                "quantization": provenance[2],
                "n_games": len(per_game),
                "n_episodes": len(group_traces),
                "n_llm_errors": n_llm_errors,
                "llm_error_rate": n_llm_errors / len(group_traces),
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
                "solved_episodes": solved_episodes,
                "mean_prompt_tokens": game_clustered_mean(per_game, lambda t: float(t.total_prompt_tokens)),
                "mean_completion_tokens": game_clustered_mean(per_game, lambda t: float(t.total_completion_tokens)),
                "mean_total_tokens": game_clustered_mean(
                    per_game, lambda t: float(t.total_prompt_tokens + t.total_completion_tokens)
                ),
                "mean_llm_calls": game_clustered_mean(per_game, lambda t: float(t.total_llm_calls)),
                "mean_wall_seconds": game_clustered_mean(per_game, lambda t: t.wall_seconds),
                "mean_turn_latency_ms": mean_or_none(latency_values),
                "tokens_per_solved_game": total_tokens_sum / solved_episodes if solved_episodes else None,
                "paired_games": pair_stats[0] if pair_stats else 0,
                "paired_win_rate_delta": pair_stats[1] if pair_stats else None,
                "paired_win_rate_ci_low": pair_stats[3][0] if pair_stats else None,
                "paired_win_rate_ci_high": pair_stats[3][1] if pair_stats else None,
                "paired_normalized_score_delta": pair_stats[2] if pair_stats else None,
                "paired_score_ci_low": pair_stats[4][0] if pair_stats else None,
                "paired_score_ci_high": pair_stats[4][1] if pair_stats else None,
                "n_won": sum(trace.termination_reason == "won" for trace in group_traces),
                "n_lost": sum(trace.termination_reason == "lost" for trace in group_traces),
                "n_quit_tool": sum(trace.termination_reason == "quit_tool" for trace in group_traces),
                "n_step_budget": sum(trace.termination_reason == "step_budget" for trace in group_traces),
                "n_token_budget": sum(trace.termination_reason == "token_budget" for trace in group_traces),
                "n_time_budget": sum(trace.termination_reason == "time_budget" for trace in group_traces),
            }
        )
    return rows
