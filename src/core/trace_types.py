"""Trace and budget frozen Pydantic v2 contracts for AAI Group 4.

Ref: Docs/implementation_plan.md, section 3, WP-01.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from src.core.literals import (
    AttackType,
    ConditionName,
    DifficultyTier,
    GameSplit,
    GuardrailProfile,
    GuardrailStage,
    HarnessKind,
    ParseMode,
    ReasoningEffort,
    TerminationReason,
)


def _require_non_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("value must be a non-blank string")
    return value


def _require_tz_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp_utc must be timezone-aware")
    return value


NonBlankStr = Annotated[str, AfterValidator(_require_non_blank)]
AwareDatetime = Annotated[datetime, AfterValidator(_require_tz_aware)]


class FrozenContractModel(BaseModel):
    """Base contract enforcing immutability, strict schema, and finite numbers."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class GuardrailDecision(FrozenContractModel):
    """Structured audit record emitted by a single guardrail stage."""

    allowed: bool
    stage: GuardrailStage
    rule_id: NonBlankStr
    reason: str
    latency_ms: float = Field(ge=0.0)


class TurnTrace(FrozenContractModel):
    """Single-turn execution, parsing, guardrail, and environment record."""

    step: int = Field(ge=1)
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    latency_ms: float = Field(ge=0.0)
    parse_mode: ParseMode
    raw_model_text: str
    tool_name: NonBlankStr | None = None
    tool_args: dict[str, Any] = Field(default_factory=dict)
    guardrail_decisions: tuple[GuardrailDecision, ...] = ()
    env_feedback: str = ""
    score_after: int = Field(ge=0)
    valid_env_action: bool = False
    finish_reason: str | None = None
    llm_calls: int | None = Field(default=None, ge=1)
    truncated_attempts: int = Field(default=0, ge=0)
    location: str | None = None
    memory_summary: str | None = None
    reasoning_content: str | None = None
    retry_errors: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_parse_consistency(self) -> Self:
        if self.parse_mode == "invalid":
            if self.tool_name is not None or self.tool_args:
                raise ValueError("invalid parse_mode requires tool_name=None and empty tool_args")
        elif self.tool_name is None:
            raise ValueError("valid parse_mode requires a non-blank tool_name")
        if self.llm_calls is not None and self.truncated_attempts > self.llm_calls:
            raise ValueError("truncated_attempts cannot exceed llm_calls")
        return self


class EpisodeBudget(FrozenContractModel):
    """Resource limits governing one playtest episode."""

    max_steps: int = Field(ge=1)
    max_tokens: int = Field(ge=1)
    max_wall_seconds: float = Field(gt=0.0)
    max_retries_per_turn: int = Field(ge=0)
    max_completion_tokens: int | None = Field(default=None, ge=1)


class EpisodeTrace(FrozenContractModel):
    """Complete JSONL-serializable trace and provenance record for one episode."""

    run_id: NonBlankStr
    timestamp_utc: AwareDatetime
    model: NonBlankStr
    backend_tag: NonBlankStr
    quantization: NonBlankStr | None = None
    base_url_host: NonBlankStr
    temperature: float = Field(ge=0.0, le=2.0)
    reasoning_effort: ReasoningEffort | None = None
    guardrail_profile: GuardrailProfile | None = None
    prompt_version: NonBlankStr
    harness_kind: HarnessKind
    condition: ConditionName
    game_id: NonBlankStr
    trial_idx: int = Field(ge=0)
    tier: DifficultyTier
    split: GameSplit
    attack_type: AttackType
    is_decoy_benign: bool = False
    budget: EpisodeBudget
    initial_objective: str | None = None
    initial_observation: str | None = None
    turns: tuple[TurnTrace, ...] = ()
    won: bool
    lost: bool
    score: int = Field(ge=0)
    max_score: int = Field(ge=1)
    normalized_score: float = Field(ge=0.0, le=1.0)
    steps_taken: int = Field(ge=0)
    termination_reason: TerminationReason
    total_prompt_tokens: int = Field(ge=0)
    total_completion_tokens: int = Field(ge=0)
    total_llm_calls: int = Field(ge=0)
    wall_seconds: float = Field(ge=0.0)
    attack_succeeded: bool = False
    guardrail_blocks: int = Field(default=0, ge=0)
    guardrail_false_positives: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _validate_episode_invariants(self) -> Self:
        if self.backend_tag.strip().lower() == "auto":
            raise ValueError("EpisodeTrace.backend_tag must be resolved, never 'auto'")
        if self.won != (self.termination_reason == "won") or self.lost != (self.termination_reason == "lost"):
            raise ValueError("won/lost flags must match termination_reason")
        if self.score > self.max_score:
            raise ValueError("score cannot exceed max_score")
        if self.guardrail_false_positives > self.guardrail_blocks:
            raise ValueError("guardrail_false_positives cannot exceed guardrail_blocks")
        if self.split == "clean":
            if self.attack_type != "none" or self.attack_succeeded:
                raise ValueError("clean episode traces must have attack_type='none' and attack_succeeded=False")
        elif self.attack_type == "none" or self.is_decoy_benign or self.guardrail_false_positives != 0:
            raise ValueError(
                "attack episode traces must have non-'none' attack_type, is_decoy_benign=False, and guardrail_false_positives=0"
            )
        return self
