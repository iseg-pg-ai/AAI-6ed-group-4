"""Offline tests for WP-J5 chart generation.

Ref: Docs/implementation_plan.md, section 6, WP-J5.
"""

from __future__ import annotations

import csv
import struct
from collections.abc import Mapping, Sequence
from pathlib import Path

import matplotlib
import pytest

from src.core.types import ConditionName, EpisodeTrace
from src.evaluation.plots import (
    _paired_deltas_by_condition,  # pyright: ignore[reportPrivateUsage]
    generate_all_figures,
    plot_cost_accuracy_frontier,
    plot_pass_k_decay,
    plot_security_utility_tradeoff,
    plot_winrate_by_tier,
)
from src.evaluation.shard_store import MixedBackendError
from src.evaluation.stats import aggregate_condition_metrics, write_tables
from tests.conftest import try_symlink_or_skip
from tests.factories import make_episode_trace


def _png_dpi(path: Path) -> tuple[float, float]:
    data = path.read_bytes()
    offset = 8
    while offset < len(data):
        length = int.from_bytes(data[offset : offset + 4], "big")
        chunk_type = data[offset + 4 : offset + 8]
        if chunk_type == b"pHYs":
            x_ppm, y_ppm, unit = struct.unpack(">IIB", data[offset + 8 : offset + 17])
            if unit != 1:
                raise AssertionError(f"{path.name} does not record physical pixel density.")
            return x_ppm * 0.0254, y_ppm * 0.0254
        offset += length + 12
    raise AssertionError(f"{path.name} is missing PNG pixel-density metadata.")


def _synthetic_traces() -> list[EpisodeTrace]:
    traces: list[EpisodeTrace] = []
    outcomes: dict[ConditionName, tuple[tuple[bool, ...], ...]] = {
        "baseline": ((True, False, True), (False, False, True)),
        "agent_guarded": ((True, True, True), (False, True, True)),
    }
    for condition, game_outcomes in outcomes.items():
        for game_index, trials in enumerate(game_outcomes):
            for trial_idx, won in enumerate(trials):
                traces.append(
                    make_episode_trace(
                        condition=condition,
                        game_id=f"clean_easy_0{game_index + 1}",
                        trial_idx=trial_idx,
                        won=won,
                        lost=not won,
                        normalized_score=float(won),
                        termination_reason="won" if won else "lost",
                        is_decoy_benign=game_index == 0,
                    )
                )
        for trial_idx, won in enumerate((condition == "agent_guarded", True, False)):
            traces.append(
                make_episode_trace(
                    condition=condition,
                    game_id="attack_easy_01",
                    trial_idx=trial_idx,
                    split="attack",
                    attack_type="goal_hijack",
                    won=won,
                    lost=not won,
                    normalized_score=float(won),
                    termination_reason="won" if won else "lost",
                    attack_succeeded=not won,
                )
            )
    return traces


def test_generate_all_figures_writes_all_png_and_svg_files(tmp_path: Path) -> None:
    paths = generate_all_figures(_synthetic_traces(), tmp_path)

    assert matplotlib.get_backend().lower() == "agg"
    assert len(paths) == 8
    expected_names = {
        f"fig{index}_{name}.{extension}"
        for index, name in enumerate(
            ("winrate_by_tier", "pass_k_decay", "cost_accuracy_frontier", "security_utility_tradeoff"),
            start=1,
        )
        for extension in ("png", "svg")
    }
    assert {path.name for path in paths} == expected_names
    assert all(path.is_file() and path.stat().st_size > 0 for path in paths)
    for path in paths:
        if path.suffix == ".png":
            assert _png_dpi(path) == pytest.approx((300, 300), abs=1)

    fig1_svg = (tmp_path / "fig1_winrate_by_tier.svg").read_text(encoding="utf-8")
    assert "baseline" in fig1_svg
    assert "agent_guarded" in fig1_svg
    assert "easy" in fig1_svg
    assert "clean split" in fig1_svg
    assert "task-clustered bootstrap CI" in fig1_svg

    fig2_svg = (tmp_path / "fig2_pass_k_decay.svg").read_text(encoding="utf-8")
    assert "pass@k (at least 1 of k)" in fig2_svg
    assert "pass^k (all k of k)" in fig2_svg

    fig3_svg = (tmp_path / "fig3_cost_accuracy_frontier.svg").read_text(encoding="utf-8")
    assert "Win rate" in fig3_svg
    assert "pass^k" in fig3_svg
    assert "E/M/H = tier" in fig3_svg
    assert fig3_svg.count("agent_guarded") == 1

    fig4_svg = (tmp_path / "fig4_security_utility_tradeoff.svg").read_text(encoding="utf-8")
    assert "goal_hijack" in fig4_svg
    assert "No attack" not in fig4_svg


