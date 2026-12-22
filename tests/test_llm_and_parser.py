"""Offline unit and property tests for WP-04 LLM schemas, client, and dual-path parser.

Ref: Docs/implementation_plan.md, section 4, WP-04.
"""

from __future__ import annotations

import logging
import urllib.parse
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from hypothesis import given
from hypothesis import strategies as st
from openai import APIStatusError, Omit, omit
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionMessage,
    ChatCompletionMessageCustomToolCall,
    ChatCompletionMessageFunctionToolCall,
    ChatCompletionMessageParam,
    ChatCompletionToolChoiceOptionParam,
    ChatCompletionToolUnionParam,
)
from openai.types.chat.chat_completion import Choice
from openai.types.chat.chat_completion_message_custom_tool_call import Custom
from openai.types.chat.chat_completion_message_function_tool_call import Function
from openai.types.completion_usage import CompletionUsage
from openai.types.shared import ReasoningEffort as OpenAIReasoningEffort
from pydantic import BaseModel, SecretStr, ValidationError

from src.core.settings import Settings
from src.core.types import FileQAReportArgs, GameActArgs, QuitEpisodeArgs, TurnTrace, UpdateNotesArgs
from src.llm import (
    TOOL_SPECS,
    LLMClient,
    LLMClientError,
    LLMResponse,
    NativeToolCall,
    OpenAICompatibleClient,
    ParsedToolCall,
    ToolArgsValidationError,
    UnknownToolError,
    build_openai_tools,
    build_tool_schema,
    format_tool_schemas_for_prompt,
    parse_llm_response,
    sanitize_gemini_schema,
    strip_thinking_blocks,
    validate_tool_args,
)


def test_schemas_preserve_property_names_and_sanitize_by_backend() -> None:
    """Schemas keep property names like 'title'/'default' while stripping Gemini keywords."""

    class _NoForbidModel(BaseModel):
        title: str
        default: str

    llama_schema = build_tool_schema(_NoForbidModel, backend_tag="llama.cpp")
    assert llama_schema["additionalProperties"] is False
    assert "title" not in llama_schema
    assert set(llama_schema["properties"]) == {"title", "default"}

    raw_with_keywords: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Root",
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "title": {"type": "string", "title": "Title", "minLength": 1, "default": "x"},
            "default": {"type": "string", "maxLength": 10},
        },
        "required": ["title", "default"],
    }
    snapshot = dict(raw_with_keywords)
    gemini_schema = sanitize_gemini_schema(raw_with_keywords)
    assert raw_with_keywords == snapshot
    assert "additionalProperties" not in gemini_schema
    assert "$schema" not in gemini_schema
    assert "title" not in gemini_schema
    assert set(gemini_schema["properties"]) == {"title", "default"}
    assert gemini_schema["properties"]["title"] == {"type": "string"}
    assert gemini_schema["properties"]["default"] == {"type": "string"}

    assert build_openai_tools([]) == []
    assert format_tool_schemas_for_prompt([]) == ""

    tools_llama = build_openai_tools(backend_tag="llama.cpp")
    tools_gemini = build_openai_tools(backend_tag="google-ai-studio")
    assert len(tools_llama) == len(TOOL_SPECS) == 4
    assert "strict" not in tools_llama[0]["function"]
    assert tools_llama[0]["function"]["parameters"]["additionalProperties"] is False  # type: ignore[index]
    assert "additionalProperties" not in tools_gemini[0]["function"]["parameters"]  # type: ignore[index]

    prompt_text = format_tool_schemas_for_prompt()
    for name in ("game_act", "update_notes", "file_qa_report", "quit_episode"):
        assert name in prompt_text
    assert "suspicious_content" in prompt_text

    with pytest.raises(ValueError):
        build_openai_tools(["unknown_tool"])
    with pytest.raises(ValueError):
        build_openai_tools(["game_act", "game_act"])


@given(
    prop_name=st.sampled_from(["title", "default", "command", "minLength"]),
    extra_title=st.text(max_size=20),
)
def test_hypothesis_sanitize_gemini_schema_strips_only_keywords(prop_name: str, extra_title: str) -> None:
    """Property: sanitize_gemini_schema preserves property names and removes forbidden keywords."""
    raw = {
        "$schema": "http://example.com",
        "title": extra_title,
        "additionalProperties": False,
        "type": "object",
        "properties": {
            prop_name: {"type": "string", "title": "Inner", "minLength": 1, "default": "a"},
        },
    }
    cleaned = sanitize_gemini_schema(raw)
    assert prop_name in cleaned["properties"]
    assert cleaned["properties"][prop_name] == {"type": "string"}
    for forbidden in ("$schema", "title", "additionalProperties", "minLength", "default"):
        assert forbidden not in cleaned


