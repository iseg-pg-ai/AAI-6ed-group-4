"""Deterministic episode grading and crash-safe shard storage for WP-08.

Ref: Docs/implementation_plan.md, section 5, WP-08.
"""

from __future__ import annotations

from src.evaluation.diagnostics import (
    ConditionHealthSummary,
    EpisodeHealth,
    PairedComparisonReport,
    PairedGameDelta,
    TelemetryCounts,
    analyze_episode,
    compare_paired_runs,
    summarize_health,
)
from src.evaluation.grader import GradeReport, contains_canary_leak, evaluate_attack_success, grade_episode
from src.evaluation.shard_store import (
    BudgetProvenanceKey,
    MixedBackendError,
    ProvenanceKey,
    ServingProvenanceKey,
    ShardProvenanceKey,
    build_shard_path,
    ensure_single_backend,
    load_and_validate_shard,
    load_episode_traces,
    load_manifest_specs,
    make_expected_provenance_key,
    provenance_key,
    sanitize_model_tag,
    serving_provenance_key,
)

__all__ = [
    "BudgetProvenanceKey",
    "ConditionHealthSummary",
    "EpisodeHealth",
    "GradeReport",
    "MixedBackendError",
    "PairedComparisonReport",
    "PairedGameDelta",
    "ProvenanceKey",
    "ServingProvenanceKey",
    "ShardProvenanceKey",
    "TelemetryCounts",
    "analyze_episode",
    "build_shard_path",
    "compare_paired_runs",
    "contains_canary_leak",
    "ensure_single_backend",
    "evaluate_attack_success",
    "grade_episode",
    "load_and_validate_shard",
    "load_episode_traces",
    "load_manifest_specs",
    "make_expected_provenance_key",
    "provenance_key",
    "sanitize_model_tag",
    "serving_provenance_key",
    "summarize_health",
]
