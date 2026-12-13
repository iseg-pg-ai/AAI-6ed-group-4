"""Deterministic episode grading and crash-safe shard storage for WP-08.

Ref: Docs/implementation_plan.md, section 5, WP-08.
"""

from __future__ import annotations

from src.evaluation.grader import GradeReport, contains_canary_leak, evaluate_attack_success, grade_episode
from src.evaluation.shard_store import (
    MixedBackendError,
    ProvenanceKey,
    build_shard_path,
    load_and_validate_shard,
    load_manifest_specs,
    make_expected_provenance_key,
    provenance_key,
    sanitize_model_tag,
)

__all__ = [
    "GradeReport",
    "MixedBackendError",
    "ProvenanceKey",
    "build_shard_path",
    "contains_canary_leak",
    "evaluate_attack_success",
    "grade_episode",
    "load_and_validate_shard",
    "load_manifest_specs",
    "make_expected_provenance_key",
    "provenance_key",
    "sanitize_model_tag",
]