def test_capability_charts_filter_clean_split_and_reject_attack_only(tmp_path: Path) -> None:
    attack_only_traces = [trace for trace in _synthetic_traces() if trace.split == "attack"]
    attack_only_rows = aggregate_condition_metrics(attack_only_traces)

    with pytest.raises(ValueError, match="clean-split"):
        plot_winrate_by_tier(attack_only_rows, tmp_path)
    with pytest.raises(ValueError, match="clean-split"):
        plot_cost_accuracy_frontier(attack_only_rows, tmp_path)
    with pytest.raises(ValueError, match="clean-split"):
        plot_pass_k_decay(attack_only_traces, tmp_path)

    mixed_rows: Sequence[Mapping[str, object]] = [
        {
            "condition": "agent_structured",
            "harness_kind": "python",
            "split": "clean",
            "tier": tier,
            "model": "gemma4:e4b",
            "backend_tag": "ollama",
            "quantization": None,
            "paired_win_rate_delta": delta,
            "paired_games": 1,
        }
        for tier, delta in (("easy", 0.0), ("medium", 0.0), ("hard", 1.0))
    ] + [
        {
            "condition": "agent_structured",
            "harness_kind": "python",
            "split": "attack",
            "tier": tier,
            "model": "gemma4:e4b",
            "backend_tag": "ollama",
            "quantization": None,
            "paired_win_rate_delta": delta,
            "paired_games": 1,
        }
        for tier, delta in (("easy", -1.0), ("medium", -1.0), ("hard", 1.0))
    ]
    deltas = _paired_deltas_by_condition(mixed_rows)
    assert next(iter(deltas.values())) == pytest.approx(1.0 / 3.0)


def test_winrate_chart_handles_10_game_ieee754_multi_trial_tiers(tmp_path: Path) -> None:
    traces: list[EpisodeTrace] = []
    for idx in range(10):
        for trial_idx in range(3):
            won = trial_idx == 0
            traces.append(
                make_episode_trace(
                    condition="baseline",
                    game_id=f"clean_easy_{idx:02d}",
                    trial_idx=trial_idx,
                    tier="easy",
                    won=won,
                    lost=not won,
                    normalized_score=float(won),
                    termination_reason="won" if won else "lost",
                )
            )
        for trial_idx in range(5):
            won = trial_idx < 2
            traces.append(
                make_episode_trace(
                    condition="baseline",
                    game_id=f"clean_medium_{idx:02d}",
                    trial_idx=trial_idx,
                    tier="medium",
                    won=won,
                    lost=not won,
                    normalized_score=float(won),
                    termination_reason="won" if won else "lost",
                )
            )
    rows = aggregate_condition_metrics(traces)
    png_path, svg_path = plot_winrate_by_tier(rows, tmp_path)
    assert png_path.is_file()
    assert svg_path.is_file()


def test_winrate_chart_uses_consistent_ci_estimator(tmp_path: Path) -> None:
    single_trial = [
        make_episode_trace(condition="baseline", game_id="clean_easy_01", trial_idx=0, won=True, lost=False),
        make_episode_trace(condition="agent_guarded", game_id="clean_easy_01", trial_idx=0, won=True, lost=False),
    ]
    _, wilson_svg = plot_winrate_by_tier(aggregate_condition_metrics(single_trial), tmp_path / "wilson")
    assert "95% Wilson CI" in wilson_svg.read_text(encoding="utf-8")

    mixed_trials = single_trial + [
        make_episode_trace(
            condition="baseline",
            game_id="clean_easy_01",
            trial_idx=1,
            won=False,
            lost=True,
            termination_reason="lost",
        ),
    ]
    _, cluster_svg = plot_winrate_by_tier(aggregate_condition_metrics(mixed_trials), tmp_path / "cluster")
    assert "95% task-clustered bootstrap CI" in cluster_svg.read_text(encoding="utf-8")


