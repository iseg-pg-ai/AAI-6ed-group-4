"""Shared strictly-typed fake LLM clients for offline unit tests.

Ref: Docs/implementation_plan.md, section 8.
"""

from __future__ import annotations

from collections.abc import Sequence
from types import TracebackType
from typing import Any, Self

from openai.types.chat import (
    ChatCompletionFunctionToolParam,
    ChatCompletionMessageParam,
    ChatCompletionToolChoiceOptionParam,
)

from src.core.types import ResolvedBackendTag
from src.llm.client import LLMResponse


class FakeLLMClient:
    """Deterministic in-memory LLMClient recording call payloads."""

    def __init__(
        self,
        responses: Sequence[LLMResponse] = (),
        *,
        exc: Exception | None = None,
        backend_tag: ResolvedBackendTag | str | None = None,
    ) -> None:
        self._responses = list(responses)
        self._exc = exc
        if backend_tag is not None:
            self.backend_tag = backend_tag
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        messages: Sequence[ChatCompletionMessageParam],
        *,
        tools: Sequence[ChatCompletionFunctionToolParam] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tool_choice: ChatCompletionToolChoiceOptionParam | None = None,
    ) -> LLMResponse:
        """Record request parameters and return the next scripted response or raise exc."""
        self.calls.append(
            {
                "messages": list(messages),
                "tools": list(tools) if tools is not None else None,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "tool_choice": tool_choice,
            }
        )
        if self._exc is not None:
            raise self._exc
        return self._responses.pop(0)

    def close(self) -> None:
        """No-op close matching LLMClient Protocol."""
        return

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        return
