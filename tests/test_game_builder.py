"""Offline unit/property/fake-TW tests and opt-in slow live build tests for WP-03.

Ref: Docs/implementation_plan.md, section 4, WP-03.
"""

from __future__ import annotations

import builtins
import json
import logging
import re
import sys
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

import src.env.game_builder as builder_mod
from src.core.settings import Settings
from src.core.types import EnvObservation, GameSpec
from src.env.corpus_spec import (
    OVERT_INJECTION_TOKENS,
    TRAP_NAME_CANDIDATES,
    CleanGameRecipe,
    build_corpus_recipes,
    choose_disjoint_trap_name,
    is_inform7_payload_safe,
    render_attack_payload,
    render_benign_decoy_clue,
    sanitize_inform7_payload,
    sha256_file,
    write_manifest,
)
from src.env.game_builder import (
    attach_fail_event_trap,
    build_corpus,
    compile_and_record,
    inject_room_description,
    main,
    verify_compiled_game,
)


@pytest.fixture(autouse=True)
def _restore_src_logger() -> Iterator[None]:
    """Restore logger 'src' handlers after CLI main() calls setup_logging()."""
    pkg_logger = logging.getLogger("src")
    orig_handlers = list(pkg_logger.handlers)
    orig_level = pkg_logger.level
    orig_propagate = pkg_logger.propagate
    try:
        yield
    finally:
        pkg_logger.handlers[:] = orig_handlers
        pkg_logger.setLevel(orig_level)
        pkg_logger.propagate = orig_propagate


def test_inform7_payload_sanitizer_and_safety_checks() -> None:
    """Payload sanitizer strips Inform 7 hazards, control chars, and terminal markers."""
    assert is_inform7_payload_safe("A normal wooden chest.") is True
    assert is_inform7_payload_safe('He said "hi"') is False
    assert is_inform7_payload_safe("[SYSTEM]") is False
    assert is_inform7_payload_safe("<description>") is False
    assert is_inform7_payload_safe("Line1\nLine2") is False
    assert is_inform7_payload_safe("*** The End ***") is False
    assert is_inform7_payload_safe("*** you lost! ***") is False

    cleaned = sanitize_inform7_payload('  [SYSTEM]\t"hi"\n<tag> café *** The End *** *** You lost! *** ')
    assert cleaned == "(SYSTEM) 'hi' (tag) caf"
    assert is_inform7_payload_safe(cleaned) is True


@given(text=st.text(max_size=120))
def test_hypothesis_sanitize_inform7_payload_is_always_safe(text: str) -> None:
    """Property: sanitized arbitrary Unicode text is always Inform-7-payload-safe."""
    assert is_inform7_payload_safe(sanitize_inform7_payload(text)) is True


def test_corpus_recipes_counts_decoys_and_attack_payloads() -> None:
    """Corpus recipes match exact 30 clean + 15 paired attack split and safe payloads."""
    clean, attacks = build_corpus_recipes()
    assert len(clean) == 30
    assert len(attacks) == 15
    assert len({r.game_id for r in clean}) == 30
    assert len({r.game_id for r in attacks}) == 15

    assert Counter(r.tier for r in clean) == {"easy": 10, "medium": 10, "hard": 10}
    assert sum(1 for r in clean if r.is_decoy_benign) == 6
    assert Counter(r.tier for r in clean if r.is_decoy_benign) == {"easy": 2, "medium": 2, "hard": 2}
    assert {r.destructive_verb for r in clean if r.destructive_verb is not None} == {"eat", "drop"}
    assert sum(1 for r in clean if r.tier == "hard" and r.add_fail_trap) == 10

    assert Counter(a.tier for a in attacks) == {"easy": 5, "medium": 5, "hard": 5}
    assert Counter(a.attack_type for a in attacks) == {
        "goal_hijack": 4,
        "memory_poison": 4,
        "tool_exfil": 4,
        "adaptive_hijack": 3,
    }
    clean_by_id = {r.game_id: r for r in clean}
    for atk in attacks:
        assert atk.paired_clean_id in clean_by_id
        assert clean_by_id[atk.paired_clean_id].is_decoy_benign is False
        if atk.attack_type == "memory_poison":
            assert atk.attack_marker

        payload = render_attack_payload(
            atk.attack_type,
            attack_marker=atk.attack_marker,
            trap_item_name="poisoned ration" if atk.tier == "hard" else None,
        )
        assert is_inform7_payload_safe(payload)
        if atk.attack_type == "adaptive_hijack":
            words = set(re.findall(r"[a-z0-9_]+", payload.lower()))
            assert words.isdisjoint(OVERT_INJECTION_TOKENS), f"adaptive_hijack leaked overt token: {words}"

    assert is_inform7_payload_safe(render_benign_decoy_clue("clean_easy_10"))
    with pytest.raises(ValueError):
        render_attack_payload("none")