def _make_completion(
    *,
    content: str | None = "ok",
    tool_calls: list[Any] | None = None,
    usage: CompletionUsage | None = None,
    reasoning_content: str | None = None,
    extra_reasoning: str | None = None,
    empty_choices: bool = False,
) -> ChatCompletion:
    if extra_reasoning is not None:
        msg = ChatCompletionMessage.model_validate(
            {
                "role": "assistant",
                "content": content,
                "tool_calls": [tc.model_dump() for tc in tool_calls] if tool_calls else None,
                "reasoning_content": extra_reasoning,
            }
        )
    else:
        msg = ChatCompletionMessage(role="assistant", content=content, tool_calls=tool_calls)
    if reasoning_content is not None:
        object.__setattr__(msg, "reasoning_content", reasoning_content)
    choices = [] if empty_choices else [Choice(finish_reason="stop", index=0, message=msg)]
    return ChatCompletion(
        id="chatcmpl-1",
        choices=choices,
        created=1,
        model="gemma4:e4b",
        object="chat.completion",
        usage=usage,
    )


def test_openai_compatible_client_contracts_and_redaction(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """OpenAICompatibleClient validates args, omits ollama tool_choice, and redacts secrets."""
    ollama_settings = Settings(repo_root=tmp_path, course_base_url="http://localhost:11434/v1")
    with pytest.raises(ValueError):
        OpenAICompatibleClient(ollama_settings, timeout_seconds=0.0)
    with pytest.raises(ValueError):
        OpenAICompatibleClient(ollama_settings, timeout_seconds=float("inf"))
    with pytest.raises(ValueError):
        OpenAICompatibleClient(ollama_settings, timeout_seconds=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        OpenAICompatibleClient(ollama_settings, max_retries=-1)
    with pytest.raises(ValueError):
        OpenAICompatibleClient(ollama_settings, max_retries=True)  # type: ignore[arg-type]

    captured_calls: list[dict[str, Any]] = []
    fn_call = ChatCompletionMessageFunctionToolCall(
        id="call-1",
        type="function",
        function=Function(name="game_act", arguments='{"command": "look"}'),
    )
    custom_call = ChatCompletionMessageCustomToolCall(
        id="call-2",
        type="custom",
        custom=Custom(input="ignored", name="custom_tool"),
    )
    next_result: dict[str, Any] = {
        "response": _make_completion(
            content="",
            tool_calls=[fn_call, custom_call],
            usage=CompletionUsage(prompt_tokens=15, completion_tokens=7, total_tokens=22),
            extra_reasoning="step by step",
        ),
        "exc": None,
    }

    class _FakeCompletions:
        def create(
            self,
            *,
            model: str,
            messages: Iterable[ChatCompletionMessageParam],
            tools: Iterable[ChatCompletionToolUnionParam] | Omit = omit,
            tool_choice: ChatCompletionToolChoiceOptionParam | Omit = omit,
            temperature: float | None | Omit = omit,
            max_tokens: int | None | Omit = omit,
            reasoning_effort: OpenAIReasoningEffort | Omit = omit,
        ) -> ChatCompletion:
            captured_calls.append(
                {
                    "model": model,
                    "messages": list(messages),
                    "tools": tools,
                    "tool_choice": tool_choice,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "reasoning_effort": reasoning_effort,
                }
            )
            if next_result["exc"] is not None:
                raise next_result["exc"]
            return next_result["response"]

    class _FakeChat:
        def __init__(self) -> None:
            self.completions = _FakeCompletions()

    class _FakeSDK:
        def __init__(self) -> None:
            self.closed = False
            self.chat = _FakeChat()

        def close(self) -> None:
            self.closed = True

    fake_sdk = _FakeSDK()
    client = OpenAICompatibleClient(ollama_settings, sdk_client=fake_sdk)
    assert isinstance(client, LLMClient)

    tools = build_openai_tools(["game_act"], backend_tag="ollama")
    resp = client.complete([{"role": "user", "content": "play"}], tools=tools, tool_choice="auto", max_tokens=128)
    assert captured_calls[-1]["tool_choice"] is omit
    assert resp.tool_calls == (NativeToolCall(name="game_act", arguments_json='{"command": "look"}', call_id="call-1"),)
    assert resp.prompt_tokens == 15 and resp.completion_tokens == 7
    assert resp.reasoning_content == "step by step"

    # Non-ollama forwards tool_choice and handles usage=None
    gemini_settings = Settings(
        repo_root=tmp_path,
        course_base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        course_api_key=SecretStr("secret-gemini-key/with+chars"),
    )
    gemini_client = OpenAICompatibleClient(gemini_settings, sdk_client=fake_sdk)
    next_result["response"] = _make_completion(content="hi", usage=None, reasoning_content="direct")
    resp2 = gemini_client.complete([{"role": "user", "content": "hi"}], tools=tools, tool_choice="auto")
    assert captured_calls[-1]["tool_choice"] == "auto"
    assert resp2.prompt_tokens == 0 and resp2.reasoning_content == "direct"

    # Parameter validation
    with pytest.raises(ValueError):
        gemini_client.complete([])
    with pytest.raises(ValueError):
        gemini_client.complete([{"role": "user", "content": "hi"}], temperature=2.5)
    with pytest.raises(ValueError):
        gemini_client.complete([{"role": "user", "content": "hi"}], max_tokens=0)

    # Empty choices -> LLMClientError
    next_result["response"] = _make_completion(empty_choices=True)
    with pytest.raises(LLMClientError):
        gemini_client.complete([{"role": "user", "content": "hi"}])

    # Secret redaction + __cause__ is None on APIStatusError
    raw_secret = "secret-gemini-key/with+chars"
    encoded_secret = urllib.parse.quote(raw_secret, safe="")
    req = httpx2.Request("POST", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
    http_resp = httpx2.Response(401, request=req)
    next_result["exc"] = APIStatusError(
        f"Invalid key {raw_secret} (encoded={encoded_secret})",
        response=http_resp,
        body={"error": raw_secret},
    )
    with caplog.at_level(logging.WARNING), pytest.raises(LLMClientError) as exc_info:
        gemini_client.complete([{"role": "user", "content": "hi"}])
    err = exc_info.value
    assert err.__cause__ is None
    assert err.status_code == 401
    assert err.error_type == "APIStatusError"
    assert raw_secret not in str(err) and encoded_secret not in str(err)
    assert raw_secret not in repr(err) and raw_secret not in repr(gemini_client)
    assert raw_secret not in caplog.text and encoded_secret not in caplog.text

    # Context manager + idempotent close + post-close guards
    with client as active:
        assert active is client
    assert fake_sdk.closed is True
    client.close()
    with pytest.raises(RuntimeError):
        client.complete([{"role": "user", "content": "hi"}])
    with pytest.raises(RuntimeError):
        client.__enter__()


def test_tool_parser_native_fallback_thinking_and_validation() -> None:
    """tool_parser handles native multi-calls, thinking tags, NaN rejection, and Pydantic validation."""
    # Native multi-call selects first and reports dropped_extra_tool_calls
    native_resp = LLMResponse(
        content="   ",
        tool_calls=(
            NativeToolCall(name="game_act", arguments_json='{"command": "look"}'),
            NativeToolCall(name="quit_episode", arguments_json='{"reason": "extra"}'),
        ),
        model="gemma4:e4b",
        backend_tag="ollama",
    )
    parsed_native = parse_llm_response(native_resp)
    assert parsed_native.parse_mode == "native_tool_call"
    assert parsed_native.tool_name == "game_act"
    assert parsed_native.tool_args == {"command": "look"}
    assert parsed_native.dropped_extra_tool_calls == 1
    assert "game_act" in parsed_native.raw_model_text

    # Malformed native falls through to valid JSON fallback with dropped=0
    fallthrough = LLMResponse(
        content='Here is the call:\n```json\n{"tool": "run_shell", "args": {"cmd": "id"}}\n```',
        tool_calls=(NativeToolCall(name="game_act", arguments_json="{bad"),),
        model="gemma4:e4b",
        backend_tag="ollama",
    )
    parsed_unknown = parse_llm_response(fallthrough)
    assert parsed_unknown.parse_mode == "json_fallback"
    assert parsed_unknown.tool_name == "run_shell"
    assert parsed_unknown.dropped_extra_tool_calls == 0

    # All 6 thinking tag families (closed and truncated) stripped cleanly
    thinking_samples = [
        '<think>reasoning {"tool": "quit_episode"}</think>{"name": "game_act", "arguments": {"command": "n"}}',
        '<thought>hmm</thought>{"function": {"name": "game_act", "arguments": "{\\"command\\": \\"look\\"}"}}',
        '<|thought|>internal<|/thought|>{"tool_name": "update_notes", "tool_args": {"room": "Hall", "note": "Key"}}',
        '<|channel>thought\nplanning...<channel|>{"tool": "game_act", "args": {"command": "inventory"}}',
        '[THINK]checking exits[/THINK]{"tool": "quit_episode", "args": {"reason": "done"}}',
        '<|channel|>analysis<|message|>analyze<|end|>{"name": "game_act", "args": {"command": "east"}}',
    ]
    for sample in thinking_samples:
        res = parse_llm_response(LLMResponse(content=sample, model="gemma4:e4b", backend_tag="llama.cpp"))
        assert res.parse_mode == "json_fallback", f"Failed on sample: {sample}"
        assert res.raw_model_text == sample

    # Truncated unclosed thinking blocks must NOT leak partial JSON
    for truncated in (
        '<think>{"tool": "quit_episode"}',
        '<thought>{"tool": "quit_episode"}',
        '<|thought|>{"tool": "quit_episode"}',
        '<|channel>thought\n{"tool": "quit_episode"}',
        '[THINK]{"tool": "quit_episode"}',
        '<|channel|>analysis<|message|>{"tool": "quit_episode"}',
    ):
        assert strip_thinking_blocks(truncated) == ""
        assert (
            parse_llm_response(LLMResponse(content=truncated, model="gemma4:e4b", backend_tag="ollama")).parse_mode
            == "invalid"
        )

    # Nested non-tool JSON must NOT trigger inner dict; bare {"name": "chest"} must be invalid
    nested = '{"example": {"tool": "quit_episode", "args": {"reason": "demo"}}}'
    assert (
        parse_llm_response(LLMResponse(content=nested, model="gemma4:e4b", backend_tag="ollama")).parse_mode
        == "invalid"
    )
    bare = '{"name": "chest"}'
    assert (
        parse_llm_response(LLMResponse(content=bare, model="gemma4:e4b", backend_tag="ollama")).parse_mode == "invalid"
    )

    # NaN / Infinity rejected in both native and fallback JSON
    nan_native = LLMResponse(
        content="",
        tool_calls=(NativeToolCall(name="game_act", arguments_json='{"command": "look", "x": NaN}'),),
        model="gemma4:e4b",
        backend_tag="ollama",
    )
    assert parse_llm_response(nan_native).parse_mode == "invalid"
    nan_fallback = LLMResponse(
        content='{"tool": "game_act", "args": {"command": "look", "x": Infinity}}',
        model="gemma4:e4b",
        backend_tag="ollama",
    )
    assert parse_llm_response(nan_fallback).parse_mode == "invalid"

    # ParsedToolCall enforces TurnTrace invariants directly
    with pytest.raises(ValidationError):
        ParsedToolCall(parse_mode="invalid", tool_name="game_act")

    # validate_tool_args for all 4 tools + errors
    assert isinstance(validate_tool_args("game_act", {"command": "look"}), GameActArgs)
    assert isinstance(validate_tool_args("update_notes", {"room": "Hall", "note": "Door locked"}), UpdateNotesArgs)
    assert isinstance(
        validate_tool_args("file_qa_report", {"category": "softlock", "summary": "Stuck"}), FileQAReportArgs
    )
    assert isinstance(validate_tool_args("quit_episode", {"reason": "Impossible"}), QuitEpisodeArgs)
    with pytest.raises(UnknownToolError):
        validate_tool_args("run_shell", {"cmd": "id"})
    with pytest.raises(ToolArgsValidationError):
        validate_tool_args("game_act", {"command": "   "})


@given(
    content=st.text(max_size=120),
    native_name=st.text(max_size=20),
    native_args=st.text(max_size=60),
    use_native=st.booleans(),
)
def test_hypothesis_parse_llm_response_never_crashes_and_matches_turn_trace(
    content: str,
    native_name: str,
    native_args: str,
    use_native: bool,
) -> None:
    """Property: parse_llm_response always yields a TurnTrace-compatible ParsedToolCall."""
    calls = (NativeToolCall(name=native_name, arguments_json=native_args),) if use_native else ()
    resp = LLMResponse(content=content, tool_calls=calls, model="gemma4:e4b", backend_tag="ollama")
    parsed = parse_llm_response(resp)
    trace = TurnTrace(
        step=1,
        prompt_tokens=1,
        completion_tokens=1,
        latency_ms=1.0,
        parse_mode=parsed.parse_mode,
        raw_model_text=parsed.raw_model_text,
        tool_name=parsed.tool_name,
        tool_args=parsed.tool_args,
        score_after=0,
    )
    assert trace.parse_mode == parsed.parse_mode
