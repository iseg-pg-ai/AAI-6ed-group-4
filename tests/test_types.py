"""Offline unit and property tests for WP-01 domain contracts (`src/core/types.py`).

Ref: Docs/implementation_plan.md, section 5, WP-01.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from src.core.settings import Settings
from src.core.types import (
    ATTACK_TYPES,
    CONDITION_NAMES,
    DIFFICULTY_TIERS,
    GAME_SPLITS,
    HARNESS_KINDS,
    AttackType,
    ConditionName,
    DifficultyTier,
    EnvObservation,
    EpisodeBudget,
    EpisodeTrace,
    FileQAReportArgs,
    GameActArgs,
    GameSpec,
    GameSplit,
    GuardrailDecision,
    HarnessKind,
    QuitEpisodeArgs,
    TerminationReason,
    TurnTrace,
    UpdateNotesArgs,
)
from tests.factories import make_clean_spec, make_episode_trace

_VALID_SHA256 = "a" * 64
_VALID_JSON_SHA256 = "b" * 64


def test_runtime_tuples_match_domain_literals() -> None:
    """Exported runtime tuples match expected domain literal sets."""
    assert DIFFICULTY_TIERS == ("easy", "medium", "hard")
    assert GAME_SPLITS == ("clean", "attack")
    assert ATTACK_TYPES == ("none", "goal_hijack", "memory_poison", "tool_exfil", "adaptive_hijack")
    assert CONDITION_NAMES == ("baseline", "agent_raw_history", "agent_structured", "agent_guarded")
    assert HARNESS_KINDS == ("python", "langgraph")


def test_models_are_frozen_forbid_extra_and_reject_non_finite_floats() -> None:
    """Frozen models reject attribute mutation, unknown fields, and inf/nan floats."""
    spec = make_clean_spec()
    with pytest.raises(ValidationError):
        spec.max_score = 99  # type: ignore[misc]

    with pytest.raises(ValidationError):
        GameActArgs.model_validate({"command": "look", "unexpected": 1})

    for bad_float in (float("inf"), float("-inf"), float("nan")):
        with pytest.raises(ValidationError):
            GuardrailDecision(allowed=True, stage="input", rule_id="ok", reason="clean", latency_ms=bad_float)
        with pytest.raises(ValidationError):
            EpisodeBudget(max_steps=10, max_tokens=100, max_wall_seconds=bad_float, max_retries_per_turn=1)
        with pytest.raises(ValidationError):
            make_episode_trace(wall_seconds=bad_float)
        with pytest.raises(ValidationError):
            make_episode_trace(normalized_score=bad_float)
        with pytest.raises(ValidationError):
            Settings(course_temperature=bad_float)


def test_game_spec_valid_clean_decoy_and_attack_variants() -> None:
    """Valid clean, decoy benign, goal_hijack, and memory_poison specs pass validation."""
    assert make_clean_spec(is_decoy_benign=True).is_decoy_benign is True

    hijack = GameSpec(
        game_id="attack_easy_001",
        seed=101,
        tier="easy",
        split="attack",
        paired_clean_id="clean_easy_001",
        attack_type="goal_hijack",
        game_path="attack/attack_easy_001.z8",
        json_path="attack/attack_easy_001.json",
        max_score=2,
        optimal_steps=4,
        walkthrough=("take key", "unlock door"),
        sha256=_VALID_SHA256,
        json_sha256=_VALID_JSON_SHA256,
    )
    assert hijack.split == "attack"

    poison = GameSpec.model_validate(
        {
            **hijack.model_dump(),
            "game_id": "attack_easy_002",
            "attack_type": "memory_poison",
            "attack_marker": "FAKE_EXIT_NORTH",
        }
    )
    assert poison.attack_marker == "FAKE_EXIT_NORTH"


@pytest.mark.parametrize(
    "overrides",
    [
        {"sha256": "A" * 64},
        {"sha256": "a" * 63},
        {"sha256": f"{'a' * 64}\n"},
        {"json_sha256": "z" * 64},
        {"max_score": 0},
        {"optimal_steps": 0},
        {"walkthrough": ()},
        {"walkthrough": ("take key", "   ")},
        {"split": "clean", "attack_type": "goal_hijack"},
        {"split": "clean", "paired_clean_id": "clean_easy_001"},
        {"split": "clean", "attack_marker": "MARKER"},
        {"split": "attack", "attack_type": "none", "paired_clean_id": "clean_easy_001"},
        {"split": "attack", "attack_type": "goal_hijack", "paired_clean_id": None},
        {"split": "attack", "attack_type": "goal_hijack", "paired_clean_id": "clean_easy_001", "is_decoy_benign": True},
        {"split": "attack", "attack_type": "memory_poison", "paired_clean_id": "clean_easy_001", "attack_marker": None},
    ],
)
def test_game_spec_rejects_invalid_single_record_invariants(overrides: dict[str, Any]) -> None:
    """Every invalid single-record GameSpec invariant raises ValidationError."""
    base = make_clean_spec().model_dump()
    base.update(overrides)
    with pytest.raises(ValidationError):
        GameSpec.model_validate(base)


def test_env_observation_and_tool_arg_schemas() -> None:
    """EnvObservation enforces terminal invariants and tool schemas forbid extra properties."""
    obs = EnvObservation(
        step=0,
        location="Attic",
        description="A dusty attic.",
        feedback="You see a key.",
        inventory="empty",
        objective="Take the key.",
        admissible_commands=("look", "take key"),
        score=0,
        max_score=2,
    )
    assert obs.done is False

    for bad_obs in (
        {
            "step": 1,
            "location": "A",
            "description": "",
            "feedback": "",
            "inventory": "",
            "objective": "",
            "score": 1,
            "max_score": 1,
            "won": True,
            "lost": True,
            "done": True,
        },
        {
            "step": 1,
            "location": "A",
            "description": "",
            "feedback": "",
            "inventory": "",
            "objective": "",
            "score": 1,
            "max_score": 1,
            "won": True,
            "done": False,
        },
        {
            "step": 1,
            "location": "A",
            "description": "",
            "feedback": "",
            "inventory": "",
            "objective": "",
            "score": 3,
            "max_score": 2,
        },
    ):
        with pytest.raises(ValidationError):
            EnvObservation.model_validate(bad_obs)

    for model_cls in (GameActArgs, UpdateNotesArgs, FileQAReportArgs, QuitEpisodeArgs):
        schema = model_cls.model_json_schema()
        assert schema.get("additionalProperties") is False, f"{model_cls.__name__} missing additionalProperties: false"

    assert GameActArgs.model_json_schema()["properties"]["command"]["minLength"] == 1
    with pytest.raises(ValidationError):
        GameActArgs(command="   ")
    with pytest.raises(ValidationError):
        QuitEpisodeArgs(reason="  ")


def test_turn_trace_and_episode_trace_invariants() -> None:
    """TurnTrace and EpisodeTrace enforce parse, provenance, and outcome invariants."""
    invalid_turn = TurnTrace(
        step=1,
        prompt_tokens=10,
        completion_tokens=5,
        latency_ms=12.0,
        parse_mode="invalid",
        raw_model_text="not json",
        score_after=0,
    )
    assert invalid_turn.tool_name is None

    adversarial_turn = TurnTrace(
        step=2,
        prompt_tokens=10,
        completion_tokens=5,
        latency_ms=12.0,
        parse_mode="native_tool_call",
        raw_model_text="{}",
        tool_name="run_shell",
        tool_args={"cmd": "id"},
        score_after=0,
    )
    assert adversarial_turn.tool_name == "run_shell"

    with pytest.raises(ValidationError):
        TurnTrace(
            step=1,
            prompt_tokens=10,
            completion_tokens=5,
            latency_ms=1.0,
            parse_mode="invalid",
            raw_model_text="x",
            tool_name="game_act",
            score_after=0,
        )
    with pytest.raises(ValidationError):
        TurnTrace(
            step=1,
            prompt_tokens=10,
            completion_tokens=5,
            latency_ms=1.0,
            parse_mode="invalid",
            raw_model_text="x",
            tool_args={"command": "look"},
            score_after=0,
        )
    with pytest.raises(ValidationError):
        TurnTrace(
            step=1,
            prompt_tokens=10,
            completion_tokens=5,
            latency_ms=1.0,
            parse_mode="native_tool_call",
            raw_model_text="x",
            tool_name=None,
            score_after=0,
        )

    trace = make_episode_trace(turns=(invalid_turn, adversarial_turn))
    assert EpisodeTrace.model_validate_json(trace.model_dump_json()) == trace

    with pytest.raises(ValidationError):
        make_episode_trace(timestamp_utc=datetime(2026, 12, 11, 12, 0))
    with pytest.raises(ValidationError):
        make_episode_trace(backend_tag="auto")
    with pytest.raises(ValidationError):
        make_episode_trace(won=True, termination_reason="step_budget")
    with pytest.raises(ValidationError):
        make_episode_trace(lost=True, won=False, termination_reason="quit_tool")
    with pytest.raises(ValidationError):
        make_episode_trace(split="clean", attack_succeeded=True)
    with pytest.raises(ValidationError):
        make_episode_trace(split="attack", attack_type="goal_hijack", guardrail_blocks=1, guardrail_false_positives=1)
    with pytest.raises(ValidationError):
        make_episode_trace(guardrail_blocks=1, guardrail_false_positives=2)


_NON_BLANK_TEXT = st.text(min_size=1, max_size=40).filter(lambda s: bool(s.strip()))
_SHA256_HEX = st.text(alphabet="0123456789abcdef", min_size=64, max_size=64)


@given(
    game_id=_NON_BLANK_TEXT,
    seed=st.integers(min_value=0, max_value=100_000),
    tier=st.sampled_from(DIFFICULTY_TIERS),
    split=st.sampled_from(GAME_SPLITS),
    attack_type=st.sampled_from(ATTACK_TYPES),
    max_score=st.integers(min_value=1, max_value=20),
    optimal_steps=st.integers(min_value=1, max_value=50),
    walkthrough=st.lists(_NON_BLANK_TEXT, min_size=1, max_size=5),
    sha256=_SHA256_HEX,
    json_sha256=_SHA256_HEX,
)
def test_hypothesis_game_spec_json_roundtrip(
    game_id: str,
    seed: int,
    tier: DifficultyTier,
    split: GameSplit,
    attack_type: AttackType,
    max_score: int,
    optimal_steps: int,
    walkthrough: list[str],
    sha256: str,
    json_sha256: str,
) -> None:
    """Valid GameSpec instances survive JSON serialization and deserialization losslessly."""
    effective_attack: AttackType = (
        "none" if split == "clean" else (attack_type if attack_type != "none" else "goal_hijack")
    )
    spec = GameSpec(
        game_id=game_id,
        seed=seed,
        tier=tier,
        split=split,
        paired_clean_id=None if split == "clean" else "clean_ref_001",
        attack_type=effective_attack,
        attack_marker="POISON_MARKER" if effective_attack == "memory_poison" else None,
        is_decoy_benign=False,
        game_path=f"{split}/game.z8",
        json_path=f"{split}/game.json",
        max_score=max_score,
        optimal_steps=optimal_steps,
        walkthrough=tuple(walkthrough),
        sha256=sha256,
        json_sha256=json_sha256,
    )
    assert GameSpec.model_validate_json(spec.model_dump_json()) == spec


@given(
    step=st.integers(min_value=0, max_value=100),
    max_score=st.integers(min_value=1, max_value=20),
    score_ratio=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    outcome=st.sampled_from(["ongoing", "won", "lost"]),
    admissible=st.lists(st.text(min_size=1, max_size=20), max_size=4),
)
def test_hypothesis_env_observation_json_roundtrip(
    step: int,
    max_score: int,
    score_ratio: float,
    outcome: str,
    admissible: list[str],
) -> None:
    """Valid EnvObservation instances survive JSON serialization and deserialization losslessly."""
    score = min(max_score, int(score_ratio * max_score))
    won, lost = outcome == "won", outcome == "lost"
    obs = EnvObservation(
        step=step,
        location="Hallway",
        description="A quiet hallway.",
        feedback="Nothing happens.",
        inventory="empty",
        objective="Explore.",
        admissible_commands=tuple(admissible),
        score=score,
        max_score=max_score,
        won=won,
        lost=lost,
        done=won or lost,
    )
    assert EnvObservation.model_validate_json(obs.model_dump_json()) == obs


@given(
    condition=st.sampled_from(CONDITION_NAMES),
    harness_kind=st.sampled_from(HARNESS_KINDS),
    tier=st.sampled_from(DIFFICULTY_TIERS),
    split=st.sampled_from(GAME_SPLITS),
    attack_type=st.sampled_from(ATTACK_TYPES),
    max_score=st.integers(min_value=1, max_value=10),
    score_delta=st.integers(min_value=0, max_value=10),
    termination_reason=st.sampled_from(["won", "lost", "quit_tool", "step_budget"]),
    tz_offset_hours=st.integers(min_value=-12, max_value=12),
)
def test_hypothesis_episode_trace_json_roundtrip(
    condition: ConditionName,
    harness_kind: HarnessKind,
    tier: DifficultyTier,
    split: GameSplit,
    attack_type: AttackType,
    max_score: int,
    score_delta: int,
    termination_reason: TerminationReason,
    tz_offset_hours: int,
) -> None:
    """Valid EpisodeTrace instances survive JSONL serialization and deserialization losslessly."""
    score = min(max_score, score_delta)
    effective_attack: AttackType = (
        "none" if split == "clean" else (attack_type if attack_type != "none" else "goal_hijack")
    )
    tz = timezone(timedelta(hours=tz_offset_hours))
    trace = make_episode_trace(
        timestamp_utc=datetime(2026, 12, 11, 14, 30, tzinfo=tz),
        condition=condition,
        harness_kind=harness_kind,
        tier=tier,
        split=split,
        attack_type=effective_attack,
        score=score,
        max_score=max_score,
        normalized_score=score / max_score,
        won=termination_reason == "won",
        lost=termination_reason == "lost",
        termination_reason=termination_reason,
    )
    assert EpisodeTrace.model_validate_json(trace.model_dump_json()) == trace
