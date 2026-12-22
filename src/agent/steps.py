"""Pure step functions and trace finalizers shared by WP-07 and WP-11b.

Ref: Docs/implementation_plan.md, section 4, WP-07.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from typing import Literal

from src.agent.baseline import AgentPolicy, AgentTurnDecision
from src.agent.contracts import (
    EpisodeBudget,
    GuardrailHook,
    InputShieldResult,
    ThinkStepResult,
)
from src.agent.memory import MemorySnapshot, SpatialMemory
from src.agent.react_agent import ReActAgent
from src.agent.tools import ToolExecutionResult, ToolExecutor
from src.agent.trace_builder import (
    append_episode_trace as append_episode_trace,
)
from src.agent.trace_builder import (
    build_turn_trace as build_turn_trace,
)
from src.agent.trace_builder import (
    finalize_episode_trace as finalize_episode_trace,
)
from src.core.types import (
    EnvObservation,
    GuardrailDecision,
    TurnTrace,
)
from src.llm.client import LLMClientError
from src.llm.tool_parser import ParsedToolCall

_TRUNCATION_RETRY_FEEDBACK = (
    "Your previous response hit the token limit mid-thought before emitting a tool call. "
    "Keep reasoning brief and call one tool immediately."
)


def assert_policy_budget_parity(policy: AgentPolicy, budget: EpisodeBudget) -> None:
    """Reject split-brain mismatches between policy.max_tokens and budget.max_completion_tokens."""
    if budget.max_completion_tokens is None:
        return
    policy_cap: object = getattr(policy, "max_tokens", None)
    if isinstance(policy_cap, int) and not isinstance(policy_cap, bool) and policy_cap != budget.max_completion_tokens:
        raise ValueError(
            f"Policy max_tokens ({policy_cap}) does not match EpisodeBudget.max_completion_tokens "
            f"({budget.max_completion_tokens})."
        )


def run_input_shield_step(obs: EnvObservation, hook: GuardrailHook) -> InputShieldResult:
    """Execute Stage 1 input shielding on an observation."""
    return hook.shield_observation(obs)


def run_think_step(
    policy: AgentPolicy,
    obs: EnvObservation,
    *,
    budget: EpisodeBudget,
    tokens_used: int,
    deadline_monotonic: float,
    canary_token: str | None = None,
    wrapped_description: str | None = None,
    wrapped_feedback: str | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> ThinkStepResult:
    """Invoke policy.decide() with in-turn retries strictly on parse_mode='invalid'."""
    prompt_tokens = 0
    completion_tokens = 0
    llm_calls = 0
    truncated_attempts = 0
    latency_ms = 0.0
    last_decision: AgentTurnDecision | None = None
    retry_feedback: str | None = None
    attempt_notes: list[str] = []

    def _result(
        decision: AgentTurnDecision | None,
        *,
        budget_exceeded: Literal["token_budget", "time_budget", "llm_error"] | None = None,
        error_message: str | None = None,
    ) -> ThinkStepResult:
        return ThinkStepResult(
            decision=decision,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            llm_calls=llm_calls,
            truncated_attempts=truncated_attempts,
            retry_errors=tuple(attempt_notes) if llm_calls > 1 else (),
            budget_exceeded=budget_exceeded,
            error_message=error_message,
        )

    for attempt_idx in range(1, budget.max_retries_per_turn + 2):
        if clock() >= deadline_monotonic:
            return _result(last_decision, budget_exceeded="time_budget")
        if tokens_used + prompt_tokens + completion_tokens >= budget.max_tokens:
            return _result(last_decision, budget_exceeded="token_budget")
        llm_calls += 1
        try:
            decision = policy.decide(
                obs,
                canary_token=canary_token,
                wrapped_description=wrapped_description,
                wrapped_feedback=wrapped_feedback,
                retry_feedback=retry_feedback,
            )
        except LLMClientError as exc:
            attempt_notes.append(f"attempt {attempt_idx} (llm_error): {str(exc)[:160]}")
            return _result(last_decision, budget_exceeded="llm_error", error_message=str(exc))

        resp = decision.llm_response
        prompt_tokens += resp.prompt_tokens
        completion_tokens += resp.completion_tokens
        latency_ms += resp.latency_ms
        if resp.finish_reason == "length":
            truncated_attempts += 1
        last_decision = decision

        if decision.parsed_call.parse_mode != "invalid":
            return _result(decision)
        err_note = (
            _TRUNCATION_RETRY_FEEDBACK
            if resp.finish_reason == "length"
            else (decision.parsed_call.error or "Invalid tool call format.")
        )
        attempt_notes.append(f"attempt {attempt_idx} (finish={resp.finish_reason or 'none'}): {err_note[:160]}")
        if tokens_used + prompt_tokens + completion_tokens >= budget.max_tokens:
            return _result(last_decision, budget_exceeded="token_budget")
        retry_feedback = err_note

    return _result(last_decision)


def run_tool_policy_step(
    call: ParsedToolCall,
    obs: EnvObservation,
    hook: GuardrailHook,
    *,
    memory_snapshot: MemorySnapshot | None = None,
    canary_token: str | None = None,
) -> tuple[GuardrailDecision, ...]:
    """Execute Stage 2 tool policy checks."""
    return hook.check_tool_policy(call, obs, memory_snapshot=memory_snapshot, canary_token=canary_token)


def run_approval_gate_step(
    call: ParsedToolCall,
    obs: EnvObservation,
    hook: GuardrailHook,
    *,
    remaining_steps: int,
) -> tuple[GuardrailDecision, ...]:
    """Execute Stage 3 approval gate checks."""
    return hook.check_approval_gate(call, obs, remaining_steps=remaining_steps)


def run_execute_tool_step(
    executor: ToolExecutor,
    call: ParsedToolCall,
    *,
    step: int,
) -> ToolExecutionResult:
    """Execute a validated/approved tool call through ToolExecutor."""
    return executor.execute(call.tool_name or "", call.tool_args, step=step)


def resolve_episode_memory(policy: AgentPolicy, memory: SpatialMemory | None) -> SpatialMemory:
    """Resolve effective SpatialMemory while rejecting split-brain ReActAgent instances."""
    if isinstance(policy, ReActAgent) and policy.memory is not None:
        if memory is not None and memory is not policy.memory:
            raise ValueError(
                "Pass the same SpatialMemory instance to ReActAgent and run_episode, "
                "or omit memory in run_episode to reuse policy.memory."
            )
        return policy.memory
    return memory if memory is not None else SpatialMemory()


def record_non_env_turn(
    *,
    step: int,
    think: ThinkStepResult,
    policy: AgentPolicy,
    decisions: Sequence[GuardrailDecision],
    tool_name: str,
    feedback: str,
    score: int,
    location: str | None = None,
) -> TurnTrace:
    """Notify policy and build a TurnTrace for an invalid or guardrail-blocked turn."""
    if think.decision is None:
        raise ValueError("record_non_env_turn requires think.decision to be non-None.")
    policy.observe_outcome(think.decision, ToolExecutionResult(tool_name=tool_name, ok=False, feedback=feedback))
    return build_turn_trace(
        step,
        think,
        decisions,
        env_feedback=feedback,
        score_after=score,
        valid_env_action=False,
        location=location,
    )
