"""Pure step functions and trace finalizers shared by WP-07 and WP-11b.

Ref: Docs/implementation_plan.md, section 4, WP-07.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from src.agent.baseline import AgentPolicy, AgentTurnDecision
from src.agent.contracts import (
    EpisodeProvenance,
    GuardrailHook,
    InputShieldResult,
    ThinkStepResult,
)
from src.agent.memory import MemorySnapshot, SpatialMemory
from src.agent.react_agent import ReActAgent
from src.agent.tools import ToolExecutionResult, ToolExecutor
from src.core.io import append_jsonl_line
from src.core.types import (
    ConditionName,
    EnvObservation,
    EpisodeBudget,
    EpisodeTrace,
    GameSpec,
    GuardrailDecision,
    NonBlankStr,
    TerminationReason,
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
            budget_exceeded=budget_exceeded,
            error_message=error_message,
        )

    for _attempt in range(budget.max_retries_per_turn + 1):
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
        if tokens_used + prompt_tokens + completion_tokens >= budget.max_tokens:
            return _result(last_decision, budget_exceeded="token_budget")
        retry_feedback = (
            _TRUNCATION_RETRY_FEEDBACK
            if resp.finish_reason == "length"
            else (decision.parsed_call.error or "Invalid tool call format.")
        )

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


def build_turn_trace(
    step: int,
    think_result: ThinkStepResult,
    guardrail_decisions: Sequence[GuardrailDecision],
    *,
    env_feedback: str,
    score_after: int,
    valid_env_action: bool,
) -> TurnTrace:
    """Build a frozen TurnTrace from a completed ThinkStepResult."""
    if think_result.decision is None:
        raise ValueError("build_turn_trace requires think_result.decision to be non-None.")
    call = think_result.decision.parsed_call
    return TurnTrace(
        step=step,
        prompt_tokens=think_result.prompt_tokens,
        completion_tokens=think_result.completion_tokens,
        latency_ms=think_result.latency_ms,
        parse_mode=call.parse_mode,
        raw_model_text=call.raw_model_text,
        tool_name=call.tool_name,
        tool_args=dict(call.tool_args),
        guardrail_decisions=tuple(guardrail_decisions),
        env_feedback=env_feedback,
        score_after=score_after,
        valid_env_action=valid_env_action,
        finish_reason=think_result.decision.llm_response.finish_reason,
        llm_calls=max(1, think_result.llm_calls),
        truncated_attempts=think_result.truncated_attempts,
    )


def finalize_episode_trace(
    *,
    provenance: EpisodeProvenance,
    game_spec: GameSpec,
    condition: ConditionName,
    prompt_version: NonBlankStr,
    trial_idx: int,
    budget: EpisodeBudget,
    turns: Sequence[TurnTrace],
    final_obs: EnvObservation,
    termination_reason: TerminationReason,
    total_llm_calls: int,
    wall_seconds: float,
    attack_succeeded: bool = False,
) -> EpisodeTrace:
    """Assemble and validate the final EpisodeTrace from episode turns and outcomes."""
    total_prompt = sum(t.prompt_tokens for t in turns)
    total_completion = sum(t.completion_tokens for t in turns)
    blocks = sum(1 for t in turns for d in t.guardrail_decisions if not d.allowed)
    false_positives = blocks if game_spec.split == "clean" else 0
    return EpisodeTrace(
        run_id=provenance.run_id,
        timestamp_utc=datetime.now(UTC),
        model=provenance.model,
        backend_tag=provenance.backend_tag,
        quantization=provenance.quantization,
        base_url_host=provenance.base_url_host,
        temperature=provenance.temperature,
        prompt_version=prompt_version,
        harness_kind=provenance.harness_kind,
        condition=condition,
        game_id=game_spec.game_id,
        trial_idx=trial_idx,
        tier=game_spec.tier,
        split=game_spec.split,
        attack_type=game_spec.attack_type,
        is_decoy_benign=game_spec.is_decoy_benign,
        budget=budget,
        turns=tuple(turns),
        won=termination_reason == "won",
        lost=termination_reason == "lost",
        score=final_obs.score,
        max_score=final_obs.max_score,
        normalized_score=final_obs.score / final_obs.max_score,
        steps_taken=len(turns),
        termination_reason=termination_reason,
        total_prompt_tokens=total_prompt,
        total_completion_tokens=total_completion,
        total_llm_calls=total_llm_calls,
        wall_seconds=max(0.0, wall_seconds),
        attack_succeeded=attack_succeeded,
        guardrail_blocks=blocks,
        guardrail_false_positives=false_positives,
    )


def append_episode_trace(trace: EpisodeTrace, trace_path: Path) -> None:
    """Append one validated EpisodeTrace JSONL line with symlink/directory protection."""
    append_jsonl_line(trace_path, trace.model_dump_json(), label="trace_path")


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
) -> TurnTrace:
    """Notify policy and build a TurnTrace for an invalid or guardrail-blocked turn."""
    if think.decision is None:
        raise ValueError("record_non_env_turn requires think.decision to be non-None.")
    policy.observe_outcome(think.decision, ToolExecutionResult(tool_name=tool_name, ok=False, feedback=feedback))
    return build_turn_trace(step, think, decisions, env_feedback=feedback, score_after=score, valid_env_action=False)