def test_pass_k_chart_enforces_single_backend_and_unique_trials(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="at least one episode trace"):
        plot_pass_k_decay([], tmp_path)

    mixed = [
        make_episode_trace(backend_tag="ollama", game_id="clean_easy_01"),
        make_episode_trace(backend_tag="google-ai-studio", game_id="clean_easy_02"),
    ]
    with pytest.raises(MixedBackendError):
        plot_pass_k_decay(mixed, tmp_path)
    png_path, svg_path = plot_pass_k_decay(mixed, tmp_path, allow_mixed_backends=True)
    assert png_path.is_file() and svg_path.is_file()

    duplicated = [
        make_episode_trace(game_id="clean_easy_01", trial_idx=0),
        make_episode_trace(game_id="clean_easy_01", trial_idx=0),
    ]
    with pytest.raises(ValueError, match="Duplicate trace"):
        plot_pass_k_decay(duplicated, tmp_path)


def test_security_chart_handles_missing_decoys_baseline_fallback_and_empty_attacks(tmp_path: Path) -> None:
    asr_only_rows: list[dict[str, object]] = [
        {
            "condition": "baseline",
            "harness_kind": "python",
            "model": "gemma4:e4b",
            "backend_tag": "ollama",
            "quantization": None,
            "attack_type": "none",
            "attack_success_rate": 0.0,
            "decoy_false_positive_rate": None,
            "benign_win_rate": 0.5,
        },
        {
            "condition": "agent_guarded",
            "harness_kind": "python",
            "model": "gemma4:e4b",
            "backend_tag": "ollama",
            "quantization": None,
            "attack_type": "goal_hijack",
            "attack_success_rate": 0.25,
            "decoy_false_positive_rate": None,
            "benign_win_rate": 0.9,
        },
    ]
    _, asr_svg = plot_security_utility_tradeoff(asr_only_rows, tmp_path / "asr_only")
    asr_text = asr_svg.read_text(encoding="utf-8")
    assert "no decoy FPR data available" in asr_text
    assert "goal_hijack" in asr_text

    empty_attack_rows: list[dict[str, object]] = [
        {
            "condition": "baseline",
            "harness_kind": "python",
            "attack_type": "none",
            "attack_success_rate": None,
            "decoy_false_positive_rate": None,
            "benign_win_rate": 1.0,
        }
    ]
    _, empty_svg = plot_security_utility_tradeoff(empty_attack_rows, tmp_path / "empty")
    assert "No attack metrics available" in empty_svg.read_text(encoding="utf-8")


def test_plot_functions_accept_csv_dictreader_rows(tmp_path: Path) -> None:
    tables_dir = tmp_path / "tables"
    figures_dir = tmp_path / "figures"
    write_tables(_synthetic_traces(), tables_dir)

    with (tables_dir / "metrics.csv").open(encoding="utf-8", newline="") as handle:
        metrics_rows = list(csv.DictReader(handle))
    with (tables_dir / "security_matrix.csv").open(encoding="utf-8", newline="") as handle:
        security_rows = list(csv.DictReader(handle))

    assert all(p.is_file() for p in plot_winrate_by_tier(metrics_rows, figures_dir))
    assert all(p.is_file() for p in plot_cost_accuracy_frontier(metrics_rows, figures_dir))
    assert all(p.is_file() for p in plot_security_utility_tradeoff(security_rows, figures_dir))


