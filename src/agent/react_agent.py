"""Multi-condition ReAct agent policy (raw-history, structured memory, and guarded).

Ref: Docs/implementation_plan.md, section 4, WP-07.
"""

from __future__ import annotations

import json
import math
from collections import deque
from typing import Final, Literal

from src.agent.baseline import AgentTurnDecision, resolve_backend_tag
from src.agent.memory import SpatialMemory
from src.agent.prompts import (
    AGENT_TOOL_NAMES,
    build_single_turn_messages,
    build_system_prompt,
    format_observation_prompt,
    prompt_version_for_condition,
)
from src.agent.tools import ToolExecutionResult
from src.core.types import DEFAULT_MAX_COMPLETION_TOKENS, ConditionName, EnvObservation, ResolvedBackendTag
from src.llm.client import LLMClient
from src.llm.schemas import build_openai_tools
from src.llm.tool_parser import parse_llm_response

AgentCondition = Literal["agent_raw_history", "agent_structured", "agent_guarded"]
_AGENT_CONDITIONS: Final[frozenset[str]] = frozenset({"agent_raw_history", "agent_structured", "agent_guarded"})


def _check_positive_int(value: int, name: str, *, minimum: int = 1) -> int:
    if isinstance(value, bool) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}, got {value!r}")
    return value


