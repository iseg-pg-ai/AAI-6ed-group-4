"""Response normalization helpers for OpenAI-compatible chat completions (WP-04).

Ref: Docs/implementation_plan.md, section 4, WP-04.
"""

from __future__ import annotations

from openai.types.chat import ChatCompletion
from pydantic import BaseModel, ConfigDict, Field

from src.core.types import NonBlankStr, ResolvedBackendTag


class NativeToolCall(BaseModel):
    """Normalized native OpenAI function tool call returned by an inference provider."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    name: str
    arguments_json: str
    call_id: str | None = None


class LLMResponse(BaseModel):
    """Immutable normalized inference response consumed by tool_parser.py and agents."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    content: str
    tool_calls: tuple[NativeToolCall, ...] = ()
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    latency_ms: float = Field(default=0.0, ge=0.0)
    model: NonBlankStr
    backend_tag: ResolvedBackendTag
    finish_reason: str | None = None
    reasoning_content: str | None = None


def _extract_reasoning_field(message: object) -> str | None:
    for attr in ("reasoning_content", "reasoning"):
        raw = getattr(message, attr, None)
        if isinstance(raw, str) and raw:
            return raw
    extra = getattr(message, "model_extra", None)
    if isinstance(extra, dict):
        for key in ("reasoning_content", "reasoning"):
            raw = extra.get(key)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if isinstance(raw, str) and raw:
                return raw
    return None


def extract_llm_response(
    response: ChatCompletion,
    *,
    model: str,
    backend_tag: ResolvedBackendTag,
    latency_ms: float,
) -> LLMResponse:
    """Normalize a ChatCompletion into an immutable LLMResponse."""
    choice = response.choices[0]
    message = choice.message
    extracted_calls: list[NativeToolCall] = []
    if message.tool_calls:
        for tc in message.tool_calls:
            if tc.type == "function":
                extracted_calls.append(
                    NativeToolCall(
                        name=tc.function.name or "",
                        arguments_json=tc.function.arguments or "",
                        call_id=tc.id,
                    )
                )

    prompt_tokens = 0
    completion_tokens = 0
    if response.usage is not None:
        raw_prompt = getattr(response.usage, "prompt_tokens", None)
        raw_comp = getattr(response.usage, "completion_tokens", None)
        if isinstance(raw_prompt, int) and not isinstance(raw_prompt, bool):
            prompt_tokens = max(0, raw_prompt)
        if isinstance(raw_comp, int) and not isinstance(raw_comp, bool):
            completion_tokens = max(0, raw_comp)

    return LLMResponse(
        content=message.content or "",
        tool_calls=tuple(extracted_calls),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        latency_ms=latency_ms,
        model=model,
        backend_tag=backend_tag,
        finish_reason=choice.finish_reason,
        reasoning_content=_extract_reasoning_field(message),
    )