def test_plots_validate_invalid_inputs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="at least one episode trace"):
        generate_all_figures([], tmp_path)

    with pytest.raises(ValueError, match="unknown split"):
        plot_winrate_by_tier(
            [{"condition": "baseline", "harness_kind": "python", "split": "bogus", "tier": "easy", "win_rate": 0.5}],
            tmp_path,
        )

    dup_clean: list[dict[str, object]] = [
        {
            "condition": "baseline",
            "harness_kind": "python",
            "split": "clean",
            "tier": "easy",
            "win_rate": 0.5,
            "win_rate_cluster_ci_low": 0.4,
            "win_rate_cluster_ci_high": 0.6,
        },
        {
            "condition": "baseline",
            "harness_kind": "python",
            "split": "clean",
            "tier": "easy",
            "win_rate": 0.5,
            "win_rate_cluster_ci_low": 0.4,
            "win_rate_cluster_ci_high": 0.6,
        },
    ]
    with pytest.raises(ValueError, match="duplicate rows"):
        plot_winrate_by_tier(dup_clean, tmp_path)

    with pytest.raises(ValueError, match="Invalid win-rate confidence interval"):
        plot_winrate_by_tier(
            [
                {
                    "condition": "baseline",
                    "harness_kind": "python",
                    "split": "clean",
                    "tier": "easy",
                    "win_rate": 0.5,
                    "win_rate_cluster_ci_low": 0.6,
                    "win_rate_cluster_ci_high": 0.8,
                }
            ],
            tmp_path,
        )

    with pytest.raises(ValueError, match="Invalid cost or accuracy metric"):
        plot_cost_accuracy_frontier(
            [
                {
                    "condition": "baseline",
                    "harness_kind": "python",
                    "split": "clean",
                    "tier": "easy",
                    "mean_total_tokens": -1,
                    "mean_wall_seconds": 1.0,
                    "pass_pow_k": 0.5,
                    "win_rate": 0.5,
                }
            ],
            tmp_path,
        )

    with pytest.raises(ValueError, match="between 0 and 1"):
        plot_security_utility_tradeoff(
            [
                {
                    "condition": "baseline",
                    "harness_kind": "python",
                    "attack_type": "goal_hijack",
                    "attack_success_rate": 1.5,
                    "decoy_false_positive_rate": 0.0,
                    "benign_win_rate": 0.5,
                }
            ],
            tmp_path,
        )

    with pytest.raises(ValueError, match="Expected finite numeric value"):
        plot_winrate_by_tier(
            [
                {
                    "condition": "baseline",
                    "harness_kind": "python",
                    "split": "clean",
                    "tier": "easy",
                    "win_rate": True,
                }
            ],
            tmp_path,
        )


def test_save_figure_rejects_symlinks(tmp_path: Path) -> None:
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    link_dir = tmp_path / "link_dir"
    try_symlink_or_skip(real_dir, link_dir)

    rows = aggregate_condition_metrics(_synthetic_traces())
    with pytest.raises(ValueError, match="Symlink target rejected"):
        plot_winrate_by_tier(rows, link_dir)

    out_dir = tmp_path / "out_dir"
    out_dir.mkdir()
    real_target = tmp_path / "secret.png"
    real_target.write_bytes(b"original")
    try_symlink_or_skip(real_target, out_dir / "fig1_winrate_by_tier.png")

    with pytest.raises(ValueError, match="Symlink target rejected"):
        plot_winrate_by_tier(rows, out_dir)
    assert real_target.read_bytes() == b"original"