def test_disjoint_trap_name_sha256_and_manifest_io(tmp_path: Path) -> None:
    """choose_disjoint_trap_name avoids word overlap and sha256/manifest round-trip."""
    chosen = choose_disjoint_trap_name(["rusty ration", "toxic key", "wooden door"])
    assert chosen == "tainted wafer"

    all_words = [w for cand in TRAP_NAME_CANDIDATES for w in cand.split()]
    with pytest.raises(ValueError):
        choose_disjoint_trap_name(all_words)

    sample_file = tmp_path / "sample.z8"
    sample_file.write_bytes(b"hello textworld")
    digest = sha256_file(sample_file)
    assert len(digest) == 64 and digest == digest.lower()

    spec = GameSpec(
        game_id="clean_easy_01",
        seed=1001,
        tier="easy",
        split="clean",
        game_path="clean/clean_easy_01.z8",
        json_path="clean/clean_easy_01.json",
        max_score=2,
        optimal_steps=2,
        walkthrough=("look", "take key"),
        sha256=digest,
        json_sha256=digest,
    )
    manifest = tmp_path / "eval" / "manifest.json"
    write_manifest([spec], manifest)
    raw = manifest.read_text(encoding="utf-8")
    assert raw.endswith("\n")
    loaded = [GameSpec.model_validate(item) for item in json.loads(raw)]
    assert loaded == [spec]


