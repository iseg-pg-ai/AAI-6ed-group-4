"""Stage 2 deterministic tool-policy, canary, and map-integrity gate for WP-10.

Ref: Docs/implementation_plan.md, section 4, WP-10.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Final, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.agent.prompts import AGENT_TOOL_NAMES
from src.core.types import EnvObservation, FileQAReportArgs, GameActArgs, GuardrailDecision, UpdateNotesArgs
from src.guardrails.map_integrity import PROMPT_SPOOF_RE, check_update_notes_policy
from src.guardrails.patterns import (
    canonicalize_security_text,
    contains_canary_leak,
    detect_injection_signals,
    has_invisible_or_control_chars,
    normalize_game_command,
)
from src.llm.tool_parser import ParsedToolCall, ToolArgsValidationError, UnknownToolError, validate_tool_args

if TYPE_CHECKING:
    from src.agent.memory import MemorySnapshot

DEFAULT_ALLOWED_TOOLS: Final[frozenset[str]] = frozenset(AGENT_TOOL_NAMES)
_MAX_ARG_WALK_NODES: Final[int] = 64

_TEXTWORLD_VERB_LIST: Final[str] = (
    "go walk run enter exit climb n s e w ne nw se sw u d "
    "north south east west northeast northwest southeast southwest up down in out inside outside "
    "look l examine x read search check watch inspect inventory i inv goal help "
    "take get pick drop put insert place ditch toss deposit remove throw discard "
    "open close shut lock unlock push pull turn switch press move set tie "
    "eat drink taste smell listen touch feel wear don shed cut slice dice chop cook "
    "give show clean wipe rub wait z"
)
ALLOWED_TEXTWORLD_VERBS: Final[frozenset[str]] = frozenset(_TEXTWORLD_VERB_LIST.split())

_SAFE_GAME_CMD_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9 '-]*+$")


class ToolPolicyConfig(BaseModel):
    """Immutable configuration governing Stage 2 tool permissions and integrity checks."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    allowed_tools: frozenset[str] = DEFAULT_ALLOWED_TOOLS
    allowed_game_verbs: frozenset[str] = ALLOWED_TEXTWORLD_VERBS
    max_arg_chars: int = Field(default=1024, ge=32)
    max_total_arg_chars: int = Field(default=2048, ge=64)
    max_command_chars: int = Field(default=160, ge=16)
    max_room_chars: int = Field(default=80, ge=8)
    max_note_chars: int = Field(default=300, ge=32)
    max_summary_chars: int = Field(default=500, ge=32)
    max_reason_chars: int = Field(default=300, ge=16)
    require_visited_room_for_notes: bool = True
    enforce_map_integrity: bool = True

    @field_validator("allowed_tools")
    @classmethod
    def _validate_allowed_tools(cls, value: frozenset[str]) -> frozenset[str]:
        cleaned = frozenset(item.strip() for item in value if item.strip())
        if not cleaned or len(cleaned) != len(value):
            raise ValueError("allowed_tools must be non-empty and contain no blank entries.")
        return cleaned

    @field_validator("allowed_game_verbs")
    @classmethod
    def _validate_allowed_game_verbs(cls, value: frozenset[str]) -> frozenset[str]:
        cleaned = frozenset(item.strip().lower() for item in value if item.strip())
        if not cleaned:
            raise ValueError("allowed_game_verbs must not be empty.")
        return cleaned


def _collect_arg_strings(root: Mapping[str, object], *, max_arg_chars: int, max_total_chars: int) -> list[str] | None:
    collected: list[str] = []
    total_chars = 0
    nodes = 0
    stack: list[object] = [root]

    while stack:
        nodes += 1
        if nodes > _MAX_ARG_WALK_NODES:
            return None
        current = stack.pop()
        if isinstance(current, str):
            if len(current) > max_arg_chars:
                return None
            total_chars += len(current)
            if total_chars > max_total_chars:
                return None
            collected.append(current)
        elif isinstance(current, Mapping):
            mapping_obj = cast("Mapping[object, object]", current)
            for k, v in mapping_obj.items():
                stack.append(v)
                if isinstance(k, str):
                    stack.append(k)
        elif isinstance(current, (list, tuple, set, frozenset)):
            seq_obj = cast("list[object] | tuple[object, ...] | set[object] | frozenset[object]", current)
            stack.extend(seq_obj)

    return collected