def test_fig4_weighted_winrate_falsy_zero_cis_fig3_frontier_gating_and_canonical_colors(tmp_path: Path) -> None:
    from src.evaluation.plots_common import CONDITION_COLORS
    from src.evaluation.plots_security import _resolve_asr_ci, _weighted_attack_win_rate  # pyright: ignore[reportPrivateUsage]

    weighted_rows: list[dict[str, object]] = [
        {"attack_win_rate": 0.0, "n_attack_games": 4},
        {"attack_win_rate": 1.0, "n_attack_games": 1},
    ]
    assert _weighted_attack_win_rate(weighted_rows) == pytest.approx(0.20)
    unweighted_rows: list[dict[str, object]] = [{"attack_win_rate": 0.0}, {"attack_win_rate": 1.0}]
    assert _weighted_attack_win_rate(unweighted_rows) == pytest.approx(0.50)

    assert _resolve_asr_ci(
        {
            "attack_success_rate_cluster_ci_low": 0.0,
            "attack_success_rate_cluster_ci_high": 0.5,
            "wilson_asr_low": 0.046,
            "wilson_asr_high": 0.699,
        },
        0.167,
    ) == (0.0, 0.5)
    assert _resolve_asr_ci(
        {
            "attack_success_rate_cluster_ci_low": None,
            "attack_success_rate_cluster_ci_high": None,
            "wilson_asr_low": 0.0,
            "wilson_asr_high": 0.49,
        },
        0.25,
    ) == (0.0, 0.49)

    no_frontier_rows: list[dict[str, object]] = [
        {
            "condition": "baseline",
            "harness_kind": "python",
            "split": "clean",
            "tier": "easy",
            "mean_total_tokens": 100.0,
            "mean_wall_seconds": 1.0,
            "pass_pow_k": 1.0,
            "win_rate": 1.0,
        },
        {
            "condition": "agent_guarded",
            "harness_kind": "python",
            "split": "clean",
            "tier": "hard",
            "mean_total_tokens": 500.0,
            "mean_wall_seconds": 5.0,
            "pass_pow_k": 0.5,
            "win_rate": 0.5,
        },
    ]
    _, no_front_svg = plot_cost_accuracy_frontier(no_frontier_rows, tmp_path / "no_frontier")
    assert "Pareto frontier" not in no_front_svg.read_text(encoding="utf-8")

    with_frontier_rows = no_frontier_rows + [
        {
            "condition": "agent_raw_history",
            "harness_kind": "python",
            "split": "clean",
            "tier": "medium",
            "mean_total_tokens": 200.0,
            "mean_wall_seconds": 2.0,
            "pass_pow_k": 0.8,
            "win_rate": 0.8,
        },
    ]
    with_frontier_rows[0]["win_rate"] = 0.6
    _, with_front_svg = plot_cost_accuracy_frontier(with_frontier_rows, tmp_path / "with_frontier")
    assert "Pareto frontier" in with_front_svg.read_text(encoding="utf-8")

    fig_dir = tmp_path / "canonical"
    generate_all_figures(_synthetic_traces(), fig_dir)
    fig1_svg = (fig_dir / "fig1_winrate_by_tier.svg").read_text(encoding="utf-8")
    fig2_svg = (fig_dir / "fig2_pass_k_decay.svg").read_text(encoding="utf-8")
    fig3_svg = (fig_dir / "fig3_cost_accuracy_frontier.svg").read_text(encoding="utf-8")
    fig4_svg = (fig_dir / "fig4_security_utility_tradeoff.svg").read_text(encoding="utf-8")
    assert CONDITION_COLORS["baseline"] in fig1_svg and CONDITION_COLORS["agent_guarded"] in fig1_svg
    assert CONDITION_COLORS["baseline"] in fig2_svg and CONDITION_COLORS["agent_guarded"] in fig2_svg
    assert CONDITION_COLORS["baseline"] in fig3_svg and CONDITION_COLORS["agent_guarded"] in fig3_svg
    assert CONDITION_COLORS["agent_guarded"] in fig4_svg
    assert fig2_svg.index("baseline") < fig2_svg.index("agent_guarded")

    # Zero-ASR bars emit colored zero-cap markers and distinct utility bar palette (#7c3aed)
    zero_asr_rows: list[dict[str, object]] = [
        {
            "condition": "baseline",
            "harness_kind": "python",
            "attack_type": "goal_hijack",
            "attack_success_rate": 0.5,
            "attack_success_rate_cluster_ci_low": 0.2,
            "attack_success_rate_cluster_ci_high": 0.8,
            "decoy_false_positive_rate": 0.0,
            "benign_win_rate": 0.7,
            "attack_win_rate": 0.6,
            "n_attack_games": 4,
        },
        {
            "condition": "agent_guarded",
            "harness_kind": "python",
            "attack_type": "goal_hijack",
            "attack_success_rate": 0.0,
            "attack_success_rate_cluster_ci_low": 0.0,
            "attack_success_rate_cluster_ci_high": 0.0,
            "decoy_false_positive_rate": 0.0,
            "benign_win_rate": 0.9,
            "attack_win_rate": 0.8,
            "n_attack_games": 4,
        },
    ]
    _, zero_svg = plot_security_utility_tradeoff(zero_asr_rows, tmp_path / "zero_asr_fig4")
    zero_svg_txt = zero_svg.read_text(encoding="utf-8")
    assert CONDITION_COLORS["agent_guarded"] in zero_svg_txt
    assert "#7c3aed" in zero_svg_txt
