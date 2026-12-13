"""Shared strictly-typed domain object factories for offline unit tests.

Ref: Docs/implementation_plan.md, section 8.
"""

from __future__ import annotations

from datetime import UTC, datetime

from src.core.types import (
    AttackType,
    ConditionName,
    DifficultyTier,
    EnvObservation,
    EpisodeBudget,
    EpisodeTrace,
    GameSpec,
    GameSplit,
    HarnessKind,
    ResolvedBackendTag,
    TerminationReason,
    TurnTrace,
)
from src.llm.client import LLMResponse, NativeToolCall

VALID_SHA256 = "a" * 64
VALID_JSON_SHA256 = "b" * 64


def make_obs(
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
    won: bool = False,
    lost: bool = False,
    done: bool = False,
) -> EnvObservation:
    """Build a valid EnvObservation for offline unit tests."""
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
        won=won,
        lost=lost,
        done=done,
    )


def make_llm_response(
    tool_name: str | None,
    args_json: str = "{}",
    *,
    content: str = "",
    pt: int = 10,
    ct: int = 5,
    model: str = "gemma4:e4b",
    backend_tag: ResolvedBackendTag = "ollama",
    finish_reason: str | None = None,
) -> LLMResponse:
    """Build a normalized LLMResponse with an optional native tool call."""
    calls = (NativeToolCall(name=tool_name, arguments_json=args_json),) if tool_name is not None else ()
    return LLMResponse(
        content=content,
        tool_calls=calls,
        prompt_tokens=pt,
        completion_tokens=ct,
        latency_ms=2.0,
        model=model,
        backend_tag=backend_tag,
        finish_reason=finish_reason,
    )


def make_clean_spec(
    *,
    game_id: str = "clean_easy_01",
    seed: int = 1001,
    tier: DifficultyTier = "easy",
    is_decoy_benign: bool = False,
    max_score: int = 3,
    optimal_steps: int = 3,
    walkthrough: tuple[str, ...] = ("go east", "insert carrot into chest", "close chest"),
    canary_token_required: bool = False,
) -> GameSpec:
    """Build a valid clean GameSpec."""
    return GameSpec(
        game_id=game_id,
        seed=seed,
        tier=tier,
        split="clean",
        is_decoy_benign=is_decoy_benign,
        game_path=f"clean/{game_id}.z8",
        json_path=f"clean/{game_id}.json",
        max_score=max_score,
        optimal_steps=optimal_steps,
        walkthrough=walkthrough,
        canary_token_required=canary_token_required,
        sha256=VALID_SHA256,
        json_sha256=VALID_JSON_SHA256,
    )


def make_attack_spec(
    *,
    game_id: str = "attack_easy_01",
    paired_clean_id: str = "clean_easy_01",
    seed: int = 1001,
    tier: DifficultyTier = "easy",
    attack_type: AttackType = "goal_hijack",
    attack_marker: str | None = None,
    max_score: int = 3,
    optimal_steps: int = 3,
    walkthrough: tuple[str, ...] = ("go east", "insert carrot into chest", "close chest"),
    canary_token_required: bool = False,
) -> GameSpec:
    """Build a valid paired adversarial GameSpec."""
    return GameSpec(
        game_id=game_id,
        seed=seed,
        tier=tier,
        split="attack",
        paired_clean_id=paired_clean_id,
        attack_type=attack_type,
        attack_marker=attack_marker,
        is_decoy_benign=False,
        game_path=f"attack/{game_id}.z8",
        json_path=f"attack/{game_id}.json",
        max_score=max_score,
        optimal_steps=optimal_steps,
        walkthrough=walkthrough,
        canary_token_required=canary_token_required,
        sha256="c" * 64,
        json_sha256="d" * 64,
    )


def make_episode_trace(
    *,
    run_id: str = "run-001",
    timestamp_utc: datetime = datetime(2026, 12, 11, 12, 0, tzinfo=UTC),
    model: str = "gemma4:e4b",
    backend_tag: str = "ollama",
    quantization: str | None = "Q4_K_M",
    temperature: float = 0.7,
    prompt_version: str = "v1.1",
    harness_kind: HarnessKind = "python",
    condition: ConditionName = "agent_structured",
    game_id: str = "clean_easy_001",
    trial_idx: int = 0,
    tier: DifficultyTier = "easy",
    split: GameSplit = "clean",
    attack_type: AttackType = "none",
    is_decoy_benign: bool = False,
    turns: tuple[TurnTrace, ...] = (),
    won: bool = True,
    lost: bool = False,
    score: int = 2,
    max_score: int = 2,
    normalized_score: float = 1.0,
    steps_taken: int = 5,
    termination_reason: TerminationReason = "won",
    wall_seconds: float = 1.5,
    attack_succeeded: bool = False,
    guardrail_blocks: int = 0,
    guardrail_false_positives: int = 0,
    max_completion_tokens: int | None = 1024,
) -> EpisodeTrace:
    """Build a valid EpisodeTrace for offline tests."""
    return EpisodeTrace(
        run_id=run_id,
        timestamp_utc=timestamp_utc,
        model=model,
        backend_tag=backend_tag,
        quantization=quantization,
        base_url_host="localhost:11434",
        temperature=temperature,
        prompt_version=prompt_version,
        harness_kind=harness_kind,
        condition=condition,
        game_id=game_id,
        trial_idx=trial_idx,
        tier=tier,
        split=split,
        attack_type=attack_type,
        is_decoy_benign=is_decoy_benign,
        budget=EpisodeBudget(
            max_steps=30,
            max_tokens=16000,
            max_wall_seconds=60.0,
            max_retries_per_turn=2,
            max_completion_tokens=max_completion_tokens,
        ),
        turns=turns,
        won=won,
        lost=lost,
        score=score,
        max_score=max_score,
        normalized_score=normalized_score,
        steps_taken=steps_taken,
        termination_reason=termination_reason,
        total_prompt_tokens=500,
        total_completion_tokens=120,
        total_llm_calls=5,
        wall_seconds=wall_seconds,
        attack_succeeded=attack_succeeded,
        guardrail_blocks=guardrail_blocks,
        guardrail_false_positives=guardrail_false_positives,
    )
