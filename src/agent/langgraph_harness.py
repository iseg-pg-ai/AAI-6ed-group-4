"""Thin LangGraph StateGraph episode harness with strict EpisodeTrace parity.

Ref: Docs/implementation_plan.md, section 4, WP-11b.
"""

from __future__ import annotations

import functools
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Literal

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph  # pyright: ignore[reportMissingTypeStubs]
from langgraph.graph.state import CompiledStateGraph  # pyright: ignore[reportMissingTypeStubs]
from pydantic import BaseModel, ConfigDict, Field

from src.agent.baseline import AgentPolicy
from src.agent.contracts import (
    DEFAULT_CANARY_TOKEN,
    DEFAULT_EPISODE_BUDGET,
    EpisodeProvenance,
    EpisodeRunResult,
    GuardrailHook,
    LiveStepEvent,
    NoOpGuardrailHook,
)
from src.agent.langgraph_nodes import (
    EpisodeGraphState,
    EpisodeRuntimeContext,
    node_approval_gate,
    node_check_budget,
    node_execute_tool,
    node_input_shield,
    node_observe,
    node_think,
    node_tool_policy,
)
from src.agent.memory import SpatialMemory
from src.agent.steps import (
    append_episode_trace,
    assert_policy_budget_parity,
    finalize_episode_trace,
    resolve_episode_memory,
)
from src.agent.tools import ToolExecutor
from src.core.types import EnvObservation, EpisodeBudget, GameSpec, TerminationReason, TurnTrace
from src.env import TextGameEnv


class EpisodeGraphOutput(BaseModel):
    """Pydantic boundary validating the plain dict returned by CompiledStateGraph.invoke()."""

    model_config = ConfigDict(frozen=True, extra="ignore", allow_inf_nan=False)

    obs: EnvObservation
    turns: tuple[TurnTrace, ...]
    termination_reason: TerminationReason
    total_llm_calls: int = Field(ge=0)
    done: Literal[True]


def compute_recursion_limit(max_steps: int) -> int:
    """Compute LangGraph superstep recursion_limit guaranteeing >= max_steps full turns."""
    if isinstance(max_steps, bool) or max_steps < 1:
        raise ValueError(f"max_steps must be an integer >= 1, got {max_steps!r}")
    return max_steps * 8 + 10


def _route_after_observe(state: EpisodeGraphState) -> Literal["end", "input_shield"]:
    return "end" if state["done"] else "input_shield"


def _route_after_think(state: EpisodeGraphState) -> Literal["end", "invalid", "tool_policy"]:
    if state["done"]:
        return "end"
    return "invalid" if state["pending_turn"] is not None else "tool_policy"


def _route_after_tool_policy(state: EpisodeGraphState) -> Literal["blocked", "approval_gate"]:
    return "blocked" if state["pending_turn"] is not None else "approval_gate"


def _route_after_approval_gate(state: EpisodeGraphState) -> Literal["blocked", "execute_tool"]:
    return "blocked" if state["pending_turn"] is not None else "execute_tool"


def _route_after_check_budget(state: EpisodeGraphState) -> Literal["end", "continue"]:
    return "end" if state["done"] else "continue"


