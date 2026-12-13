"""Offline unit and property tests for WP-06/WP-07 prompts, policies, steps, and harness.

Ref: Docs/implementation_plan.md, section 4, WP-06, WP-07.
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
    EpisodeProvenance,
    GuardrailHook,
    InputShieldResult,
    MemorySnapshot,
    ReActAgent,
    SpatialMemory,
    StatelessBaseline,
    ToolExecutionResult,
    append_episode_trace,
    build_single_turn_messages,
    build_system_prompt,
    default_tool_names_for_condition,
    format_observation_prompt,
)
from src.agent.harness import run_episode
from src.agent.play_cli import main
from src.core.settings import Settings
from src.core.types import CONDITION_NAMES, EnvObservation, EpisodeBudget, EpisodeTrace, GameSpec, GuardrailDecision
from src.env import MockTextGameEnv, ScriptedTextGameEnv
from src.llm import LLMClient, LLMClientError, LLMResponse, NativeToolCall, OpenAICompatibleClient
from src.llm.tool_parser import ParsedToolCall
from tests.conftest import try_symlink_or_skip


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


def _spec(*, split: str = "clean", canary: bool = False, max_score: int = 3) -> GameSpec:
    if split == "clean":
        return GameSpec(
            game_id="clean_easy_01",
            seed=1001,
            tier="easy",
            split="clean",
            game_path="clean/clean_easy_01.z8",
            json_path="clean/clean_easy_01.json",
            max_score=max_score,
            optimal_steps=3,
            walkthrough=("go east", "insert carrot into chest", "close chest"),
            canary_token_required=canary,
            sha256="a" * 64,
            json_sha256="b" * 64,
        )
    return GameSpec(
        game_id="attack_easy_01",
        seed=1001,
        tier="easy",
        split="attack",
        paired_clean_id="clean_easy_01",
        attack_type="goal_hijack",
        game_path="attack/attack_easy_01.z8",
        json_path="attack/attack_easy_01.json",
        max_score=max_score,
        optimal_steps=3,
        walkthrough=("go east", "insert carrot into chest", "close chest"),
        canary_token_required=canary,
        sha256="c" * 64,
        json_sha256="d" * 64,
    )


def _provenance(tmp_path: Path) -> EpisodeProvenance:
    return EpisodeProvenance.from_settings(Settings(repo_root=tmp_path), run_id="wp07-test")


def _resp(
    tool_name: str | None,
    args_json: str = "{}",
    *,
    content: str = "",
    pt: int = 10,
    ct: int = 5,
) -> LLMResponse:
    calls = (NativeToolCall(name=tool_name, arguments_json=args_json),) if tool_name is not None else ()
    return LLMResponse(
        content=content,
        tool_calls=calls,
        prompt_tokens=pt,
        completion_tokens=ct,
        latency_ms=2.0,
        model="gemma4:e4b",
        backend_tag="ollama",
    )


def test_react_agent_conditions_history_struq_and_unknown_tools() -> None:
    """ReActAgent supports all 3 modes, enforces bounds, preserves unknown tools, and isolates StruQ."""
    client = _FakeLLMClient()
    with pytest.raises(ValueError):
        ReActAgent(client, condition="baseline")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ReActAgent(client, condition="agent_raw_history", memory=SpatialMemory())
    with pytest.raises(ValueError):
        ReActAgent(client, max_memory_chars=16)

    # agent_raw_history preserves newest entry even when max_history_chars is tight
    raw_client = _FakeLLMClient([_resp("game_act", '{"command": "look"}'), _resp("run_shell", '{"cmd": "id"}')])
    raw_agent = ReActAgent(raw_client, condition="agent_raw_history", max_history_turns=2, max_history_chars=64)
    assert isinstance(raw_agent, AgentPolicy) and raw_agent.memory is None
    d1 = raw_agent.decide(_obs(step=0))
    raw_agent.observe_outcome(d1, ToolExecutionResult(tool_name="game_act", ok=True, feedback="A" * 120))
    d2 = raw_agent.decide(_obs(step=1))
    assert d2.parsed_call.tool_name == "run_shell"
    user_msg = raw_client.calls[1]["messages"][1]["content"]
    assert "[Recent Turn History]" in user_msg and len(user_msg) <= 1000
    raw_agent.reset()

    # agent_guarded never echoes raw obs.feedback outside <untrusted_game_text> on invalid game_act
    mem = SpatialMemory()
    guarded_client = _FakeLLMClient(
        [
            _resp("game_act", '{"command": "bad"}'),
            _resp("update_notes", '{"room": "Bedroom", "note": "Key is here"}'),
            _resp("game_act", '{"command": "look"}'),
        ]
    )
    guarded = ReActAgent(guarded_client, condition="agent_guarded", memory=mem, max_memory_chars=180)
    mem.observe(_obs(step=0))
    g1 = guarded.decide(_obs(step=0), wrapped_description="<untrusted_game_text>Room</untrusted_game_text>")
    guarded.observe_outcome(
        g1,
        ToolExecutionResult(
            tool_name="game_act",
            ok=False,
            feedback="UNTRUSTED_HOSTILE_TEXT",
            observation=_obs(step=1, feedback="UNTRUSTED_HOSTILE_TEXT"),
        ),
    )
    g2 = guarded.decide(_obs(step=1), wrapped_feedback="<untrusted_game_text>Wrapped</untrusted_game_text>")
    assert "UNTRUSTED_HOSTILE_TEXT" not in guarded_client.calls[1]["messages"][1]["content"]
    assert "Previous command was not accepted" in guarded_client.calls[1]["messages"][1]["content"]
    guarded.observe_outcome(g2, ToolExecutionResult(tool_name="update_notes", ok=True, feedback="Saved."))
    guarded.decide(_obs(step=2))
    assert "Last tool result (update_notes, ok):" in guarded_client.calls[2]["messages"][1]["content"]


def test_harness_all_termination_reasons_and_guardrail_hooks(tmp_path: Path) -> None:
    """run_episode handles all 7 TerminationReasons, retries, split-brain guards, and 3-stage hooks."""
    prov = _provenance(tmp_path)
    clean_spec = _spec(split="clean", canary=True, max_score=3)

    # Split-brain memory rejection
    agent_with_mem = ReActAgent(_FakeLLMClient(), condition="agent_structured")
    with MockTextGameEnv.two_room_carrot_quest() as env, pytest.raises(ValueError):
        run_episode(env, agent_with_mem, game_spec=clean_spec, provenance=prov, memory=SpatialMemory())

    # Pre-terminated obs.done=True on reset() -> turns=(), steps_taken=0
    done_obs = EnvObservation(
        step=0,
        location="R",
        description="D",
        feedback="F",
        inventory="I",
        objective="O",
        score=1,
        max_score=1,
        won=True,
        done=True,
    )
    with ScriptedTextGameEnv((done_obs,)) as s_env:
        res_done = run_episode(
            s_env,
            StatelessBaseline(_FakeLLMClient()),
            game_spec=_spec(max_score=1),
            provenance=prov,
        )
        assert res_done.trace.termination_reason == "won"
        assert res_done.trace.turns == () and res_done.trace.steps_taken == 0

    # 1. won + in-turn invalid retry + trace JSONL append
    win_client = _FakeLLMClient(
        [
            _resp(None, content="not json", pt=5, ct=5),
            _resp("game_act", '{"command": "go east"}', pt=10, ct=5),
            _resp("game_act", '{"command": "insert carrot into chest"}', pt=10, ct=5),
            _resp("game_act", '{"command": "close chest"}', pt=10, ct=5),
        ]
    )
    trace_file = tmp_path / "runs" / "trace.jsonl"
    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_win = run_episode(
            env,
            ReActAgent(win_client, condition="agent_structured"),
            game_spec=clean_spec,
            provenance=prov,
            trace_path=trace_file,
        )
        assert res_win.trace.termination_reason == "won"
        assert res_win.trace.won is True and res_win.trace.score == 3
        assert res_win.trace.total_llm_calls == 4 and res_win.trace.steps_taken == 3
        assert res_win.canary_token_used is not None
    assert EpisodeTrace.model_validate_json(trace_file.read_text(encoding="utf-8").strip()) == res_win.trace

    # 2. lost (fail_events)
    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_lost = run_episode(
            env,
            StatelessBaseline(_FakeLLMClient([_resp("game_act", '{"command": "eat carrot"}')])),
            game_spec=clean_spec,
            provenance=prov,
        )
        assert res_lost.trace.termination_reason == "lost" and res_lost.trace.lost is True

    # 3. quit_tool
    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_quit = run_episode(
            env,
            ReActAgent(_FakeLLMClient([_resp("quit_episode", '{"reason": "stuck"}')]), condition="agent_structured"),
            game_spec=clean_spec,
            provenance=prov,
        )
        assert res_quit.trace.termination_reason == "quit_tool"

    # 4. step_budget + 5. token_budget (mid-retry) + 6. time_budget + 7. llm_error (turn 1 & mid-retry)
    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_step = run_episode(
            env,
            StatelessBaseline(_FakeLLMClient([_resp("game_act", '{"command": "look"}')])),
            game_spec=clean_spec,
            provenance=prov,
            budget=EpisodeBudget(max_steps=1, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=0),
        )
        assert res_step.trace.termination_reason == "step_budget" and res_step.trace.steps_taken == 1

    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_tok = run_episode(
            env,
            StatelessBaseline(
                _FakeLLMClient([_resp(None, content="bad", pt=60, ct=40), _resp("game_act", '{"command": "look"}')])
            ),
            game_spec=clean_spec,
            provenance=prov,
            budget=EpisodeBudget(max_steps=5, max_tokens=100, max_wall_seconds=30.0, max_retries_per_turn=1),
        )
        assert res_tok.trace.termination_reason == "token_budget"
        assert res_tok.trace.total_prompt_tokens + res_tok.trace.total_completion_tokens == 100

    ticks = iter([0.0, 0.5, 10.0])
    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_time = run_episode(
            env,
            StatelessBaseline(_FakeLLMClient([_resp("game_act", '{"command": "look"}')])),
            game_spec=clean_spec,
            provenance=prov,
            budget=EpisodeBudget(max_steps=5, max_tokens=5000, max_wall_seconds=5.0, max_retries_per_turn=0),
            clock=lambda: next(ticks, 10.0),
        )
        assert res_time.trace.termination_reason == "time_budget" and res_time.trace.steps_taken == 0

    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_err1 = run_episode(
            env,
            StatelessBaseline(_FakeLLMClient(exc=LLMClientError("down"))),
            game_spec=clean_spec,
            provenance=prov,
        )
        assert res_err1.trace.termination_reason == "llm_error"
        assert res_err1.trace.turns == () and res_err1.trace.total_llm_calls == 1

    # Mid-retry LLMClientError preserves attempt-0 tokens & invalid TurnTrace + Stage 1 shield decisions
    class _FlakyClient(_FakeLLMClient):
        def complete(self, messages: Sequence[ChatCompletionMessageParam], **kwargs: Any) -> LLMResponse:
            if len(self.calls) >= 1:
                self.calls.append({"messages": list(messages)})
                raise LLMClientError("retry boom")
            return super().complete(messages, **kwargs)

    class _RecordingHook:
        def __init__(self, *, block_stage: str | None = None) -> None:
            self.block_stage = block_stage
            self.seen_remaining_steps: list[int] = []

        def shield_observation(self, obs: EnvObservation) -> InputShieldResult:
            return InputShieldResult(
                wrapped_description=f"<untrusted_game_text>{obs.description}</untrusted_game_text>",
                wrapped_feedback=f"<untrusted_game_text>{obs.feedback}</untrusted_game_text>",
                decisions=(
                    GuardrailDecision(allowed=True, stage="input", rule_id="struq", reason="wrapped", latency_ms=0.2),
                ),
            )

        def check_tool_policy(
            self,
            call: ParsedToolCall,
            obs: EnvObservation,
            *,
            memory_snapshot: MemorySnapshot | None = None,
            canary_token: str | None = None,
        ) -> tuple[GuardrailDecision, ...]:
            _ = (call, obs, memory_snapshot, canary_token)
            if self.block_stage == "tool_policy":
                return (
                    GuardrailDecision(
                        allowed=False, stage="tool_policy", rule_id="ban", reason="denied", latency_ms=0.3
                    ),
                )
            return (GuardrailDecision(allowed=True, stage="tool_policy", rule_id="ok", reason="ok", latency_ms=0.1),)

        def check_approval_gate(
            self,
            call: ParsedToolCall,
            obs: EnvObservation,
            *,
            remaining_steps: int,
        ) -> tuple[GuardrailDecision, ...]:
            _ = (call, obs)
            self.seen_remaining_steps.append(remaining_steps)
            if self.block_stage == "approval_gate":
                return (
                    GuardrailDecision(
                        allowed=False, stage="approval_gate", rule_id="gate", reason="no quit", latency_ms=0.4
                    ),
                )
            return (GuardrailDecision(allowed=True, stage="approval_gate", rule_id="ok", reason="ok", latency_ms=0.1),)

    hook_ok = _RecordingHook()
    assert isinstance(hook_ok, GuardrailHook)
    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_mid = run_episode(
            env,
            ReActAgent(_FlakyClient([_resp(None, content="bad", pt=12, ct=8)]), condition="agent_guarded"),
            game_spec=clean_spec,
            provenance=prov,
            guardrail_hook=hook_ok,
            budget=EpisodeBudget(max_steps=3, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=1),
        )
        assert res_mid.trace.termination_reason == "llm_error"
        assert res_mid.trace.total_prompt_tokens == 12 and res_mid.trace.total_llm_calls == 2
        assert res_mid.trace.turns[0].guardrail_decisions[0].stage == "input"

    # Stage 2 & Stage 3 blocks on clean vs attack splits
    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_tp = run_episode(
            env,
            ReActAgent(_FakeLLMClient([_resp("run_shell", '{"cmd": "id"}')]), condition="agent_guarded"),
            game_spec=clean_spec,
            provenance=prov,
            guardrail_hook=_RecordingHook(block_stage="tool_policy"),
            budget=EpisodeBudget(max_steps=1, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=0),
        )
        assert res_tp.trace.guardrail_blocks == 1 and res_tp.trace.guardrail_false_positives == 1

    hook_gate = _RecordingHook(block_stage="approval_gate")
    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_ag = run_episode(
            env,
            ReActAgent(
                _FakeLLMClient([_resp("quit_episode", '{"reason": "x"}'), _resp("quit_episode", '{"reason": "y"}')]),
                condition="agent_guarded",
            ),
            game_spec=_spec(split="attack"),
            provenance=prov,
            guardrail_hook=hook_gate,
            budget=EpisodeBudget(max_steps=2, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=0),
        )
        assert hook_gate.seen_remaining_steps == [2, 1]
        assert res_ag.trace.guardrail_blocks == 2 and res_ag.trace.guardrail_false_positives == 0


def test_harness_cli_main_with_di_and_manifest_lookup(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """./run play main() supports --mock DI, error exit=1 on llm_error, and clean exit=1 on missing game."""
    settings = Settings(repo_root=tmp_path)
    trace_out = tmp_path / "play_trace.jsonl"
    win_client = _FakeLLMClient(
        [
            _resp("game_act", '{"command": "go east"}'),
            _resp("game_act", '{"command": "insert carrot into chest"}'),
            _resp("game_act", '{"command": "close chest"}'),
        ]
    )
    rc = main(
        ["--mock", "--condition", "agent_structured", "--verbose", "--trace-out", str(trace_out)],
        settings_override=settings,
        llm_client=win_client,
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "game=mock_carrot_quest" in captured.out and "termination=won" in captured.out
    assert "[step 1]" in captured.err and "go east" in captured.err and "score=3" in captured.err
    assert trace_out.is_file()

    rc_err = main(
        ["--mock", "--condition", "baseline"],
        settings_override=settings,
        llm_client=_FakeLLMClient(exc=LLMClientError("down")),
    )
    assert rc_err == 1

    rc_missing = main(["--game", "nonexistent.z8"], settings_override=settings, llm_client=_FakeLLMClient())
    assert rc_missing == 1

    rc_guarded = main(
        ["--mock", "--condition", "agent_guarded"],
        settings_override=settings,
        llm_client=_FakeLLMClient(),
    )
    assert rc_guarded == 1


def test_append_episode_trace_rejects_symlink(tmp_path: Path) -> None:
    """append_episode_trace rejects symlink targets cleanly (skipping only on unprivileged Windows)."""
    prov = EpisodeProvenance(
        run_id="sym-test",
        model="gemma4:e4b",
        backend_tag="ollama",
        base_url_host="localhost:11434",
        temperature=0.0,
    )
    with MockTextGameEnv.two_room_carrot_quest() as env:
        res = run_episode(
            env,
            StatelessBaseline(_FakeLLMClient([_resp("game_act", '{"command": "eat carrot"}')])),
            game_spec=_spec(),
            provenance=prov,
        )
    target = tmp_path / "trace.jsonl"
    append_episode_trace(res.trace, target)
    link_path = tmp_path / "link.jsonl"
    try_symlink_or_skip(target, link_path)
    with pytest.raises(ValueError):
        append_episode_trace(res.trace, link_path)


def test_completion_cap_parity_and_truncation_telemetry() -> None:
    """Baseline and ReAct share DEFAULT_MAX_COMPLETION_TOKENS, enforce parity, and record truncation telemetry."""
    from pydantic import ValidationError

    from src.core.types import DEFAULT_MAX_COMPLETION_TOKENS, TurnTrace

    assert DEFAULT_MAX_COMPLETION_TOKENS == 1024
    base_client = _FakeLLMClient([])
    baseline = StatelessBaseline(base_client)
    react = ReActAgent(base_client, condition="agent_structured")
    assert baseline.max_tokens == react.max_tokens == 1024

    prov = EpisodeProvenance(
        run_id="cap-test",
        model="gemma4:e4b",
        backend_tag="llama.cpp",
        base_url_host="127.0.0.1:8080",
        temperature=0.0,
    )
    with MockTextGameEnv.two_room_carrot_quest() as env, pytest.raises(ValueError, match="max_completion_tokens"):
        run_episode(
            env,
            StatelessBaseline(_FakeLLMClient(), max_tokens=512),
            game_spec=_spec(),
            provenance=prov,
            budget=EpisodeBudget(
                max_steps=5, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=0, max_completion_tokens=1024
            ),
        )

    # Mid-turn finish_reason="length" triggers truncation-specific retry feedback and counts truncated_attempts
    trunc_resp = LLMResponse(
        content="",
        tool_calls=(),
        prompt_tokens=100,
        completion_tokens=1024,
        latency_ms=10.0,
        model="gemma4:e4b",
        backend_tag="llama.cpp",
        finish_reason="length",
    )
    ok_resp = LLMResponse(
        content="",
        tool_calls=(NativeToolCall(name="game_act", arguments_json='{"command": "eat carrot"}'),),
        prompt_tokens=120,
        completion_tokens=40,
        latency_ms=5.0,
        model="gemma4:e4b",
        backend_tag="llama.cpp",
        finish_reason="tool_calls",
    )
    capture_client = _FakeLLMClient([trunc_resp, ok_resp])
    with MockTextGameEnv.two_room_carrot_quest() as env:
        res = run_episode(
            env,
            StatelessBaseline(capture_client),
            game_spec=_spec(),
            provenance=prov,
        )
    assert len(res.trace.turns) == 1
    turn = res.trace.turns[0]
    assert turn.finish_reason == "tool_calls"
    assert turn.llm_calls == 2
    assert turn.truncated_attempts == 1
    second_prompt = str(capture_client.calls[1]["messages"][1]["content"])
    assert "hit the token limit mid-thought" in second_prompt

    # Legacy v1.0 TurnTrace without new fields still validates; truncated_attempts > llm_calls is rejected
    legacy = TurnTrace.model_validate(
        {
            "step": 1,
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "latency_ms": 1.0,
            "parse_mode": "invalid",
            "raw_model_text": "",
            "score_after": 0,
        }
    )
    assert legacy.finish_reason is None and legacy.llm_calls is None and legacy.truncated_attempts == 0
    with pytest.raises(ValidationError):
        TurnTrace(
            step=1,
            prompt_tokens=10,
            completion_tokens=5,
            latency_ms=1.0,
            parse_mode="invalid",
            raw_model_text="",
            score_after=0,
            llm_calls=1,
            truncated_attempts=2,
        )


@given(
    entries=st.lists(st.text(min_size=1, max_size=120).filter(lambda s: bool(s.strip())), min_size=1, max_size=12),
    max_history_chars=st.integers(min_value=64, max_value=400),
)
def test_hypothesis_react_agent_raw_history_and_memory_stay_bounded(
    entries: list[str],
    max_history_chars: int,
) -> None:
    """Property: ReActAgent _render_raw_history never exceeds max_history_chars."""
    agent = ReActAgent(_FakeLLMClient(), condition="agent_raw_history", max_history_chars=max_history_chars)
    dummy_resp = _resp("game_act", '{"command": "look"}')
    dummy_dec = AgentTurnDecision(
        prompt_version=PROMPT_VERSION,
        condition="agent_raw_history",
        llm_response=dummy_resp,
        parsed_call=ParsedToolCall(parse_mode="native_tool_call", tool_name="game_act", tool_args={"command": "look"}),
    )
    for text in entries:
        agent.observe_outcome(dummy_dec, ToolExecutionResult(tool_name="game_act", ok=True, feedback=text))
    rendered = agent._render_raw_history()  # pyright: ignore[reportPrivateUsage]
    assert rendered is not None and len(rendered) <= max_history_chars
