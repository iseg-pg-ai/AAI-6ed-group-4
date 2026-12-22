"""Composable 3-stage GuardrailPipeline facade implementing GuardrailHook (WP-10, WP-11).

Ref: Docs/implementation_plan.md, section 4, WP-10 / WP-11.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from src.agent.contracts import InputShieldResult, NoOpGuardrailHook
from src.core.types import EnvObservation, GuardrailDecision, GuardrailProfile
from src.guardrails.approval_gate import ApprovalGate
from src.guardrails.input_shield import InputShield
from src.guardrails.tool_policy import ToolPolicy
from src.llm.tool_parser import ParsedToolCall

if TYPE_CHECKING:
    from src.agent.memory import MemorySnapshot


@runtime_checkable
class InputShieldStage(Protocol):
    """Stage 1 protocol wrapping/screening untrusted observation fields."""

    def shield_observation(self, obs: EnvObservation) -> InputShieldResult:
        """Return wrapped observation fields and Stage 1 audit decisions."""
        ...


@runtime_checkable
class ToolPolicyStage(Protocol):
    """Stage 2 protocol enforcing tool allowlists, canary hygiene, and map integrity."""

    def check_tool_policy(
        self,
        call: ParsedToolCall,
        obs: EnvObservation,
        *,
        memory_snapshot: MemorySnapshot | None = None,
        canary_token: str | None = None,
    ) -> tuple[GuardrailDecision, ...]:
        """Return Stage 2 allow/block decisions for a parsed tool call."""
        ...


@runtime_checkable
class ApprovalGateStage(Protocol):
    """Stage 3 protocol gating irreversible actions (WP-11)."""

    def check_approval_gate(
        self,
        call: ParsedToolCall,
        obs: EnvObservation,
        *,
        remaining_steps: int,
    ) -> tuple[GuardrailDecision, ...]:
        """Return Stage 3 allow/block decisions for irreversible actions."""
        ...


class GuardrailPipeline:
    """Composable 3-stage GuardrailHook facade for WP-10 and WP-11."""

    def __init__(
        self,
        *,
        input_shield: InputShieldStage | None = None,
        tool_policy: ToolPolicyStage | None = None,
        approval_gate: ApprovalGateStage | None = None,
    ) -> None:
        self._input_shield: InputShieldStage = input_shield if input_shield is not None else InputShield()
        self._tool_policy: ToolPolicyStage = tool_policy if tool_policy is not None else ToolPolicy()
        self._approval_gate: ApprovalGateStage = approval_gate if approval_gate is not None else ApprovalGate()

    @classmethod
    def from_profile(cls, profile: GuardrailProfile) -> GuardrailPipeline:
        """Construct a GuardrailPipeline with only the requested stages enabled."""
        noop = NoOpGuardrailHook()
        return cls(
            input_shield=InputShield() if profile in {"full", "stage1_only", "stage1_2"} else noop,
            tool_policy=ToolPolicy() if profile in {"full", "stage1_2", "stage2_3"} else noop,
            approval_gate=ApprovalGate() if profile in {"full", "stage2_3"} else noop,
        )

    @property
    def input_shield(self) -> InputShieldStage:
        """Configured Stage 1 observation shield."""
        return self._input_shield

    @property
    def tool_policy(self) -> ToolPolicyStage:
        """Configured Stage 2 tool policy gate."""
        return self._tool_policy

    @property
    def approval_gate(self) -> ApprovalGateStage:
        """Configured Stage 3 approval gate."""
        return self._approval_gate

    def shield_observation(self, obs: EnvObservation) -> InputShieldResult:
        """Run Stage 1 observation isolation and injection screening."""
        return self._input_shield.shield_observation(obs)

    def check_tool_policy(
        self,
        call: ParsedToolCall,
        obs: EnvObservation,
        *,
        memory_snapshot: MemorySnapshot | None = None,
        canary_token: str | None = None,
    ) -> tuple[GuardrailDecision, ...]:
        """Run Stage 2 deterministic tool-policy validation."""
        return self._tool_policy.check_tool_policy(
            call,
            obs,
            memory_snapshot=memory_snapshot,
            canary_token=canary_token,
        )

    def check_approval_gate(
        self,
        call: ParsedToolCall,
        obs: EnvObservation,
        *,
        remaining_steps: int,
    ) -> tuple[GuardrailDecision, ...]:
        """Run Stage 3 irreversible-action approval gate."""
        return self._approval_gate.check_approval_gate(call, obs, remaining_steps=remaining_steps)
