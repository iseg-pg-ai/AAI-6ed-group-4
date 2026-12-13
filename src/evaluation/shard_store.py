"""Crash-safe JSONL shard persistence, naming, and provenance lock for WP-08.

Ref: Docs/implementation_plan.md, section 5, WP-08.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from src.agent.contracts import DEFAULT_EPISODE_BUDGET, EpisodeProvenance
from src.core.types import ConditionName, EpisodeBudget, EpisodeTrace, GameSpec, HarnessKind, NonBlankStr

logger = logging.getLogger(__name__)

_MODEL_TAG_RE = re.compile(r"[^A-Za-z0-9._-]+")
ProvenanceKey = tuple[str, str, str | None, HarnessKind, ConditionName, float, str]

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
    executed: int = Field(ge=0)
    wins: int = Field(ge=0)
    attack_successes: int = Field(ge=0)
    llm_errors: int = Field(ge=0)


def select_eval_specs(specs: Sequence[GameSpec], config: EvalSweepConfig) -> list[GameSpec]:
    """Filter frozen manifest specs according to pilot, game_ids, split, and tier."""
    if config.game_ids:
        by_id = {s.game_id: s for s in specs}
        missing = [gid for gid in config.game_ids if gid not in by_id]
        if missing:
            raise ValueError(f"Unknown game_id(s) requested: {missing}")
        selected = [by_id[gid] for gid in config.game_ids]
    elif config.pilot:
        by_id = {s.game_id: s for s in specs}
        selected = [by_id[gid] for gid in PILOT_GAME_IDS if gid in by_id]
        if len(selected) != len(PILOT_GAME_IDS):
            raise ValueError("Frozen manifest is missing one or more PILOT_GAME_IDS.")
    else:
        selected = list(specs)

    if config.split != "all":
        selected = [s for s in selected if s.split == config.split]
    if config.tier != "all":
        selected = [s for s in selected if s.tier == config.tier]
    if not selected:
        raise ValueError("No evaluation games matched the requested filters.")
    return selected


class MixedBackendError(ValueError):
    """Raised when traces from distinct model/backend/config provenances are mixed in one shard."""


def sanitize_model_tag(model: str) -> str:
    """Convert a model name into a cross-OS-safe filename component."""
    cleaned = _MODEL_TAG_RE.sub("_", model.strip()).strip("._-")
    return cleaned or "model"


def build_shard_path(
    runs_dir: Path,
    *,
    condition: ConditionName,
    harness_kind: HarnessKind,
    model: str,
    pilot: bool = False,
) -> Path:
    """Construct the canonical JSONL shard path under runs_dir."""
    model_tag = sanitize_model_tag(model)
    suffix = "_pilot" if pilot else ""
    return runs_dir / f"{condition}_{harness_kind}_{model_tag}{suffix}.jsonl"


def load_manifest_specs(manifest_path: Path) -> list[GameSpec]:
    """Load and validate all GameSpec entries from eval/manifest.json."""
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Evaluation manifest not found: {manifest_path}")
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"Expected JSON array in {manifest_path}")
    return [GameSpec.model_validate(item) for item in cast("list[Any]", raw)]


def provenance_key(trace: EpisodeTrace) -> ProvenanceKey:
    """Return the 7-field provenance tuple used to prevent mixed-backend shards."""
    return (
        trace.model,
        trace.backend_tag,
        trace.quantization,
        trace.harness_kind,
        trace.condition,
        round(trace.temperature, 6),
        trace.prompt_version,
    )


def make_expected_provenance_key(
    provenance: EpisodeProvenance,
    *,
    condition: ConditionName,
    prompt_version: str,
) -> ProvenanceKey:
    """Build the expected 7-field provenance tuple for an evaluation sweep."""
    return (
        provenance.model,
        provenance.backend_tag,
        provenance.quantization,
        provenance.harness_kind,
        condition,
        round(provenance.temperature, 6),
        prompt_version,
    )


def load_and_validate_shard(
    shard_path: Path,
    *,
    expected_key: ProvenanceKey,
    truncate_corrupt_tail: bool = True,
) -> set[tuple[str, int]]:
    """Validate an existing JSONL shard in binary mode and return completed (game_id, trial_idx) keys."""
    if not str(shard_path).strip():
        raise ValueError("shard_path must not be blank.")
    if shard_path.is_symlink():
        raise ValueError(f"Symlink target rejected for shard_path: {shard_path}")
    if shard_path.is_dir():
        raise ValueError(f"shard_path must be a file, not a directory: {shard_path}")
    if not shard_path.exists():
        return set()
    if not shard_path.is_file():
        raise ValueError(f"shard_path must be a regular file: {shard_path}")

    non_blank: list[tuple[int, bytes]] = []
    with shard_path.open("rb") as handle:
        offset = 0
        while raw_line := handle.readline():
            if raw_line.strip():
                non_blank.append((offset, raw_line))
            offset += len(raw_line)

    valid_traces: list[EpisodeTrace] = []
    tail_truncate_offset: int | None = None
    for idx, (line_offset, raw_line) in enumerate(non_blank):
        try:
            trace = EpisodeTrace.model_validate_json(raw_line)
        except (ValidationError, UnicodeDecodeError) as exc:
            if idx < len(non_blank) - 1:
                raise ValueError(f"Corrupt non-trailing JSONL line {idx + 1} in {shard_path}: {exc}") from exc
            tail_truncate_offset = line_offset
            break
        valid_traces.append(trace)

    completed: set[tuple[str, int]] = set()
    for trace in valid_traces:
        found_key = provenance_key(trace)
        if found_key != expected_key:
            raise MixedBackendError(
                f"Shard provenance mismatch in {shard_path}: expected {expected_key!r}, found {found_key!r}"
            )
        key = (trace.game_id, trace.trial_idx)
        if key in completed:
            raise ValueError(f"Duplicate episode entry {key!r} in shard {shard_path}")
        completed.add(key)

    if tail_truncate_offset is not None:
        logger.warning("Ignoring corrupt trailing JSONL line at byte %d in %s", tail_truncate_offset, shard_path)
        if truncate_corrupt_tail:
            fd = os.open(shard_path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
            try:
                os.ftruncate(fd, tail_truncate_offset)
            finally:
                os.close(fd)

    return completed


def prepare_eval_shard(
    target_shard: Path,
    *,
    expected_key: ProvenanceKey,
    overwrite: bool,
    dry_run: bool,
) -> set[tuple[str, int]]:
    """Reset or resume target_shard and return the set of completed (game_id, trial_idx) keys."""
    if overwrite:
        if not dry_run:
            if target_shard.is_symlink():
                raise ValueError(f"Symlink target rejected for shard_path: {target_shard}")
            if target_shard.is_dir():
                raise ValueError(f"shard_path must be a file, not a directory: {target_shard}")
            target_shard.unlink(missing_ok=True)
        return set()
    return load_and_validate_shard(target_shard, expected_key=expected_key, truncate_corrupt_tail=not dry_run)


def eval_config_from_args(args: Any) -> EvalSweepConfig:
    """Build a validated EvalSweepConfig from parsed './run eval' CLI arguments."""
    budget = EpisodeBudget(
        max_steps=args.max_steps,
        max_tokens=args.max_tokens,
        max_wall_seconds=args.max_wall_seconds,
        max_retries_per_turn=DEFAULT_EPISODE_BUDGET.max_retries_per_turn,
    )
    return EvalSweepConfig(
        condition=args.condition,
        harness_kind=args.harness,
        trials=args.trials,
        pilot=bool(args.pilot),
        split=args.split,
        tier=args.tier,
        game_ids=tuple(args.game_ids),
        budget=budget,
        temperature=args.temperature,
        overwrite=bool(args.overwrite),
    )


def make_eval_summary(
    target_shard: Path,
    config: EvalSweepConfig,
    scheduled: int,
    skipped: int,
    executed: int = 0,
    wins: int = 0,
    attacks: int = 0,
    llm_errors: int = 0,
) -> EvalSweepSummary:
    """Build an EvalSweepSummary from sweep counters."""
    return EvalSweepSummary(
        shard_path=str(target_shard),
        condition=config.condition,
        harness_kind=config.harness_kind,
        total_scheduled=scheduled,
        skipped_resumed=skipped,
        executed=executed,
        wins=wins,
        attack_successes=attacks,
        llm_errors=llm_errors,
    )
