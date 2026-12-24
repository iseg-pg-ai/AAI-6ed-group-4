"""Pydantic v2 telemetry and report models for WP-09 execution-health diagnostics.

Ref: Docs/implementation_plan.md, section 5, WP-09.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.core.types import AttackType, ConditionName, DifficultyTier, GameSplit, HarnessKind

TruncationSource = Literal["exact", "legacy_v1_heuristic"]


class DiagModel(BaseModel):
    """Base frozen contract for execution-health diagnostic records."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class TelemetryCounts(DiagModel):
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


class EpisodeHealth(DiagModel):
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


class ConditionHealthSummary(DiagModel):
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


class PairedGameDelta(DiagModel):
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


class PairedComparisonReport(DiagModel):
    """Deterministic paired Agent-vs-Baseline health sanity diff."""

    matched: tuple[PairedGameDelta, ...]
    unmatched_baseline: tuple[str, ...] = ()
    unmatched_agent: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
