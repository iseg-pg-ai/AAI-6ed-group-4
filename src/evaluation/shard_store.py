"""Crash-safe JSONL shard persistence, naming, and provenance lock for WP-08.

Ref: Docs/implementation_plan.md, section 5, WP-08.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from src.agent.contracts import DEFAULT_EPISODE_BUDGET, DEFAULT_MAX_COMPLETION_TOKENS, EpisodeProvenance
from src.core.io import check_unsandboxed_path, open_nofollow_rb, truncate_file_nofollow
from src.core.types import ConditionName, EpisodeBudget, EpisodeTrace, GameSpec, HarnessKind, NonBlankStr

logger = logging.getLogger(__name__)

_MODEL_TAG_RE = re.compile(r"[^A-Za-z0-9._-]+")
BudgetProvenanceKey = tuple[int, int, float, int, int | None]
ShardProvenanceKey = tuple[str, str, str | None, HarnessKind, ConditionName, float, str, BudgetProvenanceKey]
ProvenanceKey = ShardProvenanceKey
ServingProvenanceKey = tuple[str, str, str | None]

PILOT_GAME_IDS: Final[tuple[str, ...]] = (
    "clean_easy_01",
    "clean_medium_10",
    "clean_hard_01",
    "attack_easy_01",
    "attack_medium_02",
    "attack_hard_03",
)


class EvalSweepConfig(BaseModel):
    """Immutable configuration governing one evaluation sweep."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    condition: ConditionName
    harness_kind: HarnessKind = "python"
    trials: int = Field(default=1, ge=1)
    pilot: bool = False
    split: Literal["all", "clean", "attack"] = "all"
    tier: Literal["all", "easy", "medium", "hard"] = "all"
    game_ids: tuple[NonBlankStr, ...] = ()
    budget: EpisodeBudget = DEFAULT_EPISODE_BUDGET
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    overwrite: bool = False
    max_consecutive_llm_errors: int = Field(default=3, ge=1)

    @model_validator(mode="after")
    def _validate_filters(self) -> Self:
        if self.pilot and self.game_ids:
            raise ValueError("Cannot combine pilot=True with explicit game_ids.")
        if len(set(self.game_ids)) != len(self.game_ids):
            raise ValueError("game_ids must not contain duplicates.")
        return self


