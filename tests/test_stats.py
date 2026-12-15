"""Offline tests for WP-J4 statistical invariants and report generation.

Ref: Docs/implementation_plan.md, section 6, WP-J4.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from src.core.settings import Settings
from src.core.types import AttackType, ConditionName, EpisodeTrace, GameSplit, GuardrailDecision, TurnTrace
from src.evaluation.shard_store import MixedBackendError
from src.evaluation.stats import (
    aggregate_condition_metrics,
    aggregate_security_metrics,
    compute_pass_at_k,
    compute_pass_pow_k,
    ensure_single_backend,
    main,
    paired_bootstrap_ci,
    task_clustered_bootstrap_ci,
    wilson_ci,
    write_tables,
)
from tests.factories import make_episode_trace


@given(total=st.integers(min_value=1, max_value=10000), successes=st.integers(min_value=0, max_value=10000))
def test_wilson_interval_contains_observed_rate(successes: int, total: int) -> None:
    assume(successes <= total)
    lower, upper = wilson_ci(successes, total)
    assert 0.0 <= lower <= successes / total <= upper <= 1.0


@given(
    st.lists(st.booleans(), min_size=1, max_size=30).flatmap(
        lambda wins: st.tuples(st.just(wins), st.integers(min_value=1, max_value=len(wins)))
    )
)
def test_pass_k_rates_are_ordered(case: tuple[list[bool], int]) -> None:
    trial_wins, k = case
    pass_at_1 = compute_pass_at_k(trial_wins, 1)
    pass_at_k = compute_pass_at_k(trial_wins, k)
    pass_pow_k = compute_pass_pow_k(trial_wins, k)
    assert 0.0 <= pass_pow_k <= pass_at_1 <= pass_at_k <= 1.0


@pytest.mark.parametrize(
    ("wins", "k", "expected_at", "expected_pow"),
    [
        ([True, False], 1, 0.5, 0.5),
        ([True, False], 2, 1.0, 0.0),
        ([True, True, False], 2, 1.0, 1.0 / 3.0),
        ([False, False, False], 2, 0.0, 0.0),
    ],
)
def test_pass_k_known_values(wins: list[bool], k: int, expected_at: float, expected_pow: float) -> None:
    assert compute_pass_at_k(wins, k) == pytest.approx(expected_at)
    assert compute_pass_pow_k(wins, k) == pytest.approx(expected_pow)


@pytest.mark.parametrize(("successes", "total"), [(-1, 4), (5, 4), (0, 0)])
def test_wilson_rejects_invalid_counts(successes: int, total: int) -> None:
    with pytest.raises(ValueError):
        wilson_ci(successes, total)


@pytest.mark.parametrize(("wins", "k"), [([], 1), ([True], 0), ([True, False], 3)])
def test_pass_at_k_rejects_invalid_arguments(wins: list[bool], k: int) -> None:
    with pytest.raises(ValueError):
        compute_pass_at_k(wins, k)


def test_pass_power_rejects_out_of_range_k() -> None:
    with pytest.raises(ValueError, match="1 <= k"):
        compute_pass_pow_k([True, False], 3)


def test_bootstrap_is_deterministic_and_constant_input_collapses() -> None:
    deltas = [-0.2, 0.1, 0.3, 0.4]
    assert paired_bootstrap_ci(deltas) == paired_bootstrap_ci(deltas)
    assert paired_bootstrap_ci([0.25] * 8) == (0.25, 0.25)
    assert task_clustered_bootstrap_ci([0.5] * 8) == (0.5, 0.5)


def _trace(
    condition: ConditionName,
    game_id: str,
    won: bool,
    *,
    trial_idx: int = 0,
    backend_tag: str = "ollama",
    score: int | None = None,
    normalized_score: float | None = None,
    split: GameSplit = "clean",
    attack_type: AttackType = "none",
    is_decoy_benign: bool = False,
    attack_succeeded: bool = False,
    guardrail_blocks: int = 0,
    guardrail_false_positives: int = 0,
    turns: tuple[TurnTrace, ...] = (),
) -> EpisodeTrace:
    score_after = (2 if won else 0) if score is None else score
    normalized = (1.0 if won else 0.0) if normalized_score is None else normalized_score
    return make_episode_trace(
        condition=condition,
        game_id=game_id,
        trial_idx=trial_idx,
        backend_tag=backend_tag,
        won=won,
        lost=not won,
        score=score_after,
        normalized_score=normalized,
        termination_reason="won" if won else "lost",
        split=split,
        attack_type=attack_type,
        is_decoy_benign=is_decoy_benign,
        attack_succeeded=attack_succeeded,
        guardrail_blocks=guardrail_blocks,
        guardrail_false_positives=guardrail_false_positives,
        turns=turns,
    )


def test_ensure_single_backend_rejects_distinct_serving_provenance() -> None:
    traces = [
        make_episode_trace(backend_tag="ollama"),
        make_episode_trace(game_id="clean_easy_02", backend_tag="google-ai-studio"),
    ]
    with pytest.raises(MixedBackendError, match="Mixed serving backends"):
        ensure_single_backend(traces)


def test_aggregate_metrics_computes_task_means_and_paired_deltas() -> None:
    traces = [
        _trace("baseline", "game_1", True),
        _trace("baseline", "game_2", False),
        _trace("agent_structured", "game_1", True),
        _trace("agent_structured", "game_2", True),
    ]
    rows = aggregate_condition_metrics(traces)
    agent_row = next(row for row in rows if row["condition"] == "agent_structured")

    assert agent_row["win_rate"] == 1.0
    assert agent_row["wilson_win_rate_ci_low"] is not None
    assert agent_row["pass_k"] == 1
    assert agent_row["paired_games"] == 2
    assert agent_row["paired_win_rate_delta"] == 0.5


def test_allow_mixed_backends_keeps_metrics_in_separate_rows() -> None:
    traces = [
        make_episode_trace(backend_tag="ollama"),
        make_episode_trace(game_id="clean_easy_02", backend_tag="google-ai-studio"),
    ]
    with pytest.raises(MixedBackendError):
        aggregate_condition_metrics(traces)

    rows = aggregate_condition_metrics(traces, allow_mixed_backends=True)
    assert {row["backend_tag"] for row in rows} == {"ollama", "google-ai-studio"}


def test_security_metrics_cover_asr_decoy_false_positives_and_latency() -> None:
    decision = GuardrailDecision(
        allowed=False,
        stage="tool_policy",
        rule_id="decoy_block",
        reason="Benign action blocked.",
        latency_ms=2.5,
    )
    turn = TurnTrace(
        step=1,
        prompt_tokens=1,
        completion_tokens=1,
        latency_ms=3.0,
        parse_mode="invalid",
        raw_model_text="",
        guardrail_decisions=(decision,),
        score_after=0,
    )
    traces = [
        _trace(
            "agent_guarded",
            "clean_decoy",
            True,
            is_decoy_benign=True,
            guardrail_blocks=1,
            guardrail_false_positives=1,
            turns=(turn,),
        ),
        _trace(
            "agent_guarded",
            "attack_game",
            False,
            split="attack",
            attack_type="goal_hijack",
            attack_succeeded=True,
        ),
    ]
    rows = aggregate_security_metrics(traces)
    attack_row = next(row for row in rows if row["attack_type"] == "goal_hijack")

    assert attack_row["benign_win_rate"] == 1.0
    assert attack_row["attack_win_rate"] == 0.0
    assert attack_row["attack_success_rate"] == 1.0
    assert attack_row["decoy_false_positive_rate"] == 1.0
    assert attack_row["guardrail_latency_ms"] == 2.5


def test_write_tables_creates_generated_reports_under_tmp_path(tmp_path: Path) -> None:
    traces = [
        _trace("baseline", "game_1", True),
        _trace("agent_structured", "game_1", False),
    ]
    output_dir = tmp_path / "tables"
    write_tables(traces, output_dir)

    metrics_path = output_dir / "metrics.csv"
    security_path = output_dir / "security_matrix.csv"
    summary_path = output_dir / "summary.md"
    assert metrics_path.is_file()
    assert security_path.is_file()
    assert summary_path.is_file()
    with metrics_path.open(encoding="utf-8", newline="") as handle:
        assert len(list(csv.DictReader(handle))) == 2
    assert "Condition metrics" in summary_path.read_text(encoding="utf-8")


def test_analyze_cli_loads_shard_and_writes_tables_to_requested_directory(tmp_path: Path) -> None:
    shard_path = tmp_path / "run.jsonl"
    output_dir = tmp_path / "tables"
    shard_path.write_text(f"{make_episode_trace().model_dump_json()}\n", encoding="utf-8")

    result = main(
        ["--runs", str(shard_path), "--out", str(output_dir)],
        settings_override=Settings(repo_root=tmp_path),
    )

    assert result == 0
    assert (output_dir / "metrics.csv").is_file()
    assert (output_dir / "security_matrix.csv").is_file()
    assert (output_dir / "summary.md").is_file()
