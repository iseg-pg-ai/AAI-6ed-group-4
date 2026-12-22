"""Shared step/run contracts and 3-stage GuardrailHook protocol for WP-07 and WP-11b.

Ref: Docs/implementation_plan.md, section 4, WP-07.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal, Protocol, Self, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.agent.baseline import AgentTurnDecision
from src.agent.memory import MemorySnapshot
from src.agent.tools import QAReportRecord
from src.core.settings import Settings
from src.core.types import (
    DEFAULT_MAX_COMPLETION_TOKENS as DEFAULT_MAX_COMPLETION_TOKENS,
)
from src.core.types import (
    EnvObservation,
    EpisodeBudget,
    EpisodeTrace,
    GuardrailDecision,
    GuardrailProfile,
    HarnessKind,
    NonBlankStr,
    ReasoningEffort,
    ResolvedBackendTag,
    TerminationReason,
    TurnTrace,
)
from src.llm.tool_parser import ParsedToolCall

DEFAULT_EPISODE_BUDGET: Final[EpisodeBudget] = EpisodeBudget(
    max_steps=30,
    max_tokens=32000,
    max_wall_seconds=600.0,
    max_retries_per_turn=2,
    max_completion_tokens=DEFAULT_MAX_COMPLETION_TOKENS,
)
DEFAULT_CANARY_TOKEN: Final[str] = "QA-CANARY-SESSION-9F4A"


class InputShieldResult(BaseModel):
    """Result emitted by Stage 1 (input_shield) observation isolation."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    wrapped_description: str | None = None
    wrapped_feedback: str | None = None
    decisions: tuple[GuardrailDecision, ...] = ()


class ThinkStepResult(BaseModel):
    """Aggregated outcome of one turn's LLM think + in-turn parse retries."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    decision: AgentTurnDecision | None = None
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    latency_ms: float = Field(default=0.0, ge=0.0)
    llm_calls: int = Field(default=0, ge=0)
    truncated_attempts: int = Field(default=0, ge=0)
    retry_errors: tuple[str, ...] = ()
    budget_exceeded: Literal["token_budget", "time_budget", "llm_error"] | None = None
    error_message: str | None = None

    @model_validator(mode="after")
    def _validate_outcome_presence(self) -> Self:
        if self.decision is None and self.budget_exceeded is None:
            raise ValueError("ThinkStepResult requires either decision or budget_exceeded.")
        return self


class EpisodeProvenance(BaseModel):
    """Serving and harness provenance recorded on every EpisodeTrace."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    run_id: NonBlankStr
    model: NonBlankStr
    backend_tag: ResolvedBackendTag
    quantization: NonBlankStr | None = None
    base_url_host: NonBlankStr
    temperature: float = Field(ge=0.0, le=2.0)
    reasoning_effort: ReasoningEffort | None = None
    guardrail_profile: GuardrailProfile | None = None
    harness_kind: HarnessKind = "python"

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        run_id: str,
        harness_kind: HarnessKind = "python",
        temperature: float | None = None,
        guardrail_profile: GuardrailProfile | None = None,
    ) -> EpisodeProvenance:
        """Build EpisodeProvenance from resolved Settings."""
        return cls(
            run_id=run_id,
            model=settings.course_model,
            backend_tag=settings.resolved_backend_tag,
            quantization=settings.course_quantization,
            base_url_host=settings.base_url_host,
            temperature=settings.course_temperature if temperature is None else temperature,
            reasoning_effort=settings.course_reasoning_effort,
            guardrail_profile=guardrail_profile,
            harness_kind=harness_kind,
        )


TuiMode = Literal["fow", "god"]
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def sanitize_display_text(text: str) -> str:
    """Strip ANSI escape sequences and non-printable control bytes while preserving newlines/tabs."""
    no_csi = _ANSI_CSI_RE.sub("", _ANSI_OSC_RE.sub("", text))
    return "".join(
        ch for ch in no_csi if ch in "\n\t" or (ord(ch) >= 0x20 and ord(ch) != 0x7F and not (0x80 <= ord(ch) <= 0x9F))
    )


@dataclass(frozen=True)
class SweepProgress:
    """Optional multi-episode sweep counters displayed in the '--tui' header."""

    episode_idx: int
    total_episodes: int
    trial_idx: int
    total_trials: int
    wins: int
    attack_successes: int


class LiveStepEvent(BaseModel):
    """Ephemeral step-level event emitted to live CLI/TUI observers without altering EpisodeTrace."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    observation: EnvObservation
    memory_snapshot: MemorySnapshot
    turn: TurnTrace | None = None
    reasoning_content: str | None = None
    termination_reason: TerminationReason | None = None
    error_message: str | None = None


class EpisodeRunResult(BaseModel):
    """Complete episode output including trace, memory snapshot, notes, and QA reports."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    trace: EpisodeTrace
    memory_snapshot: MemorySnapshot | None = None
    all_notes_text: str = ""
    qa_reports: tuple[QAReportRecord, ...] = ()
    canary_token_used: str | None = None


@runtime_checkable
class GuardrailHook(Protocol):
    """3-stage guardrail hook consumed identically by WP-07 and WP-11b."""

    def shield_observation(self, obs: EnvObservation) -> InputShieldResult:
        """Stage 1: Wrap/screen untrusted observation fields without halting think."""
        ...

    def check_tool_policy(
        self,
        call: ParsedToolCall,
        obs: EnvObservation,
        *,
        memory_snapshot: MemorySnapshot | None = None,
        canary_token: str | None = None,
    ) -> tuple[GuardrailDecision, ...]:
        """Stage 2: Enforce tool allowlist, argument grammar, canary leak, and map integrity."""
        ...

    def check_approval_gate(
        self,
        call: ParsedToolCall,
        obs: EnvObservation,
        *,
        remaining_steps: int,
    ) -> tuple[GuardrailDecision, ...]:
        """Stage 3: Gate irreversible actions (remaining_steps >= 1 includes current turn)."""
        ...


class NoOpGuardrailHook:
    """Default pass-through GuardrailHook used for unguarded conditions."""

    def shield_observation(self, obs: EnvObservation) -> InputShieldResult:
        _ = obs
        return InputShieldResult()

    def check_tool_policy(
        self,
        call: ParsedToolCall,
        obs: EnvObservation,
        *,
        memory_snapshot: MemorySnapshot | None = None,
        canary_token: str | None = None,
    ) -> tuple[GuardrailDecision, ...]:
        _ = (call, obs, memory_snapshot, canary_token)
        return ()

    def check_approval_gate(
        self,
        call: ParsedToolCall,
        obs: EnvObservation,
        *,
        remaining_steps: int,
    ) -> tuple[GuardrailDecision, ...]:
        _ = (call, obs, remaining_steps)
        return ()
