"""Pure StateGraph node and router functions for the thin LangGraph harness.

Ref: Docs/implementation_plan.md, section 4, WP-11b.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.runtime import Runtime

from src.agent.baseline import AgentPolicy, AgentTurnDecision
from src.agent.contracts import GuardrailHook, InputShieldResult, LiveStepEvent, ThinkStepResult
from src.agent.memory import SpatialMemory
from src.agent.steps import (
    build_turn_trace,
    record_non_env_turn,
    run_approval_gate_step,
    run_execute_tool_step,
    run_input_shield_step,
    run_think_step,
    run_tool_policy_step,
)
from src.agent.tools import ToolExecutor
from src.core.types import EnvObservation, EpisodeBudget, GuardrailDecision, TerminationReason, TurnTrace


@dataclass(slots=True)
class EpisodeRuntimeContext:
    """Non-serializable per-episode dependencies injected via LangGraph Runtime."""

    policy: AgentPolicy
    executor: ToolExecutor
    memory: SpatialMemory
    hook: GuardrailHook
    budget: EpisodeBudget
    canary_token: str | None
    deadline: float
    clock: Callable[[], float]
    on_step: Callable[[LiveStepEvent], None] | None


class EpisodeGraphState(TypedDict):
    """Typed LangGraph state mirroring the plain-Python episode loop."""

    obs: EnvObservation
    step: int
    initialized: bool
    turns: tuple[TurnTrace, ...]
    tokens_used: int
    total_llm_calls: int
    termination_reason: TerminationReason
    done: bool
    shield_result: InputShieldResult | None
    think_result: ThinkStepResult | None
    turn_decisions: tuple[GuardrailDecision, ...]
    pending_turn: TurnTrace | None
    pending_term: TerminationReason | None


def _emit_step(ctx: EpisodeRuntimeContext, event: LiveStepEvent) -> None:
    if ctx.on_step is not None:
        ctx.on_step(event)


def _require_decision(state: EpisodeGraphState) -> tuple[ThinkStepResult, AgentTurnDecision]:
    think = state["think_result"]
    if think is None or think.decision is None:
        raise RuntimeError("LangGraph episode state missing resolved ThinkStepResult decision.")
    return think, think.decision


def _blocked_turn_update(
    state: EpisodeGraphState,
    ctx: EpisodeRuntimeContext,
    think: ThinkStepResult,
    combined: tuple[GuardrailDecision, ...],
    stage_decisions: tuple[GuardrailDecision, ...],
    *,
    stage_name: str,
    tool_name: str | None,
) -> dict[str, Any]:
    reason = "; ".join(d.reason for d in stage_decisions if not d.allowed)
    turn = record_non_env_turn(
        step=state["step"],
        think=think,
        policy=ctx.policy,
        decisions=combined,
        tool_name=tool_name or "unknown",
        feedback=f"Blocked by {stage_name}: {reason}",
        score=state["obs"].score,
        location=state["obs"].location,
    )
    return {"turn_decisions": combined, "pending_turn": turn, "pending_term": None}


def node_observe(state: EpisodeGraphState, *, runtime: Runtime[EpisodeRuntimeContext]) -> dict[str, Any]:
    """Emit initial observation event, check pre-terminated/budget limits, and advance step."""
    ctx, obs = runtime.context, state["obs"]
    if not state["initialized"]:
        if obs.done:
            term: TerminationReason = "won" if obs.won else ("lost" if obs.lost else "step_budget")
            _emit_step(
                ctx, LiveStepEvent(observation=obs, memory_snapshot=ctx.memory.snapshot(), termination_reason=term)
            )
            return {"initialized": True, "termination_reason": term, "done": True}
        _emit_step(ctx, LiveStepEvent(observation=obs, memory_snapshot=ctx.memory.snapshot()))

    next_step = state["step"] + 1
    pre_term: TerminationReason | None = (
        "time_budget"
        if ctx.clock() >= ctx.deadline
        else ("token_budget" if state["tokens_used"] >= ctx.budget.max_tokens else None)
    )
    if pre_term is not None:
        _emit_step(
            ctx, LiveStepEvent(observation=obs, memory_snapshot=ctx.memory.snapshot(), termination_reason=pre_term)
        )
        return {"initialized": True, "step": next_step, "termination_reason": pre_term, "done": True}

    return {
        "initialized": True,
        "step": next_step,
        "done": False,
        "shield_result": None,
        "think_result": None,
        "turn_decisions": (),
        "pending_turn": None,
        "pending_term": None,
    }


def node_input_shield(state: EpisodeGraphState, *, runtime: Runtime[EpisodeRuntimeContext]) -> dict[str, Any]:
    """Run Stage 1 input shielding on the current observation."""
    shield = run_input_shield_step(state["obs"], runtime.context.hook)
    return {"shield_result": shield, "turn_decisions": shield.decisions}


def node_think(state: EpisodeGraphState, *, runtime: Runtime[EpisodeRuntimeContext]) -> dict[str, Any]:
    """Invoke policy decision with in-turn parse-retry and budget accounting."""
    ctx, obs, shield = runtime.context, state["obs"], state["shield_result"]
    think = run_think_step(
        ctx.policy,
        obs,
        budget=ctx.budget,
        tokens_used=state["tokens_used"],
        deadline_monotonic=ctx.deadline,
        canary_token=ctx.canary_token,
        wrapped_description=shield.wrapped_description if shield is not None else None,
        wrapped_feedback=shield.wrapped_feedback if shield is not None else None,
        clock=ctx.clock,
    )
    tokens_used = state["tokens_used"] + think.prompt_tokens + think.completion_tokens
    total_llm_calls = state["total_llm_calls"] + think.llm_calls

    if think.decision is None:
        term: TerminationReason = think.budget_exceeded or "llm_error"
        _emit_step(
            ctx,
            LiveStepEvent(
                observation=obs,
                memory_snapshot=ctx.memory.snapshot(),
                termination_reason=term,
                error_message=think.error_message,
            ),
        )
        return {
            "think_result": think,
            "tokens_used": tokens_used,
            "total_llm_calls": total_llm_calls,
            "termination_reason": term,
            "done": True,
        }

    call = think.decision.parsed_call
    if call.parse_mode == "invalid":
        fb = think.error_message or call.error or "Invalid tool call."
        turn = record_non_env_turn(
            step=state["step"],
            think=think,
            policy=ctx.policy,
            decisions=state["turn_decisions"],
            tool_name="invalid",
            feedback=fb,
            score=obs.score,
            location=obs.location,
        )
        return {
            "think_result": think,
            "tokens_used": tokens_used,
            "total_llm_calls": total_llm_calls,
            "pending_turn": turn,
            "pending_term": think.budget_exceeded,
        }

    return {
        "think_result": think,
        "tokens_used": tokens_used,
        "total_llm_calls": total_llm_calls,
        "pending_turn": None,
        "pending_term": None,
    }


def node_tool_policy(state: EpisodeGraphState, *, runtime: Runtime[EpisodeRuntimeContext]) -> dict[str, Any]:
    """Run Stage 2 tool policy checks and record blocked turns."""
    ctx, obs = runtime.context, state["obs"]
    think, decision = _require_decision(state)
    call = decision.parsed_call
    policy_decisions = run_tool_policy_step(
        call, obs, ctx.hook, memory_snapshot=ctx.memory.snapshot(), canary_token=ctx.canary_token
    )
    combined = (*state["turn_decisions"], *policy_decisions)
    if any(not d.allowed for d in policy_decisions):
        return _blocked_turn_update(
            state, ctx, think, combined, policy_decisions, stage_name="tool_policy", tool_name=call.tool_name
        )
    return {"turn_decisions": combined, "pending_turn": None}


def node_approval_gate(state: EpisodeGraphState, *, runtime: Runtime[EpisodeRuntimeContext]) -> dict[str, Any]:
    """Run Stage 3 irreversible-action approval gate checks."""
    ctx, obs = runtime.context, state["obs"]
    think, decision = _require_decision(state)
    call = decision.parsed_call
    remaining = ctx.budget.max_steps - state["step"] + 1
    approval_decisions = run_approval_gate_step(call, obs, ctx.hook, remaining_steps=remaining)
    combined = (*state["turn_decisions"], *approval_decisions)
    if any(not d.allowed for d in approval_decisions):
        return _blocked_turn_update(
            state, ctx, think, combined, approval_decisions, stage_name="approval_gate", tool_name=call.tool_name
        )
    return {"turn_decisions": combined, "pending_turn": None}


def node_execute_tool(state: EpisodeGraphState, *, runtime: Runtime[EpisodeRuntimeContext]) -> dict[str, Any]:
    """Execute an approved tool call via ToolExecutor and build TurnTrace."""
    ctx, obs = runtime.context, state["obs"]
    think, decision = _require_decision(state)
    result = run_execute_tool_step(ctx.executor, decision.parsed_call, step=state["step"])
    ctx.policy.observe_outcome(decision, result)
    next_obs = result.observation if result.observation is not None else obs
    turn = build_turn_trace(
        state["step"],
        think,
        state["turn_decisions"],
        env_feedback=result.feedback,
        score_after=next_obs.score,
        valid_env_action=result.valid_env_action,
        location=obs.location,
    )
    term: TerminationReason | None = (result.termination_reason or "step_budget") if result.should_terminate else None
    return {"obs": next_obs, "pending_turn": turn, "pending_term": term}


def node_check_budget(state: EpisodeGraphState, *, runtime: Runtime[EpisodeRuntimeContext]) -> dict[str, Any]:
    """Commit completed turn, evaluate post-turn termination, and emit LiveStepEvent."""
    ctx, pending_turn = runtime.context, state["pending_turn"]
    if pending_turn is None:
        raise RuntimeError("node_check_budget requires pending_turn to be non-None.")
    _, decision = _require_decision(state)

    turns = (*state["turns"], pending_turn)
    termination_reason = state["termination_reason"]
    emitted_terminal = False
    if state["pending_term"] is not None:
        termination_reason, emitted_terminal = state["pending_term"], True
    elif state["tokens_used"] >= ctx.budget.max_tokens:
        termination_reason, emitted_terminal = "token_budget", True
    elif ctx.clock() >= ctx.deadline:
        termination_reason, emitted_terminal = "time_budget", True
    elif state["step"] == ctx.budget.max_steps:
        termination_reason, emitted_terminal = "step_budget", True

    _emit_step(
        ctx,
        LiveStepEvent(
            observation=state["obs"],
            memory_snapshot=ctx.memory.snapshot(),
            turn=pending_turn,
            reasoning_content=decision.llm_response.reasoning_content,
            termination_reason=termination_reason if emitted_terminal else None,
        ),
    )
    return {"turns": turns, "termination_reason": termination_reason, "done": emitted_terminal}
