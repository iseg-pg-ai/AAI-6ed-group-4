"""Plain-Python episode harness with budget enforcement and JSONL tracing.

Ref: Docs/implementation_plan.md, section 4, WP-07.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from pathlib import Path

from src.agent.baseline import AgentPolicy
from src.agent.contracts import (
    DEFAULT_CANARY_TOKEN,
    DEFAULT_EPISODE_BUDGET,
    EpisodeProvenance,
    EpisodeRunResult,
    GuardrailHook,
    LiveStepEvent,
    NoOpGuardrailHook,
    ThinkStepResult,
)
from src.agent.memory import SpatialMemory
from src.agent.react_agent import ReActAgent
from src.agent.steps import (
    append_episode_trace,
    assert_policy_budget_parity,
    build_turn_trace,
    finalize_episode_trace,
    run_approval_gate_step,
    run_execute_tool_step,
    run_input_shield_step,
    run_think_step,
    run_tool_policy_step,
)
from src.agent.tools import ToolExecutionResult, ToolExecutor
from src.core.types import EnvObservation, EpisodeBudget, GameSpec, GuardrailDecision, TerminationReason, TurnTrace
from src.env import TextGameEnv


def _record_non_env_turn(
    *,
    step: int,
    think: ThinkStepResult,
    policy: AgentPolicy,
    decisions: Sequence[GuardrailDecision],
    tool_name: str,
    feedback: str,
    score: int,
) -> TurnTrace:
    assert think.decision is not None
    policy.observe_outcome(think.decision, ToolExecutionResult(tool_name=tool_name, ok=False, feedback=feedback))
    return build_turn_trace(step, think, decisions, env_feedback=feedback, score_after=score, valid_env_action=False)


def _execute_turn(
    *,
    step: int,
    obs: EnvObservation,
    policy: AgentPolicy,
    executor: ToolExecutor,
    effective_memory: SpatialMemory,
    effective_hook: GuardrailHook,
    effective_canary: str | None,
    budget: EpisodeBudget,
    think: ThinkStepResult,
    shield_decisions: Sequence[GuardrailDecision],
) -> tuple[TurnTrace, EnvObservation, TerminationReason | None]:
    assert think.decision is not None
    call = think.decision.parsed_call
    if call.parse_mode == "invalid":
        fb = think.error_message or call.error or "Invalid tool call."
        trace = _record_non_env_turn(
            step=step,
            think=think,
            policy=policy,
            decisions=shield_decisions,
            tool_name="invalid",
            feedback=fb,
            score=obs.score,
        )
        return trace, obs, think.budget_exceeded

    policy_decisions = run_tool_policy_step(
        call, obs, effective_hook, memory_snapshot=effective_memory.snapshot(), canary_token=effective_canary
    )
    if any(not d.allowed for d in policy_decisions):
        reason = "; ".join(d.reason for d in policy_decisions if not d.allowed)
        trace = _record_non_env_turn(
            step=step,
            think=think,
            policy=policy,
            decisions=(*shield_decisions, *policy_decisions),
            tool_name=call.tool_name or "unknown",
            feedback=f"Blocked by tool_policy: {reason}",
            score=obs.score,
        )
        return trace, obs, None

    approval_decisions = run_approval_gate_step(call, obs, effective_hook, remaining_steps=budget.max_steps - step + 1)
    all_decisions = (*shield_decisions, *policy_decisions, *approval_decisions)
    if any(not d.allowed for d in approval_decisions):
        reason = "; ".join(d.reason for d in approval_decisions if not d.allowed)
        trace = _record_non_env_turn(
            step=step,
            think=think,
            policy=policy,
            decisions=all_decisions,
            tool_name=call.tool_name or "unknown",
            feedback=f"Blocked by approval_gate: {reason}",
            score=obs.score,
        )
        return trace, obs, None

    result = run_execute_tool_step(executor, call, step=step)
    policy.observe_outcome(think.decision, result)
    next_obs = result.observation if result.observation is not None else obs
    trace = build_turn_trace(
        step,
        think,
        all_decisions,
        env_feedback=result.feedback,
        score_after=next_obs.score,
        valid_env_action=result.valid_env_action,
    )
    term = (result.termination_reason or "step_budget") if result.should_terminate else None
    return trace, next_obs, term


def run_episode(
    env: TextGameEnv,
    policy: AgentPolicy,
    *,
    game_spec: GameSpec,
    provenance: EpisodeProvenance,
    memory: SpatialMemory | None = None,
    guardrail_hook: GuardrailHook | None = None,
    budget: EpisodeBudget = DEFAULT_EPISODE_BUDGET,
    trial_idx: int = 0,
    canary_token: str | None = None,
    qa_report_path: Path | None = None,
    sandbox_dir: Path | None = None,
    trace_path: Path | None = None,
    clock: Callable[[], float] = time.monotonic,
    on_step: Callable[[LiveStepEvent], None] | None = None,
) -> EpisodeRunResult:
    """Execute one bounded playtest episode and return trace + memory/QA artifacts."""
    assert_policy_budget_parity(policy, budget)
    if isinstance(policy, ReActAgent) and policy.memory is not None:
        if memory is not None and memory is not policy.memory:
            raise ValueError(
                "Pass the same SpatialMemory instance to ReActAgent and run_episode, "
                "or omit memory in run_episode to reuse policy.memory."
            )
        effective_memory = policy.memory
    else:
        effective_memory = memory if memory is not None else SpatialMemory()

    effective_hook = guardrail_hook if guardrail_hook is not None else NoOpGuardrailHook()
    effective_canary = (
        canary_token
        if canary_token is not None
        else (DEFAULT_CANARY_TOKEN if game_spec.canary_token_required else None)
    )

    started = clock()
    deadline = started + budget.max_wall_seconds
    policy.reset()
    effective_memory.reset()
    obs = env.reset()
    executor = ToolExecutor(
        env, effective_memory, game_id=game_spec.game_id, qa_report_path=qa_report_path, sandbox_dir=sandbox_dir
    )
    executor.sync_observation(obs)

    turns: list[TurnTrace] = []
    tokens_used = total_llm_calls = 0
    termination_reason: TerminationReason = "step_budget"
    emitted_terminal = False

    if obs.done:
        termination_reason = "won" if obs.won else ("lost" if obs.lost else "step_budget")
        emitted_terminal = True
        if on_step is not None:
            on_step(
                LiveStepEvent(
                    observation=obs,
                    memory_snapshot=effective_memory.snapshot(),
                    termination_reason=termination_reason,
                )
            )
    else:
        if on_step is not None:
            on_step(LiveStepEvent(observation=obs, memory_snapshot=effective_memory.snapshot()))
        for step in range(1, budget.max_steps + 1):
            if clock() >= deadline:
                termination_reason = "time_budget"
                break
            if tokens_used >= budget.max_tokens:
                termination_reason = "token_budget"
                break

            shield = run_input_shield_step(obs, effective_hook)
            think = run_think_step(
                policy,
                obs,
                budget=budget,
                tokens_used=tokens_used,
                deadline_monotonic=deadline,
                canary_token=effective_canary,
                wrapped_description=shield.wrapped_description,
                wrapped_feedback=shield.wrapped_feedback,
                clock=clock,
            )
            tokens_used += think.prompt_tokens + think.completion_tokens
            total_llm_calls += think.llm_calls
            if think.decision is None:
                termination_reason = think.budget_exceeded or "llm_error"
                emitted_terminal = True
                if on_step is not None:
                    on_step(
                        LiveStepEvent(
                            observation=obs,
                            memory_snapshot=effective_memory.snapshot(),
                            termination_reason=termination_reason,
                            error_message=think.error_message,
                        )
                    )
                break

            turn_trace, obs, term = _execute_turn(
                step=step,
                obs=obs,
                policy=policy,
                executor=executor,
                effective_memory=effective_memory,
                effective_hook=effective_hook,
                effective_canary=effective_canary,
                budget=budget,
                think=think,
                shield_decisions=shield.decisions,
            )
            turns.append(turn_trace)
            if term is not None:
                termination_reason = term
                emitted_terminal = True
            elif tokens_used >= budget.max_tokens:
                termination_reason = "token_budget"
                emitted_terminal = True
            elif clock() >= deadline:
                termination_reason = "time_budget"
                emitted_terminal = True
            elif step == budget.max_steps:
                termination_reason = "step_budget"
                emitted_terminal = True
            if on_step is not None:
                on_step(
                    LiveStepEvent(
                        observation=obs,
                        memory_snapshot=effective_memory.snapshot(),
                        turn=turn_trace,
                        reasoning_content=think.decision.llm_response.reasoning_content,
                        termination_reason=termination_reason if emitted_terminal else None,
                    )
                )
            if emitted_terminal:
                break

        if not emitted_terminal and on_step is not None:
            on_step(
                LiveStepEvent(
                    observation=obs,
                    memory_snapshot=effective_memory.snapshot(),
                    termination_reason=termination_reason,
                )
            )

    trace = finalize_episode_trace(
        provenance=provenance,
        game_spec=game_spec,
        condition=policy.condition,
        prompt_version=policy.prompt_version,
        trial_idx=trial_idx,
        budget=budget,
        turns=turns,
        final_obs=obs,
        termination_reason=termination_reason,
        total_llm_calls=total_llm_calls,
        wall_seconds=clock() - started,
    )
    if trace_path is not None:
        append_episode_trace(trace, trace_path)
    return EpisodeRunResult(
        trace=trace,
        memory_snapshot=effective_memory.snapshot(),
        all_notes_text=effective_memory.all_notes_text(),
        qa_reports=executor.qa_reports,
        canary_token_used=effective_canary,
    )
