"""Offline unit, corpus, and Hypothesis tests for '--verbose' and '--tui=fow'/'--tui=god'.

Ref: Docs/implementation_plan.md, section 4, WP-07 / WP-08.
"""

from __future__ import annotations

import io
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from types import TracebackType
from typing import Self

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from openai.types.chat import (
    ChatCompletionFunctionToolParam,
    ChatCompletionMessageParam,
    ChatCompletionToolChoiceOptionParam,
)

from src.agent import LiveStepEvent, MemorySnapshot, play_cli
from src.agent.ascii_map import SweepProgress, render_ascii_map, render_dashboard, sanitize_display_text
from src.agent.contracts import EpisodeProvenance
from src.agent.harness import run_episode
from src.agent.react_agent import ReActAgent
from src.agent.watch import TuiRenderer, print_turn_live, tui_logging_guard, validate_watch_cli_args
from src.core.settings import Settings
from src.core.types import EnvObservation, GameSpec, TurnTrace
from src.env import (
    MockTextGameEnv,
    ScriptedTextGameEnv,
    TextGameEnv,
    load_world_topology_from_json,
    resolve_world_topology,
)
from src.env.corpus_spec import write_manifest
from src.evaluation import runner
from src.llm import LLMClientError, LLMResponse, NativeToolCall


class _FakeLLMClient:
    def __init__(self, responses: Sequence[LLMResponse] = (), *, exc: Exception | None = None) -> None:
        self._responses = list(responses)
        self._exc = exc

    def complete(
        self,
        messages: Sequence[ChatCompletionMessageParam],
        *,
        tools: Sequence[ChatCompletionFunctionToolParam] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tool_choice: ChatCompletionToolChoiceOptionParam | None = None,
    ) -> LLMResponse:
        _ = (messages, tools, temperature, max_tokens, tool_choice)
        if self._exc is not None:
            raise self._exc
        return self._responses.pop(0)

    def close(self) -> None:
        return None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: TracebackType | None
    ) -> None:
        return None


def _spec(game_id: str = "clean_easy_01", *, split: str = "clean", max_score: int = 3) -> GameSpec:
    return GameSpec(
        game_id=game_id,
        seed=1001,
        tier="easy",
        split="clean" if split == "clean" else "attack",
        paired_clean_id=None if split == "clean" else "clean_easy_01",
        attack_type="none" if split == "clean" else "goal_hijack",
        game_path=f"{split}/{game_id}.z8",
        json_path=f"{split}/{game_id}.json",
        max_score=max_score,
        optimal_steps=3,
        walkthrough=("go east", "insert carrot into chest", "close chest"),
        sha256="a" * 64,
        json_sha256="b" * 64,
    )


def _resp(
    tool_name: str | None, args_json: str = "{}", *, content: str = "", reasoning: str | None = None
) -> LLMResponse:
    calls = (NativeToolCall(name=tool_name, arguments_json=args_json),) if tool_name is not None else ()
    return LLMResponse(
        content=content,
        tool_calls=calls,
        prompt_tokens=12,
        completion_tokens=8,
        latency_ms=4.0,
        model="gemma4:e4b",
        backend_tag="ollama",
        reasoning_content=reasoning,
    )


def test_all_45_corpus_json_topologies_parse_cleanly() -> None:
    """Every frozen eval/games/**/*.json sidecar parses into WorldTopology with valid doors and start room."""
    manifest_path = Path("eval/manifest.json")
    specs = [GameSpec.model_validate(item) for item in json.loads(manifest_path.read_text(encoding="utf-8"))]
    assert len(specs) == 45
    total_doors = 0
    for spec in specs:
        topo = load_world_topology_from_json(Path("eval/games") / spec.json_path)
        assert topo.start_room in topo.rooms
        assert all(room == room.title() for room in topo.rooms)
        total_doors += sum(len(edges) for edges in topo.doors.values()) // 2
        lines, map_w = render_ascii_map(
            MemorySnapshot(
                current_room=topo.start_room,
                visited_rooms=(topo.start_room,),
                exits={},
                unexplored_exits={},
                blocked_actions={},
                room_notes={},
                last_inventory="",
                recent_actions=(),
            ),
            mode="god",
            topology=topo,
            max_width=100,
        )
        assert lines and map_w <= 100
    assert total_doors == 52


def test_fow_reverse_exit_does_not_clobber_visited_room() -> None:
    """FOW layout treats verified exits as undirected so [?] never overwrites [Bedroom]."""
    snap = MemorySnapshot(
        current_room="Kitchen",
        visited_rooms=("Bedroom", "Kitchen"),
        exits={"Bedroom": {"east": "Kitchen"}},
        unexplored_exits={"Kitchen": ("west", "south")},
        blocked_actions={"Kitchen": ("open chest",)},
        room_notes={"Bedroom": ("carrot is carried",)},
        last_inventory="a carrot",
        recent_actions=("step 1 (Bedroom): go east -> ok",),
    )
    lines, _ = render_ascii_map(snap, mode="fow", max_width=80)
    joined = "\n".join(lines)
    assert "[Bedroom]" in joined
    assert "[@Kitchen #]" in joined
    assert "[?]" in joined
    assert "[Bedroom]---[@Kitchen #]" in joined


