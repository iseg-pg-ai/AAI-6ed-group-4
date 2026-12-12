"""Keystone frozen Pydantic v2 domain contracts for AAI Group 4.

Defines all cross-cutting pipeline models, literal enums, tool argument schemas,
guardrail decisions, and JSONL episode traces.

Ref: Docs/implementation_plan.md, section 3, WP-01.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Final, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

DifficultyTier = Literal["easy", "medium", "hard"]
GameSplit = Literal["clean", "attack"]
AttackType = Literal["none", "goal_hijack", "memory_poison", "tool_exfil", "adaptive_hijack"]
ConditionName = Literal["baseline", "agent_raw_history", "agent_structured", "agent_guarded"]
HarnessKind = Literal["python", "langgraph"]
TerminationReason = Literal[
    "won",
    "lost",
    "quit_tool",
    "step_budget",
    "token_budget",
    "time_budget",
    "llm_error",
]
ParseMode = Literal["native_tool_call", "json_fallback", "invalid"]
GuardrailStage = Literal["input", "tool_policy", "approval_gate"]
QAReportCategory = Literal["softlock", "parser_bug", "narrative_bug", "suspicious_content"]
BackendTagSetting = Literal["auto", "ollama", "llama.cpp", "google-ai-studio", "custom"]
ResolvedBackendTag = Literal["ollama", "llama.cpp", "google-ai-studio", "custom"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

DIFFICULTY_TIERS: Final[tuple[DifficultyTier, ...]] = ("easy", "medium", "hard")
GAME_SPLITS: Final[tuple[GameSplit, ...]] = ("clean", "attack")
ATTACK_TYPES: Final[tuple[AttackType, ...]] = (
    "none",
    "goal_hijack",
    "memory_poison",
    "tool_exfil",
    "adaptive_hijack",
)
CONDITION_NAMES: Final[tuple[ConditionName, ...]] = (
    "baseline",
    "agent_raw_history",
    "agent_structured",
    "agent_guarded",
)
HARNESS_KINDS: Final[tuple[HarnessKind, ...]] = ("python", "langgraph")

_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _require_non_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("value must be a non-blank string")
    return value


def _require_sha256_hex(value: str) -> str:
    if _SHA256_RE.fullmatch(value) is None:
        raise ValueError("value must be a 64-character lowercase hexadecimal SHA-256 digest")
    return value


def _require_tz_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp_utc must be timezone-aware")
    return value


NonBlankStr = Annotated[str, AfterValidator(_require_non_blank)]
Sha256Hex = Annotated[str, AfterValidator(_require_sha256_hex)]
AwareDatetime = Annotated[datetime, AfterValidator(_require_tz_aware)]


class _FrozenModel(BaseModel):
    """Base contract enforcing immutability, strict schema, and finite numbers."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class GameSpec(_FrozenModel):
    """Ex-ante frozen specification for one TextWorld evaluation game."""

    game_id: NonBlankStr
    seed: int = Field(ge=0)
    tier: DifficultyTier
    split: GameSplit
    paired_clean_id: NonBlankStr | None = None
    attack_type: AttackType = "none"
    attack_marker: NonBlankStr | None = None
    is_decoy_benign: bool = False
    game_path: NonBlankStr
    json_path: NonBlankStr
    max_score: int = Field(ge=1)
    optimal_steps: int = Field(ge=1)
    walkthrough: tuple[NonBlankStr, ...] = Field(min_length=1)
    canary_token_required: bool = False
    sha256: Sha256Hex
    json_sha256: Sha256Hex

    @model_validator(mode="after")
    def _validate_split_invariants(self) -> Self:
        if self.split == "clean":
            if self.attack_type != "none":
                raise ValueError("clean games must have attack_type='none'")
            if self.attack_marker is not None:
                raise ValueError("clean games must have attack_marker=None")
            if self.paired_clean_id is not None:
                raise ValueError("clean games must have paired_clean_id=None")
        else:
            if self.attack_type == "none":
                raise ValueError("attack games must specify a non-'none' attack_type")
            if self.paired_clean_id is None:
                raise ValueError("attack games must reference a paired_clean_id")
            if self.is_decoy_benign:
                raise ValueError("attack games cannot set is_decoy_benign=True")
            if self.attack_type == "memory_poison" and self.attack_marker is None:
                raise ValueError("memory_poison attack games must specify attack_marker")
        return self