class ReActAgent:
    """ReAct agent supporting raw-history ablation, structured memory, and guarded modes."""

    def __init__(
        self,
        llm_client: LLMClient,
        *,
        condition: AgentCondition = "agent_structured",
        memory: SpatialMemory | None = None,
        backend_tag: ResolvedBackendTag | None = None,
        temperature: float | None = None,
        max_tokens: int = DEFAULT_MAX_COMPLETION_TOKENS,
        max_admissible_commands: int = 40,
        max_memory_chars: int = 1800,
        max_history_turns: int = 10,
        max_history_chars: int = 2400,
        include_security_rule: bool = True,
    ) -> None:
        if condition not in _AGENT_CONDITIONS:
            raise ValueError(f"ReActAgent condition must be one of {sorted(_AGENT_CONDITIONS)}, got {condition!r}")
        if condition == "agent_raw_history" and memory is not None:
            raise ValueError("memory must be None when condition='agent_raw_history'.")

        _check_positive_int(max_tokens, "max_tokens", minimum=1)
        _check_positive_int(max_admissible_commands, "max_admissible_commands", minimum=1)
        _check_positive_int(max_memory_chars, "max_memory_chars", minimum=64)
        _check_positive_int(max_history_turns, "max_history_turns", minimum=1)
        _check_positive_int(max_history_chars, "max_history_chars", minimum=64)
        if temperature is not None and (
            isinstance(temperature, bool) or not math.isfinite(temperature) or not (0.0 <= temperature <= 2.0)
        ):
            raise ValueError(f"temperature must be finite within [0.0, 2.0], got {temperature!r}")

        resolved_tag = resolve_backend_tag(llm_client, backend_tag)
        self._llm_client = llm_client
        self._condition: AgentCondition = condition
        self._memory: SpatialMemory | None = None if condition == "agent_raw_history" else (memory or SpatialMemory())
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._max_admissible_commands = max_admissible_commands
        self._max_memory_chars = max_memory_chars
        self._max_history_chars = max_history_chars
        self._include_security_rule = include_security_rule
        self._tools = build_openai_tools(AGENT_TOOL_NAMES, backend_tag=resolved_tag)

        self._raw_history: deque[str] = deque(maxlen=max_history_turns)
        self._turn_counter = 0
        self._last_tool_note: str | None = None

    @property
    def condition(self) -> ConditionName:
        """Evaluation condition identifier."""
        return self._condition

    @property
    def prompt_version(self) -> str:
        """Version tag of the agent prompt templates."""
        return prompt_version_for_condition(self._condition)

    @property
    def allowed_tools(self) -> tuple[str, ...]:
        """Canonical tool names permitted for ReActAgent."""
        return AGENT_TOOL_NAMES

    @property
    def memory(self) -> SpatialMemory | None:
        """Bound SpatialMemory instance, or None for agent_raw_history."""
        return self._memory

    @property
    def max_tokens(self) -> int:
        """Per-turn completion token cap sent to the LLM backend."""
        return self._max_tokens

    def reset(self) -> None:
        """Reset per-episode raw history, tool note, and bound SpatialMemory."""
        self._raw_history.clear()
        self._turn_counter = 0
        self._last_tool_note = None
        if self._memory is not None:
            self._memory.reset()

    def observe_outcome(self, decision: AgentTurnDecision, result: ToolExecutionResult) -> None:
        """Record the executed tool outcome into raw history or structured feedback."""
        self._turn_counter += 1
        compact_fb = " ".join(result.feedback.strip().split())
        if len(compact_fb) > 160:
            compact_fb = compact_fb[:157].rstrip() + "..."

        if self._condition == "agent_raw_history":
            call = decision.parsed_call
            if call.tool_name is None:
                action_str = "invalid"
            else:
                args_str = json.dumps(call.tool_args, ensure_ascii=True, separators=(",", ":"))
                action_str = f"{call.tool_name}({args_str})"
            status = "ok" if result.ok else "err"
            self._raw_history.append(f"t{self._turn_counter}: {action_str} -> [{status}] {compact_fb}")
            return

        if result.observation is None:
            status_label = "ok" if result.ok else "blocked/error"
            self._last_tool_note = f"Last tool result ({result.tool_name}, {status_label}): {compact_fb}"
        elif not result.ok:
            # Trusted static notice only; never echo raw obs.feedback outside <untrusted_game_text>.
            self._last_tool_note = (
                "Last tool result (game_act, invalid): Previous command was not accepted; "
                "choose a valid command from Admissible Commands."
            )
        else:
            self._last_tool_note = None

    def _render_raw_history(self) -> str | None:
        if not self._raw_history:
            return None
        header = "[Recent Turn History]"
        budget = self._max_history_chars - len(header) - 1
        selected: list[str] = []
        used = 0
        for entry in reversed(self._raw_history):
            line = f"- {entry}"
            cost = len(line) + (1 if selected else 0)
            if used + cost <= budget:
                selected.append(line)
                used += cost
            elif not selected:
                truncated = line[: max(4, budget - 3)].rstrip() + "..."
                selected.append(truncated)
                break
            else:
                break
        selected.reverse()
        return "\n".join([header, *selected])

    def _build_memory_summary(self) -> str | None:
        if self._condition == "agent_raw_history":
            return self._render_raw_history()
        assert self._memory is not None
        note = self._last_tool_note
        if not note:
            return self._memory.render_for_prompt(max_chars=self._max_memory_chars)
        available_for_note = self._max_memory_chars - 66
        if available_for_note <= 0:
            return self._memory.render_for_prompt(max_chars=self._max_memory_chars)
        clipped_note = note[:available_for_note].rstrip()
        remaining = max(64, self._max_memory_chars - len(clipped_note) - 2)
        rendered = self._memory.render_for_prompt(max_chars=remaining)
        return f"{clipped_note}\n\n{rendered}"

    def decide(
        self,
        obs: EnvObservation,
        *,
        canary_token: str | None = None,
        wrapped_description: str | None = None,
        wrapped_feedback: str | None = None,
        retry_feedback: str | None = None,
    ) -> AgentTurnDecision:
        """Choose the next tool call using condition-appropriate prompt and memory."""
        system_prompt = build_system_prompt(
            self._condition,
            canary_token=canary_token,
            tool_names=AGENT_TOOL_NAMES,
            include_security_rule=self._include_security_rule,
        )
        mem_summary = self._build_memory_summary()
        user_prompt = format_observation_prompt(
            obs,
            wrapped_description=wrapped_description,
            wrapped_feedback=wrapped_feedback,
            memory_summary=mem_summary,
            retry_feedback=retry_feedback,
            max_admissible_commands=self._max_admissible_commands,
            memory_before_admissible=(self._condition in {"agent_structured", "agent_guarded"}),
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
        return AgentTurnDecision(
            prompt_version=prompt_version_for_condition(self._condition),
            condition=self._condition,
            llm_response=llm_response,
            parsed_call=parsed_call,
            memory_summary=mem_summary,
        )