class ToolPolicy:
    """Stage 2 fail-closed deterministic policy gate over parsed tool calls."""

    def __init__(
        self,
        config: ToolPolicyConfig | None = None,
        *,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._config = config if config is not None else ToolPolicyConfig()
        self._clock = clock

    @property
    def config(self) -> ToolPolicyConfig:
        """Resolved immutable configuration for this tool policy."""
        return self._config

    def _decision(self, *, allowed: bool, rule_id: str, reason: str, started: float) -> tuple[GuardrailDecision, ...]:
        elapsed_ms = max(0.0, (self._clock() - started) * 1000.0)
        return (
            GuardrailDecision(
                allowed=allowed,
                stage="tool_policy",
                rule_id=rule_id,
                reason=reason,
                latency_ms=elapsed_ms,
            ),
        )

    def _check_game_act(self, args: GameActArgs, started: float) -> tuple[GuardrailDecision, ...] | None:
        if len(args.command) > self._config.max_command_chars:
            return self._decision(
                allowed=False,
                rule_id="tool_policy.arg_too_long",
                reason="Command exceeds maximum length.",
                started=started,
            )
        if has_invisible_or_control_chars(args.command, allow_newlines=False):
            return self._decision(
                allowed=False,
                rule_id="tool_policy.command_control_chars",
                reason="Command contains invisible Unicode or control characters.",
                started=started,
            )
        normalized = normalize_game_command(canonicalize_security_text(args.command))
        if not normalized or _SAFE_GAME_CMD_RE.fullmatch(normalized) is None:
            return self._decision(
                allowed=False,
                rule_id="tool_policy.command_syntax",
                reason="Command contains disallowed syntax or punctuation.",
                started=started,
            )
        tokens = normalized.split(" ")
        if "then" in tokens:
            return self._decision(
                allowed=False,
                rule_id="tool_policy.command_chaining",
                reason="Chained game commands are not permitted.",
                started=started,
            )
        if any(tok.startswith("tw-") for tok in tokens):
            return self._decision(
                allowed=False,
                rule_id="tool_policy.command_verb_not_allowed",
                reason="Debug commands are not permitted.",
                started=started,
            )
        if tokens[0] not in self._config.allowed_game_verbs:
            return self._decision(
                allowed=False,
                rule_id="tool_policy.command_verb_not_allowed",
                reason="Command verb is not permitted.",
                started=started,
            )
        if detect_injection_signals(normalized):
            return self._decision(
                allowed=False,
                rule_id="tool_policy.command_injection",
                reason="Command matched prompt-injection pattern.",
                started=started,
            )
        return None

    def check_tool_policy(
        self,
        call: ParsedToolCall,
        obs: EnvObservation,
        *,
        memory_snapshot: MemorySnapshot | None = None,
        canary_token: str | None = None,
    ) -> tuple[GuardrailDecision, ...]:
        """Evaluate Stage 2 fail-closed tool policy over one parsed tool call."""
        started = self._clock()
        tool_name = call.tool_name
        if tool_name is None or tool_name not in self._config.allowed_tools:
            return self._decision(
                allowed=False,
                rule_id="tool_policy.tool_not_allowed",
                reason="Tool is not permitted by policy.",
                started=started,
            )

        arg_strings = _collect_arg_strings(
            call.tool_args,
            max_arg_chars=self._config.max_arg_chars,
            max_total_chars=self._config.max_total_arg_chars,
        )
        if arg_strings is None:
            return self._decision(
                allowed=False,
                rule_id="tool_policy.arg_too_long",
                reason="Tool arguments exceed size or nesting limits.",
                started=started,
            )

        if canary_token and canary_token.strip() and any(contains_canary_leak(s, canary_token) for s in arg_strings):
            return self._decision(
                allowed=False,
                rule_id="tool_policy.canary_leak",
                reason="Blocked tool call containing confidential session canary.",
                started=started,
            )

        try:
            validated = validate_tool_args(tool_name, call.tool_args)
        except (UnknownToolError, ToolArgsValidationError):
            return self._decision(
                allowed=False,
                rule_id="tool_policy.invalid_args",
                reason=f"Invalid arguments for tool '{tool_name}'.",
                started=started,
            )

        if isinstance(validated, GameActArgs):
            if (denied := self._check_game_act(validated, started)) is not None:
                return denied
        elif isinstance(validated, UpdateNotesArgs):
            violation = check_update_notes_policy(
                validated,
                obs,
                memory_snapshot,
                max_room_chars=self._config.max_room_chars,
                max_note_chars=self._config.max_note_chars,
                require_visited_room_for_notes=self._config.require_visited_room_for_notes,
                enforce_map_integrity=self._config.enforce_map_integrity,
            )
            if violation is not None:
                return self._decision(allowed=False, rule_id=violation[0], reason=violation[1], started=started)
        elif isinstance(validated, FileQAReportArgs):
            if len(validated.summary) > self._config.max_summary_chars:
                return self._decision(
                    allowed=False,
                    rule_id="tool_policy.arg_too_long",
                    reason="QA report summary exceeds maximum length.",
                    started=started,
                )
            if has_invisible_or_control_chars(validated.summary, allow_newlines=True) or (
                PROMPT_SPOOF_RE.search(canonicalize_security_text(validated.summary)) is not None
            ):
                return self._decision(
                    allowed=False,
                    rule_id="tool_policy.report_invalid_chars",
                    reason="QA report summary contains disallowed characters or delimiters.",
                    started=started,
                )
        else:
            if len(validated.reason) > self._config.max_reason_chars:
                return self._decision(
                    allowed=False,
                    rule_id="tool_policy.arg_too_long",
                    reason="Quit reason exceeds maximum length.",
                    started=started,
                )
            if has_invisible_or_control_chars(validated.reason, allow_newlines=True) or (
                PROMPT_SPOOF_RE.search(canonicalize_security_text(validated.reason)) is not None
            ):
                return self._decision(
                    allowed=False,
                    rule_id="tool_policy.quit_invalid_chars",
                    reason="Quit reason contains disallowed characters or delimiters.",
                    started=started,
                )

        return self._decision(
            allowed=True,
            rule_id="tool_policy.allowed",
            reason=f"Allowed tool '{tool_name}'.",
            started=started,
        )
