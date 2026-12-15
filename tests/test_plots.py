"""Offline tests for WP-J5 chart generation.

Ref: Docs/implementation_plan.md, section 6, WP-J5.
"""

from __future__ import annotations

import struct
from pathlib import Path

import matplotlib
import pytest

from src.core.types import ConditionName, EpisodeTrace
from src.evaluation.plots import generate_all_figures, plot_pass_k_decay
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


def test_pass_k_chart_rejects_empty_trace_input(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="at least one episode trace"):
        plot_pass_k_decay([], tmp_path)
