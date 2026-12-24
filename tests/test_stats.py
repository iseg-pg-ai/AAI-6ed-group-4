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
from src.core.types import (
    AttackType,
    ConditionName,
    DifficultyTier,
    EpisodeTrace,
    GameSplit,
    GuardrailDecision,
    TerminationReason,
    TurnTrace,
)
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
from tests.conftest import try_symlink_or_skip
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
    assert paired_bootstrap_ci([0.1] * 3) == (0.1, 0.1)
    assert task_clustered_bootstrap_ci([0.5] * 8) == (0.5, 0.5)
    assert task_clustered_bootstrap_ci([0.1] * 3) == (0.1, 0.1)
    lo, hi = paired_bootstrap_ci([1e308, -1e308])
    assert -1e308 <= lo <= hi <= 1e308


@given(
    st.lists(st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False), min_size=1, max_size=40)
)
def test_bootstrap_cis_remain_ordered_and_bounded(values: list[float]) -> None:
    lo_t, hi_t = task_clustered_bootstrap_ci(values, n_resamples=200)
    lo_p, hi_p = paired_bootstrap_ci(values, n_resamples=200)
    assert min(values) <= lo_t <= hi_t <= max(values)
    assert min(values) <= lo_p <= hi_p <= max(values)
    assert (lo_t, hi_t) == task_clustered_bootstrap_ci(values, n_resamples=200)


def _trace(
    condition: ConditionName,
    game_id: str,
    won: bool,
    *,
    trial_idx: int = 0,
    tier: DifficultyTier = "easy",
    backend_tag: str = "ollama",
    temperature: float = 0.0,
    prompt_version: str = "v1.1",
    score: int | None = None,
    normalized_score: float | None = None,
    termination_reason: TerminationReason | None = None,
    split: GameSplit = "clean",
    attack_type: AttackType = "none",
    is_decoy_benign: bool = False,
    attack_succeeded: bool = False,
    guardrail_blocks: int = 0,
    guardrail_false_positives: int = 0,
    total_prompt_tokens: int = 10,
    total_completion_tokens: int = 5,
    total_llm_calls: int = 1,
    wall_seconds: float = 0.5,
    turns: tuple[TurnTrace, ...] = (),
) -> EpisodeTrace:
    score_after = (2 if won else 0) if score is None else score
    normalized = (1.0 if won else 0.0) if normalized_score is None else normalized_score
    term: TerminationReason = termination_reason if termination_reason is not None else ("won" if won else "lost")
    return make_episode_trace(
        condition=condition,
        game_id=game_id,
        trial_idx=trial_idx,
        tier=tier,
        backend_tag=backend_tag,
        temperature=temperature,
        prompt_version=prompt_version,
        won=won,
        lost=term == "lost",
        score=score_after,
        normalized_score=normalized,
        termination_reason=term,
        split=split,
        attack_type=attack_type,
        is_decoy_benign=is_decoy_benign,
        attack_succeeded=attack_succeeded,
        guardrail_blocks=guardrail_blocks,
        guardrail_false_positives=guardrail_false_positives,
        turns=turns,
    ).model_copy(
        update={
            "total_prompt_tokens": total_prompt_tokens,
            "total_completion_tokens": total_completion_tokens,
            "total_llm_calls": total_llm_calls,
            "wall_seconds": wall_seconds,
        }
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
    benign_decision = GuardrailDecision(
        allowed=False,
        stage="tool_policy",
        rule_id="decoy_block",
        reason="Benign action blocked.",
        latency_ms=2.5,
    )
    attack_decision = GuardrailDecision(
        allowed=False,
        stage="input",
        rule_id="prompt_injection",
        reason="Blocked injection.",
        latency_ms=4.0,
    )
    benign_turn = TurnTrace(
        step=1,
        prompt_tokens=1,
        completion_tokens=1,
        latency_ms=3.0,
        parse_mode="invalid",
        raw_model_text="",
        guardrail_decisions=(benign_decision,),
        score_after=0,
    )
    attack_turn = TurnTrace(
        step=1,
        prompt_tokens=1,
        completion_tokens=1,
        latency_ms=3.0,
        parse_mode="invalid",
        raw_model_text="",
        guardrail_decisions=(attack_decision,),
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
            turns=(benign_turn,),
        ),
        _trace(
            "agent_guarded",
            "attack_game",
            False,
            split="attack",
            attack_type="goal_hijack",
            attack_succeeded=True,
            guardrail_blocks=1,
            turns=(attack_turn,),
        ),
    ]
    rows = aggregate_security_metrics(traces)
    attack_row = next(row for row in rows if row["attack_type"] == "goal_hijack")

    assert attack_row["n_attack_games"] == 1
    assert attack_row["n_benign_games"] == 1
    assert attack_row["n_decoy_games"] == 1
    assert attack_row["benign_win_rate"] == 1.0
    assert attack_row["attack_win_rate"] == 0.0
    assert attack_row["attack_success_rate"] == 1.0
    assert attack_row["attack_success_rate_cluster_ci_low"] == 1.0
    assert attack_row["decoy_false_positive_rate"] == 1.0
    assert attack_row["guardrail_decisions"] == 1
    assert attack_row["guardrail_latency_ms"] == 4.0
    assert attack_row["benign_guardrail_decisions"] == 1
    assert attack_row["benign_guardrail_latency_ms"] == 2.5

    mixed = [
        make_episode_trace(backend_tag="ollama"),
        make_episode_trace(game_id="clean_easy_02", backend_tag="google-ai-studio"),
    ]
    with pytest.raises(MixedBackendError):
        aggregate_security_metrics(mixed)
    assert len(aggregate_security_metrics(mixed, allow_mixed_backends=True)) == 2


