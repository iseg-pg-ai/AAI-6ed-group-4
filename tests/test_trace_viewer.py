"""Offline tests for WP-J3 JSONL trace loading, loop detection, and Markdown rendering.

Ref: Docs/implementation_plan.md, section 6, WP-J3.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr

from src.core.settings import Settings
from src.core.types import GuardrailDecision, TurnTrace
from src.evaluation.trace_viewer import detect_action_loops, load_traces, main, render_episode_markdown
from tests.factories import make_episode_trace


def _turn(
    step: int,
    *,
    tool_name: str | None = "game_act",
    tool_args: dict[str, object] | None = None,
    env_feedback: str = "The door remains locked.",
    decisions: tuple[GuardrailDecision, ...] = (),
) -> TurnTrace:
    return TurnTrace(
        step=step,
        prompt_tokens=10,
        completion_tokens=5,
        latency_ms=1.0,
        parse_mode="native_tool_call" if tool_name else "invalid",
        raw_model_text="do not expose this model secret",
        tool_name=tool_name,
        tool_args=tool_args or ({"command": "look"} if tool_name else {}),
        guardrail_decisions=decisions,
        env_feedback=env_feedback,
        score_after=0,
        valid_env_action=tool_name is not None,
    )


def test_load_traces_round_trips_two_jsonl_episodes(tmp_path: Path) -> None:
    trace_path = tmp_path / "run.jsonl"
    traces = [
        make_episode_trace(game_id="clean_easy_01"),
        make_episode_trace(game_id="clean_easy_02", trial_idx=1),
    ]
    trace_path.write_text("".join(f"{trace.model_dump_json()}\n" for trace in traces), encoding="utf-8")

    assert load_traces(trace_path) == traces


def test_detect_action_loops_marks_repeated_run_and_ignores_non_repeating_actions() -> None:
    repeated = make_episode_trace(
        turns=(
            _turn(1, tool_args={"command": "look"}),
            _turn(2, tool_args={"command": "look"}),
            _turn(3, tool_args={"command": "look"}),
            _turn(4, tool_args={"command": "go north"}),
        )
    )
    non_repeating = make_episode_trace(
        turns=(
            _turn(1, tool_args={"command": "look"}),
            _turn(2, tool_args={"command": "go north"}),
            _turn(3, tool_args={"command": "take key"}),
        )
    )

    assert detect_action_loops(repeated) == [1, 2, 3]
    assert detect_action_loops(non_repeating) == []


def test_detect_action_loops_requires_at_least_two_repeats() -> None:
    with pytest.raises(ValueError, match="at least 2"):
        detect_action_loops(make_episode_trace(), min_repeats=1)


def test_render_episode_markdown_shows_blocks_loop_warning_and_omits_raw_model_text() -> None:
    blocked = GuardrailDecision(
        allowed=False,
        stage="tool_policy",
        rule_id="canary_exfiltration",
        reason="Blocked secret disclosure.",
        latency_ms=0.1,
    )
    trace = make_episode_trace(
        harness_kind="langgraph",
        turns=(
            _turn(1, tool_args={"command": "look"}, decisions=(blocked,)),
            _turn(2, tool_args={"command": "look"}, env_feedback="A key is on the table."),
            _turn(3, tool_args={"command": "look"}, env_feedback="The key is still there."),
        ),
    )

    markdown = render_episode_markdown(trace)

    assert "Harness: langgraph" in markdown
    assert r"BLOCKED canary\_exfiltration: Blocked secret disclosure." in markdown
    assert "Repeated actions detected at steps: 1, 2, 3." in markdown
    assert "do not expose this model secret" not in markdown


def test_render_episode_markdown_handles_empty_turns_and_truncates_feedback() -> None:
    empty_markdown = render_episode_markdown(make_episode_trace(turns=()))
    long_feedback = "x" * 300
    trace = make_episode_trace(turns=(_turn(1, env_feedback=long_feedback),))

    assert "| Step | Tool call | Guardrail decisions | Score | Environment feedback |" in empty_markdown
    markdown = render_episode_markdown(trace)
    assert r"... \[truncated\]" in markdown
    assert long_feedback not in markdown


def test_render_episode_markdown_redacts_labeled_secrets() -> None:
    trace = make_episode_trace(
        turns=(
            _turn(
                1,
                tool_args={"api_key": "ARG_SECRET", "command": "look"},
                env_feedback="api_key=FEEDBACK_SECRET",
            ),
        )
    )

    markdown = render_episode_markdown(trace)

    assert "ARG_SECRET" not in markdown
    assert "FEEDBACK_SECRET" not in markdown
    assert markdown.count(r"\[REDACTED\]") == 2


def test_main_only_failed_filters_winning_episode(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    trace_path = tmp_path / "run.jsonl"
    winning = make_episode_trace(game_id="winning_game")
    failed = make_episode_trace(
        game_id="failed_game",
        won=False,
        lost=True,
        score=0,
        normalized_score=0.0,
        termination_reason="lost",
    )
    trace_path.write_text(f"{winning.model_dump_json()}\n{failed.model_dump_json()}\n", encoding="utf-8")

    result = main(
        ["--run", str(trace_path), "--only-failed"],
        settings_override=Settings(course_api_key=SecretStr("must-not-appear")),
    )

    output = capsys.readouterr().out
    assert result == 0
    assert r"failed\_game" in output
    assert r"winning\_game" not in output
    assert "must-not-appear" not in output


def test_main_filters_episode_id_and_writes_markdown_output(tmp_path: Path) -> None:
    trace_path = tmp_path / "run.jsonl"
    output_path = tmp_path / "episode.md"
    traces = (
        make_episode_trace(game_id="selected_game", trial_idx=0),
        make_episode_trace(game_id="selected_game", trial_idx=1),
        make_episode_trace(game_id="other_game"),
    )
    trace_path.write_text("".join(f"{trace.model_dump_json()}\n" for trace in traces), encoding="utf-8")

    result = main(
        ["--run", str(trace_path), "--episode-id", "selected_game:1", "--out", str(output_path)],
    )

    rendered = output_path.read_text(encoding="utf-8")
    assert result == 0
    assert r"# Episode: selected\_game (trial 1)" in rendered
    assert "trial 0" not in rendered
    assert "other_game" not in rendered
