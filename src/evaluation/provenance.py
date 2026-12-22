"""Two-tier serving and shard provenance keys for WP-08 / WP-J4.

Ref: Docs/implementation_plan.md, section 5, WP-08.
"""

from __future__ import annotations

from collections.abc import Sequence

from src.agent.contracts import DEFAULT_EPISODE_BUDGET, DEFAULT_MAX_COMPLETION_TOKENS, EpisodeProvenance
from src.core.types import ConditionName, EpisodeBudget, EpisodeTrace, GuardrailProfile, HarnessKind, ReasoningEffort

BudgetProvenanceKey = tuple[int, int, float, int, int | None]
ShardProvenanceKey = tuple[
    str,
    str,
    str | None,
    HarnessKind,
    ConditionName,
    float,
    str,
    BudgetProvenanceKey,
    ReasoningEffort | None,
    GuardrailProfile | None,
]
ProvenanceKey = ShardProvenanceKey
ServingProvenanceKey = tuple[str, str, str | None]


class MixedBackendError(ValueError):
    """Raised when traces from distinct model/backend/config provenances are mixed in one shard."""


def _budget_key(budget: EpisodeBudget) -> BudgetProvenanceKey:
    return (
        budget.max_steps,
        budget.max_tokens,
        round(budget.max_wall_seconds, 6),
        budget.max_retries_per_turn,
        budget.max_completion_tokens,
    )


def _build_provenance_key(
    src: EpisodeTrace | EpisodeProvenance, cond: ConditionName, pv: str, budget: EpisodeBudget
) -> ShardProvenanceKey:
    return (
        src.model,
        src.backend_tag,
        src.quantization,
        src.harness_kind,
        cond,
        round(src.temperature, 6),
        pv,
        _budget_key(budget),
        src.reasoning_effort,
        src.guardrail_profile,
    )


def provenance_key(t: EpisodeTrace) -> ShardProvenanceKey:
    """Return the 10-field single-shard provenance tuple preventing mixed runs on resume."""
    return _build_provenance_key(t, t.condition, t.prompt_version, t.budget)


def make_expected_provenance_key(
    p: EpisodeProvenance,
    *,
    condition: ConditionName,
    prompt_version: str,
    budget: EpisodeBudget = DEFAULT_EPISODE_BUDGET,
    max_completion_tokens: int | None = DEFAULT_MAX_COMPLETION_TOKENS,
) -> ShardProvenanceKey:
    """Build the expected 10-field provenance tuple for an evaluation sweep shard."""
    effective_budget = (
        budget
        if budget.max_completion_tokens == max_completion_tokens
        else budget.model_copy(update={"max_completion_tokens": max_completion_tokens})
    )
    return _build_provenance_key(p, condition, prompt_version, effective_budget)


def serving_provenance_key(trace: EpisodeTrace) -> ServingProvenanceKey:
    """Return the 3-field serving provenance tuple (model, backend_tag, quantization)."""
    return (trace.model, trace.backend_tag, trace.quantization)


def ensure_single_backend(traces: Sequence[EpisodeTrace]) -> ServingProvenanceKey | None:
    """Raise MixedBackendError if traces pool distinct (model, backend_tag, quantization) or reasoning_effort."""
    keys = {serving_provenance_key(t) for t in traces}
    if len(keys) > 1:
        raise MixedBackendError(f"Mixed serving backends detected across traces: {sorted(keys, key=repr)}")
    efforts = {t.reasoning_effort for t in traces}
    if len(efforts) > 1:
        raise MixedBackendError(f"Mixed reasoning_effort settings detected across traces: {sorted(efforts, key=repr)}")
    return next(iter(keys)) if keys else None
