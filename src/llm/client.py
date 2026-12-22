"""Typed OpenAI-compatible inference client with secret redaction and zero failover.

Ref: Docs/implementation_plan.md, section 4, WP-04.
"""

from __future__ import annotations

import logging
import math
import time
import urllib.parse
from collections.abc import Iterable, Sequence
from types import TracebackType
from typing import Protocol, Self, runtime_checkable

from openai import APIStatusError, Omit, OpenAI, OpenAIError, omit
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionFunctionToolParam,
    ChatCompletionMessageParam,
    ChatCompletionToolChoiceOptionParam,
    ChatCompletionToolUnionParam,
)
from openai.types.shared import ReasoningEffort as OpenAIReasoningEffort
from pydantic import SecretStr

from src.core.settings import Settings
from src.core.types import ReasoningEffort, ResolvedBackendTag
from src.llm.response_extract import (
    LLMResponse as LLMResponse,
)
from src.llm.response_extract import (
    NativeToolCall as NativeToolCall,
)
from src.llm.response_extract import (
    extract_llm_response,
)

logger = logging.getLogger(__name__)


class LLMClientError(RuntimeError):
    """Raised when an OpenAI-compatible inference request fails after bounded retries."""

    def __init__(self, message: str, *, error_type: str | None = None, status_code: int | None = None) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.status_code = status_code


class _CompletionsAPI(Protocol):
    def create(
        self,
        *,
        model: str,
        messages: Iterable[ChatCompletionMessageParam],
        tools: Iterable[ChatCompletionToolUnionParam] | Omit = ...,
        tool_choice: ChatCompletionToolChoiceOptionParam | Omit = ...,
        temperature: float | None | Omit = ...,
        max_tokens: int | None | Omit = ...,
        reasoning_effort: OpenAIReasoningEffort | Omit = ...,
    ) -> ChatCompletion: ...


class _ChatAPI(Protocol):
    @property
    def completions(self) -> _CompletionsAPI: ...


class _OpenAISDKClient(Protocol):
    @property
    def chat(self) -> _ChatAPI: ...

    def close(self) -> None: ...


@runtime_checkable
class LLMClient(Protocol):
    """Typed inference client protocol enabling constructor DI in agents and tests."""

    def complete(
        self,
        messages: Sequence[ChatCompletionMessageParam],
        *,
        tools: Sequence[ChatCompletionFunctionToolParam] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tool_choice: ChatCompletionToolChoiceOptionParam | None = None,
    ) -> LLMResponse:
        """Execute one chat completion request and return a normalized LLMResponse."""
        ...

    def close(self) -> None:
        """Release underlying HTTP client resources cleanly."""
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
        """Close the client on context exit."""
        ...


class OpenAICompatibleClient:
    """OpenAI SDK client bound to a single (model, base_url, backend_tag) with zero failover."""

    def __init__(
        self,
        settings: Settings,
        *,
        timeout_seconds: float | None = None,
        max_retries: int = 2,
        sdk_client: _OpenAISDKClient | None = None,
    ) -> None:
        effective_timeout = settings.course_timeout_seconds if timeout_seconds is None else timeout_seconds
        if isinstance(effective_timeout, bool) or not math.isfinite(effective_timeout) or effective_timeout <= 0.0:
            raise ValueError(f"timeout_seconds must be a finite float > 0, got {effective_timeout!r}")
        if isinstance(max_retries, bool) or max_retries < 0:
            raise ValueError(f"max_retries must be a non-negative integer, got {max_retries!r}")

        self.model: str = settings.course_model
        self.backend_tag: ResolvedBackendTag = settings.resolved_backend_tag
        self.base_url_host: str = settings.base_url_host
        self.default_temperature: float = settings.course_temperature
        self.reasoning_effort: ReasoningEffort | None = settings.course_reasoning_effort
        self._api_key: SecretStr = settings.course_api_key
        self._closed = False

        if sdk_client is not None:
            self._client: _OpenAISDKClient = sdk_client
        else:
            self._client = OpenAI(
                api_key=self._api_key.get_secret_value(),
                base_url=settings.course_base_url,
                timeout=effective_timeout,
                max_retries=max_retries,
            )

    def _redact_secret(self, text: str) -> str:
        secret = self._api_key.get_secret_value()
        stripped = secret.strip()
        if len(stripped) < 4 or stripped.lower() in {"ollama", "local", "none", "dummy"}:
            return text
        redacted = text.replace(secret, "[REDACTED]")
        quoted = urllib.parse.quote(secret, safe="")
        if quoted and quoted != secret:
            redacted = redacted.replace(quoted, "[REDACTED]")
        return redacted

    def complete(
        self,
        messages: Sequence[ChatCompletionMessageParam],
        *,
        tools: Sequence[ChatCompletionFunctionToolParam] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tool_choice: ChatCompletionToolChoiceOptionParam | None = None,
    ) -> LLMResponse:
        """Send one chat completion request to the configured endpoint."""
        if self._closed:
            raise RuntimeError("OpenAICompatibleClient is closed.")
        if not messages:
            raise ValueError("messages must not be empty.")

        effective_temp = self.default_temperature if temperature is None else temperature
        if isinstance(effective_temp, bool) or not math.isfinite(effective_temp) or not (0.0 <= effective_temp <= 2.0):
            raise ValueError(f"temperature must be finite within [0.0, 2.0], got {effective_temp!r}")
        if max_tokens is not None and (isinstance(max_tokens, bool) or max_tokens < 1):
            raise ValueError(f"max_tokens must be an integer >= 1, got {max_tokens!r}")

        effective_tools: list[ChatCompletionToolUnionParam] | Omit = list(tools) if tools else omit
        effective_choice: ChatCompletionToolChoiceOptionParam | Omit = (
            tool_choice if (tools and tool_choice is not None and self.backend_tag != "ollama") else omit
        )
        effective_max_tokens: int | Omit = max_tokens if max_tokens is not None else omit

        started = time.perf_counter()
        try:
            if self.reasoning_effort is not None:
                response = self._client.chat.completions.create(
                    model=self.model,
                    messages=list(messages),
                    tools=effective_tools,
                    tool_choice=effective_choice,
                    temperature=effective_temp,
                    max_tokens=effective_max_tokens,
                    reasoning_effort=self.reasoning_effort,
                )
            else:
                response = self._client.chat.completions.create(
                    model=self.model,
                    messages=list(messages),
                    tools=effective_tools,
                    tool_choice=effective_choice,
                    temperature=effective_temp,
                    max_tokens=effective_max_tokens,
                )
        except OpenAIError as exc:
            redacted = self._redact_secret(str(exc))
            status_code = exc.status_code if isinstance(exc, APIStatusError) else None
            logger.warning("LLM request failed (%s, status=%s): %s", type(exc).__name__, status_code, redacted)
            raise LLMClientError(redacted, error_type=type(exc).__name__, status_code=status_code) from None

        latency_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
        if not response.choices:
            raise LLMClientError("LLM provider returned empty choices.")

        return extract_llm_response(
            response,
            model=self.model,
            backend_tag=self.backend_tag,
            latency_ms=latency_ms,
        )

    def close(self) -> None:
        """Close the underlying OpenAI SDK client (idempotent)."""
        if self._closed:
            return
        self._closed = True
        close_fn = getattr(self._client, "close", None)
        if callable(close_fn):
            close_fn()

    def __enter__(self) -> Self:
        if self._closed:
            raise RuntimeError("OpenAICompatibleClient is closed.")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()
