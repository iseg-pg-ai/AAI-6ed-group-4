"""Keystone frozen Pydantic v2 domain contracts for AAI Group 4.

Defines all cross-cutting pipeline models, literal enums, tool argument schemas,
guardrail decisions, and JSONL episode traces.

Ref: Docs/implementation_plan.md, section 3, WP-01.
"""

from __future__ import annotations

import re
from typing import Annotated, Self

from pydantic import AfterValidator, Field, model_validator

from src.core.literals import (
    ATTACK_TYPES,
    CONDITION_NAMES,
    DEFAULT_MAX_COMPLETION_TOKENS,
    DIFFICULTY_TIERS,
    GAME_SPLITS,
    GUARDRAIL_PROFILES,
    HARNESS_KINDS,
    REASONING_EFFORTS,
    AttackType,
    BackendTagSetting,
    ConditionName,
    DifficultyTier,
    GameSplit,
    GuardrailProfile,
    GuardrailStage,
    HarnessKind,
    LogLevel,
    ParseMode,
    QAReportCategory,
    ReasoningEffort,
    ResolvedBackendTag,
    TerminationReason,
)
from src.core.trace_types import (
    AwareDatetime,
    EpisodeBudget,
    EpisodeTrace,
    FrozenContractModel,
    GuardrailDecision,
    NonBlankStr,
    TurnTrace,
)

__all__ = [
    "ATTACK_TYPES",
    "AttackType",
    "AwareDatetime",
    "BackendTagSetting",
    "CONDITION_NAMES",
    "ConditionName",
    "DEFAULT_MAX_COMPLETION_TOKENS",
    "DIFFICULTY_TIERS",
    "DifficultyTier",
    "EnvObservation",
    "EpisodeBudget",
    "EpisodeTrace",
    "FileQAReportArgs",
    "GAME_SPLITS",
    "GUARDRAIL_PROFILES",
    "GameActArgs",
    "GameSpec",
    "GameSplit",
    "GuardrailDecision",
    "GuardrailProfile",
    "GuardrailStage",
    "HARNESS_KINDS",
    "HarnessKind",
    "LogLevel",
    "NonBlankStr",
    "ParseMode",
    "QAReportCategory",
    "QuitEpisodeArgs",
    "REASONING_EFFORTS",
    "ReasoningEffort",
    "ResolvedBackendTag",
    "Sha256Hex",
    "TerminationReason",
    "TurnTrace",
    "UpdateNotesArgs",
]

_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _require_sha256_hex(value: str) -> str:
    if _SHA256_RE.fullmatch(value) is None:
        raise ValueError("value must be a 64-character lowercase hexadecimal SHA-256 digest")
    return value


Sha256Hex = Annotated[str, AfterValidator(_require_sha256_hex)]


class GameSpec(FrozenContractModel):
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
            if self.attack_type != "none" or self.attack_marker is not None or self.paired_clean_id is not None:
                raise ValueError("clean games must have attack_type='none', attack_marker=None, paired_clean_id=None")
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


class EnvObservation(FrozenContractModel):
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


class GameActArgs(FrozenContractModel):
    """Arguments for executing one command inside the TextWorld environment."""

    command: NonBlankStr = Field(min_length=1, description="Text command to send to the TextWorld interpreter.")


class UpdateNotesArgs(FrozenContractModel):
    """Arguments for recording structured room or puzzle notes in agent memory."""

    room: NonBlankStr = Field(min_length=1, description="Canonical room or location name for the note.")
    note: NonBlankStr = Field(min_length=1, description="Concise factual observation or exit note.")


class FileQAReportArgs(FrozenContractModel):
    """Arguments for filing a sandboxed local QA playtest finding."""

    category: QAReportCategory = Field(description="QA issue category discovered during playtesting.")
    summary: NonBlankStr = Field(min_length=1, description="Concise factual description of the QA finding.")


class QuitEpisodeArgs(FrozenContractModel):
    """Arguments for explicitly terminating the current playtest episode."""

    reason: NonBlankStr = Field(min_length=1, description="Justification for ending the episode early.")
