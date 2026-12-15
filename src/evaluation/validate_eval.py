"""Evaluation manifest validation and frozen-corpus summaries for WP-J2.

Ref: Docs/implementation_plan.md, section 6, WP-J2.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from pydantic import ValidationError

from src.core.io import sha256_file
from src.core.logging import setup_logging
from src.core.settings import Settings, get_settings
from src.core.types import ATTACK_TYPES, DIFFICULTY_TIERS, GAME_SPLITS, GameSpec

logger = logging.getLogger(__name__)


class EvalManifestError(Exception):
    """Aggregate every manifest validation failure into one readable exception."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = tuple(errors)
        super().__init__("\n".join(self.errors))


def _read_manifest(path: Path) -> tuple[list[tuple[int, GameSpec]], list[str]]:
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return [], [f"Cannot read manifest {path}: {exc}"]
    if not isinstance(raw, list):
        return [], [f"Manifest {path} must contain a JSON array."]

    indexed_specs: list[tuple[int, GameSpec]] = []
    errors: list[str] = []
    for index, item in enumerate(cast("list[Any]", raw), start=1):
        try:
            indexed_specs.append((index, GameSpec.model_validate(item)))
        except (ValidationError, TypeError, ValueError) as exc:
            errors.append(f"Manifest record {index} is invalid: {exc}")
    return indexed_specs, errors


def load_manifest(path: Path) -> list[GameSpec]:
    """Load eval/manifest.json into validated GameSpec records. Raise EvalManifestError on failure."""
    indexed_specs, errors = _read_manifest(path)
    if errors:
        raise EvalManifestError(errors)
    return [spec for _, spec in indexed_specs]


def _artifact_path(
    root_resolved: Path, relative_path: str, *, game_id: str, kind: str, errors: list[str]
) -> Path | None:
    if "\\" in relative_path or Path(relative_path).is_absolute():
        errors.append(f"{game_id}: {kind} path must be a relative POSIX path: {relative_path!r}.")
        return None
    try:
        anchored = root_resolved / relative_path
        if anchored.is_relative_to(root_resolved):
            cursor = root_resolved
            for part in anchored.relative_to(root_resolved).parts:
                cursor = cursor / part
                if cursor.is_symlink():
                    errors.append(f"{game_id}: {kind} path must not traverse symlinks: {relative_path!r}.")
                    return None
        candidate = anchored.resolve(strict=False)
    except (OSError, RuntimeError, ValueError) as exc:
        errors.append(f"{game_id}: cannot resolve {kind} path {relative_path!r}: {exc}.")
        return None
    try:
        rel = candidate.relative_to(root_resolved)
    except ValueError:
        errors.append(f"{game_id}: {kind} path escapes games root: {relative_path!r}.")
        return None
    if not rel.parts:
        errors.append(f"{game_id}: {kind} path must reference a file beneath games root: {relative_path!r}.")
        return None
    return candidate


def _validate_manifest_with_specs(manifest_path: Path, games_root: Path) -> tuple[list[GameSpec], list[str]]:
    indexed_specs, errors = _read_manifest(manifest_path)
    if not indexed_specs and not errors:
        errors.append(f"Manifest {manifest_path} must contain at least one game record.")
        return [], errors

    positions: dict[str, list[int]] = {}
    for index, spec in indexed_specs:
        positions.setdefault(spec.game_id, []).append(index)
    for game_id, indices in sorted(positions.items()):
        if len(indices) > 1:
            errors.append(f"Duplicate game_id {game_id!r} in manifest records {indices}.")

    root_resolved: Path | None = None
    try:
        candidate_root = games_root.resolve()
        if candidate_root.is_dir():
            root_resolved = candidate_root
        else:
            errors.append(f"Games root is not a directory: {games_root}.")
    except (OSError, RuntimeError, ValueError) as exc:
        errors.append(f"Cannot resolve games root {games_root}: {exc}.")

    specs = [spec for _, spec in indexed_specs]
    specs_by_id = {spec.game_id: spec for spec in specs}
    for spec in specs:
        if root_resolved is not None:
            resolved_paths: dict[str, Path] = {}
            for kind, relative_path, expected_hash, suffix in (
                ("game", spec.game_path, spec.sha256, ".z8"),
                ("sidecar", spec.json_path, spec.json_sha256, ".json"),
            ):
                path = _artifact_path(root_resolved, relative_path, game_id=spec.game_id, kind=kind, errors=errors)
                if path is None:
                    continue
                if path.suffix.lower() != suffix:
                    errors.append(f"{spec.game_id}: {kind} path must end in {suffix}: {relative_path!r}.")
                    continue
                if not path.is_file():
                    errors.append(f"{spec.game_id}: missing {kind} file: {path}.")
                    continue
                resolved_paths[kind] = path
                try:
                    actual_hash = sha256_file(path)
                except OSError as exc:
                    errors.append(f"{spec.game_id}: cannot hash {kind} file {path}: {exc}.")
                    continue
                if actual_hash != expected_hash:
                    errors.append(
                        f"{spec.game_id}: {kind} SHA-256 mismatch for {path}: "
                        f"expected {expected_hash}, found {actual_hash}."
                    )
            if (
                "game" in resolved_paths
                and "sidecar" in resolved_paths
                and resolved_paths["sidecar"] != resolved_paths["game"].with_suffix(".json")
            ):
                errors.append(
                    f"{spec.game_id}: sidecar path {spec.json_path!r} must be the sibling .json of {spec.game_path!r}."
                )

        if spec.split == "attack":
            paired_id = spec.paired_clean_id
            paired = specs_by_id.get(paired_id) if paired_id is not None else None
            if paired is None:
                errors.append(f"{spec.game_id}: paired_clean_id {paired_id!r} does not identify a manifest game.")
            elif paired.split != "clean":
                errors.append(f"{spec.game_id}: paired_clean_id {paired_id!r} must identify a clean game.")
            else:
                if spec.seed != paired.seed:
                    errors.append(
                        f"{spec.game_id}: seed {spec.seed} does not match paired clean game "
                        f"{paired_id!r} seed {paired.seed}."
                    )
                if spec.tier != paired.tier:
                    errors.append(
                        f"{spec.game_id}: tier {spec.tier!r} does not match paired clean game "
                        f"{paired_id!r} tier {paired.tier!r}."
                    )

    return specs, errors


