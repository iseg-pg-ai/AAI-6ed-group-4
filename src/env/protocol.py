"""Typed TextWorld environment protocol isolating C-extension internals.

Ref: Docs/implementation_plan.md, section 3, WP-01.
"""

from __future__ import annotations

from types import TracebackType
from typing import Protocol, Self, runtime_checkable

from src.core.types import EnvObservation


@runtime_checkable
class TextGameEnv(Protocol):
    """Typed interface isolating the agent loop from TextWorld C-extension internals."""

    def reset(self) -> EnvObservation:
        """Reset the environment to its initial state and return step-0 observation."""
        ...

    def step(self, command: str) -> EnvObservation:
        """Execute one text command and return the updated observation."""
        ...

    def close(self) -> None:
        """Release interpreter resources cleanly."""
        ...

    def __enter__(self) -> Self:
        """Enter context manager scope."""
        ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool | None:
        """Close the environment on context exit."""
        ...