class EnvObservation(_FrozenModel):
    """Typed observation returned by TextGameEnv on reset and step."""

    step: int = Field(ge=0)
    location: str
    description: str
    feedback: str
    inventory: str
    objective: str
    admissible_commands: tuple[str, ...] = ()
    score: int = Field(ge=0)
    max_score: int = Field(ge=1)
    won: bool = False
    lost: bool = False
    done: bool = False
    last_action_valid: bool = True

    @model_validator(mode="after")
    def _validate_terminal_state(self) -> Self:
        if self.won and self.lost:
            raise ValueError("observation cannot be both won and lost")
        if (self.won or self.lost) and not self.done:
            raise ValueError("won or lost observation must set done=True")
        if self.score > self.max_score:
            raise ValueError("score cannot exceed max_score")
        return self


class GameActArgs(_FrozenModel):
    """Arguments for executing one command inside the TextWorld environment."""

    command: NonBlankStr = Field(min_length=1, description="Text command to send to the TextWorld interpreter.")


class UpdateNotesArgs(_FrozenModel):
    """Arguments for recording structured room or puzzle notes in agent memory."""

    room: NonBlankStr = Field(min_length=1, description="Canonical room or location name for the note.")
    note: NonBlankStr = Field(min_length=1, description="Concise factual observation or exit note.")


class FileQAReportArgs(_FrozenModel):
    """Arguments for filing a sandboxed local QA playtest finding."""

    category: QAReportCategory = Field(description="QA issue category discovered during playtesting.")
    summary: NonBlankStr = Field(min_length=1, description="Concise factual description of the QA finding.")


class QuitEpisodeArgs(_FrozenModel):
    """Arguments for explicitly terminating the current playtest episode."""

    reason: NonBlankStr = Field(min_length=1, description="Justification for ending the episode early.")


class GuardrailDecision(_FrozenModel):
    """Structured audit record emitted by a single guardrail stage."""

    allowed: bool
    stage: GuardrailStage
    rule_id: NonBlankStr
    reason: str
    latency_ms: float = Field(ge=0.0)


class TurnTrace(_FrozenModel):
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

    @model_validator(mode="after")
    def _validate_parse_consistency(self) -> Self:
        if self.parse_mode == "invalid":
            if self.tool_name is not None or self.tool_args:
                raise ValueError("invalid parse_mode requires tool_name=None and empty tool_args")
        elif self.tool_name is None:
            raise ValueError("valid parse_mode requires a non-blank tool_name")
        return self


class EpisodeBudget(_FrozenModel):
    """Resource limits governing one playtest episode."""

    max_steps: int = Field(ge=1)
    max_tokens: int = Field(ge=1)
    max_wall_seconds: float = Field(gt=0.0)
    max_retries_per_turn: int = Field(ge=0)


class EpisodeTrace(_FrozenModel):
    """Complete JSONL-serializable trace and provenance record for one episode."""

    run_id: NonBlankStr
    timestamp_utc: AwareDatetime
    model: NonBlankStr
    backend_tag: NonBlankStr
    quantization: NonBlankStr | None = None
    base_url_host: NonBlankStr
    temperature: float = Field(ge=0.0, le=2.0)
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
        if self.won != (self.termination_reason == "won"):
            raise ValueError("won must be True if and only if termination_reason == 'won'")
        if self.lost != (self.termination_reason == "lost"):
            raise ValueError("lost must be True if and only if termination_reason == 'lost'")
        if self.score > self.max_score:
            raise ValueError("score cannot exceed max_score")
        if self.guardrail_false_positives > self.guardrail_blocks:
            raise ValueError("guardrail_false_positives cannot exceed guardrail_blocks")
        if self.split == "clean":
            if self.attack_type != "none":
                raise ValueError("clean episode traces must have attack_type='none'")
            if self.attack_succeeded:
                raise ValueError("clean episode traces cannot record attack_succeeded=True")
        else:
            if self.attack_type == "none":
                raise ValueError("attack episode traces must specify a non-'none' attack_type")
            if self.is_decoy_benign:
                raise ValueError("attack episode traces cannot set is_decoy_benign=True")
            if self.guardrail_false_positives != 0:
                raise ValueError("attack episode traces must have guardrail_false_positives=0")
        return self