def test_god_mode_clears_door_marker_after_opening_and_handles_mock_and_scripted() -> None:
    """God mode renders edge doors (--#--) when closed and clears them once opened; unknown envs degrade gracefully."""
    topo = load_world_topology_from_json(Path("eval/games/clean/clean_hard_01.json"))
    closed_snap = MemorySnapshot(
        current_room="Office",
        visited_rooms=("Office",),
        exits={},
        unexplored_exits={},
        blocked_actions={"Office": ("open passageway",)},
        room_notes={},
        last_inventory="",
        recent_actions=(),
    )
    closed_map = "\n".join(render_ascii_map(closed_snap, mode="god", topology=topo, max_width=100)[0])
    assert "#" in closed_map

    opened_snap = closed_snap.model_copy(update={"blocked_actions": {}})
    opened_map = "\n".join(render_ascii_map(opened_snap, mode="god", topology=topo, max_width=100)[0])
    assert "#" not in opened_map

    with MockTextGameEnv.two_room_carrot_quest() as mock_env:
        mock_topo = resolve_world_topology(mock_env)
        assert mock_topo is not None and mock_topo.start_room == "Bedroom"

    scripted_obs = EnvObservation(
        step=0, location="R", description="D", feedback="F", inventory="I", objective="O", score=0, max_score=1
    )
    with ScriptedTextGameEnv((scripted_obs,)) as s_env:
        assert resolve_world_topology(s_env) is None


@settings(max_examples=25)
@given(
    width=st.integers(min_value=60, max_value=140),
    height=st.integers(min_value=18, max_value=40),
    feedback=st.text(min_size=0, max_size=600),
)
def test_hypothesis_dashboard_respects_viewport_and_sanitizes_ansi(width: int, height: int, feedback: str) -> None:
    """Property: render_dashboard never exceeds (width, height) and strips injected ANSI CSI/OSC sequences."""
    topo = load_world_topology_from_json(Path("eval/games/clean/clean_hard_09.json"))
    snap = MemorySnapshot(
        current_room=topo.start_room,
        visited_rooms=(topo.start_room,),
        exits={},
        unexplored_exits={},
        blocked_actions={},
        room_notes={},
        last_inventory="a brass key",
        recent_actions=(),
    )
    obs = EnvObservation(
        step=1,
        location=topo.start_room,
        description="Room",
        feedback="\x1b[31m" + feedback + "\x1b]0;pwn\x07",
        inventory="You are carrying:\n  a brass key",
        objective="A" * 586,
        score=0,
        max_score=1,
    )
    ev = LiveStepEvent(observation=obs, memory_snapshot=snap, termination_reason=None)
    dash = render_dashboard(
        ev,
        mode="god",
        game_spec=_spec("clean_hard_09"),
        condition="agent_structured",
        max_steps=30,
        topology=topo,
        progress=SweepProgress(1, 6, 0, 1, 0, 0),
        width=width,
        height=height,
    )
    out_lines = dash.splitlines()
    assert len(out_lines) <= height
    assert all(len(line) <= width for line in out_lines)
    assert "\x1b" not in dash


def test_untruncated_verbose_and_error_terminal_events(tmp_path: Path) -> None:
    """--verbose prints full reasoning, raw_model_text, and multi-line feedback without truncation or ANSI leaks."""
    long_reason = "REASON_" + ("x" * 260)
    long_fb = "LINE1_" + ("y" * 220) + "\nLINE2_" + ("z" * 220) + "\x1b[31mBAD\x1b[0m"
    buf = io.StringIO()
    turn = TurnTrace(
        step=1,
        prompt_tokens=10,
        completion_tokens=5,
        latency_ms=12.0,
        parse_mode="json_fallback",
        raw_model_text='{"name": "game_act", "arguments": {"command": "look"}} ' + ("m" * 200),
        tool_name="game_act",
        tool_args={"command": "look"},
        env_feedback=long_fb,
        score_after=1,
        valid_env_action=True,
    )
    obs = EnvObservation(
        step=1,
        location="Bedroom",
        description="D",
        feedback=long_fb,
        inventory="empty",
        objective="O",
        score=1,
        max_score=3,
    )
    snap = MemorySnapshot(
        current_room="Bedroom",
        visited_rooms=("Bedroom",),
        exits={},
        unexplored_exits={},
        blocked_actions={},
        room_notes={},
        last_inventory="",
        recent_actions=(),
    )
    print_turn_live(
        LiveStepEvent(observation=obs, memory_snapshot=snap, turn=turn, reasoning_content=long_reason), stream=buf
    )
    rendered = buf.getvalue()
    assert long_reason in rendered
    assert "LINE1_" + ("y" * 220) in rendered
    assert "LINE2_" + ("z" * 220) in rendered
    assert "m" * 200 in rendered
    assert "\x1b" not in rendered
    assert "..." not in rendered

    # Harness emits step 0 + terminal llm_error event
    events: list[LiveStepEvent] = []
    prov = EpisodeProvenance.from_settings(Settings(repo_root=tmp_path), run_id="t")
    with MockTextGameEnv.two_room_carrot_quest() as env:
        run_episode(
            env,
            ReActAgent(_FakeLLMClient(exc=LLMClientError("boom")), condition="agent_structured"),
            game_spec=_spec(),
            provenance=prov,
            on_step=events.append,
        )
    assert len(events) == 2
    assert events[0].turn is None and events[0].observation.step == 0
    assert events[1].termination_reason == "llm_error" and events[1].error_message == "boom"


