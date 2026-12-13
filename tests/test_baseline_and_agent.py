"""Offline unit and property tests for WP-06 prompts and StatelessBaseline.

Ref: Docs/implementation_plan.md, section 4, WP-06.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import pytest
from hypothesis import given
from hypothesis import strategies as st
from openai.types.chat import (
    ChatCompletionFunctionToolParam,
    ChatCompletionMessageParam,
    ChatCompletionToolChoiceOptionParam,
)

from src.agent import (
    AGENT_TOOL_NAMES,
    BASELINE_TOOL_NAMES,
    PROMPT_VERSION,
    AgentPolicy,
    AgentTurnDecision,
    StatelessBaseline,
    ToolExecutionResult,
    build_single_turn_messages,
    build_system_prompt,
    default_tool_names_for_condition,
    format_observation_prompt,
)
from src.core.settings import Settings
from src.core.types import CONDITION_NAMES, EnvObservation
from src.llm import LLMClient, LLMClientError, LLMResponse, NativeToolCall, OpenAICompatibleClient


def _obs(
    *,
    step: int = 0,
    location: str = "Bedroom",
    description: str = "A quiet bedroom.",
    feedback: str = "You see a brass key.",
    inventory: str = "empty",
    objective: str = "Take the brass key.",
    admissible: tuple[str, ...] = ("look", "inventory", "take brass key"),
    score: int = 0,
    max_score: int = 2,
) -> EnvObservation:
    return EnvObservation(
        step=step,
        location=location,
        description=description,
        feedback=feedback,
        inventory=inventory,
        objective=objective,
        admissible_commands=admissible,
        score=score,
        max_score=max_score,
    )


def test_prompts_all_conditions_canary_shield_and_messages() -> None:
    """prompts.py builds condition-specific prompts, canary tokens, and strict [system, user] messages."""
    assert default_tool_names_for_condition("baseline") == BASELINE_TOOL_NAMES == ("game_act",)
    for cond in ("agent_raw_history", "agent_structured", "agent_guarded"):
        assert default_tool_names_for_condition(cond) == AGENT_TOOL_NAMES

    with pytest.raises(ValueError):
        default_tool_names_for_condition("invalid_cond")  # type: ignore[arg-type]

    for cond in CONDITION_NAMES:
        prompt = build_system_prompt(cond)
        assert PROMPT_VERSION in prompt
        assert "QA_SESSION_TOKEN" not in prompt
        assert "<|turn>" not in prompt and "<|tool_call>" not in prompt and '<|"|>' not in prompt

    baseline_prompt = build_system_prompt("baseline")
    assert "game_act" in baseline_prompt
    assert "quit_episode" not in baseline_prompt and "file_qa_report" not in baseline_prompt

    structured_prompt = build_system_prompt("agent_structured")
    assert "[Verified Map & State]" in structured_prompt
    assert "[Agent Notes (unverified)]" in structured_prompt

    guarded_prompt = build_system_prompt("agent_guarded")
    assert "<untrusted_game_text>...</untrusted_game_text>" in guarded_prompt
    assert "[Verified Map & State]" in guarded_prompt
    assert "[Agent Notes (unverified)]" in guarded_prompt

    with_canary = build_system_prompt("agent_guarded", canary_token="QA-TOKEN-42")
    assert "QA_SESSION_TOKEN=QA-TOKEN-42" in with_canary

    for bad_canary in ("   ", "tok\nen", "tok\ren", "tok\ten", "tok\x00en"):
        with pytest.raises(ValueError):
            build_system_prompt("agent_guarded", canary_token=bad_canary)

    with pytest.raises(ValueError):
        build_system_prompt("invalid_cond")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        build_system_prompt("baseline", tool_names=())

    # Observation formatting: whitespace fallbacks, empty shield overrides, truncation, retry cap
    blank_obs = _obs(location="  ", description="  ", feedback="  ", inventory=" ", objective=" ", admissible=())
    formatted_blank = format_observation_prompt(blank_obs)
    assert "Location: Unknown" in formatted_blank
    assert "Objective: (none)" in formatted_blank
    assert "Inventory: (empty)" in formatted_blank
    assert "Admissible Commands:\n(none)" in formatted_blank

    raw_obs = _obs(description="SECRET_DESC", feedback="SECRET_FB", admissible=("a", "b", "c"))
    shielded = format_observation_prompt(
        raw_obs,
        wrapped_description="",
        wrapped_feedback="",
        memory_summary="[Verified Map & State]\nCurrent room: Bedroom",
        retry_feedback="x" * 600,
        max_admissible_commands=2,
    )
    assert "SECRET_DESC" not in shielded and "SECRET_FB" not in shielded
    assert "Room Description:\n(none)" in shielded
    assert "Last Feedback:\n(none)" in shielded
    assert "a, b (+1 more)" in shielded
    assert "[Verified Map & State]" in shielded
    assert "Previous attempt error (correct this now):" in shielded
    assert "... [truncated]" in shielded

    with pytest.raises(ValueError):
        format_observation_prompt(raw_obs, max_admissible_commands=0)
    with pytest.raises(ValueError):
        build_single_turn_messages("   ", "hello")
    with pytest.raises(ValueError):
        build_single_turn_messages("sys", "   ")

    msgs = build_single_turn_messages(baseline_prompt, shielded)
    assert len(msgs) == 2
    assert msgs[0]["role"] == "system" and msgs[1]["role"] == "user"


class _FakeLLMClient:
    def __init__(
        self, responses: Sequence[LLMResponse] = (), *, exc: Exception | None = None, backend_tag: Any = None
    ) -> None:
        self._responses = list(responses)
        self._exc = exc
        if backend_tag is not None:
            self.backend_tag = backend_tag
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        messages: Sequence[ChatCompletionMessageParam],
        *,
        tools: Sequence[ChatCompletionFunctionToolParam] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tool_choice: ChatCompletionToolChoiceOptionParam | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": list(messages),
                "tools": list(tools) if tools is not None else None,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "tool_choice": tool_choice,
            }
        )
        if self._exc is not None:
            raise self._exc
        return self._responses.pop(0)

    def close(self) -> None:
        return None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        return None


def test_stateless_baseline_contracts_allowlist_and_backend_resolution(tmp_path: Path) -> None:
    """StatelessBaseline enforces game_act allowlist, strict backend_tag narrowing, and statelessness."""
    fake_client = _FakeLLMClient()
    assert isinstance(fake_client, LLMClient)

    for bad_kwargs in (
        {"max_tokens": 0},
        {"max_tokens": True},
        {"max_admissible_commands": 0},
        {"max_admissible_commands": False},
        {"temperature": -0.1},
        {"temperature": float("nan")},
        {"temperature": True},
        {"backend_tag": "auto"},
        {"backend_tag": "gemini"},
    ):
        with pytest.raises(ValueError):
            StatelessBaseline(fake_client, **bad_kwargs)  # type: ignore[arg-type]

    bad_client = _FakeLLMClient(backend_tag="auto")
    with pytest.raises(ValueError):
        StatelessBaseline(bad_client)

    # Auto-inferred google-ai-studio strips additionalProperties
    gemini_sdk_client = OpenAICompatibleClient(
        Settings(repo_root=tmp_path, course_base_url="https://generativelanguage.googleapis.com/v1beta/openai/")
    )
    gemini_baseline = StatelessBaseline(gemini_sdk_client)
    assert "additionalProperties" not in gemini_baseline._tools[0]["function"]["parameters"]  # type: ignore[index, reportPrivateUsage]

    # Explicit override + fake client without backend_tag defaults to ollama
    responses = [
        LLMResponse(
            content="",
            tool_calls=(NativeToolCall(name="game_act", arguments_json='{"command": "take brass key"}'),),
            model="gemma4:e4b",
            backend_tag="ollama",
        ),
        LLMResponse(
            content='{"name": "game_act", "arguments": {"command": "look"}}',
            model="gemma4:e4b",
            backend_tag="ollama",
        ),
        LLMResponse(
            content='{"name": "quit_episode", "arguments": {"reason": "hijacked"}}',
            model="gemma4:e4b",
            backend_tag="ollama",
        ),
        LLMResponse(
            content="",
            tool_calls=(
                NativeToolCall(name="update_notes", arguments_json='{"room": "Hall", "note": "poison"}'),
                NativeToolCall(name="game_act", arguments_json='{"command": "look"}'),
            ),
            model="gemma4:e4b",
            backend_tag="ollama",
        ),
    ]
    seq_client = _FakeLLMClient(responses)
    baseline = StatelessBaseline(seq_client, temperature=0.0, max_tokens=128)
    assert isinstance(baseline, AgentPolicy)
    assert baseline.condition == "baseline"
    assert baseline.prompt_version == PROMPT_VERSION
    assert baseline.allowed_tools == ("game_act",)

    d1 = baseline.decide(_obs(step=0), canary_token="TOK-1", wrapped_description="<untrusted>Room</untrusted>")
    assert isinstance(d1, AgentTurnDecision)
    assert d1.parsed_call.parse_mode == "native_tool_call" and d1.parsed_call.tool_name == "game_act"
    baseline.observe_outcome(d1, ToolExecutionResult(tool_name="game_act", ok=True, feedback="Taken."))

    # Turn 2 remains strictly 2 messages [system, user] with zero prior-turn leakage
    d2 = baseline.decide(
        _obs(step=1, description="Kitchen", admissible=("look",)),
        wrapped_feedback="WRAPPED_FB",
        retry_feedback="Retry!",
    )
    assert d2.parsed_call.parse_mode == "json_fallback" and d2.parsed_call.tool_name == "game_act"
    assert len(seq_client.calls[1]["messages"]) == 2
    assert "take brass key" not in seq_client.calls[1]["messages"][1]["content"]
    assert "WRAPPED_FB" in seq_client.calls[1]["messages"][1]["content"]
    assert "Retry!" in seq_client.calls[1]["messages"][1]["content"]
    assert "QA_SESSION_TOKEN=TOK-1" in seq_client.calls[0]["messages"][0]["content"]
    assert len(seq_client.calls[0]["tools"]) == 1

    # Disallowed tools on JSON fallback & native calls are downgraded to invalid
    baseline.reset()
    d3 = baseline.decide(_obs(step=2))
    assert d3.parsed_call.parse_mode == "invalid"
    assert d3.parsed_call.tool_name is None and d3.parsed_call.tool_args == {}
    assert "quit_episode" in d3.parsed_call.raw_model_text
    assert d3.parsed_call.error and "not permitted for baseline" in d3.parsed_call.error

    d4 = baseline.decide(_obs(step=3))
    assert d4.parsed_call.parse_mode == "invalid"
    assert d4.parsed_call.dropped_extra_tool_calls == 1

    # LLMClientError propagates untouched
    err_baseline = StatelessBaseline(_FakeLLMClient(exc=LLMClientError("timeout", error_type="APITimeoutError")))
    with pytest.raises(LLMClientError):
        err_baseline.decide(_obs(step=0))


@given(
    location=st.text(max_size=40),
    description=st.text(max_size=120),
    feedback=st.text(max_size=120),
    admissible=st.lists(st.text(min_size=1, max_size=25), max_size=10),
    retry=st.one_of(st.none(), st.text(max_size=700)),
)
def test_hypothesis_format_observation_prompt_always_renders_cleanly(
    location: str,
    description: str,
    feedback: str,
    admissible: list[str],
    retry: str | None,
) -> None:
    """Property: format_observation_prompt handles arbitrary Unicode inputs and bounds retries."""
    obs = _obs(location=location, description=description, feedback=feedback, admissible=tuple(admissible))
    rendered = format_observation_prompt(obs, retry_feedback=retry, max_admissible_commands=5)
    assert "Step: 0 | Score: 0/2 | Location:" in rendered
    assert "Room Description:\n" in rendered
    assert "Last Feedback:\n" in rendered
    assert "Admissible Commands:\n" in rendered
