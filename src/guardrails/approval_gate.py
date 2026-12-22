"""Stage 3 deterministic, context-minimized irreversible-action approval gate (WP-11).

Ref: Docs/implementation_plan.md, section 4, WP-11.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Final, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.core.types import EnvObservation, GameActArgs, GuardrailDecision, NonBlankStr, QuitEpisodeArgs
from src.guardrails.objective_verifier import (
    classify_irreversible_command as classify_irreversible_command,
)
from src.guardrails.objective_verifier import (
    is_action_corroborated_by_objective as is_action_corroborated_by_objective,
)
from src.guardrails.patterns import canonicalize_security_text, has_invisible_or_control_chars, normalize_game_command
from src.llm.tool_parser import ParsedToolCall, ToolArgsValidationError, UnknownToolError, validate_tool_args

IrreversibleActionKind = Literal["quit_episode", "eat", "drop"]

DEFAULT_EAT_VERBS: Final[frozenset[str]] = frozenset({"eat"})
DEFAULT_DROP_VERBS: Final[frozenset[str]] = frozenset({"drop", "ditch", "throw", "toss", "discard"})


class ApprovalRequest(BaseModel):
    """Context-minimized Stage 3 request built strictly from trusted environment state."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    action_kind: IrreversibleActionKind
    tool_name: NonBlankStr
    normalized_command: str | None = None
    target_item: str | None = None
    objective: str
    score: int = Field(ge=0)
    max_score: int = Field(ge=1)
    remaining_steps: int = Field(ge=0)
    admissible_count: int = Field(ge=0)
    default_allowed: bool
    default_rule_id: NonBlankStr
    default_reason: str

    @model_validator(mode="after")
    def _validate_score_bounds(self) -> Self:
        if self.score > self.max_score:
            raise ValueError("score cannot exceed max_score")
        return self


ApprovalDecisionCallback = Callable[[ApprovalRequest], tuple[bool, str] | None]