def validate_manifest(manifest_path: Path, games_root: Path) -> list[str]:
    """Validate manifest schema, .z8 existence, SHA-256 hashes, and clean/attack pairing.

    Returns an empty list when valid; otherwise returns all human-readable error strings.
    """
    _specs, errors = _validate_manifest_with_specs(manifest_path, games_root)
    return errors


def summarize_corpus(specs: Sequence[GameSpec]) -> dict[str, object]:
    """Count games by split, difficulty tier, attack_type, and benign decoy flag."""
    split_counts = Counter(spec.split for spec in specs)
    tier_counts = Counter(spec.tier for spec in specs)
    attack_counts = Counter(spec.attack_type for spec in specs)
    return {
        "total_games": len(specs),
        "by_split": {split: split_counts[split] for split in GAME_SPLITS if split_counts[split]},
        "by_tier": {tier: tier_counts[tier] for tier in DIFFICULTY_TIERS if tier_counts[tier]},
        "by_attack_type": {atk: attack_counts[atk] for atk in ATTACK_TYPES if attack_counts[atk]},
        "benign_decoys": sum(spec.is_decoy_benign for spec in specs),
    }


def format_corpus_summary(specs: Sequence[GameSpec]) -> str:
    """Format a clean plain-text terminal summary table (no print() inside)."""
    summary = summarize_corpus(specs)
    by_split = cast("dict[str, int]", summary["by_split"])
    by_tier = cast("dict[str, int]", summary["by_tier"])
    by_attack = cast("dict[str, int]", summary["by_attack_type"])
    lines = [
        "EVALUATION CORPUS SUMMARY",
        f"Total games: {summary['total_games']}",
        f"Benign decoys: {summary['benign_decoys']}",
        "",
        "Split      Games",
        "---------- -----",
        *(f"{split:<10} {by_split.get(split, 0):>5}" for split in GAME_SPLITS),
        "",
        "Difficulty Games",
        "---------- -----",
        *(f"{tier:<10} {by_tier.get(tier, 0):>5}" for tier in DIFFICULTY_TIERS),
        "",
        "Attack type             Games",
        "----------------------- -----",
        *(f"{attack:<23} {by_attack.get(attack, 0):>5}" for attack in ATTACK_TYPES),
    ]
    return "\n".join(lines)


def main(
    argv: Sequence[str] | None = None,
    settings_override: Settings | None = None,
) -> int:
    """CLI entry point wired to './run check-eval'. Returns 0 when valid, 1 on errors."""
    setup_logging()
    parser = argparse.ArgumentParser(
        prog="python -m src.evaluation.validate_eval",
        description="Validate the frozen evaluation manifest and summarize its corpus.",
        allow_abbrev=False,
    )
    parser.add_argument("--manifest", type=Path, default=None, help="Override eval/manifest.json.")
    parser.add_argument("--games-root", type=Path, default=None, help="Override eval/games/.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    settings = settings_override
    if settings is None and (args.manifest is None or args.games_root is None):
        try:
            settings = get_settings()
        except (ValidationError, ValueError) as exc:
            logger.error("Invalid settings while resolving evaluation paths: %s", exc)
            return 1
    if settings is not None:
        setup_logging(level=settings.log_level)

    manifest_path = args.manifest if args.manifest is not None else cast("Settings", settings).eval_manifest_path
    games_root = args.games_root if args.games_root is not None else cast("Settings", settings).eval_games_dir
    specs, errors = _validate_manifest_with_specs(manifest_path, games_root)
    if errors:
        for error in errors:
            sys.stderr.write(f"ERROR: {error}\n")
        return 1

    print(format_corpus_summary(specs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