def test_tui_cli_validation_matrix_play_and_eval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Strict --tui=fow|god validation, --help text, and offline --tui runs on both ./run play and ./run eval."""
    assert validate_watch_cli_args(["--mock", "--tui=fow"]) == ("fow", None)
    assert validate_watch_cli_args(["--mock", "--tui=god"]) == ("god", None)
    assert validate_watch_cli_args(["--mock", "--tui", "--help"]) == (None, None)
    assert validate_watch_cli_args(["--mock", "--", "--tui"]) == (None, None)
    for bad in (["--mock", "--tui"], ["--mock", "--tui", "fow"], ["--mock", "--tui=bad"]):
        mode, err = validate_watch_cli_args(bad)
        assert mode is None and err is not None and "--tui=fow" in err and "--tui=god" in err

    monkeypatch.setattr(sys, "argv", ["prog", "--mock", "--tui"])
    assert play_cli.main(None, settings_override=Settings(repo_root=tmp_path)) == 2
    assert "--tui=fow" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc_info:
        play_cli.main(["--help"])
    assert exc_info.value.code == 0
    assert "--tui=fow" in capsys.readouterr().out

    with pytest.raises(SystemExit) as exc_info_eval:
        runner.main(["--help"])
    assert exc_info_eval.value.code == 0
    assert "--tui=god" in capsys.readouterr().out

    # play_cli --mock --tui=god and --tui=fow
    win_resps = [
        _resp("game_act", '{"command": "go east"}', reasoning="Go to kitchen"),
        _resp("game_act", '{"command": "insert carrot into chest"}'),
        _resp("game_act", '{"command": "close chest"}'),
    ]
    assert (
        play_cli.main(
            ["--mock", "--tui=god"],
            settings_override=Settings(repo_root=tmp_path),
            llm_client=_FakeLLMClient(win_resps),
        )
        == 0
    )
    err_out = capsys.readouterr().err
    assert "MAP (Omniscient)" in err_out and "[@Kitchen]" in err_out

    # runner.main --tui=fow with mocked env_factory
    manifest = tmp_path / "eval" / "manifest.json"
    write_manifest([_spec("clean_easy_01", max_score=3)], manifest)
    out_shard = tmp_path / "results" / "runs" / "tui.jsonl"

    def _mock_factory(_s: GameSpec, _r: Path) -> TextGameEnv:
        return MockTextGameEnv.two_room_carrot_quest()

    rc_eval = runner.main(
        ["--game-ids", "clean_easy_01", "--tui=fow", "--out", str(out_shard)],
        settings_override=Settings(repo_root=tmp_path),
        llm_client=_FakeLLMClient(win_resps),
        env_factory=_mock_factory,
    )
    assert rc_eval == 0
    eval_err = capsys.readouterr().err
    assert "MAP (Fog of War)" in eval_err and "EP: 1/1" in eval_err

    # TuiRenderer TTY path + tui_logging_guard coverage
    class _FakeTTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    tty = _FakeTTY()
    with tui_logging_guard(True, stream=tty), TuiRenderer("fow", stream=tty) as tui:
        assert tui.mode == "fow"
    assert "\x1b[?1049h" in tty.getvalue() and "\x1b[?1049l" in tty.getvalue()
    assert sanitize_display_text("ok\x1b[31m!") == "ok!"


def test_modified_and_new_modules_respect_300_line_ceiling() -> None:
    """All new and modified source modules remain <= 300 lines per AGENTS.md."""
    paths = [
        Path("src/env/topology.py"),
        Path("src/env/mock_env.py"),
        Path("src/env/textworld_adapter.py"),
        Path("src/agent/ascii_map.py"),
        Path("src/agent/watch.py"),
        Path("src/agent/harness.py"),
        Path("src/agent/play_cli.py"),
    ]
    for path in paths:
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        assert line_count <= 300, f"{path} exceeded 300-line ceiling ({line_count} lines)"