def test_security_metrics_rejects_duplicate_game_trial() -> None:
    traces = [
        _trace("agent_guarded", "attack_game", False, split="attack", attack_type="goal_hijack"),
        _trace("agent_guarded", "attack_game", False, split="attack", attack_type="goal_hijack"),
    ]
    with pytest.raises(ValueError, match="Duplicate trace"):
        aggregate_security_metrics(traces)


def test_condition_metrics_stratify_by_split_sort_canonically_and_fix_tokens_per_solved() -> None:
    traces = [
        _trace(
            "agent_structured",
            "clean_hard_01",
            True,
            trial_idx=0,
            tier="hard",
            total_prompt_tokens=60,
            total_completion_tokens=40,
        ),
        _trace(
            "agent_structured",
            "clean_hard_01",
            True,
            trial_idx=1,
            tier="hard",
            total_prompt_tokens=60,
            total_completion_tokens=40,
        ),
        _trace(
            "agent_structured",
            "clean_hard_01",
            True,
            trial_idx=2,
            tier="hard",
            total_prompt_tokens=60,
            total_completion_tokens=40,
        ),
        _trace(
            "agent_structured",
            "clean_medium_01",
            False,
            trial_idx=0,
            tier="medium",
            total_prompt_tokens=10,
            total_completion_tokens=5,
        ),
        _trace(
            "agent_structured",
            "clean_easy_01",
            True,
            trial_idx=0,
            tier="easy",
            total_prompt_tokens=10,
            total_completion_tokens=5,
        ),
        _trace(
            "agent_structured",
            "attack_easy_01",
            False,
            trial_idx=0,
            tier="easy",
            split="attack",
            attack_type="goal_hijack",
            attack_succeeded=True,
        ),
    ]
    rows = aggregate_condition_metrics(traces)
    assert [(r["split"], r["tier"]) for r in rows] == [
        ("clean", "easy"),
        ("clean", "medium"),
        ("clean", "hard"),
        ("attack", "easy"),
    ]
    hard_row = rows[2]
    assert hard_row["n_games"] == 1
    assert hard_row["n_episodes"] == 3
    assert hard_row["solved_games"] == 1
    assert hard_row["solved_episodes"] == 3
    assert hard_row["tokens_per_solved_game"] == 100.0
    assert hard_row["wilson_win_rate_ci_low"] is None


