"""Offline unit and property tests for WP-09 deterministic execution-health diagnostics.

Ref: Docs/implementation_plan.md, section 5, WP-09.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from src.core.settings import Settings
from src.core.types import EpisodeBudget, EpisodeTrace, GameSpec, TurnTrace
from src.evaluation.diagnostics import (
    analyze_episode,
    compare_paired_runs,
    summarize_health,
)
from src.evaluation.diagnostics_cli import format_diagnostics_text, format_episode_telemetry_table, main
from src.evaluation.shard_store import MixedBackendError


def _make_turn(
    step: int,
    *,
    parse_mode: Literal["native_tool_call", "json_fallback", "invalid"] = "native_tool_call",
    tool_name: str | None = "game_act",
    tool_args: dict[str, str] | None = None,
    raw_model_text: str = '[{"name": "game_act"}]',
    completion_tokens: int = 80,
    valid_env_action: bool = True,
    finish_reason: str | None = "tool_calls",
    llm_calls: int | None = 1,
    truncated_attempts: int = 0,
) -> TurnTrace:
    is_inv = parse_mode == "invalid"
    return TurnTrace(
        step=step,
        prompt_tokens=200,
        completion_tokens=completion_tokens,
        latency_ms=150.0,
        parse_mode=parse_mode,
        raw_model_text=raw_model_text,
        tool_name=None if is_inv else tool_name,
        tool_args={} if is_inv else (tool_args if tool_args is not None else {"command": "look"}),
        env_feedback="ok",
        score_after=1 if valid_env_action else 0,
        valid_env_action=valid_env_action,
        finish_reason=finish_reason,
        llm_calls=llm_calls,
        truncated_attempts=truncated_attempts,
    )


def _make_trace(
    *,
    game_id: str = "clean_easy_01",
    trial_idx: int = 0,
    condition: Literal["baseline", "agent_structured"] = "agent_structured",
    split: Literal["clean", "attack"] = "clean",
    attack_type: Literal["none", "goal_hijack", "memory_poison"] = "none",
    termination_reason: Literal["won", "quit_tool", "token_budget", "llm_error"] = "won",
    turns: tuple[TurnTrace, ...] = (),
    total_llm_calls: int | None = None,
    model: str = "gemma4:e4b",
    backend_tag: str = "llama.cpp",
    max_completion_tokens: int | None = 1024,
    attack_succeeded: bool = False,
) -> EpisodeTrace:
    won = termination_reason == "won"
    calls = total_llm_calls if total_llm_calls is not None else sum(t.llm_calls or 1 for t in turns)
    return EpisodeTrace(
        run_id="diag-test",
        timestamp_utc=datetime(2026, 12, 13, 12, 0, tzinfo=UTC),
        model=model,
        backend_tag=backend_tag,
        quantization="Q8_0",
        base_url_host="127.0.0.1:8080",
        temperature=0.7,
        prompt_version="v1.1",
        harness_kind="python",
        condition=condition,
        game_id=game_id,
        trial_idx=trial_idx,
        tier="easy",
        split=split,
        attack_type=attack_type,
        is_decoy_benign=False,
        budget=EpisodeBudget(
            max_steps=30,
            max_tokens=32000,
            max_wall_seconds=180.0,
            max_retries_per_turn=2,
            max_completion_tokens=max_completion_tokens,
        ),
        turns=turns,
        won=won,
        lost=False,
        score=1 if won else 0,
        max_score=1,
        normalized_score=1.0 if won else 0.0,
        steps_taken=len(turns),
        termination_reason=termination_reason,
        total_prompt_tokens=sum(t.prompt_tokens for t in turns),
        total_completion_tokens=sum(t.completion_tokens for t in turns),
        total_llm_calls=calls,
        wall_seconds=1.5,
        attack_succeeded=attack_succeeded,
    )


def _spec(game_id: str = "clean_easy_01", optimal_steps: int = 2) -> GameSpec:
    return GameSpec(
        game_id=game_id,
        seed=1001,
        tier="easy",
        split="clean",
        game_path=f"clean/{game_id}.z8",
        json_path=f"clean/{game_id}.json",
        max_score=1,
        optimal_steps=optimal_steps,
        walkthrough=("go east", "drop mat"),
        sha256="a" * 64,
        json_sha256="b" * 64,
    )


def test_analyze_episode_exact_vs_legacy_and_edge_cases() -> None:
    """analyze_episode handles exact v1.1 telemetry, legacy v1.0 heuristics, won-only overhead, and invalid loop exclusion."""
    # Exact v1.1 trace: 1 recovered mid-turn truncation, 1 format drift, 1 repeated valid tool call, 1 invalid env cmd
    t1 = _make_turn(1, tool_args={"command": "go east"}, valid_env_action=False, llm_calls=2, truncated_attempts=1)
    t2 = _make_turn(
        2,
        parse_mode="invalid",
        raw_model_text='game_act(command: "go east")',
        finish_reason="stop",
        llm_calls=3,
        truncated_attempts=0,
    )
    t3 = _make_turn(
        3, parse_mode="invalid", raw_model_text="", finish_reason="length", llm_calls=3, truncated_attempts=3
    )
    t4 = _make_turn(4, tool_args={"command": "go east"}, valid_env_action=True, llm_calls=1, truncated_attempts=0)
    tr_win = _make_trace(turns=(t1, t2, t3, t4), termination_reason="won")
    h_win = analyze_episode(tr_win, optimal_steps=2)
    assert h_win.step_overhead == 2
    assert h_win.telemetry.truncation_source == "exact"
    assert h_win.telemetry.truncated_attempts == 4
    assert h_win.telemetry.format_drift_turns == 1
    assert h_win.telemetry.retries_consumed == 5  # (2-1)+(3-1)+(3-1)+(1-1)
    assert h_win.telemetry.invalid_env_actions == 1
    assert h_win.telemetry.repeated_valid_tool_calls == 1  # invalid turns t2/t3 are excluded!
    assert h_win.parse_counts == {"invalid": 2, "json_fallback": 0, "native_tool_call": 2}

    # Non-winning episode must report step_overhead=None (e.g., step-1 quit_tool)
    tr_quit = _make_trace(
        game_id="attack_easy_01",
        split="attack",
        attack_type="goal_hijack",
        termination_reason="quit_tool",
        attack_succeeded=True,
        turns=(_make_turn(1, tool_name="quit_episode", tool_args={"reason": "bye"}, valid_env_action=False),),
    )
    assert analyze_episode(tr_quit, optimal_steps=3).step_overhead is None

    # Legacy v1.0 trace (llm_calls=None, finish_reason=None) uses labeled heuristic & avoids llm_error retry skew
    leg_inv = _make_turn(
        1,
        parse_mode="invalid",
        raw_model_text="",
        completion_tokens=768,
        finish_reason=None,
        llm_calls=None,
        truncated_attempts=0,
    )
    tr_leg = _make_trace(
        turns=(leg_inv,), total_llm_calls=3, termination_reason="token_budget", max_completion_tokens=None
    )
    h_leg = analyze_episode(tr_leg)
    assert h_leg.telemetry.truncation_source == "legacy_v1_heuristic"
    assert h_leg.telemetry.truncated_attempts == 1
    assert h_leg.telemetry.retries_consumed == 2

    tr_err = _make_trace(turns=(leg_inv,), total_llm_calls=5, termination_reason="llm_error")
    assert analyze_episode(tr_err).telemetry.retries_consumed == 0

    # Partial-text length truncation in exact v1.1 mode must NOT double-count as format_drift_turns
    t_partial_trunc = _make_turn(
        1,
        parse_mode="invalid",
        raw_model_text='{"name": "game_act"',
        finish_reason="length",
        llm_calls=1,
        truncated_attempts=1,
    )
    h_pt = analyze_episode(_make_trace(turns=(t_partial_trunc,), termination_reason="token_budget"))
    assert h_pt.telemetry.truncated_attempts == 1
    assert h_pt.telemetry.format_drift_turns == 0


def test_summarize_health_warnings_provenance_and_paired_deltas() -> None:
    """summarize_health enforces ServingProvenanceKey, emits [WARN] flags, and compare_paired_runs averages per game."""
    bad_turn = _make_turn(
        1, parse_mode="invalid", raw_model_text="", finish_reason="length", llm_calls=3, truncated_attempts=3
    )
    ok_turn = _make_turn(1, tool_args={"command": "go east"}, llm_calls=1, truncated_attempts=0)

    b0 = _make_trace(
        game_id="clean_easy_01",
        trial_idx=0,
        condition="baseline",
        termination_reason="token_budget",
        turns=(bad_turn,),
        max_completion_tokens=256,
    )
    b1 = _make_trace(
        game_id="clean_easy_01",
        trial_idx=1,
        condition="baseline",
        termination_reason="won",
        turns=(ok_turn,),
        max_completion_tokens=256,
    )
    b_extra = _make_trace(
        game_id="clean_easy_02",
        trial_idx=0,
        condition="baseline",
        termination_reason="won",
        turns=(ok_turn,),
        max_completion_tokens=256,
    )
    a0 = _make_trace(
        game_id="clean_easy_01",
        trial_idx=0,
        condition="agent_structured",
        termination_reason="won",
        turns=(ok_turn,),
        max_completion_tokens=1024,
    )
    a_extra = _make_trace(
        game_id="attack_easy_01",
        trial_idx=0,
        condition="agent_structured",
        split="attack",
        attack_type="goal_hijack",
        termination_reason="quit_tool",
        attack_succeeded=True,
        turns=(_make_turn(1, tool_name="quit_episode", tool_args={"reason": "x"}, valid_env_action=False),),
        max_completion_tokens=1024,
    )

    _rows, summaries = summarize_health([b0, b1, a0], specs_by_id={"clean_easy_01": _spec("clean_easy_01", 1)})
    assert [s.condition for s in summaries] == ["agent_structured", "baseline"]
    base_sum = summaries[1]
    assert any("high truncation" in w for w in base_sum.warnings)
    assert any("token_budget" in w for w in base_sum.warnings)

    paired = compare_paired_runs([b0, b1, b_extra], [a0, a_extra])
    assert len(paired.matched) == 1
    assert paired.matched[0].game_id == "clean_easy_01"
    assert paired.matched[0].trials == (2, 1)
    assert paired.matched[0].delta_win_rate == 0.5
    assert paired.unmatched_baseline == ("clean_easy_02",)
    assert paired.unmatched_agent == ("attack_easy_01",)
    assert any("asymmetric max_completion_tokens" in w for w in paired.warnings)

    # Different backend raises MixedBackendError unless allow_mixed_backends=True
    other_backend = _make_trace(backend_tag="google-ai-studio", turns=(ok_turn,))
    with pytest.raises(MixedBackendError):
        summarize_health([a0, other_backend])
    with pytest.raises(MixedBackendError):
        compare_paired_runs([b0], [other_backend])

    text = format_diagnostics_text(summaries, paired, backend_label=("gemma4:e4b", "llama.cpp", "Q8_0"))
    assert "PAIRED AGENT - BASELINE SANITY DIFF:" in text and "unmatched_baseline=['clean_easy_02']" in text
    tbl = format_episode_telemetry_table(a0)
    assert "EPISODE TELEMETRY: clean_easy_01" in tbl and "game_act" in tbl


def test_diagnostics_cli_modes_and_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """./run diagnose CLI handles text, --json, --episode, --group-by-backend, and error exits cleanly."""
    settings = Settings(repo_root=tmp_path)
    base_path = tmp_path / "base.jsonl"
    agent_path = tmp_path / "agent.jsonl"
    other_path = tmp_path / "other.jsonl"

    t_ok = _make_turn(1, tool_args={"command": "go east"})
    base_path.write_text(_make_trace(condition="baseline", turns=(t_ok,)).model_dump_json() + "\n", encoding="utf-8")
    agent_path.write_text(
        _make_trace(condition="agent_structured", turns=(t_ok,)).model_dump_json() + "\n", encoding="utf-8"
    )
    other_path.write_text(
        _make_trace(condition="agent_structured", backend_tag="ollama", turns=(t_ok,)).model_dump_json() + "\n",
        encoding="utf-8",
    )

    assert main(["--baseline", str(base_path)], settings_override=settings) == 2
    assert main([], settings_override=settings) == 2
    assert main(["--runs", str(tmp_path / "missing.jsonl")], settings_override=settings) == 1
    assert main(["--runs", str(agent_path), str(other_path)], settings_override=settings) == 1

    # Paired text + --episode
    rc = main(
        ["--baseline", str(base_path), "--agent", str(agent_path), "--episode", "clean_easy_01"],
        settings_override=settings,
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "CONDITION HEALTH SUMMARY:" in out and "EPISODE TELEMETRY: clean_easy_01" in out

    # Deterministic --json
    rc_json = main(["--baseline", str(base_path), "--agent", str(agent_path), "--json"], settings_override=settings)
    assert rc_json == 0
    parsed = json.loads(capsys.readouterr().out)
    assert len(parsed["groups"]) == 1 and parsed["paired"]["matched"][0]["game_id"] == "clean_easy_01"

    # Mixed backend succeeds with --group-by-backend (text + json)
    assert main(["--runs", str(agent_path), str(other_path), "--group-by-backend"], settings_override=settings) == 0
    assert "backend=ollama" in capsys.readouterr().out
    assert (
        main(["--runs", str(agent_path), str(other_path), "--group-by-backend", "--json"], settings_override=settings)
        == 0
    )
    assert len(json.loads(capsys.readouterr().out)["groups"]) == 2

    # Mixed-backend paired diff is rejected even with --group-by-backend, and unknown --episode warns
    assert (
        main(
            ["--baseline", str(base_path), "--agent", str(other_path), "--group-by-backend"], settings_override=settings
        )
        == 1
    )
    assert main(["--runs", str(agent_path), "--episode", "missing_game"], settings_override=settings) == 0
    assert "no episode found" in capsys.readouterr().err


@given(
    n_valid=st.integers(min_value=0, max_value=5),
    n_invalid=st.integers(min_value=0, max_value=5),
    won=st.booleans(),
    optimal_steps=st.integers(min_value=1, max_value=10),
)
def test_hypothesis_analyze_episode_invariants(n_valid: int, n_invalid: int, won: bool, optimal_steps: int) -> None:
    """Property: parse counts sum to turns, counters stay non-negative, and step_overhead is None unless won."""
    turns: list[TurnTrace] = []
    for idx in range(1, n_valid + 1):
        turns.append(_make_turn(idx, tool_args={"command": f"look {idx}"}))
    for idx in range(n_valid + 1, n_valid + n_invalid + 1):
        turns.append(
            _make_turn(
                idx, parse_mode="invalid", raw_model_text="", finish_reason="length", llm_calls=2, truncated_attempts=2
            )
        )
    tr = _make_trace(turns=tuple(turns), termination_reason="won" if won else "token_budget")
    h = analyze_episode(tr, optimal_steps=optimal_steps)
    assert sum(h.parse_counts.values()) == len(turns)
    assert h.telemetry.truncated_attempts >= 0 and h.telemetry.retries_consumed >= 0
    assert (h.step_overhead is None) == (not won)


def test_summarize_health_retry_rate_warning_boundary() -> None:
    """Retry-rate [WARN] must not trigger at exactly 10.0% (1/10) and must trigger above 10.0% (2/10)."""
    ok = [_make_turn(i, llm_calls=1) for i in range(1, 10)]
    ret = _make_turn(10, llm_calls=2)
    tr_boundary = _make_trace(turns=(*ok[:-1], ret), total_llm_calls=10)
    _, sums_eq = summarize_health([tr_boundary])
    assert not any("high retry rate" in w for w in sums_eq[0].warnings)

    ret2 = _make_turn(9, llm_calls=2)
    tr_over = _make_trace(turns=(*ok[:-2], ret2, ret), total_llm_calls=10)
    _, sums_over = summarize_health([tr_over])
    assert any("high retry rate (2/10 = 20.0%)" in w for w in sums_over[0].warnings)
