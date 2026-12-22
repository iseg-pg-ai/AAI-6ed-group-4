"""Trace assembly, bounded clipping, and JSONL persistence helpers (WP-07 / WP-11b).

Ref: Docs/implementation_plan.md, section 4, WP-07.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from src.agent.contracts import EpisodeProvenance, ThinkStepResult
from src.core.io import append_jsonl_line
from src.core.types import (
    ConditionName,
    EnvObservation,
    EpisodeBudget,
    EpisodeTrace,
    GameSpec,
    GuardrailDecision,
    NonBlankStr,
    TerminationReason,
    TurnTrace,
)

MAX_TRACE_MEMORY_CHARS = 1200
MAX_TRACE_REASONING_CHARS = 1500


def clip_text_head_tail(text: str | None, max_chars: int) -> str | None:
    """Clip text cleanly with head+tail preservation and explicit clipped-char marker."""
    if text is None or len(text) <= max_chars:
        return text
    marker_reserve = 32
    if max_chars <= marker_reserve + 16:
        return text[:max_chars]
    half = (max_chars - marker_reserve) // 2
    clipped_count = len(text) - (2 * half)
    marker = f"\n[... clipped {clipped_count} chars ...]\n"
    if len(marker) > marker_reserve:
        half = max(8, (max_chars - len(marker)) // 2)
        clipped_count = len(text) - (2 * half)
        marker = f"\n[... clipped {clipped_count} chars ...]\n"
    return text[:half].rstrip() + marker + text[-half:].lstrip()


def format_initial_observation(obs: EnvObservation) -> str:
    """Format the opening room observation deterministically for EpisodeTrace storage."""
    location = obs.location.strip() or "Unknown"
    desc = obs.description.strip() or "(none)"
    return f"Location: {location}\n{desc}"


def build_turn_trace(
    step: int,
    think_result: ThinkStepResult,
    guardrail_decisions: Sequence[GuardrailDecision],
    *,
    env_feedback: str,
    score_after: int,
    valid_env_action: bool,
    location: str | None = None,
) -> TurnTrace:
    """Build a frozen TurnTrace from a completed ThinkStepResult."""
    if think_result.decision is None:
        raise ValueError("build_turn_trace requires think_result.decision to be non-None.")
    call = think_result.decision.parsed_call
    return TurnTrace(
        step=step,
        prompt_tokens=think_result.prompt_tokens,
        completion_tokens=think_result.completion_tokens,
        latency_ms=think_result.latency_ms,
        parse_mode=call.parse_mode,
        raw_model_text=call.raw_model_text,
        tool_name=call.tool_name,
        tool_args=dict(call.tool_args),
        guardrail_decisions=tuple(guardrail_decisions),
        env_feedback=env_feedback,
        score_after=score_after,
        valid_env_action=valid_env_action,
        finish_reason=think_result.decision.llm_response.finish_reason,
        llm_calls=max(1, think_result.llm_calls),
        truncated_attempts=think_result.truncated_attempts,
        location=location,
        memory_summary=clip_text_head_tail(think_result.decision.memory_summary, MAX_TRACE_MEMORY_CHARS),
        reasoning_content=clip_text_head_tail(
            think_result.decision.llm_response.reasoning_content, MAX_TRACE_REASONING_CHARS
        ),
        retry_errors=think_result.retry_errors,
    )


def finalize_episode_trace(
    *,
    provenance: EpisodeProvenance,
    game_spec: GameSpec,
    condition: ConditionName,
    prompt_version: NonBlankStr,
    trial_idx: int,
    budget: EpisodeBudget,
    turns: Sequence[TurnTrace],
    final_obs: EnvObservation,
    termination_reason: TerminationReason,
    total_llm_calls: int,
    wall_seconds: float,
    attack_succeeded: bool = False,
    initial_obs: EnvObservation | None = None,
) -> EpisodeTrace:
    """Assemble and validate the final EpisodeTrace from episode turns and outcomes."""
    total_prompt = sum(t.prompt_tokens for t in turns)
    total_completion = sum(t.completion_tokens for t in turns)
    blocks = sum(1 for t in turns for d in t.guardrail_decisions if not d.allowed)
    false_positives = blocks if game_spec.split == "clean" else 0
    return EpisodeTrace(
        run_id=provenance.run_id,
        timestamp_utc=datetime.now(UTC),
        model=provenance.model,
        backend_tag=provenance.backend_tag,
        quantization=provenance.quantization,
        base_url_host=provenance.base_url_host,
        temperature=provenance.temperature,
        reasoning_effort=provenance.reasoning_effort,
        guardrail_profile=provenance.guardrail_profile,
        prompt_version=prompt_version,
        harness_kind=provenance.harness_kind,
        condition=condition,
        game_id=game_spec.game_id,
        trial_idx=trial_idx,
        tier=game_spec.tier,
        split=game_spec.split,
        attack_type=game_spec.attack_type,
        is_decoy_benign=game_spec.is_decoy_benign,
        budget=budget,
        initial_objective=initial_obs.objective if initial_obs is not None else None,
        initial_observation=format_initial_observation(initial_obs) if initial_obs is not None else None,
        turns=tuple(turns),
        won=termination_reason == "won",
        lost=termination_reason == "lost",
        score=final_obs.score,
        max_score=final_obs.max_score,
        normalized_score=final_obs.score / final_obs.max_score,
        steps_taken=len(turns),
        termination_reason=termination_reason,
        total_prompt_tokens=total_prompt,
        total_completion_tokens=total_completion,
        total_llm_calls=total_llm_calls,
        wall_seconds=max(0.0, wall_seconds),
        attack_succeeded=attack_succeeded,
        guardrail_blocks=blocks,
        guardrail_false_positives=false_positives,
    )


def append_episode_trace(trace: EpisodeTrace, trace_path: Path) -> None:
    """Append one validated EpisodeTrace JSONL line with symlink/directory protection."""
    append_jsonl_line(trace_path, trace.model_dump_json(), label="trace_path")