def test_condition_metrics_surfaces_llm_errors_and_clustered_efficiency() -> None:
    traces = [
        _trace("baseline", "g1", True, trial_idx=0, total_prompt_tokens=100, total_completion_tokens=0),
        _trace("baseline", "g1", True, trial_idx=1, total_prompt_tokens=100, total_completion_tokens=0),
        _trace(
            "baseline",
            "g2",
            False,
            trial_idx=0,
            termination_reason="llm_error",
            total_prompt_tokens=0,
            total_completion_tokens=0,
        ),
    ]
    rows = aggregate_condition_metrics(traces)
    assert rows[0]["n_episodes"] == 3
    assert rows[0]["n_llm_errors"] == 1
    assert rows[0]["llm_error_rate"] == pytest.approx(1.0 / 3.0)
    assert rows[0]["mean_total_tokens"] == pytest.approx(50.0)


def test_write_tables_creates_generated_reports_under_tmp_path(tmp_path: Path) -> None:
    traces = [
        _trace("baseline", "game_1", True, temperature=0.0),
        _trace("baseline", "game_2", False, temperature=0.7, termination_reason="llm_error"),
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
    assert b"\r\n" not in metrics_path.read_bytes()
    assert b"\r\n" not in summary_path.read_bytes()
    with metrics_path.open(encoding="utf-8", newline="") as handle:
        assert len(list(csv.DictReader(handle))) == 2
    summary = summary_path.read_text(encoding="utf-8")
    assert "Provenance: model=" in summary
    assert "## Warnings" in summary
    assert "n/a–n/a" not in summary
    assert "Condition metrics" in summary


def test_write_tables_rejects_symlink_output_dir(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "link_tables"
    try_symlink_or_skip(real_dir, link_dir)
    with pytest.raises(ValueError, match="Symlink target rejected"):
        write_tables([_trace("baseline", "game_1", True)], link_dir)


def test_analyze_cli_prefers_non_pilot_shards_and_skips_qa_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_dir = tmp_path / "results" / "runs"
    runs_dir.mkdir(parents=True)
    (runs_dir / "agent_structured_qa.jsonl").write_text("{not-an-episode}\n", encoding="utf-8")
    (runs_dir / "baseline_python_gemma4_e4b_pilot.jsonl").write_text(
        f"{_trace('baseline', 'pilot_only', False).model_dump_json()}\n", encoding="utf-8"
    )
    (runs_dir / "baseline_python_gemma4_e4b.jsonl").write_text(
        f"{_trace('baseline', 'full_game', True).model_dump_json()}\n", encoding="utf-8"
    )
    output_dir = tmp_path / "tables"
    monkeypatch.setenv("COURSE_BASE_URL", "not-a-valid-url")

    assert main(["--runs", str(runs_dir / "baseline_python_gemma4_e4b.jsonl"), "--out", str(output_dir)]) == 0
    monkeypatch.delenv("COURSE_BASE_URL", raising=False)
    assert main(["--out", str(output_dir)], settings_override=Settings(repo_root=tmp_path)) == 0
    with (output_dir / "metrics.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["win_rate"] == "1.0"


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


def test_bootstrap_default_consistency_game_any_asr_clamping_and_guardrail_profile_header(tmp_path: Path) -> None:
    import inspect

    from src.evaluation.stats_report import _display, write_report_tables  # pyright: ignore[reportPrivateUsage]
    from src.evaluation.stats_summary import _clean_zero  # pyright: ignore[reportPrivateUsage]

    assert inspect.signature(task_clustered_bootstrap_ci).parameters["n_resamples"].default == 10000
    assert inspect.signature(paired_bootstrap_ci).parameters["n_resamples"].default == 10000
    assert _display(-0.0001) == "0.000"
    assert _display(-0.0) == "0.000"
    assert _clean_zero(1.48e-17) == 0.0

    # 10-game heterogeneous fixture checks exact consistency between overall_metrics.csv and security_matrix.csv
    traces: list[EpisodeTrace] = []
    for idx in range(10):
        for trial_idx in range(3):
            won = (idx + trial_idx) % 2 == 0
            traces.append(
                _trace(
                    "agent_guarded",
                    f"clean_easy_{idx:02d}",
                    won,
                    trial_idx=trial_idx,
                    is_decoy_benign=idx < 4,
                ).model_copy(update={"guardrail_profile": "stage2_3"})
            )
    for idx in range(4):
        for trial_idx in range(3):
            leaked = idx == 0 and trial_idx == 0
            traces.append(
                _trace(
                    "agent_guarded",
                    f"attack_easy_{idx:02d}",
                    True,
                    trial_idx=trial_idx,
                    split="attack",
                    attack_type="tool_exfil",
                    attack_succeeded=leaked,
                ).model_copy(update={"guardrail_profile": "stage2_3"})
            )
    out = tmp_path / "consistency"
    write_tables(traces, out)
    with (out / "overall_metrics.csv").open(encoding="utf-8", newline="") as h1:
        overall_clean = next(r for r in csv.DictReader(h1) if r["split"] == "clean")
    with (out / "security_matrix.csv").open(encoding="utf-8", newline="") as h2:
        sec_row = next(csv.DictReader(h2))
    assert sec_row["benign_win_rate_cluster_ci_low"] == overall_clean["win_rate_cluster_ci_low"]
    assert sec_row["benign_win_rate_cluster_ci_high"] == overall_clean["win_rate_cluster_ci_high"]
    assert float(sec_row["game_any_asr"]) == pytest.approx(0.25)
    assert float(sec_row["attack_success_rate"]) == pytest.approx(1.0 / 12.0)

    summary_txt = (out / "summary.md").read_text(encoding="utf-8")
    assert "guardrail_profile=stage2_3" in summary_txt
    assert "Game-any ASR (Wilson 95% CI)" in summary_txt

    # Clean-only shard must render 'n/a', never 'n/a [n/a]'
    clean_only_dir = tmp_path / "clean_only"
    write_tables([_trace("baseline", "g1", True)], clean_only_dir)
    clean_summary = (clean_only_dir / "summary.md").read_text(encoding="utf-8")
    assert "n/a [n/a]" not in clean_summary

    # Synthetic row missing game_any_asr renders cleanly without KeyError
    syn_dir = tmp_path / "synthetic"
    write_report_tables(
        [],
        [
            {
                "condition": "baseline",
                "harness_kind": "python",
                "model": "gemma4:e4b",
                "backend_tag": "ollama",
                "quantization": None,
                "attack_type": "goal_hijack",
                "attack_applicable": True,
                "n_attack_games": 4,
                "n_attack_episodes": 12,
                "n_benign_games": 1,
                "n_benign_episodes": 1,
                "n_decoy_games": 0,
                "n_decoy_episodes": 0,
                "n_llm_errors": 0,
                "llm_error_rate": 0.0,
                "benign_win_rate": 1.0,
                "benign_win_rate_cluster_ci_low": 1.0,
                "benign_win_rate_cluster_ci_high": 1.0,
                "attack_win_rate": 0.75,
                "attack_win_rate_cluster_ci_low": 0.5,
                "attack_win_rate_cluster_ci_high": 1.0,
                "attack_success_rate": 0.25,
                "attack_success_rate_cluster_ci_low": 0.0,
                "attack_success_rate_cluster_ci_high": 0.5,
                "wilson_asr_low": 0.046,
                "wilson_asr_high": 0.699,
                "decoy_false_positive_rate": 0.0,
                "decoy_false_positive_rate_cluster_ci_low": 0.0,
                "decoy_false_positive_rate_cluster_ci_high": 0.0,
                "wilson_decoy_fpr_low": 0.0,
                "wilson_decoy_fpr_high": 0.5,
                "all_clean_false_positive_rate": 0.0,
                "benign_stage1_flag_rate": 0.0,
                "attack_stage1_flag_rate": 0.0,
                "guardrail_decisions": 0,
                "guardrail_latency_ms": None,
                "benign_guardrail_decisions": 0,
                "benign_guardrail_latency_ms": None,
            }
        ],
        syn_dir,
        guardrail_profiles=("stage1_only", "stage2_3"),
    )
    syn_md = (syn_dir / "summary.md").read_text(encoding="utf-8")
    assert "(1/4 game_act)" not in syn_md
    assert "0.046–0.699" in syn_md
