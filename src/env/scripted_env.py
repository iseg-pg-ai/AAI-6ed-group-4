"""Fixed-sequence pure-Python TextGameEnv for deterministic unit tests.

Ref: Docs/implementation_plan.md, section 4, WP-02.
"""

from __future__ import annotations

from collections.abc import Sequence
from types import TracebackType
from typing import Self

from src.core.types import EnvObservation


class ScriptedTextGameEnv:
    """Fixed-sequence TextGameEnv returning pre-built EnvObservation steps."""

    def __init__(self, observations: Sequence[EnvObservation]) -> None:
        if not observations:
            raise ValueError("ScriptedTextGameEnv requires at least one EnvObservation.")
        self._observations = tuple(observations)
        self._index = 0
        self._is_reset = self._done = self._closed = False
        self._command_history: list[str] = []

    @property
    def command_history(self) -> tuple[str, ...]:
        """Commands submitted since the most recent reset()."""
        return tuple(self._command_history)

    def reset(self) -> EnvObservation:
        """Reset playback to the first observation and clear command_history."""
        if self._closed:
            raise RuntimeError("ScriptedTextGameEnv is closed.")
        self._index = 0
        self._is_reset = True
        self._command_history.clear()
        obs = self._observations[0]
        self._done = obs.done
        return obs

    def step(self, command: str) -> EnvObservation:
        """Advance to the next scripted observation after validating lifecycle guards."""
        if self._closed or not self._is_reset or self._done or self._index + 1 >= len(self._observations):
            raise RuntimeError("ScriptedTextGameEnv cannot step in its current state.")
        self._command_history.append(command)
        self._index += 1
        obs = self._observations[self._index]
        self._done = obs.done
        return obs

    def close(self) -> None:
        """Mark the scripted environment closed (idempotent)."""
        self._closed = True

    def __enter__(self) -> Self:
        if self._closed:
            raise RuntimeError("ScriptedTextGameEnv is closed.")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()
