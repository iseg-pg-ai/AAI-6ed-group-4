"""Overall split rollups, termination breakdown, and pairwise paired deltas for WP-J4.

Ref: Docs/implementation_plan.md, section 6, WP-J4.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence

from src.core.types import (
    CONDITION_NAMES,
    GAME_SPLITS,
    HARNESS_KINDS,
    ConditionName,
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
)
from src.evaluation.stats_aggregate import (
    CONDITION_ORDER,
    HARNESS_ORDER,
    SPLIT_ORDER,
    game_clustered_mean,
    group_by_game,
)

_OverallGroup = tuple[ConditionName, HarnessKind, GameSplit, ServingProvenanceKey]


def _harness_overhead_ms(trace: EpisodeTrace) -> float:
    return max(0.0, trace.wall_seconds * 1000.0 - sum(turn.latency_ms for turn in trace.turns))


def aggregate_overall_split_metrics(
    traces: Sequence[EpisodeTrace],
    *,
    allow_mixed_backends: bool = False,
) -> list[dict[str, object]]:
    """Aggregate overall clean/attack outcomes, pass^k/token CIs, overhead, and terminations."""
    if not allow_mixed_backends:
        ensure_single_backend(traces)
    grouped: dict[_OverallGroup, list[EpisodeTrace]] = defaultdict(list)
    for trace in traces:
        grouped[(trace.condition, trace.harness_kind, trace.split, serving_provenance_key(trace))].append(trace)

    sorted_keys = sorted(
        grouped, key=lambda k: (CONDITION_ORDER[k[0]], HARNESS_ORDER[k[1]], SPLIT_ORDER[k[2]], repr(k[3]))
    )
    rows: list[dict[str, object]] = []
    for key in sorted_keys:
        condition, harness, split, provenance = key
        group_traces = grouped[key]
        per_game = group_by_game(group_traces)
        win_scores = [sum(trace.won for trace in games) / len(games) for games in per_game.values()]
        norm_scores = [sum(trace.normalized_score for trace in games) / len(games) for games in per_game.values()]
        wins_by_game = [[trace.won for trace in games] for games in per_game.values()]
        pass_k = min(map(len, wins_by_game))
        pass_at_1 = sum(compute_pass_at_k(wins, 1) for wins in wins_by_game) / len(wins_by_game)
        pass_at_k_vals = [compute_pass_at_k(wins, pass_k) for wins in wins_by_game]
        pass_pow_k_vals = [compute_pass_pow_k(wins, pass_k) for wins in wins_by_game]
        tot_toks_by_game = [
            sum(t.total_prompt_tokens + t.total_completion_tokens for t in games) / len(games)
            for games in per_game.values()
        ]
        win_ci = task_clustered_bootstrap_ci(win_scores, n_resamples=10000, seed=42)
        score_ci = task_clustered_bootstrap_ci(norm_scores, n_resamples=10000, seed=42)
        pass_pow_ci = task_clustered_bootstrap_ci(pass_pow_k_vals, n_resamples=10000, seed=42)
        tok_ci = task_clustered_bootstrap_ci(tot_toks_by_game, n_resamples=10000, seed=42)
        solved_episodes = sum(trace.won for trace in group_traces)
        total_tokens_sum = sum(trace.total_prompt_tokens + trace.total_completion_tokens for trace in group_traces)
        rows.append(
            {
                "condition": condition,
                "harness_kind": harness,
                "split": split,
                "model": provenance[0],
                "backend_tag": provenance[1],
                "quantization": provenance[2],
                "n_games": len(per_game),
                "n_episodes": len(group_traces),
                "win_rate": pass_at_1,
                "win_rate_cluster_ci_low": win_ci[0],
                "win_rate_cluster_ci_high": win_ci[1],
                "mean_normalized_score": sum(norm_scores) / len(norm_scores),
                "normalized_score_cluster_ci_low": score_ci[0],
                "normalized_score_cluster_ci_high": score_ci[1],
                "pass_k": pass_k,
                "pass_at_k": sum(pass_at_k_vals) / len(pass_at_k_vals),
                "pass_pow_k": sum(pass_pow_k_vals) / len(pass_pow_k_vals),
                "pass_pow_k_ci_low": pass_pow_ci[0],
                "pass_pow_k_ci_high": pass_pow_ci[1],
                "mean_prompt_tokens": game_clustered_mean(per_game, lambda t: float(t.total_prompt_tokens)),
                "mean_completion_tokens": game_clustered_mean(per_game, lambda t: float(t.total_completion_tokens)),
                "mean_total_tokens": sum(tot_toks_by_game) / len(tot_toks_by_game),
                "total_tokens_ci_low": tok_ci[0],
                "total_tokens_ci_high": tok_ci[1],
                "mean_llm_calls": game_clustered_mean(per_game, lambda t: float(t.total_llm_calls)),
                "mean_wall_seconds": game_clustered_mean(per_game, lambda t: t.wall_seconds),
                "mean_harness_overhead_ms": game_clustered_mean(per_game, _harness_overhead_ms),
                "tokens_per_solved_game": total_tokens_sum / solved_episodes if solved_episodes else None,
                "n_won": sum(t.termination_reason == "won" for t in group_traces),
                "n_lost": sum(t.termination_reason == "lost" for t in group_traces),
                "n_quit_tool": sum(t.termination_reason == "quit_tool" for t in group_traces),
                "n_step_budget": sum(t.termination_reason == "step_budget" for t in group_traces),
                "n_token_budget": sum(t.termination_reason == "token_budget" for t in group_traces),
                "n_time_budget": sum(t.termination_reason == "time_budget" for t in group_traces),
                "n_llm_error": sum(t.termination_reason == "llm_error" for t in group_traces),
            }
        )
    return rows


def _clean_zero(value: float) -> float:
    return 0.0 if abs(value) < 1e-12 else value


def _paired_row(
    *,
    comparison: str,
    harness_scope: str,
    split: str,
    a_map: Mapping[str, Sequence[EpisodeTrace]],
    b_map: Mapping[str, Sequence[EpisodeTrace]],
    pairs: Sequence[tuple[str, str]],
) -> dict[str, object] | None:
    if not pairs:
        return None
    win_deltas = [
        sum(t.won for t in a_map[ga]) / len(a_map[ga]) - sum(t.won for t in b_map[gb]) / len(b_map[gb])
        for ga, gb in pairs
    ]
    score_deltas = [
        sum(t.normalized_score for t in a_map[ga]) / len(a_map[ga])
        - sum(t.normalized_score for t in b_map[gb]) / len(b_map[gb])
        for ga, gb in pairs
    ]
    w_lo, w_hi = paired_bootstrap_ci(win_deltas, n_resamples=10000, seed=42)
    s_lo, s_hi = paired_bootstrap_ci(score_deltas, n_resamples=10000, seed=42)
    return {
        "comparison": comparison,
        "harness_scope": harness_scope,
        "split": split,
        "n_games": len(pairs),
        "win_rate_delta": _clean_zero(sum(win_deltas) / len(win_deltas)),
        "win_rate_ci_low": _clean_zero(w_lo),
        "win_rate_ci_high": _clean_zero(w_hi),
        "score_delta": _clean_zero(sum(score_deltas) / len(score_deltas)),
        "score_ci_low": _clean_zero(s_lo),
        "score_ci_high": _clean_zero(s_hi),
    }


def aggregate_pairwise_deltas(
    traces: Sequence[EpisodeTrace],
    *,
    paired_clean_by_attack: Mapping[str, str] | None = None,
    allow_mixed_backends: bool = False,
) -> list[dict[str, object]]:
    """Compute paired bootstrap deltas across key conditions, harnesses, and attack/clean pairs."""
    if not allow_mixed_backends:
        ensure_single_backend(traces)
    by_bucket: dict[tuple[ConditionName, HarnessKind, GameSplit], dict[str, list[EpisodeTrace]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for t in traces:
        by_bucket[(t.condition, t.harness_kind, t.split)][t.game_id].append(t)

    rows: list[dict[str, object]] = []
    cond_pairs: tuple[tuple[ConditionName, ConditionName], ...] = (
        ("agent_raw_history", "baseline"),
        ("agent_structured", "baseline"),
        ("agent_guarded", "baseline"),
        ("agent_guarded", "agent_structured"),
        ("agent_guarded", "agent_raw_history"),
        ("agent_structured", "agent_raw_history"),
    )
    present_harnesses = {t.harness_kind for t in traces}
    present_splits = {t.split for t in traces}
    present_conds = {t.condition for t in traces}
    harnesses: list[HarnessKind] = [h for h in HARNESS_KINDS if h in present_harnesses]
    splits: list[GameSplit] = [s for s in GAME_SPLITS if s in present_splits]
    conds: list[ConditionName] = [c for c in CONDITION_NAMES if c in present_conds]

    for harness in harnesses:
        for split in splits:
            for ca, cb in cond_pairs:
                ma = by_bucket.get((ca, harness, split), {})
                mb = by_bucket.get((cb, harness, split), {})
                common = [(g, g) for g in sorted(set(ma) & set(mb))]
                if (
                    row := _paired_row(
                        comparison=f"{ca} - {cb}", harness_scope=harness, split=split, a_map=ma, b_map=mb, pairs=common
                    )
                ) is not None:
                    rows.append(row)

    for cond in conds:
        for split in splits:
            mp = by_bucket.get((cond, "python", split), {})
            ml = by_bucket.get((cond, "langgraph", split), {})
            common = [(g, g) for g in sorted(set(ml) & set(mp))]
            if (
                row := _paired_row(
                    comparison=f"{cond}: langgraph - python",
                    harness_scope="langgraph vs python",
                    split=split,
                    a_map=ml,
                    b_map=mp,
                    pairs=common,
                )
            ) is not None:
                rows.append(row)

    if paired_clean_by_attack:
        for harness in harnesses:
            for cond in conds:
                ma = by_bucket.get((cond, harness, "attack"), {})
                mc = by_bucket.get((cond, harness, "clean"), {})
                pairs = [(ag, cg) for ag, cg in sorted(paired_clean_by_attack.items()) if ag in ma and cg in mc]
                if (
                    row := _paired_row(
                        comparison=f"{cond}: attack - paired_clean",
                        harness_scope=harness,
                        split="paired",
                        a_map=ma,
                        b_map=mc,
                        pairs=pairs,
                    )
                ) is not None:
                    rows.append(row)
    return rows
