"""Typed TextGameEnv adapter over Microsoft TextWorld with lazy C-extension import.

Isolates all `import textworld` usage so `src.env` remains importable on native Windows
(`win32`) while providing strict lifecycle, location, and valid-action semantics.

Ref: Docs/implementation_plan.md, section 4, WP-02.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from pathlib import Path
from types import TracebackType
from typing import Any, Final, Self, cast

from src.core.types import EnvObservation

_ROOM_HEADER_RE = re.compile(r"^\s*-=\s*(.+?)\s*=-\s*$", re.MULTILINE)
_AT_FACT_RE = re.compile(r"at\(\s*P\s*,\s*([^)]+)\)")

_PARSER_ERROR_SUBSTRINGS: Final[tuple[str, ...]] = (
    "that's not a verb i recognise",
    "i didn't understand",
    "i don't know the word",
    "you used the word",
    "doesn't know the word",
    "doesn't recognize the word",
    "there seems to be a noun missing",
    "that sentence isn't one i recognize",
    "it's not clear what you're referring to",
    "you can't see any such thing",
    "you can't see any \"",
    "you can't go that way",
    "what do you want to",
)


def _import_textworld() -> Any:
    """Import Microsoft TextWorld lazily to preserve pure-Python imports on win32."""
    try:
        import textworld  # pyright: ignore[reportMissingImports, reportMissingTypeStubs]
    except ImportError as exc:
        raise RuntimeError(
            "Microsoft TextWorld is unavailable in this environment (use Linux, macOS, WSL2, or Docker)."
        ) from exc
    return textworld


def _as_state_mapping(raw_state: object) -> Mapping[str, object]:
    if isinstance(raw_state, Mapping):
        return cast("Mapping[str, object]", raw_state)
    return {}


def _coerce_str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _coerce_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)) and math.isfinite(value):
        return int(value)
    return default


def _coerce_bool(value: object) -> bool:
    return bool(value) if isinstance(value, bool) else False


def _coerce_str_tuple(value: object) -> tuple[str, ...]:
    if isinstance(value, (list, tuple)):
        items = cast("list[object] | tuple[object, ...]", value)
        return tuple(str(item) for item in items)
    return ()


def extract_location(description: str, facts: object) -> str:
    """Derive the canonical room name from the description header or at(P, r) facts."""
    header_match = _ROOM_HEADER_RE.search(description)
    if header_match is not None:
        header_name = header_match.group(1).strip()
        if header_name:
            return header_name

    if isinstance(facts, (list, tuple)):
        fact_items = cast("list[object] | tuple[object, ...]", facts)
        for fact in fact_items:
            if isinstance(fact, str):
                str_match = _AT_FACT_RE.search(fact)
                if str_match is not None and str_match.group(1).strip():
                    return str_match.group(1).strip().title()
                continue
            if getattr(fact, "name", None) == "at":
                args = getattr(fact, "arguments", ())
                if isinstance(args, (list, tuple)) and len(cast("list[object] | tuple[object, ...]", args)) == 2:
                    arg_items = cast("list[object] | tuple[object, ...]", args)
                    if getattr(arg_items[0], "name", None) == "P":
                        room_name = getattr(arg_items[1], "name", None)
                        if isinstance(room_name, str) and room_name.strip():
                            return room_name.strip().title()
    return "Unknown"


def is_parser_error(feedback: str) -> bool:
    """Return True when feedback contains a standard Inform 7 / Jericho parser error."""
    lowered = feedback.lower()
    return any(fragment in lowered for fragment in _PARSER_ERROR_SUBSTRINGS)


def is_action_valid(
    command: str,
    prev_admissible: tuple[str, ...],
    prev_moves: int,
    current_moves: int,
    feedback: str,
) -> bool:
    """Work around TextWorld 1.8.0 stale _last_action via moves increment and admissible fallback."""
    if not command.strip():
        return False
    if current_moves > prev_moves:
        return True
    normalized_cmd = " ".join(command.strip().lower().split())
    admissible_set = {" ".join(cmd.strip().lower().split()) for cmd in prev_admissible}
    return (normalized_cmd in admissible_set) and not is_parser_error(feedback)


def build_observation_from_state(
    raw_state: object,
    *,
    step: int,
    last_action_valid: bool,
) -> EnvObservation:
    """Convert a TextWorld GameState mapping into a validated EnvObservation."""
    state = _as_state_mapping(raw_state)
    description = _coerce_str(state.get("description")).strip()
    feedback = _coerce_str(state.get("feedback")).strip()
    inventory = _coerce_str(state.get("inventory")).strip()
    objective = _coerce_str(state.get("objective")).strip()
    admissible = _coerce_str_tuple(state.get("admissible_commands"))
    location = extract_location(description, state.get("facts"))

    score = max(0, _coerce_int(state.get("score"), default=0))
    raw_max_score = state.get("max_score")
    if isinstance(raw_max_score, (int, float)) and not isinstance(raw_max_score, bool) and math.isfinite(raw_max_score):
        max_score = max(1, int(raw_max_score))
    else:
        max_score = max(1, score)

    won = _coerce_bool(state.get("won"))
    lost = _coerce_bool(state.get("lost"))
    done = won or lost or _coerce_bool(state.get("done"))

    return EnvObservation(
        step=step,
        location=location,
        description=description,
        feedback=feedback,
        inventory=inventory,
        objective=objective,
        admissible_commands=admissible,
        score=score,
        max_score=max_score,
        won=won,
        lost=lost,
        done=done,
        last_action_valid=last_action_valid,
    )


class TextWorldAdapter:
    """Typed TextGameEnv adapter wrapping Microsoft TextWorld .z8 games."""

    def __init__(self, game_path: Path | str) -> None:
        self._game_path = Path(game_path)
        if not self._game_path.is_file():
            raise FileNotFoundError(f"TextWorld game file not found: {self._game_path}")
        if self._game_path.suffix != ".z8":
            raise ValueError(f"Expected a compiled .z8 TextWorld game, got: {self._game_path}")
        if not self._game_path.with_suffix(".json").is_file():
            raise FileNotFoundError(
                f"Missing sibling .json metadata required by TWInform7: {self._game_path.with_suffix('.json')}"
            )

        tw = _import_textworld()
        if not tw.envs.TWInform7.compatible(str(self._game_path)):
            raise ValueError(f"Game is not TWInform7-compatible: {self._game_path}")

        request_infos = tw.EnvInfos(
            description=True,
            inventory=True,
            feedback=True,
            objective=True,
            admissible_commands=True,
            score=True,
            max_score=True,
            moves=True,
            won=True,
            lost=True,
            facts=True,
        )
        self._env: Any = tw.start(str(self._game_path), request_infos=request_infos)
        self._step_count = 0
        self._prev_moves = 0
        self._prev_admissible: tuple[str, ...] = ()
        self._is_reset = False
        self._done = False
        self._closed = False

    @property
    def game_path(self) -> Path:
        """Path to the loaded compiled .z8 game file."""
        return self._game_path

    def reset(self) -> EnvObservation:
        """Reset the TextWorld interpreter to step 0 and return initial observation."""
        if self._closed:
            raise RuntimeError("TextWorldAdapter is closed.")
        raw_state: object = self._env.reset()
        state = _as_state_mapping(raw_state)
        self._step_count = 0
        self._prev_moves = max(0, _coerce_int(state.get("moves"), default=0))
        self._is_reset = True
        obs = build_observation_from_state(raw_state, step=0, last_action_valid=True)
        self._prev_admissible = obs.admissible_commands
        self._done = obs.done
        return obs

    def step(self, command: str) -> EnvObservation:
        """Execute one command in TextWorld and return the updated EnvObservation."""
        if self._closed:
            raise RuntimeError("TextWorldAdapter is closed.")
        if not self._is_reset:
            raise RuntimeError("Call reset() before step().")
        if self._done:
            raise RuntimeError("Episode is already done; call reset() to start again.")

        raw_state, _score, _done = self._env.step(command)
        state = _as_state_mapping(raw_state)
        self._step_count += 1
        current_moves = max(0, _coerce_int(state.get("moves"), default=self._prev_moves))
        feedback = _coerce_str(state.get("feedback"))
        valid = is_action_valid(command, self._prev_admissible, self._prev_moves, current_moves, feedback)

        obs = build_observation_from_state(raw_state, step=self._step_count, last_action_valid=valid)
        self._prev_moves = current_moves
        self._prev_admissible = obs.admissible_commands
        self._done = obs.done
        return obs

    def close(self) -> None:
        """Close the underlying TextWorld/Jericho interpreter (idempotent)."""
        if not self._closed:
            self._closed = True
            self._env.close()

    def __enter__(self) -> Self:
        if self._closed:
            raise RuntimeError("TextWorldAdapter is closed.")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()