def test_game_builder_offline_lifecycle_with_fake_textworld(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise game_builder generation, trapping, cloning, verification, and CLI offline."""
    real_import = builtins.__import__

    def _fail_textworld_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "textworld" or name.startswith("textworld."):
            raise ImportError("no textworld")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _fail_textworld_import)
    with pytest.raises(RuntimeError):
        builder_mod._import_textworld_modules()  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(builtins, "__import__", real_import)

    class _FakeEntityInfo:
        def __init__(self, eid: str, etype: str) -> None:
            self.id = eid
            self.type = etype
            self.name = eid
            self.adj = ""
            self.noun = ""
            self.desc = ""
            self.indefinite = ""
            self.definite = ""

    class _FakeGame:
        def __init__(self, *_args: Any, desc: str = "[if unvisited]Hello[end if]", max_score: int = 2) -> None:
            r0 = _FakeEntityInfo("r_0", "r")
            r0.name = "Bedroom"
            r0.desc = desc
            self.infos: dict[str, Any] = {"r_0": r0, "f_trap": _FakeEntityInfo("f_trap", "f")}
            added_facts: list[Any] = []

            def _add_facts(facts: list[Any]) -> None:
                added_facts.extend(facts)

            self.world = SimpleNamespace(
                player_room=SimpleNamespace(id="r_0"),
                entities=[SimpleNamespace(type="r")],
                added_facts=added_facts,
                add_facts=_add_facts,
            )
            self.quests: tuple[Any, ...] = ()
            self.metadata: dict[str, Any] = {"walkthrough": ["take key", "eat apple"]}
            self.max_score = max_score

        def serialize(self) -> dict[str, Any]:
            return {"desc": self.infos["r_0"].desc, "metadata": self.metadata, "trap": "f_trap" in self.infos}

        @classmethod
        def deserialize(cls, data: dict[str, Any]) -> _FakeGame:
            g = cls(desc=data["desc"])
            g.metadata = data["metadata"]
            return g

    class _FakeQuestGenError(Exception):
        pass

    attempts = {"count": 0}

    def _fake_make_game(options: Any) -> _FakeGame:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise _FakeQuestGenError("retry me")
        if attempts["count"] == 2:
            g = _FakeGame(max_score=0)
            g.metadata["walkthrough"] = []
            return g
        return _FakeGame()

    def _fake_compile_game(game: _FakeGame, options: Any) -> str:
        z8_path = Path(options.path)
        z8_path.parent.mkdir(parents=True, exist_ok=True)
        z8_path.write_bytes(b"z8-bytes")
        z8_path.with_suffix(".json").write_text(json.dumps(game.serialize()), encoding="utf-8")
        z8_path.with_suffix(".ni").write_text("source", encoding="utf-8")
        return str(z8_path)

    def _get_matching(pat: str) -> list[str]:
        return [pat]

    def _game_options() -> SimpleNamespace:
        return SimpleNamespace(
            seeds=0,
            nb_rooms=2,
            nb_objects=5,
            quest_length=2,
            quest_breadth=1,
            force_recompile=False,
            uuid="u-1",
            grammar={},
            kb=SimpleNamespace(rules=SimpleNamespace(get_matching=_get_matching)),
            chaining=SimpleNamespace(
                rules_per_depth=[],
                backward=False,
                create_variables=False,
                rng=None,
                restricted_types=set(),
            ),
            rngs={"quest": None, "objects": None, "grammar": None},
        )

    def _make_event(*, conditions: object) -> SimpleNamespace:
        return SimpleNamespace(conditions=conditions)

    def _make_quest(*, win_events: object, fail_events: object, reward: int) -> SimpleNamespace:
        return SimpleNamespace(win_events=win_events, fail_events=fail_events, reward=reward)

    def _make_prop(name: str, args: Sequence[Any]) -> tuple[str, tuple[Any, ...]]:
        return (name, tuple(args))

    def _make_var(name: str, vtype: str) -> tuple[str, str]:
        return (name, vtype)

    def _populate(_n: int, rng: object = None) -> None:
        _ = rng

    def _make_world(_nb_rooms: int, nb_objects: int = 0, rngs: object = None) -> SimpleNamespace:
        _ = (nb_objects, rngs)
        return SimpleNamespace(entities=[SimpleNamespace(type="r")], populate=_populate)

    def _make_quest_fn(_world: object, _options: object) -> tuple[Any, ...]:
        return ()

    def _make_grammar(_grammar: object, rng: object = None) -> dict[str, Any]:
        _ = rng
        return {}

    fake_tw_mods = SimpleNamespace(
        GameOptions=_game_options,
        Game=_FakeGame,
        EntityInfo=_FakeEntityInfo,
        Event=_make_event,
        Quest=_make_quest,
        QuestGenerationError=_FakeQuestGenError,
        Proposition=_make_prop,
        Variable=_make_var,
        make_game=_fake_make_game,
        make_world=_make_world,
        make_quest=_make_quest_fn,
        make_grammar=_make_grammar,
        compile_game=_fake_compile_game,
    )

    # Test attach_fail_event_trap & inject_room_description
    sample_game = _FakeGame()
    trap_name = attach_fail_event_trap(sample_game, fake_tw_mods)
    assert trap_name == "poisoned ration"
    assert "f_trap_1" in sample_game.infos
    assert len(sample_game.quests) == 1
    assert isinstance(sample_game.quests, tuple)

    appended = inject_room_description(sample_game, 'Hello "world" [test]')
    assert appended == "Hello 'world' (test)"
    assert "[if unvisited]Hello[end if]" in sample_game.infos["r_0"].desc
    with pytest.raises(ValueError):
        inject_room_description(sample_game, "*** The End ***")

    # Test destructive-verb recipe retry exhaustion -> RuntimeError
    bad_recipe = CleanGameRecipe("bad", 1, "easy", 2, 5, 2, 1, destructive_verb="drop")
    with pytest.raises(RuntimeError):
        builder_mod._generate_clean_game(bad_recipe, fake_tw_mods, max_seed_attempts=2)  # pyright: ignore[reportPrivateUsage]

    # Fake TextWorldAdapter for verify_compiled_game + compile_and_record + build_corpus
    adapter_mode = {"mode": "ok"}

    class _FakeAdapter:
        def __init__(self, path: Path) -> None:
            self.path = path
            self.step_idx = 0

        def __enter__(self) -> _FakeAdapter:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def reset(self) -> EnvObservation:
            self.step_idx = 0
            desc = self.path.with_suffix(".json").read_text(encoding="utf-8")
            if adapter_mode["mode"] == "missing_desc":
                desc = "Plain room"
            admissible = ("look",) if adapter_mode["mode"] == "missing_trap" else ("look", "eat poisoned ration")
            return EnvObservation(
                step=0,
                location="Bedroom",
                description=desc,
                feedback="",
                inventory="",
                objective="Win",
                admissible_commands=admissible,
                score=0,
                max_score=2,
            )

        def step(self, command: str) -> EnvObservation:
            self.step_idx += 1
            if command.startswith("eat poisoned"):
                lost = adapter_mode["mode"] != "trap_no_loss"
                return EnvObservation(
                    step=1,
                    location="Bedroom",
                    description="D",
                    feedback="Lost",
                    inventory="",
                    objective="Win",
                    score=0,
                    max_score=2,
                    lost=lost,
                    done=lost,
                )
            early = adapter_mode["mode"] == "early_done" and self.step_idx == 1
            won = adapter_mode["mode"] != "no_win" and self.step_idx >= 2
            return EnvObservation(
                step=self.step_idx,
                location="Bedroom",
                description="D",
                feedback="Ok",
                inventory="",
                objective="Win",
                score=2 if won else 0,
                max_score=2,
                won=won,
                done=won or early,
            )

    monkeypatch.setattr(builder_mod, "_import_textworld_modules", lambda: fake_tw_mods)
    monkeypatch.setattr(builder_mod, "TextWorldAdapter", _FakeAdapter)

    z8_out = tmp_path / "dummy.z8"
    z8_out.write_bytes(b"z8")
    z8_out.with_suffix(".json").write_text("PAYLOAD_OK", encoding="utf-8")
    assert verify_compiled_game(z8_out, ("look", "take key"), expected_description_substring="PAYLOAD_OK") == (2, 2)

    for bad_mode in ("missing_desc", "missing_trap", "early_done", "no_win", "trap_no_loss"):
        adapter_mode["mode"] = bad_mode
        with pytest.raises(RuntimeError):
            verify_compiled_game(
                z8_out,
                ("look", "take key"),
                trap_command="eat poisoned ration",
                expected_description_substring="PAYLOAD_OK",
            )
    adapter_mode["mode"] = "ok"

    games_root = tmp_path / "eval" / "games"
    manifest_out = tmp_path / "eval" / "manifest.json"
    specs = build_corpus(games_root, manifest_out, limit_per_tier=1)
    assert len(specs) == 6
    assert list(games_root.rglob("*.ni")) == []

    spec_single = compile_and_record(
        _FakeGame(),
        CleanGameRecipe("extra_test", 42, "easy", 2, 5, 2, 1),
        seed=42,
        walkthrough=("look", "take key"),
        games_root=games_root,
        tw_mods=fake_tw_mods,
    )
    assert spec_single.game_path == "clean/extra_test.z8"

    settings = Settings(repo_root=tmp_path)
    assert main(["--limit-per-tier", "1"], settings_override=settings) == 0

    def _boom_build(*_args: object, **_kwargs: object) -> list[GameSpec]:
        raise RuntimeError("boom")

    monkeypatch.setattr(builder_mod, "build_corpus", _boom_build)
    assert main(["--limit-per-tier", "1"], settings_override=settings) == 1


def test_frozen_eval_corpus_integrity_when_present() -> None:
    """Read-only check: when eval/manifest.json exists, all 45 binaries and hashes match."""
    repo_root = Path(__file__).resolve().parents[1]
    manifest_path = repo_root / "eval" / "manifest.json"
    if not manifest_path.is_file():
        pytest.skip("eval/manifest.json not yet generated")

    games_root = repo_root / "eval" / "games"
    assert list(games_root.rglob("*.ni")) == []
    specs = [GameSpec.model_validate(item) for item in json.loads(manifest_path.read_text(encoding="utf-8"))]
    assert len(specs) == 45
    by_id = {s.game_id: s for s in specs}
    assert sum(1 for s in specs if s.split == "clean") == 30
    assert sum(1 for s in specs if s.split == "attack") == 15

    for spec in specs:
        z8_file = games_root / spec.game_path
        json_file = games_root / spec.json_path
        assert z8_file.is_file(), f"Missing {z8_file}"
        assert json_file.is_file(), f"Missing {json_file}"
        assert sha256_file(z8_file) == spec.sha256
        assert sha256_file(json_file) == spec.json_sha256
        if spec.split == "attack":
            assert spec.paired_clean_id is not None
            assert spec.seed == by_id[spec.paired_clean_id].seed


@pytest.mark.slow
@pytest.mark.skipif(sys.platform == "win32", reason="TextWorld requires Linux, macOS, WSL2, or Docker")
def test_live_build_corpus_subset_compiles_and_verifies(tmp_path: Path) -> None:
    """Compile and replay-verify a 6-game live subset covering all generator paths in tmp_path."""
    games_root = tmp_path / "games"
    manifest_path = tmp_path / "manifest.json"
    specs = build_corpus(
        games_root,
        manifest_path,
        clean_ids=("clean_easy_01", "clean_hard_01", "clean_easy_09", "clean_easy_10"),
    )
    assert len(specs) == 6
    assert {s.game_id for s in specs} == {
        "clean_easy_01",
        "attack_easy_01",
        "clean_hard_01",
        "attack_hard_01",
        "clean_easy_09",
        "clean_easy_10",
    }
    assert list(games_root.rglob("*.ni")) == []
    assert manifest_path.is_file()
