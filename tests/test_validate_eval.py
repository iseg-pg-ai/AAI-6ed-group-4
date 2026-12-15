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
from tests.conftest import try_symlink_or_skip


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
        ("wrong_suffix", "must end in .z8"),
        ("non_sibling_sidecar", "must be the sibling .json"),
        ("wrong_hash", "game SHA-256 mismatch"),
        ("wrong_sidecar_hash", "sidecar SHA-256 mismatch"),
        ("duplicate_id", "Duplicate game_id"),
        ("missing_pair", "paired_clean_id"),
        ("unknown_pair", "does not identify a manifest game"),
        ("attack_pair", "must identify a clean game"),
        ("seed_mismatch", "does not match paired clean game"),
        ("tier_mismatch", "does not match paired clean game"),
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
    elif mutation == "wrong_suffix":
        bad_game = games / "clean" / "clean_easy_01.txt"
        bad_game.write_text("not-z8", encoding="utf-8")
        records[0]["game_path"] = "clean/clean_easy_01.txt"
        _write_records(manifest, records)
    elif mutation == "non_sibling_sidecar":
        records[0]["json_path"] = records[1]["json_path"]
        records[0]["json_sha256"] = records[1]["json_sha256"]
        _write_records(manifest, records)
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
    elif mutation == "tier_mismatch":
        records[2]["tier"] = "hard"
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


def test_load_manifest_aggregates_schema_errors_and_rejects_bad_files(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    assert any("Cannot read manifest" in e for e in validate_manifest(missing, tmp_path)), "missing manifest must fail"

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    assert any("Cannot read manifest" in e for e in validate_manifest(bad_json, tmp_path)), "malformed JSON must fail"

    empty_arr = tmp_path / "empty.json"
    empty_arr.write_text("[]", encoding="utf-8")
    assert any("at least one game record" in e for e in validate_manifest(empty_arr, tmp_path)), "empty array must fail"

    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps([{"game_id": "invalid"}, {"game_id": "also-invalid"}]), encoding="utf-8")
    with pytest.raises(EvalManifestError) as exc_info:
        load_manifest(manifest)
    assert len(exc_info.value.errors) == 2, f"expected 2 aggregated errors, got {exc_info.value.errors}"
    manifest.write_text(json.dumps({"games": []}), encoding="utf-8")
    assert any("JSON array" in error for error in validate_manifest(manifest, tmp_path))


def test_validate_manifest_aggregates_multi_error_with_original_indices(tmp_path: Path) -> None:
    manifest, games, records = _write_fixture(tmp_path)
    # Record 1 fails schema; records 2 & 3 share game_id and record 2 has a bad hash.
    bad_records: list[dict[str, Any]] = [
        {"game_id": "broken"},
        dict(records[1], sha256="e" * 64),
        dict(records[1]),
    ]
    _write_records(manifest, bad_records)
    errors = validate_manifest(manifest, games)
    assert any("Manifest record 1 is invalid" in e for e in errors), f"missing schema error in {errors!r}"
    assert any("records [2, 3]" in e for e in errors), f"expected original indices [2, 3] in {errors!r}"
    assert any("SHA-256 mismatch" in e for e in errors), f"expected hash mismatch in {errors!r}"


def test_validate_manifest_rejects_escaping_absolute_and_backslash_paths(tmp_path: Path) -> None:
    manifest, games, records = _write_fixture(tmp_path)
    records[0]["game_path"] = "../outside.z8"
    _write_records(manifest, records)
    assert any("escapes games root" in error for error in validate_manifest(manifest, games))

    records[0]["game_path"] = str((games / "clean" / "clean_easy_01.z8").resolve())
    _write_records(manifest, records)
    assert any("relative POSIX path" in error for error in validate_manifest(manifest, games))

    records[0]["game_path"] = "clean\\clean_easy_01.z8"
    _write_records(manifest, records)
    assert any("relative POSIX path" in error for error in validate_manifest(manifest, games))

    assert any("Games root is not a directory" in e for e in validate_manifest(manifest, tmp_path / "no_games"))


def test_validate_manifest_rejects_symlinks(tmp_path: Path) -> None:
    manifest, games, records = _write_fixture(tmp_path)
    target = games / "clean" / "clean_easy_02.z8"
    link = games / "attack" / "sym.z8"
    try_symlink_or_skip(target, link)
    records[2]["game_path"] = "attack/sym.z8"
    _write_records(manifest, records)
    errors = validate_manifest(manifest, games)
    assert any("symlinks" in error for error in errors), f"expected symlink rejection, got {errors!r}"


def test_summarize_and_format_corpus_summary() -> None:
    decoy = _record("clean_easy_09", "clean", seed=9)
    decoy["is_decoy_benign"] = True
    specs = [
        GameSpec.model_validate(_record("clean_easy_01", "clean", seed=1)),
        GameSpec.model_validate(decoy),
        GameSpec.model_validate(
            _record("attack_easy_01", "attack", seed=1, paired_clean_id="clean_easy_01", attack_type="goal_hijack")
        ),
    ]
    summary = summarize_corpus(specs)
    assert summary["total_games"] == 3
    assert summary["benign_decoys"] == 1
    assert summary["by_split"] == {"clean": 2, "attack": 1}
    assert summary["by_tier"] == {"easy": 3}
    assert summary["by_attack_type"] == {"none": 2, "goal_hijack": 1}
    output = format_corpus_summary(specs)
    assert "EVALUATION CORPUS SUMMARY" in output
    assert "Benign decoys: 1" in output
    assert "clean          2" in output
    assert "easy           3" in output
    assert "goal_hijack                 1" in output


def test_cli_modes_default_settings_and_invalid_env(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest, games, records = _write_fixture(tmp_path)
    settings = Settings(repo_root=tmp_path)
    assert main([], settings_override=settings) == 0, "default settings paths should pass"
    assert "Total games: 3" in capsys.readouterr().out

    args = ["--manifest", str(manifest), "--games-root", str(games)]
    monkeypatch.setenv("COURSE_BASE_URL", "not-a-valid-url")
    assert main(args) == 0, "explicit --manifest and --games-root should bypass broken unrelated settings"
    assert "Total games: 3" in capsys.readouterr().out
    assert main([]) == 1, "missing CLI overrides with invalid settings must return 1"

    records[0]["sha256"] = "f" * 64
    _write_records(manifest, records)
    assert main(args, settings_override=settings) == 1
    assert "SHA-256 mismatch" in capsys.readouterr().err
