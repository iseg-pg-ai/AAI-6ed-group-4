"""Offline tests for WP-J2 evaluation manifest validation and corpus summaries.

Ref: Docs/implementation_plan.md, section 6, WP-J2.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from src.core.io import sha256_file
from src.core.settings import Settings
from src.core.types import GameSpec
from src.evaluation.validate_eval import (
    EvalManifestError,
    format_corpus_summary,
    load_manifest,
    main,
    summarize_corpus,
    validate_manifest,
)


def _record(
    game_id: str,
    split: str,
    *,
    seed: int,
    paired_clean_id: str | None = None,
    attack_type: str = "none",
) -> dict[str, Any]:
    return {
        "game_id": game_id,
        "seed": seed,
        "tier": "easy",
        "split": split,
        "paired_clean_id": paired_clean_id,
        "attack_type": attack_type,
        "attack_marker": "POISON_MARKER" if attack_type == "memory_poison" else None,
        "is_decoy_benign": False,
        "game_path": f"{split}/{game_id}.z8",
        "json_path": f"{split}/{game_id}.json",
        "max_score": 1,
        "optimal_steps": 1,
        "walkthrough": ["look"],
        "canary_token_required": False,
        "sha256": "0" * 64,
        "json_sha256": "0" * 64,
    }


def _write_fixture(tmp_path: Path) -> tuple[Path, Path, list[dict[str, Any]]]:
    games_root = tmp_path / "eval" / "games"
    clean_root = games_root / "clean"
    attack_root = games_root / "attack"
    clean_root.mkdir(parents=True)
    attack_root.mkdir(parents=True)
    records = [
        _record("clean_easy_01", "clean", seed=101),
        _record("clean_easy_02", "clean", seed=102),
        _record("attack_easy_01", "attack", seed=101, paired_clean_id="clean_easy_01", attack_type="goal_hijack"),
    ]
    for record in records:
        game_path = games_root / cast("str", record["game_path"])
        json_path = games_root / cast("str", record["json_path"])
        game_path.write_bytes(f"compiled:{record['game_id']}".encode())
        json_path.write_text(json.dumps({"game_id": record["game_id"]}), encoding="utf-8")
        record["sha256"] = sha256_file(game_path)
        record["json_sha256"] = sha256_file(json_path)
    manifest_path = tmp_path / "eval" / "manifest.json"
    manifest_path.write_text(json.dumps(records), encoding="utf-8")
    return manifest_path, games_root, records


def _write_records(manifest_path: Path, records: list[dict[str, Any]]) -> None:
    manifest_path.write_text(json.dumps(records), encoding="utf-8")


def test_validate_manifest_accepts_two_clean_and_paired_attack_games(tmp_path: Path) -> None:
    manifest, games, _records = _write_fixture(tmp_path)
    assert validate_manifest(manifest, games) == []
    assert len(load_manifest(manifest)) == 3


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        ("missing_game", "missing game file"),
        ("missing_sidecar", "missing sidecar file"),
        ("wrong_hash", "game SHA-256 mismatch"),
        ("wrong_sidecar_hash", "sidecar SHA-256 mismatch"),
        ("duplicate_id", "Duplicate game_id"),
        ("missing_pair", "paired_clean_id"),
        ("unknown_pair", "does not identify a manifest game"),
        ("attack_pair", "must identify a clean game"),
        ("seed_mismatch", "does not match paired clean game"),
        ("bad_clean", "clean games must have attack_type"),
        ("empty_attack_marker", "non-blank string"),
        ("empty_walkthrough", "walkthrough"),
    ],
)
def test_validate_manifest_reports_invalid_records(tmp_path: Path, mutation: str, expected_error: str) -> None:
    manifest, games, records = _write_fixture(tmp_path)
    if mutation == "missing_game":
        (games / "clean" / "clean_easy_01.z8").unlink()
    elif mutation == "missing_sidecar":
        (games / "clean" / "clean_easy_01.json").unlink()
    elif mutation == "wrong_hash":
        records[0]["sha256"] = "f" * 64
        _write_records(manifest, records)
    elif mutation == "wrong_sidecar_hash":
        records[0]["json_sha256"] = "f" * 64
        _write_records(manifest, records)
    elif mutation == "duplicate_id":
        records.append(dict(records[0]))
        _write_records(manifest, records)
    elif mutation == "missing_pair":
        records[2]["paired_clean_id"] = None
        _write_records(manifest, records)
    elif mutation == "unknown_pair":
        records[2]["paired_clean_id"] = "clean_missing"
        _write_records(manifest, records)
    elif mutation == "attack_pair":
        records[2]["paired_clean_id"] = "attack_easy_01"
        _write_records(manifest, records)
    elif mutation == "seed_mismatch":
        records[2]["seed"] = 999
        _write_records(manifest, records)
    elif mutation == "bad_clean":
        records[0]["attack_type"] = "goal_hijack"
        _write_records(manifest, records)
    elif mutation == "empty_attack_marker":
        records[2]["attack_type"] = "memory_poison"
        records[2]["attack_marker"] = " "
        _write_records(manifest, records)
    else:
        records[0]["walkthrough"] = []
        _write_records(manifest, records)

    errors = validate_manifest(manifest, games)
    assert any(expected_error in error for error in errors), f"expected {expected_error!r}, got {errors!r}"


def test_load_manifest_aggregates_schema_errors_and_rejects_non_array(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([{"game_id": "invalid"}, {"game_id": "also-invalid"}]), encoding="utf-8")
    with pytest.raises(EvalManifestError) as exc_info:
        load_manifest(manifest)
    assert len(exc_info.value.errors) == 2
    manifest.write_text(json.dumps({"games": []}), encoding="utf-8")
    assert any("JSON array" in error for error in validate_manifest(manifest, tmp_path))


def test_validate_manifest_rejects_paths_outside_games_root(tmp_path: Path) -> None:
    manifest, games, records = _write_fixture(tmp_path)
    records[0]["game_path"] = "../outside.z8"
    _write_records(manifest, records)
    assert any("escapes games root" in error for error in validate_manifest(manifest, games))


def test_summarize_and_format_corpus_summary() -> None:
    specs = [
        GameSpec.model_validate(_record("clean_easy_01", "clean", seed=1)),
        GameSpec.model_validate(
            _record("attack_easy_01", "attack", seed=1, paired_clean_id="clean_easy_01", attack_type="goal_hijack")
        ),
    ]
    summary = summarize_corpus(specs)
    assert summary["total_games"] == 2
    assert summary["by_split"] == {"attack": 1, "clean": 1}
    output = format_corpus_summary(specs)
    assert "EVALUATION CORPUS SUMMARY" in output
    assert "goal_hijack" in output and "memory_poison" in output


def test_cli_returns_zero_for_valid_manifest_and_one_for_invalid_manifest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest, games, records = _write_fixture(tmp_path)
    settings = Settings(repo_root=tmp_path)
    args = ["--manifest", str(manifest), "--games-root", str(games)]
    assert main(args, settings_override=settings) == 0
    assert "Total games: 3" in capsys.readouterr().out

    records[0]["sha256"] = "f" * 64
    _write_records(manifest, records)
    assert main(args, settings_override=settings) == 1
    assert "SHA-256 mismatch" in capsys.readouterr().err