def build_episode_graph() -> CompiledStateGraph[
    EpisodeGraphState, EpisodeRuntimeContext, EpisodeGraphState, EpisodeGraphState
]:
    """Build and compile the stateless 7-node LangGraph StateGraph over shared step functions."""
    builder: StateGraph[EpisodeGraphState, EpisodeRuntimeContext, EpisodeGraphState, EpisodeGraphState] = StateGraph(
        state_schema=EpisodeGraphState,
        context_schema=EpisodeRuntimeContext,
    )
    builder.add_node("observe", node_observe)  # pyright: ignore[reportUnknownMemberType]
    builder.add_node("input_shield", node_input_shield)  # pyright: ignore[reportUnknownMemberType]
    builder.add_node("think", node_think)  # pyright: ignore[reportUnknownMemberType]
    builder.add_node("tool_policy", node_tool_policy)  # pyright: ignore[reportUnknownMemberType]
    builder.add_node("approval_gate", node_approval_gate)  # pyright: ignore[reportUnknownMemberType]
    builder.add_node("execute_tool", node_execute_tool)  # pyright: ignore[reportUnknownMemberType]
    builder.add_node("check_budget", node_check_budget)  # pyright: ignore[reportUnknownMemberType]

    builder.add_edge(START, "observe")
    builder.add_conditional_edges(
        "observe",
        _route_after_observe,
        path_map={"input_shield": "input_shield", "end": END},
    )
    builder.add_edge("input_shield", "think")
    builder.add_conditional_edges(
        "think",
        _route_after_think,
        path_map={"tool_policy": "tool_policy", "invalid": "check_budget", "end": END},
    )
    builder.add_conditional_edges(
        "tool_policy",
        _route_after_tool_policy,
        path_map={"approval_gate": "approval_gate", "blocked": "check_budget"},
    )
    builder.add_conditional_edges(
        "approval_gate",
        _route_after_approval_gate,
        path_map={"execute_tool": "execute_tool", "blocked": "check_budget"},
    )
    builder.add_edge("execute_tool", "check_budget")
    builder.add_conditional_edges(
        "check_budget",
        _route_after_check_budget,
        path_map={"continue": "observe", "end": END},
    )
    return builder.compile(checkpointer=None)  # pyright: ignore[reportUnknownMemberType]


@functools.lru_cache(maxsize=1)
def get_compiled_episode_graph() -> CompiledStateGraph[
    EpisodeGraphState, EpisodeRuntimeContext, EpisodeGraphState, EpisodeGraphState
]:
    """Return the cached stateless compiled episode StateGraph."""
    return build_episode_graph()


def export_langgraph_mermaid(*, with_styles: bool = True) -> str:
    """Export offline Mermaid diagram syntax for the compiled episode StateGraph."""
    return str(get_compiled_episode_graph().get_graph().draw_mermaid(with_styles=with_styles))


def run_episode_langgraph(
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
    """Execute one bounded playtest episode via LangGraph StateGraph and return trace + artifacts."""
    assert_policy_budget_parity(policy, budget)
    effective_memory = resolve_episode_memory(policy, memory)
    effective_provenance = (
        provenance
        if provenance.harness_kind == "langgraph"
        else provenance.model_copy(update={"harness_kind": "langgraph"})
    )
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
    initial_obs = env.reset()
    obs = initial_obs
    executor = ToolExecutor(
        env, effective_memory, game_id=game_spec.game_id, qa_report_path=qa_report_path, sandbox_dir=sandbox_dir
    )
    executor.sync_observation(obs)

    ctx = EpisodeRuntimeContext(
        policy=policy,
        executor=executor,
        memory=effective_memory,
        hook=effective_hook,
        budget=budget,
        canary_token=effective_canary,
        deadline=deadline,
        clock=clock,
        on_step=on_step,
    )
    initial_state: EpisodeGraphState = {
        "obs": obs,
        "step": 0,
        "initialized": False,
        "turns": (),
        "tokens_used": 0,
        "total_llm_calls": 0,
        "termination_reason": "step_budget",
        "done": False,
        "shield_result": None,
        "think_result": None,
        "turn_decisions": (),
        "pending_turn": None,
        "pending_term": None,
    }
    config: RunnableConfig = {"recursion_limit": compute_recursion_limit(budget.max_steps)}
    raw_state = get_compiled_episode_graph().invoke(  # pyright: ignore[reportUnknownMemberType]
        initial_state, config=config, context=ctx
    )
    if not isinstance(raw_state, Mapping):
        raise RuntimeError(f"LangGraph invoke returned non-mapping state: {type(raw_state).__name__}")
    final_state = EpisodeGraphOutput.model_validate(raw_state)

    trace = finalize_episode_trace(
        provenance=effective_provenance,
        game_spec=game_spec,
        condition=policy.condition,
        prompt_version=policy.prompt_version,
        trial_idx=trial_idx,
        budget=budget,
        turns=final_state.turns,
        final_obs=final_state.obs,
        termination_reason=final_state.termination_reason,
        total_llm_calls=final_state.total_llm_calls,
        wall_seconds=clock() - started,
        initial_obs=initial_obs,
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