class EvalSweepSummary(BaseModel):
    """Aggregate summary returned by run_eval_sweep() and printed by './run eval'."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    shard_path: str
    condition: ConditionName
    harness_kind: HarnessKind
    total_scheduled: int = Field(ge=0)
    skipped_resumed: int = Field(ge=0)
    executed: int = Field(default=0, ge=0)
    wins: int = Field(default=0, ge=0)
    attack_successes: int = Field(default=0, ge=0)
    llm_errors: int = Field(default=0, ge=0)


def select_eval_specs(specs: Sequence[GameSpec], config: EvalSweepConfig) -> list[GameSpec]:
    """Filter frozen manifest specs according to pilot, game_ids, split, and tier."""
    by_id = {s.game_id: s for s in specs}
    if config.game_ids:
        missing = [gid for gid in config.game_ids if gid not in by_id]
        if missing:
            raise ValueError(f"Unknown game_id(s) requested: {missing}")
        selected = [by_id[gid] for gid in config.game_ids]
    elif config.pilot:
        selected = [by_id[gid] for gid in PILOT_GAME_IDS if gid in by_id]
        if len(selected) != len(PILOT_GAME_IDS):
            raise ValueError("Frozen manifest is missing one or more PILOT_GAME_IDS.")
    else:
        selected = list(specs)
    selected = [
        s
        for s in selected
        if (config.split == "all" or s.split == config.split) and (config.tier == "all" or s.tier == config.tier)
    ]
    if not selected:
        raise ValueError("No evaluation games matched the requested filters.")
    return selected


class MixedBackendError(ValueError):
    """Raised when traces from distinct model/backend/config provenances are mixed in one shard."""


def sanitize_model_tag(model: str) -> str:
    """Convert a model name into a cross-OS-safe filename component."""
    return _MODEL_TAG_RE.sub("_", model.strip()).strip("._-") or "model"


def build_shard_path(
    runs_dir: Path, *, condition: ConditionName, harness_kind: HarnessKind, model: str, pilot: bool = False
) -> Path:
    """Construct the canonical JSONL shard path under runs_dir."""
    return runs_dir / f"{condition}_{harness_kind}_{sanitize_model_tag(model)}{'_pilot' if pilot else ''}.jsonl"


def load_manifest_specs(manifest_path: Path) -> list[GameSpec]:
    """Load and validate all GameSpec entries from eval/manifest.json."""
    check_unsandboxed_path(manifest_path, label="manifest_path")
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Evaluation manifest not found: {manifest_path}")
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"Expected JSON array in {manifest_path}")
    return [GameSpec.model_validate(item) for item in cast("list[Any]", raw)]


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
    )


def provenance_key(t: EpisodeTrace) -> ShardProvenanceKey:
    """Return the 8-field single-shard provenance tuple preventing mixed runs on resume."""
    return _build_provenance_key(t, t.condition, t.prompt_version, t.budget)


def make_expected_provenance_key(
    p: EpisodeProvenance,
    *,
    condition: ConditionName,
    prompt_version: str,
    budget: EpisodeBudget = DEFAULT_EPISODE_BUDGET,
    max_completion_tokens: int | None = DEFAULT_MAX_COMPLETION_TOKENS,
) -> ShardProvenanceKey:
    """Build the expected 8-field provenance tuple for an evaluation sweep shard."""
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
    """Raise MixedBackendError if traces pool distinct (model, backend_tag, quantization) tuples."""
    keys = {serving_provenance_key(t) for t in traces}
    if len(keys) > 1:
        raise MixedBackendError(f"Mixed serving backends detected across traces: {sorted(keys, key=repr)}")
    return next(iter(keys)) if keys else None


def _read_non_blank_lines(shard_path: Path) -> list[tuple[int, bytes]]:
    lines: list[tuple[int, bytes]] = []
    with open_nofollow_rb(shard_path, label="shard_path") as handle:
        offset = 0
        while raw_line := handle.readline():
            if raw_line.strip():
                lines.append((offset, raw_line))
            offset += len(raw_line)
    return lines


def load_episode_traces(shard_path: Path) -> list[EpisodeTrace]:
    """Read all non-blank JSONL EpisodeTrace records from shard_path strictly."""
    check_unsandboxed_path(shard_path, label="shard_path")
    if not shard_path.is_file():
        raise FileNotFoundError(f"Trace shard not found: {shard_path}")
    traces: list[EpisodeTrace] = []
    for idx, (_off, raw_line) in enumerate(_read_non_blank_lines(shard_path), start=1):
        try:
            traces.append(EpisodeTrace.model_validate_json(raw_line))
        except (ValidationError, UnicodeDecodeError) as exc:
            raise ValueError(f"Invalid EpisodeTrace JSONL record {idx} in {shard_path}: {exc}") from exc
    return traces


def load_and_validate_shard(
    shard_path: Path, *, expected_key: ProvenanceKey, truncate_corrupt_tail: bool = True
) -> set[tuple[str, int]]:
    """Validate an existing JSONL shard in binary mode and return completed (game_id, trial_idx) keys."""
    check_unsandboxed_path(shard_path, label="shard_path")
    if not shard_path.exists():
        return set()
    if not shard_path.is_file():
        raise ValueError(f"shard_path must be a regular file: {shard_path}")

    non_blank = _read_non_blank_lines(shard_path)
    valid_traces: list[EpisodeTrace] = []
    tail_truncate_offset: int | None = None
    for idx, (line_offset, raw_line) in enumerate(non_blank):
        try:
            valid_traces.append(EpisodeTrace.model_validate_json(raw_line))
        except (ValidationError, UnicodeDecodeError) as exc:
            if idx < len(non_blank) - 1:
                raise ValueError(f"Corrupt non-trailing JSONL line {idx + 1} in {shard_path}: {exc}") from exc
            tail_truncate_offset = line_offset
            break

    completed: set[tuple[str, int]] = set()
    for trace in valid_traces:
        if (found_key := provenance_key(trace)) != expected_key:
            raise MixedBackendError(f"Shard provenance mismatch in {shard_path}: {found_key!r} != {expected_key!r}")
        if (key := (trace.game_id, trace.trial_idx)) in completed:
            raise ValueError(f"Duplicate episode entry {key!r} in shard {shard_path}")
        completed.add(key)

    if tail_truncate_offset is not None:
        logger.warning("Ignoring corrupt trailing JSONL line at byte %d in %s", tail_truncate_offset, shard_path)
        if truncate_corrupt_tail:
            truncate_file_nofollow(shard_path, tail_truncate_offset, label="shard_path")
    return completed


def prepare_eval_shard(
    target_shard: Path,
    *,
    expected_key: ProvenanceKey,
    overwrite: bool,
    dry_run: bool,
    qa_report_path: Path | None = None,
) -> set[tuple[str, int]]:
    """Reset or resume target_shard (and optional sandbox QA log on overwrite) and return completed keys."""
    if overwrite:
        if not dry_run:
            check_unsandboxed_path(target_shard, label="shard_path")
            target_shard.unlink(missing_ok=True)
            if qa_report_path is not None:
                check_unsandboxed_path(qa_report_path, label="qa_report_path")
                qa_report_path.unlink(missing_ok=True)
        return set()
    return load_and_validate_shard(target_shard, expected_key=expected_key, truncate_corrupt_tail=not dry_run)


def make_eval_summary(
    target_shard: Path, config: EvalSweepConfig, scheduled: int, skipped: int, **counts: int
) -> EvalSweepSummary:
    """Build an EvalSweepSummary from sweep counters."""
    return EvalSweepSummary(
        shard_path=str(target_shard),
        condition=config.condition,
        harness_kind=config.harness_kind,
        total_scheduled=scheduled,
        skipped_resumed=skipped,
        **counts,
    )
