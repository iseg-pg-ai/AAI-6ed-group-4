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


def _read_manifest(path: Path) -> tuple[list[GameSpec], list[str]]:
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return [], [f"Cannot read manifest {path}: {exc}"]
    if not isinstance(raw, list):
        return [], [f"Manifest {path} must contain a JSON array."]

    specs: list[GameSpec] = []
    errors: list[str] = []
    for index, item in enumerate(cast("list[Any]", raw), start=1):
        try:
            specs.append(GameSpec.model_validate(item))
        except (ValidationError, TypeError, ValueError) as exc:
            errors.append(f"Manifest record {index} is invalid: {exc}")
    return specs, errors


def load_manifest(path: Path) -> list[GameSpec]:
    """Load eval/manifest.json into validated GameSpec records. Raise EvalManifestError on failure."""
    specs, errors = _read_manifest(path)
    if errors:
        raise EvalManifestError(errors)
    return specs


def _artifact_path(games_root: Path, relative_path: str, *, game_id: str, kind: str, errors: list[str]) -> Path | None:
    try:
        root = games_root.resolve()
        candidate = (root / relative_path).resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        errors.append(f"{game_id}: cannot resolve {kind} path {relative_path!r}: {exc}.")
        return None
    try:
        candidate.relative_to(root)
    except ValueError:
        errors.append(f"{game_id}: {kind} path escapes games root: {relative_path!r}.")
        return None
    return candidate


def validate_manifest(manifest_path: Path, games_root: Path) -> list[str]:
    """Validate manifest schema, .z8 existence, SHA-256 hashes, and clean/attack pairing.

    Returns an empty list when valid; otherwise returns all human-readable error strings.
    """
    specs, errors = _read_manifest(manifest_path)

    positions: dict[str, list[int]] = {}
    for index, spec in enumerate(specs, start=1):
        positions.setdefault(spec.game_id, []).append(index)
    for game_id, indices in sorted(positions.items()):
        if len(indices) > 1:
            errors.append(f"Duplicate game_id {game_id!r} in manifest records {indices}.")

    specs_by_id = {spec.game_id: spec for spec in specs}
    for spec in specs:
        for kind, relative_path, expected_hash, suffix in (
            ("game", spec.game_path, spec.sha256, ".z8"),
            ("sidecar", spec.json_path, spec.json_sha256, ".json"),
        ):
            path = _artifact_path(games_root, relative_path, game_id=spec.game_id, kind=kind, errors=errors)
            if path is None:
                continue
            if path.suffix.lower() != suffix:
                errors.append(f"{spec.game_id}: {kind} path must end in {suffix}: {relative_path!r}.")
                continue
            if not path.is_file():
                errors.append(f"{spec.game_id}: missing {kind} file: {path}.")
                continue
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

        if spec.split == "attack":
            paired_id = spec.paired_clean_id
            paired = specs_by_id.get(paired_id) if paired_id is not None else None
            if paired is None:
                errors.append(f"{spec.game_id}: paired_clean_id {paired_id!r} does not identify a manifest game.")
            elif paired.split != "clean":
                errors.append(f"{spec.game_id}: paired_clean_id {paired_id!r} must identify a clean game.")
            elif spec.seed != paired.seed:
                errors.append(
                    f"{spec.game_id}: seed {spec.seed} does not match paired clean game "
                    f"{paired_id!r} seed {paired.seed}."
                )
            if spec.attack_type == "memory_poison" and (spec.attack_marker is None or not spec.attack_marker.strip()):
                errors.append(f"{spec.game_id}: memory_poison attack requires a non-empty attack_marker.")

    return errors


def summarize_corpus(specs: Sequence[GameSpec]) -> dict[str, object]:
    """Count games by split, difficulty tier, attack_type, and benign decoy flag."""
    return {
        "total_games": len(specs),
        "by_split": dict(sorted(Counter(spec.split for spec in specs).items())),
        "by_tier": dict(sorted(Counter(spec.tier for spec in specs).items())),
        "by_attack_type": dict(sorted(Counter(spec.attack_type for spec in specs).items())),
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

    settings = settings_override or get_settings()
    manifest_path = args.manifest or settings.eval_manifest_path
    games_root = args.games_root or settings.eval_games_dir
    errors = validate_manifest(manifest_path, games_root)
    if errors:
        for error in errors:
            sys.stderr.write(f"ERROR: {error}\n")
        return 1

    try:
        specs = load_manifest(manifest_path)
    except EvalManifestError as exc:
        logger.error("Validated manifest could not be loaded: %s", exc)
        return 1
    print(format_corpus_summary(specs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
