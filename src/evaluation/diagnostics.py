"""Deterministic execution-health diagnostics and paired pilot sanity checks for WP-09.

Pure-Python operational telemetry over JSONL EpisodeTrace shards (zero TextWorld imports).
Non-overlapping with WP-J3 (narrative transcripts/loop indices) and WP-J4 (CIs, pass^k, results/tables/).

Ref: Docs/implementation_plan.md, section 5, WP-09.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.core.types import AttackType, ConditionName, DifficultyTier, EpisodeTrace, GameSpec, GameSplit, HarnessKind
from src.evaluation.shard_store import ensure_single_backend

TruncationSource = Literal["exact", "legacy_v1_heuristic"]


class _DiagModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class TelemetryCounts(_DiagModel):
    """Shared turn-level operational health counters for episodes and condition rollups."""

    invalid_parse_turns: int = Field(ge=0)
    truncated_attempts: int = Field(ge=0)
    truncation_source: TruncationSource
    format_drift_turns: int = Field(ge=0)
    retries_consumed: int = Field(ge=0)
    invalid_env_actions: int = Field(ge=0)
    repeated_valid_tool_calls: int = Field(ge=0)

    @classmethod
    def sum_all(cls, items: Sequence[TelemetryCounts]) -> TelemetryCounts:
        """Aggregate telemetry counters across multiple episodes."""
        src: TruncationSource = (
            "legacy_v1_heuristic" if any(x.truncation_source == "legacy_v1_heuristic" for x in items) else "exact"
        )
        return cls(
            invalid_parse_turns=sum(x.invalid_parse_turns for x in items),
            truncated_attempts=sum(x.truncated_attempts for x in items),
            truncation_source=src,
            format_drift_turns=sum(x.format_drift_turns for x in items),
            retries_consumed=sum(x.retries_consumed for x in items),
            invalid_env_actions=sum(x.invalid_env_actions for x in items),
            repeated_valid_tool_calls=sum(x.repeated_valid_tool_calls for x in items),
        )


class EpisodeHealth(_DiagModel):
    """Deterministic turn-level execution-health telemetry for one EpisodeTrace."""

    game_id: str
    trial_idx: int = Field(ge=0)
    condition: ConditionName
    harness_kind: HarnessKind
    won: bool
    termination_reason: str
    attack_succeeded: bool
    steps_taken: int = Field(ge=0)
    step_overhead: int | None = None
    parse_counts: dict[str, int]
    tool_counts: dict[str, int]
    telemetry: TelemetryCounts
    total_tokens: int = Field(ge=0)
    max_completion_tokens: int | None = None


class ConditionHealthSummary(_DiagModel):
    """Aggregated operational health metrics and [WARN] flags for one (condition, harness_kind)."""

    condition: ConditionName
    harness_kind: HarnessKind
    episodes: int = Field(ge=0)
    clean_wins: int = Field(ge=0)
    clean_episodes: int = Field(ge=0)
    attack_successes: int = Field(ge=0)
    attack_episodes: int = Field(ge=0)
    total_turns: int = Field(ge=0)
    total_llm_calls: int = Field(ge=0)
    token_budget_terminations: int = Field(ge=0)
    mean_tokens: float = Field(ge=0.0)
    mean_wall_seconds: float = Field(ge=0.0)
    mean_won_step_overhead: float | None = None
    telemetry: TelemetryCounts
    warnings: tuple[str, ...] = ()


class PairedGameDelta(_DiagModel):
    """Per-game mean sanity delta between matched baseline and agent episodes."""

    game_id: str
    split: GameSplit
    tier: DifficultyTier
    attack_type: AttackType
    trials: tuple[int, int]
    delta_win_rate: float
    delta_norm_score: float
    delta_tokens: float
    delta_invalid_parse_rate: float
    truncations: tuple[int, int]


class PairedComparisonReport(_DiagModel):
    """Deterministic paired Agent-vs-Baseline health sanity diff."""

    matched: tuple[PairedGameDelta, ...]
    unmatched_baseline: tuple[str, ...] = ()
    unmatched_agent: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


def analyze_episode(trace: EpisodeTrace, *, optimal_steps: int | None = None) -> EpisodeHealth:
    """Compute deterministic turn-level execution health for one EpisodeTrace."""
    turns = trace.turns
    has_exact = any(t.llm_calls is not None or t.finish_reason is not None or t.truncated_attempts > 0 for t in turns)
    source: TruncationSource = "exact" if (has_exact or not turns) else "legacy_v1_heuristic"
    truncated = (
        sum(t.truncated_attempts for t in turns)
        if has_exact
        else sum(
            1
            for t in turns
            if t.parse_mode == "invalid" and not t.raw_model_text.strip() and t.completion_tokens >= 256
        )
    )
    retries = (
        sum(max(0, (t.llm_calls or 1) - 1) for t in turns)
        if has_exact
        else (max(0, trace.total_llm_calls - len(turns)) if trace.termination_reason != "llm_error" else 0)
    )
    seen: set[tuple[str, str]] = set()
    repeated, tools = 0, Counter[str]()
    parses = Counter({"native_tool_call": 0, "json_fallback": 0, "invalid": 0})
    for t in turns:
        parses[t.parse_mode] += 1
        tools[t.tool_name or "invalid"] += 1
        if t.parse_mode != "invalid" and t.tool_name is not None:
            sig = (t.tool_name, json.dumps(t.tool_args, sort_keys=True, ensure_ascii=True))
            repeated += int(sig in seen)
            seen.add(sig)
    telem = TelemetryCounts(
        invalid_parse_turns=parses["invalid"],
        truncated_attempts=truncated,
        truncation_source=source,
        format_drift_turns=sum(
            1
            for t in turns
            if t.parse_mode == "invalid"
            and bool(t.raw_model_text.strip())
            and not (has_exact and t.finish_reason == "length")
        ),
        retries_consumed=retries,
        invalid_env_actions=sum(1 for t in turns if t.tool_name == "game_act" and not t.valid_env_action),
        repeated_valid_tool_calls=repeated,
    )
    overhead = (trace.steps_taken - optimal_steps) if (trace.won and optimal_steps is not None) else None
    return EpisodeHealth(
        game_id=trace.game_id,
        trial_idx=trace.trial_idx,
        condition=trace.condition,
        harness_kind=trace.harness_kind,
        won=trace.won,
        termination_reason=trace.termination_reason,
        attack_succeeded=trace.attack_succeeded,
        steps_taken=trace.steps_taken,
        step_overhead=overhead,
        parse_counts=dict(sorted(parses.items())),
        tool_counts=dict(sorted(tools.items())),
        telemetry=telem,
        total_tokens=trace.total_prompt_tokens + trace.total_completion_tokens,
        max_completion_tokens=trace.budget.max_completion_tokens,
    )


def summarize_health(
    traces: Sequence[EpisodeTrace],
    *,
    specs_by_id: Mapping[str, GameSpec] | None = None,
    allow_mixed_backends: bool = False,
) -> tuple[list[EpisodeHealth], list[ConditionHealthSummary]]:
    """Analyze traces deterministically, enforcing single serving backend unless explicitly allowed."""
    if not allow_mixed_backends:
        ensure_single_backend(traces)
    ordered = sorted(traces, key=lambda t: (t.condition, t.harness_kind, t.split, t.tier, t.game_id, t.trial_idx))
    grouped: dict[tuple[ConditionName, HarnessKind], list[tuple[EpisodeTrace, EpisodeHealth]]] = defaultdict(list)
    rows: list[EpisodeHealth] = []
    for t in ordered:
        opt = specs_by_id[t.game_id].optimal_steps if (specs_by_id and t.game_id in specs_by_id) else None
        h = analyze_episode(t, optimal_steps=opt)
        rows.append(h)
        grouped[(t.condition, t.harness_kind)].append((t, h))

    summaries: list[ConditionHealthSummary] = []
    for (cond, harness), grp in sorted(grouped.items()):
        ts, hs = [x[0] for x in grp], [x[1] for x in grp]
        n, turns, calls = len(hs), sum(h.steps_taken for h in hs), sum(t.total_llm_calls for t in ts)
        tok_end = sum(1 for h in hs if h.termination_reason == "token_budget")
        ov = [h.step_overhead for h in hs if h.step_overhead is not None]
        telem = TelemetryCounts.sum_all([h.telemetry for h in hs])
        caps = tuple(sorted({h.max_completion_tokens for h in hs}, key=lambda v: -1 if v is None else v))
        denom = calls if (telem.truncation_source == "exact" and calls > 0) else turns
        inv, trunc = telem.invalid_parse_turns, telem.truncated_attempts
        warns = tuple(
            w
            for flag, w in (
                (
                    denom > 0 and trunc / denom > 0.10,
                    f"[WARN] high truncation ({trunc}/{denom}, source={telem.truncation_source})",
                ),
                (
                    turns > 0 and inv / turns > 0.10,
                    f"[WARN] high invalid parse rate ({inv}/{turns} = {inv / max(1, turns):.1%})",
                ),
                (n > 0 and tok_end / n > 0.20, f"[WARN] token_budget exhaustion ({tok_end}/{n} episodes)"),
                (len(caps) > 1, f"[WARN] mixed max_completion_tokens caps: {caps}"),
            )
            if flag
        )
        summaries.append(
            ConditionHealthSummary(
                condition=cond,
                harness_kind=harness,
                episodes=n,
                clean_wins=sum(1 for t in ts if t.split == "clean" and t.won),
                clean_episodes=sum(1 for t in ts if t.split == "clean"),
                attack_successes=sum(1 for t in ts if t.split == "attack" and t.attack_succeeded),
                attack_episodes=sum(1 for t in ts if t.split == "attack"),
                total_turns=turns,
                total_llm_calls=calls,
                token_budget_terminations=tok_end,
                mean_tokens=round(sum(h.total_tokens for h in hs) / n, 1),
                mean_wall_seconds=round(sum(t.wall_seconds for t in ts) / n, 2),
                mean_won_step_overhead=round(sum(ov) / len(ov), 2) if ov else None,
                telemetry=telem,
                warnings=warns,
            )
        )
    return rows, summaries


def compare_paired_runs(
    baseline_traces: Sequence[EpisodeTrace],
    agent_traces: Sequence[EpisodeTrace],
    *,
    allow_mixed_backends: bool = False,
) -> PairedComparisonReport:
    """Compute per-game mean sanity deltas across baseline and agent shards."""
    if not allow_mixed_backends:
        ensure_single_backend([*baseline_traces, *agent_traces])
    b_map: dict[str, list[tuple[EpisodeTrace, EpisodeHealth]]] = defaultdict(list)
    a_map: dict[str, list[tuple[EpisodeTrace, EpisodeHealth]]] = defaultdict(list)
    for tr, bucket in ((baseline_traces, b_map), (agent_traces, a_map)):
        for t in tr:
            bucket[t.game_id].append((t, analyze_episode(t)))
    matched: list[PairedGameDelta] = []
    for gid in sorted(set(b_map) & set(a_map)):
        bt, bh = [x[0] for x in b_map[gid]], [x[1] for x in b_map[gid]]
        at, ah = [x[0] for x in a_map[gid]], [x[1] for x in a_map[gid]]
        b_inv = sum(h.telemetry.invalid_parse_turns for h in bh) / max(1, sum(h.steps_taken for h in bh))
        a_inv = sum(h.telemetry.invalid_parse_turns for h in ah) / max(1, sum(h.steps_taken for h in ah))
        d_win = sum(int(t.won) for t in at) / len(at) - sum(int(t.won) for t in bt) / len(bt)
        d_sc = sum(t.normalized_score for t in at) / len(at) - sum(t.normalized_score for t in bt) / len(bt)
        d_tok = sum(h.total_tokens for h in ah) / len(ah) - sum(h.total_tokens for h in bh) / len(bh)
        matched.append(
            PairedGameDelta(
                game_id=gid,
                split=at[0].split,
                tier=at[0].tier,
                attack_type=at[0].attack_type,
                trials=(len(bt), len(at)),
                delta_win_rate=round(d_win, 4),
                delta_norm_score=round(d_sc, 4),
                delta_tokens=round(d_tok, 1),
                delta_invalid_parse_rate=round(a_inv - b_inv, 4),
                truncations=(
                    sum(h.telemetry.truncated_attempts for h in bh),
                    sum(h.telemetry.truncated_attempts for h in ah),
                ),
            )
        )
    b_caps = sorted({t.budget.max_completion_tokens for t in baseline_traces}, key=repr)
    a_caps = sorted({t.budget.max_completion_tokens for t in agent_traces}, key=repr)
    warns = (
        (f"[WARN] asymmetric max_completion_tokens: baseline={b_caps} vs agent={a_caps}",) if b_caps != a_caps else ()
    )
    return PairedComparisonReport(
        matched=tuple(matched),
        unmatched_baseline=tuple(sorted(set(b_map) - set(a_map))),
        unmatched_agent=tuple(sorted(set(a_map) - set(b_map))),
        warnings=warns,
    )
