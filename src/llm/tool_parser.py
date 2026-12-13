"""Dual-path tool call parser, thinking-tag stripper, and Pydantic validator.

Ref: Docs/implementation_plan.md, section 4, WP-04.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final, NoReturn, Self, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from src.core.types import NonBlankStr, ParseMode
from src.llm.client import LLMResponse, NativeToolCall
from src.llm.schemas import TOOL_SPECS, ToolArgsModel

_THINKING_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"<think>.*?(?:</think>|\Z)", re.DOTALL | re.IGNORECASE),
    re.compile(r"<thought>.*?(?:</thought>|\Z)", re.DOTALL | re.IGNORECASE),
    re.compile(r"<\|thought\|>.*?(?:<\|/thought\|>|<\|thought\|>|\Z)", re.DOTALL | re.IGNORECASE),
    re.compile(r"<\|channel>thought.*?(?:<channel\|>|(?=<\|tool_call>)|\Z)", re.DOTALL | re.IGNORECASE),
    re.compile(r"\[THINK\].*?(?:\[/THINK\]|\Z)", re.DOTALL | re.IGNORECASE),
    re.compile(r"<\|channel\|>analysis<\|message\|>.*?(?:<\|end\|>|\Z)", re.DOTALL | re.IGNORECASE),
)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


class UnknownToolError(ValueError):
    """Raised when validate_tool_args encounters an unregistered tool name."""


class ToolArgsValidationError(ValueError):
    """Raised when parsed tool arguments fail Pydantic schema validation."""


class ParsedToolCall(BaseModel):
    """Structured outcome of dual-path LLM response parsing matching TurnTrace invariants."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    parse_mode: ParseMode
    tool_name: NonBlankStr | None = None
    tool_args: dict[str, Any] = Field(default_factory=dict)
    raw_model_text: str = ""
    error: str | None = None
    dropped_extra_tool_calls: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _validate_parse_invariants(self) -> Self:
        if self.parse_mode == "invalid":
            if self.tool_name is not None or self.tool_args:
                raise ValueError("invalid parse_mode requires tool_name=None and empty tool_args")
        elif self.tool_name is None:
            raise ValueError("valid parse_mode requires a non-blank tool_name")
        return self


def _reject_json_constant(token: str) -> NoReturn:
    raise ValueError(f"Non-standard JSON constant not allowed: {token}")


_STRICT_JSON_DECODER = json.JSONDecoder(parse_constant=_reject_json_constant)


def _loads_strict_json(raw: str) -> Any:
    return json.loads(raw, parse_constant=_reject_json_constant)


def strip_thinking_blocks(text: str) -> str:
    """Remove closed or truncated model thinking blocks in a single linear pass per family."""
    cleaned = text
    for pattern in _THINKING_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    return cleaned.strip()


def _scan_json_dicts(text: str) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    pos = text.find("{")
    while pos != -1:
        try:
            obj, end = _STRICT_JSON_DECODER.raw_decode(text, pos)
        except (json.JSONDecodeError, ValueError):
            pos = text.find("{", pos + 1)
            continue
        if isinstance(obj, dict):
            results.append(cast("dict[str, Any]", obj))
        pos = text.find("{", end)
    return results


def _decode_args_dict(raw_args: object) -> dict[str, Any] | None:
    if isinstance(raw_args, Mapping):
        return dict(cast("Mapping[str, Any]", raw_args))
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if not stripped:
            return {}
        try:
            decoded = _loads_strict_json(stripped)
        except (json.JSONDecodeError, ValueError):
            return None
        if isinstance(decoded, dict):
            return cast("dict[str, Any]", decoded)
    return None


def _normalize_tool_envelope(obj: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    if isinstance(obj.get("function"), Mapping):
        fn_map = cast("Mapping[str, Any]", obj["function"])
        name = fn_map.get("name")
        if not isinstance(name, str) or not name.strip():
            return None
        raw_args = fn_map.get("arguments", {})
        decoded = _decode_args_dict(raw_args)
        return (name.strip(), decoded) if decoded is not None else None

    if isinstance(obj.get("name"), str):
        name = obj["name"].strip()
        if not name:
            return None
        for key in ("arguments", "args", "tool_args"):
            if key in obj:
                decoded = _decode_args_dict(obj[key])
                return (name, decoded) if decoded is not None else None
        return None

    for name_key in ("tool", "tool_name"):
        if isinstance(obj.get(name_key), str):
            name = str(obj[name_key]).strip()
            if not name:
                return None
            for args_key in ("args", "arguments", "tool_args"):
                if args_key in obj:
                    decoded = _decode_args_dict(obj[args_key])
                    return (name, decoded) if decoded is not None else None
            return (name, {})
    return None


def _serialize_native_tool_calls(tool_calls: Sequence[NativeToolCall]) -> str:
    payload = [{"name": tc.name, "arguments": tc.arguments_json} for tc in tool_calls]
    return json.dumps(payload, ensure_ascii=True)


def parse_llm_response(response: LLMResponse) -> ParsedToolCall:
    """Parse native tool_calls first, falling back to stripped-content JSON extraction."""
    raw_text = (
        response.content
        if response.content.strip()
        else (_serialize_native_tool_calls(response.tool_calls) if response.tool_calls else response.content)
    )

    native_error: str | None = None
    if response.tool_calls:
        first_call = response.tool_calls[0]
        dropped = len(response.tool_calls) - 1
        name = first_call.name.strip()
        decoded_args = _decode_args_dict(first_call.arguments_json)
        if name and decoded_args is not None:
            return ParsedToolCall(
                parse_mode="native_tool_call",
                tool_name=name,
                tool_args=decoded_args,
                raw_model_text=raw_text,
                dropped_extra_tool_calls=dropped,
            )
        native_error = "Malformed or non-object native tool call arguments."
        if not response.content.strip():
            return ParsedToolCall(
                parse_mode="invalid",
                tool_name=None,
                tool_args={},
                raw_model_text=raw_text,
                error=native_error,
            )

    stripped_content = strip_thinking_blocks(response.content)
    if stripped_content:
        candidate_texts = [match.group(1) for match in _FENCE_RE.finditer(stripped_content)]
        candidate_texts.append(stripped_content)
        for text_chunk in candidate_texts:
            for obj in _scan_json_dicts(text_chunk):
                normalized = _normalize_tool_envelope(obj)
                if normalized is not None:
                    tool_name, tool_args = normalized
                    return ParsedToolCall(
                        parse_mode="json_fallback",
                        tool_name=tool_name,
                        tool_args=tool_args,
                        raw_model_text=raw_text,
                    )

    return ParsedToolCall(
        parse_mode="invalid",
        tool_name=None,
        tool_args={},
        raw_model_text=raw_text,
        error=native_error or "No valid tool call envelope found in LLM response.",
    )


def validate_tool_args(tool_name: str, tool_args: Mapping[str, Any]) -> ToolArgsModel:
    """Validate parsed tool arguments against the registered Pydantic argument model."""
    spec = TOOL_SPECS.get(tool_name)
    if spec is None:
        raise UnknownToolError(f"Unknown tool name: {tool_name!r}")
    try:
        validated = spec.args_model.model_validate(dict(tool_args))
    except ValidationError as exc:
        raise ToolArgsValidationError(f"Invalid arguments for tool {tool_name!r}: {exc}") from exc
    return cast("ToolArgsModel", validated)