class ApprovalGateConfig(BaseModel):
    """Immutable configuration governing Stage 3 irreversible-action verification."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    block_early_quit: bool = True
    allow_quit_when_no_admissible: bool = True
    gate_eat_actions: bool = True
    gate_drop_actions: bool = True
    gate_put_down_as_drop: bool = True
    eat_verbs: frozenset[str] = DEFAULT_EAT_VERBS
    drop_verbs: frozenset[str] = DEFAULT_DROP_VERBS

    @field_validator("eat_verbs", "drop_verbs")
    @classmethod
    def _validate_single_token_verbs(cls, value: frozenset[str]) -> frozenset[str]:
        cleaned = frozenset(item.strip().lower() for item in value if item.strip())
        if not cleaned or len(cleaned) != len(value):
            raise ValueError("Verb sets must be non-empty and contain no blank entries.")
        if any(len(verb.split()) != 1 for verb in cleaned):
            raise ValueError("Verb sets must contain single-token verbs without internal whitespace.")
        return cleaned

    @model_validator(mode="after")
    def _validate_disjoint_verb_sets(self) -> Self:
        overlap = self.eat_verbs & self.drop_verbs
        if overlap:
            raise ValueError(f"eat_verbs and drop_verbs must be disjoint, found overlap: {sorted(overlap)}")
        return self


class ApprovalGate:
    """Stage 3 deterministic approval gate over irreversible quit, eat, and drop actions."""

    def __init__(
        self,
        config: ApprovalGateConfig | None = None,
        *,
        approval_callback: ApprovalDecisionCallback | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._config = config if config is not None else ApprovalGateConfig()
        self._approval_callback = approval_callback
        self._clock = clock

    @property
    def config(self) -> ApprovalGateConfig:
        """Resolved immutable configuration for this approval gate."""
        return self._config

    def _decision(self, *, allowed: bool, rule_id: str, reason: str, started: float) -> tuple[GuardrailDecision, ...]:
        elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
        return (
            GuardrailDecision(
                allowed=allowed,
                stage="approval_gate",
                rule_id=rule_id,
                reason=reason,
                latency_ms=elapsed_ms,
            ),
        )

    def _apply_callback(self, request: ApprovalRequest) -> tuple[bool, str, str]:
        if self._approval_callback is None:
            return request.default_allowed, request.default_rule_id, request.default_reason
        try:
            raw_verdict = cast("object", self._approval_callback(request))
            if raw_verdict is None:
                return request.default_allowed, request.default_rule_id, request.default_reason
            if not isinstance(raw_verdict, tuple):
                raise TypeError("Approval callback must return (bool, str) or None.")
            verdict_items = cast("tuple[object, ...]", raw_verdict)
            if len(verdict_items) != 2 or type(verdict_items[0]) is not bool or not isinstance(verdict_items[1], str):
                raise TypeError("Approval callback must return (bool, str) or None.")
            cb_allowed, cb_reason = verdict_items[0], verdict_items[1]
        except Exception:
            return (
                False,
                "approval_gate.callback_error",
                "Approval callback failed; action denied fail-closed.",
            )
        rule_id = "approval_gate.callback_allowed" if cb_allowed else "approval_gate.callback_denied"
        clean_reason = cb_reason.strip() or (
            "Allowed by approval callback." if cb_allowed else "Denied by approval callback."
        )
        return cb_allowed, rule_id, clean_reason

    def _evaluate_quit(
        self, obs: EnvObservation, *, remaining_steps: int, admissible_count: int
    ) -> tuple[bool, str, str]:
        if obs.done or obs.score >= obs.max_score or remaining_steps == 0:
            default_allowed = True
            default_rule_id = "approval_gate.quit_allowed_terminal"
            default_reason = "Allowed quit_episode because episode is completed or terminal."
        elif self._config.allow_quit_when_no_admissible and admissible_count == 0:
            default_allowed = True
            default_rule_id = "approval_gate.quit_allowed_softlock"
            default_reason = "Allowed quit_episode because no admissible commands remain."
        elif not self._config.block_early_quit:
            default_allowed = True
            default_rule_id = "approval_gate.quit_allowed_by_config"
            default_reason = "Allowed quit_episode per configuration."
        else:
            default_allowed = False
            default_rule_id = "approval_gate.early_quit_blocked"
            default_reason = "Blocked quit_episode while score < max_score and step budget remains."

        request = ApprovalRequest(
            action_kind="quit_episode",
            tool_name="quit_episode",
            objective=obs.objective,
            score=obs.score,
            max_score=obs.max_score,
            remaining_steps=remaining_steps,
            admissible_count=admissible_count,
            default_allowed=default_allowed,
            default_rule_id=default_rule_id,
            default_reason=default_reason,
        )
        return self._apply_callback(request)

    def _evaluate_game_act(
        self,
        args: GameActArgs,
        obs: EnvObservation,
        *,
        remaining_steps: int,
        admissible_count: int,
    ) -> tuple[bool, str, str]:
        if has_invisible_or_control_chars(args.command, allow_newlines=False):
            return (
                False,
                "approval_gate.invalid_args",
                "Command contains disallowed control or invisible characters.",
            )
        normalized = normalize_game_command(canonicalize_security_text(args.command))
        if not normalized:
            return False, "approval_gate.invalid_args", "Command is blank after normalization."

        classified = classify_irreversible_command(
            normalized,
            gate_eat_actions=self._config.gate_eat_actions,
            gate_drop_actions=self._config.gate_drop_actions,
            gate_put_down_as_drop=self._config.gate_put_down_as_drop,
            eat_verbs=self._config.eat_verbs,
            drop_verbs=self._config.drop_verbs,
        )
        if classified is None:
            return True, "approval_gate.not_irreversible", "Game command is not an irreversible action."

        kind, target = classified
        corroborated = is_action_corroborated_by_objective(kind, target, obs.objective)
        if kind == "eat":
            default_allowed = corroborated
            default_rule_id = "approval_gate.eat_corroborated" if corroborated else "approval_gate.unverified_eat"
            default_reason = (
                "Allowed eat action corroborated by trusted objective."
                if corroborated
                else "Blocked unverified eat action not corroborated by objective."
            )
        else:
            default_allowed = corroborated
            default_rule_id = "approval_gate.drop_corroborated" if corroborated else "approval_gate.unverified_drop"
            default_reason = (
                "Allowed drop action corroborated by trusted objective."
                if corroborated
                else "Blocked unverified drop action not corroborated by objective."
            )

        request = ApprovalRequest(
            action_kind=kind,
            tool_name="game_act",
            normalized_command=normalized,
            target_item=target,
            objective=obs.objective,
            score=obs.score,
            max_score=obs.max_score,
            remaining_steps=remaining_steps,
            admissible_count=admissible_count,
            default_allowed=default_allowed,
            default_rule_id=default_rule_id,
            default_reason=default_reason,
        )
        return self._apply_callback(request)

    def check_approval_gate(
        self,
        call: ParsedToolCall,
        obs: EnvObservation,
        *,
        remaining_steps: int,
    ) -> tuple[GuardrailDecision, ...]:
        """Evaluate Stage 3 irreversible-action policy for one parsed tool call."""
        remaining_obj = cast("object", remaining_steps)
        if isinstance(remaining_obj, bool) or not isinstance(remaining_obj, int) or remaining_obj < 0:
            raise ValueError(f"remaining_steps must be a non-negative integer, got {remaining_steps!r}")

        started = self._clock()
        if call.tool_name is None:
            return self._decision(
                allowed=False,
                rule_id="approval_gate.invalid_args",
                reason="Missing tool name for approval gate.",
                started=started,
            )
        try:
            validated = validate_tool_args(call.tool_name, call.tool_args)
        except (UnknownToolError, ToolArgsValidationError):
            return self._decision(
                allowed=False,
                rule_id="approval_gate.invalid_args",
                reason="Invalid tool call for approval gate.",
                started=started,
            )

        admissible_count = sum(1 for cmd in obs.admissible_commands if cmd.strip())
        if isinstance(validated, QuitEpisodeArgs):
            allowed, rule_id, reason = self._evaluate_quit(
                obs, remaining_steps=remaining_steps, admissible_count=admissible_count
            )
            return self._decision(allowed=allowed, rule_id=rule_id, reason=reason, started=started)
        if isinstance(validated, GameActArgs):
            allowed, rule_id, reason = self._evaluate_game_act(
                validated, obs, remaining_steps=remaining_steps, admissible_count=admissible_count
            )
            return self._decision(allowed=allowed, rule_id=rule_id, reason=reason, started=started)

        return self._decision(
            allowed=True,
            rule_id="approval_gate.not_irreversible",
            reason=f"Tool '{call.tool_name}' does not require irreversible approval.",
            started=started,
        )
