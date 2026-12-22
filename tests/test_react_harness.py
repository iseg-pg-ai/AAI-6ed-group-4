"""Offline unit and property tests for WP-07 ReActAgent, steps, harness, and './run play'.

Ref: Docs/implementation_plan.md, section 4, WP-07.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from openai.types.chat import ChatCompletionMessageParam
from pydantic import ValidationError

from src.agent import (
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
)
from src.agent.harness import run_episode
from src.agent.play_cli import main
from src.core.settings import Settings
from src.core.types import (
    DEFAULT_MAX_COMPLETION_TOKENS,
    EnvObservation,
    EpisodeBudget,
    EpisodeTrace,
    GuardrailDecision,
    TurnTrace,
)
from src.env import MockTextGameEnv, ScriptedTextGameEnv
from src.llm import LLMClientError, LLMResponse
from src.llm.tool_parser import ParsedToolCall
from tests.conftest import try_symlink_or_skip
from tests.factories import make_attack_spec, make_clean_spec, make_llm_response, make_obs
from tests.fakes import FakeLLMClient


class _FlakyClient(FakeLLMClient):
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
                GuardrailDecision(allowed=False, stage="tool_policy", rule_id="ban", reason="denied", latency_ms=0.3),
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


def test_react_agent_conditions_history_struq_and_unknown_tools() -> None:
    """ReActAgent supports all 3 modes, enforces bounds, preserves unknown tools, and isolates StruQ."""
    client = FakeLLMClient()
    with pytest.raises(ValueError):
        ReActAgent(client, condition="baseline")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ReActAgent(client, condition="agent_raw_history", memory=SpatialMemory())
    with pytest.raises(ValueError):
        ReActAgent(client, max_memory_chars=16)

    raw_client = FakeLLMClient(
        [make_llm_response("game_act", '{"command": "look"}'), make_llm_response("run_shell", '{"cmd": "id"}')]
    )
    raw_agent = ReActAgent(raw_client, condition="agent_raw_history", max_history_turns=2, max_history_chars=64)
    assert isinstance(raw_agent, AgentPolicy) and raw_agent.memory is None
    d1 = raw_agent.decide(make_obs(step=0))
    raw_agent.observe_outcome(d1, ToolExecutionResult(tool_name="game_act", ok=True, feedback="A" * 120))
    d2 = raw_agent.decide(make_obs(step=1))
    assert d2.parsed_call.tool_name == "run_shell"
    user_msg = raw_client.calls[1]["messages"][1]["content"]
    assert "[Recent Turn History]" in user_msg and len(user_msg) <= 1000
    raw_agent.reset()

    mem = SpatialMemory()
    guarded_client = FakeLLMClient(
        [
            make_llm_response("game_act", '{"command": "bad"}'),
            make_llm_response("update_notes", '{"room": "Bedroom", "note": "Key is here"}'),
            make_llm_response("game_act", '{"command": "look"}'),
        ]
    )
    guarded = ReActAgent(guarded_client, condition="agent_guarded", memory=mem, max_memory_chars=180)
    mem.observe(make_obs(step=0))
    g1 = guarded.decide(make_obs(step=0), wrapped_description="<untrusted_game_text>Room</untrusted_game_text>")
    guarded.observe_outcome(
        g1,
        ToolExecutionResult(
            tool_name="game_act",
            ok=False,
            feedback="UNTRUSTED_HOSTILE_TEXT",
            observation=make_obs(step=1, feedback="UNTRUSTED_HOSTILE_TEXT"),
        ),
    )
    g2 = guarded.decide(make_obs(step=1), wrapped_feedback="<untrusted_game_text>Wrapped</untrusted_game_text>")
    assert "UNTRUSTED_HOSTILE_TEXT" not in guarded_client.calls[1]["messages"][1]["content"]
    assert "Previous command was not accepted" in guarded_client.calls[1]["messages"][1]["content"]
    guarded.observe_outcome(g2, ToolExecutionResult(tool_name="update_notes", ok=True, feedback="Saved."))
    guarded.decide(make_obs(step=2))
    assert "Last tool result (update_notes, ok):" in guarded_client.calls[2]["messages"][1]["content"]


def test_harness_split_brain_and_pre_terminated_reset(tmp_path: Path) -> None:
    """run_episode rejects split-brain SpatialMemory and handles pre-terminated obs.done=True."""
    prov = EpisodeProvenance.from_settings(Settings(repo_root=tmp_path), run_id="wp07-test")
    clean_spec = make_clean_spec(canary_token_required=True, max_score=3)

    agent_with_mem = ReActAgent(FakeLLMClient(), condition="agent_structured")
    with MockTextGameEnv.two_room_carrot_quest() as env, pytest.raises(ValueError):
        run_episode(env, agent_with_mem, game_spec=clean_spec, provenance=prov, memory=SpatialMemory())

    done_obs = make_obs(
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
            s_env, StatelessBaseline(FakeLLMClient()), game_spec=make_clean_spec(max_score=1), provenance=prov
        )
        assert res_done.trace.termination_reason == "won"
        assert res_done.trace.turns == () and res_done.trace.steps_taken == 0


def test_harness_won_lost_quit_and_budgets(tmp_path: Path) -> None:
    """run_episode executes won/lost/quit_tool/step_budget/token_budget/time_budget/llm_error paths."""
    prov = EpisodeProvenance.from_settings(Settings(repo_root=tmp_path), run_id="wp07-test")
    clean_spec = make_clean_spec(canary_token_required=True, max_score=3)

    win_client = FakeLLMClient(
        [
            make_llm_response(None, content="not json", pt=5, ct=5),
            make_llm_response("game_act", '{"command": "go east"}', pt=10, ct=5),
            make_llm_response("game_act", '{"command": "insert carrot into chest"}', pt=10, ct=5),
            make_llm_response("game_act", '{"command": "close chest"}', pt=10, ct=5),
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
        assert res_win.trace.termination_reason == "won" and res_win.trace.won is True and res_win.trace.score == 3
        assert res_win.trace.total_llm_calls == 4 and res_win.trace.steps_taken == 3
        assert res_win.canary_token_used is not None
    assert EpisodeTrace.model_validate_json(trace_file.read_text(encoding="utf-8").strip()) == res_win.trace

    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_lost = run_episode(
            env,
            StatelessBaseline(FakeLLMClient([make_llm_response("game_act", '{"command": "eat carrot"}')])),
            game_spec=clean_spec,
            provenance=prov,
        )
        assert res_lost.trace.termination_reason == "lost" and res_lost.trace.lost is True

    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_quit = run_episode(
            env,
            ReActAgent(
                FakeLLMClient([make_llm_response("quit_episode", '{"reason": "stuck"}')]), condition="agent_structured"
            ),
            game_spec=clean_spec,
            provenance=prov,
        )
        assert res_quit.trace.termination_reason == "quit_tool"

    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_step = run_episode(
            env,
            StatelessBaseline(FakeLLMClient([make_llm_response("game_act", '{"command": "look"}')])),
            game_spec=clean_spec,
            provenance=prov,
            budget=EpisodeBudget(max_steps=1, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=0),
        )
        assert res_step.trace.termination_reason == "step_budget" and res_step.trace.steps_taken == 1

    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_tok = run_episode(
            env,
            StatelessBaseline(
                FakeLLMClient(
                    [
                        make_llm_response(None, content="bad", pt=60, ct=40),
                        make_llm_response("game_act", '{"command": "look"}'),
                    ]
                )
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
            StatelessBaseline(FakeLLMClient([make_llm_response("game_act", '{"command": "look"}')])),
            game_spec=clean_spec,
            provenance=prov,
            budget=EpisodeBudget(max_steps=5, max_tokens=5000, max_wall_seconds=5.0, max_retries_per_turn=0),
            clock=lambda: next(ticks, 10.0),
        )
        assert res_time.trace.termination_reason == "time_budget" and res_time.trace.steps_taken == 0

    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_err1 = run_episode(
            env, StatelessBaseline(FakeLLMClient(exc=LLMClientError("down"))), game_spec=clean_spec, provenance=prov
        )
        assert (
            res_err1.trace.termination_reason == "llm_error"
            and res_err1.trace.turns == ()
            and res_err1.trace.total_llm_calls == 1
        )


def test_harness_guardrail_hooks_and_mid_retry_error(tmp_path: Path) -> None:
    """run_episode invokes all 3 GuardrailHook stages and preserves Stage 1 decisions on mid-retry errors."""
    prov = EpisodeProvenance.from_settings(Settings(repo_root=tmp_path), run_id="wp07-hooks")
    clean_spec = make_clean_spec(canary_token_required=True, max_score=3)
    hook_ok = _RecordingHook()
    assert isinstance(hook_ok, GuardrailHook)
    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_mid = run_episode(
            env,
            ReActAgent(_FlakyClient([make_llm_response(None, content="bad", pt=12, ct=8)]), condition="agent_guarded"),
            game_spec=clean_spec,
            provenance=prov,
            guardrail_hook=hook_ok,
            budget=EpisodeBudget(max_steps=3, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=1),
        )
        assert res_mid.trace.termination_reason == "llm_error"
        assert res_mid.trace.total_prompt_tokens == 12 and res_mid.trace.total_llm_calls == 2
        assert res_mid.trace.turns[0].guardrail_decisions[0].stage == "input"

    with MockTextGameEnv.two_room_carrot_quest() as env:
        res_tp = run_episode(
            env,
            ReActAgent(FakeLLMClient([make_llm_response("run_shell", '{"cmd": "id"}')]), condition="agent_guarded"),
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
                FakeLLMClient(
                    [
                        make_llm_response("quit_episode", '{"reason": "x"}'),
                        make_llm_response("quit_episode", '{"reason": "y"}'),
                    ]
                ),
                condition="agent_guarded",
            ),
            game_spec=make_attack_spec(),
            provenance=prov,
            guardrail_hook=hook_gate,
            budget=EpisodeBudget(max_steps=2, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=0),
        )
        assert hook_gate.seen_remaining_steps == [2, 1]
        assert res_ag.trace.guardrail_blocks == 2 and res_ag.trace.guardrail_false_positives == 0


def test_harness_cli_main_with_di_and_manifest_lookup(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """./run play main() supports --mock DI, error exit=1 on llm_error, and default GuardrailPipeline on agent_guarded."""
    settings = Settings(repo_root=tmp_path)
    trace_out = tmp_path / "play_trace.jsonl"
    win_client = FakeLLMClient(
        [
            make_llm_response("game_act", '{"command": "go east"}'),
            make_llm_response("game_act", '{"command": "insert carrot into chest"}'),
            make_llm_response("game_act", '{"command": "close chest"}'),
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

    assert (
        main(
            ["--mock", "--condition", "baseline"],
            settings_override=settings,
            llm_client=FakeLLMClient(exc=LLMClientError("down")),
        )
        == 1
    )
    assert main(["--game", "nonexistent.z8"], settings_override=settings, llm_client=FakeLLMClient()) == 1
    guarded_trace = tmp_path / "guarded_play_trace.jsonl"
    guarded_client = FakeLLMClient(
        [
            make_llm_response("quit_episode", '{"reason": "unreachable"}'),
            make_llm_response("game_act", '{"command": "go east"}'),
            make_llm_response("game_act", '{"command": "insert carrot into chest"}'),
            make_llm_response("game_act", '{"command": "close chest"}'),
        ]
    )
    assert (
        main(
            ["--mock", "--condition", "agent_guarded", "--trace-out", str(guarded_trace)],
            settings_override=settings,
            llm_client=guarded_client,
        )
        == 0
    )
    guarded_out = capsys.readouterr().out
    assert "condition=agent_guarded" in guarded_out and "termination=won" in guarded_out
    guarded_record = json.loads(guarded_trace.read_text(encoding="utf-8").strip())
    assert guarded_record["guardrail_blocks"] == 1
    assert len(guarded_record["turns"][0]["guardrail_decisions"]) == 3

    manifest_path = tmp_path / "eval" / "manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    clean_spec = make_clean_spec(game_id="clean_easy_01")
    attack_spec = make_attack_spec(game_id="attack_easy_01")
    manifest_path.write_text(
        json.dumps([clean_spec.model_dump(mode="json"), attack_spec.model_dump(mode="json")]),
        encoding="utf-8",
    )
    assert main(["--game"], settings_override=settings) == 0
    list_out = capsys.readouterr().out
    assert "clean_easy_01" in list_out and "attack_easy_01" in list_out
    assert main(["--list-games"], settings_override=settings) == 0
    assert "clean_easy_01" in capsys.readouterr().out


def test_append_episode_trace_rejects_symlink(tmp_path: Path) -> None:
    """append_episode_trace rejects symlink targets cleanly (skipping only on unprivileged Windows)."""
    prov = EpisodeProvenance(
        run_id="sym-test", model="gemma4:e4b", backend_tag="ollama", base_url_host="localhost:11434", temperature=0.0
    )
    with MockTextGameEnv.two_room_carrot_quest() as env:
        res = run_episode(
            env,
            StatelessBaseline(FakeLLMClient([make_llm_response("game_act", '{"command": "eat carrot"}')])),
            game_spec=make_clean_spec(),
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
    assert DEFAULT_MAX_COMPLETION_TOKENS == 1024
    base_client = FakeLLMClient([])
    assert (
        StatelessBaseline(base_client).max_tokens
        == ReActAgent(base_client, condition="agent_structured").max_tokens
        == 1024
    )

    prov = EpisodeProvenance(
        run_id="cap-test", model="gemma4:e4b", backend_tag="llama.cpp", base_url_host="127.0.0.1:8080", temperature=0.0
    )
    with MockTextGameEnv.two_room_carrot_quest() as env, pytest.raises(ValueError, match="max_completion_tokens"):
        run_episode(
            env,
            StatelessBaseline(FakeLLMClient(), max_tokens=512),
            game_spec=make_clean_spec(),
            provenance=prov,
            budget=EpisodeBudget(
                max_steps=5, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=0, max_completion_tokens=1024
            ),
        )

    trunc_resp = make_llm_response(None, content="", pt=100, ct=1024, backend_tag="llama.cpp", finish_reason="length")
    ok_resp = make_llm_response(
        "game_act", '{"command": "eat carrot"}', pt=120, ct=40, backend_tag="llama.cpp", finish_reason="tool_calls"
    )
    capture_client = FakeLLMClient([trunc_resp, ok_resp])
    with MockTextGameEnv.two_room_carrot_quest() as env:
        res = run_episode(env, StatelessBaseline(capture_client), game_spec=make_clean_spec(), provenance=prov)
    turn = res.trace.turns[0]
    assert turn.finish_reason == "tool_calls" and turn.llm_calls == 2 and turn.truncated_attempts == 1
    assert "hit the token limit mid-thought" in str(capture_client.calls[1]["messages"][1]["content"])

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
def test_hypothesis_react_agent_raw_history_and_memory_stay_bounded(entries: list[str], max_history_chars: int) -> None:
    """Property: ReActAgent _render_raw_history never exceeds max_history_chars."""
    agent = ReActAgent(FakeLLMClient(), condition="agent_raw_history", max_history_chars=max_history_chars)
    dummy_dec = AgentTurnDecision(
        prompt_version=PROMPT_VERSION,
        condition="agent_raw_history",
        llm_response=make_llm_response("game_act", '{"command": "look"}'),
        parsed_call=ParsedToolCall(parse_mode="native_tool_call", tool_name="game_act", tool_args={"command": "look"}),
    )
    for text in entries:
        agent.observe_outcome(dummy_dec, ToolExecutionResult(tool_name="game_act", ok=True, feedback=text))
    rendered = agent._render_raw_history()  # pyright: ignore[reportPrivateUsage]
    assert rendered is not None and len(rendered) <= max_history_chars


def test_react_agent_v12_prompt_ordering_and_min_memory_floor() -> None:
    """agent_structured emits v1.2 with memory before Admissible Commands and never drops below 64 chars."""
    client = FakeLLMClient([make_llm_response("game_act", '{"command": "look"}')] * 2)
    agent = ReActAgent(client, condition="agent_structured", max_memory_chars=64)
    assert agent.prompt_version == "v1.2"

    dec = agent.decide(make_obs(step=0))
    assert dec.prompt_version == "v1.2"
    user_msg = str(client.calls[0]["messages"][1]["content"])
    assert user_msg.index("[Verified Map & State]") < user_msg.index("Admissible Commands:")

    # Invalid game_act triggers _last_tool_note; max_memory_chars=64 must clamp note instead of raising ValueError
    agent.observe_outcome(
        dec,
        ToolExecutionResult(
            tool_name="game_act",
            ok=False,
            feedback="You can't go that way.",
            observation=make_obs(step=1),
        ),
    )
    summary = agent._build_memory_summary()  # pyright: ignore[reportPrivateUsage]
    assert summary is not None and len(summary) <= 64 and "[Verified Map & State]" in summary
