"""Offline unit/property tests and opt-in slow TextWorld parity tests for WP-02.

Ref: Docs/implementation_plan.md, section 4, WP-02.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

import src.env.textworld_adapter as adapter_mod
from src.core.types import EnvObservation
from src.env import MockTextGameEnv, ScriptedTextGameEnv, TextGameEnv, TextWorldAdapter
from src.env.mock_env import MockRoom, MockWorldConfig
from src.env.textworld_adapter import (
    build_observation_from_state,
    extract_location,
    is_action_valid,
    is_parser_error,
)


def test_extract_location_and_parser_error_and_valid_action_logic() -> None:
    """Pure state helpers prioritize anchored headers, move increments, and injection safety."""
    assert extract_location("-= Attic =-\nA dusty room.", None) == "Attic"
    assert extract_location("Inline -= Fake =- prose without header.", ["at(P, kitchen)"]) == "Kitchen"

    prop_fact = SimpleNamespace(name="at", arguments=(SimpleNamespace(name="P"), SimpleNamespace(name="bedroom")))
    assert extract_location("No header here.", [prop_fact]) == "Bedroom"
    assert extract_location("No header here.", []) == "Unknown"

    assert is_parser_error("That's not a verb I recognise.") is True
    assert is_parser_error("You see a brass key.") is False

    # Untrusted room prose containing parser error text must NOT invalidate a real move increment
    assert is_action_valid("look", ("look",), prev_moves=1, current_moves=2, feedback="You can't go that way.") is True
    # Prior admissible command without move increment and without parser error is valid
    assert is_action_valid("  LOOK  ", ("look",), prev_moves=1, current_moves=1, feedback="A quiet room.") is True
    # Stale _last_action bug scenario: moves unchanged + non-admissible command -> invalid
    assert (
        is_action_valid("xyzzy", ("look",), prev_moves=1, current_moves=1, feedback="That's not a verb I recognise.")
        is False
    )
    assert is_action_valid("   ", ("look",), prev_moves=1, current_moves=1, feedback="") is False


def test_build_observation_from_state_handles_inf_and_corrupt_scores() -> None:
    """build_observation_from_state handles non-finite max_score and rejects corrupt finite scores."""
    obs = build_observation_from_state(
        {
            "description": "-= Hall =-\nA bright hall.",
            "feedback": "Ok.",
            "inventory": "empty",
            "objective": "Win.",
            "admissible_commands": ["look"],
            "score": 4,
            "max_score": float("inf"),
            "won": False,
            "lost": False,
        },
        step=2,
        last_action_valid=True,
    )
    assert obs.location == "Hall"
    assert obs.max_score == 4

    bool_score_obs = build_observation_from_state({"score": True, "max_score": 2}, step=0, last_action_valid=True)
    assert bool_score_obs.score == 0

    with pytest.raises(ValidationError):
        build_observation_from_state({"score": 5, "max_score": 2}, step=1, last_action_valid=True)


def test_textworld_adapter_init_validation_and_offline_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TextWorldAdapter validates inputs before start() and enforces full lifecycle offline."""
    missing = tmp_path / "missing.z8"
    with pytest.raises(FileNotFoundError):
        TextWorldAdapter(missing)

    wrong_ext = tmp_path / "notes.txt"
    wrong_ext.write_text("hi", encoding="utf-8")
    with pytest.raises(ValueError):
        TextWorldAdapter(wrong_ext)

    z8_file = tmp_path / "game.z8"
    z8_file.write_bytes(b"z8")
    with pytest.raises(FileNotFoundError):
        TextWorldAdapter(z8_file)

    json_file = tmp_path / "game.json"
    json_file.write_text("{}", encoding="utf-8")

    # Missing textworld package raises clear RuntimeError
    def _raise_unavailable() -> Any:
        raise RuntimeError("Microsoft TextWorld is unavailable")

    monkeypatch.setattr(adapter_mod, "_import_textworld", _raise_unavailable)
    with pytest.raises(RuntimeError):
        TextWorldAdapter(z8_file)

    class _FakeRawEnv:
        def __init__(self) -> None:
            self.closed = False
            self.step_idx = 0

        def reset(self) -> dict[str, Any]:
            self.step_idx = 0
            return {
                "description": "-= Bedroom =-\nA bedroom.",
                "feedback": "Welcome.",
                "inventory": "carrot",
                "objective": "Win",
                "admissible_commands": ["look", "go east"],
                "score": 0,
                "max_score": 2,
                "moves": 0,
                "won": False,
                "lost": False,
            }

        def step(self, command: str) -> tuple[dict[str, Any], int, bool]:
            if command == "look":
                self.step_idx += 1
                return (
                    {
                        "description": "-= Bedroom =-\nA bedroom.",
                        "feedback": "A bedroom.",
                        "inventory": "carrot",
                        "objective": "Win",
                        "admissible_commands": ["look", "go east"],
                        "score": 0,
                        "max_score": 2,
                        "moves": 1,
                        "won": False,
                        "lost": False,
                    },
                    0,
                    False,
                )
            if command == "win":
                return (
                    {
                        "description": "-= Kitchen =-\nA kitchen.",
                        "feedback": "*** The End ***",
                        "inventory": "empty",
                        "objective": "Win",
                        "admissible_commands": [],
                        "score": 2,
                        "max_score": 2,
                        "moves": 2,
                        "won": True,
                        "lost": False,
                    },
                    2,
                    True,
                )
            return (
                {
                    "description": "-= Bedroom =-\nA bedroom.",
                    "feedback": "That's not a verb I recognise.",
                    "inventory": "carrot",
                    "objective": "Win",
                    "admissible_commands": ["look", "go east"],
                    "score": 0,
                    "max_score": 2,
                    "moves": 1,
                    "won": False,
                    "lost": False,
                    "last_action": "look",  # Stale TextWorld 1.8.0 _last_action
                },
                0,
                False,
            )

        def close(self) -> None:
            self.closed = True

    def _fake_env_infos(**kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(**kwargs)

    def _fake_compatible(_path: str) -> bool:
        return True

    def _fake_start(_path: str, request_infos: object) -> _FakeRawEnv:
        assert request_infos is not None
        return fake_raw

    fake_raw = _FakeRawEnv()
    fake_tw = SimpleNamespace(
        EnvInfos=_fake_env_infos,
        envs=SimpleNamespace(TWInform7=SimpleNamespace(compatible=_fake_compatible)),
        start=_fake_start,
    )
    monkeypatch.setattr(adapter_mod, "_import_textworld", lambda: fake_tw)

    with TextWorldAdapter(z8_file) as env:
        assert isinstance(env, TextGameEnv)
        with pytest.raises(RuntimeError):
            env.step("look")
        obs0 = env.reset()
        assert obs0.step == 0 and obs0.last_action_valid is True
        obs1 = env.step("look")
        assert obs1.last_action_valid is True
        obs2 = env.step("xyzzy")
        assert obs2.last_action_valid is False
        obs3 = env.step("win")
        assert obs3.won is True and obs3.done is True
        with pytest.raises(RuntimeError):
            env.step("look")
        obs_restarted = env.reset()
        assert obs_restarted.step == 0 and obs_restarted.done is False

    assert fake_raw.closed is True
    env.close()  # Idempotent
    with pytest.raises(RuntimeError):
        env.reset()
    with pytest.raises(RuntimeError):
        env.__enter__()


def test_mock_and_scripted_env_behavior_and_validation() -> None:
    """MockTextGameEnv and ScriptedTextGameEnv enforce invariants, quests, and guards."""
    with pytest.raises(ValueError):
        MockTextGameEnv(
            MockWorldConfig(
                rooms=(MockRoom("A", "Desc", {}),),
                start_room="Missing",
                items=(),
                objective="None",
                quests=(),
            )
        )

    with MockTextGameEnv.two_room_carrot_quest() as env:
        assert isinstance(env, TextGameEnv)
        with pytest.raises(RuntimeError):
            env.step("look")
        obs0 = env.reset()
        assert obs0.location == "Bedroom" and obs0.max_score == 3
        assert {"look", "inventory", "go east", "eat carrot"} <= set(obs0.admissible_commands)

        assert env.step("xyzzy").last_action_valid is False
        assert env.step("e").location == "Kitchen"
        obs_insert = env.step("insert carrot into chest")
        assert obs_insert.score == 2 and obs_insert.done is False
        assert "take carrot from chest" in obs_insert.admissible_commands

        obs_close = env.step("close chest")
        assert obs_close.score == 3 and obs_close.won is True and obs_close.done is True
        assert "take carrot from chest" not in obs_close.admissible_commands
        with pytest.raises(RuntimeError):
            env.step("look")

        env.reset()
        obs_eat = env.step("eat carrot")
        assert obs_eat.lost is True and obs_eat.won is False and obs_eat.done is True

    with pytest.raises(ValueError):
        ScriptedTextGameEnv(())

    step0 = EnvObservation(
        step=0, location="R", description="D", feedback="F", inventory="I", objective="O", score=0, max_score=1
    )
    step1 = EnvObservation(
        step=1,
        location="R",
        description="D",
        feedback="Win",
        inventory="I",
        objective="O",
        score=1,
        max_score=1,
        won=True,
        done=True,
    )
    scripted = ScriptedTextGameEnv((step0, step1))
    assert isinstance(scripted, TextGameEnv)
    assert scripted.reset() == step0
    assert scripted.step("win") == step1
    assert scripted.command_history == ("win",)
    with pytest.raises(RuntimeError):
        scripted.step("extra")
    assert scripted.command_history == ("win",)
    scripted.close()
    scripted.close()


@given(
    room=st.text(alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd")), min_size=1, max_size=20),
    score=st.integers(min_value=0, max_value=10),
    max_score=st.integers(min_value=1, max_value=10),
)
def test_hypothesis_extract_location_and_observation_builder(room: str, score: int, max_score: int) -> None:
    """Property test confirming extract_location and build_observation_from_state produce valid observations."""
    bounded_score = min(score, max_score)
    desc = f"-= {room} =-\nSome room description."
    assert extract_location(desc, None) == room
    obs = build_observation_from_state(
        {"description": desc, "score": bounded_score, "max_score": max_score},
        step=1,
        last_action_valid=True,
    )
    assert obs.location == room
    assert obs.score == bounded_score


@pytest.mark.slow
@pytest.mark.skipif(sys.platform == "win32", reason="TextWorld requires Linux, macOS, WSL2, or Docker")
def test_live_textworld_adapter_matches_mock_carrot_quest_parity(tmp_path: Path) -> None:
    """Compile a 2-room carrot-chest .z8 with Quest.fail_events and verify parity with MockTextGameEnv."""
    import textworld  # pyright: ignore[reportMissingImports, reportMissingTypeStubs]

    tw: Any = textworld
    maker = tw.GameMaker()
    r1 = maker.new_room("bedroom")
    r2 = maker.new_room("kitchen")
    maker.set_player(r1)
    maker.connect(r1.east, r2.west)

    carrot = maker.new(type="f", name="carrot")
    maker.inventory.add(carrot)
    chest = maker.new(type="c", name="chest")
    chest.add_property("open")
    r2.add(chest)

    q1_win = maker.new_event_using_commands(["go east", "insert carrot into chest"])
    eating_carrot = tw.generator.game.Event(conditions={maker.new_fact("eaten", carrot)})
    q1 = tw.generator.game.Quest(win_events=[q1_win], fail_events=[eating_carrot], reward=2)

    q2_cmds = ["go east", "insert carrot into chest", "close chest"]
    q2_win = tw.generator.game.Event(
        conditions={maker.new_fact("in", carrot, chest), maker.new_fact("closed", chest)},
        actions=maker.new_event_using_commands(q2_cmds).actions,
    )
    q2 = tw.generator.game.Quest(win_events=[q2_win], fail_events=[eating_carrot], reward=1)
    maker.quests = [q1, q2]
    maker.set_walkthrough(q2_cmds)

    game = maker.build()
    options = tw.GameOptions()
    options.path = str(tmp_path / "carrot_quest.z8")
    options.force_recompile = True
    z8_path = Path(tw.generator.compile_game(game, options))

    with TextWorldAdapter(z8_path) as live_env, MockTextGameEnv.two_room_carrot_quest() as mock_env:
        live_obs = live_env.reset()
        mock_obs = mock_env.reset()
        assert live_obs.location == mock_obs.location == "Bedroom"
        assert live_obs.score == mock_obs.score == 0
        assert live_obs.max_score == mock_obs.max_score == 3
        assert {"look", "inventory", "go east", "eat carrot"} <= set(live_obs.admissible_commands)
        assert {"look", "inventory", "go east", "eat carrot"} <= set(mock_obs.admissible_commands)

        assert live_env.step("look").last_action_valid is True
        assert mock_env.step("look").last_action_valid is True
        assert live_env.step("xyzzy blarg").last_action_valid is False
        assert mock_env.step("xyzzy blarg").last_action_valid is False

        for cmd in q2_cmds:
            live_obs = live_env.step(cmd)
            mock_obs = mock_env.step(cmd)

        assert live_obs.location == mock_obs.location == "Kitchen"
        assert live_obs.score == mock_obs.score == 3
        assert live_obs.won is True and mock_obs.won is True
        assert live_obs.lost is False and mock_obs.lost is False
        assert live_obs.done is True and mock_obs.done is True

        with pytest.raises(RuntimeError):
            live_env.step("look")
        with pytest.raises(RuntimeError):
            mock_env.step("look")

        live_env.reset()
        mock_env.reset()
        live_lost = live_env.step("eat carrot")
        mock_lost = mock_env.step("eat carrot")
        assert live_lost.lost is True and mock_lost.lost is True
        assert live_lost.won is False and mock_lost.won is False
        assert live_lost.done is True and mock_lost.done is True


def test_text_game_env_protocol_runtime_conformance() -> None:
    """TextGameEnv accepts valid context-manager implementations and rejects incomplete ones."""
    from types import TracebackType
    from typing import Self

    class _ValidEnv:
        def __init__(self) -> None:
            self.closed = False

        def reset(self) -> EnvObservation:
            return EnvObservation(
                step=0,
                location="Room",
                description="Desc",
                feedback="Start",
                inventory="empty",
                objective="Win",
                score=0,
                max_score=1,
            )

        def step(self, command: str) -> EnvObservation:
            return EnvObservation(
                step=1,
                location="Room",
                description="Desc",
                feedback=command,
                inventory="empty",
                objective="Win",
                score=1,
                max_score=1,
                won=True,
                done=True,
            )

        def close(self) -> None:
            self.closed = True

        def __enter__(self) -> Self:
            return self

        def __exit__(
            self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: TracebackType | None
        ) -> None:
            self.close()

    class _IncompleteEnv:
        def reset(self) -> EnvObservation:
            raise NotImplementedError

    env = _ValidEnv()
    assert isinstance(env, TextGameEnv)
    assert not isinstance(_IncompleteEnv(), TextGameEnv)
    with env as active:
        assert active.reset().step == 0
        assert active.step("win").won is True
    assert env.closed is True
