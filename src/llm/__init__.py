"""OpenAI-compatible LLM client, provider tool schemas, and dual-path parser.

Ref: Docs/implementation_plan.md, section 4, WP-04.
"""

from __future__ import annotations

from src.llm.client import LLMClient, LLMClientError, LLMResponse, NativeToolCall, OpenAICompatibleClient
from src.llm.schemas import (
    TOOL_SPECS,
    ToolArgsModel,
    ToolSpec,
    build_openai_tools,
    build_tool_schema,
    format_tool_schemas_for_prompt,
    sanitize_gemini_schema,
)
from src.llm.tool_parser import (
    ParsedToolCall,
    ToolArgsValidationError,
    UnknownToolError,
    parse_llm_response,
    strip_thinking_blocks,
    validate_tool_args,
)

__all__ = [
    "LLMClient",
    "LLMClientError",
    "LLMResponse",
    "NativeToolCall",
    "OpenAICompatibleClient",
    "ParsedToolCall",
    "TOOL_SPECS",
    "ToolArgsModel",
    "ToolArgsValidationError",
    "ToolSpec",
    "UnknownToolError",
    "build_openai_tools",
    "build_tool_schema",
    "format_tool_schemas_for_prompt",
    "parse_llm_response",
    "sanitize_gemini_schema",
    "strip_thinking_blocks",
    "validate_tool_args",
]
