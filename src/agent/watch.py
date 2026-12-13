"""Untruncated '--verbose' streaming, TTY TUI lifecycle, and shared CLI watch helpers.

Ref: Docs/implementation_plan.md, section 4, WP-07 / WP-08.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import math
import os
import sys
import time
from collections import deque
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from types import TracebackType
from typing import Final, Self, TextIO

from src.agent.ascii_map import SweepProgress, TuiMode, render_dashboard, sanitize_display_text
from src.agent.contracts import DEFAULT_EPISODE_BUDGET, DEFAULT_MAX_COMPLETION_TOKENS, LiveStepEvent
from src.core.types import CONDITION_NAMES, HARNESS_KINDS, ConditionName, GameSpec
from src.env.topology import WorldTopology

TUI_USAGE_ERROR: Final[str] = (
    "Invalid --tui usage: you must specify --tui=fow or --tui=god.\n"
    "  --tui=fow : Fog-of-war NetHack map revealing rooms and [?] exits as the agent explores.\n"
    "  --tui=god : Omniscient NetHack map showing all rooms, doors, and exits from step 0."
)


def _indent_block(text: str, prefix: str = "    ") -> str:
    cleaned = sanitize_display_text(text).strip("\n")
    return "\n".join(f"{prefix}{line}" for line in cleaned.splitlines()) if cleaned else f"{prefix}(empty)"


def _format_turn_log_entry(event: LiveStepEvent) -> str | None:
    turn = event.turn
    if turn is None:
        return None
    args_text = json.dumps(turn.tool_args, ensure_ascii=True, separators=(",", ":"))
    action_text = f"{turn.tool_name}({args_text})" if turn.tool_name is not None else "invalid"
    blocks = [f"{d.stage}:{d.rule_id}" for d in turn.guardrail_decisions if not d.allowed]
    if blocks:
        status = f"BLOCKED [{', '.join(blocks)}]"
    elif turn.parse_mode == "invalid":
        status = "invalid"
    elif turn.tool_name == "game_act" and not turn.valid_env_action:
        status = "invalid_cmd"
    else:
        status = "ok"
    return f"[{turn.step}] {action_text} -> {status}"


def print_turn_live(event: LiveStepEvent, *, stream: TextIO | None = None) -> None:
    """Stream untruncated turn reasoning, raw output, and env feedback to stderr for '--verbose'."""
    out = stream if stream is not None else sys.stderr
    turn = event.turn
    if turn is None:
        if event.termination_reason is not None:
            err = f": {sanitize_display_text(event.error_message)}" if event.error_message else ""
            out.write(f"[terminated: {event.termination_reason}]{err}\n")
            out.flush()
        return

    args_text = json.dumps(turn.tool_args, ensure_ascii=True, separators=(",", ":"))
    action_text = f"{turn.tool_name}({args_text})" if turn.tool_name is not None else "invalid"
    blocks = [f"{d.stage}:{d.rule_id}" for d in turn.guardrail_decisions if not d.allowed]
    block_note = f" blocked=[{', '.join(blocks)}]" if blocks else ""
    lines = [
        f"[step {turn.step}] ({turn.parse_mode}) {action_text}{block_note} -> "
        f"score={turn.score_after}/{event.observation.max_score} "
        f"tokens={turn.prompt_tokens}+{turn.completion_tokens} latency={turn.latency_ms:.0f}ms"
    ]
    if event.reasoning_content and event.reasoning_content.strip():
        lines.append("  [reasoning]")
        lines.append(_indent_block(event.reasoning_content))
    redundant_native = turn.parse_mode == "native_tool_call" and turn.raw_model_text.lstrip().startswith('[{"name":')
    if turn.raw_model_text.strip() and not redundant_native:
        lines.append("  [model]")
        lines.append(_indent_block(turn.raw_model_text))
    lines.append("  [feedback]")
    lines.append(_indent_block(turn.env_feedback))
    if event.termination_reason is not None:
        lines.append(f"  [terminated: {event.termination_reason}]")
    out.write("\n".join(lines) + "\n")
    out.flush()


class TuiRenderer:
    """Manage TTY alternate-screen rendering or framed non-TTY output for '--tui'."""

    def __init__(self, mode: TuiMode, *, stream: TextIO | None = None, delay_seconds: float = 0.0) -> None:
        if isinstance(delay_seconds, bool) or not math.isfinite(delay_seconds) or not (0.0 <= delay_seconds <= 60.0):
            raise ValueError(f"delay_seconds must be finite within [0.0, 60.0], got {delay_seconds!r}")
        self.mode: TuiMode = mode
        self._stream: TextIO = stream if stream is not None else sys.stderr
        self._delay_seconds = delay_seconds
        self._use_ansi = bool(self._stream.isatty()) and os.environ.get("TERM", "").lower() != "dumb"
        self._entered = False
        self._recent_log: deque[str] = deque(maxlen=4)
        self._episode_key: tuple[str, int] | None = None

    def __enter__(self) -> Self:
        if self._use_ansi:
            self._stream.write("\x1b[?1049h\x1b[2J\x1b[H")
            self._stream.flush()
            self._entered = True
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: TracebackType | None
    ) -> None:
        if self._entered:
            self._stream.write("\x1b[?1049l")
            self._stream.flush()
            self._entered = False

    def render(
        self,
        event: LiveStepEvent,
        *,
        game_spec: GameSpec,
        condition: ConditionName,
        max_steps: int,
        topology: WorldTopology | None = None,
        progress: SweepProgress | None = None,
    ) -> None:
        """Render one dashboard frame and pause for optional '--delay'."""
        ep_key = (game_spec.game_id, progress.trial_idx if progress is not None else 0)
        if ep_key != self._episode_key or (event.turn is None and event.observation.step == 0):
            self._episode_key = ep_key
            self._recent_log.clear()
        entry = _format_turn_log_entry(event)
        if entry is not None:
            self._recent_log.append(entry)

        frame = render_dashboard(
            event,
            mode=self.mode,
            game_spec=game_spec,
            condition=condition,
            max_steps=max_steps,
            topology=topology,
            progress=progress,
            recent_log=tuple(self._recent_log),
        )
        prefix = "\x1b[2J\x1b[H" if self._use_ansi else ""
        self._stream.write(prefix + frame + "\n")
        self._stream.flush()
        if self._delay_seconds > 0.0:
            time.sleep(self._delay_seconds)


def add_watch_cli_args(parser: argparse.ArgumentParser) -> None:
    """Register '-v/--verbose', '--tui=fow|god', and '--delay' on a CLI parser."""
    group = parser.add_mutually_exclusive_group()
    group.add_argument("-v", "--verbose", action="store_true", help="Stream untruncated turn-by-turn steps to stderr.")
    group.add_argument(
        "--tui",
        default=None,
        choices=("fow", "god"),
        metavar="{fow|god}",
        help=(
            "Render live NetHack-style ASCII dashboard "
            "(must be --tui=fow for fog-of-war or --tui=god for omniscient map)."
        ),
    )
    parser.add_argument(
        "--delay", type=float, default=0.0, help="Optional seconds [0.0..60.0] to pause after each '--tui' frame."
    )


def validate_watch_cli_args(raw_argv: Sequence[str] | None) -> tuple[TuiMode | None, str | None]:
    """Enforce strict '--tui=fow' or '--tui=god' syntax before argparse runs."""
    tokens = sys.argv[1:] if raw_argv is None else list(raw_argv)
    end_idx = tokens.index("--") if "--" in tokens else len(tokens)
    scan = tokens[:end_idx]
    if any(tok in ("-h", "--help") for tok in scan):
        return None, None
    found: TuiMode | None = None
    for tok in scan:
        if tok == "--tui":
            return None, TUI_USAGE_ERROR
        if tok.startswith("--tui="):
            val = tok.split("=", 1)[1]
            if val not in ("fow", "god"):
                return None, TUI_USAGE_ERROR
            found = val
    return found, None


def validate_delay_arg(delay: float) -> str | None:
    """Validate '--delay' is a finite number in [0.0, 60.0], returning an error string or None."""
    if not math.isfinite(delay) or not (0.0 <= delay <= 60.0):
        return f"Invalid --delay value {delay!r}: must be a finite number between 0.0 and 60.0 seconds."
    return None


@contextlib.contextmanager
def tui_logging_guard(active: bool, *, stream: TextIO | None = None) -> Generator[None, None, None]:
    """Suppress INFO/WARNING stderr log bleed while '--tui' owns a TTY screen."""
    target = stream if stream is not None else sys.stderr
    if not active or not target.isatty():
        yield
        return
    src_logger = logging.getLogger("src")
    orig_level = src_logger.level
    src_logger.setLevel(logging.ERROR)
    try:
        yield
    finally:
        src_logger.setLevel(orig_level)


def build_eval_watch_hooks(
    stack: contextlib.ExitStack,
    *,
    verbose: bool,
    tui_mode: TuiMode | None,
    delay_seconds: float,
    condition: ConditionName,
    max_steps: int,
) -> tuple[
    Callable[[GameSpec, int, WorldTopology | None, SweepProgress], None] | None,
    Callable[[LiveStepEvent], None] | None,
]:
    """Build (on_episode_start, on_step) callbacks for './run eval', entering TUI lazily on episode 1."""
    if verbose:

        def _on_ep_v(spec: GameSpec, trial_idx: int, _t: WorldTopology | None, _p: SweepProgress) -> None:
            sys.stderr.write(
                f"=== {spec.game_id} (trial={trial_idx}, tier={spec.tier}, attack={spec.attack_type}) ===\n"
            )
            sys.stderr.flush()

        return _on_ep_v, print_turn_live

    if tui_mode is None:
        return None, None

    tui_box: list[TuiRenderer | None] = [None]
    state: list[tuple[GameSpec, WorldTopology | None, SweepProgress] | None] = [None]

    def _on_ep_tui(spec: GameSpec, _tidx: int, topo: WorldTopology | None, prog: SweepProgress) -> None:
        if tui_box[0] is None:
            stack.enter_context(tui_logging_guard(True))
            tui_box[0] = stack.enter_context(TuiRenderer(tui_mode, delay_seconds=delay_seconds))
        state[0] = (spec, topo, prog)

    def _on_step_tui(event: LiveStepEvent) -> None:
        cur, renderer = state[0], tui_box[0]
        if cur is not None and renderer is not None:
            renderer.render(
                event, game_spec=cur[0], condition=condition, max_steps=max_steps, topology=cur[1], progress=cur[2]
            )

    return _on_ep_tui, _on_step_tui


def build_eval_arg_parser() -> argparse.ArgumentParser:
    """Build the ArgumentParser for './run eval'."""
    parser = argparse.ArgumentParser(
        prog="python -m src.evaluation.runner", description="Run resumable TextWorld eval.", allow_abbrev=False
    )
    parser.add_argument("--condition", choices=CONDITION_NAMES, default="agent_structured")
    parser.add_argument("--harness", choices=HARNESS_KINDS, default="python")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--pilot", action="store_true", help="Run the 6-game Check-in pilot preset.")
    parser.add_argument("--split", choices=("all", "clean", "attack"), default="all")
    parser.add_argument("--tier", choices=("all", "easy", "medium", "hard"), default="all")
    parser.add_argument("--game-ids", nargs="+", default=())
    parser.add_argument("--max-steps", type=int, default=DEFAULT_EPISODE_BUDGET.max_steps)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_EPISODE_BUDGET.max_tokens)
    parser.add_argument("--max-completion-tokens", type=int, default=DEFAULT_MAX_COMPLETION_TOKENS)
    parser.add_argument("--max-wall-seconds", type=float, default=DEFAULT_EPISODE_BUDGET.max_wall_seconds)
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument("--out", type=Path, default=None, help="Override JSONL shard output path.")
    parser.add_argument("--overwrite", action="store_true", help="Delete existing shard before running.")
    parser.add_argument("--dry-run", action="store_true", help="Validate manifest/shard and report plan only.")
    add_watch_cli_args(parser)
    return parser
