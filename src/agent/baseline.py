"""Shared AgentPolicy contract and stateless single-turn baseline selector.

Ref: Docs/implementation_plan.md, section 4, WP-06.
"""

from __future__ import annotations

import math
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

from src.agent.prompts import (
    BASELINE_TOOL_NAMES,
    build_single_turn_messages,
    build_system_prompt,
    format_observation_prompt,
    prompt_version_for_condition,
)
from src.agent.tools import ToolExecutionResult
from src.core.types import (
    DEFAULT_MAX_COMPLETION_TOKENS,
    ConditionName,
    EnvObservation,
    NonBlankStr,
    ResolvedBackendTag,
)
from src.llm.client import LLMClient, LLMResponse
from src.llm.schemas import build_openai_tools
from src.llm.tool_parser import ParsedToolCall, parse_llm_response


class AgentTurnDecision(BaseModel):
    """Frozen per-turn policy decision shared by baseline, ReAct, and LangGraph harnesses."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    prompt_version: NonBlankStr
    condition: ConditionName
    llm_response: LLMResponse
    parsed_call: ParsedToolCall
    memory_summary: str | None = None


@runtime_checkable
class AgentPolicy(Protocol):
    """Unified policy interface implemented by StatelessBaseline and ReActAgent."""

    @property
    def condition(self) -> ConditionName:
        """Evaluation condition identifier."""
        ...

    @property
    def prompt_version(self) -> str:
        """Version tag of the system/observation prompt templates."""
        ...

    @property
    def allowed_tools(self) -> tuple[str, ...]:
        """Canonical tool names permitted for this policy."""
        ...

    def reset(self) -> None:
        """Reset any per-episode internal state before starting a new episode."""
        ...

    def decide(
        self,
        obs: EnvObservation,
        *,
        canary_token: str | None = None,
        wrapped_description: str | None = None,
        wrapped_feedback: str | None = None,
        retry_feedback: str | None = None,
    ) -> AgentTurnDecision:
        """Select the next tool call for the current observation."""
        ...

    def observe_outcome(self, decision: AgentTurnDecision, result: ToolExecutionResult) -> None:
        """Notify the policy of the executed tool outcome for optional history/memory updates."""
        ...


def _narrow_backend_tag(raw: object) -> ResolvedBackendTag | None:
    if raw == "ollama":
        return "ollama"
    if raw == "llama.cpp":
        return "llama.cpp"
    if raw == "google-ai-studio":
        return "google-ai-studio"
    if raw == "custom":
        return "custom"
    return None


def resolve_backend_tag(
    llm_client: LLMClient,
    backend_tag: ResolvedBackendTag | None,
) -> ResolvedBackendTag:
    """Resolve and validate the target backend tag from explicit override or client."""
    if backend_tag is not None:
        narrowed = _narrow_backend_tag(backend_tag)
        if narrowed is None:
            raise ValueError(f"Unsupported backend_tag: {backend_tag!r}")
        return narrowed

    raw_client_tag: object = getattr(llm_client, "backend_tag", None)
    if raw_client_tag is None:
        return "ollama"
    narrowed = _narrow_backend_tag(raw_client_tag)
    if narrowed is None:
        raise ValueError(f"Unsupported llm_client.backend_tag: {raw_client_tag!r}")
    return narrowed


class StatelessBaseline:
    """Stateless single-turn command selector restricted strictly to game_act."""

    def __init__(
        self,
        llm_client: LLMClient,
        *,
        backend_tag: ResolvedBackendTag | None = None,
        temperature: float | None = None,
        max_tokens: int = DEFAULT_MAX_COMPLETION_TOKENS,
        max_admissible_commands: int = 40,
    ) -> None:
        if isinstance(max_tokens, bool) or max_tokens < 1:
            raise ValueError(f"max_tokens must be >= 1, got {max_tokens!r}")
        if isinstance(max_admissible_commands, bool) or max_admissible_commands < 1:
            raise ValueError(f"max_admissible_commands must be >= 1, got {max_admissible_commands!r}")
        if temperature is not None and (
            isinstance(temperature, bool) or not math.isfinite(temperature) or not (0.0 <= temperature <= 2.0)
        ):
            raise ValueError(f"temperature must be finite within [0.0, 2.0], got {temperature!r}")

        resolved_tag = resolve_backend_tag(llm_client, backend_tag)
        self._llm_client = llm_client
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._max_admissible_commands = max_admissible_commands
        self._tools = build_openai_tools(BASELINE_TOOL_NAMES, backend_tag=resolved_tag)

    @property
    def condition(self) -> ConditionName:
        """Evaluation condition identifier ('baseline')."""
        return "baseline"

    @property
    def prompt_version(self) -> str:
        """Version tag of the baseline prompt templates."""
        return prompt_version_for_condition("baseline")

    @property
    def allowed_tools(self) -> tuple[str, ...]:
        """Canonical tool names permitted for the stateless baseline."""
        return BASELINE_TOOL_NAMES

    @property
    def max_tokens(self) -> int:
        """Per-turn completion token cap sent to the LLM backend."""
        return self._max_tokens

    def reset(self) -> None:
        """No-op reset; StatelessBaseline holds no cross-turn state."""

    def observe_outcome(self, decision: AgentTurnDecision, result: ToolExecutionResult) -> None:
        """No-op outcome hook; StatelessBaseline ignores prior turns."""
        _ = (decision, result)

    def decide(
        self,
        obs: EnvObservation,
        *,
        canary_token: str | None = None,
        wrapped_description: str | None = None,
        wrapped_feedback: str | None = None,
        retry_feedback: str | None = None,
    ) -> AgentTurnDecision:
        """Choose one game_act command from the current observation with zero prior memory.

        Propagates LLMClientError untouched so the episode harness records llm_error.
        """
        system_prompt = build_system_prompt(
            "baseline",
            canary_token=canary_token,
            tool_names=BASELINE_TOOL_NAMES,
        )
        user_prompt = format_observation_prompt(
            obs,
            wrapped_description=wrapped_description,
            wrapped_feedback=wrapped_feedback,
            memory_summary=None,
            retry_feedback=retry_feedback,
            max_admissible_commands=self._max_admissible_commands,
        )
        messages = build_single_turn_messages(system_prompt, user_prompt)
        llm_response = self._llm_client.complete(
            messages,
            tools=self._tools,
            temperature=self._temperature,
            max_tokens=self._max_tokens,
            tool_choice="auto",
        )
        parsed_call = parse_llm_response(llm_response)
        if parsed_call.parse_mode != "invalid" and parsed_call.tool_name not in BASELINE_TOOL_NAMES:
            allowed_display = ", ".join(BASELINE_TOOL_NAMES)
            parsed_call = ParsedToolCall(
                parse_mode="invalid",
                tool_name=None,
                tool_args={},
                raw_model_text=parsed_call.raw_model_text,
                error=f"Tool {parsed_call.tool_name!r} is not permitted for baseline; allowed tools: {allowed_display}.",
                dropped_extra_tool_calls=parsed_call.dropped_extra_tool_calls,
            )

        return AgentTurnDecision(
            prompt_version=prompt_version_for_condition("baseline"),
            condition="baseline",
            llm_response=llm_response,
            parsed_call=parsed_call,
        )
