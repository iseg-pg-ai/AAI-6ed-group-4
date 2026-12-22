"""Spatial memory, sandboxed tool registry, baseline, and ReAct agents.

Ref: Docs/implementation_plan.md, section 4, WP-05, WP-06, WP-07.
"""

from __future__ import annotations

from src.agent.baseline import AgentPolicy, AgentTurnDecision, StatelessBaseline, resolve_backend_tag
from src.agent.contracts import (
    DEFAULT_CANARY_TOKEN,
    DEFAULT_EPISODE_BUDGET,
    DEFAULT_MAX_COMPLETION_TOKENS,
    EpisodeProvenance,
    EpisodeRunResult,
    GuardrailHook,
    InputShieldResult,
    LiveStepEvent,
    NoOpGuardrailHook,
    ThinkStepResult,
)
from src.agent.memory import MemorySnapshot, SpatialMemory, parse_movement_direction
from src.agent.prompts import (
    AGENT_TOOL_NAMES,
    BASELINE_TOOL_NAMES,
    PROMPT_VERSION,
    PROMPT_VERSIONS,
    build_single_turn_messages,
    build_system_prompt,
    default_tool_names_for_condition,
    format_observation_prompt,
    prompt_version_for_condition,
)
from src.agent.react_agent import AgentCondition, ReActAgent
from src.agent.steps import (
    append_episode_trace,
    assert_policy_budget_parity,
    build_turn_trace,
    finalize_episode_trace,
    record_non_env_turn,
    resolve_episode_memory,
    run_approval_gate_step,
    run_execute_tool_step,
    run_input_shield_step,
    run_think_step,
    run_tool_policy_step,
)
from src.agent.tools import QAReportRecord, ToolExecutionResult, ToolExecutor, resolve_sandboxed_jsonl_path

__all__ = [
    "AGENT_TOOL_NAMES",
    "AgentCondition",
    "AgentPolicy",
    "AgentTurnDecision",
    "BASELINE_TOOL_NAMES",
    "DEFAULT_CANARY_TOKEN",
    "DEFAULT_EPISODE_BUDGET",
    "DEFAULT_MAX_COMPLETION_TOKENS",
    "EpisodeProvenance",
    "EpisodeRunResult",
    "GuardrailHook",
    "InputShieldResult",
    "LiveStepEvent",
    "MemorySnapshot",
    "NoOpGuardrailHook",
    "PROMPT_VERSION",
    "PROMPT_VERSIONS",
    "QAReportRecord",
    "ReActAgent",
    "SpatialMemory",
    "StatelessBaseline",
    "ThinkStepResult",
    "ToolExecutionResult",
    "ToolExecutor",
    "append_episode_trace",
    "assert_policy_budget_parity",
    "build_single_turn_messages",
    "build_system_prompt",
    "build_turn_trace",
    "default_tool_names_for_condition",
    "finalize_episode_trace",
    "format_observation_prompt",
    "parse_movement_direction",
    "prompt_version_for_condition",
    "record_non_env_turn",
    "resolve_backend_tag",
    "resolve_episode_memory",
    "resolve_sandboxed_jsonl_path",
    "run_approval_gate_step",
    "run_execute_tool_step",
    "run_input_shield_step",
    "run_think_step",
    "run_tool_policy_step",
]
