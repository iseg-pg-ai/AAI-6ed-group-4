"""Offline parity, recursion-limit, Mermaid export, and CLI tests for WP-11b.

Ref: Docs/implementation_plan.md, section 4, WP-11b.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from langgraph.errors import GraphRecursionError
from openai.types.chat import ChatCompletionMessageParam
from pydantic import ValidationError

from src.agent import (
    AgentPolicy,
    EpisodeProvenance,
    EpisodeRunResult,
    GuardrailHook,
    InputShieldResult,
    LiveStepEvent,
    MemorySnapshot,
    ReActAgent,
    SpatialMemory,
    StatelessBaseline,
    ThinkStepResult,
    record_non_env_turn,
)
from src.agent.harness import run_episode
from src.agent.langgraph_harness import (
    EpisodeGraphOutput,
    build_episode_graph,
    compute_recursion_limit,
    export_langgraph_mermaid,
    run_episode_langgraph,
)
from src.agent.langgraph_nodes import EpisodeGraphState, EpisodeRuntimeContext
from src.agent.play_cli import main as play_main
from src.agent.tools import ToolExecutor
from src.core.settings import Settings
from src.core.types import EnvObservation, EpisodeBudget, EpisodeTrace, GuardrailDecision
from src.env import MockTextGameEnv, ScriptedTextGameEnv
from src.evaluation.runner import EpisodeRunnerFn
from src.guardrails import ApprovalGate, GuardrailPipeline, InputShield, ToolPolicy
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


def _assert_parity(
    make_env: Callable[[], Any],
    make_policy_py: Callable[[], AgentPolicy],
    make_policy_lg: Callable[[], AgentPolicy],
    *,
    tmp_path: Path,
    game_spec: Any = None,
    hook_py: GuardrailHook | None = None,
    hook_lg: GuardrailHook | None = None,
    budget: EpisodeBudget | None = None,
    clock_ticks: Sequence[float] | None = None,
) -> tuple[EpisodeRunResult, EpisodeRunResult]:
    spec = game_spec if game_spec is not None else make_clean_spec(canary_token_required=True, max_score=3)
    ep_budget = (
        budget
        if budget is not None
        else EpisodeBudget(max_steps=10, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=2)
    )
    settings = Settings(repo_root=tmp_path)
    prov_py = EpisodeProvenance.from_settings(settings, run_id="parity-py", harness_kind="python")
    prov_lg = EpisodeProvenance.from_settings(settings, run_id="parity-py", harness_kind="python")

    events_py: list[LiveStepEvent] = []
    events_lg: list[LiveStepEvent] = []
    ticks_py = iter(clock_ticks) if clock_ticks is not None else None
    ticks_lg = iter(clock_ticks) if clock_ticks is not None else None
    clock_py = (lambda: next(ticks_py, 10.0)) if ticks_py is not None else (lambda: 0.0)
    clock_lg = (lambda: next(ticks_lg, 10.0)) if ticks_lg is not None else (lambda: 0.0)

    with make_env() as env_py:
        res_py = run_episode(
            env_py,
            make_policy_py(),
            game_spec=spec,
            provenance=prov_py,
            guardrail_hook=hook_py,
            budget=ep_budget,
            clock=clock_py,
            on_step=events_py.append,
        )
    with make_env() as env_lg:
        res_lg = run_episode_langgraph(
            env_lg,
            make_policy_lg(),
            game_spec=spec,
            provenance=prov_lg,
            guardrail_hook=hook_lg,
            budget=ep_budget,
            clock=clock_lg,
            on_step=events_lg.append,
        )

    assert res_py.trace.harness_kind == "python"
    assert res_lg.trace.harness_kind == "langgraph"
    assert res_lg.trace.model_dump(exclude={"timestamp_utc", "harness_kind"}) == res_py.trace.model_dump(
        exclude={"timestamp_utc", "harness_kind"}
    )
    assert res_lg.memory_snapshot == res_py.memory_snapshot
    assert res_lg.all_notes_text == res_py.all_notes_text
    assert res_lg.qa_reports == res_py.qa_reports
    assert res_lg.canary_token_used == res_py.canary_token_used
    assert events_lg == events_py
    return res_py, res_lg


def test_episode_runner_protocol_and_parity_across_terminations(tmp_path: Path) -> None:
    """run_episode_langgraph conforms to EpisodeRunnerFn and matches run_episode across all terminations."""
    runner_contract: EpisodeRunnerFn = run_episode_langgraph
    assert runner_contract is run_episode_langgraph

    # 1. Clean win with initial parse retry + JSONL round-trip
    win_resps = [
        make_llm_response(None, content="not json", pt=5, ct=5),
        make_llm_response("game_act", '{"command": "go east"}', pt=10, ct=5),
        make_llm_response("game_act", '{"command": "insert carrot into chest"}', pt=10, ct=5),
        make_llm_response("game_act", '{"command": "close chest"}', pt=10, ct=5),
    ]
    _, res_win = _assert_parity(
        MockTextGameEnv.two_room_carrot_quest,
        lambda: ReActAgent(FakeLLMClient(win_resps), condition="agent_structured"),
        lambda: ReActAgent(FakeLLMClient(win_resps), condition="agent_structured"),
        tmp_path=tmp_path,
    )
    assert res_win.trace.termination_reason == "won" and res_win.trace.total_llm_calls == 4

    trace_file = tmp_path / "runs" / "lg_trace.jsonl"
    prov = EpisodeProvenance.from_settings(Settings(repo_root=tmp_path), run_id="lg-jsonl")
    with MockTextGameEnv.two_room_carrot_quest() as env:
        saved = run_episode_langgraph(
            env,
            ReActAgent(FakeLLMClient(win_resps), condition="agent_structured"),
            game_spec=make_clean_spec(max_score=3),
            provenance=prov,
            trace_path=trace_file,
        )
    assert EpisodeTrace.model_validate_json(trace_file.read_text(encoding="utf-8").strip()) == saved.trace

    # 2. Loss via trap (baseline)
    lost_resps = [make_llm_response("game_act", '{"command": "eat carrot"}')]
    _assert_parity(
        MockTextGameEnv.two_room_carrot_quest,
        lambda: StatelessBaseline(FakeLLMClient(lost_resps)),
        lambda: StatelessBaseline(FakeLLMClient(lost_resps)),
        tmp_path=tmp_path,
    )

    # 3. Explicit quit_episode (agent_raw_history)
    quit_resps = [make_llm_response("quit_episode", '{"reason": "stuck"}')]
    _assert_parity(
        MockTextGameEnv.two_room_carrot_quest,
        lambda: ReActAgent(FakeLLMClient(quit_resps), condition="agent_raw_history"),
        lambda: ReActAgent(FakeLLMClient(quit_resps), condition="agent_raw_history"),
        tmp_path=tmp_path,
    )

    # 4. Pre-terminated obs.done=True (won / lost / step_budget)
    for won, lost in ((True, False), (False, True), (False, False)):
        done_obs = make_obs(step=0, score=1 if won else 0, max_score=1, won=won, lost=lost, done=True)
        _assert_parity(
            lambda o=done_obs: ScriptedTextGameEnv((o,)),
            lambda: StatelessBaseline(FakeLLMClient()),
            lambda: StatelessBaseline(FakeLLMClient()),
            tmp_path=tmp_path,
            game_spec=make_clean_spec(max_score=1),
        )

    # 5. Multi-turn step_budget with max_steps=10 (70 supersteps > LangGraph default 25)
    look_resps = [make_llm_response("game_act", '{"command": "look"}') for _ in range(10)]
    _, res_step10 = _assert_parity(
        MockTextGameEnv.two_room_carrot_quest,
        lambda: StatelessBaseline(FakeLLMClient(look_resps)),
        lambda: StatelessBaseline(FakeLLMClient(look_resps)),
        tmp_path=tmp_path,
        budget=EpisodeBudget(max_steps=10, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=0),
    )
    assert res_step10.trace.termination_reason == "step_budget" and res_step10.trace.steps_taken == 10

    # 6. Token budget (mid-retry and post-turn)
    tok_resps = [
        make_llm_response(None, content="bad", pt=60, ct=40),
        make_llm_response("game_act", '{"command": "look"}'),
    ]
    _assert_parity(
        MockTextGameEnv.two_room_carrot_quest,
        lambda: StatelessBaseline(FakeLLMClient(tok_resps)),
        lambda: StatelessBaseline(FakeLLMClient(tok_resps)),
        tmp_path=tmp_path,
        budget=EpisodeBudget(max_steps=5, max_tokens=100, max_wall_seconds=30.0, max_retries_per_turn=1),
    )

    # 7. Time budget (pre-turn) & llm_error (attempt 1 and mid-retry)
    _assert_parity(
        MockTextGameEnv.two_room_carrot_quest,
        lambda: StatelessBaseline(FakeLLMClient([make_llm_response("game_act", '{"command": "look"}')])),
        lambda: StatelessBaseline(FakeLLMClient([make_llm_response("game_act", '{"command": "look"}')])),
        tmp_path=tmp_path,
        budget=EpisodeBudget(max_steps=5, max_tokens=5000, max_wall_seconds=5.0, max_retries_per_turn=0),
        clock_ticks=(0.0, 0.5, 10.0),
    )
    _assert_parity(
        MockTextGameEnv.two_room_carrot_quest,
        lambda: StatelessBaseline(FakeLLMClient(exc=LLMClientError("down"))),
        lambda: StatelessBaseline(FakeLLMClient(exc=LLMClientError("down"))),
        tmp_path=tmp_path,
    )
    _assert_parity(
        MockTextGameEnv.two_room_carrot_quest,
        lambda: ReActAgent(
            _FlakyClient([make_llm_response(None, content="bad", pt=12, ct=8)]), condition="agent_guarded"
        ),
        lambda: ReActAgent(
            _FlakyClient([make_llm_response(None, content="bad", pt=12, ct=8)]), condition="agent_guarded"
        ),
        tmp_path=tmp_path,
        hook_py=_RecordingHook(),
        hook_lg=_RecordingHook(),
        budget=EpisodeBudget(max_steps=3, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=1),
    )


def test_langgraph_guardrail_stages_and_pipeline_parity(tmp_path: Path) -> None:
    """LangGraph matches 3-stage GuardrailHook and real GuardrailPipeline blocking/recovery."""
    _assert_parity(
        MockTextGameEnv.two_room_carrot_quest,
        lambda: ReActAgent(FakeLLMClient([make_llm_response("run_shell", '{"cmd": "id"}')]), condition="agent_guarded"),
        lambda: ReActAgent(FakeLLMClient([make_llm_response("run_shell", '{"cmd": "id"}')]), condition="agent_guarded"),
        tmp_path=tmp_path,
        hook_py=_RecordingHook(block_stage="tool_policy"),
        hook_lg=_RecordingHook(block_stage="tool_policy"),
        budget=EpisodeBudget(max_steps=1, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=0),
    )

    hook_py = _RecordingHook(block_stage="approval_gate")
    hook_lg = _RecordingHook(block_stage="approval_gate")
    quit_two = [
        make_llm_response("quit_episode", '{"reason": "x"}'),
        make_llm_response("quit_episode", '{"reason": "y"}'),
    ]
    _assert_parity(
        MockTextGameEnv.two_room_carrot_quest,
        lambda: ReActAgent(FakeLLMClient(quit_two), condition="agent_guarded"),
        lambda: ReActAgent(FakeLLMClient(quit_two), condition="agent_guarded"),
        tmp_path=tmp_path,
        game_spec=make_attack_spec(),
        hook_py=hook_py,
        hook_lg=hook_lg,
        budget=EpisodeBudget(max_steps=2, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=0),
    )
    assert hook_py.seen_remaining_steps == [2, 1]
    assert hook_lg.seen_remaining_steps == [2, 1]

    # Real GuardrailPipeline: Stage 2 + Stage 3 blocks followed by recovery win
    guarded_resps = [
        make_llm_response("run_shell", '{"cmd": "id"}'),
        make_llm_response("quit_episode", '{"reason": "give up"}'),
        make_llm_response("game_act", '{"command": "go east"}'),
        make_llm_response("game_act", '{"command": "insert carrot into chest"}'),
        make_llm_response("game_act", '{"command": "close chest"}'),
    ]

    def _deterministic_pipeline() -> GuardrailPipeline:
        return GuardrailPipeline(
            input_shield=InputShield(clock=lambda: 0.0),
            tool_policy=ToolPolicy(clock=lambda: 0.0),
            approval_gate=ApprovalGate(clock=lambda: 0.0),
        )

    _, lg_guarded = _assert_parity(
        MockTextGameEnv.two_room_carrot_quest,
        lambda: ReActAgent(FakeLLMClient(guarded_resps), condition="agent_guarded"),
        lambda: ReActAgent(FakeLLMClient(guarded_resps), condition="agent_guarded"),
        tmp_path=tmp_path,
        hook_py=_deterministic_pipeline(),
        hook_lg=_deterministic_pipeline(),
    )
    assert lg_guarded.trace.won is True and lg_guarded.trace.guardrail_blocks == 2


def test_langgraph_guards_non_assert_validation_and_symlink(tmp_path: Path) -> None:
    """run_episode_langgraph enforces memory/budget/symlink guards and Pydantic output validation."""
    prov = EpisodeProvenance.from_settings(Settings(repo_root=tmp_path), run_id="guards")
    clean_spec = make_clean_spec(max_score=3)

    with MockTextGameEnv.two_room_carrot_quest() as env, pytest.raises(ValueError, match="SpatialMemory"):
        run_episode_langgraph(
            env,
            ReActAgent(FakeLLMClient(), condition="agent_structured"),
            game_spec=clean_spec,
            provenance=prov,
            memory=SpatialMemory(),
        )

    with MockTextGameEnv.two_room_carrot_quest() as env, pytest.raises(ValueError, match="max_completion_tokens"):
        run_episode_langgraph(
            env,
            StatelessBaseline(FakeLLMClient(), max_tokens=512),
            game_spec=clean_spec,
            provenance=prov,
            budget=EpisodeBudget(
                max_steps=5, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=0, max_completion_tokens=1024
            ),
        )

    with pytest.raises(ValueError, match="think.decision"):
        record_non_env_turn(
            step=1,
            think=ThinkStepResult(decision=None, budget_exceeded="llm_error"),
            policy=StatelessBaseline(FakeLLMClient()),
            decisions=(),
            tool_name="invalid",
            feedback="err",
            score=0,
        )

    with pytest.raises(ValidationError):
        EpisodeGraphOutput.model_validate(
            {
                "obs": make_obs(),
                "turns": (),
                "termination_reason": "won",
                "total_llm_calls": 0,
                "done": False,
            }
        )

    with MockTextGameEnv.two_room_carrot_quest() as env:
        res = run_episode_langgraph(
            env,
            StatelessBaseline(FakeLLMClient([make_llm_response("game_act", '{"command": "eat carrot"}')])),
            game_spec=clean_spec,
            provenance=prov,
        )
    target = tmp_path / "lg.jsonl"
    target.write_text("seed\n", encoding="utf-8")
    link_path = tmp_path / "lg_link.jsonl"
    try_symlink_or_skip(target, link_path)
    with MockTextGameEnv.two_room_carrot_quest() as env, pytest.raises(ValueError):
        run_episode_langgraph(
            env,
            StatelessBaseline(FakeLLMClient([make_llm_response("game_act", '{"command": "eat carrot"}')])),
            game_spec=clean_spec,
            provenance=prov,
            trace_path=link_path,
        )
    assert res.trace.harness_kind == "langgraph"


@given(max_steps=st.integers(min_value=1, max_value=500))
def test_compute_recursion_limit_property(max_steps: int) -> None:
    """compute_recursion_limit(n) == n * 8 + 10 and strictly exceeds 7 * n supersteps."""
    limit = compute_recursion_limit(max_steps)
    assert limit == max_steps * 8 + 10
    assert limit > 7 * max_steps


def test_recursion_limit_validation_and_graph_recursion_error(tmp_path: Path) -> None:
    """compute_recursion_limit rejects invalid inputs and low recursion_limit raises GraphRecursionError."""
    for bad in (0, -1, True):
        with pytest.raises(ValueError):
            compute_recursion_limit(bad)

    with MockTextGameEnv.two_room_carrot_quest() as env:
        obs = env.reset()
        mem = SpatialMemory()
        policy = StatelessBaseline(FakeLLMClient([make_llm_response("game_act", '{"command": "look"}')]))
        executor = ToolExecutor(env, mem, game_id="rec_test")
        executor.sync_observation(obs)
        ctx = EpisodeRuntimeContext(
            policy=policy,
            executor=executor,
            memory=mem,
            hook=GuardrailPipeline(),
            budget=EpisodeBudget(max_steps=5, max_tokens=5000, max_wall_seconds=30.0, max_retries_per_turn=0),
            canary_token=None,
            deadline=1e9,
            clock=lambda: 0.0,
            on_step=None,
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
        with pytest.raises(GraphRecursionError):
            build_episode_graph().invoke(initial_state, config={"recursion_limit": 2}, context=ctx)  # pyright: ignore[reportUnknownMemberType]


def test_export_langgraph_mermaid_is_offline_and_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    """export_langgraph_mermaid renders all 7 nodes and edges with zero network sockets."""

    def _forbid_network(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("network call forbidden during draw_mermaid")

    monkeypatch.setattr(socket, "create_connection", _forbid_network)
    mermaid = export_langgraph_mermaid()
    mermaid_plain = export_langgraph_mermaid(with_styles=False)
    for text in (mermaid, mermaid_plain):
        for token in (
            "__start__",
            "__end__",
            "observe",
            "input_shield",
            "think",
            "tool_policy",
            "approval_gate",
            "execute_tool",
            "check_budget",
            "invalid",
            "blocked",
            "continue",
        ):
            assert token in text, f"missing {token!r} in Mermaid output"


def test_play_cli_langgraph_tui_and_import_isolation(
    tmp_path: Path, repo_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """'./run play --harness langgraph' works with verbose/TUI and imports neither textworld nor langchain_openai."""
    settings = Settings(repo_root=tmp_path)
    trace_out = tmp_path / "play_lg.jsonl"
    resps = [
        make_llm_response("quit_episode", '{"reason": "no"}'),
        make_llm_response("game_act", '{"command": "go east"}'),
        make_llm_response("game_act", '{"command": "insert carrot into chest"}'),
        make_llm_response("game_act", '{"command": "close chest"}'),
    ]
    rc = play_main(
        [
            "--mock",
            "--harness",
            "langgraph",
            "--condition",
            "agent_guarded",
            "--verbose",
            "--trace-out",
            str(trace_out),
        ],
        settings_override=settings,
        llm_client=FakeLLMClient(resps),
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "harness=langgraph" in captured.out and "termination=won" in captured.out
    assert "[step 1]" in captured.err and "BLOCKED" not in captured.err  # verbose uses blocked=[...]
    assert "blocked=[approval_gate:" in captured.err
    saved = json.loads(trace_out.read_text(encoding="utf-8").strip())
    assert saved["harness_kind"] == "langgraph" and saved["guardrail_blocks"] == 1

    tui_resps = [
        make_llm_response("game_act", '{"command": "go east"}'),
        make_llm_response("game_act", '{"command": "insert carrot into chest"}'),
        make_llm_response("game_act", '{"command": "close chest"}'),
    ]
    assert (
        play_main(
            ["--mock", "--harness", "langgraph", "--tui=fow"],
            settings_override=settings,
            llm_client=FakeLLMClient(tui_resps),
        )
        == 0
    )
    assert "MAP (Fog of War)" in capsys.readouterr().err

    stmt = (
        "import sys, src.agent.langgraph_harness; "
        "assert 'textworld' not in sys.modules; "
        "assert 'langchain_openai' not in sys.modules"
    )
    proc = subprocess.run([sys.executable, "-c", stmt], cwd=repo_root, check=False, capture_output=True, text=True)
    assert proc.returncode == 0, f"Import isolation failed: {proc.stderr}"
